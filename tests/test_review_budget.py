import concurrent.futures
import importlib.util
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).parents[1] / "daemon" / "review_budget.py"
sys.path.insert(0, str(MODULE_PATH.parent))
SPEC = importlib.util.spec_from_file_location("review_budget", MODULE_PATH)
budget = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(budget)


class Tools:
    def __init__(self, responses=None):
        self.responses = responses or {}

    def run(self, name, **args):
        if name == "caller_locations":
            return {"page": args.get("page", 1), "text": "ok"}
        response = self.responses.get(args.get("query"), args.get("query", "ok"))
        if isinstance(response, Exception):
            raise response
        return {"text": response, "truncated": response == "partial"}


def test_create_is_private_and_missing_state_is_rejected(tmp_path):
    path = tmp_path / "budget.sqlite"
    budget.create(path, 1, 2)
    assert path.stat().st_mode & 0o777 == 0o600
    assert budget.status(path) == {
        "calls": 0,
        "text_bytes": 0,
        "incomplete": False,
        "reason": None,
        "roles": {},
    }
    with pytest.raises(ValueError, match="does not exist"):
        budget.status(tmp_path / "missing")


def test_concurrent_roles_share_call_limit(tmp_path):
    path = tmp_path / "budget.sqlite"
    budget.create(path, 3, 100)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(
                lambda number: budget.run(
                    path, Tools(), f"role-{number}", "file_find", query=str(number)
                ),
                range(8),
            )
        )
    state = budget.status(path)
    assert state["calls"] == 3
    assert not state["incomplete"]
    assert sum(role.get("limited") == "call_limit" for role in state["roles"].values()) == 5
    assert sum(role["calls"] for role in state["roles"].values()) == 3
    assert sum(result["text"] != "" for result in results) == 3


def test_only_complete_head_file_reads_count_as_role_evidence(tmp_path):
    path = tmp_path / "budget.sqlite"
    budget.create(path, 4, 100)
    tools = Tools()
    budget.run(path, tools, "code", "file_read")
    budget.run(path, tools, "judge-fix", "code_search")
    assert budget.status(path)["roles"]["judge-fix"]["file_reads"] == 0
    budget.run(path, tools, "judge-fix", "file_read")
    budget.run(path, tools, "judge-fix", "file_read", query="partial")
    state = budget.status(path)
    assert state["roles"]["judge-fix"]["file_reads"] == 1
    assert state["incomplete"]


def test_concurrent_output_never_exceeds_byte_limit(tmp_path):
    path = tmp_path / "budget.sqlite"
    budget.create(path, 8, 7)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(
                lambda number: budget.run(
                    path, Tools(), f"role-{number}", "file_find", query="한글"
                ),
                range(4),
            )
        )
    assert sum(len(result["text"].encode()) for result in results) == 6
    assert budget.status(path)["text_bytes"] == 6
    state = budget.status(path)
    assert not state["incomplete"]
    assert sum(role.get("limited") == "byte_limit" for role in state["roles"].values()) == 3


def test_retries_and_other_roles_consume_the_same_budget(tmp_path):
    path = tmp_path / "budget.sqlite"
    budget.create(path, 3, 100)
    first = budget.run(path, Tools(), "finder", "file_find", query="x")
    duplicate = budget.run(path, Tools(), "finder", "file_find", query="x")
    other_role = budget.run(path, Tools(), "editor", "file_find", query="x")
    assert first["text"] == other_role["text"] == "x"
    assert duplicate["text"] == "x"
    with pytest.raises(FileExistsError):
        budget.create(path, 3, 100)
    assert budget.run(path, Tools(), "finder", "file_find", query="x")["reason"] == "call_limit"
    assert budget.status(path)["calls"] == 3


@pytest.mark.parametrize(
    ("response", "reason"),
    [(ValueError("bad"), "invalid_request"), (OSError("offline"), "source_unavailable")],
)
def test_failures_persist_incomplete(tmp_path, response, reason):
    path = tmp_path / "budget.sqlite"
    budget.create(path, 2, 100)
    result = budget.run(path, Tools({"x": response}), "finder", "file_find", query="x")
    assert result["incomplete"] and result["reason"] == reason
    assert budget.status(path)["reason"] == reason


@pytest.mark.parametrize(
    ("query", "reason"), [("partial", "truncated"), ("too large", "byte_limit")]
)
def test_optional_read_withholds_fragments_and_preserves_verifier_capacity(tmp_path, query, reason):
    path = tmp_path / "budget.sqlite"
    budget.create(path, 2, 7)
    result = budget.run(path, Tools(), "security", "file_read", query=query)
    assert result == {"text": "", "limited": True, "reason": reason}
    later = budget.run(path, Tools(), "verifier-code", "file_read", query="context")
    assert later["text"] == "context"
    state = budget.status(path)
    assert not state["incomplete"] and state["calls"] == 2 and state["text_bytes"] == 7
    assert state["roles"]["security"]["limited"] == reason
    assert state["roles"]["security"]["file_reads"] == 0


@pytest.mark.parametrize("role", ["security", "intent", "verifier-code"])
def test_supplemental_file_diff_can_be_unavailable_after_inline_evidence(tmp_path, role):
    path = tmp_path / "budget.sqlite"
    budget.create(path, 0, 100)
    assert budget.run(path, Tools(), role, "file_read_diff")["limited"]
    assert not budget.status(path)["incomplete"]


@pytest.mark.parametrize("tool", ["review_patch", "file_read_diff", "caller_locations"])
def test_limited_optional_lookup_does_not_mask_missing_required_input(tmp_path, tool):
    path = tmp_path / "budget.sqlite"
    budget.create(path, 0, 100)
    assert budget.run(path, Tools(), "intent", "file_find")["limited"]
    assert budget.run(path, Tools(), "code", tool)["incomplete"]
    assert budget.status(path)["reason"] == "call_limit"


def test_successful_caller_pages_are_distinct_per_code_role(tmp_path):
    path = tmp_path / "budget.sqlite"
    path.with_suffix(".callers").write_text("[]\n[]\n", encoding="ascii")
    budget.create(path, 8, 1000)
    assert not budget.require_callers(path, ["code", "code-2"], budget.status(path), plan=True)[
        "incomplete"
    ]
    tools = Tools()
    budget.run(path, tools, "code", "caller_locations")
    budget.run(path, tools, "code", "caller_locations", page=1)
    budget.run(path, tools, "code-2", "caller_locations", page=2)
    budget.run(path, tools, "intent", "caller_locations", page=2)
    report = budget.require_callers(path, ["code", "code-2"], budget.status(path))
    assert report["missing_callers"] == 2
    assert report["reason"] == "unread_callers"


class PagedTools(Tools):
    def __init__(self, pages):
        super().__init__()
        self.pages = pages

    def run(self, name, **args):
        if name == "caller_locations":
            page = args.get("page", 1)
            return {"page": page, "text": budget.page_text(self.pages, page)}
        return super().run(name, **args)


@pytest.mark.parametrize("limit", ["calls", "bytes"])
def test_finders_leave_enough_capacity_for_required_verifier_pages(tmp_path, limit):
    path = tmp_path / "budget.sqlite"
    path.with_suffix(".callers").write_text("[]\n")
    tools = PagedTools(["[]"])
    size = len(budget.page_text(tools.pages, 1).encode())
    budget.create(path, 8, 16384 if limit == "calls" else 2 * size + 3)
    assert not budget.require_callers(path, ["code"], budget.status(path), plan=True)["incomplete"]
    assert budget.run(path, tools, "code", "caller_locations")["page"] == 1
    for _ in range(6 if limit == "calls" else 1):
        assert budget.run(path, tools, "security", "file_read", query="abc")["text"] == "abc"
    assert budget.run(path, tools, "security", "file_read")["limited"]
    assert not budget.require_callers(path, ["code"], budget.status(path))["incomplete"]
    verifier = ["verifier-code"]
    assert not budget.require_callers(path, verifier, budget.status(path), plan=True)["incomplete"]
    assert budget.run(path, tools, "verifier-intent", "file_read")["limited"]
    assert budget.run(path, tools, "verifier-code", "caller_locations")["page"] == 1
    state = budget.require_callers(path, verifier, budget.status(path))
    assert not state["incomplete"]
    assert state["calls"] == (8 if limit == "calls" else 3)
    assert state["text_bytes"] == 2 * size + (18 if limit == "calls" else 3)


def test_concurrent_reads_protect_each_finder_patch_and_caller_page(tmp_path):
    path = tmp_path / "budget.sqlite"
    path.with_suffix(".callers").write_text("[]\n[1]\n")
    tools = PagedTools(["[]", "[1]"])
    patch = tmp_path / "diff"
    patch.write_text("Δ")
    roles = ["code", "code-2"]
    size = sum(len(budget.page_text(tools.pages, n).encode()) for n in (1, 2))
    budget.create(path, 9, 3 * size + 2 * patch.stat().st_size + 3)
    report = budget.require_callers(path, roles, budget.status(path), plan=True, numbered=patch)
    assert not report["incomplete"]
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        reads = [
            pool.submit(budget.run, path, tools, "intent", "file_read", query="abc")
            for _ in range(6)
        ]
        pages = [
            pool.submit(budget.run, path, tools, role, "caller_locations", page=n)
            for role in roles
            for n in (2, 1)
        ]
        patches = [
            pool.submit(budget.run, path, tools, role, "review_patch", query="Δ") for role in roles
        ]
    assert sum(bool(r.result()["text"]) for r in reads) == 1
    assert all(r.result()["text"] for r in pages + patches)
    assert not budget.require_callers(path, roles, budget.status(path))["incomplete"]
    assert not budget.require_callers(path, ["verifier-code"], budget.status(path), plan=True)[
        "incomplete"
    ]


@pytest.mark.parametrize("limit", ["calls", "bytes"])
@pytest.mark.parametrize("diff_first", [True, False])
def test_required_file_diff_precedes_a_possible_verifier(tmp_path, limit, diff_first):
    path = tmp_path / "budget.sqlite"
    path.with_suffix(".callers").write_text("[]\n[]\n")
    tools = PagedTools(["[]", "[]"])
    size = sum(len(budget.page_text(tools.pages, n).encode()) for n in (1, 2))
    capacity = 3 * size if limit == "calls" else 2 * size + 1
    budget.create(path, 4 if limit == "calls" else 8, capacity)
    budget.require_callers(path, ["code"], budget.status(path), plan=True)
    assert budget.run(path, tools, "intent", "file_read")["limited"]
    if not diff_first:
        for n in (1, 2):
            assert budget.run(path, tools, "code", "caller_locations", page=n)["page"] == n
    diff = budget.run(path, tools, "code", "file_read_diff", query="x" * size)
    assert diff["text"] == "x" * size
    if diff_first:
        for n in (1, 2):
            assert budget.run(path, tools, "code", "caller_locations", page=n)["page"] == n
    state = budget.require_callers(path, ["code"], budget.status(path))
    assert not state["incomplete"] and state["text_bytes"] == 2 * size
    assert state["calls"] == (3 if limit == "calls" else 4)


def test_inflight_page_keeps_its_bytes_until_delivery(tmp_path):
    path = tmp_path / "budget.sqlite"
    path.with_suffix(".callers").write_text("[]\n")
    started = threading.Event()
    finish = threading.Event()

    class SlowPage(PagedTools):
        def run(self, name, **args):
            started.set()
            assert finish.wait(5)
            return super().run(name, **args)

    tools = SlowPage(["[]"])
    size = len(budget.page_text(tools.pages, 1).encode())
    budget.create(path, 8, size + 1)
    roles = ["verifier-code"]
    budget.require_callers(path, roles, budget.status(path), plan=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        page = pool.submit(budget.run, path, tools, "verifier-code", "caller_locations")
        try:
            assert started.wait(5)
            other = budget.run(path, Tools(), "verifier-intent", "file_read", query="Δ")
            assert other["limited"] and other["reason"] == "byte_limit"
        finally:
            finish.set()
        assert page.result()["page"] == 1
    assert budget.status(path)["text_bytes"] == size


def test_repeated_page_cannot_take_the_next_pages_slot(tmp_path):
    path = tmp_path / "budget.sqlite"
    path.with_suffix(".callers").write_text("[]\n[]\n")
    budget.create(path, 4, 1024)
    tools = PagedTools(["[]", "[]"])
    budget.require_callers(path, ["code"], budget.status(path), plan=True)
    assert budget.run(path, tools, "code", "caller_locations")["page"] == 1
    assert budget.run(path, tools, "code", "caller_locations", page=1)["limited"]
    assert budget.run(path, tools, "code", "caller_locations", page=2)["page"] == 2
    state = budget.require_callers(path, ["code"], budget.status(path))
    assert state["calls"] == 2 and not state["incomplete"]


def test_release_unused_verifier_capacity_after_finders(tmp_path):
    path = tmp_path / "budget.sqlite"
    path.with_suffix(".callers").write_text("[]\n")
    budget.create(path, 2, 1024)
    tools = PagedTools(["[]"])
    budget.require_callers(path, ["code"], budget.status(path), plan=True)
    budget.run(path, tools, "code", "caller_locations")
    assert not budget.require_callers(path, ["code"], budget.status(path))["incomplete"]
    assert budget.run(path, tools, "verifier-intent", "file_read")["text"] == "ok"


def test_caller_check_requires_sidecar_and_preserves_failure(tmp_path):
    path = tmp_path / "budget.sqlite"
    budget.create(path, 1, 100)
    original = budget.status(path)
    with pytest.raises(ValueError):
        budget.require_callers(path, ["code"], original)
    path.with_suffix(".callers").write_text("[]\n", encoding="ascii")
    budget.run(path, Tools({"x": ValueError("bad")}), "code", "file_find", query="x")
    report = budget.require_callers(path, ["code"], budget.status(path))
    assert report["reason"] == "invalid_request"
    assert report == budget.status(path)


@pytest.mark.parametrize(
    ("calls", "spare_bytes", "fits"), [(5, 0, False), (6, -1, False), (6, 0, True)]
)
def test_lookup_plan_charges_each_finder_for_its_patch(tmp_path, calls, spare_bytes, fits):
    path = tmp_path / "budget.sqlite"
    path.with_suffix(".callers").write_text("[]\n[]\n")
    patch = tmp_path / "numbered"
    patch.write_text("Δ\n")
    page_bytes = sum(len(budget.page_text(["[]", "[]"], n)) for n in (1, 2))
    budget.create(path, calls, 2 * (page_bytes + patch.stat().st_size) + spare_bytes)
    command = [
        sys.executable,
        str(MODULE_PATH),
        str(path),
        "--plan-callers",
        "--require-callers",
        "code",
        "--require-callers",
        "code-2",
    ]
    subprocess.run(command, check=True, capture_output=True)
    lookup = subprocess.run([*command, "--numbered", str(patch)], capture_output=True, check=False)
    assert lookup.returncode == (0 if fits else 1)
    assert json.loads(lookup.stdout)["incomplete"] is not fits


def test_cli_requires_every_caller_page(tmp_path):
    path = tmp_path / "budget.sqlite"
    path.with_suffix(".callers").write_text("[]\n", encoding="ascii")
    budget.create(path, 2, 100)
    command = [sys.executable, str(MODULE_PATH), str(path), "--require-callers", "code"]
    missing = subprocess.run(command, capture_output=True, text=True, check=False)
    assert missing.returncode == 1
    assert json.loads(missing.stdout)["reason"] == "unread_callers"
    budget.run(path, Tools(), "code", "caller_locations", page=1)
    complete = subprocess.run(command, capture_output=True, text=True, check=False)
    assert complete.returncode == 0
    assert "missing_callers" not in json.loads(complete.stdout)

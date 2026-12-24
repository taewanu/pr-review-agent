import concurrent.futures
import importlib.util
import json
import subprocess
import sys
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
    assert state["incomplete"] and state["reason"] == "call_limit"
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
    assert budget.status(path)["reason"] == "byte_limit"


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


def test_tool_truncation_persists_across_later_calls(tmp_path):
    path = tmp_path / "budget.sqlite"
    budget.create(path, 2, 100)
    result = budget.run(path, Tools(), "finder", "file_find", query="partial")
    assert result["truncated"]
    assert budget.status(path)["reason"] == "truncated"
    later = budget.run(path, Tools(), "editor", "file_find", query="other")
    assert later["text"] == "" and later["incomplete"]
    assert budget.status(path)["reason"] == "truncated"
    assert budget.status(path)["calls"] == 1


def test_successful_caller_pages_are_distinct_per_code_role(tmp_path):
    path = tmp_path / "budget.sqlite"
    path.with_suffix(".callers").write_text("[]\n[]\n", encoding="ascii")
    budget.create(path, 6, 1000)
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

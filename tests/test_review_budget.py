import concurrent.futures
import importlib.util
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).parents[1] / "daemon" / "review_budget.py"
SPEC = importlib.util.spec_from_file_location("review_budget", MODULE_PATH)
budget = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(budget)


class Tools:
    def __init__(self, responses=None):
        self.responses = responses or {}

    def run(self, name, **args):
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

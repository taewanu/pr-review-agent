"""A partial replay must be distinguishable from a complete set of responses."""

import json
import sys
from io import BytesIO
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
import replay_review_tools as replay  # noqa: E402


class Tools:
    def __init__(self):
        self.calls = []

    def run(self, name, query):
        self.calls.append((name, query))
        return {"text": query, "truncated": query == "partial"}


def run(capsys, queries, *, calls=8, size=100):
    data = b"".join(json.dumps({"tool": "file_find", "query": q}).encode() + b"\n" for q in queries)
    tools = Tools()
    status = replay.replay(tools, BytesIO(data), calls, size)
    *rows, total = map(json.loads, capsys.readouterr().out.splitlines())
    assert status == int(total["incomplete"])
    assert total["calls"] == len(tools.calls)
    assert total["text_bytes"] == sum(len(row["text"].encode()) for row in rows) <= size
    return rows, total


def test_equal_limits_complete_until_another_request_arrives(capsys):
    rows, total = run(capsys, ["a", "b"], calls=2, size=2)
    assert [row["text"] for row in rows] == ["a", "b"]
    assert total == {"calls": 2, "text_bytes": 2, "incomplete": False, "reason": None}
    _, total = run(capsys, ["a", "b", "c"], calls=2)
    assert total["calls"] == 2
    assert total["reason"] == "call_limit"
    _, total = run(capsys, ["a", "b", "c"], size=2)
    assert total["calls"] == 2
    assert total["reason"] == "byte_limit"


def test_clipping_preserves_utf8_and_stops_before_next_call(capsys):
    rows, total = run(capsys, ["a", "한글", "b"], size=5)
    assert rows[-1]["text"] == "한"
    assert rows[-1]["truncated"]
    assert total == {"calls": 2, "text_bytes": 4, "incomplete": True, "reason": "byte_limit"}


def test_later_success_cannot_clear_partial_results(capsys):
    rows, total = run(capsys, ["partial", "ok"])
    assert not rows[-1]["truncated"]
    assert total["incomplete"] and total["reason"] == "truncated"


@pytest.mark.parametrize("data", [b"", b"not json", b"{}", b'{"tool":null}', b"x" * 4097])
def test_invalid_sessions_do_not_run_any_tools(capsys, data):
    tools = Tools()
    assert replay.replay(tools, BytesIO(data), 8, 100) == 1
    assert not tools.calls
    assert json.loads(capsys.readouterr().out)["incomplete"]


def test_source_failure_is_distinct_from_invalid_arguments(capsys):
    class Offline:
        def run(self, name, query):
            raise OSError

    request = BytesIO(b'{"tool":"file_find","query":"mod"}\n')
    assert replay.replay(Offline(), request, 1, 100) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["reason"] == "source_unavailable"

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "eval" / "review_usage.py"
PR = "https://github.com/example/repo/pull/7"


def run_report(tmp_path, *args, url=PR):
    return subprocess.run(
        [sys.executable, SCRIPT, url, *args],
        capture_output=True,
        check=True,
        text=True,
        env={**os.environ, "PR_REVIEW_STATE_DIR": str(tmp_path)},
    ).stdout


def write_records(tmp_path, *records):
    (tmp_path / "usage-observations.jsonl").write_text(
        "".join(json.dumps(record) + "\n" for record in records)
    )


def test_reports_each_matching_attempt_without_cache_or_raw_fields(tmp_path):
    write_records(
        tmp_path,
        {
            "pr": PR,
            "ts": "2026-12-20T01:02:03Z",
            "sha": "abc",
            "role": "code",
            "dry_run": True,
            "model": "model-a",
            "harness": "agy",
            "tool_calls": 4,
            "usage": [
                {
                    "input_tokens": 10,
                    "output_tokens": 2,
                    "cache_read_input_tokens": 100,
                },
                {"input_tokens": 3, "output_tokens": 1},
            ],
            "tools": {
                "read": 2,
                "search": 1,
                "shell": 0,
                "other": 1,
                "repeat": 1,
                "reread": 1,
                "context": 1,
            },
            "prompt": "secret input",
        },
        {"pr": PR, "sha": "def", "role": "intent", "model": "model-b", "usage": []},
        {"pr": "https://github.com/other/repo/pull/7", "sha": "abc", "prompt": "other"},
    )

    lines = run_report(tmp_path).splitlines()

    assert len(lines) == 2
    assert lines[0] == (
        "time=2026-12-20T01:02:03Z sha=abc role=code mode=dry-run harness=agy model=model-a "
        "tool_calls=4 input=13 output=3 read=2 search=1 shell=0 other=1 repeat=1 "
        "reread=1 context=1"
    )
    assert "cache" not in lines[0]
    assert "secret" not in "\n".join(lines)
    assert "input=unavailable output=unavailable" in lines[1]
    assert "read=unavailable" in lines[1]


def test_sha_filter_keeps_attempts_separate_and_unknown_values_unavailable(tmp_path):
    write_records(
        tmp_path,
        {
            "pr": PR,
            "sha": "abc",
            "role": "code",
            "tool_calls": -1,
            "usage": [{"input_tokens": 4}],
            "tools": {"read": True, "search": "2"},
        },
        {"pr": PR, "sha": "def", "role": "code", "usage": [{"input_tokens": 8}]},
    )

    output = run_report(tmp_path, "--sha", "abc")

    assert output.count("role=code") == 1
    assert "sha=abc" in output and "sha=def" not in output
    assert "tool_calls=unavailable input=4 output=unavailable" in output
    assert "read=unavailable search=unavailable" in output


def test_equivalent_pull_request_links_match_without_accepting_number_prefixes(tmp_path):
    write_records(
        tmp_path,
        {"pr": PR, "role": "code"},
        {"pr": PR.upper() + "/files#diff-1", "role": "intent"},
        {"pr": PR + "0", "role": "security"},
        {"pr": PR + "suffix", "role": "security"},
        {"pr": None},
    )
    lines = run_report(tmp_path, url=PR + "?ref=notification#review").splitlines()
    assert len(lines) == 2
    assert "role=code" in lines[0] and "role=intent" in lines[1]


def test_missing_or_malformed_ledger_has_no_output(tmp_path):
    assert run_report(tmp_path) == ""
    (tmp_path / "usage-observations.jsonl").write_text("not json\n[]\n")
    assert run_report(tmp_path) == ""

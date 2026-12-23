import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "daemon"))
import codex_exec  # noqa: E402
import cost_attribution as ca  # noqa: E402
import stream_format as sf  # noqa: E402
import usage_observation as uo  # noqa: E402


def _clock(times: list[float]):
    it = iter(times)
    last = times[-1]

    def tick() -> float:
        nonlocal last
        with contextlib.suppress(StopIteration):
            last = next(it)
        return last

    return tick


def test_codex_records_per_turn_tokens_cache_tools_and_elapsed_ms(tmp_path):
    tokens = tmp_path / "tokens"
    usage = tmp_path / "usage.json"
    lines = [
        json.dumps(
            {
                "type": "item.completed",
                "item": {"type": "mcp_tool_call", "server": "review", "tool": "file_read"},
            }
        ),
        json.dumps(
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 25000,
                    "cached_input_tokens": 5000,
                    "output_tokens": 400,
                },
            }
        ),
        json.dumps(
            {
                "type": "item.completed",
                "item": {"type": "mcp_tool_call", "server": "review", "tool": "code_search"},
            }
        ),
        json.dumps(
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": '{"comments": []}'},
            }
        ),
        json.dumps(
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 28000,
                    "cached_input_tokens": 24000,
                    "output_tokens": 600,
                },
            }
        ),
    ]
    rc = codex_exec.format_stream(
        lines,
        "",
        tokens,
        _clock([10.0, 11.5, 13.75, 13.75]),
        usage_out=usage,
    )
    assert rc == 0
    payload = json.loads(usage.read_text())
    assert payload["elapsed_ms"] == 3750
    assert payload["turns"] == [
        {
            "turn": 1,
            "elapsed_ms": 1500,
            "tool_calls": 1,
            "input_tokens": 25000,
            "output_tokens": 400,
            "cache_read_input_tokens": 5000,
        },
        {
            "turn": 2,
            "elapsed_ms": 2250,
            "tool_calls": 1,
            "input_tokens": 28000,
            "output_tokens": 600,
            "cache_read_input_tokens": 24000,
        },
    ]


def test_claude_records_per_turn_usage_and_deduplicates_message_id(tmp_path):
    raw = tmp_path / "raw.txt"
    usage = tmp_path / "usage.json"
    stream = io.StringIO(
        "\n".join(
            json.dumps(event)
            for event in [
                {
                    "type": "assistant",
                    "message": {
                        "id": "msg_1",
                        "model": "claude-sonnet-4-6",
                        "content": [
                            {"type": "tool_use", "name": "Read", "input": {"path": "a.py"}}
                        ],
                        "usage": {
                            "input_tokens": 1200,
                            "output_tokens": 80,
                            "cache_read_input_tokens": 9000,
                            "cache_creation_input_tokens": 500,
                        },
                    },
                },
                {
                    "type": "assistant",
                    "message": {
                        "id": "msg_1",
                        "model": "claude-sonnet-4-6",
                        "content": [
                            {"type": "tool_use", "name": "Grep", "input": {"pattern": "x"}}
                        ],
                        "usage": {
                            "input_tokens": 1200,
                            "output_tokens": 120,
                            "cache_read_input_tokens": 9000,
                            "cache_creation_input_tokens": 500,
                        },
                    },
                },
                {
                    "type": "assistant",
                    "message": {
                        "id": "msg_2",
                        "model": "claude-sonnet-4-6",
                        "content": [{"type": "text", "text": "done"}],
                        "usage": {
                            "input_tokens": 300,
                            "output_tokens": 200,
                            "cache_read_input_tokens": 10700,
                            "cache_creation_input_tokens": 0,
                        },
                    },
                },
                {
                    "type": "result",
                    "result": "done",
                    "modelUsage": {
                        "claude-sonnet-4-6": {
                            "inputTokens": 1500,
                            "outputTokens": 320,
                            "cacheReadInputTokens": 19700,
                            "cacheCreationInputTokens": 500,
                        }
                    },
                },
            ]
        )
        + "\n"
    )
    sf.run(stream, raw, usage_out=usage, clock=_clock([0.0, 1.2, 1.5, 3.0, 3.2]))
    payload = json.loads(usage.read_text())
    assert payload["elapsed_ms"] == 3200
    assert len(payload["turns"]) == 2
    assert payload["turns"][0] == {
        "turn": 1,
        "elapsed_ms": 1500,
        "tool_calls": 2,
        "model": "claude-sonnet-4-6",
        "input_tokens": 1200,
        "output_tokens": 120,
        "cache_read_input_tokens": 9000,
        "cache_creation_input_tokens": 500,
    }
    assert payload["turns"][1] == {
        "turn": 2,
        "elapsed_ms": 1500,
        "tool_calls": 0,
        "model": "claude-sonnet-4-6",
        "input_tokens": 300,
        "output_tokens": 200,
        "cache_read_input_tokens": 10700,
        "cache_creation_input_tokens": 0,
    }


def test_mcp_schema_stats_varies_by_mode_and_callers():
    assert ca.mcp_schema_stats(None) == {"mcp_schema_bytes": 0, "mcp_tool_count": 0}
    inline = ca.mcp_schema_stats("inline")
    lookup = ca.mcp_schema_stats("lookup")
    per_file = ca.mcp_schema_stats("per-file")
    with_callers = ca.mcp_schema_stats("inline", include_callers=True)

    assert inline["mcp_tool_count"] == 3
    assert lookup["mcp_tool_count"] == 4
    assert per_file["mcp_tool_count"] == 4
    assert with_callers["mcp_tool_count"] == 4
    assert lookup["mcp_schema_bytes"] > inline["mcp_schema_bytes"] > 0
    assert per_file["mcp_schema_bytes"] > inline["mcp_schema_bytes"]
    assert with_callers["mcp_schema_bytes"] > inline["mcp_schema_bytes"]


def test_attach_role_inputs_records_byte_sizes_without_prompt_text_or_symlinks(tmp_path):
    usage = tmp_path / ".pr-review-raw.txt.usage.json"
    usage.write_text(json.dumps({"usage": [{"input_tokens": 1000, "output_tokens": 50}]}))
    instructions = tmp_path / "system.md"
    instructions.write_text("SECRET_INSTRUCTIONS_CONTENT")
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("SECRET_PROMPT_CONTENT_12345")

    ok = ca.attach_role_inputs(
        usage,
        role="code",
        harness="codex",
        model="gpt-5.6-luna",
        instructions_path=instructions,
        prompt_path=prompt,
        mcp_patch_mode="inline",
        include_callers=True,
    )
    assert ok is True
    raw_text = usage.read_text()
    assert "SECRET_INSTRUCTIONS_CONTENT" not in raw_text
    assert "SECRET_PROMPT_CONTENT" not in raw_text
    data = json.loads(raw_text)
    assert data["role"] == "code"
    assert data["harness"] == "codex"
    assert data["model"] == "gpt-5.6-luna"
    assert data["inputs"]["instructions_bytes"] == len("SECRET_INSTRUCTIONS_CONTENT")
    assert data["inputs"]["prompt_bytes"] == len("SECRET_PROMPT_CONTENT_12345")
    assert data["inputs"]["mcp_tool_count"] == 4
    assert data["inputs"]["mcp_schema_bytes"] > 0

    # Refuses symlinks
    link = tmp_path / "link.usage.json"
    link.symlink_to(usage)
    assert ca.attach_role_inputs(link, role="code", harness="codex", model="gpt-5.6-luna") is False


def test_build_report_distinguishes_claude_and_codex_cache_accounting_and_prep_time(tmp_path):
    codex_record = {
        "role": "code",
        "harness": "codex",
        "model": "gpt-5.6-luna",
        "elapsed_ms": 18000,
        "tool_calls": 4,
        "usage": [
            {
                "input_tokens": 160000,
                "cache_read_input_tokens": 120000,
                "output_tokens": 3000,
            }
        ],
        "turns": [
            {
                "turn": 1,
                "elapsed_ms": 8000,
                "tool_calls": 2,
                "input_tokens": 40000,
                "cache_read_input_tokens": 0,
                "output_tokens": 1000,
            },
            {
                "turn": 2,
                "elapsed_ms": 10000,
                "tool_calls": 2,
                "input_tokens": 120000,
                "cache_read_input_tokens": 120000,
                "output_tokens": 2000,
            },
        ],
        "inputs": {
            "instructions_bytes": 4200,
            "prompt_bytes": 6800,
            "mcp_schema_bytes": 1650,
            "mcp_tool_count": 4,
        },
    }
    claude_record = {
        "role": "intent",
        "harness": "claude",
        "model": "claude-sonnet-4-6",
        "elapsed_ms": 9000,
        "tool_calls": 1,
        "usage": [
            {
                "input_tokens": 1000,
                "cache_read_input_tokens": 14000,
                "cache_creation_input_tokens": 2000,
                "output_tokens": 500,
            }
        ],
        "turns": [
            {
                "turn": 1,
                "elapsed_ms": 9000,
                "tool_calls": 1,
                "input_tokens": 1000,
                "cache_read_input_tokens": 14000,
                "cache_creation_input_tokens": 2000,
                "output_tokens": 500,
            }
        ],
        "inputs": {
            "instructions_bytes": 3100,
            "prompt_bytes": 2400,
            "mcp_schema_bytes": 0,
            "mcp_tool_count": 0,
        },
    }

    timings_path = tmp_path / ".pr-review-timings.jsonl"
    timings_path.write_text(
        "\n".join(
            json.dumps({"stage": stage, "elapsed_ms": ms})
            for stage, ms in [
                ("preflight", 1200),
                ("metadata", 1800),
                ("checkout", 4500),
                ("diff", 900),
                ("route", 600),
                ("risk_check", 5000),
                ("guidance", 700),
                ("context_map", 2300),
                ("prompt_build", 400),
                ("find", 20000),
                ("verify", 10000),
                ("publish", 1600),
                ("review_total", 49000),
            ]
        )
        + "\n"
    )
    timings = ca.load_timings(timings_path)
    report = ca.build_report([codex_record, claude_record], timings=timings)

    roles = {role["role"]: role for role in report["roles"]}
    # Codex: input_tokens (160k) already includes cache_read (120k) -> uncached = 40k, total = 163k.
    assert roles["code"]["input_tokens"] == 160000
    assert roles["code"]["uncached_input_tokens"] == 40000
    assert roles["code"]["cache_read_input_tokens"] == 120000
    assert roles["code"]["total_tokens"] == 163000
    assert roles["code"]["turn_1_input_tokens"] == 40000
    assert roles["code"]["cache_hit_ratio"] == 0.75

    # Claude: total input = uncached (1k) + cache_read (14k) + cache_creation (2k) = 17k.
    assert roles["intent"]["input_tokens"] == 17000
    assert roles["intent"]["uncached_input_tokens"] == 1000
    assert roles["intent"]["cache_read_input_tokens"] == 14000
    assert roles["intent"]["cache_creation_input_tokens"] == 2000
    assert roles["intent"]["total_tokens"] == 17500
    assert roles["intent"]["turn_1_input_tokens"] == 17000

    assert report["timings"]["prep_ms"] == 17400
    assert report["timings"]["prep_non_model_ms"] == 12400
    assert report["timings"]["execution_ms"] == 31600
    assert report["timings"]["total_wall_ms"] == 49000

    summary = ca.render_summary_line(report)
    assert "Cost attribution: 180,500 tokens" in summary
    assert "prep 17.40s" in summary
    assert "risk-check 5.00s" in summary

    text = ca.render_text(report)
    assert "Cost attribution:" in text
    assert "stages:" in text
    assert "turn 1:" in text
    assert "instr:4,200/prompt:6,800/mcp:1,650(4)" in text


def test_usage_observation_and_review_usage_attribution_round_trip(tmp_path):
    sidecar = tmp_path / ".pr-review-raw.txt.usage.json"
    sidecar.write_text(
        json.dumps(
            {
                "usage": [
                    {"input_tokens": 12000, "cache_read_input_tokens": 8000, "output_tokens": 300}
                ],
                "tool_calls": 2,
                "tools": {"read": 2},
                "elapsed_ms": 4200,
                "turns": [
                    {
                        "turn": 1,
                        "elapsed_ms": 2000,
                        "tool_calls": 1,
                        "input_tokens": 6000,
                        "cache_read_input_tokens": 2000,
                        "output_tokens": 150,
                        "prompt": "MUST_BE_DROPPED",
                    },
                    {
                        "turn": 2,
                        "elapsed_ms": 2200,
                        "tool_calls": 1,
                        "input_tokens": 6000,
                        "cache_read_input_tokens": 6000,
                        "output_tokens": 150,
                    },
                ],
                "inputs": {
                    "instructions_bytes": 3000,
                    "prompt_bytes": 1500,
                    "mcp_schema_bytes": 900,
                    "mcp_tool_count": 3,
                    "raw_prompt": "MUST_BE_DROPPED",
                },
            }
        )
    )
    ledger = tmp_path / "usage-observations.jsonl"
    uo.append_observation(
        ledger,
        sidecar,
        harness="codex",
        model="gpt-5.6-luna",
        role="code",
        pr="https://github.com/owner/repo/pull/42",
        sha="abc1234567890",
        dry_run=True,
    )
    written = ledger.read_text()
    assert "MUST_BE_DROPPED" not in written
    record = json.loads(written.splitlines()[0])
    assert record["elapsed_ms"] == 4200
    assert len(record["turns"]) == 2
    assert record["inputs"] == {
        "instructions_bytes": 3000,
        "prompt_bytes": 1500,
        "mcp_schema_bytes": 900,
        "mcp_tool_count": 3,
    }

    env = {**os.environ, "PR_REVIEW_STATE_DIR": str(tmp_path)}
    out = subprocess.run(
        [
            sys.executable,
            str(REPO / "eval" / "review_usage.py"),
            "https://github.com/owner/repo/pull/42",
            "--sha",
            "abc1234567890",
            "--attribution",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    assert "Cost attribution:" in out.stdout
    assert "code [codex:gpt-5.6-luna]" in out.stdout
    assert "turn 1:" in out.stdout

    out_json = subprocess.run(
        [
            sys.executable,
            str(REPO / "eval" / "review_usage.py"),
            "https://github.com/owner/repo/pull/42",
            "--json",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    parsed = json.loads(out_json.stdout)
    assert parsed["totals"]["total_tokens"] == 12300
    assert parsed["roles"][0]["inputs"]["mcp_tool_count"] == 3


def test_discover_usage_records_scans_multiple_dirs_and_ignores_symlinks(tmp_path):
    scratch = tmp_path / "scratch"
    code_dir = tmp_path / "code"
    intent_dir = tmp_path / "intent"
    for d in (scratch, code_dir, intent_dir):
        d.mkdir()
    (code_dir / ".pr-review-raw.txt.usage.json").write_text(
        json.dumps({"usage": [{"input_tokens": 500, "output_tokens": 50}]})
    )
    (intent_dir / ".pr-review-raw-intent.txt.usage.json").write_text(
        json.dumps({"usage": [{"input_tokens": 300, "output_tokens": 30}]})
    )
    (intent_dir / ".pr-review-edit-raw-1.txt.usage.json").write_text(
        json.dumps({"usage": [{"input_tokens": 200, "output_tokens": 20}]})
    )
    (scratch / ".pr-review-judge-1.txt.usage.json").write_text(
        json.dumps({"usage": [{"input_tokens": 100, "output_tokens": 10}]})
    )
    (scratch / ".pr-review-raw-security.txt.usage.json").symlink_to(
        code_dir / ".pr-review-raw.txt.usage.json"
    )

    records = ca.discover_usage_records(scratch, code_dir, intent_dir)
    assert [r["role"] for r in records] == ["code", "intent", "verifier-1", "judge-fix-1"]


def test_stage_timers_and_summarize_cli(tmp_path):
    timings = tmp_path / ".pr-review-timings.jsonl"
    json_out = tmp_path / ".pr-review-cost-attribution.json"
    usage = tmp_path / ".pr-review-raw.txt.usage.json"
    usage.write_text(
        json.dumps(
            {
                "role": "code",
                "harness": "codex",
                "model": "gpt-5.6-luna",
                "elapsed_ms": 1200,
                "usage": [
                    {"input_tokens": 1000, "cache_read_input_tokens": 400, "output_tokens": 100}
                ],
            }
        )
    )
    script = f"""
set -euo pipefail
source "{REPO}/daemon/lib-logging.sh"
stage_timer_start preflight
stage_timer_end preflight
flush_stage_timings "{timings}"
stage_timer_start checkout
stage_timer_end checkout
stage_timer_record find 1200
stage_timer_record review_total 1500
"""
    subprocess.run(["bash", "-c", script], check=True)
    assert timings.is_file()

    proc = subprocess.run(
        [
            sys.executable,
            str(REPO / "daemon" / "cost_attribution.py"),
            "summarize",
            "--timings",
            str(timings),
            "--json-out",
            str(json_out),
            "--summary-line",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Cost attribution:" in proc.stdout
    report = json.loads(json_out.read_text())
    assert report["totals"]["total_tokens"] == 1100
    assert report["timings"]["total_wall_ms"] == 1500
    assert "preflight" in report["timings"]["stages"]
    assert "checkout" in report["timings"]["stages"]


@pytest.mark.parametrize("bad_line", ["not-json\n", '{"stage":"../x","elapsed_ms":10}\n'])
def test_load_timings_ignores_invalid_lines(tmp_path, bad_line):
    path = tmp_path / "timings.jsonl"
    path.write_text(bad_line + '{"stage":"checkout","elapsed_ms":250}\n')
    timings = ca.load_timings(path)
    assert timings is not None
    assert timings["stages"] == {"checkout": 250}


def test_historical_records_without_turns_or_inputs_report_none_and_na():
    historical = {
        "role": "code",
        "harness": "codex",
        "model": "gpt-5.6-luna",
        "tool_calls": 3,
        "usage": [{"input_tokens": 10000, "cache_read_input_tokens": 4000, "output_tokens": 200}],
    }
    report = ca.build_report([historical])
    role = report["roles"][0]
    assert role["turn_count"] is None
    assert role["turns"] is None
    assert role["inputs"] is None
    assert report["totals"]["turns"] is None
    assert report["totals"]["instructions_bytes"] is None
    assert report["totals"]["prompt_bytes"] is None
    assert report["totals"]["mcp_schema_bytes"] is None
    text = ca.render_text(report)
    assert "turns=n/a" in text
    assert "bytes=n/a" in text


def test_timing_ledger_persists_after_scratch_cleanup_for_review_usage(tmp_path):
    state_dir = tmp_path / "state"
    scratch = tmp_path / "scratch"
    state_dir.mkdir()
    scratch.mkdir()

    sidecar = scratch / ".pr-review-raw.txt.usage.json"
    sidecar.write_text(
        json.dumps(
            {
                "role": "code",
                "harness": "codex",
                "model": "gpt-5.6-luna",
                "elapsed_ms": 2000,
                "usage": [
                    {"input_tokens": 5000, "cache_read_input_tokens": 2000, "output_tokens": 100}
                ],
            }
        )
    )
    uo.append_observation(
        state_dir / "usage-observations.jsonl",
        sidecar,
        harness="codex",
        model="gpt-5.6-luna",
        role="code",
        pr="https://github.com/owner/repo/pull/99",
        sha="deadbeef1234567890",
        dry_run=True,
    )
    timings_file = scratch / ".pr-review-timings.jsonl"
    timings_file.write_text(
        '{"stage":"preflight","elapsed_ms":300}\n'
        '{"stage":"intent_prep","elapsed_ms":450}\n'
        '{"stage":"find","elapsed_ms":2000}\n'
        '{"stage":"review_total","elapsed_ms":2750}\n'
    )
    subprocess.run(
        [
            sys.executable,
            str(REPO / "daemon" / "cost_attribution.py"),
            "summarize",
            "--timings",
            str(timings_file),
            "--timing-ledger",
            str(state_dir / "timing-observations.jsonl"),
            "--pr",
            "https://github.com/owner/repo/pull/99",
            "--sha",
            "deadbeef1234567890",
            "--dry-run",
            "--summary-line",
            str(scratch),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    # Simulate scratch cleanup deleting scratch artifacts.
    timings_file.unlink()
    sidecar.unlink()

    env = {**os.environ, "PR_REVIEW_STATE_DIR": str(state_dir)}
    out = subprocess.run(
        [
            sys.executable,
            str(REPO / "eval" / "review_usage.py"),
            "https://github.com/owner/repo/pull/99",
            "--sha",
            "deadbeef1234567890",
            "--json",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    report = json.loads(out.stdout)
    assert report["timings"]["prep_ms"] == 750
    assert report["timings"]["stages"]["intent_prep"] == 450
    assert report["timings"]["total_wall_ms"] == 2750

    # Second review of the same commit aggregates both token usage and stage timings.
    uo.append_observation(
        state_dir / "usage-observations.jsonl",
        scratch / ".pr-review-raw.txt.usage.json"
        if (scratch / ".pr-review-raw.txt.usage.json").exists()
        else _write_sidecar(
            scratch / ".pr-review-raw.txt.usage.json",
            {
                "role": "code",
                "harness": "codex",
                "model": "gpt-5.6-luna",
                "elapsed_ms": 1000,
                "usage": [
                    {"input_tokens": 3000, "cache_read_input_tokens": 1000, "output_tokens": 50}
                ],
            },
        ),
        harness="codex",
        model="gpt-5.6-luna",
        role="code",
        pr="https://github.com/owner/repo/pull/99",
        sha="deadbeef1234567890",
        dry_run=True,
    )
    ca.append_timing_observation(
        state_dir / "timing-observations.jsonl",
        {
            "prep_ms": 250,
            "prep_non_model_ms": 250,
            "execution_ms": 1000,
            "total_wall_ms": 1250,
            "stages": {"preflight": 250, "find": 1000},
        },
        pr="https://github.com/owner/repo/pull/99",
        sha="deadbeef1234567890",
        dry_run=True,
    )
    out2 = subprocess.run(
        [
            sys.executable,
            str(REPO / "eval" / "review_usage.py"),
            "https://github.com/owner/repo/pull/99",
            "--sha",
            "deadbeef1234567890",
            "--json",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    report2 = json.loads(out2.stdout)
    assert report2["totals"]["total_tokens"] == 8150
    assert report2["timings"]["prep_ms"] == 1000
    assert report2["timings"]["total_wall_ms"] == 4000
    assert report2["timings"]["stages"]["preflight"] == 550


def _write_sidecar(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data))
    return path

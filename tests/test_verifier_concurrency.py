"""Verifier batches run concurrently and retain their input order."""

from __future__ import annotations

import subprocess
from pathlib import Path

from review_script_fixture import review_script_text

REPO_ROOT = Path(__file__).resolve().parent.parent
REVIEW_PR = REPO_ROOT / "daemon" / "review-pr.sh"


def _verifier_block() -> str:
    source = review_script_text(REVIEW_PR)
    return source[source.index("EDIT_ARGS=(") : source.index('log_step "applying edits"')]


def _run_batches(tmp_path: Path, failure: str = "") -> subprocess.CompletedProcess[str]:
    scripts = tmp_path / "daemon"
    scripts.mkdir()
    prompt_writer = scripts / "verifier_prompt.py"
    prompt_writer.write_text(
        """from pathlib import Path
import sys

out = Path(sys.argv[sys.argv.index('--out-dir') + 1])
for finder in ('code', 'security', 'intent'):
    prompt = out / f'prompt-{finder}'
    prompt.write_text(finder)
    print(f'{finder}\\t{prompt}')
"""
    )
    scratch = tmp_path / "scratch"
    intent = tmp_path / "intent"
    scratch.mkdir()
    intent.mkdir()
    author = tmp_path / "author.json"
    author.write_text('{"summary":"summary","comments":[{}]}')
    diff = tmp_path / "diff"
    diff.touch()
    script = f"""
set -euo pipefail
SCRIPT_DIR="$1"
SCRATCH="$2"
INTENT_DIR="$3"
AUTHOR_FILE="$4"
DIFF_FILE="$5"
CONTEXT_BASENAME=".pr-review-context.txt"
INTENT_FILE="$3/missing-intent"
EXTRACT_ERR="$2/extract.err"
TRUNCATED_COUNT=0
code_member_count=1
TIMEOUT_EXIT=124
FAIL_EDIT_TIMEOUT=edit-timeout
FAIL_EDIT_EMPTY=edit-empty
FAIL_EDIT_AGENT=edit-agent
PR_URL=https://example.test/pr/1
HEAD_OID=deadbeef
resolve_tunable() {{ :; }}
log_step() {{ printf 'step:%s\\n' "$*"; }}
log_failure() {{ printf 'failure:%s:%s\\n' "$1" "$4" >&2; }}
stop_on_review_account_failure() {{ :; }}
stop_on_review_quota_failure() {{ :; }}
acquire_claude_slot() {{ printf 'slot\\n'; }}
release_claude_slot() {{ printf 'released:%s\\n' "$1" >>"$SCRATCH/releases"; }}
run_agent() {{
  finder="$(<"$3")"
  touch "$SCRATCH/started-$finder"
  for _ in 1 2 3 4 5; do
    [[ "$(find "$SCRATCH" -name 'started-*' | wc -l | tr -d ' ')" == 3 ]] && break
    sleep 0.1
  done
  [[ "$(find "$SCRATCH" -name 'started-*' | wc -l | tr -d ' ')" == 3 ]] || return 90
  printf '%s' "$finder" >"$4"
  printf '%s' "$finder-cost" >"$4.cost"
  printf '%s' "$finder-tokens" >"$4.tokens"
  touch "$SCRATCH/done-$finder"
  [[ "$finder" != "{failure}" ]] || return 7
}}
{_verifier_block()}
printf 'arg:%s\\n' "${{EDIT_ARGS[@]}}"
"""
    return subprocess.run(
        [
            "bash",
            "-c",
            script,
            "bash",
            str(scripts),
            str(scratch),
            str(intent),
            str(author),
            str(diff),
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_verifier_batches_overlap_and_keep_tsv_order(tmp_path):
    result = _run_batches(tmp_path)
    assert result.returncode == 0, result.stderr
    edits = [
        line.removeprefix("arg:") for line in result.stdout.splitlines() if line.startswith("arg:")
    ]
    assert edits[-6:] == [
        "--edits",
        str(tmp_path / "intent/.pr-review-edit-raw-0.txt"),
        "--edits",
        str(tmp_path / "intent/.pr-review-edit-raw-1.txt"),
        "--edits",
        str(tmp_path / "intent/.pr-review-edit-raw-2.txt"),
    ]
    assert [
        (tmp_path / f"intent/.pr-review-edit-raw-{index}.txt").read_text() for index in range(3)
    ] == ["code", "security", "intent"]
    assert len((tmp_path / "scratch/releases").read_text().splitlines()) == 3
    assert sorted(path.read_text() for path in (tmp_path / "scratch").glob("*.cost")) == [
        "code-cost",
        "intent-cost",
        "security-cost",
    ]


def test_verifier_failure_waits_for_every_batch_and_reports_input_order(tmp_path):
    result = _run_batches(tmp_path, failure="code")
    assert result.returncode == 1
    assert "failure:edit-agent:verifier (code) exited 7" in result.stderr
    for suffix in ("cost", "tokens"):
        assert sorted(path.read_text() for path in (tmp_path / "scratch").glob(f"*.{suffix}")) == [
            f"{finder}-{suffix}" for finder in ("code", "intent", "security")
        ]
    assert sorted(path.name for path in (tmp_path / "scratch").glob("done-*")) == [
        "done-code",
        "done-intent",
        "done-security",
    ]
    assert len((tmp_path / "scratch/releases").read_text().splitlines()) == 3

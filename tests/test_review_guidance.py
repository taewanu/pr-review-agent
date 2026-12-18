"""Exercise the guidance loader and both Finder dispatch branches."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

DAEMON = Path(__file__).resolve().parents[1] / "daemon"
GUIDANCE_NAME = ".pr-review-guidance.json"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout


@pytest.fixture
def base_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "base"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Tester")
    _git(repo, "config", "user.email", "tester@example.com")
    for name in ("src/nested/work.py", "src-other/work.py"):
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("before\n")
    return repo


@pytest.mark.parametrize("harness", ["claude", "codex"])
@pytest.mark.parametrize("scope", ["nested", "outside", "none"])
def test_only_applicable_base_guidance_reaches_each_finder(base_repo, tmp_path, harness, scope):
    expected = {}
    guides = {
        "REVIEW.md": "Root conventions.\n",
        "src/nested/REVIEW.md": "Nested conventions.\n",
    }
    if scope != "none":
        for path, content in guides.items():
            (base_repo / path).write_text(content)
        expected["REVIEW.md"] = guides["REVIEW.md"]
        if scope == "nested":
            expected["src/nested/REVIEW.md"] = guides["src/nested/REVIEW.md"]
    _git(base_repo, "add", "--all")
    _git(base_repo, "commit", "-m", "Base")
    base_oid = _git(base_repo, "rev-parse", "HEAD").strip()
    _git(base_repo, "switch", "-c", "pr")
    for path in guides:
        (base_repo / path).write_text("Unmerged guidance must not be loaded.\n")
    changed = "src/nested/work.py" if scope == "nested" else "src-other/work.py"
    (base_repo / changed).write_text("after\n")
    _git(base_repo, "add", "--all")
    _git(base_repo, "commit", "-m", "Head")
    diff_file = tmp_path / "review.diff"
    diff_file.write_text(_git(base_repo, "diff", base_oid, "HEAD", "--", changed))

    scratch = tmp_path / "scratch"
    _git(tmp_path, "clone", "--depth=1", base_repo.as_uri(), str(scratch))
    _git(
        scratch, "config", f"url.{base_repo.as_uri()}.insteadOf", "https://github.com/base/repo.git"
    )
    dispatch = (DAEMON / "review-stage-find.sh").read_text()
    load_start = dispatch.index("GUIDANCE_BASENAME=")
    load_end = dispatch.index("# Post (or reuse)", load_start)
    dispatch_start = dispatch.index('role_count="${#LENS_LABELS[@]}"')
    dispatch_end = dispatch.index("# Preserve only accounting sidecars", dispatch_start)
    intent_dir = tmp_path / "private-intent"
    intent_dir.mkdir()
    (intent_dir / "intent.md").write_text("The PR description.\n")
    shell = f"""
set -euo pipefail
SCRIPT_DIR=$1 SCRATCH=$2 BASE_OID=$3 DIFF_FILE=$4 REVIEW_HARNESS=$5 INTENT_DIR=$6
source "$SCRIPT_DIR/lib.sh"
run_with_app_token() {{ shift 4; "$@"; }}
run_role_agents() {{ printf '%s\n' "$REVIEW_HARNESS" >"$SCRATCH/harness"; }}
BASE_OWNER=base BASE_REPO=repo PRA_APP_ID=1 PRA_INSTALLATION_ID=2
NUMBERED_BASENAME=diff-numbered.txt INTENT_FILE="$INTENT_DIR/intent.md" REVIEW_AGENT_TIMEOUT=10
CODE_FINDER_MODELS=2 REVIEW_MODEL=test CODE_FINDER_COUNCIL_MODELS=first,second
route='{{}}' PR_RISKY=false RUN_SECURITY_FINDER=false
LENS_LABELS=(code intent)
LENS_RAW_FILES=("$SCRATCH/code.txt" "$SCRATCH/intent.txt")
role_count=2
{dispatch[load_start:load_end]}
{dispatch[dispatch_start:dispatch_end]}
"""
    result = subprocess.run(
        [
            "bash",
            "-c",
            shell,
            "_",
            str(DAEMON),
            str(scratch),
            base_oid,
            str(diff_file),
            harness,
            str(intent_dir),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "fatal: Not a valid object name" not in result.stderr
    assert "REVIEW.md lookup failed" not in result.stderr
    guide = scratch / GUIDANCE_NAME
    if expected:
        assert json.loads(guide.read_text()) == expected
    else:
        assert not guide.exists()

    assert (scratch / "harness").read_text().strip() == harness
    prompts = [
        (scratch / ".pr-review-role-prompt-code.txt").read_text(),
        (intent_dir / ".pr-review-role-prompt-intent.txt").read_text(),
    ]
    assert len(prompts) == 2
    for prompt in prompts:
        assert ("Read the base-revision REVIEW.md guidance at: " + GUIDANCE_NAME in prompt) == bool(
            expected
        )
        assert "Unmerged guidance" not in prompt

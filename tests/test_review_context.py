from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

DAEMON = Path(__file__).resolve().parents[1] / "daemon"
_spec = importlib.util.spec_from_file_location("review_context", DAEMON / "review_context.py")
assert _spec is not None and _spec.loader is not None
review_context = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(review_context)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    (tmp_path / "logic.py").write_text("def changed():\n    return 1\n\n# Unchanged ending\n")
    (tmp_path / "caller.py").write_text("def outer():\n    return changed()\n")
    (tmp_path / "deleted.py").write_text("def removed():\n    return 1\n")
    (tmp_path / "other.py").write_text("def other():\n    return removed()\n")
    _git(tmp_path, "add", "--all")
    _git(
        tmp_path,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-qm",
        "private-commit-marker: changed",
    )
    return tmp_path


def test_pack_has_complete_head_text_and_callers_without_git_metadata(repo):
    (repo / "logic.py").write_text("def changed():\n    return 2\n\n# Unchanged ending\n")
    (repo / "deleted.py").unlink()
    (repo / ".pr-review-intent.md").write_text("private-pr-claim: changed")
    (repo / "a\tcaller.py").write_text("result = changed()\n")
    _git(repo, "add", "-u")
    _git(repo, "add", "a\tcaller.py")
    diff = _git(repo, "diff", "--cached", "-U0", "--", "logic.py", "deleted.py")
    pack = review_context.build_pack(repo, diff)
    assert "2│-    return 1" in pack
    assert "2│+    return 2" in pack
    assert (repo / "logic.py").read_text() in pack
    assert '"caller.py":2:     return changed()' in pack
    assert '"a\\tcaller.py":1: result = changed()' in pack
    assert '"other.py":2:     return removed()' in pack
    assert '--- "deleted.py" ---' not in pack
    assert "private-commit-marker" not in pack
    assert "private-pr-claim" not in pack
    assert pack == review_context.build_pack(repo, diff)


@pytest.mark.parametrize("file_size", [0, 64, review_context.MAX_FILE_BYTES + 1])
def test_pack_omits_unsafe_files_and_respects_context_budgets(
    repo, tmp_path, monkeypatch, file_size
):
    (repo / "logic.py").write_text("x" * file_size)
    (repo / "linked.py").symlink_to(repo / ".git" / "config")
    (repo / "binary").write_bytes(b"\0binary data")
    (repo / "caller.py").write_text("logic()\n" * 5000)
    _git(repo, "add", "--all")
    diff = _git(repo, "diff", "--cached", "--", "logic.py", "linked.py", "binary")
    monkeypatch.setattr(review_context, "MAX_CHANGED_BYTES", 110)
    monkeypatch.setattr(review_context, "MAX_CALLER_BYTES", 45)
    pack = review_context.build_pack(tmp_path, diff)
    _, _, rest = pack.partition("=== CHANGED FILES AT HEAD ===")
    source, _, refs = rest.partition("=== POSSIBLE CALLERS")
    assert ('--- "logic.py" ---' in source) == (file_size <= 64)
    assert '--- "linked.py" ---' not in source
    assert '--- "binary" ---' not in source
    assert len(source.encode()) < 110 + 100
    assert "Additional matches omitted" in refs
    assert refs.count('"caller.py":') == 1

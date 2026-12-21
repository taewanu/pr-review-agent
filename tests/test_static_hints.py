import shutil
import subprocess
import sys
from pathlib import Path

import pytest

DAEMON = Path(__file__).resolve().parents[1] / "daemon"
sys.path.insert(0, str(DAEMON))
import static_hints  # noqa: E402
from static_hints import hints  # noqa: E402


def commit(repo, files):
    subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
    for name, body in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    subprocess.run(["git", "-C", repo, "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            repo,
            "-c",
            "user.name=test",
            "-c",
            "user.email=t@example.org",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )


def diff(path, lines):
    body = "".join(f"+line {line}\n" for line in lines)
    return (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -{lines[0] - 1},0 +{lines[0]},{len(lines)} @@\n{body}"
    )


@pytest.mark.skipif(shutil.which("ruff") is None, reason="ruff is not installed")
def test_ruff_reports_only_changed_lines_from_head(tmp_path):
    commit(tmp_path, {"bad.py": "print(missing)\nprint(other)\n"})
    (tmp_path / "bad.py").write_text("print('worktree is ignored')\n")
    assert hints(tmp_path, diff("bad.py", [1]), "ruff") == ["bad.py:1 F821"]


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck is not installed")
def test_shellcheck_reports_allowlisted_rules_and_deduplicates_tools(tmp_path):
    commit(tmp_path, {"bad.sh": "#!/bin/bash\necho $missing\n"})
    patch = diff("bad.sh", [1, 2])
    assert hints(tmp_path, patch, "shellcheck,shellcheck") == ["bad.sh:2 SC2086", "bad.sh:2 SC2154"]


def test_unconfigured_unknown_or_untracked_inputs_produce_no_hints(tmp_path):
    commit(tmp_path, {"ok.py": "print('ok')\n"})
    (tmp_path / "bad.py").write_text("print(missing)\n")
    assert hints(tmp_path, diff("bad.py", [1]), "ruff") == []
    assert hints(tmp_path, diff("ok.py", [1]), "ruff,unknown") == []


@pytest.mark.skipif(shutil.which("ruff") is None, reason="ruff is not installed")
def test_irrelevant_files_do_not_consume_the_file_budget(tmp_path, monkeypatch):
    commit(tmp_path, {"a.js": "const ok = 1\n", "z.py": "print(missing)\n"})
    monkeypatch.setattr(static_hints, "MAX_FILES", 1)
    patch = diff("a.js", [1]) + diff("z.py", [1])
    assert hints(tmp_path, patch, "ruff") == ["z.py:1 F821"]


@pytest.mark.parametrize(
    ("runner", "payload"),
    [
        (static_hints._ruff, b"{}"),
        (static_hints._shellcheck, b"null"),
        (static_hints._oxlint, b'{"diagnostics":[{"labels":[]}]}'),
    ],
)
def test_malformed_tool_output_fails_open(tmp_path, monkeypatch, runner, payload):
    monkeypatch.setattr(static_hints, "_run", lambda *_args: payload)
    assert list(runner("tool", ["input.py"], tmp_path)) == []


def test_oxlint_keeps_changed_labels_after_uncoded_diagnostics(tmp_path, monkeypatch):
    commit(tmp_path, {"object.js": "const obj = {n:1,\nn:2};\n"})
    payload = (
        b'{"diagnostics":[{"filename":"input-000.js","labels":[{"span":{"line":1}}]},'
        b'{"filename":"input-000.js","code":"eslint(no-dupe-keys)",'
        b'"labels":[{"span":{"line":1}},null,{"span":{"line":2}}],"message":"must not escape"}]}'
    )
    monkeypatch.setattr(shutil, "which", lambda name: name)
    monkeypatch.setattr(static_hints, "_run", lambda *_args: payload)
    patch = diff("object.js", [2])
    assert hints(tmp_path, patch, "oxlint") == ["object.js:2 eslint(no-dupe-keys)"]


@pytest.mark.skipif(shutil.which("ruff") is None, reason="ruff is not installed")
@pytest.mark.parametrize("tools", ["", "ruff"])
def test_pipeline_only_adds_opted_in_leads_to_code_finder(tmp_path, monkeypatch, tools):
    from test_review_check_outcome import _run_review

    monkeypatch.setenv("PRA_STATIC_TOOLS", tools)
    commit(tmp_path, {"src/main.py": "\n" * 40 + "def refresh(row):\n    show(row)\n"})
    result = _run_review(tmp_path, "codex", "council", dry_run=True)
    assert result.returncode == 0, result.stderr
    lead = "src/main.py:42 F821"
    assert (tmp_path / "finder-input").read_text().count(lead) == int(bool(tools))
    assert lead not in (tmp_path / "verifier-input").read_text()


def test_only_bounded_regular_blobs_reach_the_tool(tmp_path, monkeypatch):
    (tmp_path / "link.py").symlink_to("a.py")
    files = {
        "a.py": "pass\n",
        "binary.py": "x\x00",
        "large.py": "x" * 64,
        "node_modules/pkg.py": "pass\n",
        "b.py": "pass\n",
    }
    commit(tmp_path, files)
    patch = "".join(diff(p, [1]) for p in [*files, "link.py"])
    monkeypatch.setattr(static_hints, "MAX_FILE_BYTES", 32)
    monkeypatch.setattr(static_hints, "MAX_HINT_BYTES", len("a.py:1 F821"))
    monkeypatch.setattr(shutil, "which", lambda name: name)

    def scan(binary, paths, root):
        assert paths == ["input-000.py", "input-001.py"]
        assert all((root / path).read_text() == "pass\n" for path in paths)
        return [(path, 1, "F821") for path in paths]

    monkeypatch.setattr(static_hints, "_ruff", scan)
    assert hints(tmp_path, patch, "ruff") == ["a.py:1 F821"]

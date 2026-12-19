"""Exercise the location-only map against immutable Git blobs."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

DAEMON = Path(__file__).resolve().parents[1] / "daemon"
sys.path.insert(0, str(DAEMON))
import context_map as cm  # noqa: E402

pytest.importorskip("tree_sitter_python")
pytest.importorskip("tree_sitter_typescript")
pytest.importorskip("tree_sitter")


def commit(repo, files):
    def git(*args):
        subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True)

    git("init", "-q")
    for name, body in files.items():
        file = repo / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(body)
    git("add", ".")
    git(
        "-c",
        "user.name=test",
        "-c",
        "user.email=t@example.org",
        "-c",
        "core.hooksPath=/dev/null",
        "commit",
        "-qm",
        "fixture",
    )


def diff(name, line):
    return (
        f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n"
        f"@@ -{line} +{line} @@\n-before\n+after\n"
    )


def test_changed_function_links_to_calls_tests_and_callees_without_source(tmp_path):
    commit(
        tmp_path,
        {
            "src/work.ts": "export function charge() {\n  return fee('private_marker');\n}\n",
            "src/fee.ts": "export const fee = (id: string) => id;\n",
            "page.tsx": "function Page() {\n return charge();\n}\n",
            "unit/work.test.ts": "test('fee', () => charge());\n",
            "other.py": "charge()\n",
            "note.ts": "// charge()\nconst text = 'charge()';\n",
        },
    )
    patch = diff("src/work.ts", 2)
    result = cm.build_map(tmp_path, patch)
    assert result == cm.build_map(tmp_path, patch)
    assert json.loads(result) == [
        {
            "symbol": "charge",
            "at": "src/work.ts:1",
            "callers": ["page.tsx:2"],
            "tests": ["unit/work.test.ts:1"],
            "callees": {"fee": "src/fee.ts:1"},
        }
    ]
    assert "private_marker" not in result


def test_only_regular_tracked_head_blobs_are_eligible(tmp_path):
    (tmp_path / "linked.py").symlink_to("caller.py")
    commit(
        tmp_path,
        {
            "lib.py": "def compute():\n    return 1\n",
            "caller.py": "compute()\n",
            ".pr-review-private.py": "compute()\n",
            "binary.py": "compute()\0",
            "too_big.py": "compute()\n#" + "a" * cm.MAX_FILE_BYTES,
        },
    )
    (tmp_path / "caller.py").write_text("pass\n")
    (tmp_path / "untracked.py").write_text("compute()\n")
    assert json.loads(cm.build_map(tmp_path, diff("lib.py", 2))) == [
        {"symbol": "compute", "at": "lib.py:1", "callers": ["caller.py:1"]}
    ]


def test_ambiguous_definitions_and_unrelated_paths_do_not_create_edges(tmp_path):
    commit(
        tmp_path,
        {
            "main.py": "def update():\n    return lookup()\n",
            "other.py": "def lookup(): pass\ndef update(): pass\n",
            "api.py": "def lookup(): pass\nupdate()\n",
        },
    )
    assert cm.build_map(tmp_path, diff("main.py", 2)) == ""
    assert cm.build_map(tmp_path, diff("../main.py", 2)) == ""
    assert cm.build_map(tmp_path, diff("readme.md", 2)) == ""


def test_nested_calls_belong_to_the_inner_function_and_recursion_is_omitted(tmp_path):
    commit(
        tmp_path,
        {
            "lib.py": "def outer():\n    def inner():\n        inner()\n        helper()\n",
            "util.py": "def helper(): pass\n",
        },
    )
    assert json.loads(cm.build_map(tmp_path, diff("lib.py", 4))) == [
        {"symbol": "inner", "at": "lib.py:2", "callees": {"helper": "util.py:1"}}
    ]


def test_oversized_tree_is_rejected_before_reading_blobs(tmp_path, monkeypatch):
    commit(tmp_path, {"lib.py": "def work(): pass\n"})
    monkeypatch.setattr(cm, "MAX_TREE_BYTES", 10)
    with pytest.raises(ValueError, match="tree exceeds"):
        cm.build_map(tmp_path, diff("lib.py", 1))


def test_large_result_is_capped_on_complete_records(tmp_path, monkeypatch):
    commit(
        tmp_path,
        {
            "lib.py": "".join(f"def compute{i}(): return 1\n" for i in range(80)),
            "calls.py": "".join(f"compute{i}()\n" for i in range(80)),
        },
    )
    monkeypatch.setattr(cm, "MAX_MAP_BYTES", 240)
    patch = diff("lib.py", 1).replace("+1 @@", "+1,80 @@") + "+more\n" * 79
    result = cm.build_map(tmp_path, patch)
    assert len(result.encode()) <= 240
    assert 0 < len(json.loads(result)) < 80


@pytest.mark.parametrize(
    ("dry", "flag", "has_repo", "expected"),
    [
        (False, "1", True, False),
        (True, "0", True, False),
        (True, "1", False, False),
        (True, "1", True, True),
    ],
)
def test_only_opted_in_dry_runs_share_locations_when_available(
    tmp_path, monkeypatch, dry, flag, has_repo, expected
):
    from test_review_check_outcome import _run_review

    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=":")
    monkeypatch.setenv("PRA_CONTEXT_MAP", flag)
    if has_repo:
        commit(
            tmp_path,
            {
                "src/main.py": "\n" * 40 + "def refresh(row):\n    show(row)\n",
                "caller.py": "refresh(row)\n",
            },
        )
    result = _run_review(tmp_path, "codex", "council", dry_run=dry)
    assert result.returncode == 0, result.stderr
    name = ".pr-review-context.json"
    assert (tmp_path / name).exists() is expected
    for prompt in ("finder-input", "verifier-input"):
        text = (tmp_path / prompt).read_text()
        assert (name in text) is expected
        assert "caller.py" not in text
    if expected:
        assert json.loads((tmp_path / name).read_text()) == [
            {"symbol": "refresh", "at": "src/main.py:41", "callers": ["caller.py:1"]}
        ]

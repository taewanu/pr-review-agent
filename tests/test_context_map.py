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
    assert json.loads(cm.build_map(tmp_path, patch, select=True))["selected"] == {}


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


def test_direct_relative_imports_resolve_aliases_and_suppress_external_names(tmp_path):
    commit(
        tmp_path,
        {
            "src/work.ts": (
                "import { fee as localFee } from './fee'\n"
                "import { fee } from 'external'\n"
                "export function charge() { localFee(); fee() }\n"
            ),
            "src/fee.ts": "export function fee() {}\n",
            "src/duplicate.ts": "export function charge() {}\n",
            "src/page.ts": (
                "import { charge as run } from './work'\n"
                "import { charge } from 'external'\n"
                "run(); charge()\n"
            ),
        },
    )
    assert json.loads(cm.build_map(tmp_path, diff("src/work.ts", 3))) == [
        {
            "symbol": "charge",
            "at": "src/work.ts:3",
            "callers": ["src/page.ts:3"],
            "callees": {"localFee": "src/fee.ts:1"},
        }
    ]


def test_python_direct_imports_resolve_aliases_and_omit_ambiguous_modules(tmp_path):
    commit(
        tmp_path,
        {
            "pkg/work.py": "from .fee import fee as cost\ndef charge(): return cost()\n",
            "pkg/fee.py": "def fee(): pass\n",
            "pkg/page.py": "from .work import charge as run\nrun()\n",
            "pkg/ambiguous.ts": "import { fee } from './shared'; fee()\n",
            "pkg/shared.ts": "export function fee() {}\n",
            "pkg/shared.js": "export function fee() {}\n",
        },
    )
    assert json.loads(cm.build_map(tmp_path, diff("pkg/work.py", 2))) == [
        {
            "symbol": "charge",
            "at": "pkg/work.py:2",
            "callers": ["pkg/page.py:2"],
            "callees": {"cost": "pkg/fee.py:1"},
        }
    ]
    assert cm.build_map(tmp_path, diff("pkg/shared.ts", 1)) == ""


@pytest.mark.parametrize(
    "hunk",
    ["@@ -2 +1,0 @@\n-    guard()\n", "@@ -1,3 +1,2 @@\n def work():\n-    guard()\n     save()\n"],
)
def test_deletion_inside_a_surviving_function_keeps_its_callers(tmp_path, hunk):
    commit(tmp_path, {"lib.py": "def work():\n    save()\n", "caller.py": "work()\n"})
    header = "diff --git a/lib.py b/lib.py\n--- a/lib.py\n+++ b/lib.py\n"
    assert json.loads(cm.build_map(tmp_path, header + hunk)) == [
        {"symbol": "work", "at": "lib.py:1", "callers": ["caller.py:1"]}
    ]
    assert not cm.build_map(tmp_path, header + "@@ -1 +0,0 @@\n-# header\n")


@pytest.mark.parametrize("extension", ["ts", "tsx"])
def test_runtime_js_specifier_points_to_unique_typescript_source(tmp_path, extension):
    path = "ui/work." + extension
    commit(
        tmp_path,
        {
            path: "export function work() {}\n",
            "ui/page.ts": "import { work as invoke } from './work.js'\ninvoke()\n",
        },
    )
    assert json.loads(cm.build_map(tmp_path, diff(path, 1))) == [
        {"symbol": "work", "at": path + ":1", "callers": ["ui/page.ts:2"]}
    ]


def test_sibling_import_and_decorator_only_edit_keep_the_caller(tmp_path):
    commit(
        tmp_path,
        {
            "src/work.py": "@cache\ndef work(): return 1\n",
            "src/run.py": "from work import work as invoke\ninvoke()\n",
        },
    )
    assert json.loads(cm.build_map(tmp_path, diff("src/work.py", 1))) == [
        {"symbol": "work", "at": "src/work.py:2", "callers": ["src/run.py:2"]}
    ]


def test_ambiguous_module_roots_and_source_extensions_omit_import_edges(tmp_path):
    commit(
        tmp_path,
        {
            "work.py": "def work(): pass\n",
            "src/work.py": "def work(): pass\n",
            "src/run.py": "from work import work\nwork()\n",
            "ui/work.ts": "export function work() {}\n",
            "ui/work.js": "export function work() {}\n",
            "ui/run.ts": "import { work } from './work.js'\nwork()\n",
        },
    )
    for path in ("work.py", "src/work.py", "ui/work.ts", "ui/work.js"):
        assert cm.build_map(tmp_path, diff(path, 1)) == ""


def test_decorator_expression_runs_in_the_enclosing_scope(tmp_path):
    commit(
        tmp_path,
        {
            "src.py": "def outer():\n    @decorate()\n    def inner(): pass\n    inner()\n",
            "lib.py": "def decorate(): pass\n",
        },
    )
    outer, inner = json.loads(cm.build_map(tmp_path, diff("src.py", 2)))
    assert outer["callees"] == {"decorate": "lib.py:1", "inner": "src.py:3"}
    assert inner == {"symbol": "inner", "at": "src.py:3", "callers": ["src.py:4"]}


def test_package_absolute_import_does_not_resolve_to_a_sibling(tmp_path):
    commit(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/lib.py": "def work(): pass\n",
            "pkg/run.py": "from lib import work\nwork()\n",
            "bin/logging.py": "def getLogger(): pass\n",
            "bin/run.py": "from logging import getLogger\ngetLogger()\n",
        },
    )
    assert not cm.build_map(tmp_path, diff("pkg/lib.py", 1))
    assert not cm.build_map(tmp_path, diff("bin/logging.py", 1))


def test_directory_imports_resolve_through_the_index_module(tmp_path):
    commit(
        tmp_path,
        {
            "index.ts": "export function work() {}\n",
            "page.ts": "import {work} from '.'\nwork()\n",
            "lib/view.ts": "import {work} from '..'\nwork()\n",
        },
    )
    assert json.loads(cm.build_map(tmp_path, diff("index.ts", 1)))[0]["callers"] == [
        "lib/view.ts:2",
        "page.ts:2",
    ]


def test_package_entry_blocks_implicit_index_but_keeps_explicit_imports(tmp_path):
    commit(
        tmp_path,
        {
            "lib/package.json": '{"main":"./entry.js"}',
            "lib/entry.js": "export function work() {}\n",
            "lib/index.ts": "export function work() {}\n",
            "lib/view.ts": "import {work} from '.'\nwork()\n",
            "page.ts": "import {work} from './lib'\nwork()\n",
            "explicit.ts": "import {work} from './lib/index'\nwork()\n",
        },
    )
    assert json.loads(cm.build_map(tmp_path, diff("lib/index.ts", 1))) == [
        {"symbol": "work", "at": "lib/index.ts:1", "callers": ["explicit.ts:2"]}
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


def test_selection_prioritizes_imported_callers_outside_diff_before_map_truncation(
    tmp_path, monkeypatch
):
    commit(
        tmp_path,
        {
            "api.ts": "".join(f"export function run{i}() {{}}\n" for i in range(6)),
            "loose.ts": "run0()\n",
            "tests/api.ts": "import {run1} from '../api'\nrun1()\n",
            "client.ts": "import {run2 as call, run3, run4, run5} from './api'\n"
            "call()\ncall()\nrun3()\nrun3()\nrun4()\nrun5()\n",
        },
    )
    patch = diff("api.ts", 1).replace("+1 @@", "+1,6 @@") + "+more\n" * 5
    patch += diff("client.ts", 2).replace("+2 @@", "+2,2 @@") + " call()\n"
    monkeypatch.setattr(cm, "MAX_MAP_BYTES", 100)
    result = json.loads(cm.build_map(tmp_path, patch, select=True))
    assert result["map"] == json.loads(cm.build_map(tmp_path, patch))
    assert result["selected"] == {
        "caller": {
            "client.ts": {
                "4": ["run3", "api.ts:4"],
                "6": ["run4", "api.ts:5"],
                "7": ["run5", "api.ts:6"],
            }
        },
        "test": {"tests/api.ts": {"2": ["run1", "api.ts:2"]}},
    }


def test_code_finder_keeps_short_link_when_no_index_record_fits(tmp_path, monkeypatch):
    from test_review_check_outcome import _run_review

    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=":")
    monkeypatch.setenv("PRA_CONTEXT_MAP", "select")
    caller = "from src.main import refresh\nrefresh(1)\n"
    # Six long paths fit the scan's path limit but exceed the index budget after JSON escaping.
    long_name = "\U00010300" * 56
    files = {
        f"{prefix}{letter}{long_name}.py": caller for prefix in ("", "tests/") for letter in "abc"
    }
    files["src/main.py"] = "\n" * 40 + "def refresh(row):\n    show(row)\n"
    files["short.py"] = caller
    commit(tmp_path, files)
    result = _run_review(tmp_path, "codex", "council", dry_run=True)
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / ".pr-review-context.json").exists()
    for prompt in ("finder-input", "verifier-input"):
        text = (tmp_path / prompt).read_text()
        assert ".pr-review-context.json" not in text
        assert ('"short.py":{"2":["refresh","src/main.py:41"]}' in text) is (
            prompt == "finder-input"
        )


def test_selection_skips_oversized_links_and_repeated_locations(monkeypatch):
    monkeypatch.setattr(cm, "MAX_SELECTION_BYTES", 140)
    selected = cm._select_callers(
        [
            (False, "api.py:1", "a", "x" * 120, 1),
            (True, "api.py:2", "b", "test.py", 2),
            (True, "api.py:3", "c", "test.py", 2),
        ],
        "",
    )
    assert selected == {"test": {"test.py": {2: ["b", "api.py:2"]}}}


def test_rank_counts_distinct_changed_functions_outside_the_diff(monkeypatch):
    links = [
        (False, "api.py:1", "a", "a.py", 1),
        (False, "api.py:1", "a", "a.py", 2),
        (False, "api.py:2", "b", "a.py", 3),
        (False, "api.py:1", "a", "shared.py", 2),
        (False, "api.py:2", "b", "shared.py", 5),
        (True, "api.py:3", "c", "test.py", 1),
    ]
    expected = {"caller": {"shared.py": {2: ["a", "api.py:1"], 5: ["b", "api.py:2"]}}}
    budget = len(json.dumps(expected, separators=(",", ":")))
    monkeypatch.setattr(cm, "MAX_SELECTION_BYTES", budget)
    assert cm._select_callers(links, diff("a.py", 3)) == expected
    assert cm._select_callers(links[::-1], diff("a.py", 3)) == expected
    monkeypatch.setattr(cm, "MAX_SELECTION_BYTES", budget - 1)
    assert cm._select_callers(links, diff("a.py", 3)) == {
        "caller": {"shared.py": {2: ["a", "api.py:1"]}}
    }


@pytest.mark.parametrize(
    ("dry", "flag", "has_repo", "expected"),
    [
        (False, "1", True, True),
        (False, "0", True, False),
        (True, "0", True, False),
        (True, "1", False, False),
        (True, "1", True, True),
        (True, "select", True, True),
        (False, "select", True, True),
        (True, "select", False, False),
        (True, "serena", True, True),
        (False, "serena", True, True),
        (True, "serena", False, False),
    ],
)
def test_only_opted_in_reviews_share_locations_when_available(
    tmp_path, monkeypatch, dry, flag, has_repo, expected
):
    from test_review_check_outcome import _run_review

    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=":")
    monkeypatch.setenv("PRA_CONTEXT_MAP", flag)
    if flag == "serena":
        monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    if has_repo:
        commit(
            tmp_path,
            {
                "src/main.py": "\n" * 40 + "def refresh(row):\n    show(row)\n",
                "caller.py": "from src.main import refresh as update\nupdate('private value')\n",
            },
        )
    result = _run_review(tmp_path, "codex", "council", dry_run=dry)
    assert result.returncode == 0, result.stderr
    name = ".pr-review-context.json"
    assert (tmp_path / name).exists() is expected
    for prompt in ("finder-input", "verifier-input"):
        text = (tmp_path / prompt).read_text()
        assert (name in text) is expected
        show = flag in ("select", "serena") and expected and prompt == "finder-input"
        assert ('"caller.py":{"2":["refresh","src/main.py:41"]}' in text) is show
        assert "private value" not in text
    if expected:
        assert json.loads((tmp_path / name).read_text()) == [
            {"symbol": "refresh", "at": "src/main.py:41", "callers": ["caller.py:2"]}
        ]


def test_serena_merges_calls_without_exporting_project_settings(tmp_path, monkeypatch):
    import serena_context as sc

    commit(
        tmp_path,
        {
            "lib/api.py": "def run(): pass\n",
            "alias.py": "from lib.api import run as go\ngo()\n",
            "client.py": "from lib import api\napi.run()\n",
            "tests/test_api.py": "from lib import api\n" + "api.run()\n" * 7,
            "pyrightconfig.json": "untrusted",
            ".serena/project.yml": "untrusted",
            ".hidden/setup.py": "untrusted",
        },
    )
    caller = tmp_path / "client.py"
    caller.write_text("worktree edit")
    monkeypatch.setenv("PRA_SERENA_PATHS", "lib:../outside:/tmp:missing")

    def lookup(home, root, queries):
        assert home != tmp_path
        assert queries == [("lib/api.py", 1)]
        assert not (root / ".serena").exists()
        assert not (root / ".hidden").exists()
        assert "api.run()" in (root / "client.py").read_text()
        assert json.loads((root / "pyrightconfig.json").read_text()) == {"extraPaths": ["lib"]}
        return [
            [("client.py", 2), ("outside.py", 1)] + [("tests/test_api.py", i) for i in range(2, 9)]
        ]

    monkeypatch.setattr(sc, "_run", lookup)
    patch = diff("lib/api.py", 1)
    result = json.loads(cm.build_map(tmp_path, patch, select=True, serena=True))
    record = result["map"][0]
    assert record["callers"] == ["client.py:2", "alias.py:2"]
    assert len(record["tests"]) == 7
    assert result["selected"] == {"caller": {"alias.py": {"2": ["run", "lib/api.py:1"]}}}
    monkeypatch.setattr(cm, "MAX_MAP_BYTES", 180)
    small = cm.build_map(tmp_path, patch, serena=True)
    assert len(small.encode()) <= 180
    assert "client.py:2" in small


def test_serena_matches_call_columns_and_skips_imports_and_values(tmp_path):
    import serena_context as sc

    file = tmp_path / "caller.py"
    file.write_text(
        "from lib import run\nasync def update():\n    label='🌿'; lib.run(); value=run\n"
    )
    definitions, calls = sc._positions(file)
    assert definitions == {2: (1, 10)}
    assert calls == {(2, 20)}


@pytest.mark.parametrize("error", [ValueError(), OSError(), subprocess.TimeoutExpired("worker", 6)])
def test_lookup_failure_preserves_local_callers(tmp_path, monkeypatch, error):
    import serena_context as sc

    commit(tmp_path, {"api.py": "def run(): pass\n", "client.py": "from api import run\nrun()\n"})
    patch = diff("api.py", 1)

    def fail(*args):
        raise error

    monkeypatch.setattr(sc, "_run", fail)
    expected = cm.build_map(tmp_path, patch, select=True)
    assert expected and cm.build_map(tmp_path, patch, select=True, serena=True) == expected


def test_partial_results_keep_name_based_test_candidates(tmp_path, monkeypatch):
    import serena_context as sc

    commit(
        tmp_path,
        {
            "lib/api.py": "def run(): pass\nrun()\n",
            "tests/test_api.py": "import api\napi.run()\n",
        },
    )
    monkeypatch.setattr(sc, "_run", lambda *_: [[("lib/api.py", 2)]])
    record = json.loads(cm.build_map(tmp_path, diff("lib/api.py", 1), serena=True))[0]
    assert record["callers"] == ["lib/api.py:2"]
    assert record["tests"] == ["tests/test_api.py:2"]


def test_installed_serena_locates_module_call_despite_an_unrelated_same_name(tmp_path, monkeypatch):
    import shutil

    from test_review_check_outcome import _run_review

    tools = Path.home() / ".local/share/pr-review-agent/serena"
    if not (
        (tools / "venv/bin/python").is_file()
        and (tools / "node_modules/pyright/langserver.index.js").is_file()
        and shutil.which("node")
    ):
        pytest.skip("requires the optional Serena and Pyright installation")
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=":")
    monkeypatch.setenv("PRA_CONTEXT_MAP", "serena")
    monkeypatch.setenv("PRA_SERENA_PATHS", "src")
    commit(
        tmp_path,
        {
            "src/main.py": "\n" * 40 + "def refresh(row):\n    return row\n",
            "client.py": "import main\nmain.refresh('private value')\n",
            "unrelated.py": "def refresh(row): pass\nrefresh(1)\n",
        },
    )
    result = _run_review(tmp_path, "codex", "council", dry_run=True)
    assert result.returncode == 0, result.stderr
    record = json.loads((tmp_path / ".pr-review-context.json").read_text())[0]
    assert record["callers"] == ["client.py:2"]
    for name in ("finder-input", "verifier-input"):
        prompt = (tmp_path / name).read_text()
        assert ("client.py" in prompt) == (name == "finder-input")
        assert "private value" not in prompt

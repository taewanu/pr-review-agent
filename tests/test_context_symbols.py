import sys
from pathlib import Path

import pytest

pytest.importorskip("tree_sitter")
pytest.importorskip("tree_sitter_python")
pytest.importorskip("tree_sitter_typescript")
pytest.importorskip("tree_sitter_bash")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "daemon"))
from context_symbols import analyze, language  # noqa: E402


def symbols(lang, source):
    definitions, calls, _, _ = analyze(lang, source)
    return [(item.name, item.start, item.end) for item in definitions], calls


def imports(lang, source):
    return analyze(lang, source)[2]


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/main.py", "python"),
        ("src/main.ts", "typescript"),
        ("src/main.js", "typescript"),
        ("src/main.tsx", "tsx"),
        ("src/main.jsx", "tsx"),
        ("bin/run.sh", "bash"),
        ("bin/run.bash", "bash"),
        ("README.md", None),
    ],
)
def test_language(path, expected):
    assert language(path) == expected


def test_python_symbols_include_nested_methods_and_attribute_calls():
    source = b"""def outer():
    helper()
    class Inner:
        def method(self):
            self.save()
"""

    assert symbols("python", source) == (
        [("outer", 1, 5), ("method", 4, 5)],
        [("helper", 2), ("save", 5)],
    )


@pytest.mark.parametrize("lang", ["typescript", "tsx"])
def test_typescript_symbols_include_methods_arrows_and_member_calls(lang):
    source = b"""function top() {
  api.load()
}
class Store {
  save() { top() }
}
const render = () => client.render()
const { skipped } = factory
"""

    assert symbols(lang, source) == (
        [("top", 1, 3), ("save", 5, 5), ("render", 7, 7)],
        [("load", 2), ("top", 5), ("render", 7)],
    )


def test_jsx_uses_component_names_and_skips_html_tags():
    assert symbols("tsx", b"const App = () => <div><Card /><Panel></Panel></div>") == (
        [("App", 1, 1)],
        [("Card", 1), ("Panel", 1)],
    )


def test_bash_symbols_include_functions_and_static_commands():
    source = b"""build() {
  compile target
}
function deploy {
  build
  $HOOK
}
"""

    assert symbols("bash", source) == (
        [("build", 1, 3), ("deploy", 4, 7)],
        [("compile", 2), ("build", 5)],
    )


def test_dynamic_names_and_malformed_files_are_skipped_safely():
    assert symbols("typescript", b"const {run} = service; obj[key]();") == ([], [])
    assert symbols("python", b"def broken(\n") == ([], [])
    assert symbols("unknown", b"anything()") == ([], [])


def test_named_imports_include_aliases_but_not_defaults_or_namespaces():
    assert imports(
        "typescript",
        b'import Main, { fee as cost, tax } from "./fee"; import * as util from "./util";',
    ) == [("cost", "fee", "./fee"), ("tax", "tax", "./fee")]
    assert imports("python", b"from .fee import fee as cost, tax\nimport util as other\n") == [
        ("cost", "fee", ".fee"),
        ("tax", "tax", ".fee"),
    ]


@pytest.mark.parametrize(
    ("lang", "source"),
    [
        ("python", b"from lib import run\nobj.run()\nrun()"),
        ("typescript", b"import {run} from './lib'\nobj.run()\nrun()"),
    ],
)
def test_member_calls_do_not_resolve_to_imported_functions(lang, source):
    assert analyze(lang, source)[1] == [("run", 3)]


def test_analysis_records_all_import_bindings_in_one_result():
    definitions, calls, named, bindings = analyze(
        "typescript",
        b'import Main, { fee as cost } from "external"; import * as util from "./util"; cost();',
    )
    assert definitions == []
    assert calls == [("cost", 1)]
    assert named == [("cost", "fee", "external")]
    assert bindings == {"Main", "cost", "util"}

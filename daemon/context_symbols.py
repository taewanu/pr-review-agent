from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field
from functools import cache
from pathlib import PurePath
from typing import NamedTuple

_TS_LANGS = {"typescript", "tsx"}


@dataclass
class Positions:
    definitions: dict[tuple[int, str], tuple[int, int]] = field(default_factory=dict)
    calls: set[tuple[int, int]] = field(default_factory=set)


class Definition(NamedTuple):
    name: str
    start: int
    end: int
    selection_start: int


def language(path: str) -> str | None:
    suffix = PurePath(path).suffix.lower()
    if suffix == ".py":
        return "python"
    if suffix in {".ts", ".js", ".mjs", ".cjs"}:
        return "typescript"
    if suffix in {".tsx", ".jsx"}:
        return "tsx"
    if suffix in {".sh", ".bash"}:
        return "bash"
    return None


@cache
def _parser(lang: str):
    from tree_sitter import Language, Parser

    if lang == "python":
        import tree_sitter_python as grammar

        capsule = grammar.language()
    elif lang == "bash":
        import tree_sitter_bash as grammar

        capsule = grammar.language()
    elif lang in _TS_LANGS:
        import tree_sitter_typescript as grammar

        capsule = grammar.language_tsx() if lang == "tsx" else grammar.language_typescript()
    else:
        raise ValueError(f"unsupported language: {lang}")
    return Parser(Language(capsule))


def _walk(root):
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


def _name(node, field: str, types: set[str]) -> str | None:
    child = node.child_by_field_name(field)
    if child is None or child.type not in types:
        return None
    return child.text.decode("utf-8", "replace")


def analyze(lang: str, source: bytes, *, positions: Positions | None = None):
    if lang not in {"python", "typescript", "tsx", "bash"}:
        return [], [], [], set()
    root = _parser(lang).parse(source).root_node
    if root.has_error and positions is None:
        return [], [], [], set()

    # Reading native Point objects can crash on large trees, so map byte offsets instead.
    newlines = [i for i, byte in enumerate(source) if byte == 10]

    def line(offset):
        return bisect_left(newlines, offset) + 1

    def coordinate(token):
        # LSP columns count UTF-16 units, while Tree-sitter returns byte offsets.
        offset = token.start_byte
        row = line(offset) - 1
        prefix = source[newlines[row - 1] + 1 if row else 0 : offset]
        return row, len(prefix.decode("utf-8", "replace").encode("utf-16-le")) // 2

    definitions: list[Definition] = []
    calls = []
    found_imports: list[tuple[str, str, str]] = []
    imported_bindings = set()
    for node in _walk(root):
        if lang == "python" and node.type in {"import_from_statement", "import_statement"}:
            module = node.child_by_field_name("module_name")
            module_name = module.text.decode("utf-8", "replace") if module else None
            for item in node.children_by_field_name("name"):
                if item.type == "aliased_import":
                    imported = _name(item, "name", {"dotted_name"})
                    local = _name(item, "alias", {"identifier"})
                else:
                    imported = item.text.decode("utf-8", "replace")
                    local = imported.split(".", 1)[0] if item.type == "dotted_name" else None
                if local:
                    imported_bindings.add(local)
                if module_name and local and imported and "." not in imported:
                    found_imports.append((local, imported, module_name))
        elif lang in _TS_LANGS and node.type == "import_statement":
            source_node = node.child_by_field_name("source")
            clause = next(
                (child for child in node.named_children if child.type == "import_clause"), None
            )
            fragment = (
                next(
                    (
                        child
                        for child in source_node.named_children
                        if child.type == "string_fragment"
                    ),
                    None,
                )
                if source_node
                else None
            )
            module_name = fragment.text.decode("utf-8", "replace") if fragment else None
            if clause:
                for child in clause.named_children:
                    if child.type == "identifier":
                        imported_bindings.add(child.text.decode("utf-8", "replace"))
                    elif child.type == "namespace_import" and child.named_child_count:
                        imported_bindings.add(child.named_child(0).text.decode("utf-8", "replace"))
                for item in _walk(clause):
                    if item.type != "import_specifier":
                        continue
                    imported = _name(item, "name", {"identifier"})
                    local = _name(item, "alias", {"identifier"}) or imported
                    if local:
                        imported_bindings.add(local)
                    if module_name and local and imported:
                        found_imports.append((local, imported, module_name))

        name = None
        if lang == "python" and node.type == "function_definition":
            name = _name(node, "name", {"identifier"})
        elif lang == "bash" and node.type == "function_definition":
            name = _name(node, "name", {"word"})
        elif lang in _TS_LANGS and node.type in {
            "function_declaration",
            "method_definition",
        }:
            name = _name(
                node,
                "name",
                {"identifier", "property_identifier", "private_property_identifier"},
            )
        elif lang in _TS_LANGS and node.type == "variable_declarator":
            value = node.child_by_field_name("value")
            if value is not None and value.type in {
                "arrow_function",
                "function",
                "function_expression",
            }:
                name = _name(node, "name", {"identifier"})
        if name:
            start = line(node.start_byte)
            selection_start = start
            if lang == "python" and node.parent and node.parent.type == "decorated_definition":
                selection_start = line(node.parent.start_byte)
            if positions is not None and not root.has_error:
                positions.definitions[start, name] = coordinate(node.child_by_field_name("name"))
            definitions.append(Definition(name, start, line(node.end_byte - 1), selection_start))

        call_name = None
        member = False
        if lang == "python" and node.type == "call":
            function = node.child_by_field_name("function")
            if function is not None and function.type == "identifier":
                call_name = function.text.decode("utf-8", "replace")
            elif function is not None and function.type == "attribute":
                member = True
                call_name = _name(function, "attribute", {"identifier"})
        elif lang == "tsx" and node.type in {"jsx_opening_element", "jsx_self_closing_element"}:
            component = _name(node, "name", {"identifier"})
            if component and component[0].isupper():
                call_name = component
        elif lang in _TS_LANGS and node.type == "call_expression":
            function = node.child_by_field_name("function")
            if function is not None and function.type == "identifier":
                call_name = function.text.decode("utf-8", "replace")
            elif function is not None and function.type == "member_expression":
                member = True
                call_name = _name(
                    function,
                    "property",
                    {"identifier", "property_identifier", "private_property_identifier"},
                )
        elif lang == "bash" and node.type == "command":
            command = node.child_by_field_name("name")
            if command is not None and command.type == "command_name":
                child = command.named_child(0)
                if child is not None and child.type == "word":
                    call_name = child.text.decode("utf-8", "replace")
        if call_name:
            if positions is not None and lang != "bash" and not node.has_error:
                token = node.child_by_field_name(
                    "name" if node.type.startswith("jsx_") else "function"
                )
                if member:
                    token = token.child_by_field_name(
                        "attribute" if lang == "python" else "property"
                    )
                positions.calls.add(coordinate(token))
            calls.append((call_name, line(node.start_byte), member))
    # Keep intact call coordinates for LSP matches when another subtree failed to parse.
    if root.has_error:
        return [], [], [], set()
    # A method cannot reference a same-named import through its receiver.
    references = [
        (name, row) for name, row, member in calls if not member or name not in imported_bindings
    ]
    return definitions, references, found_imports, imported_bindings

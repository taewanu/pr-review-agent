from __future__ import annotations

from bisect import bisect_left
from functools import cache
from pathlib import PurePath

_TS_LANGS = {"typescript", "tsx"}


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


def symbols(lang: str, source: bytes) -> tuple[list[tuple[str, int, int]], list[tuple[str, int]]]:
    if lang not in {"python", "typescript", "tsx", "bash"}:
        return [], []
    root = _parser(lang).parse(source).root_node
    if root.has_error:
        return [], []

    # Reading native Point objects can crash on large trees, so map byte offsets instead.
    newlines = [i for i, byte in enumerate(source) if byte == 10]

    def line(offset):
        return bisect_left(newlines, offset) + 1

    definitions: list[tuple[str, int, int]] = []
    calls: list[tuple[str, int]] = []
    for node in _walk(root):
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
            definitions.append((name, line(node.start_byte), line(node.end_byte - 1)))

        call_name = None
        if lang == "python" and node.type == "call":
            function = node.child_by_field_name("function")
            if function is not None and function.type == "identifier":
                call_name = function.text.decode("utf-8", "replace")
            elif function is not None and function.type == "attribute":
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
            calls.append((call_name, line(node.start_byte)))
    return definitions, calls

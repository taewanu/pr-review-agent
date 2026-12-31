"""Expose bounded review reads over MCP stdio."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

sys.path.insert(0, str(Path(__file__).resolve().parent))

import review_budget  # noqa: E402
from caller_locations import caller_path  # noqa: E402
from review_tools import ReviewTools  # noqa: E402

ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)

INCOMPLETE_WARNINGS = {
    "byte_limit": "Review incomplete: the shared text budget is exhausted.",
    "call_limit": "Review incomplete: the shared call budget is exhausted.",
    "invalid_request": "Review incomplete: the request was rejected.",
    "source_unavailable": "Review incomplete: the reviewed source was unavailable.",
    "truncated": "Review incomplete: the source result was truncated.",
}


def build_server(state: Path, tools: ReviewTools, role: str, patch_mode: str) -> FastMCP:
    server = FastMCP("bounded-pr-review")

    def call(tool: str, **args: Any) -> str:
        result = review_budget.run(state, tools, role, tool, **args)
        if not isinstance(result, dict) or not isinstance(result.get("text"), str):
            raise RuntimeError("review budget returned an invalid result")
        if result.get("limited"):
            return (
                "Optional lookup unavailable. Stop optional tool calls. Finish the required JSON "
                "using only complete evidence. Omit or drop claims you cannot verify.\n"
            )
        if result.get("incomplete") or result.get("truncated"):
            warning = INCOMPLETE_WARNINGS.get(
                result.get("reason"), "Review incomplete: the bounded result is partial."
            )
            text = result["text"]
            if text and not text.endswith("\n"):
                text += "\n"
            return f"{text}{warning}\n"
        return result["text"]

    @server.tool(annotations=ANNOTATIONS, structured_output=False)
    def file_read(path: str, start: int = 1, end: int | None = None) -> str:
        """Read a short line range at HEAD. Set start and end. Partial results are withheld."""
        return call("file_read", path=path, start=start, end=end)

    @server.tool(annotations=ANNOTATIONS, structured_output=False)
    def file_find(query: str) -> str:
        """Find paths by a nonempty literal substring. Use code_search for symbols."""
        return call("file_find", query=query)

    @server.tool(annotations=ANNOTATIONS, structured_output=False)
    def code_search(query: str) -> str:
        """Find a literal at HEAD. Long results list matching locations without line text."""
        return call("code_search", query=query)

    if tools.callers is not None:

        @server.tool(annotations=ANNOTATIONS, structured_output=False)
        def caller_locations(page: int = 1) -> str:
            """Read one page of precomputed caller locations. Follow the returned page marker."""
            return call("caller_locations", page=page)

    if patch_mode == "lookup":

        @server.tool(annotations=ANNOTATIONS, structured_output=False)
        def review_patch() -> str:
            """Read the complete numbered patch for this review."""
            return call("review_patch")

    if patch_mode == "per-file":

        @server.tool(annotations=ANNOTATIONS, structured_output=False)
        def file_read_diff(path: str) -> str:
            """Read a file's diff between the reviewed base and head commits."""
            return call("file_read_diff", path=path)

    return server


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Serve bounded review tools over MCP stdio")
    parser.add_argument("--repo", required=True, type=Path)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--base")
    source.add_argument("--diff", type=Path)
    parser.add_argument("--head", required=True)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--role", required=True)
    parser.add_argument(
        "--patch-mode", choices=("inline", "lookup", "per-file"), default="per-file"
    )
    args = parser.parse_args()
    if not args.repo.is_absolute():
        parser.error("--repo must be an absolute path")
    return args


def main() -> None:
    args = parse_args()
    callers = caller_path(args.state, args.repo, args.role)
    tools = ReviewTools(args.repo, args.base, args.head, diff=args.diff, callers=callers)
    status = review_budget.status(args.state)
    required = {"incomplete", "reason", "calls", "text_bytes"}
    if not isinstance(status, dict) or not required <= status.keys():
        raise RuntimeError("review budget status is invalid")
    if status["incomplete"]:
        raise RuntimeError(f"review budget is incomplete: {status['reason']}")
    build_server(args.state, tools, args.role, args.patch_mode).run(transport="stdio")


if __name__ == "__main__":
    main()

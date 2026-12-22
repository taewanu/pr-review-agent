from __future__ import annotations

import asyncio
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

pytest.importorskip("mcp.server.mcpserver")
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

DAEMON = Path(__file__).parents[1] / "daemon"
sys.path.insert(0, str(DAEMON))
import codex_exec  # noqa: E402
import review_budget  # noqa: E402


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    ).stdout.strip()


@pytest.fixture
def review(tmp_path: Path, monkeypatch) -> tuple[Path, Path, str, Path]:
    monkeypatch.setenv("PRA_MCP_PYTHON", sys.executable)
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "sample.txt").write_text("one\ntwo\n")
    (repo / "AGENTS.md").write_text("Repository convention")
    git(repo, "add", "sample.txt", "AGENTS.md")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "sample.txt").write_text("one\nchanged\nthree\n")
    git(repo, "commit", "-qam", "head")
    head = git(repo, "rev-parse", "HEAD")
    state = tmp_path / "budget.sqlite"
    diff = repo / "review.patch"
    diff.write_text(git(repo, "diff", base, head) + "\n")
    subprocess.run(
        [
            sys.executable,
            DAEMON / "review_budget.py",
            state,
            "--init",
            diff,
            "--numbered",
            diff,
            "--head",
            head,
        ],
        check=True,
    )
    assert "Repository convention" in state.with_suffix(".guides").read_text()
    return repo, diff, head, state


def parameters(repo: Path, diff: Path, head: str, state: Path) -> StdioServerParameters:
    flags = codex_exec.bounded_options(str(state), str(repo), str(diff), head, "code")
    config = tomllib.loads(flags[-1])["mcp_servers"]["review"]
    return StdioServerParameters(command=config["command"], args=config["args"])


def test_real_stdio_exposes_only_bounded_text_tools(review) -> None:
    repo, patch, head, state = review

    async def run() -> None:
        async with (
            stdio_client(parameters(repo, patch, head, state)) as streams,
            ClientSession(*streams) as session,
        ):
            await session.initialize()
            listed = await session.list_tools()
            assert {tool.name for tool in listed.tools} == {
                "file_read",
                "file_find",
                "code_search",
                "file_read_diff",
            }
            assert all(tool.annotations.read_only_hint for tool in listed.tools)
            assert all(not tool.annotations.destructive_hint for tool in listed.tools)
            assert all(tool.annotations.idempotent_hint for tool in listed.tools)
            assert all(not tool.annotations.open_world_hint for tool in listed.tools)

            found = await session.call_tool("file_find", {"query": "sample"})
            assert found.structured_content is None
            assert found.content[0].text == "sample.txt\n"
            diff = await session.call_tool("file_read_diff", {"path": "sample.txt"})
            assert "-two" in diff.content[0].text
            assert "+changed" in diff.content[0].text
            read = await session.call_tool(
                "file_read", {"path": "sample.txt", "start": 2, "end": 2}
            )
            assert read.content[0].text == "2: changed\n"
            search = await session.call_tool("code_search", {"query": "changed"})
            assert search.content[0].text == "sample.txt:2:changed\n"
            assert review_budget.status(state)["calls"] == 4

    asyncio.run(run())


def test_budget_failure_returns_fixed_incomplete_warning(review) -> None:
    repo, patch, head, state = review
    state = state.with_name("exhausted.sqlite")
    review_budget.create(state, max_calls=0, max_bytes=4096)

    async def run() -> None:
        async with (
            stdio_client(parameters(repo, patch, head, state)) as streams,
            ClientSession(*streams) as session,
        ):
            await session.initialize()
            result = await session.call_tool("file_read", {"path": "sample.txt"})
            assert result.content[0].text == (
                "Review incomplete: the shared call budget is exhausted.\n"
            )
            assert str(repo) not in result.content[0].text

    asyncio.run(run())


def test_byte_limit_warning_starts_on_its_own_line(review):
    repo, patch, head, state = review
    state = state.with_name("clipped.sqlite")
    review_budget.create(state, max_calls=1, max_bytes=4)

    async def run() -> None:
        async with (
            stdio_client(parameters(repo, patch, head, state)) as streams,
            ClientSession(*streams) as session,
        ):
            await session.initialize()
            result = await session.call_tool("file_read", {"path": "sample.txt"})
            assert result.content[0].text.startswith("1: o\nReview incomplete")

    asyncio.run(run())

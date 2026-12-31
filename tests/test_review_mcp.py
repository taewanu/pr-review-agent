from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

DAEMON = Path(__file__).parents[1] / "daemon"
sys.path.insert(0, str(DAEMON))
import codex_exec  # noqa: E402
import review_budget  # noqa: E402
import review_mcp_runtime  # noqa: E402
from anchor_findings import numbered_diff  # noqa: E402


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    ).stdout.strip()


@pytest.fixture
def review(tmp_path: Path, monkeypatch) -> tuple[Path, Path, str, Path]:
    monkeypatch.delenv("PRA_MCP_PYTHON", raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "sample.txt").write_text("one\ntwo\n")
    deleted = repo / "deleted.txt"
    deleted.write_text("removed source\n")
    (repo / "AGENTS.md").write_text("Repository convention")
    (repo / "templates").mkdir()
    template = repo / "templates" / ".env.example"
    template.write_text("PRA_MODE=old\n")
    git(repo, "add", "sample.txt", "AGENTS.md", str(template), str(deleted))
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "sample.txt").write_text("one\nchanged\nthree\n")
    template.write_text("PRA_MODE=new\n")
    deleted.unlink()
    git(repo, "commit", "-qam", "head")
    head = git(repo, "rev-parse", "HEAD")
    state = tmp_path / "budget.sqlite"
    diff = repo / "review.patch"
    diff.write_text(git(repo, "diff", base, head) + "\n")
    numbered = tmp_path / "numbered"
    numbered.write_text(numbered_diff(diff.read_text()))
    subprocess.run(
        [
            sys.executable,
            DAEMON / "review_budget.py",
            state,
            "--init",
            diff,
            "--numbered",
            numbered,
            "--head",
            head,
        ],
        check=True,
    )
    assert "Repository convention" in state.with_suffix(".guides").read_text()
    return repo, diff, head, state


@pytest.mark.parametrize("override", [None, "", "relative/python", "/explicit/python"])
@pytest.mark.parametrize("executable", [True, False])
def test_review_mcp_command_uses_checkout_python(tmp_path, monkeypatch, override, executable):
    checkout = tmp_path / "operator checkout"
    daemon = checkout / "daemon"
    daemon.mkdir(parents=True)
    venv_python = checkout / ".venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    if executable:
        venv_python.symlink_to(sys.executable)
    else:
        venv_python.touch(mode=0o644)
    target = tmp_path / "target checkout"
    target.mkdir()
    monkeypatch.chdir(target)
    monkeypatch.setattr(review_mcp_runtime, "__file__", str(daemon / "review_mcp_runtime.py"))
    if override is None:
        monkeypatch.delenv("PRA_MCP_PYTHON", raising=False)
    else:
        monkeypatch.setenv("PRA_MCP_PYTHON", override)
    if override == "relative/python":
        with pytest.raises(ValueError, match="must be an absolute path"):
            review_mcp_runtime.review_mcp_command()
    else:
        python = override or (str(venv_python) if executable else sys.executable)
        assert review_mcp_runtime.review_mcp_command() == [
            python,
            "-I",
            str(daemon / "review_mcp.py"),
        ]


def parameters(
    repo: Path,
    diff: Path,
    head: str,
    state: Path,
    mode: str = "per-file",
    role: str = "code",
) -> StdioServerParameters:
    flags = codex_exec.bounded_options(str(state), str(repo), str(diff), head, role, mode)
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
            assert all(tool.annotations.readOnlyHint for tool in listed.tools)
            assert all(not tool.annotations.destructiveHint for tool in listed.tools)
            assert all(tool.annotations.idempotentHint for tool in listed.tools)
            assert all(not tool.annotations.openWorldHint for tool in listed.tools)

            found = await session.call_tool("file_find", {"query": "sample"})
            assert found.structuredContent is None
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


def test_optional_call_limit_requests_a_final_payload(review) -> None:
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
            assert "Finish the required JSON" in result.content[0].text
            assert not review_budget.status(state)["incomplete"]
            assert str(repo) not in result.content[0].text

    asyncio.run(run())


def test_bounded_review_reads_the_public_env_template(review) -> None:
    repo, patch, head, state = review
    path = "templates/.env.example"

    async def run() -> None:
        async with (
            stdio_client(parameters(repo, patch, head, state)) as streams,
            ClientSession(*streams) as session,
        ):
            await session.initialize()
            read = await session.call_tool("file_read", {"path": path})
            assert read.content[0].text == "1: PRA_MODE=new\n"
            diff = await session.call_tool("file_read_diff", {"path": path})
            assert "-PRA_MODE=old\n+PRA_MODE=new\n" in diff.content[0].text
            assert not review_budget.status(state)["incomplete"]

    asyncio.run(run())


def test_deleted_file_does_not_interrupt_bounded_fix_checks(review) -> None:
    repo, patch, head, state = review

    async def run() -> None:
        async with (
            stdio_client(parameters(repo, patch, head, state, role="judge-fix")) as streams,
            ClientSession(*streams) as session,
        ):
            await session.initialize()
            missing = await session.call_tool("file_read", {"path": "deleted.txt"})
            assert missing.content[0].text == "File not found at HEAD.\n"
            read = await session.call_tool(
                "file_read", {"path": "sample.txt", "start": 2, "end": 2}
            )
            assert read.content[0].text == "2: changed\n"
            assert review_budget.status(state)["calls"] == 2
            assert not review_budget.status(state)["incomplete"]

            restricted = await session.call_tool("file_read", {"path": ".env"})
            assert restricted.content[0].text.startswith("Review incomplete:")
            assert review_budget.status(state)["reason"] == "invalid_request"

    asyncio.run(run())


def test_real_stdio_pages_caller_locations_through_the_shared_budget(review) -> None:
    repo, patch, head, state = review
    from context_map import _format_map

    locations = [f"src/client.py:{n}" for n in range(1, 1501)]
    records = [{"symbol": "run", "at": "src/lib.py:1", "callers": locations}]
    payload = json.loads(_format_map(records, True, None, state.with_suffix(".callers")))
    assert payload == {"map": [], "selected": [], "pages": 2}

    async def run() -> None:
        for role in ("code", "verifier-code"):
            report = review_budget.status(state)
            assert not review_budget.require_callers(state, [role], report, plan=True)["incomplete"]
            async with (
                stdio_client(parameters(repo, patch, head, state, role=role)) as streams,
                ClientSession(*streams) as session,
            ):
                await session.initialize()
                assert "caller_locations" in {t.name for t in (await session.list_tools()).tools}
                if role == "code":
                    for _ in range(4):
                        read = await session.call_tool("file_read", {"path": "sample.txt"})
                        assert "changed" in read.content[0].text
                    blocked = await session.call_tool("file_read", {"path": "sample.txt"})
                    assert blocked.content[0].text.startswith("Optional lookup unavailable.")
                    report = review_budget.status(state)
                    assert report["calls"] == 4 and not report["incomplete"]
                delivered = []
                for page in (1, 2):
                    result = await session.call_tool("caller_locations", {"page": page})
                    assert result.structuredContent is None
                    text = result.content[0].text
                    rows = json.loads(text.splitlines()[1])
                    delivered.extend(f"{path}:{n}" for _, _, _, path, lines in rows for n in lines)
                    current = review_budget.status(state)
                    assert current["calls"] == report["calls"] + 1
                    assert current["text_bytes"] == report["text_bytes"] + len(text.encode())
                    report = current
                    check = review_budget.require_callers(state, [role], report)
                    assert check.get("missing_callers", 0) == 2 - page
                assert delivered == locations

        async with (
            stdio_client(parameters(repo, patch, head, state, role="intent")) as streams,
            ClientSession(*streams) as session,
        ):
            await session.initialize()
            assert "caller_locations" not in {
                tool.name for tool in (await session.list_tools()).tools
            }

    asyncio.run(run())


def test_byte_limit_omits_partial_source_from_the_tool_response(review):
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
            assert result.content[0].text.startswith("Optional lookup unavailable.")
            assert "1: o" not in result.content[0].text
            assert review_budget.status(state)["text_bytes"] == 0

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["inline", "lookup"])
def test_code_finder_receives_identical_patch_and_guidance_once(review, mode):
    repo, patch, head, state = review
    guidance = repo / "guidance.json"
    guidance.write_text('{"REVIEW.md":"Base convention"}')
    task = subprocess.run(
        [
            "bash",
            "-euc",
            """
        source "$1/lib.sh"
        SCRATCH="$2" BOUNDED_STATE="$3" BOUNDED_CODE_DIFF="$4" NUMBERED_FILE="$5"
        print_role_task code unused "" guidance.json
        """,
            "_",
            DAEMON,
            repo,
            state,
            mode,
            state.parent / "numbered",
        ],
        capture_output=True,
        check=True,
        text=True,
    ).stdout
    assert (
        task.count(state.with_suffix(".guides").read_text())
        == task.count(guidance.read_text())
        == 1
    )
    expected = numbered_diff(patch.read_text())
    assert task.count(expected) == int(mode == "inline")

    async def run():
        async with (
            stdio_client(parameters(repo, patch, head, state, mode)) as streams,
            ClientSession(*streams) as session,
        ):
            await session.initialize()
            actual = {tool.name for tool in (await session.list_tools()).tools}
            assert actual == set(codex_exec.REVIEW_TOOLS[mode])
            assert "file_read_diff" not in actual
            if mode == "lookup":
                response = await session.call_tool("review_patch", {})
                assert response.content[0].text == expected
            assert review_budget.status(state)["calls"] == int(mode == "lookup")

    asyncio.run(run())


def test_lookup_rejects_partial_or_shortened_patches(review, monkeypatch):
    _, patch, head, state = review
    numbered = state.parent / "numbered"
    cmd = [
        sys.executable,
        DAEMON / "review_budget.py",
        state.with_name("fresh.sqlite"),
        "--init",
        patch,
        "--numbered",
        numbered,
        "--head",
        head,
    ]

    def setup(mode):
        monkeypatch.setenv("PRA_BOUNDED_DIFF", mode)
        return subprocess.run(cmd, capture_output=True, text=True)

    monkeypatch.setenv("PRA_REVIEW_MAX_BYTES", "1")
    assert "must fit in one lookup" in setup("lookup").stderr
    monkeypatch.delenv("PRA_REVIEW_MAX_BYTES")
    data = "M1 2 " * 40
    patch.write_text(
        "diff --git a/icon.svg b/icon.svg\n--- a/icon.svg\n+++ b/icon.svg\n@@ -0,0 +1 @@\n"
        + f'+<path d="{data}"/>\n'
    )
    assert "does not match" in setup("inline").stderr
    numbered.write_text(numbered_diff(patch.read_text()))
    assert "shortened patch" in setup("lookup").stderr
    assert json.loads(setup("inline").stdout)["patch_mode"] == "per-file"

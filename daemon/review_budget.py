"""Shared limits for concurrent review-tool exploration."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any

from caller_locations import caller_role, page_text, read_pages
from review_mcp_runtime import review_mcp_command

if TYPE_CHECKING:
    from review_tools import ReviewTools


def _connect(path: Path) -> sqlite3.Connection:
    if not Path(path).is_file():
        raise ValueError("review budget state does not exist")
    connection = sqlite3.connect(path, timeout=30, isolation_level=None)
    connection.row_factory = sqlite3.Row
    return connection


def create(path: Path, max_calls: int, max_bytes: int) -> None:
    """Refuse to reset the budget of a running review."""
    if type(max_calls) is not int or max_calls < 0:
        raise ValueError("max_calls must be a non-negative integer")
    if type(max_bytes) is not int or max_bytes < 0:
        raise ValueError("max_bytes must be a non-negative integer")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE state (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                max_calls INTEGER NOT NULL,
                max_bytes INTEGER NOT NULL,
                calls INTEGER NOT NULL DEFAULT 0,
                text_bytes INTEGER NOT NULL DEFAULT 0,
                incomplete INTEGER NOT NULL DEFAULT 0,
                reason TEXT
            );
            CREATE TABLE roles (
                role TEXT PRIMARY KEY,
                calls INTEGER NOT NULL DEFAULT 0,
                text_bytes INTEGER NOT NULL DEFAULT 0,
                file_reads INTEGER NOT NULL DEFAULT 0,
                limited TEXT
            );
            CREATE TABLE reserved_reads (
                role TEXT NOT NULL,
                tool TEXT NOT NULL,
                page INTEGER NOT NULL,
                size INTEGER NOT NULL,
                started INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (role, tool, page)
            );
            CREATE TABLE caller_pages (
                role TEXT NOT NULL,
                page INTEGER NOT NULL,
                PRIMARY KEY (role, page)
            );
            """
        )
        connection.execute(
            "INSERT INTO state(singleton, max_calls, max_bytes) VALUES (1, ?, ?)",
            (max_calls, max_bytes),
        )
        connection.commit()
    finally:
        connection.close()


def _failure(reason: str) -> dict:
    return {"text": "", "truncated": True, "incomplete": True, "reason": reason}


def _mark(connection: sqlite3.Connection, reason: str) -> None:
    connection.execute(
        "UPDATE state SET incomplete = 1, reason = COALESCE(reason, ?) WHERE singleton = 1",
        (reason,),
    )


def _limit(
    connection: sqlite3.Connection, role: str, tool: str, reason: str, *, repeat: bool
) -> dict:
    """Withhold partial evidence and leave the remaining budget available to peers."""
    optional = (
        repeat
        or tool in {"file_find", "file_read", "code_search"}
        or (
            tool == "file_read_diff"
            and (role in {"intent", "security"} or role.startswith("verifier-"))
        )
    )
    if role == "judge-fix" or not optional:
        _mark(connection, reason)
        connection.commit()
        return _failure(reason)
    connection.execute(
        """INSERT INTO roles(role, limited) VALUES (?, ?)
           ON CONFLICT(role) DO UPDATE SET limited = COALESCE(limited, excluded.limited)""",
        (role, reason),
    )
    connection.commit()
    return {"text": "", "limited": True, "reason": reason}


def _available(
    connection: sqlite3.Connection, role: str, tool: str, *, calls: int, size: int
) -> tuple[int, int]:
    """A required file diff can displace a possible verifier, never a Finder's required pages."""
    remaining_calls, remaining_bytes = connection.execute(
        """SELECT max_calls - calls, max_bytes - text_bytes FROM state WHERE singleton = 1"""
    ).fetchone()
    reserved_calls, reserved_bytes = connection.execute(
        """SELECT count(*) FILTER (WHERE started = 0), coalesce(sum(size), 0)
           FROM reserved_reads"""
    ).fetchone()
    free_calls = remaining_calls - reserved_calls
    free_bytes = remaining_bytes - reserved_bytes
    if (
        tool == "file_read_diff"
        and caller_role(role)
        and role != "verifier-code"
        and (free_calls < calls or free_bytes < size)
    ):
        released = connection.execute(
            "DELETE FROM reserved_reads WHERE role = 'verifier-code' AND started = 0 RETURNING size"
        ).fetchall()
        free_calls += len(released)
        free_bytes += sum(row["size"] for row in released)
    return free_calls, free_bytes


def run(path: Path, tools: ReviewTools, role: str, tool: str, /, **args: Any) -> dict:
    """Run one operation while atomically accounting for shared limits."""
    connection = _connect(path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM state WHERE singleton = 1").fetchone()
        if row is None:
            raise ValueError("invalid review budget state")
        if not isinstance(role, str) or not role:
            _mark(connection, "invalid_request")
            connection.commit()
            return _failure("invalid_request")
        if row["incomplete"]:
            connection.commit()
            return _failure(row["reason"])
        slot = None
        if tool in {"caller_locations", "review_patch"}:
            page = args.get("page", 1) if tool == "caller_locations" else 0
            if type(page) is int and 0 <= page <= 2**63 - 1:
                slot = connection.execute(
                    """SELECT rowid, started FROM reserved_reads
                       WHERE role = ? AND tool = ? AND page = ?""",
                    (role, tool, page),
                ).fetchone()
        repeat = slot is not None and bool(slot["started"])
        if slot is not None and not repeat:
            connection.execute(
                "UPDATE reserved_reads SET started = 1 WHERE rowid = ?", (slot["rowid"],)
            )
        else:
            calls, size = _available(connection, role, tool, calls=1, size=1)
            if calls < 1:
                return _limit(connection, role, tool, "call_limit", repeat=repeat)
            if size < 1:
                return _limit(connection, role, tool, "byte_limit", repeat=repeat)
        connection.execute("UPDATE state SET calls = calls + 1 WHERE singleton = 1")
        connection.execute(
            """INSERT INTO roles(role, calls) VALUES (?, 1)
               ON CONFLICT(role) DO UPDATE SET calls = calls + 1""",
            (role,),
        )
        connection.commit()

        try:
            result = tools.run(tool, **args)
            if not isinstance(result, dict) or not isinstance(result.get("text"), str):
                raise ValueError("invalid tool response")
        except ValueError:
            connection.execute("BEGIN IMMEDIATE")
            _mark(connection, "invalid_request")
            connection.commit()
            return _failure("invalid_request")
        except (OSError, RuntimeError):
            connection.execute("BEGIN IMMEDIATE")
            _mark(connection, "source_unavailable")
            connection.commit()
            return _failure("source_unavailable")

        connection.execute("BEGIN IMMEDIATE")
        # Keep the byte reservation until the response is ready, including during concurrent reads.
        if slot is not None and not repeat:
            connection.execute(
                "UPDATE reserved_reads SET size = 0 WHERE rowid = ?", (slot["rowid"],)
            )
        used = len(result["text"].encode())
        _, remaining = _available(connection, role, tool, calls=0, size=used)
        if used > remaining:
            return _limit(connection, role, tool, "byte_limit", repeat=repeat)
        if result.get("truncated") or result.get("incomplete"):
            return _limit(connection, role, tool, "truncated", repeat=repeat)
        connection.execute(
            "UPDATE state SET text_bytes = text_bytes + ? WHERE singleton = 1", (used,)
        )
        connection.execute(
            "UPDATE roles SET text_bytes = text_bytes + ? WHERE role = ?", (used, role)
        )
        if tool == "file_read":
            connection.execute(
                "UPDATE roles SET file_reads = file_reads + 1 WHERE role = ?", (role,)
            )
        elif tool == "caller_locations" and caller_role(role):
            connection.execute(
                "INSERT OR IGNORE INTO caller_pages(role, page) VALUES (?, ?)",
                (role, result["page"]),
            )
        connection.commit()
        return result
    finally:
        connection.close()


def status(path: Path) -> dict:
    """Return aggregate and per-role accounting without source output."""
    connection = _connect(path)
    try:
        row = connection.execute("SELECT * FROM state WHERE singleton = 1").fetchone()
        if row is None:
            raise ValueError("invalid review budget state")
        roles = {
            item["role"]: {
                "calls": item["calls"],
                "text_bytes": item["text_bytes"],
                "file_reads": item["file_reads"],
                **({"limited": item["limited"]} if item["limited"] else {}),
            }
            for item in connection.execute("SELECT * FROM roles ORDER BY role")
        }
        return {
            "calls": row["calls"],
            "text_bytes": row["text_bytes"],
            "incomplete": bool(row["incomplete"]),
            "reason": row["reason"],
            "roles": roles,
        }
    finally:
        connection.close()


def require_callers(
    path: Path, roles: list[str], report: dict, *, plan=False, numbered: Path | None = None
) -> dict:
    if not roles or report["incomplete"]:
        return report
    roles = list(dict.fromkeys(roles))
    pages = read_pages(path.with_suffix(".callers"))
    connection = _connect(path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        if plan:
            calls, size = connection.execute(
                "SELECT max_calls - calls, max_bytes - text_bytes FROM state WHERE singleton = 1"
            ).fetchone()
            page_sizes = [len(page_text(pages, n).encode()) for n in range(1, len(pages) + 1)]
            required = [
                (role, "caller_locations", n, length)
                for role in roles
                for n, length in enumerate(page_sizes, 1)
            ]
            if numbered:
                patch_bytes = numbered.stat().st_size
                required.extend(
                    (role, "review_patch", 0, patch_bytes)
                    for role in roles
                    if role != "verifier-code"
                )
            required_bytes = sum(read[3] for read in required)
            if len(required) > calls or required_bytes > size:
                return dict(report, incomplete=True, reason="caller_pages_exceed_budget")
            # Protect a full set for the Code Verifier if the remaining budget allows it.
            if (
                "verifier-code" not in roles
                and len(required) + len(pages) <= calls
                and required_bytes + sum(page_sizes) <= size
            ):
                required.extend(
                    ("verifier-code", "caller_locations", n, length)
                    for n, length in enumerate(page_sizes, 1)
                )
            connection.execute("DELETE FROM reserved_reads")
            connection.executemany(
                "INSERT INTO reserved_reads(role, tool, page, size) VALUES (?, ?, ?, ?)", required
            )
            connection.commit()
            return report
        missing = 0
        for role in roles:
            read = connection.execute(
                "SELECT COUNT(*) FROM caller_pages WHERE role = ?", (role,)
            ).fetchone()[0]
            missing += len(pages) - read
        if not missing:
            # The next stage plans its actual batches before starting any tools.
            connection.execute("DELETE FROM reserved_reads")
            connection.commit()
    finally:
        connection.close()
    if missing:
        return dict(report, incomplete=True, reason="unread_callers", missing_callers=missing)
    return report


def main() -> int:
    import argparse
    import json
    import subprocess
    import sys

    from anchor_findings import LINE_NUM_SEP, numbered_diff
    from diff_paths import paths_in_diff
    from review_guidance import read_guides
    from review_tools import MAX_OUTPUT_BYTES, ReviewTools

    parser = argparse.ArgumentParser()
    parser.add_argument("state", type=Path)
    parser.add_argument("--init", type=Path, metavar="DIFF")
    parser.add_argument("--numbered", type=Path)
    parser.add_argument("--head")
    parser.add_argument("--plan-callers", action="store_true")
    parser.add_argument("--require-callers", action="append", default=[])
    args = parser.parse_args()
    try:
        if args.init:
            if not args.numbered:
                raise ValueError("numbered diff is required")
            tools = ReviewTools(args.init.parent, None, args.head, diff=args.init)
            mode = os.environ.get("PRA_BOUNDED_DIFF") or "inline"
            rendered = args.numbered.read_text()
            if rendered != numbered_diff(tools.diff):
                raise ValueError("numbered input does not match the pinned patch")
            if [
                line.partition(LINE_NUM_SEP)[2] for line in rendered.splitlines()
            ] != tools.diff.splitlines():
                if mode == "lookup":
                    raise ValueError("cannot compare a shortened patch")
                mode = "per-file"
            conventions = {".claude/AGENTS.md", ".claude/CLAUDE.md"}
            for path in paths_in_diff(tools.diff):
                ReviewTools._allowed_path(path)
                for directory in Path(path).parents:
                    conventions.update(str(directory / name) for name in ("AGENTS.md", "CLAUDE.md"))
            guides = read_guides(tools.repo, tools.head, conventions, limit=16384)
            if guides:
                args.state.with_suffix(".guides").write_text(json.dumps(guides, ensure_ascii=False))
            subprocess.run(
                [*review_mcp_command(), "--help"],
                check=True,
                stdout=subprocess.DEVNULL,
                timeout=15,
            )
            calls = int(os.environ.get("PRA_REVIEW_MAX_CALLS", "8"))
            size = int(os.environ.get("PRA_REVIEW_MAX_BYTES", "16384"))
            patch_bytes = args.numbered.stat().st_size
            if mode == "lookup" and (calls < 1 or patch_bytes > min(MAX_OUTPUT_BYTES, size)):
                raise ValueError("the numbered patch must fit in one lookup")
            create(args.state, calls, size)
            print(
                json.dumps(
                    dict(patch_mode=mode, patch_bytes=patch_bytes, max_calls=calls, max_bytes=size)
                )
            )
            return 0
        report = require_callers(
            args.state,
            args.require_callers,
            status(args.state),
            plan=args.plan_callers,
            numbered=args.numbered,
        )
        print(json.dumps(report, separators=(",", ":")))
        return int(report["incomplete"])
    except (ValueError, OSError, OverflowError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(f"Bounded review incomplete. {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

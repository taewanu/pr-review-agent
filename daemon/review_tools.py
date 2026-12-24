"""Bounded, read-only exploration of committed Git blobs."""

from __future__ import annotations

import os
import posixpath
import re
import subprocess
from io import BytesIO
from pathlib import Path
from threading import Timer

from caller_locations import page_text, read_pages
from diff_paths import diff_for_paths, paths_in_diff

MAX_OUTPUT_BYTES = 8192
MAX_TREE_BYTES = 8 * 1024 * 1024
MAX_BLOB_BYTES = 256 * 1024
MAX_SCAN_BYTES = 8 * 1024 * 1024
MAX_SCAN_FILES = 1000
MAX_MATCHES = 100
MAX_READ_LINES = 200
MAX_QUERY_BYTES = 256
GIT_TIMEOUT_SECONDS = 5
REVISION = re.compile(r"[0-9a-fA-F]{40}")
REGULAR_MODES = {b"100644", b"100755"}
ROLE_NAMES = {"agents.md", "agents.override.md", "claude.md", "gemini.md"}
SECRET_SUFFIXES = (".key", ".pem", ".p12", ".pfx")


class ReviewTools:
    """Serve fixed review operations from two immutable Git commits."""

    def __init__(
        self,
        repo: Path,
        base: str | None,
        head: str,
        *,
        diff: Path | None = None,
        callers: Path | None = None,
    ):
        self.repo = Path(repo)
        if not self.repo.is_dir():
            raise ValueError("repo must be a directory")
        self.git = ["git", "--no-replace-objects", "--literal-pathspecs", "-C", str(self.repo)]
        # Repository selection and object reads must stay local even in a hook or partial clone.
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_OPTIONAL_LOCKS="0")
        if (base is None) == (diff is None):
            raise ValueError("provide exactly one diff source")
        self.base = self._revision(base) if base is not None else None
        self.diff = diff.read_text() if diff is not None else None
        self.head = self._revision(head)
        self.callers = Path(callers) if callers is not None else None
        if self.callers is not None and self.callers.resolve().is_relative_to(self.repo.resolve()):
            raise ValueError("caller locations must be outside the repository")
        self._trees: dict[str, dict[str, tuple[bytes, int] | None]] = {}

    def run(self, tool: str, **args) -> dict:
        operations = {
            "file_read": self._file_read,
            "file_find": self._file_find,
            "code_search": self._code_search,
            "file_read_diff": self._file_read_diff,
            "review_patch": self._review_patch,
            "caller_locations": self._caller_locations,
        }
        operation = operations.get(tool)
        if operation is None:
            raise ValueError("unknown review tool")
        try:
            return operation(**args)
        except TypeError as exc:
            raise ValueError("invalid tool arguments") from exc

    def _revision(self, revision: str) -> str:
        if not isinstance(revision, str) or not REVISION.fullmatch(revision):
            raise ValueError("revision must be a full hexadecimal commit id")
        revision = revision.lower()
        result = self._git("cat-file", "-t", revision, check=False)
        if result.returncode or result.stdout != b"commit\n":
            raise ValueError("revision is not an available commit")
        return revision

    def _git(self, *args: str, input: bytes | None = None, check: bool = True):
        try:
            result = subprocess.run(
                [*self.git, *args],
                env=self.env,
                input=input,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=GIT_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise OSError("Git object read failed") from exc
        if check and result.returncode:
            raise OSError("Git object read failed")
        return result

    @staticmethod
    def _allowed_path(path: str) -> str:
        if not isinstance(path, str) or not path or not path.isprintable():
            raise ValueError("invalid path")
        if posixpath.normpath(path) != path:
            raise ValueError("invalid path")
        parts = path.split("/")
        lower = [part.lower() for part in parts]
        if path.startswith("/") or any(part in {"", ".", ".."} for part in parts):
            raise ValueError("invalid path")
        if {".claude", ".agents", ".codex", ".git"}.intersection(lower) or lower[-1] in ROLE_NAMES:
            raise ValueError("role artifact is not available")
        if any(part.startswith(".env") for part in lower[:-1]) or (
            lower[-1].startswith(".env") and lower[-1] != ".env.example"
        ):
            raise ValueError("secret artifact is not available")
        if any(part.startswith(".pr-review-") for part in lower):
            raise ValueError("secret artifact is not available")
        if lower[-1].endswith(SECRET_SUFFIXES):
            raise ValueError("secret artifact is not available")
        return path

    @staticmethod
    def _query(query: str) -> str:
        if (
            not isinstance(query, str)
            or not query
            or "\0" in query
            or len(query.encode("utf-8")) > MAX_QUERY_BYTES
        ):
            raise ValueError("invalid query")
        return query

    def _tree(self, revision: str) -> dict[str, tuple[bytes, int] | None]:
        if revision in self._trees:
            return self._trees[revision]
        try:
            with subprocess.Popen(
                [*self.git, "ls-tree", "-rltz", revision],
                env=self.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            ) as process:
                # Cap the pipe read itself, since wait(timeout=...) only starts after EOF.
                timer = Timer(GIT_TIMEOUT_SECONDS, process.kill)
                timer.start()
                try:
                    output = process.stdout.read(MAX_TREE_BYTES + 1)
                    if len(output) > MAX_TREE_BYTES:
                        process.kill()
                        raise OSError("tree exceeds search budget")
                    if process.wait():
                        raise OSError("Git object read failed")
                finally:
                    timer.cancel()
        except (OSError, subprocess.SubprocessError) as exc:
            raise OSError("Git object read failed") from exc
        tree = {}
        for entry in output.split(b"\0"):
            if not entry:
                continue
            try:
                metadata, raw_path = entry.split(b"\t", 1)
                mode, kind, oid, raw_size = metadata.split()
                path = raw_path.decode("utf-8")
                size = int(raw_size) if kind == b"blob" else 0
            except ValueError as exc:
                raise OSError("cannot decode Git tree") from exc
            try:
                self._allowed_path(path)
            except ValueError:
                continue
            tree[path] = (oid, size) if mode in REGULAR_MODES and kind == b"blob" else None
        self._trees[revision] = tree
        return tree

    def _blob(self, revision: str, path: str, *, missing: bool = False) -> bytes | None:
        tree = self._tree(revision)
        if path not in tree:
            if missing:
                return None
            raise ValueError("path is not an available regular file")
        record = tree[path]
        if record is None:
            raise ValueError("path is not a bounded regular file")
        oid, size = record
        if size > MAX_BLOB_BYTES:
            raise ValueError("file exceeds read budget")
        data = self._git("cat-file", "blob", oid.decode("ascii")).stdout
        if len(data) != size or len(data) > MAX_BLOB_BYTES or b"\0" in data:
            raise ValueError("file is not bounded text")
        return data

    @staticmethod
    def _finish(text: str, *, truncated: bool = False, **extra) -> dict:
        raw = text.encode("utf-8")
        if len(raw) > MAX_OUTPUT_BYTES:
            text = raw[:MAX_OUTPUT_BYTES].decode("utf-8", "ignore")
            truncated = True
            if "incomplete" in extra:
                extra["incomplete"] = True
        return {"text": text, "truncated": truncated, **extra}

    def _file_read(self, path: str, start: int = 1, end: int | None = None) -> dict:
        path = self._allowed_path(path)
        if type(start) is not int or start < 1:
            raise ValueError("start must be a positive line number")
        open_ended = end is None
        if open_ended:
            end = start + MAX_READ_LINES - 1
        if type(end) is not int or end < start:
            raise ValueError("end must be at least start")
        requested_end = end
        end = min(end, start + MAX_READ_LINES - 1)
        lines = self._blob(self.head, path).decode("utf-8", "replace").splitlines()
        selected = lines[start - 1 : end]
        text = "\n".join(f"{number}: {line}" for number, line in enumerate(selected, start))
        if selected:
            text += "\n"
        truncated = end < len(lines) and (open_ended or requested_end > end)
        return self._finish(text, truncated=truncated, start=start, end=end, total_lines=len(lines))

    def _file_find(self, query: str) -> dict:
        query = self._query(query)
        paths = sorted(path for path, record in self._tree(self.head).items() if record is not None)
        scanned = min(len(paths), MAX_SCAN_FILES)
        matches = [path for path in paths[:scanned] if query in path]
        truncated = len(paths) > scanned or len(matches) > MAX_MATCHES
        matches = matches[:MAX_MATCHES]
        return self._finish(
            "".join(path + "\n" for path in matches),
            truncated=truncated,
            matches=len(matches),
            scanned_files=scanned,
            incomplete=truncated,
        )

    def _code_search(self, query: str) -> dict:
        query = self._query(query)
        matches = []
        scanned_files = scanned_bytes = 0
        incomplete = False
        skipped_binary = skipped_large = 0
        selected = []
        for path, record in sorted(self._tree(self.head).items()):
            if record is None:
                continue
            if scanned_files >= MAX_SCAN_FILES:
                incomplete = True
                break
            scanned_files += 1
            oid, size = record
            if size > MAX_BLOB_BYTES:
                skipped_large += 1
                incomplete = True
                continue
            if scanned_bytes + size > MAX_SCAN_BYTES:
                incomplete = True
                break
            scanned_bytes += size
            selected.append((path, oid, size))
        if selected:
            output = self._git(
                "cat-file", "--batch", input=b"".join(oid + b"\n" for _, oid, _ in selected)
            ).stdout
        else:
            output = b""
        stream = BytesIO(output)
        for path, oid, expected_size in selected:
            header = stream.readline().split()
            if len(header) != 3 or header[0] != oid or header[1] != b"blob":
                raise OSError("Git object read failed")
            try:
                size = int(header[2])
            except ValueError as exc:
                raise OSError("Git object read failed") from exc
            data = stream.read(size)
            terminator = stream.read(1)
            if size != expected_size or len(data) != size or terminator != b"\n":
                raise OSError("Git object read failed")
            if b"\0" in data:
                skipped_binary += 1
                continue
            for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
                if query in line:
                    matches.append((f"{path}:{number}", line))
                    if len(matches) == MAX_MATCHES:
                        incomplete = True
                        break
            if len(matches) == MAX_MATCHES:
                break
        text = "".join(f"{location}:{line}\n" for location, line in matches)
        if len(text.encode()) > MAX_OUTPUT_BYTES:
            text = "Locations only. Read relevant lines with file_read.\n" + "".join(
                f"{location}\n" for location, _ in matches
            )
        return self._finish(
            text,
            truncated=incomplete,
            matches=len(matches),
            scanned_files=scanned_files,
            scanned_bytes=scanned_bytes,
            skipped_binary=skipped_binary,
            skipped_large=skipped_large,
            incomplete=incomplete,
        )

    def _review_patch(self) -> dict:
        from anchor_findings import numbered_diff

        if self.diff is None:
            raise ValueError("no prepared review patch")
        for path in paths_in_diff(self.diff):
            self._allowed_path(path)
        return self._finish(numbered_diff(self.diff))

    def _caller_locations(self, page: int = 1) -> dict:
        if self.callers is None:
            raise ValueError("caller locations are not available")
        pages = read_pages(self.callers)
        return self._finish(page_text(pages, page), page=page, total_pages=len(pages))

    def _file_read_diff(self, path: str) -> dict:
        path = self._allowed_path(path)
        if self.diff is not None:
            if path not in paths_in_diff(self.diff):
                raise ValueError("path is outside the reviewed diff")
            selected = diff_for_paths(self.diff, {path})
            for changed in paths_in_diff(selected):
                self._allowed_path(changed)
            return self._finish(selected)
        before = self._blob(self.base, path, missing=True)
        after = self._blob(self.head, path, missing=True)
        if before is None and after is None:
            raise ValueError("path is not available in either revision")
        diff = self._git(
            "diff-tree",
            "-r",
            "-p",
            "--no-commit-id",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--no-color",
            "--text",
            self.base,
            self.head,
            "--",
            path,
        )
        return self._finish(diff.stdout.decode("utf-8", "replace"))

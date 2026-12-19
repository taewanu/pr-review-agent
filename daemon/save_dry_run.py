"""Publish a live dry-run result without retaining its checkout."""

import argparse
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path


def copy_finder_stderr(source: Path, result: Path) -> None:
    if not re.fullmatch(
        r"\.pr-review-raw(?:-code-[0-9]+|-intent|-security)?\.txt\.stderr", source.name
    ):
        return
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not info.st_size:
            return
        destination = result / source.name
        with destination.open("wb") as output:
            shutil.copyfileobj(stream, output)
        destination.chmod(0o600)


def save_result(
    state: Path,
    owner: str,
    repo: str,
    pr: str,
    sha: str,
    findings: Path | None,
    payload: Path | None,
    failed_stderr: list[Path],
    failed_run: bool,
) -> Path | None:
    if not all(
        re.fullmatch(pattern, value)
        for pattern, value in (
            (r"[A-Za-z0-9-]+", owner),
            (r"[A-Za-z0-9_.-]+", repo),
            (r"[1-9][0-9]*", pr),
            (r"[0-9a-f]{40}", sha),
        )
    ) or repo in {".", ".."}:
        raise ValueError("invalid dry-run result key")

    directory = state.absolute()
    directory.mkdir(parents=True, exist_ok=True)
    for part in ("dry-run-results", owner, repo, pr, sha):
        directory /= part
        directory.mkdir(mode=0o700, exist_ok=True)
        directory.chmod(0o700)
    latest = directory / ("latest-failed" if failed_run else "latest")
    previous = os.readlink(latest) if latest.is_symlink() else ""
    result = Path(tempfile.mkdtemp(prefix=".result-", dir=directory))
    try:
        result.chmod(0o700)
        for source in failed_stderr:
            copy_finder_stderr(source, result)
        if failed_run and not any(result.iterdir()):
            result.rmdir()
            return None
        for source, name in (
            (findings, ".pr-review-findings.json"),
            (payload, ".pr-review-payload.json"),
        ):
            if source is not None:
                destination = result / name
                shutil.copyfile(source, destination)
                destination.chmod(0o600)
        # Switch artifacts together so an incomplete write leaves the prior result readable.
        pointer = result / ".latest"
        pointer.symlink_to(result.name)
        pointer.replace(latest)
    except OSError:
        shutil.rmtree(result, ignore_errors=True)
        raise
    if re.fullmatch(r"\.result-[a-z0-9_]+", previous):
        shutil.rmtree(directory / previous, ignore_errors=True)
    return latest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("state", type=Path)
    parser.add_argument("owner")
    parser.add_argument("repo")
    parser.add_argument("pr")
    parser.add_argument("sha")
    parser.add_argument("findings", type=Path, nargs="?")
    parser.add_argument("payload", type=Path, nargs="?")
    parser.add_argument("--failed-stderr", type=Path, action="append", default=[])
    parser.add_argument("--failed-run", action="store_true")
    args = parser.parse_args()
    if args.failed_run == (args.findings is not None):
        parser.error("provide either findings or --failed-run")
    os.umask(0o077)
    try:
        result = save_result(**vars(args))
        if result is not None:
            print(result)
    except (OSError, ValueError) as error:
        parser.exit(1, f"could not save dry-run results: {error}\n")


if __name__ == "__main__":
    main()

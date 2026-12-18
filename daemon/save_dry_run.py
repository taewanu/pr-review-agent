"""Publish a live dry-run result without retaining its checkout."""

import argparse
import os
import re
import shutil
import tempfile
from pathlib import Path


def save_result(
    state: Path, owner: str, repo: str, pr: str, sha: str, findings: Path, payload: Path | None
) -> Path:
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
    latest = directory / "latest"
    previous = os.readlink(latest) if latest.is_symlink() else ""
    result = Path(tempfile.mkdtemp(prefix=".result-", dir=directory))
    try:
        result.chmod(0o700)
        for source, name in (
            (findings, ".pr-review-findings.json"),
            (payload, ".pr-review-payload.json"),
        ):
            if source is not None:
                destination = result / name
                shutil.copyfile(source, destination)
                destination.chmod(0o600)
        # Switch both files together so a failed rerun leaves the prior result readable.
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
    parser.add_argument("findings", type=Path)
    parser.add_argument("payload", type=Path, nargs="?")
    os.umask(0o077)
    try:
        print(save_result(**vars(parser.parse_args())))
    except (OSError, ValueError) as error:
        parser.exit(1, f"could not save dry-run results: {error}\n")


if __name__ == "__main__":
    main()

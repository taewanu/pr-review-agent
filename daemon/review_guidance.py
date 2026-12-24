"""Read applicable REVIEW.md blobs from the PR base, without checking it out."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

from diff_paths import paths_in_diff


class GuidanceTooLarge(ValueError):
    pass


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], stdout=subprocess.PIPE, check=check)


def load_guidance(repo: Path, base_repo: str, base_oid: str, diff: str) -> dict[str, str]:
    candidates = {
        str(directory / "REVIEW.md")
        for path in paths_in_diff(diff)
        for directory in PurePosixPath(path).parents
    }
    if not candidates:
        return {}
    if not re.fullmatch(r"[0-9a-f]{40}", base_oid):
        raise ValueError("PR metadata did not include a full base SHA")
    if _git(
        repo, "rev-parse", "--verify", "--quiet", f"{base_oid}^{{commit}}", check=False
    ).returncode:
        _git(
            repo,
            "-c",
            "credential.helper=",
            "-c",
            "credential.helper=!gh auth git-credential",
            "fetch",
            "--quiet",
            "--depth=1",
            "--no-tags",
            "--no-write-fetch-head",
            f"https://github.com/{base_repo}.git",
            base_oid,
        )
    return read_guides(repo, base_oid, candidates)


def read_guides(
    repo: Path, base_oid: str, candidates: set[str], limit: int | None = None
) -> dict[str, str]:
    tree = _git(
        repo, "--literal-pathspecs", "ls-tree", "-lz", base_oid, "--", *sorted(candidates)
    ).stdout
    guides = {}
    for entry in tree.rstrip(b"\0").split(b"\0") if tree else ():
        metadata, path = entry.split(b"\t", 1)
        mode, _, oid, size = metadata.split()
        name = path.decode("utf-8", "surrogateescape")
        if name in candidates and mode in (b"100644", b"100755"):
            if limit is not None:
                limit -= int(size)
                if limit < 0:
                    raise GuidanceTooLarge("repository conventions exceed the input limit")
            guides[name] = _git(repo, "cat-file", "blob", oid.decode("ascii")).stdout.decode(
                "utf-8", "replace"
            )
    return guides


def main() -> int:
    repo, base_repo, base_oid, diff_path = sys.argv[1:]
    try:
        diff = Path(diff_path).read_bytes().decode("utf-8", "surrogateescape")
        guidance = load_guidance(Path(repo), base_repo, base_oid, diff)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"could not load REVIEW.md guidance: {exc}", file=sys.stderr)
        return 1
    if guidance:
        print(json.dumps(guidance, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

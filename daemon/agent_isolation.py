#!/usr/bin/env python3
"""Installed GitHub CLI paths to mask in the Code finder's shell sandbox."""

import json
import os
from pathlib import Path


def github_cli_paths(path: str) -> list[str]:
    # Keep both the spelling a shell can execute and the target of symlinks.
    # /bin and /usr/bin can both reach the same executable even when only one
    # appears on PATH; Codex can sandbox the two spellings independently.
    dirs = path.split(os.pathsep) + [
        "/bin",
        "/usr/bin",
        "/usr/local/bin",
        "/opt/homebrew/bin",
        "/opt/local/bin",
    ]
    paths = set()
    for directory in dirs:
        if not os.path.isabs(directory):
            continue
        candidate = Path(os.path.normpath(directory)) / "gh"
        if candidate.is_file():
            paths.update((str(candidate), os.path.realpath(candidate)))
    return sorted(paths)


if __name__ == "__main__":
    print(json.dumps(github_cli_paths(os.environ.get("PATH", os.defpath))))

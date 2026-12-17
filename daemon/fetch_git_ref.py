"""Fetch one ref from the PR base with the installation's credentials."""

from __future__ import annotations

import os
import subprocess
import sys


def main() -> int:
    checkout, ref = sys.argv[1:]
    return subprocess.run(
        [
            "git",
            "-C",
            checkout,
            "-c",
            "credential.helper=",
            "-c",
            "credential.https://github.com.helper=!gh auth git-credential",
            "fetch",
            "--quiet",
            "--depth=1",
            "--no-tags",
            "--",
            "origin",
            ref,
        ],
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    ).returncode


if __name__ == "__main__":
    sys.exit(main())

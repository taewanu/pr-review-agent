"""Run Git with the installation's credentials, scoped to GitHub."""

from __future__ import annotations

import os
import subprocess
import sys


def main() -> int:
    checkout, *args = sys.argv[1:]
    return subprocess.run(
        [
            "git",
            "-C",
            checkout,
            "-c",
            "credential.helper=",
            "-c",
            "credential.https://github.com.helper=!gh auth git-credential",
            *args,
        ],
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    ).returncode


if __name__ == "__main__":
    sys.exit(main())

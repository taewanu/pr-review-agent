"""Render token usage from the current review's agent sidecars."""

import re
import sys
from pathlib import Path

REVIEW_SIDECAR = re.compile(
    r"\.pr-review-raw(?:-(code-[0-9]+|intent|security|risk-check))?\.txt\.tokens"
)
EDITOR_SIDECAR = re.compile(r"\.pr-review-edit-raw-[0-9]+\.txt\.tokens")


def render_token_usage(*directories: Path) -> str:
    counts: dict[str, int] = {}
    for directory in directories:
        for sidecar in directory.glob(".pr-review-*.txt.tokens"):
            if match := REVIEW_SIDECAR.fullmatch(sidecar.name):
                role = match[1] or "code"
            elif EDITOR_SIDECAR.fullmatch(sidecar.name):
                role = "verifier"
            else:
                continue
            if sidecar.is_symlink() or not sidecar.is_file():
                continue
            try:
                tokens = int(sidecar.read_text())
            except (OSError, ValueError):
                continue
            if tokens >= 0:
                counts[role] = counts.get(role, 0) + tokens

    if not counts:
        return ""
    roles = sorted(
        counts, key=lambda role: ("code", int(role[5:])) if role.startswith("code-") else (role, 1)
    )
    breakdown = " · ".join(f"{role}: {counts[role]:,}" for role in roles)
    return f"Token usage: {sum(counts.values()):,} tokens ({breakdown})"


if __name__ == "__main__":
    print(render_token_usage(*(Path(arg) for arg in sys.argv[1:])))

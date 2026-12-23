"""Select JSON fences from model output."""

import re

_JSON_FENCE_RE = re.compile(r"```json\s*\n(.*?)\n```", re.DOTALL)


def json_fence_bodies(raw: str) -> list[str]:
    """Return the contents of all complete JSON fences in order."""
    return _JSON_FENCE_RE.findall(raw)


def last_json_fence_body(raw: str) -> str | None:
    """Return the last complete JSON fence's contents, or None if absent."""
    matches = json_fence_bodies(raw)
    return matches[-1] if matches else None

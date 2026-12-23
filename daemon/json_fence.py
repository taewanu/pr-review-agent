"""Select JSON fences from model output."""

import re

_JSON_FENCE_RE = re.compile(r"```json\s*\n(.*?)\n```", re.DOTALL)


def last_json_fence_body(raw: str) -> str | None:
    """Return the last complete JSON fence's contents, or None if absent."""
    matches = _JSON_FENCE_RE.findall(raw)
    return matches[-1] if matches else None

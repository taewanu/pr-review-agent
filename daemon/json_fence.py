"""Select JSON fences from model output."""

import re

_JSON_FENCE_RE = re.compile(r"```json\s*\n(.*?)\n```", re.DOTALL)


def last_json_fence_body(raw: str, *, allow_bare_object: bool = False) -> str | None:
    """Select the last fence or let the caller validate a standalone object."""
    matches = _JSON_FENCE_RE.findall(raw)
    if matches:
        return matches[-1]
    text = raw.strip()
    if allow_bare_object and text.startswith("{") and text.endswith("}"):
        return text
    return None

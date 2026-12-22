"""Read only the caller pages prepared for this review's code roles."""

import json
import re
from pathlib import Path

CALLER_PAGE_BYTES = 4096


def caller_role(role: str) -> bool:
    return role in {"code", "verifier-code"} or re.fullmatch(r"code-[0-9]+", role) is not None


def caller_path(state: Path, repo: Path, role: str) -> Path | None:
    path = state.with_suffix(".callers")
    if not caller_role(role) or not path.is_file() or path.is_symlink():
        return None
    return None if path.resolve().is_relative_to(repo.resolve()) else path


def read_pages(path: Path) -> list[str]:
    if not path.is_file() or path.is_symlink():
        raise ValueError("caller locations are not available")
    pages = []
    with path.open("rb") as stream:
        for raw in stream:
            if not raw.endswith(b"\n") or len(raw) > CALLER_PAGE_BYTES + 1 or not raw.isascii():
                raise ValueError("invalid caller locations")
            line = raw[:-1].decode("ascii")
            if not isinstance(json.loads(line), list):
                raise ValueError("invalid caller locations")
            pages.append(line)
    if not pages:
        raise ValueError("empty caller locations")
    return pages


def page_text(pages: list[str], page: int) -> str:
    if type(page) is not int or not 1 <= page <= len(pages):
        raise ValueError("caller locations page is not available")
    marker = (
        "Last page."
        if page == len(pages)
        else f"More pages available. Call caller_locations(page={page + 1})."
    )
    return f"Caller locations page {page}/{len(pages)}\n{pages[page - 1]}\n{marker}\n"

"""Read bounded stderr diagnostics and identify native Antigravity quota errors."""

import json
import os
import re
import stat
import sys
import time


def stderr_tail(path: str) -> tuple[str, bool]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                return "", False
            offset = max(0, info.st_size - 8192)
            partial_line = False
            if offset:
                stream.seek(offset - 1)
                partial_line = stream.read(1) != b"\n"
            return stream.read(8192).decode(errors="replace"), partial_line
    except OSError:
        return "", False


_AGY_ERROR_PREFIX = "AGY_ERROR: "
_RESET_DURATION = re.compile(
    r"\bresets\s+in\s+(?=[0-9])"
    r"(?:([0-9]{1,6})h)?(?:([0-9]{1,6})m)?(?:([0-9]{1,6})s)?(?=[.\s]|$)",
    re.IGNORECASE,
)
_RESET_SLACK_SECONDS = 60
QuotaReset = tuple[str, str, str]


def agy_quota(text: str) -> QuotaReset | None:
    preceding_error = ""
    for line in text.splitlines():
        if line.startswith("error:"):
            preceding_error = line
        if not line.startswith(_AGY_ERROR_PREFIX):
            continue
        try:
            error = json.loads(line[len(_AGY_ERROR_PREFIX) :])
        except (ValueError, RecursionError):
            continue
        if not isinstance(error, dict) or not (
            error.get("status") == "RESOURCE_EXHAUSTED" or error.get("error_code") == 429
        ):
            continue
        short_error = error.get("short_error")
        for message in (short_error, preceding_error):
            if isinstance(message, str) and (match := _RESET_DURATION.search(message)):
                hours, minutes, seconds = match.groups()
                return hours or "", minutes or "", seconds or ""
        return "", "", ""
    return None


def agy_quota_summary(reset: QuotaReset) -> str:
    hours, minutes, seconds = reset
    duration = (f"{hours}h" if hours else "") + (f"{minutes}m" if minutes else "")
    if not duration and seconds:
        duration = f"{seconds}s"
    return f"agy quota reached, resets in {duration}" if duration else "agy quota reached"


def agy_quota_deadline(reset: QuotaReset, now: int) -> int | None:
    if not any(reset):
        return None
    hours, minutes, seconds = (int(part or 0) for part in reset)
    return now + hours * 3600 + minutes * 60 + seconds + _RESET_SLACK_SECONDS


if __name__ == "__main__":
    text, truncated = stderr_tail(sys.argv[1])
    if (quota := agy_quota(text.partition("\n")[2] if truncated else text)) is None:
        sys.exit(1)
    print(agy_quota_deadline(quota, int(time.time())) or "")

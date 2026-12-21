"""Serialize updates to the polling pause deadline."""

import fcntl
import os
import sys
import tempfile
import time
from pathlib import Path


def update_pause(path: Path, candidate: int | None) -> int | None:
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            existing = int(path.read_text().strip())
        except (FileNotFoundError, ValueError):
            existing = 0
        existing = existing if existing > int(time.time()) else 0
        if candidate is None:
            if not existing:
                path.unlink(missing_ok=True)
            return existing or None
        if existing >= candidate and existing:
            return existing

        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as stream:
            temp = Path(stream.name)
            try:
                stream.write(f"{candidate}\n")
                stream.close()
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
        return candidate


if __name__ == "__main__":
    path = Path(sys.argv[1])
    candidate = int(sys.argv[2]) if len(sys.argv) > 2 else None
    deadline = update_pause(path, candidate)
    if deadline is None:
        sys.exit(1)
    print(deadline)

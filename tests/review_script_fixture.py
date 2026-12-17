"""Read the review entry point together with its sourced stages."""

import re
from pathlib import Path


def review_script_text(script: Path) -> str:
    text = script.read_text()
    return re.sub(
        r'^source "\$SCRIPT_DIR/(review-stage-[\w-]+\.sh)"$',
        lambda match: script.with_name(match[1]).read_text(),
        text,
        flags=re.M,
    )

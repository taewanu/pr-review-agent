"""Every role prompt must spell out the taxonomy it is required to emit.

The daemon appends the shared Finder output contract at launch. Pointers to
another agent or an ADR still resolve to nothing at runtime, so the included
contract must spell out the legal values.

Four lenses carried exactly that. Dogfooding sounds-abroad#294 caught the
correctness lens emitting `type: "correctness"`, its own label, on all four of
its findings; per-finding schema validation (ADR 0025) then dropped every one
into a sidecar error file while the review completed normally. The failure mode
is a review that silently thins, which is why it survived until a run happened to
be inspected finding by finding.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
FIND_STAGE = REPO_ROOT / "daemon" / "review-stage-find.sh"
AGENTS = REPO_ROOT / ".claude" / "agents"
CONTRACT = REPO_ROOT / "docs" / "finder-output.md"

# ADR 0002. Kept as literals rather than imported from extract_json.py: the point
# is that the prompt and the schema agree, so reading both from one source would
# defeat the test.
SEVERITIES = ("important", "nit", "pre_existing")
TYPES = ("bug", "refactor", "polish", "intent")


def _lens_labels() -> list[str]:
    body = FIND_STAGE.read_text()
    m = re.search(r"(?ms)^LENS_LABELS=\((.*?)\)$", body)
    assert m, f"LENS_LABELS array not found in {FIND_STAGE.name}"
    labels = m.group(1).split()
    assert labels, "LENS_LABELS is empty"
    return labels


def test_shared_finder_contract_spells_out_every_severity():
    prompt = CONTRACT.read_text()
    missing = [v for v in SEVERITIES if f"`{v}`" not in prompt]
    assert not missing, f"Finder contract never spells out severity {missing}"


def test_shared_finder_contract_spells_out_every_type():
    prompt = CONTRACT.read_text()
    missing = [v for v in TYPES if f"`{v}`" not in prompt]
    assert not missing, f"Finder contract never spells out type {missing}"


def test_no_lens_prompt_defers_its_contract_to_another_prompt():
    # A pointer at another agent's prompt is the shape that failed. Naming a
    # sibling lens is fine; deferring the output contract to one is not.
    for label in _lens_labels():
        prompt = (AGENTS / f"review-agent-{label}.md").read_text()
        assert "contract is identical to `review-agent-code`" not in prompt, (
            f"{label} lens defers its output contract to a prompt it cannot read"
        )

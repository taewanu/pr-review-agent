"""Classify a diff and select Finders before review (#354).

`route_diff.py route <diff-file> [--meta-stdin]` prints routing decisions as
JSON. The optional stdin input is the GitHub PR metadata object.

Usage: `python3 route_diff.py <unified-diff-file>` exits 0 when the diff carries
behaviour, 1 when every changed path is prose.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from diff_paths import paths_in_diff  # noqa: E402

# An allowlist of prose, not a denylist of code: a file type nobody classified
# has to fall through to behaviour so it still reaches the code role. `.txt` is
# deliberately absent, since `requirements.txt` and `CMakeLists.txt` wear it;
# so is `.lock`, since a dependency bump changes what runs.
PROSE_SUFFIXES = (".md", ".rst", ".adoc")

# Agent definitions and project instructions are review behaviour written in
# markdown, so the suffix does not decide for them. Matched on any path segment,
# because a bundled checkout can carry them below the root.
BEHAVIOUR_NAMES = ("CLAUDE.md", "AGENTS.md")
BEHAVIOUR_DIRS = (".claude",)

CODE_FINDER_MODEL_COUNTS = {"tidying": 1, "behavior_change": 2, "mixed": 2}

RISKY_PATH_WORDS = frozenset(
    {
        "acl",
        "auth",
        "cert",
        "certificate",
        "cred",
        "credential",
        "crypto",
        "dockerfile",
        "haproxy",
        "helm",
        "jwt",
        "k8s",
        "login",
        "migration",
        "nginx",
        "oauth",
        "pam",
        "password",
        "permission",
        "policies",
        "policy",
        "rbac",
        "secret",
        "security",
        "session",
        "ssl",
        "sudoers",
        "tls",
        "token",
    }
)
RISKY_PATH_NAMES = frozenset({"schema.sql", "docker-compose"})

RISKY_PATTERNS = {
    label: re.compile(pattern)
    for label, pattern in {
        "eval": r"\beval\s*\(",
        "exec": r"\bexec\s*\(",
        "subprocess": r"\bsubprocess\b",
        "os.system": r"\bos\.system\b",
        "shell=True": r"\bshell\s*=\s*True\b",
        "child_process": r"\bchild_process\b",
        "dangerouslySetInnerHTML": r"\bdangerouslySetInnerHTML\b",
        "innerHTML": r"\binnerHTML\b",
        "document.write": r"\bdocument\.write\b",
        "pickle.loads": r"\bpickle\.loads\b",
        "yaml.load": r"\byaml\.load\s*\("
        r"(?![^)]*,\s*(?:Loader\s*=\s*)?(?:yaml\.)?SafeLoader\s*[,)]\s*)",
        "marshal.loads": r"\bmarshal\.loads\b",
        "unserialize": r"\bunserialize\s*\(",
        "verify=False": r"\bverify\s*=\s*False\b",
        "InsecureSkipVerify": r"\bInsecureSkipVerify\b",
        "NODE_TLS_REJECT_UNAUTHORIZED": r"\bNODE_TLS_REJECT_UNAUTHORIZED\b",
        "private key": r"BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY",
        "AWS access key": r"\bAKIA[0-9A-Z]{16}\b",
        "GitHub token": r"\b(?:ghp_|github_pat_)",
        "chmod 777": r"\bchmod\s+777\b",
        "chmod +s": r"\bchmod\s+\+s\b",
        "setuid": r"\bsetuid\b",
        "sudo": r"\bsudo\s+",
    }.items()
}


def path_is_prose(path: str) -> bool:
    """True when the path carries no behaviour."""
    parts = Path(path).parts
    if any(part in BEHAVIOUR_DIRS for part in parts):
        return False
    if parts and parts[-1] in BEHAVIOUR_NAMES:
        return False
    return path.endswith(PROSE_SUFFIXES)


def has_executable_change(text: str) -> bool:
    """True unless every path the diff touches is prose.

    An empty or unparseable diff is behaviour: nothing to be confident about
    means nothing to skip on.
    """
    return classify_pr_kind(text) != "tidying"


def _classify_paths(paths: list[str]) -> str:
    has_prose = any(path_is_prose(path) for path in paths)
    if not has_prose:
        return "behavior_change"
    return "tidying" if all(path_is_prose(path) for path in paths) else "mixed"


def classify_pr_kind(diff_text: str) -> str:
    return _classify_paths(paths_in_diff(diff_text))


def find_risky_paths(paths: list[str]) -> list[str]:
    risky = []
    for path in paths:
        normalized = path.lower()
        filename = normalized.rsplit("/", 1)[-1]
        segments = re.split(r"[/._ -]+", path)
        words = {segment.lower() for segment in segments}
        for segment in segments:
            words.update(
                word.lower()
                for word in re.split(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", segment)
            )
        if (
            "/.github/workflows/" in f"/{normalized}"
            or filename in RISKY_PATH_NAMES
            or filename.endswith((".tf", ".tfvars", ".tf.json"))
            or filename.startswith(("dockerfile.", "docker-compose."))
            or re.fullmatch(r"compose(?:\..+)?\.ya?ml", filename)
            or any(
                word in RISKY_PATH_WORDS or word.removesuffix("s") in RISKY_PATH_WORDS
                for word in words
            )
        ):
            risky.append(path)
    return risky


def find_risky_patterns(diff_text: str) -> list[str]:
    matches = set()
    for line in diff_text.splitlines():
        if line.startswith("+") and not line.startswith("+++ "):
            for label, pattern in RISKY_PATTERNS.items():
                if pattern.search(line[1:]):
                    matches.add(label)
    return sorted(matches)


def has_intent_input(body: str, linked_issue_count: int) -> bool:
    return linked_issue_count > 0 or bool(re.sub(r"<!--.*?-->", "", body, flags=re.S).strip())


def route_pr(diff_text: str, body: str = "", linked_issue_count: int = 0) -> dict:
    paths = paths_in_diff(diff_text)
    pr_kind = _classify_paths(paths)
    risky_paths = find_risky_paths(paths)
    risky_patterns = find_risky_patterns(diff_text)
    return {
        "pr_kind": pr_kind,
        "risky": bool(risky_paths or risky_patterns),
        "risky_paths": risky_paths,
        "risky_patterns": risky_patterns,
        "code_finder_models": CODE_FINDER_MODEL_COUNTS[pr_kind],
        "run_intent_finder": has_intent_input(body, linked_issue_count),
        "run_security_finder": bool(risky_paths),
    }


def _route_cli(argv: list[str]) -> int:
    if len(argv) not in (1, 2) or (len(argv) == 2 and argv[1] != "--meta-stdin"):
        print("usage: route_diff.py route <unified-diff-file> [--meta-stdin]", file=sys.stderr)
        return 2
    try:
        text = Path(argv[0]).read_text(errors="replace")
    except OSError:
        text = ""
    metadata = {}
    if len(argv) == 2:
        try:
            metadata = json.load(sys.stdin)
        except (ValueError, OSError):
            metadata = {}
    if not isinstance(metadata, dict):
        metadata = {}
    body = metadata.get("body")
    issues = metadata.get("closingIssuesReferences")
    result = route_pr(
        text,
        body if isinstance(body, str) else "",
        len(issues) if isinstance(issues, list) else 0,
    )
    print(json.dumps(result))
    return 0


def main(argv: list[str]) -> int:
    if len(argv) > 1 and argv[0] == "route":
        return _route_cli(argv[1:])
    if len(argv) != 1:
        print("usage: route_diff.py <unified-diff-file>", file=sys.stderr)
        return 2
    try:
        text = Path(argv[0]).read_text(errors="replace")
    except OSError:
        return 0  # unreadable diff: behaviour, like every other unknown
    return 0 if has_executable_change(text) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

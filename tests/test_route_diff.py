"""Tests for pre-review routing (#354) and the legacy observation CLI (#219)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / "daemon" / "route_diff.py"
_spec = importlib.util.spec_from_file_location("route_diff", MODULE_PATH)
assert _spec and _spec.loader
route_diff = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(route_diff)


def _diff(*paths: str) -> str:
    return "".join(
        f"diff --git a/{p} b/{p}\nindex 1111111..2222222 100644\n"
        f"--- a/{p}\n+++ b/{p}\n@@ -1 +1 @@\n-old\n+new\n"
        for p in paths
    )


@pytest.mark.parametrize("path", ["README.md", "docs/adr/0022-x.md", "docs/guide.rst", "n.adoc"])
def test_prose_suffixes_are_prose(path):
    assert route_diff.path_is_prose(path) is True


@pytest.mark.parametrize(
    "path",
    [
        "daemon/review-pr.sh",
        "daemon/extract_json.py",
        ".github/workflows/ci.yml",
        "templates/.env.example",
        "pyproject.toml",
        "src/main.zig",  # a suffix nobody classified still reaches the code role
        "LICENSE",  # no suffix at all
    ],
)
def test_everything_unclassified_is_behaviour(path):
    assert route_diff.path_is_prose(path) is False


@pytest.mark.parametrize(
    "path",
    [
        "requirements.txt",  # a dependency manifest wearing a prose suffix
        "CMakeLists.txt",  # a build script wearing a prose suffix
        "uv.lock",  # a pin bump changes what runs
        "package-lock.json",
    ],
)
def test_manifests_are_behaviour_despite_looking_like_prose(path):
    assert route_diff.path_is_prose(path) is False


@pytest.mark.parametrize(
    "path",
    [
        ".claude/agents/review-agent-code.md",
        "vendor/checkout/.claude/agents/review-agent-intent.md",
        "CLAUDE.md",
        "docs/../CLAUDE.md",
        "AGENTS.md",
    ],
)
def test_instructions_are_behaviour_despite_the_md_suffix(path):
    # The review's own behaviour is written in markdown. Classifying it as prose
    # would drop the code role on a change to the code role itself.
    assert route_diff.path_is_prose(path) is False


def test_one_behaviour_path_among_prose_is_enough():
    assert route_diff.has_executable_change(_diff("README.md", "docs/x.md", "daemon/lib.sh"))


def test_all_prose_is_prose():
    assert route_diff.has_executable_change(_diff("README.md", "docs/x.md")) is False


def test_empty_diff_is_behaviour():
    assert route_diff.has_executable_change("") is True


def test_quoted_non_ascii_path_is_seen():
    # git C-quotes a non-ASCII path in both headers. Reading the `diff --git`
    # line instead would drop it, and a dropped .py path reads as prose that is
    # not there. This is the case that sent the first implementation wrong.
    diff = (
        'diff --git "a/caf\\303\\251.py" "b/caf\\303\\251.py"\n'
        '--- "a/caf\\303\\251.py"\n'
        '+++ "b/caf\\303\\251.py"\n'
        "@@ -1 +1 @@\n-a\n+b\n"
    ) + _diff("README.md")
    assert route_diff.has_executable_change(diff) is True


def test_space_bearing_path_is_classified_by_its_suffix():
    # The path holds a literal " b/", which is what makes the `diff --git`
    # header ambiguous. Its suffix is what decides, not where it lives.
    diff = (
        "diff --git a/docs/my notes b/x.py b/docs/my notes b/x.py\n"
        "--- a/docs/my notes b/x.py\t\n"
        "+++ b/docs/my notes b/x.py\t\n"
        "@@ -1 +1 @@\n-a\n+b\n"
    )
    assert route_diff.has_executable_change(diff) is True


def test_deletion_yields_its_path_from_the_old_side():
    # An added or deleted file has /dev/null on one side; the other side carries
    # the path, so reading both markers is what keeps it.
    diff = (
        "diff --git a/daemon/gone.py b/daemon/gone.py\n"
        "deleted file mode 100644\n"
        "--- a/daemon/gone.py\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n-old\n"
    )
    assert route_diff.has_executable_change(diff) is True


def _cli(tmp_path, text: str) -> int:
    diff_file = tmp_path / "d.diff"
    diff_file.write_text(text)
    return subprocess.run(["python3", str(MODULE_PATH), str(diff_file)]).returncode


def test_cli_exits_zero_on_behaviour(tmp_path):
    assert _cli(tmp_path, _diff("daemon/lib.sh")) == 0


def test_cli_exits_one_on_prose_only(tmp_path):
    assert _cli(tmp_path, _diff("README.md")) == 1


def test_cli_treats_a_missing_file_as_behaviour(tmp_path):
    assert subprocess.run(["python3", str(MODULE_PATH), str(tmp_path / "nope")]).returncode == 0


def test_ledger_record_is_appended_and_parseable(tmp_path):
    # The ledger is what makes the observation survive a foreground run, so a
    # record that does not round-trip through jq answers nothing later.
    lib = REPO_ROOT / "daemon" / "lib.sh"
    subprocess.run(
        [
            "bash",
            "-c",
            f"set -euo pipefail; export PR_REVIEW_STATE_DIR={tmp_path}; source {lib}; "
            "record_route_observation 'https://example/pull/1' abc123 prose-only 0.42; "
            "record_route_observation 'https://example/pull/2' def456 behaviour 1.90",
        ],
        check=True,
    )
    lines = (tmp_path / "route-observations.jsonl").read_text().splitlines()
    records = [json.loads(line) for line in lines]
    assert [r["verdict"] for r in records] == ["prose-only", "behaviour"]
    assert [r["cost_usd"] for r in records] == [0.42, 1.90]
    assert records[0]["sha"] == "abc123"


def test_ledger_records_an_unreported_cost_as_unknown_not_zero(tmp_path):
    lib = REPO_ROOT / "daemon" / "lib.sh"
    subprocess.run(
        [
            "bash",
            "-c",
            f"set -euo pipefail; export PR_REVIEW_STATE_DIR={tmp_path}; source {lib}; "
            "record_route_observation 'https://example/pull/1' abc123 behaviour ''",
        ],
        check=True,
    )
    [record] = [
        json.loads(line)
        for line in (tmp_path / "route-observations.jsonl").read_text().splitlines()
    ]
    assert record["cost_usd"] is None


def test_ledger_encodes_special_characters_and_non_numeric_cost_safely(tmp_path):
    lib = REPO_ROOT / "daemon" / "lib.sh"
    subprocess.run(
        [
            "bash",
            "-c",
            f"set -euo pipefail; export PR_REVIEW_STATE_DIR={tmp_path}; source {lib}; "
            "record_route_observation 'https://example/pull/\"1\"' abc123 behaviour not-a-number",
        ],
        check=True,
    )
    [record] = [
        json.loads(line)
        for line in (tmp_path / "route-observations.jsonl").read_text().splitlines()
    ]
    assert record["pr"] == 'https://example/pull/"1"'
    assert record["cost_usd"] is None


def test_ledger_write_is_best_effort(tmp_path):
    # An absent state dir must not fail a review that otherwise succeeded.
    lib = REPO_ROOT / "daemon" / "lib.sh"
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"set -euo pipefail; export PR_REVIEW_STATE_DIR={tmp_path}/missing; source {lib}; "
            "record_route_observation 'https://example/pull/1' abc123 prose-only 0.42",
        ]
    )
    assert result.returncode == 0


def _rollup(tmp_path) -> str:
    lib = REPO_ROOT / "daemon" / "lib.sh"
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"set -euo pipefail; export PR_REVIEW_STATE_DIR={tmp_path}; source {lib}; "
            "log_route_ledger_rollup",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout + result.stderr


def test_rollup_counts_prose_reviews_and_their_spend(tmp_path):
    (tmp_path / "route-observations.jsonl").write_text(
        '{"ts":"t","pr":"p","sha":"a","verdict":"prose-only","cost_usd":0.42}\n'
        '{"ts":"t","pr":"p","sha":"b","verdict":"behaviour","cost_usd":1.90}\n'
        '{"ts":"t","pr":"p","sha":"c","verdict":"prose-only","cost_usd":0.58}\n'
    )
    out = _rollup(tmp_path)
    assert "2/3 reviews were prose-only" in out
    assert "$1.00" in out  # only the prose-only rows are summed


def test_rollup_counts_an_unreported_cost_as_unknown_not_zero(tmp_path):
    (tmp_path / "route-observations.jsonl").write_text(
        '{"ts":"t","pr":"p","sha":"a","verdict":"prose-only","cost_usd":0.42}\n'
        '{"ts":"t","pr":"p","sha":"b","verdict":"prose-only","cost_usd":null}\n'
        '{"ts":"t","pr":"p","sha":"c","verdict":"behaviour","cost_usd":null}\n'
    )
    out = _rollup(tmp_path)
    assert "2/3 reviews were prose-only" in out
    assert "$0.42 (cost unknown for 1 of them)" in out


def test_rollup_is_silent_without_a_ledger(tmp_path):
    assert "routing ledger" not in _rollup(tmp_path)


def test_ledger_records_a_commit_once(tmp_path):
    # A failed tick logs its cost on the way out and the next tick retries the
    # same sha; counting that commit twice would bend the prose-only share.
    lib = REPO_ROOT / "daemon" / "lib.sh"
    subprocess.run(
        [
            "bash",
            "-c",
            f"set -euo pipefail; export PR_REVIEW_STATE_DIR={tmp_path}; source {lib}; "
            "record_route_observation 'https://example/pull/1' abc123 prose-only 0.10; "
            "record_route_observation 'https://example/pull/1' abc123 prose-only 0.42; "
            "record_route_observation 'https://example/pull/1' def456 behaviour 1.90",
        ],
        check=True,
    )
    records = [
        json.loads(line)
        for line in (tmp_path / "route-observations.jsonl").read_text().splitlines()
    ]
    assert [r["sha"] for r in records] == ["abc123", "def456"]
    assert records[0]["cost_usd"] == 0.10  # first write wins


def test_a_rename_out_of_a_code_suffix_is_behaviour():
    # `foo.py` becomes `foo.md`: the surviving name reads as prose, but code
    # was removed, so the classifier has to see the side that is gone.
    diff = (
        "diff --git a/foo.py b/foo.md\n"
        "similarity index 90%\nrename from foo.py\nrename to foo.md\n"
        "--- a/foo.py\n+++ b/foo.md\n@@ -1 +1 @@\n-a\n+b\n"
    )
    assert route_diff.has_executable_change(diff) is True


def test_a_pure_rename_between_prose_names_stays_prose():
    diff = "diff --git a/a.md b/b.md\nsimilarity index 100%\nrename from a.md\nrename to b.md\n"
    assert route_diff.has_executable_change(diff) is False


@pytest.mark.parametrize(
    ("paths", "kind"),
    [
        (("README.md",), "tidying"),
        (("main.py",), "behavior_change"),
        (("README.md", "main.py"), "mixed"),
        ((), "behavior_change"),
    ],
)
def test_only_risk_requests_a_second_code_finder(paths, kind):
    diff = _diff(*paths)
    assert route_diff.classify_pr_kind(diff) == kind
    assert route_diff.route_pr(diff) == {
        "pr_kind": kind,
        "risky": False,
        "risky_paths": [],
        "semgrep_findings": [],
        "model_risky": False,
        "code_finder_models": 1,
        "run_intent_finder": False,
        "intent_reason": "no_description_or_linked_issue",
        "run_security_finder": False,
    }
    if paths:
        result = route_diff.route_pr(diff, model_risky=True)
        assert result["risky"] is True
        assert result["model_risky"] is True
        assert result["code_finder_models"] == 2
        assert result["run_security_finder"] is True


def test_routes_paths_to_security_finder():
    risky = [
        "src/Auth/Login.py",
        "src/sessionToken.ts",
        "config/permissions.yml",
        ".github/workflows/test.yml",
        "deploy/Dockerfile.prod",
        "deploy/docker-compose.override.yml",
        "infra/main.tf",
        "db/migrations/123.sql",
        "db/schema.sql",
    ]
    result = route_diff.route_pr(_diff("src/authority.py", "src/theme.py", *risky))
    assert result["risky"] is True
    assert result["risky_paths"] == risky
    assert result["semgrep_findings"] == []
    assert result["run_security_finder"] is True
    assert result["code_finder_models"] == 2


@pytest.mark.parametrize("path", ["src/TLSConfig.java", "src/JWTFilter.java"])
def test_risky_paths_recognize_acronym_prefixes(path):
    assert route_diff.find_risky_paths([path, "src/HTTPConfig.java"]) == [path]


@pytest.mark.parametrize("path", ["deploy/HAProxy.cfg", "src/ACLs.py"])
def test_risky_paths_preserve_unsplit_tokens(path):
    assert route_diff.find_risky_paths([path]) == [path]


@pytest.mark.parametrize(
    "path",
    ["compose.yaml", "deploy/compose.yml", "deploy/compose.local.yaml", "deploy/Compose.dev.YML"],
)
def test_risky_paths_recognize_compose_v2_yaml(path):
    assert route_diff.find_risky_paths([path, "compose.py", "compose.yaml.bak"]) == [path]


def test_tokens_alone_do_not_route_to_security_finder():
    diff = _diff("main.py").replace("+new", "+eval(value)")
    result = route_diff.route_pr(diff)
    assert result["risky"] is False
    assert result["run_security_finder"] is False


def test_semgrep_findings_request_security_and_a_second_code_finder():
    findings = ["some.security.rule"]
    result = route_diff.route_pr(_diff("main.py"), semgrep_findings=findings)
    assert result["risky"] is True
    assert result["run_security_finder"] is True
    assert result["semgrep_findings"] == findings
    assert result["code_finder_models"] == 2


@pytest.mark.parametrize(
    "rule_ids", [[], ["security.rule-b", "security.rule-a", "security.rule-a"]]
)
def test_semgrep_reports_rules_for_surviving_changed_files(tmp_path, monkeypatch, rule_ids):
    (tmp_path / "working file.py").touch()
    (tmp_path / "-option.py").touch()
    (tmp_path / "not-changed.py").touch()
    (tmp_path / "symlink.py").symlink_to(tmp_path / "not-changed.py")
    binary = str(tmp_path / "bin" / "semgrep")
    monkeypatch.setattr(route_diff, "_resolve_semgrep_binary", lambda: binary)

    def run(args, **kwargs):
        assert args[:5] == [binary, "--config", "p/security-audit", "--json", "--quiet"]
        assert "--disable-nosem" in args[: args.index("--")]
        assert args[args.index("--") + 1 :] == ["./working file.py", "./-option.py"]
        assert kwargs["cwd"] == tmp_path
        return subprocess.CompletedProcess(
            args, 0, json.dumps({"results": [{"check_id": rule} for rule in rule_ids]})
        )

    monkeypatch.setattr(route_diff.subprocess, "run", run)
    findings = route_diff.find_semgrep_risks(
        ["working file.py", "-option.py", "deleted.py", "symlink.py", "../outside.py"], tmp_path
    )
    assert findings == sorted(set(rule_ids))


@pytest.mark.parametrize(
    ("failure", "warning"),
    [
        (FileNotFoundError(), "unavailable"),
        (subprocess.TimeoutExpired("semgrep", 60), "timed out"),
        (subprocess.CompletedProcess(["semgrep"], 2, b"invalid"), "invalid JSON (exit 2)"),
        (subprocess.CompletedProcess(["semgrep"], 2, b'{"results":[]}'), "errors (exit 2)"),
    ],
)
def test_semgrep_errors_disable_the_signal_without_aborting(
    tmp_path, monkeypatch, capsys, failure, warning
):
    (tmp_path / "main.py").touch()
    monkeypatch.setattr(route_diff, "_resolve_semgrep_binary", lambda: "/usr/local/bin/semgrep")

    def run(*args, **kwargs):
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(route_diff.subprocess, "run", run)
    result = route_diff.route_pr(_diff("main.py"), repo_dir=tmp_path)
    assert result["semgrep_findings"] == []
    assert result["run_security_finder"] is False
    assert warning in capsys.readouterr().err


@pytest.mark.parametrize(
    ("executable_locations", "expected"),
    [
        (("sibling", "venv", "path"), ["sibling"]),
        (("venv", "path"), ["venv"]),
        (("path",), ["path"]),
        ((), []),
    ],
)
def test_semgrep_uses_installed_binary_in_preference_order(
    tmp_path, monkeypatch, capsys, executable_locations, expected
):
    operator_checkout = tmp_path / "operator"
    monkeypatch.setattr(route_diff, "__file__", str(operator_checkout / "daemon/route_diff.py"))
    python_bin = tmp_path / "active-env/bin/python"
    monkeypatch.setattr(sys, "executable", str(python_bin))
    locations = {
        "sibling": python_bin.parent,
        "venv": operator_checkout / ".venv/bin",
        "path": tmp_path / "path",
    }
    monkeypatch.setenv("PATH", str(locations["path"]))

    for location, directory in locations.items():
        directory.mkdir(parents=True)
        binary = directory / "semgrep"
        binary.write_text(
            "#!/bin/sh\nprintf '%s' '" + json.dumps({"results": [{"check_id": location}]}) + "'\n"
        )
        if location in executable_locations:
            binary.chmod(0o755)

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "main.py").touch()
    assert route_diff.find_semgrep_risks(["main.py"], scratch) == expected
    if not expected:
        assert "executable not found" in capsys.readouterr().err


@pytest.mark.parametrize("paths", [(), ("deleted.py",), ("auth.py",), ("README.md",)])
def test_router_skips_semgrep_with_no_targets_or_when_not_needed(tmp_path, monkeypatch, paths):
    (tmp_path / "auth.py").touch()
    (tmp_path / "README.md").touch()

    def unexpected_run(*args, **kwargs):
        pytest.fail("invoked Semgrep without any applicable target")

    monkeypatch.setattr(route_diff.subprocess, "run", unexpected_run)
    assert route_diff.route_pr(_diff(*paths), repo_dir=tmp_path)["semgrep_findings"] == []


def _diagnostic(path, rule, first, last):
    return {
        "path": path,
        "check_id": rule,
        "start": {"line": first},
        "end": {"line": last},
        "extra": {"message": "raw scanner output", "lines": "private source"},
    }


def test_local_rule_ids_do_not_expose_the_operator_config_path(tmp_path, monkeypatch):
    (tmp_path / "main.py").touch()
    monkeypatch.setattr(route_diff, "_resolve_semgrep_binary", lambda: "semgrep")

    def scan(args, **kwargs):
        assert "--no-rewrite-rule-ids" in args[: args.index("--")]
        return subprocess.CompletedProcess(args, 0, '{"results":[]}')

    monkeypatch.setattr(route_diff.subprocess, "run", scan)
    route_diff.find_semgrep_risks(["main.py"], tmp_path, config="local.yml")


@pytest.mark.parametrize("enabled,failed", [(True, False), (False, False), (True, True)])
def test_location_hints_reuse_successful_scan_without_changing_routing(
    tmp_path, monkeypatch, enabled, failed
):
    (tmp_path / "main.py").touch()
    diff = _diff("main.py").replace("@@ -1 +1 @@", "@@ -4 +4 @@")
    match = _diagnostic("./main.py", "test.rule-1", 2, 5)
    results = [
        match,
        match,
        _diagnostic("other.py", "outside", 4, 4),
        _diagnostic("../main.py", "invalid", 4, 4),
        _diagnostic("main.py", "old", 1, 3),
        _diagnostic("main.py", "invalid string", 4, 4),
        _diagnostic("main.py", "bad", True, 4),
        _diagnostic("main.py", "bad", 4, None),
    ]
    scans = []

    def scan(args, **kwargs):
        scans.append(args)
        return subprocess.CompletedProcess(args, int(failed), json.dumps({"results": results}))

    monkeypatch.setattr(route_diff, "_resolve_semgrep_binary", lambda: "semgrep")
    monkeypatch.setattr(route_diff.subprocess, "run", scan)
    route = route_diff.route_pr(diff, repo_dir=tmp_path, context=enabled)
    assert len(scans) == 1
    assert route == route_diff.route_pr(
        diff, semgrep_findings=sorted({item["check_id"] for item in results})
    )
    hints = tmp_path / ".pr-review-semgrep.json"
    assert hints.exists() is (enabled and not failed)
    if hints.exists():
        assert json.loads(hints.read_text()) == [
            {"path": "main.py", "rule": "test.rule-1", "line": 4}
        ]


def test_location_hints_bound_complete_records_and_reject_existing_paths(tmp_path):
    results = [_diagnostic("main.py", f"test.{i}", 1, 1) for i in range(100)]
    args = tmp_path, _diff("main.py"), ["./main.py"], results
    route_diff._write_semgrep_locations(*args)
    hints = tmp_path / ".pr-review-semgrep.json"
    assert len(hints.read_bytes()) <= 2048
    assert 0 < len(json.loads(hints.read_text())) < len(results)
    with pytest.raises(FileExistsError):
        route_diff._write_semgrep_locations(*args)


def test_only_security_roles_get_the_static_location_hint(tmp_path):
    (tmp_path / ".pr-review-semgrep.json").write_text("[]")
    result = subprocess.run(
        [
            "bash",
            "-c",
            """
            source "$1/lib.sh"
            SCRATCH="$2"
            PRA_CONTEXT_MAP=1
            print_context_hint code
            print_context_hint intent
            print_context_hint security
            PRA_CONTEXT_MAP=0
            print_context_hint security
        """,
            "_",
            MODULE_PATH.parent,
            tmp_path,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.count(".pr-review-semgrep.json") == 1


@pytest.mark.parametrize("cli_override", [False, True])
def test_route_cli_scans_the_checkout_with_config_from_env_or_cli(
    tmp_path, monkeypatch, cli_override
):
    (tmp_path / "main.py").touch()
    diff_file = tmp_path / "pr.diff"
    diff_file.write_text(_diff("main.py"))
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    python = fake_bin / "python3"
    python.symlink_to(sys.executable)
    semgrep = fake_bin / "semgrep"
    semgrep.write_text(
        '#!/bin/sh\ntest -f ./main.py || exit 2\nprintf \'{"results":[{"check_id":"%s"}]}\' "$2"\n'
    )
    semgrep.chmod(0o755)
    monkeypatch.setenv("SEMGREP_CONFIG", "p/test-env")
    args = [str(python), str(MODULE_PATH), "route", str(diff_file), "--repo-dir", str(tmp_path)]
    if cli_override:
        args += ["--semgrep-config", "p/test-cli"]
    result = subprocess.run(args, capture_output=True, text=True, check=True)
    payload = json.loads(result.stdout)
    assert payload["semgrep_findings"] == ["p/test-cli" if cli_override else "p/test-env"]
    assert payload["run_security_finder"] is True


@pytest.mark.parametrize(
    ("body", "issues", "expected", "reason"),
    [
        ("", 0, False, "no_description_or_linked_issue"),
        ("  <!-- Describe changes\n here -->\n  ", 0, False, "no_description_or_linked_issue"),
        ("<!-- Overview -->\nDocument the result.", 0, True, "actionable_description"),
        ("", 1, True, "linked_issue"),
        ("Document the result.", 1, True, "description_and_linked_issue"),
        ("## Summary\nTBD\n## Test plan\n- [ ]\n", 0, False, "no_actionable_requirement"),
        ("Fixes #123\nRelated to #431\n", 0, False, "no_actionable_requirement"),
        (
            "## Checklist\n- [x] Tests added\n- [x] Lint passes\n",
            0,
            False,
            "no_actionable_requirement",
        ),
        (
            "Co-authored-by: Alice <a@example.com>\nhttps://example.com/pr/1\n",
            0,
            False,
            "no_actionable_requirement",
        ),
        ("minor cleanup", 0, False, "no_actionable_requirement"),
        ("Fixes #123 by guarding total == 0.", 0, True, "actionable_description"),
        ("# Guard total == 0 in coverage_percent", 0, True, "actionable_description"),
    ],
)
def test_route_intent_depends_on_description_or_linked_issue(body, issues, expected, reason):
    route = route_diff.route_pr("", body, issues)
    assert route["run_intent_finder"] is expected
    assert route["intent_reason"] == reason


def test_unfilled_pr_template_skips_intent_finder():
    template = (REPO_ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md").read_text(encoding="utf-8")
    route = route_diff.route_pr(_diff("daemon/coverage.py"), template, 0)
    assert route["run_intent_finder"] is False
    assert route["intent_reason"] == "no_actionable_requirement"


def test_frozen_empty_linked_issue_skips_intent_while_preserving_risk_override():
    route = route_diff.route_pr(
        _diff("src/auth/token.py"),
        "minor cleanup",
        1,
        linked_issues=[{"number": 42, "title": "", "body": "TBD"}],
    )
    assert route["run_intent_finder"] is False
    assert route["intent_reason"] == "no_actionable_requirement"
    assert route["risky"] is True
    assert route["code_finder_models"] == 2
    assert route["run_security_finder"] is True


def test_bare_issue_ref_check_is_linear_on_repeated_urls():
    adversarial = "https://example.com/a," * 100 + " trailing"
    assert route_diff.classify_intent_input(adversarial, 0) == (True, "actionable_description")
    assert route_diff.classify_intent_input("https://example.com/a," * 100, 0) == (
        False,
        "no_actionable_requirement",
    )


def test_actionable_requirement_under_checklist_runs_intent():
    body = "## Checklist\n- [x] Return 404 when the user is missing\n"
    assert route_diff.classify_intent_input(body, 0) == (True, "actionable_description")


def test_route_cli_reads_metadata(tmp_path):
    diff_file = tmp_path / "pr.diff"
    diff_file.write_text(_diff("src/auth.py", "README.md"))
    result = subprocess.run(
        ["python3", str(MODULE_PATH), "route", str(diff_file), "--meta-stdin"],
        input=json.dumps({"body": None, "closingIssuesReferences": [{"number": 42}]}),
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout) == route_diff.route_pr(diff_file.read_text(), "", 1)


@pytest.mark.parametrize("metadata", [None, "invalid JSON", "null"])
def test_route_cli_missing_diff_and_metadata_use_defaults(tmp_path, metadata):
    args = ["python3", str(MODULE_PATH), "route", str(tmp_path / "missing.diff")]
    if metadata is not None:
        args.append("--meta-stdin")
    result = subprocess.run(args, input=metadata, capture_output=True, text=True, check=True)
    assert json.loads(result.stdout) == route_diff.route_pr("")

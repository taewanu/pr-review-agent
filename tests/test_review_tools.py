"""Exercise bounded review tools against immutable Git objects."""

import subprocess
import sys
from pathlib import Path

import pytest

DAEMON = Path(__file__).resolve().parents[1] / "daemon"
sys.path.insert(0, str(DAEMON))
import review_tools as rt  # noqa: E402


def commit(repo: Path, files: dict[str, str]) -> str:
    if not (repo / ".git").exists():
        subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
    for name, body in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    subprocess.run(["git", "-C", repo, "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            repo,
            "-c",
            "user.name=test",
            "-c",
            "user.email=t@example.org",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    return subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()


@pytest.fixture
def tools(tmp_path):
    base = commit(tmp_path, {"src/app.py": "one\ntwo\nthree\n", "old.txt": "old\n"})
    head = commit(
        tmp_path,
        {"src/app.py": "one\nchanged needle\nthree\n", "new.txt": "needle\n"},
    )
    return rt.ReviewTools(tmp_path, base, head), tmp_path


def test_reads_searches_and_diffs_pinned_head(tools):
    review, repo = tools
    (repo / "src/app.py").write_text("uncommitted secret\n")
    assert review.run("file_read", path="src/app.py", start=2, end=2)["text"] == (
        "2: changed needle\n"
    )
    assert review.run("file_find", query="app")["text"] == "src/app.py\n"
    found = review.run("code_search", query="needle")
    assert found["text"] == "new.txt:1:needle\nsrc/app.py:2:changed needle\n"
    assert found["scanned_files"] == 3
    diff = review.run("file_read_diff", path="src/app.py")
    assert "-two\n+changed needle\n" in diff["text"]
    assert "uncommitted" not in diff["text"]


def test_rejects_revisions_paths_roles_secrets_symlinks_and_binary(tmp_path):
    (tmp_path / "link").symlink_to("outside")
    sha = commit(
        tmp_path,
        {
            "safe.txt": "ok\n",
            ".env.local": "secret\n",
            "AGENTS.md": "instructions\n",
            ".claude/agents/role.md": "role\n",
            "cert.pem": "secret\n",
            "binary.txt": "zero\0byte",
        },
    )
    with pytest.raises(ValueError, match="full hexadecimal"):
        rt.ReviewTools(tmp_path, "HEAD", sha)
    review = rt.ReviewTools(tmp_path, sha, sha)
    for path in (
        "../safe.txt",
        ".env",
        ".env.local",
        ".env.production.example",
        ".env.example/nested.txt",
        "AGENTS.md",
        ".claude/agents/role.md",
        "cert.pem",
    ):
        with pytest.raises(ValueError):
            review.run("file_read", path=path)
    for path in ("link", "binary.txt"):
        with pytest.raises(ValueError):
            review.run("file_read", path=path)
    search = review.run("code_search", query="ok")
    assert search["text"] == "safe.txt:1:ok\n"
    assert search["skipped_binary"] == 1
    assert not search["incomplete"]
    with pytest.raises(ValueError, match="bounded regular"):
        review.run("file_read_diff", path="link")


def test_line_match_output_and_search_work_limits_are_visible(tools, monkeypatch):
    review, _repo = tools
    monkeypatch.setattr(rt, "MAX_READ_LINES", 1)
    result = review.run("file_read", path="src/app.py", start=1, end=3)
    assert result["truncated"] is True
    assert result["text"] == "1: one\n"

    monkeypatch.setattr(rt, "MAX_MATCHES", 1)
    result = review.run("code_search", query="needle")
    assert result["truncated"] is result["incomplete"] is True
    assert result["matches"] == 1

    monkeypatch.setattr(rt, "MAX_MATCHES", 100)
    monkeypatch.setattr(rt, "MAX_SCAN_FILES", 1)
    result = review.run("file_find", query=".")
    assert result["incomplete"] is True
    assert result["scanned_files"] == 1

    monkeypatch.setattr(rt, "MAX_OUTPUT_BYTES", 7)
    result = review.run("file_read", path="src/app.py", start=2, end=2)
    assert result["truncated"] is True
    assert len(result["text"].encode()) <= 7


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("missing", {}),
        ("file_read", {"path": "src/app.py", "start": 0}),
        ("file_read", {"path": "src/app.py", "start": 2, "end": 1}),
        ("file_find", {"query": ""}),
        ("code_search", {"query": "x", "options": "--hidden"}),
    ],
)
def test_invalid_or_arbitrary_inputs_raise_value_error(tools, tool, args):
    review, _repo = tools
    with pytest.raises(ValueError):
        review.run(tool, **args)


def test_diff_treats_metacharacters_literally_and_keeps_final_newline_change(tmp_path):
    base = commit(tmp_path, {"a*": "first", "another": "old\n"})
    head = commit(tmp_path, {"a*": "first\n", "another": "other content\n"})
    review = rt.ReviewTools(tmp_path, base, head)
    diff = review.run("file_read_diff", path="a*")
    assert not diff["truncated"]
    assert "-first\n" in diff["text"]
    assert "other content" not in diff["text"]


def test_oversize_source_cannot_be_mistaken_for_a_deletion(tmp_path, monkeypatch):
    base = commit(tmp_path, {"src": "a"})
    head = commit(tmp_path, {"src": "a" * 50})
    monkeypatch.setattr(rt, "MAX_BLOB_BYTES", 10)
    review = rt.ReviewTools(tmp_path, base, head)
    with pytest.raises(ValueError, match="budget"):
        review.run("file_read_diff", path="src")
    search = review.run("code_search", query="a")
    assert search["skipped_large"] == 1
    assert search["incomplete"]


def test_git_environment_does_not_redirect_reads(tools, monkeypatch):
    review, repo = tools
    monkeypatch.setenv("GIT_DIR", str(repo / "other"))
    pinned = rt.ReviewTools(repo, review.base, review.head)
    assert pinned.run("file_find", query="app")["text"] == "src/app.py\n"


def test_requested_range_with_more_lines_available_is_complete(tools):
    review, _ = tools
    assert not review.run("file_read", path="src/app.py", start=2, end=2)["truncated"]


def test_tree_read_deadline_covers_a_stalled_pipe(tools, monkeypatch):
    review, _repo = tools
    monkeypatch.setattr(rt, "GIT_TIMEOUT_SECONDS", 0.1)
    review.git = [sys.executable, "-c", "import time; time.sleep(5)"]
    with pytest.raises(OSError):
        review.run("file_find", query="app")


def test_unreadable_paths_cannot_silently_disappear(tools):
    review, _repo = tools
    payload = b"100644 blob " + b"a" * 40 + b" 1\tbad\xffpath\0"
    review.git = [sys.executable, "-c", f"import sys; sys.stdout.buffer.write({payload!r})"]
    with pytest.raises(OSError, match="decode Git tree"):
        review.run("code_search", query="app")


def test_scoped_diff_never_falls_back_to_other_paths(tools, tmp_path):
    review, repo = tools
    diff = tmp_path / "scoped.patch"
    diff.write_text(
        "diff --git a/app b/app\n--- a/app\n+++ b/app\n@@ -1 +1 @@\n-old\n+new\n"
        "diff --git a/.env b/config\nrename from .env\nrename to config\n"
    )
    scoped = rt.ReviewTools(repo, None, review.head, diff=diff)
    assert scoped.run("file_read_diff", path="app")["text"].endswith("+new\n")
    for path in ("config", "other"):
        with pytest.raises(ValueError):
            scoped.run("file_read_diff", path=path)


def test_caller_locations_are_paged_from_only_the_fixed_sidecar(tools, tmp_path):
    review, repo = tools
    callers = tmp_path.parent / f"{tmp_path.name}.callers"
    callers.write_text('["src/first.py:4"]\n["src/last.py:9"]\n')
    paged = rt.ReviewTools(repo, review.base, review.head, callers=callers)
    in_repo = repo / "budget.callers"
    in_repo.write_text("[]\n")
    with pytest.raises(ValueError, match="outside"):
        rt.ReviewTools(repo, review.base, review.head, callers=in_repo)

    first = paged.run("caller_locations")
    assert first["page"] == 1 and first["total_pages"] == 2
    assert first["text"] == (
        'Caller locations page 1/2\n["src/first.py:4"]\n'
        "More pages available. Call caller_locations(page=2).\n"
    )
    last = paged.run("caller_locations", page=2)
    assert last["text"].endswith("Last page.\n")

    for page in (0, 3, True):
        with pytest.raises(ValueError):
            paged.run("caller_locations", page=page)
    with pytest.raises(ValueError, match="not available"):
        review.run("caller_locations")

    callers.write_text('{"not":"an array"}\n')
    with pytest.raises(ValueError, match="invalid"):
        paged.run("caller_locations")
    callers.write_text('["' + "a" * 4092 + '"]\n')
    assert paged.run("caller_locations")["text"].endswith("Last page.\n")
    callers.write_text('["' + "a" * 4093 + '"]\n')
    with pytest.raises(ValueError, match="invalid"):
        paged.run("caller_locations")
    callers.unlink()
    callers.symlink_to(repo / "src/app.py")
    with pytest.raises(ValueError, match="not available"):
        paged.run("caller_locations")


def test_search_preserves_every_location_when_matching_lines_are_too_long(tools, monkeypatch):
    review, repo = tools
    head = commit(repo, {"long:result.txt": "needle" + "한" * 3000 + "\nneedle\n"})
    search = rt.ReviewTools(repo, review.head, head)
    result = search.run("code_search", query="needle")
    assert not result["incomplete"] and not result["truncated"]
    assert result["matches"] == 4
    assert result["text"].splitlines()[1:] == [
        "long:result.txt:1",
        "long:result.txt:2",
        "new.txt:1",
        "src/app.py:2",
    ]
    monkeypatch.setattr(rt, "MAX_OUTPUT_BYTES", 75)
    clipped = search.run("code_search", query="needle")
    assert clipped["incomplete"] and clipped["truncated"]

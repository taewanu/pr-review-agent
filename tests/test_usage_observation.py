import importlib.util
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "daemon" / "usage_observation.py"
spec = importlib.util.spec_from_file_location("usage_observation", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_shell_records_live_and_dry_runs_under_nounset(tmp_path):
    (tmp_path / "usage").write_text('{"usage": []}')
    subprocess.run(
        [
            "bash",
            "-euc",
            """
            source "$1/daemon/lib.sh"
            PR_REVIEW_STATE_DIR="$2" PR_URL=pr HEAD_OID=sha
            for DRY_RUN in 0 1; do
              record_usage_observation "$2/usage" agy model code
            done
            """,
            "bash",
            ROOT,
            tmp_path,
        ],
        check=True,
    )
    lines = (tmp_path / "usage-observations.jsonl").read_text().splitlines()
    assert [json.loads(line)["dry_run"] for line in lines] == [False, True]


def test_concurrent_observations_are_complete_and_prompt_free(tmp_path):
    sidecar = tmp_path / "usage.json"
    sidecar.write_text(
        json.dumps(
            {
                "usage": [{"input_tokens": 10, "output_tokens": 2}],
                "tool_calls": 3,
                "tools": {"read": 2, "context": 1, "repeat": -1, "reread": True, "path": "secret"},
                "prompt": "must not persist",
            }
        )
    )
    ledger = tmp_path / "usage-observations.jsonl"

    def append(n):
        module.append_observation(
            ledger,
            sidecar,
            harness="agy",
            model="model-a",
            role=f"role-{n}",
            pr="https://github.com/o/r/pull/1",
            sha="abc123",
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(append, range(100)))
    observations = [json.loads(line) for line in ledger.read_text().splitlines()]
    assert sorted(item["role"] for item in observations) == sorted(f"role-{n}" for n in range(100))
    assert all(item["usage"] == [{"input_tokens": 10, "output_tokens": 2}] for item in observations)
    assert "prompt" not in ledger.read_text()
    assert all(item["tools"] == {"read": 2, "context": 1} for item in observations)
    assert "secret" not in ledger.read_text()


def test_symlink_sidecar_and_ledger_are_rejected(tmp_path):
    real_sidecar = tmp_path / "real-usage"
    real_sidecar.write_text('{"usage": []}')
    sidecar = tmp_path / "usage"
    sidecar.symlink_to(real_sidecar)
    ledger = tmp_path / "ledger"
    module.append_observation(
        ledger,
        sidecar,
        harness="agy",
        model="model-a",
        role="code",
        pr="pr",
        sha="sha",
    )
    assert not ledger.exists()

    target = tmp_path / "target"
    target.write_text("original")
    ledger.symlink_to(target)
    with suppress(OSError):
        module.append_observation(
            ledger,
            real_sidecar,
            harness="agy",
            model="model-a",
            role="code",
            pr="pr",
            sha="sha",
        )
    assert target.read_text() == "original"


def test_fifo_ledger_is_rejected_without_opening_it(tmp_path):
    sidecar = tmp_path / "usage"
    sidecar.write_text('{"usage": []}')
    ledger = tmp_path / "ledger"
    import os

    os.mkfifo(ledger)
    module.append_observation(
        ledger,
        sidecar,
        harness="agy",
        model="model-a",
        role="code",
        pr="pr",
        sha="sha",
    )

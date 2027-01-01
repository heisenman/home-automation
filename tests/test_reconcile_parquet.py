"""Parquet archive pull (ADR-0018): the port-47222 allow-list, failure reporting, and the merge itself."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests._harness import run_module  # noqa: E402

AGENT = ROOT / "failover/cluster-ssh/reconcile-agent.sh"
REPO = "/home/visko/home_automation"
REL = "year=2026/month=07/2026-07.parquet"


def _allowed(cmd):
    r = subprocess.run(["bash", str(AGENT)], capture_output=True, text=True,
                       env={**os.environ, "RECONCILE_AGENT_DRYRUN": "1", "SSH_ORIGINAL_COMMAND": cmd})
    return r.returncode == 0 and r.stdout.startswith("ALLOW")


def test_agent_allows_partition_paths():
    assert _allowed(f"scp -f {REPO}/instance/db/parquet/{REL}")
    assert _allowed(f"cd {REPO} && bash failover/reconcile-parquet.sh --merge '{REL}' "
                    "/tmp/pq-local-12.parquet; rm -f /tmp/pq-local-12.parquet")


def test_agent_still_refuses_everything_else():
    for cmd in ("id", "", "scp -f /etc/passwd", f"scp -f {REPO}/../.ssh/id_cluster",
                f"scp -f {REPO}/year=2026;id", f"scp -f {REPO}/year=$(id)", f"scp -t {REPO}/{REL}",
                f"cd {REPO} && bash failover/reconcile-parquet.sh --merge 'a=b';id' /tmp/pq-local-1.parquet"):
        assert not _allowed(cmd), cmd


def _write(path, rows):
    import pyarrow as pa
    import pyarrow.parquet as pq
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = ("device_id", "ts", "metric", "value")
    pq.write_table(pa.table({c: [r[i] for r in rows] for i, c in enumerate(cols)}), path)


def _box(tmp, scp_ok):
    """A throwaway checkout whose ssh/scp are stubs: ssh lists one partition, scp copies it or fails."""
    (tmp / "failover").mkdir()
    (tmp / "failover/reconcile-parquet.sh").write_text((ROOT / "failover/reconcile-parquet.sh").read_text())
    _write(tmp / "peer.parquet", [("b", "t1", "m", 1.0), ("a", "t1", "m", 5.0), ("a", "t2", "m", 2.0)])
    _write(tmp / "instance/db/parquet" / REL, [("a", "t1", "m", 3.0), ("c", "t1", "m", 9.0)])
    b = tmp / "bin"
    b.mkdir()
    (b / "ssh").write_text(f"#!/bin/bash\necho {REL}\n")
    (b / "scp").write_text("#!/bin/bash\n" + (f'cp {tmp}/peer.parquet "${{@: -1}}"\n' if scp_ok
                                              else "echo refused >&2; exit 1\n"))
    for f in b.iterdir():
        f.chmod(0o755)
    env = {**os.environ, "PATH": f"{b}:{os.environ['PATH']}", "PEER_HOST": "x", "PYBIN": sys.executable,
           "RECONCILE_RETRY_S": "0"}
    return subprocess.run(["bash", str(tmp / "failover/reconcile-parquet.sh"), "--pull"],
                          capture_output=True, text=True, env=env)


def test_pull_merges_distinct_union():
    import pyarrow.parquet as pq
    with tempfile.TemporaryDirectory() as d:
        r = _box(Path(d), scp_ok=True)
        assert r.returncode == 0, r.stdout + r.stderr
        got = pq.ParquetFile(Path(d) / "instance/db/parquet" / REL).read().to_pydict()
        rows = list(zip(got["device_id"], got["ts"], got["value"]))
        assert rows == [("a", "t1", 5.0), ("a", "t2", 2.0), ("b", "t1", 1.0), ("c", "t1", 9.0)], rows


def test_pull_fails_loudly_when_copies_fail():
    with tempfile.TemporaryDirectory() as d:
        r = _box(Path(d), scp_ok=False)
        assert r.returncode == 1
        assert "COPY FAILED: refused" in r.stdout


if __name__ == "__main__":
    sys.exit(run_module(globals()))

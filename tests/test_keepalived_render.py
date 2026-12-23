"""failover/deploy.sh --render: unicast block only when both addresses are set; never leaves a placeholder."""
import re
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BASE = "ROLE=primary\nVIP=192.168.1.200\nVRID=61\nIFACE=eno1\n"


def _render(tmp_path, env):
    (tmp_path / "failover").mkdir()
    (tmp_path / "instance").mkdir()
    for n in ("deploy.sh", "keepalived.conf.tmpl"):
        shutil.copy(REPO / "failover" / n, tmp_path / "failover" / n)
    (tmp_path / "instance" / "cluster.env").write_text(env)
    return subprocess.run(["bash", str(tmp_path / "failover/deploy.sh"), "--render"], capture_output=True, text=True,
                          env={"PATH": "/usr/bin:/bin"})


def _live(out):     # config lines without comments
    return "\n".join(line.split("#")[0].rstrip() for line in out.splitlines())


def test_multicast_by_default(tmp_path):
    r = _render(tmp_path, BASE)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "unicast" not in _live(r.stdout) and "@" not in _live(r.stdout)
    assert _live(r.stdout).count("{") == _live(r.stdout).count("}")


def test_unicast_when_both_set(tmp_path):
    r = _render(tmp_path, BASE + "UNICAST_SRC=192.168.1.210\nUNICAST_PEER=192.168.1.245\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert re.search(r"unicast_src_ip 192\.168\.1\.210\n\s+unicast_peer \{\n\s+192\.168\.1\.245\n\s+\}", r.stdout)
    assert "@" not in _live(r.stdout)


def test_half_set_is_refused(tmp_path):
    assert _render(tmp_path, BASE + "UNICAST_SRC=192.168.1.210\n").returncode != 0

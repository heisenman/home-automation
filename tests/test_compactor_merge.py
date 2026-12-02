"""The compactor's month merge (server/storage/compactor): streamed row group by row group, new rows spliced in, written
beside the old file and swapped in. 2026-12-02: the in-memory merge of November's 31 M rows failed ha-2 over three
evenings, and wrote the month in place."""
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
pa = pytest.importorskip("pyarrow")
pq = pytest.importorskip("pyarrow.parquet")

from server.storage import compactor as C  # noqa: E402


def _t(rows):
    cols = list(zip(*rows))
    return pa.table({f.name: list(c) for f, c in zip(C._SCHEMA, cols)}, schema=C._SCHEMA)


def _r(ts, dev="d1", metric="m", value=1.0):
    return (ts, dev, "t", "a", "x", metric, value, "u", 1)


def _read(out):
    return pq.read_table(out, partitioning=None)


def test_new_month_is_written_sorted(tmp_path):
    out = tmp_path / "year=2026" / "month=12" / "2026-12.parquet"
    out.parent.mkdir(parents=True)
    n = C._merge_write(out, _t([_r("2026-12-01T00:00:02Z"), _r("2026-12-01T00:00:01Z")]))
    got = _read(out)
    assert n == 2 == got.num_rows
    assert got.column("ts").to_pylist() == ["2026-12-01T00:00:01Z", "2026-12-01T00:00:02Z"]
    assert got.schema.equals(C._SCHEMA)
    assert not list(out.parent.glob("*.tmp"))


def test_late_rows_merge_into_the_month_and_the_archived_copy_wins(tmp_path):
    out = tmp_path / "2026-11.parquet"
    C._merge_write(out, _t([_r("2026-11-01T00:00:00Z", value=1.0), _r("2026-11-02T00:00:00Z", value=2.0)]))
    n = C._merge_write(out, _t([_r("2026-11-02T00:00:00Z", value=99.0),          # re-delivered: archived copy stays
                                _r("2026-11-01T12:00:00Z", value=3.0),           # late arrival: merged, in order
                                _r("2026-11-02T00:00:00Z", metric="m2", value=4.0)]))
    got = _read(out).to_pylist()
    assert n == 4 == len(got)
    assert [(r["ts"], r["metric"], r["value"]) for r in got] == [
        ("2026-11-01T00:00:00Z", "m", 1.0), ("2026-11-01T12:00:00Z", "m", 3.0),
        ("2026-11-02T00:00:00Z", "m", 2.0), ("2026-11-02T00:00:00Z", "m2", 4.0)]


def test_late_rows_splice_into_the_right_row_groups_and_the_month_stays_in_order(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "ROW_GROUP", 3)                           # many row groups: exercises the streaming splice
    out = tmp_path / "2026-11.parquet"
    C._merge_write(out, _t([_r(f"2026-11-{d:02d}T00:00:00Z") for d in range(1, 21)]))
    assert pq.ParquetFile(str(out)).num_row_groups > 3
    late = [_r(f"2026-11-{d:02d}T06:00:00Z") for d in (25, 2, 11, 19)] + [_r("2026-11-05T00:00:00Z", value=9.0),
                                                                         _r("2026-11-20T00:00:00Z", value=9.0)]
    n = C._merge_write(out, _t(late))
    got = _read(out).to_pylist()
    ts = [r["ts"] for r in got]
    assert n == len(got) == 20 + 4 and ts == sorted(ts) and len(set(ts)) == len(ts)
    assert all(r["value"] == 1.0 for r in got)                       # neither re-delivery replaced its archived row


def test_a_failed_write_leaves_the_month_untouched(tmp_path, monkeypatch):
    out = tmp_path / "2026-11.parquet"
    C._merge_write(out, _t([_r("2026-11-01T00:00:00Z")]))
    before = out.read_bytes()

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(pq.ParquetWriter, "write_table", boom)
    with pytest.raises(OSError):
        C._merge_write(out, _t([_r("2026-11-03T00:00:00Z")]))
    assert out.read_bytes() == before and not list(tmp_path.glob("*.tmp"))


def test_rows_stream_out_of_hot_db_by_month_with_the_same_summaries(tmp_path):
    db = sqlite3.connect(tmp_path / "hot.db")
    db.execute("CREATE TABLE readings (id INTEGER PRIMARY KEY, ts TEXT, device_id TEXT, device_type TEXT, area TEXT,"
               " transport TEXT, metric TEXT, value REAL, unit TEXT, schema_v INTEGER)")
    rows = [_r(f"2026-{m:02d}-{d:02d}T0{h}:00:00Z", value=float(m * 100 + d * 10 + h))
            for m in (10, 11, 12) for d in (1, 30) for h in (1, 2, 3)] + [_r("0", value=5.0)]
    db.executemany("INSERT INTO readings (ts,device_id,device_type,area,transport,metric,value,unit,schema_v)"
                   " VALUES (?,?,?,?,?,?,?,?,?)", rows)
    db.commit()
    months = C._months(db, "2026-12-01T00:00:00Z")
    assert [k for k, _, _ in months] == [(0, 0), (2026, 10), (2026, 11)]
    s = C._Summaries()
    t = C._month_table(db, months[2][1], months[2][2], s)
    assert t.num_rows == 6 and t.column("ts").to_pylist() == sorted(t.column("ts").to_pylist())
    ref = C._Summaries()
    ref.add([r for r in rows if r[0].startswith("2026-11")])
    assert sorted(s.rows()) == sorted(ref.rows())
    assert C._month_table(db, months[0][1], months[0][2], None).column("ts").to_pylist() == ["0"]

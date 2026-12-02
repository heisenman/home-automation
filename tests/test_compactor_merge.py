"""The compactor's month merge (server/storage/compactor._merge_write): DuckDB under a memory cap, written beside the
old file and swapped in (2026-12-02: the in-memory merge of November's 31 M rows failed ha-2 over three evenings)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
pa = pytest.importorskip("pyarrow")
pq = pytest.importorskip("pyarrow.parquet")
pytest.importorskip("duckdb")

from server.storage import compactor as C  # noqa: E402


def _t(rows):
    cols = list(zip(*rows)) if rows else [[] for _ in C._SCHEMA]
    return pa.table({f.name: list(c) for f, c in zip(C._SCHEMA, cols)}, schema=C._SCHEMA)


def _r(ts, dev="d1", metric="m", value=1.0):
    return (ts, dev, "t", "a", "x", metric, value, "u", 1)


def test_new_month_is_written_sorted_and_deduplicated(tmp_path):
    out = tmp_path / "year=2026" / "month=12" / "2026-12.parquet"
    out.parent.mkdir(parents=True)
    n = C._merge_write(out, _t([_r("2026-12-01T00:00:02Z"), _r("2026-12-01T00:00:01Z"),
                                _r("2026-12-01T00:00:01Z")]), tmp_path)
    got = pq.read_table(out, partitioning=None)
    assert n == 2 == got.num_rows
    assert got.column("ts").to_pylist() == ["2026-12-01T00:00:01Z", "2026-12-01T00:00:02Z"]
    assert got.schema.equals(C._SCHEMA)
    assert not list(out.parent.glob("*.tmp"))


def test_late_rows_merge_into_the_month_and_the_archived_copy_wins(tmp_path):
    out = tmp_path / "2026-11.parquet"
    C._merge_write(out, _t([_r("2026-11-01T00:00:00Z", value=1.0), _r("2026-11-02T00:00:00Z", value=2.0)]), tmp_path)
    n = C._merge_write(out, _t([_r("2026-11-02T00:00:00Z", value=99.0),          # re-delivered: archived copy stays
                                _r("2026-11-01T12:00:00Z", value=3.0),           # late arrival: merged, in order
                                _r("2026-11-02T00:00:00Z", metric="m2", value=4.0)]), tmp_path)
    got = pq.read_table(out).to_pylist()
    assert n == 4 == len(got)
    assert [(r["ts"], r["metric"], r["value"]) for r in got] == [
        ("2026-11-01T00:00:00Z", "m", 1.0), ("2026-11-01T12:00:00Z", "m", 3.0),
        ("2026-11-02T00:00:00Z", "m", 2.0), ("2026-11-02T00:00:00Z", "m2", 4.0)]


def test_a_failed_merge_leaves_the_month_untouched(tmp_path, monkeypatch):
    out = tmp_path / "2026-11.parquet"
    C._merge_write(out, _t([_r("2026-11-01T00:00:00Z")]), tmp_path)
    before = out.read_bytes()
    monkeypatch.setattr(C, "MERGE_MEMORY_LIMIT", "not-a-size")       # duckdb refuses the config: fails before COPY
    with pytest.raises(Exception):
        C._merge_write(out, _t([_r("2026-11-03T00:00:00Z")]), tmp_path)
    assert out.read_bytes() == before


def test_late_rows_splice_into_the_right_row_groups_and_the_month_stays_in_order(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "ROW_GROUP", 3)                           # many row groups: exercises the streaming splice
    out = tmp_path / "2026-11.parquet"
    C._merge_write(out, _t([_r(f"2026-11-{d:02d}T00:00:00Z") for d in range(1, 21)]), tmp_path)
    assert pq.ParquetFile(str(out)).num_row_groups > 3
    late = [_r(f"2026-11-{d:02d}T06:00:00Z") for d in (25, 2, 11, 11, 19)] + [_r("2026-11-05T00:00:00Z", value=9.0)]
    n = C._merge_write(out, _t(late), tmp_path)
    got = pq.read_table(out, partitioning=None).to_pylist()
    ts = [r["ts"] for r in got]
    assert n == len(got) == 20 + 4 and ts == sorted(ts) and len(set(ts)) == len(ts)
    assert next(r["value"] for r in got if r["ts"] == "2026-11-05T00:00:00Z") == 1.0

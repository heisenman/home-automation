"""
Daily compactor — flushes hot SQLite to partitioned Parquet + summary tier.

Run once per day (via systemd timer). Steps:
  1. Determine cutoff: TODAY 00:00:00 UTC (everything before stays in Parquet; hot.db keeps today only)
  2. Read the readings before the cutoff from SQLite, one month at a time, in batches (memory = a day, not a month)
  3. Write one Parquet file per (year, month) partition (append; existing partitions
     are rewritten to include any late-arriving rows)
  4. Compute summary tier (min/max/mean/median/count/last per device+metric per day)
     and upsert into SQLite summaries table
  5. Update hash manifest (SHA-256 + size + row count per Parquet file)
  6. Delete compacted rows from SQLite hot tier

Usage:
  python3 compactor.py --db instance/db/hot.db --parquet-dir instance/db/parquet
  python3 compactor.py --dry-run   # report what would be flushed, no writes
"""

import argparse
import bisect
import hashlib
import json
import logging
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root (run as a script)

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from server.storage import latest_cache  # noqa: E402  (needs the sys.path line above)

log = logging.getLogger("ha.compactor")

# ── Parquet schema ────────────────────────────────────────────────────────────

_SCHEMA = pa.schema([
    pa.field("ts",          pa.string()),
    pa.field("device_id",   pa.string()),
    pa.field("device_type", pa.string()),
    pa.field("area",        pa.string()),
    pa.field("transport",   pa.string()),
    pa.field("metric",      pa.string()),
    pa.field("value",       pa.float64()),
    pa.field("unit",        pa.string()),
    pa.field("schema_v",    pa.int32()),
])

_SUMMARY_DDL = """
CREATE TABLE IF NOT EXISTS summaries (
    date        TEXT    NOT NULL,
    device_id   TEXT    NOT NULL,
    metric      TEXT    NOT NULL,
    min_val     REAL,
    max_val     REAL,
    mean_val    REAL,
    median_val  REAL,
    count       INTEGER,
    last_val    REAL,
    last_ts     TEXT,
    PRIMARY KEY (date, device_id, metric)
);
"""


# ── Helpers ───────────────────────────────────────────────────────────────────

def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cutoff_ts() -> str:
    """TODAY midnight UTC — everything strictly before this is compacted, so hot.db holds today only.

    Named and documented as "yesterday" until 2026-08-02, when the `- timedelta(days=0)` no-op and the
    stale name cost real time diagnosing a re-merge loop (the arithmetic was read as one day wider than it
    is). Behaviour is unchanged and deliberate — only the description was wrong.
    """
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT00:00:00Z")


# Memory is bounded by the DAY being compacted, never the MONTH archive (2026-12-02). Until then the run fetched every
# compactable row into Python and read the whole month's parquet into Arrow to merge one day (pq.read_table + concat +
# an in-memory window dedup). November reached 31 M rows: the run peaked at 14.7 GB of ha-2's 16 GB with 10.7 GB
# swapped, the swap thrash failed keepalived's chk_dictator, and the house failed over to the standby for ~70 s at
# 18:01 PST on 11-28, 11-30 and 12-01 (Hugh: "I just saw the house go offline"). The .210 standby, 8 days behind, hit
# 10 GB in the Python fetch alone. A DuckDB ORDER BY over the month under a 2 GB cap spilled 6.4 GB and still ran out
# (duckdb 1.1.3), so the merge is plain Arrow, streamed:
#   - rows leave hot.db one month at a time, FETCH rows per batch, straight into Arrow (no list of tuples);
#   - re-delivered rows (the reconcile pull brings back rows the peer still holds) are found by reading only the
#     archived row groups whose ts range overlaps them (row-group statistics), key columns only;
#   - the month is rewritten one row group at a time with the new rows spliced in, in ts order;
#   - written beside the old file and swapped in with os.replace, so a crash or OOM kill mid-write can't leave a torn
#     month (pq.write_table used to overwrite it in place).
ROW_GROUP = 100_000
FETCH = 100_000
_KEYS = ["ts", "device_id", "metric"]


def _ts_range(pf: pq.ParquetFile, i: int) -> tuple[str | None, str | None]:
    col = pf.metadata.row_group(i).column(0)               # ts is column 0 (_SCHEMA)
    st = col.statistics
    if st is not None and st.has_min_max:
        lo, hi = st.min, st.max
        return (lo.decode() if isinstance(lo, bytes) else lo, hi.decode() if isinstance(hi, bytes) else hi)
    ts = pf.read_row_group(i, columns=["ts"]).column("ts")
    return pc.min(ts).as_py(), pc.max(ts).as_py()


def _not_archived(pf: pq.ParquetFile | None, add: pa.Table) -> pa.Table:
    """`add` (sorted by ts) minus the rows whose key (ts, device_id, metric) the archive already holds — the archived
    copy wins (it came first; the new one is a re-delivery)."""
    if pf is None or add.num_rows == 0:
        return add
    add_ts = add.column("ts").to_pylist()
    drop = set()
    for i in range(pf.num_row_groups):
        lo, hi = _ts_range(pf, i)
        if lo is None:
            continue
        a, b = bisect.bisect_left(add_ts, lo), bisect.bisect_right(add_ts, hi)
        if a >= b:
            continue                                        # no new row falls in this row group's range: skip it
        cand = add.slice(a, b - a).select(_KEYS).append_column("_i", pa.array(range(a, b), pa.int64()))
        hits = cand.join(pf.read_row_group(i, columns=_KEYS), keys=_KEYS, join_type="left semi")
        drop.update(hits.column("_i").to_pylist())
    if not drop:
        return add
    keep = pa.array([i not in drop for i in range(add.num_rows)])
    return add.filter(keep)


def _merge_write(out_path: Path, new: pa.Table) -> int:
    """Write `out_path` = its rows + the `new` rows not already in it, in ts order. `new` comes from hot.db, whose
    UNIQUE (device_id, ts, metric) index means it holds each key once. Returns the row count written."""
    pf = pq.ParquetFile(str(out_path)) if out_path.exists() else None
    add = _not_archived(pf, new.select(_SCHEMA.names).cast(_SCHEMA).sort_by("ts"))
    add_ts = add.column("ts").to_pylist()
    tmp = out_path.with_name(out_path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    n = pos = 0
    try:
        with pq.ParquetWriter(str(tmp), _SCHEMA, compression="zstd", compression_level=6) as w:
            if pf is not None:
                for i in range(pf.num_row_groups):
                    old = pf.read_row_group(i).select(_SCHEMA.names).cast(_SCHEMA)
                    if i == pf.num_row_groups - 1:
                        end = len(add_ts)                  # the rest sorts in at the end
                    else:
                        hi = _ts_range(pf, i)[1]
                        end = bisect.bisect_right(add_ts, hi, lo=pos) if hi is not None else pos
                    chunk = old
                    if end > pos:
                        chunk = pa.concat_tables([old, add.slice(pos, end - pos)]).sort_by("ts")
                        pos = end
                    w.write_table(chunk, row_group_size=ROW_GROUP)
                    n += chunk.num_rows
            if pos < len(add_ts):                          # a new month
                rest = add.slice(pos)
                w.write_table(rest, row_group_size=ROW_GROUP)
                n += rest.num_rows
        with tmp.open("rb") as f:
            os.fsync(f.fileno())
        os.replace(tmp, out_path)
    finally:
        tmp.unlink(missing_ok=True)
    return n


class _Summaries:
    """Per-day per-device per-metric min/max/mean/median/count/last, fed in batches of rows in ts order."""

    def __init__(self):
        from collections import defaultdict
        self.vals = defaultdict(list)                       # (date, device_id, metric) -> [values]
        self.last = {}                                      # (date, device_id, metric) -> last ts

    def add(self, rows) -> None:
        for (ts, device_id, _dt, _area, _tr, metric, value, _unit, _sv) in rows:
            k = (ts[:10], device_id, metric)
            self.vals[k].append(float(value))
            if ts > self.last.get(k, ""):
                self.last[k] = ts

    def rows(self) -> list:
        import statistics
        return [(d, dev, m, min(v), max(v), sum(v) / len(v), statistics.median(v), len(v), v[-1], self.last[(d, dev, m)])
                for (d, dev, m), v in self.vals.items()]


def _months(conn: sqlite3.Connection, cutoff: str) -> list[tuple[tuple[int, int], str, tuple]]:
    """[((year, month), WHERE clause, params)] for the rows before `cutoff`, one per archive partition. A ts that
    doesn't parse lands in (0, 0), as before."""
    out = []
    for (ym,) in conn.execute("SELECT DISTINCT substr(ts, 1, 7) FROM readings WHERE ts < ? ORDER BY 1", (cutoff,)):
        try:
            d = datetime.strptime(ym, "%Y-%m")
            nxt = f"{d.year + (d.month == 12)}-{d.month % 12 + 1:02d}"
            out.append(((d.year, d.month), "ts >= ? AND ts < ? AND ts < ?", (ym, nxt, cutoff)))
        except (TypeError, ValueError):
            out.append(((0, 0), "ts < ? AND substr(ts, 1, 7) IS ?", (cutoff, ym)))
    merged: dict = {}
    for key, where, params in out:                          # several unparsable prefixes share (0, 0)
        merged.setdefault(key, []).append((where, params))
    return [(k, " OR ".join(f"({w})" for w, _ in v), tuple(p for _, ps in v for p in ps))
            for k, v in sorted(merged.items())]


def _month_table(conn: sqlite3.Connection, where: str, params: tuple, summ: _Summaries | None) -> pa.Table:
    cur = conn.execute(f"""SELECT ts, device_id, device_type, area, transport, metric, value, unit, schema_v
                           FROM readings WHERE {where} ORDER BY ts""", params)
    batches = []
    while True:
        chunk = cur.fetchmany(FETCH)
        if not chunk:
            break
        if summ is not None:
            summ.add(chunk)
        cols = list(zip(*chunk))
        batches.append(pa.RecordBatch.from_arrays([pa.array(c, type=f.type) for c, f in zip(cols, _SCHEMA)],
                                                  schema=_SCHEMA))
        del chunk, cols
    return pa.Table.from_batches(batches, schema=_SCHEMA)


# ── Main compaction logic ─────────────────────────────────────────────────────

def compact(
    db_path: Path,
    parquet_dir: Path,
    dry_run: bool = False,
) -> None:
    # 60 s busy timeout: the writer keeps inserting; 12-02 the latest_readings prune hit "database is locked" at
    # the 5 s default after the run's big DELETE
    conn = sqlite3.connect(str(db_path), timeout=60)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(_SUMMARY_DDL)
    conn.commit()

    cutoff = _cutoff_ts()
    log.info("Compacting rows with ts < %s (dry_run=%s)", cutoff, dry_run)

    months = _months(conn, cutoff)
    if not months:
        log.info("Nothing to compact")
        conn.close()
        return

    manifest_path = parquet_dir / "manifest.json"
    manifest = {}
    if manifest_path.exists():
        with manifest_path.open() as f:
            manifest = json.load(f).get("files", {})

    summary_rows: list = []
    total = 0
    for (year, month), where, params in months:
        partition_dir = parquet_dir / f"year={year}" / f"month={month:02d}"
        out_path = partition_dir / f"{year}-{month:02d}.parquet"
        summ = None if dry_run else _Summaries()
        table = _month_table(conn, where, params, summ)
        total += table.num_rows
        if dry_run:
            log.info("Partition year=%d month=%02d → %s (%d new rows, dry run)", year, month, out_path, table.num_rows)
            continue
        partition_dir.mkdir(parents=True, exist_ok=True)
        n = _merge_write(out_path, table)
        del table
        summary_rows.extend(summ.rows())
        del summ
        log.info("Partition year=%d month=%02d → %s (%d rows)", year, month, out_path, n)
        sha = _sha256_file(out_path)
        rel_path = str(out_path.relative_to(parquet_dir))
        manifest[rel_path] = {
            "sha256": sha,
            "size_bytes": out_path.stat().st_size,
            "rows": n,
            "updated_ts": _utc_now_iso(),
        }
        log.info("Written %s sha256=%s…", rel_path, sha[:12])
    log.info("Found %d rows to compact", total)

    if not dry_run:
        # Update manifest
        parquet_dir.mkdir(parents=True, exist_ok=True)
        with manifest_path.open("w") as f:
            json.dump({"files": manifest, "updated_ts": _utc_now_iso()}, f, indent=2)

        # Upsert summaries (computed per month as the rows streamed; a day never spans two months)
        _upsert_summaries(conn, summary_rows)

        # Prune compacted rows from hot tier (use timestamp range, not ID list)
        cur = conn.execute("DELETE FROM readings WHERE ts < ?", (cutoff,))
        conn.commit()
        log.info("Pruned %d rows from hot tier", cur.rowcount)

        # Keep the materialized latest-reading cache in step with what hot.db still holds. A device whose
        # newest reading just got compacted away drops out of the sensor view — which is exactly what the
        # un-cached query did, and changing that would be a UX change hidden inside a perf fix.
        # Imported at module scope (not here): this used to be a deferred import, so when it failed on
        # 2026-08-02 it failed AFTER the DELETE above had already committed — leaving the cache and the WAL
        # checkpoint behind on both boxes. An import that can fail must fail before the destructive step.
        gone = latest_cache.prune(conn, cutoff)
        if gone:
            log.info("Pruned %d stale entries from latest_readings", gone)

        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()

    conn.close()
    log.info("Compaction complete")


def _write_summaries(conn: sqlite3.Connection, rows: list) -> None:
    """Compute per-day per-device per-metric aggregates and upsert into summaries."""
    s = _Summaries()
    s.add(rows)
    _upsert_summaries(conn, s.rows())


def _upsert_summaries(conn: sqlite3.Connection, summary_rows: list) -> None:
    conn.executemany(
        """INSERT INTO summaries
           (date, device_id, metric, min_val, max_val, mean_val, median_val,
            count, last_val, last_ts)
           VALUES (?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(date, device_id, metric) DO UPDATE SET
             min_val=MIN(excluded.min_val, summaries.min_val),
             max_val=MAX(excluded.max_val, summaries.max_val),
             mean_val=excluded.mean_val,
             median_val=excluded.median_val,
             count=summaries.count + excluded.count,
             last_val=excluded.last_val,
             last_ts=excluded.last_ts""",
        summary_rows,
    )
    conn.commit()
    log.info("Upserted %d summary rows", len(summary_rows))


# ── Entry point ───────────────────────────────────────────────────────────────

def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Home automation Parquet compactor")
    p.add_argument("--db", default="instance/db/hot.db", type=Path)
    p.add_argument("--parquet-dir", default="instance/db/parquet", type=Path)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    return p.parse_args()


def main() -> None:
    args = _parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(name)s — %(message)s",
        stream=sys.stdout,
    )
    compact(args.db, args.parquet_dir, dry_run=args.dry_run)


if __name__ == "__main__":
    main()

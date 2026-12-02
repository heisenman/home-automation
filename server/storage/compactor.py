"""
Daily compactor — flushes hot SQLite to partitioned Parquet + summary tier.

Run once per day (via systemd timer). Steps:
  1. Determine cutoff: TODAY 00:00:00 UTC (everything before stays in Parquet; hot.db keeps today only)
  2. Read all readings before the cutoff from SQLite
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

import duckdb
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


# The month merge streams. Until 2026-12-02 it read the whole month into Arrow (pq.read_table + concat + an in-memory
# window dedup): November reached 31 M rows, the run peaked at 14.7 GB of ha-2's 16 GB with 10.7 GB swapped, and the
# swap thrash failed keepalived's chk_dictator — the house failed over to the standby for ~70 s at 18:01 PST on 11-28,
# 11-30 and 12-01 (Hugh: "I just saw the house go offline"). A DuckDB ORDER BY over the month under a 2 GB cap spilled
# 6.4 GB and still ran out (duckdb 1.1.3, bench 12-02). The month is already in ts order and the new rows are a day,
# so: drop the new rows already archived (a DuckDB join hashed on the SMALL side, the month streamed past it), then
# read the month one row group at a time, splice in the new rows that sort into it, and write as it goes. Memory is
# the day's rows plus one row group, whatever the month's size. The file is written beside the old one and swapped
# in with os.replace, so a crash or OOM kill mid-write can't leave a torn month (pq.write_table used to overwrite it
# in place).
MERGE_MEMORY_LIMIT = "1GB"           # the duplicate-key join's cap (it spills past it)
MERGE_THREADS = 2
ROW_GROUP = 100_000
_KEY = "o.ts = n.ts AND o.device_id = n.device_id AND o.metric = n.metric"


def _new_rows_not_archived(out_path: Path, new: pa.Table, parquet_dir: Path) -> pa.Table:
    """`new` deduplicated among itself and minus the keys (ts, device_id, metric) `out_path` already holds — the
    archived copy wins (it came first; the new one is a re-delivery). Sorted by ts."""
    spill = parquet_dir.parent / ".compactor_spill"        # outside the archive tree: reconcile copies that
    spill.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(config={"memory_limit": MERGE_MEMORY_LIMIT, "threads": MERGE_THREADS,
                                 "temp_directory": str(spill)})
    try:
        con.register("_new_arrow", new)
        con.execute("""CREATE TEMP TABLE _new AS SELECT * FROM _new_arrow
                       QUALIFY ROW_NUMBER() OVER (PARTITION BY ts, device_id, metric ORDER BY ts) = 1""")
        if out_path.exists():
            con.execute(f"""CREATE TEMP TABLE _dup AS SELECT DISTINCT o.ts, o.device_id, o.metric
                            FROM read_parquet('{out_path}', hive_partitioning = false) o JOIN _new n ON {_KEY}""")
            q = f"SELECT n.* FROM _new n ANTI JOIN _dup o ON {_KEY} ORDER BY n.ts"
        else:
            q = "SELECT * FROM _new ORDER BY ts"
        return con.execute(q).arrow().select(_SCHEMA.names).cast(_SCHEMA)
    finally:
        con.close()


def _merge_write(out_path: Path, new: pa.Table, parquet_dir: Path) -> int:
    """Write `out_path` = its rows + the `new` rows not already in it, in ts order. Returns the row count written."""
    add = _new_rows_not_archived(out_path, new, parquet_dir)
    add_ts = add.column("ts").to_pylist()
    tmp = out_path.with_name(out_path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    n = 0
    pos = 0
    try:
        with pq.ParquetWriter(str(tmp), _SCHEMA, compression="zstd", compression_level=6) as w:
            if out_path.exists():
                pf = pq.ParquetFile(str(out_path))
                for i in range(pf.num_row_groups):
                    old = pf.read_row_group(i).select(_SCHEMA.names).cast(_SCHEMA)
                    if i == pf.num_row_groups - 1:
                        end = len(add_ts)                  # the rest sorts in at the end
                    else:
                        hi = pc.max(old.column("ts")).as_py()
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

    rows = conn.execute(
        """SELECT ts, device_id, device_type, area, transport, metric, value, unit, schema_v
           FROM readings WHERE ts < ? ORDER BY ts""",
        (cutoff,),
    ).fetchall()

    if not rows:
        log.info("Nothing to compact")
        conn.close()
        return

    log.info("Found %d rows to compact", len(rows))

    # Group by (year, month) for Parquet partitioning
    from collections import defaultdict
    partitions: dict[tuple, list] = defaultdict(list)
    for row in rows:
        ts = row[0]
        try:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            key = (dt.year, dt.month)
        except ValueError:
            key = (0, 0)
        partitions[key].append(row)

    manifest_path = parquet_dir / "manifest.json"
    manifest = {}
    if manifest_path.exists():
        with manifest_path.open() as f:
            manifest = json.load(f).get("files", {})

    # Write Parquet partitions
    written_ids: list[int] = []
    for (year, month), partition_rows in sorted(partitions.items()):
        partition_dir = parquet_dir / f"year={year}" / f"month={month:02d}"
        if not dry_run:
            partition_dir.mkdir(parents=True, exist_ok=True)

        date_label = f"{year}-{month:02d}"
        out_path = partition_dir / f"{date_label}.parquet"

        # Build Arrow table
        col_names = ["ts", "device_id", "device_type", "area", "transport",
                     "metric", "value", "unit", "schema_v"]
        col_data = {name: [] for name in col_names}
        for row in partition_rows:
            for name, val in zip(col_names, row):
                col_data[name].append(val)

        table = pa.table(col_data, schema=_SCHEMA)
        del col_data

        if dry_run:
            log.info("Partition year=%d month=%02d → %s (%d new rows, dry run)",
                     year, month, out_path, len(table))
        else:
            n = _merge_write(out_path, table, parquet_dir)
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
        del table

        # Track IDs to delete (use original rows, not merged table)
        written_ids.extend(
            conn.execute(
                "SELECT id FROM readings WHERE ts < ? AND ts >= ? AND ts != '0'",
                (cutoff, f"{year}-{month:02d}-01T00:00:00Z"),
            ).fetchall()
        )

    if not dry_run:
        # Update manifest
        parquet_dir.mkdir(parents=True, exist_ok=True)
        with manifest_path.open("w") as f:
            json.dump({"files": manifest, "updated_ts": _utc_now_iso()}, f, indent=2)

        # Compute and upsert summaries
        _write_summaries(conn, rows)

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
    import statistics
    from collections import defaultdict

    # Bucket: date → device_id → metric → [values], last_ts
    buckets: dict = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    last_ts_map: dict = defaultdict(lambda: defaultdict(lambda: defaultdict(str)))

    for (ts, device_id, device_type, area, transport, metric, value, unit, schema_v) in rows:
        date = ts[:10]  # YYYY-MM-DD
        buckets[date][device_id][metric].append(float(value))
        if ts > last_ts_map[date][device_id][metric]:
            last_ts_map[date][device_id][metric] = ts

    summary_rows = []
    for date, devices in buckets.items():
        for device_id, metrics in devices.items():
            for metric, values in metrics.items():
                summary_rows.append((
                    date,
                    device_id,
                    metric,
                    min(values),
                    max(values),
                    sum(values) / len(values),
                    statistics.median(values),
                    len(values),
                    values[-1],
                    last_ts_map[date][device_id][metric],
                ))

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

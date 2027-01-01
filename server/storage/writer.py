"""
Hot SQLite writer — subscribes to home/+/+/state and persists every reading.

Schema (long format, per §8 of architecture plan):
  readings(id, ts, device_id, device_type, area, transport, metric, value, unit, schema_v)

One row per metric per reading. Columnar Parquet later benefits from this shape.

WAL mode + synchronous=NORMAL: durable on OS crash, fast on power loss (good enough
for sensor data; Parquet cold tier is the long-term durable store).

Usage:
  python3 writer.py --db instance/db/hot.db --broker localhost
"""

import argparse
import json
import logging
import os
import signal
import socket
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root (run as a script)
from server.util.mqtt_creds import apply_credentials  # noqa: E402

import paho.mqtt.client as mqtt


def _sd_notify(msg: bytes) -> None:
    """Send a message to the systemd notify socket (no-op if not under systemd)."""
    path = os.environ.get("NOTIFY_SOCKET", "")
    if not path:
        return
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(path)
            s.send(msg)
    except OSError:
        pass

# ── Configuration ─────────────────────────────────────────────────────────────

BROKER_HOST: str = os.environ.get("HA_BROKER", "localhost")
BROKER_PORT: int = int(os.environ.get("HA_BROKER_PORT", "1883"))
SUBSCRIBE_TOPIC: str = "home/+/+/state"

log = logging.getLogger("ha.writer")

# SI units by metric name
_UNITS: dict[str, str] = {
    "temperature_c": "degC",
    "humidity_pct": "%",
    "battery_pct": "%",
    "co2_ppm": "ppm",
    "pressure_hpa": "hPa",
    "radon_bqm3": "Bq/m3",
    "rssi_dbm": "dBm",
    # WiFi smart-plug / energy meter (Tasmota CSE7766 etc. via tasmota_bridge)
    "power_w": "W",
    "apparent_va": "VA",
    "power_factor": "",
    "voltage_v": "V",
    "current_a": "A",
    "energy_kwh": "kWh",
    "energy_today_kwh": "kWh",
    "relay_on": "",
    "wifi_rssi_dbm": "dBm",
    # Air purifier (Levoit Vital 200S, local ESPHome via levoit_bridge)
    "pm25_ugm3": "ug/m3",
    "aqi": "",
    "cadr": "m3/h",
    "filter_life_pct": "%",
    "fan_on": "",
    "fan_speed": "",
    "filter_low": "",
    "led_on": "",
    # Light dimmer (Tuya LAN via tuya_bridge, ADR-0044)
    "light_on": "",
    "brightness_pct": "%",
    "color_temp_k": "K",                # tunable-white light (ESPHome via levoit_bridge)
}


# ── Database ──────────────────────────────────────────────────────────────────

_DDL = """
CREATE TABLE IF NOT EXISTS readings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT    NOT NULL,
    device_id   TEXT    NOT NULL,
    device_type TEXT    NOT NULL,
    area        TEXT    NOT NULL,
    transport   TEXT    NOT NULL,
    metric      TEXT    NOT NULL,
    value       REAL    NOT NULL,
    unit        TEXT    NOT NULL,
    schema_v    INTEGER NOT NULL DEFAULT 1,
    -- 1 = trusted sensor (SwitchBot meters etc.); 0 = a device's own self-report (e.g. the
    -- dehumidifier's onboard RH, which reads 9-15% low). Lets the dashboard/view-models keep
    -- self-reports out of canonical area readings while still surfacing them per-device.
    authoritative INTEGER NOT NULL DEFAULT 1
);
-- Idempotency: one row per (device_id, ts, metric). Lets the live writer and any
-- history backfill/re-import use INSERT OR IGNORE so overlapping data never dupes.
-- Same key the compactor dedups on. Also serves (device_id, ts) prefix lookups.
CREATE UNIQUE INDEX IF NOT EXISTS idx_readings_unique ON readings (device_id, ts, metric);
CREATE INDEX IF NOT EXISTS idx_readings_ts        ON readings (ts);
CREATE INDEX IF NOT EXISTS idx_readings_metric    ON readings (metric, device_id);

CREATE TABLE IF NOT EXISTS device_last_seen (
    device_id   TEXT PRIMARY KEY,
    device_type TEXT NOT NULL,
    area        TEXT NOT NULL,
    last_ts     TEXT NOT NULL,
    last_rssi   INTEGER
);
"""


def _open_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(_DDL)
    _migrate(conn)
    # Seek path for viewmodel._latest ("newest M from device D at trust level A"). Without it SQLite walks
    # idx_readings_unique over EVERY row of the device; a miss (e.g. the auth=1 probe for a self-report-only
    # actuator) cost 10-27 ms on ha-2, ~150 per /alerts|/displays|/rooms call -> ha-api burned ~1.7 cores
    # serving PWA polls (2026-10-06). After _migrate: an old hot.db lacks `authoritative` until then.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_readings_latest "
                 "ON readings (device_id, metric, authoritative, ts)")
    # Materialized latest-per-(device,metric) + its maintaining trigger (board sensors-query-unbounded).
    # Created here because the writer is the one component that opens hot.db read-WRITE; the API opens it
    # read-only and falls back to the O(rows) query until this has run.
    from server.storage import latest_cache
    latest_cache.ensure(conn)
    conn.commit()
    log.info("Database opened at %s", path)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Idempotent in-place migrations for an existing hot.db (the table predates some columns)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(readings)")}
    if "authoritative" not in cols:
        # metadata-only ALTER in SQLite (no row rewrite); existing rows default to 1...
        conn.execute("ALTER TABLE readings ADD COLUMN authoritative INTEGER NOT NULL DEFAULT 1")
        # ...so demote the device self-reports that were already written before this flag existed.
        conn.execute("UPDATE readings SET authoritative=0 WHERE transport='midea-lan'")
        log.info("migrated readings: added 'authoritative' column (demoted midea-lan self-reports)")


def _insert_readings(conn: sqlite3.Connection, payload: dict) -> int:
    """
    Unpack the metrics dict into individual rows. Returns rows inserted.
    Skips metrics with non-numeric values.
    """
    ts = payload.get("ts", "")
    device_id = payload.get("device_id", "unknown")
    device_type = payload.get("device_type", "unknown")
    area = payload.get("area", "unknown")
    transport = payload.get("transport", "unknown")
    schema_v = payload.get("schema", 1)
    metrics = payload.get("metrics", {})
    meta = payload.get("meta", {})
    rssi = meta.get("rssi")
    # default authoritative; a publisher marks meta.authoritative=false for a device self-report.
    authoritative = 0 if meta.get("authoritative") is False else 1

    rows = []
    for metric, value in metrics.items():
        if not isinstance(value, (int, float)):
            continue
        unit = _UNITS.get(metric, "")
        rows.append((ts, device_id, device_type, area, transport, metric, float(value), unit,
                     schema_v, authoritative))

    if rows:
        conn.executemany(
            """INSERT OR IGNORE INTO readings (ts, device_id, device_type, area, transport,
               metric, value, unit, schema_v, authoritative) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            rows,
        )
        conn.execute(
            """INSERT INTO device_last_seen (device_id, device_type, area, last_ts, last_rssi)
               VALUES (?,?,?,?,?)
               ON CONFLICT(device_id) DO UPDATE SET
                 device_type=excluded.device_type,
                 area=excluded.area,
                 last_ts=excluded.last_ts,
                 last_rssi=excluded.last_rssi""",
            (device_id, device_type, area, ts, rssi),
        )
        conn.commit()

    return len(rows)


def _derive_energy_today(et, payload: dict) -> None:
    """A meter with only a lifetime counter (the PG03 plugs, ADR-0042) gets `energy_today_kwh` derived here, like
    the S31s' on-device "Today" (server/storage/energy_today.py). Never lets a derivation fault drop the reading."""
    m = payload.get("metrics")
    if not isinstance(m, dict) or "energy_today_kwh" in m or not isinstance(m.get("energy_kwh"), (int, float)):
        return
    try:
        v = et.add(payload.get("device_id", "unknown"), payload.get("ts", ""), float(m["energy_kwh"]))
    except Exception as exc:
        log.warning("energy_today derivation failed for %s: %s", payload.get("device_id"), exc)
        return
    if v is not None:
        m["energy_today_kwh"] = v


# ── MQTT callbacks ─────────────────────────────────────────────────────────────

class Writer:
    def __init__(self, db_path: Path):
        self._conn = _open_db(db_path)
        from server.storage.energy_today import EnergyToday, house_tz
        self._energy_today = EnergyToday(self._conn, lambda: house_tz(Path(db_path).parent / "control.db"))
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        apply_credentials(self._client)
        self._client.on_connect = self._on_connect
        self._client.on_message = self._on_message
        self._client.on_disconnect = self._on_disconnect
        self._running = True

    def _on_connect(self, client, userdata, flags, rc, properties=None):
        if rc == 0:
            log.info("MQTT connected")
            client.subscribe(SUBSCRIBE_TOPIC, qos=1)
            log.info("Subscribed to %s", SUBSCRIBE_TOPIC)
        else:
            log.error("MQTT connect failed rc=%s", rc)

    def _on_disconnect(self, client, userdata, disconnect_flags, rc, properties=None):
        if rc != 0 and self._running:
            log.warning("MQTT disconnected rc=%s — reconnecting", rc)

    def _on_message(self, client, userdata, msg: mqtt.MQTTMessage):
        try:
            payload = json.loads(msg.payload.decode())
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            log.warning("Bad payload on %s: %s", msg.topic, exc)
            return

        try:
            _derive_energy_today(self._energy_today, payload)
            n = _insert_readings(self._conn, payload)
            log.debug("stored %d row(s) from %s", n, msg.topic)
        except sqlite3.Error as exc:
            log.error("DB error on %s: %s", msg.topic, exc)

    def _connect_with_retry(self, host: str, port: int) -> None:
        attempt = 0
        while self._running:
            try:
                self._client.connect(host, port, keepalive=60)
                return
            except Exception as exc:
                attempt += 1
                wait = min(2 ** attempt, 60)
                log.warning("MQTT connect attempt %d failed: %s — retry in %ds", attempt, exc, wait)
                time.sleep(wait)

    def run(self, host: str, port: int) -> None:
        def _stop(*_):
            log.info("Shutting down writer")
            self._running = False

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

        self._connect_with_retry(host, port)
        # Background network thread handles messages + auto-reconnect; the main
        # thread pings the systemd watchdog so we aren't SIGABRT'd every WatchdogSec.
        self._client.loop_start()
        _sd_notify(b"READY=1")
        try:
            while self._running:
                _sd_notify(b"WATCHDOG=1")
                time.sleep(30)
        finally:
            self._client.loop_stop()
            self._client.disconnect()
            self._conn.close()
            log.info("Writer stopped")


# ── Entry point ───────────────────────────────────────────────────────────────

def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Home automation SQLite writer")
    p.add_argument("--db", default="instance/db/hot.db", type=Path)
    p.add_argument("--broker", default=BROKER_HOST)
    p.add_argument("--broker-port", default=BROKER_PORT, type=int)
    p.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    return p.parse_args()


def main() -> None:
    args = _parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(name)s — %(message)s",
        stream=sys.stdout,
    )
    Writer(args.db).run(args.broker, args.broker_port)


if __name__ == "__main__":
    main()

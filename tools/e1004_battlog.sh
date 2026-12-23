#!/usr/bin/env bash
# E1004 battery recorder: appends the panel's power telemetry to a CSV, so a discharge test (or any change to the
# firmware's power use) has a before/after curve. The panel's readings are NOT in ha-2's database, so this is the record.
#
# Output: instance/e1004-battlog/battlog.csv   (utc_iso,topic_suffix,value)   — local to .210, git-ignored.
# Run detached (survives this shell, not a reboot):
#   sudo systemd-run --unit=e1004-battlog --uid=visko --property=Restart=always --collect \
#        /home/visko/home_automation/tools/e1004_battlog.sh
# Stop:  sudo systemctl stop e1004-battlog          Status: systemctl status e1004-battlog
# Read:  tools/e1004_battlog.sh --summary            (first/last voltage per power state, drain rate)
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
OUT_DIR="$REPO/instance/e1004-battlog"
OUT="$OUT_DIR/battlog.csv"
BROKER="${HA_BROKER:-192.168.1.200}"
DEV="${E1004_NAME:-e1004-bench}"

if [[ "${1:-}" == "--summary" ]]; then
  python3 - "$OUT" <<'PY'
import csv, sys, datetime as d
rows = [r for r in csv.reader(open(sys.argv[1])) if len(r) == 3]
v = [(d.datetime.fromisoformat(t.replace("Z", "+00:00")), float(x)) for t, k, x in rows if k == "sensor/battery_voltage/state"]
pg = [(t, x) for t, k, x in rows if k == "binary_sensor/power_good/state"]
print(f"{len(rows)} rows, {len(v)} voltage samples")
if v:
    print(f"first {v[0][0]:%Y-%m-%d %H:%M}Z {v[0][1]:.2f} V   last {v[-1][0]:%Y-%m-%d %H:%M}Z {v[-1][1]:.2f} V")
    h = (v[-1][0] - v[0][0]).total_seconds() / 3600
    if h > 0.5: print(f"span {h:.1f} h, net {1000 * (v[-1][1] - v[0][1]) / h:+.1f} mV/h")
for t, x in pg[-6:]: print("power_good", t, x)
PY
  exit 0
fi

mkdir -p "$OUT_DIR"
# -R: skip retained (stale) values; every live publish is one CSV row. Status is retained-only on change, keep it.
exec mosquitto_sub -h "$BROKER" -R -F '%I,%t,%p' \
  -t "$DEV/sensor/battery_voltage/state" -t "$DEV/binary_sensor/power_good/state" \
  -t "$DEV/sensor/charge_status/state" -t "$DEV/sensor/input_source/state" -t "$DEV/status" \
  | stdbuf -oL sed -E "s#,$DEV/#,#" >> "$OUT"

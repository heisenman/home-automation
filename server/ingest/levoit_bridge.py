#!/usr/bin/env python3
"""
ESPHome (Levoit purifier) → canonical-topic bridge.

A Levoit Vital 200S reflashed to local ESPHome (see provisioning/levoit/) publishes one MQTT topic PER
ENTITY — e.g. `levoit-office/sensor/pm_2_5/state`, `levoit-office/fan/fan/speed_level/state` — rather than
one JSON blob like Tasmota. This bridge is the ESPHome sibling of `server/ingest/tasmota_bridge.py`: a thin,
stateless-per-message translator that maps each device's per-entity state into the SAME canonical message the
writer already ingests —

    home/<area>/<device_id>/state   (qos 1, retain)

so the purifier needs no writer or dashboard change (same UNIQUE(device_id,ts,metric) idempotency).

Because ESPHome emits entities independently, the bridge keeps the latest value of every mapped metric per
device and emits a FULL snapshot (a) immediately whenever any value actually changes (low latency), and
(b) on a periodic HEARTBEAT even when nothing changes — so the canonical /state and hot.db stay fresh like a
meter reporting on cadence. Without the heartbeat a steady purifier goes silent and trips the 30-min
'unreachable' staleness alert (the 2026-06-27 false alarm), since ESPHome only republishes some entities on change.

Config (instance/levoit-devices.yaml) maps an ESPHome node name (the MQTT topic prefix) -> our identity:

    levoit-office:                 # ESPHome `name:` == topic prefix
      device_id: levoit_office
      area: office
      device_type: air_purifier

Metrics emitted: pm25_ugm3, aqi, cadr, filter_life_pct, fan_on (1/0), fan_speed (1-4), filter_low (1/0).
Control (fan on/off + speed + mode) is the reverse path — publish to `<name>/.../command`; that lives in the
control layer, not here (read-only bridge). Transport is stamped `wifi-mqtt`; ts is the bridge's UTC receive
time (an air-gapped ESPHome clock may be unsynced), matching tasmota_bridge / edge_mapper stamp-on-ingest.
"""
import argparse
import datetime as dt
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import paho.mqtt.client as mqtt                       # noqa: E402
from server.util.mqtt_creds import apply_credentials  # noqa: E402
from server.util.registry_reload import RegistryReloader  # noqa: E402
from server.control import actuator_state              # noqa: E402  (ADR-0027 shared stamp)
from server.control import esphome_light                # noqa: E402
from server.control.registry import load_control_registry  # noqa: E402

try:
    import yaml
except ImportError:                                   # pragma: no cover
    yaml = None

BROKER_HOST = os.environ.get("HA_BROKER_HOST", "192.168.0.200")
BROKER_PORT = int(os.environ.get("HA_BROKER_PORT", "1883"))
MESSAGE_SCHEMA = 1
log = logging.getLogger("ha.levoit")


def _onoff(v: str):
    s = str(v).strip().upper()
    if s in ("ON", "TRUE", "1"):
        return 1.0
    if s in ("OFF", "FALSE", "0"):
        return 0.0
    return None


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ESPHome topic suffix (after `<name>/`) -> (canonical metric, converter). Suffixes are the live layout proven
# on levoit-office 2026-06-27 (provisioning/levoit/README.md). Unmapped entities (select/number/switch/*,
# version/error sensors) are metadata/advanced controls, not time-series metrics — ignored here.
_METRIC_MAP: dict[str, tuple[str, callable]] = {
    "sensor/pm_2_5/state":              ("pm25_ugm3", _num),
    "sensor/aqi/state":                 ("aqi", _num),
    "sensor/current_cadr/state":        ("cadr", _num),
    "sensor/filter__/state":            ("filter_life_pct", _num),
    "fan/fan/state":                    ("fan_on", _onoff),
    "fan/fan/speed_level/state":        ("fan_speed", _num),
    "binary_sensor/filter_low/state":   ("filter_low", _onoff),
    "switch/display/state":             ("led_on", _onoff),     # panel LED (indicator trait target)
}


# Entities whose one JSON message carries several metrics -> (converter to {metric: value}, device type).
_JSON_MAP: dict[str, tuple[callable, str]] = {
    esphome_light.STATE: (esphome_light.metrics_of, esphome_light.DEVICE_TYPE),
}


def metrics_in(suffix: str, raw: str) -> dict[str, float]:
    """The canonical metrics one entity message carries; {} when it isn't a bridged entity or doesn't parse."""
    if suffix in _JSON_MAP:
        return _JSON_MAP[suffix][0](raw)
    if suffix in _METRIC_MAP:
        metric, conv = _METRIC_MAP[suffix]
        value = conv(raw)
        return {} if value is None else {metric: value}
    return {}


def bridge_subscriptions() -> list[tuple[str, int]]:
    """Wildcard subscriptions: availability + every entity the bridge maps to a metric."""
    return [("+/status", 0)] + [(f"+/{suffix}", 0) for suffix in (*_METRIC_MAP, *_JSON_MAP)]


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_registry(path: Path) -> dict[str, dict]:
    if not path.exists():
        log.warning("Levoit registry not found at %s — no devices will be bridged", path)
        return {}
    if yaml is None:
        log.error("pyyaml not installed — cannot read %s", path)
        return {}
    data = yaml.safe_load(path.read_text()) or {}
    out = {}
    for name, cfg in data.items():
        cfg = cfg or {}
        out[str(name)] = {
            "device_id": cfg.get("device_id", str(name).replace("-", "_")),
            "area": cfg.get("area"),                    # ADR-0027: area is authoritative from control.yaml;
                                                        # this field is deprecated (None post-cutover) and
                                                        # only a fallback for a device not in control.yaml.
            "device_type": cfg.get("device_type", "air_purifier"),
        }
    return out


class LevoitBridge:
    def __init__(self, registry: dict[str, dict], client: mqtt.Client, heartbeat_s: float = 300.0):
        self._registry_get = lambda: registry          # swapped for a live source by attach_reloader()
        self._mqtt = client
        self._heartbeat_s = heartbeat_s
        self._state: dict[str, dict[str, float]] = {}   # device_id -> {metric: value} (accumulated)
        self._online: dict[str, bool] = {}
        self._unknown: set[str] = set()
        self._area_warned: set[str] = set()             # ADR-0027: warn once per device on area drift/fallback
        self._control_get = lambda: {}                  # control.yaml registry (device_id -> DeviceCtl)
        self._quarantine = None                         # QuarantineSink | None (ADR-0032)
        self._lock = threading.Lock()

    def attach_quarantine(self, sink) -> "LevoitBridge":
        self._quarantine = sink
        return self

    def _quarantine_unknown(self, name: str, msg: mqtt.MQTTMessage) -> None:
        """Capture a metric from an unregistered ESPHome node (ADR-0032). Best-effort; never raises."""
        if self._quarantine is None:
            return
        _, _, suffix = msg.topic.partition("/")
        try:
            raw = msg.payload.decode().strip()
        except UnicodeDecodeError:
            return
        metrics = metrics_in(suffix, raw)
        if not metrics:                                 # only real telemetry is worth keeping
            return
        self._quarantine.capture(source="levoit", identity=name, topic=msg.topic, payload=raw,
                                 metrics=metrics, transport="wifi-mqtt",
                                 device_type_hint=_JSON_MAP[suffix][1] if suffix in _JSON_MAP else "air_purifier", recv_ts=_utc_now())

    def attach_reloader(self, reloader) -> "LevoitBridge":
        """Swap the static registry for a live mtime-reloading source so a device relocate
        (levoit-devices.yaml edit) takes effect without a restart (relocate-ingest-reload)."""
        self._registry_get = reloader.current
        return self

    def attach_control_reloader(self, reloader) -> "LevoitBridge":
        """ADR-0027: source actuator `area` from control.yaml (the single source), reload-aware, instead of
        levoit-devices.yaml. Keeps the name->device_id map here; area comes from the control registry."""
        self._control_get = reloader.current
        return self

    def _resolve_area(self, device_id: str, levoit_area: str | None) -> str:
        """Single-source area (ADR-0027): control.yaml wins; levoit-devices.yaml area is the deprecated
        fallback only when the device isn't declared as a control actuator. Warn once per device on drift."""
        creg = self._control_get() or {}
        if device_id in creg:
            area = actuator_state.resolve_area(creg, device_id)
            if levoit_area and levoit_area != area and device_id not in self._area_warned:
                self._area_warned.add(device_id)
                log.warning("levoit-devices.yaml area %r for %s disagrees with control.yaml %r — using "
                            "control.yaml (ADR-0027 single-source)", levoit_area, device_id, area)
            return area
        if device_id not in self._area_warned:
            self._area_warned.add(device_id)
            log.warning("area for %s from deprecated levoit-devices.yaml (not declared in control.yaml) — "
                        "ADR-0027 fallback", device_id)
        return levoit_area or "unknown"

    @property
    def _registry(self) -> dict:                        # esphome name -> identity
        return self._registry_get()

    @property
    def _by_devid(self) -> dict:                         # device_id -> identity (derived; follows reload)
        return {r["device_id"]: r for r in self._registry.values()}

    def on_connect(self, client, userdata, flags, rc, properties=None):
        if rc != 0:
            log.error("MQTT connect failed rc=%s", rc)
            return
        # Subscribe by TOPIC SHAPE, not by registered name: one wildcard per bridged entity + status. A per-name
        # subscribe (the old way) was taken once at connect, so a unit adopted later was never received until
        # a restart even though the registry hot-reloads — and an unregistered unit was never received at all,
        # which left ADR-0032's quarantine hook dead code. Now a new name in levoit-devices.yaml is bridged the
        # moment the reloader sees it, and an unknown purifier's telemetry reaches quarantine.
        client.subscribe(bridge_subscriptions())
        log.info("connected; bridging %d Levoit/ESPHome device(s): %s",
                 len(self._registry), ", ".join(self._registry) or "(none)")

    def on_message(self, client, userdata, msg: mqtt.MQTTMessage):
        name, _, suffix = msg.topic.partition("/")
        reg = self._registry.get(name)
        if not reg:
            # `+/status` also matches non-purifier ESPHome nodes (panels); only a node publishing a bridged
            # metric is an unknown PURIFIER worth a warning.
            if (suffix in _METRIC_MAP or suffix in _JSON_MAP) and name not in self._unknown:
                self._unknown.add(name)
                log.warning("telemetry from UNKNOWN ESPHome node %r — adopt it from PWA Standby hardware "
                            "(or add it to levoit-devices.yaml)", name)
            # ADR-0032: quarantine an unregistered node's metric instead of dropping it.
            self._quarantine_unknown(name, msg)
            return
        try:
            raw = msg.payload.decode().strip()
        except UnicodeDecodeError:
            return
        device_id = reg["device_id"]

        if suffix == "status":                          # ESPHome availability LWT (online/offline)
            online = raw.lower() == "online"
            changed = self._online.get(device_id) != online
            self._online[device_id] = online
            with self._lock:
                snapshot = dict(self._state.get(device_id) or {})
            if changed and snapshot:
                # re-emit so meta.online reaches the controller NOW: a Manual purifier that lost power is restored
                # when it comes back (server/control/manual_restore.py; 11-19 brownout left purifier_c_bed off)
                self._emit(reg, device_id, snapshot)
            return

        metrics = metrics_in(suffix, raw)
        if not metrics:
            return                                      # metadata / advanced control entity — not a metric

        with self._lock:
            cur = self._state.setdefault(device_id, {})
            if all(cur.get(k) == v for k, v in metrics.items()):
                return                                  # unchanged — skip (avoid re-writing on ESPHome republish)
            cur.update(metrics)
            snapshot = dict(cur)
        self._emit(reg, device_id, snapshot)            # immediate emit on a real change (low latency)

    def _emit(self, reg: dict, device_id: str, metrics: dict[str, float]):
        # ADR-0027: single shared stamp; area from control.yaml (reload-aware), not levoit-devices.yaml.
        area = self._resolve_area(device_id, reg.get("area"))
        out_topic, out = actuator_state.actuator_state(
            device_id=device_id, device_type=reg["device_type"], area=area,
            metrics=dict(metrics), transport="wifi-mqtt",
            meta={"esphome": True, "online": self._online.get(device_id, True)})
        self._mqtt.publish(out_topic, json.dumps(out), qos=1, retain=True)
        log.debug("emit %s %s", out_topic, metrics)

    def start_heartbeat(self):
        if self._heartbeat_s and self._heartbeat_s > 0:
            threading.Thread(target=self._heartbeat_loop, name="levoit-heartbeat", daemon=True).start()
            log.info("heartbeat: re-emitting each device snapshot every %.0fs (keeps hot.db fresh so the "
                     "freshness alert doesn't false-fire when values are steady)", self._heartbeat_s)

    def _heartbeat_loop(self):
        # ESPHome republishes some entities only on change, so a steady purifier can go silent for >30min
        # and trip the 'unreachable' staleness alert (the 2026-06-27 false alarm). Periodically re-emit the
        # current snapshot so the canonical /state (and hot.db) stays fresh, like a meter reporting on cadence.
        while True:
            time.sleep(self._heartbeat_s)
            with self._lock:
                items = [(did, dict(m)) for did, m in self._state.items() if m]
            for did, metrics in items:
                reg = self._by_devid.get(did)
                if reg and not (reg["device_type"] == esphome_light.DEVICE_TYPE
                                and self._online.get(did) is False):    # an unplugged light has no state to repeat
                    self._emit(reg, did, metrics)
            if items:
                log.debug("heartbeat re-emitted %d device snapshot(s)", len(items))


def main() -> None:
    p = argparse.ArgumentParser(description="ESPHome (Levoit) → canonical-topic bridge")
    p.add_argument("--registry", default="instance/levoit-devices.yaml", type=Path)
    p.add_argument("--broker", default=BROKER_HOST)
    p.add_argument("--broker-port", default=BROKER_PORT, type=int)
    p.add_argument("--heartbeat-s", type=float,
                   default=float(os.environ.get("HA_LEVOIT_HEARTBEAT_S", "300")),
                   help="re-emit each device snapshot every N seconds so its freshness signal never goes "
                        "stale (must stay well under the 1800s 'unreachable' alert; 0 disables)")
    p.add_argument("--quarantine-db", default=os.environ.get("HA_QUARANTINE_DB", "instance/db/quarantine.db"),
                   help="separate SQLite file for unregistered-device data (ADR-0032); '' disables")
    p.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    args = p.parse_args()

    logging.basicConfig(level=getattr(logging, args.log_level),
                        format="%(asctime)s %(levelname)s %(name)s — %(message)s", stream=sys.stdout)

    registry = load_registry(args.registry)
    log.info("Levoit registry: %d device(s)", len(registry))

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    apply_credentials(client)
    bridge = LevoitBridge(registry, client, heartbeat_s=args.heartbeat_s)
    if args.quarantine_db:
        from server.ingest.quarantine import QuarantineSink
        bridge.attach_quarantine(QuarantineSink(args.quarantine_db,
                                                alert_publish=lambda t, m: client.publish(t, m, qos=1)))
    bridge.attach_reloader(RegistryReloader(args.registry, load_registry, logger=log))
    # ADR-0027: area comes from control.yaml (single source), reload-aware, not levoit-devices.yaml.
    control_registry = args.registry.parent / "control.yaml"
    bridge.attach_control_reloader(RegistryReloader(control_registry, load_control_registry, logger=log))
    client.on_connect = bridge.on_connect
    client.on_message = bridge.on_message
    client.connect(args.broker, args.broker_port, keepalive=60)
    bridge.start_heartbeat()
    client.loop_forever()


if __name__ == "__main__":
    main()

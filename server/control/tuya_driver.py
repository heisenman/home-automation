"""Tuya dimmer driver + issuer Transport (ADR-0044) — device_type `tuya_dimmer`, e.g. the Lotus DNA042CU2.

ONE process owns the dimmer's TCP connection: the ha-tuya-bridge (server/ingest/tuya_bridge.py). These devices
accept very few local connections, and commands come from two processes (ha-api and ha-controller), so this
transport never opens a socket to the device. It asks the bridge over the LAN broker and waits for its answer:

    tuya/<device_id>/set  {"id", "ts", "trait", "value"}      never retained; the bridge refuses a stale one
    tuya/<device_id>/ack  {"id", "ok", "value"|"reason"}      `value` = what the DEVICE read back

Like the Levoit and Tasmota lanes this is plain MQTT on the LAN broker: the issuer authorized the command, and the
appliance cannot verify an HMAC. No answer, or a device that didn't take the value → None → the issuer's no-ack.

    switchable {on}    -> DP 1 (bool)
    ranged     {level} -> DP 2 (10..1000), level is percent 1..100. Setting it while off stores the level.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

from . import protocol

log = logging.getLogger("ha.control.tuya")

DP_ON, DP_LEVEL = "1", "2"
ARG = {"switchable": "on", "ranged": "level"}
STALE_S = 10.0                  # the bridge refuses a command older than this
CONFIRM_S = 6.0                 # longer than the bridge's own confirm window


def level_to_dp(level: int) -> int:
    return max(10, min(1000, int(level) * 10))


def dp_to_level(raw) -> int:
    return max(1, min(100, int(float(raw) / 10 + 0.5)))


def to_dps(trait: str, value) -> dict:
    return {DP_ON: bool(value)} if trait == "switchable" else {DP_LEVEL: level_to_dp(value)}


def from_dps(trait: str, dps: dict):
    """The trait's value in a device state, or None if it isn't there."""
    if trait == "switchable":
        return bool(dps[DP_ON]) if DP_ON in dps else None
    return dp_to_level(dps[DP_LEVEL]) if DP_LEVEL in dps else None


def metrics_of(dps: dict) -> dict:
    out = {}
    if DP_ON in dps:
        out["light_on"] = 1.0 if dps[DP_ON] else 0.0
    if DP_LEVEL in dps:
        out["brightness_pct"] = float(dp_to_level(dps[DP_LEVEL]))
    return out


def tuya_devices_of(registry: dict) -> list[str]:
    """device_ids of type `tuya_dimmer` in the control registry — by TYPE (ADR-0026)."""
    return [d for d, c in registry.items() if getattr(c, "device_type", None) == "tuya_dimmer"]


def load_connections(path: Path) -> dict[str, dict]:
    """{device_id: {host, id, key, version}} from instance/tuya-devices.yaml (0600). Incomplete entries are
    skipped with a warning naming the FIELD, never a value."""
    import yaml
    if not Path(path).exists():
        return {}
    out = {}
    for did, cfg in ((yaml.safe_load(Path(path).read_text()) or {}).get("devices") or {}).items():
        cfg = cfg or {}
        missing = [k for k in ("host", "id", "key") if not cfg.get(k)]
        if missing:
            log.warning("tuya: %s is missing %s in %s: skipped", did, ", ".join(missing), path)
            continue
        out[str(did)] = {"host": str(cfg["host"]), "id": str(cfg["id"]), "key": str(cfg["key"]),
                         "version": str(cfg.get("version", "3.3"))}
    return out


class TuyaTransport:
    def __init__(self, devices, broker: str = "localhost", port: int = 1883, confirm_s: float = CONFIRM_S):
        import paho.mqtt.client as mqtt
        self._mqtt = mqtt
        self.devices = set(devices)
        self.broker, self.port, self.confirm_s = broker, port, confirm_s

    def send_and_wait(self, *, node, device_id, area, cmd, now=None, timeout=5.0):
        if device_id not in self.devices:
            return None
        trait, action = cmd.get("trait"), cmd.get("action")
        if trait not in ARG or action != "set":
            return protocol.build_ack(cmd_id=cmd["id"], status="rejected",
                                      reason=f"tuya: unsupported {trait}/{action}")
        value = (cmd.get("args") or {}).get(ARG[trait])
        body = json.dumps({"id": cmd["id"], "ts": time.time(), "trait": trait, "value": value})
        from ..util.mqtt_creds import apply_credentials
        got, answer = threading.Event(), {}

        def on_connect(c, u, flags, rc, props=None):
            c.subscribe(f"tuya/{device_id}/ack", qos=1)

        def on_subscribe(c, *a):
            c.publish(f"tuya/{device_id}/set", body, qos=1, retain=False)

        def on_message(c, u, msg):
            try:
                p = json.loads(msg.payload.decode())
            except ValueError:
                return
            if isinstance(p, dict) and p.get("id") == cmd["id"]:
                answer.update(p)
                got.set()

        c = self._mqtt.Client(self._mqtt.CallbackAPIVersion.VERSION2)
        apply_credentials(c)
        c.on_connect, c.on_subscribe, c.on_message = on_connect, on_subscribe, on_message
        try:
            c.connect(self.broker, self.port, 30)
            c.loop_start()
            got.wait(max(timeout, self.confirm_s))
        except OSError as e:
            log.warning("tuya %s: broker unreachable: %s", device_id, e)
            return None
        finally:
            try:
                c.loop_stop(); c.disconnect()
            except Exception:
                pass
        if not answer.get("ok"):
            log.warning("tuya %s: %s not confirmed: %s", device_id, trait, answer.get("reason", "no answer"))
            return None
        return protocol.build_ack(cmd_id=cmd["id"], status="ok",
                                  reported_state={ARG[trait]: answer.get("value")}, source="commanded")

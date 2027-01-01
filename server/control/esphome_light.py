"""ESPHome tunable-white light (device_type `esphome_light`, e.g. the QuinLED An-Penta-Mini, provisioning/quinled/).

One JSON entity carries everything, unlike the purifier's topic per entity:

    <name>/light/light/state    {"state": "ON", "brightness": 0-255, "color": {"c": 0-255, "w": 0-255}}
    <name>/light/light/command  any subset of {"state", "brightness", "color_temp" (mireds; a non-integer is ignored)}

Pure conversions, shared by the bridge (metrics) and the issuer Transport (levoit_driver.LevoitMqttTransport with
LIGHT_TRAITS). ESPHome's `cwww` light reports the two channel levels, never a colour temperature, so it is worked back
from them: each level is mix^(1/2.8) (ESPHome's gamma), and the mix is linear in mireds between the two whites.
"""
from __future__ import annotations

import json

DEVICE_TYPE = "esphome_light"
STATE, COMMAND = "light/light/state", "light/light/command"
COOL_K, WARM_K = 6500, 2700          # the strip's two whites = the YAML's *_white_color_temperature
GAMMA = 2.8                          # ESPHome's default gamma_correct
STEP_K = 100                         # 8-bit levels resolve ~15 K, so a readback snapped to 100 K is exact


def kelvin_of(cold: float, warm: float) -> int | None:
    c, w = (cold / 255) ** GAMMA, (warm / 255) ** GAMMA
    if c + w <= 0:
        return None
    lo, hi = 1e6 / COOL_K, 1e6 / WARM_K
    return round(1e6 / (lo + (hi - lo) * w / (c + w)) / STEP_K) * STEP_K


def parse(raw: str) -> dict:
    """{on, level, kelvin} — only what the message really carries. {} if it isn't a light state."""
    try:
        d = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(d, dict):
        return {}
    out = {}
    if d.get("state") in ("ON", "OFF"):
        out["on"] = d["state"] == "ON"
    try:
        if d.get("brightness") is not None:
            out["level"] = round(float(d["brightness"]) / 2.55)
        col = d.get("color") or {}
        if "c" in col and "w" in col and (k := kelvin_of(float(col["c"]), float(col["w"]))) is not None:
            out["kelvin"] = k
    except (TypeError, ValueError, AttributeError):
        pass
    return out


def metrics_of(raw: str) -> dict[str, float]:
    s = parse(raw)
    names = {"on": "light_on", "level": "brightness_pct", "kelvin": "color_temp_k"}
    return {names[k]: float(v) for k, v in s.items()}


# trait -> (arg key, command subtopic, payload(value)->str, state subtopic, parse(str)->value): levoit_driver's shape
LIGHT_TRAITS = {
    "switchable": ("on", COMMAND, lambda v: json.dumps({"state": "ON" if v else "OFF"}), STATE,
                   lambda s: parse(s)["on"]),
    "ranged": ("level", COMMAND, lambda v: json.dumps({"brightness": round(int(v) * 2.55)}), STATE,
               lambda s: parse(s)["level"]),
    "color_temp": ("kelvin", COMMAND, lambda v: json.dumps({"color_temp": round(1e6 / int(v))}), STATE,
                   lambda s: parse(s)["kelvin"]),
}


def lights_of(registry: dict) -> set[str]:
    """device_ids of type `esphome_light` in the control registry — by TYPE (ADR-0026)."""
    return {d for d, c in registry.items() if getattr(c, "device_type", None) == DEVICE_TYPE}

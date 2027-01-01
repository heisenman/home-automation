"""ESPHome tunable-white light (QuinLED An-Penta-Mini): conversions, bridge, routing, controls."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server.api import viewmodel as V  # noqa: E402
from server.control import bootstrap, esphome_light as L, functions, traits  # noqa: E402
from server.control.levoit_driver import _TRAIT_MAP, LevoitMqttTransport  # noqa: E402
from server.ingest import levoit_bridge as B  # noqa: E402

TRAITS = {"switchable": {"label": "Light", "now_metric": "light_on"},
          "ranged": {"min": 10, "max": 100, "unit": "%", "label": "Brightness", "now_metric": "brightness_pct",
                     "presets": [10, 35, 60, 100], "slider": True},
          "color_temp": {"min": 2700, "max": 6500, "now_metric": "color_temp_k"}}


def _state(c, w, b=89, s="ON"):
    return json.dumps({"color_mode": "cwww", "state": s, "brightness": b, "color": {"c": c, "w": w}})


def test_kelvin_from_levels_seen_on_the_real_light():
    # (cool, warm) the unit reported 2027-01-01 after color_temp 154 / 250 / 370 mireds
    assert [L.parse(_state(*cw))["kelvin"] for cw in ((255, 19), (255, 235), (26, 255))] == [6500, 4000, 2700]


def test_every_brightness_and_kelvin_step_round_trips():
    for pct in range(1, 101):
        b = json.loads(L.LIGHT_TRAITS["ranged"][2](pct))["brightness"]
        assert L.parse(_state(255, 255, b))["level"] == pct
    lo, hi = 1e6 / L.COOL_K, 1e6 / L.WARM_K
    for k in range(2700, 6501, 100):                       # what ESPHome's firmware does with a color_temp command
        sent = json.loads(L.LIGHT_TRAITS["color_temp"][2](k))["color_temp"]
        assert isinstance(sent, int)                       # the firmware silently ignores a fractional value
        m = min(hi, max(lo, sent))
        ww = (m - lo) / (hi - lo)
        cw, top = 1 - ww, max(ww, 1 - ww)
        lv = [round(255 * (x / top) ** (1 / L.GAMMA)) for x in (cw, ww)]
        assert L.parse(_state(*lv))["kelvin"] == k


def test_junk_is_not_a_state():
    for raw in ("", "online", "[]", "null", '{"brightness": "x"}', '{"color": 5}'):
        assert L.metrics_of(raw) == {}


def test_color_temp_trait_bounds_and_snaps():
    st = traits.get_trait("color_temp").actions["set"]
    assert st({"kelvin": 3549}, TRAITS["color_temp"]) == {"kelvin": 3500}
    for bad in (2600, 6600, None, "warm"):
        try:
            st({"kelvin": bad}, TRAITS["color_temp"])
        except traits.TraitError:
            continue
        raise AssertionError(bad)


def _bridge():
    sent = []
    reg = {"strip": {"device_id": "light_x", "area": "h_office", "device_type": "esphome_light"}}
    b = B.LevoitBridge(reg, NS(publish=lambda t, p, **k: sent.append((t, json.loads(p)))))
    say = lambda topic, p: b.on_message(None, None, NS(topic=topic, payload=p.encode()))  # noqa: E731
    return b, sent, say


def test_bridge_publishes_canonical_light_state_once_per_change():
    b, sent, say = _bridge()
    assert ("+/light/light/state", 0) in B.bridge_subscriptions()
    say("strip/light/light/state", _state(255, 235))
    say("strip/light/light/state", _state(255, 235))
    assert len(sent) == 1 and sent[0][0] == "home/h_office/light_x/state"
    assert json.dumps({"light_on": 1.0, "brightness_pct": 35.0, "color_temp_k": 4000.0})[1:-1] in json.dumps(sent[0][1])
    say("strip/light/light/state", _state(255, 235, s="OFF"))
    assert len(sent) == 2


def test_heartbeat_repeats_a_live_light_but_not_an_unplugged_one():
    b, sent, say = _bridge()
    say("strip/light/light/state", _state(255, 235))
    b._heartbeat_s = 0
    ticks = iter([None, None])

    class Stop(Exception):
        pass

    def sleep(_):
        if next(ticks, Stop) is Stop:
            raise Stop
    real, B.time = B.time, NS(sleep=sleep)
    try:
        for status, more in (("online", 2), ("offline", 0)):
            say("strip/status", status)
            n, ticks = len(sent), iter([None, None])
            try:
                b._heartbeat_loop()
            except Stop:
                pass
            assert len(sent) - n == more, status
    finally:
        B.time = real


def test_bootstrap_routes_lights_and_purifiers_by_type(tmp_path):
    dev = lambda t, f, tr: {"node": "server", "area": "h_office", "device_type": t, "function": f,  # noqa: E731
                            "manual": True, "traits": tr}
    (tmp_path / "control.yaml").write_text(json.dumps({"version": 1, "devices": {
        "light_x": dev("esphome_light", "illuminate", TRAITS),
        "pur": dev("air_purifier", "purify_air", {"switchable": {}, "ranged": {"min": 1, "max": 4}})}}))
    (tmp_path / "levoit-devices.yaml").write_text("strip: {device_id: light_x}\nlev: {device_id: pur}\n")
    (tmp_path / "s.yaml").write_text("light_x: testsecret\npur: testsecret\n")
    issuer, _, _ = bootstrap.build_issuer("m", control_registry=tmp_path / "control.yaml",
                                          node_secrets_lut=tmp_path / "none", control_policy=tmp_path / "none",
                                          control_secrets=tmp_path / "s.yaml", midea_device_env=tmp_path / "none")
    o = issuer.transport.overrides
    assert isinstance(o["light_x"], LevoitMqttTransport) and o["light_x"].trait_map is L.LIGHT_TRAITS
    assert o["light_x"].require_online and o["pur"].trait_map is _TRAIT_MAP and not o["pur"].require_online
    assert functions.validate("light_x", "illuminate", list(TRAITS)) is None


def test_controls_and_state_in_the_app():
    cs = {c["kind"]: c for c in V.build_controls(TRAITS, manual=True)}
    ct = cs["color_temp"]
    assert [(o["label"], o["value"]) for o in ct["options"]] == [("Warm", 2700), ("Neutral", 4000), ("Cool", 6500)]
    assert ct["action"]["arg_key"] == "kelvin" and ct["slider"] == {"min": 2700, "max": 6500, "step": 100}
    vals = {"light_on": 1.0, "brightness_pct": 35.0, "color_temp_k": 4000.0}
    now = V.trait_now_values(lambda m: (vals[m], "t"), TRAITS)
    assert now[ct["now_key"]] == 4000 and V.manual_state_label(TRAITS, now) == "On · 35%"
    assert "color_temp" not in {c["kind"] for c in V.build_controls({"ranged": {"min": 1, "max": 3}})}


if __name__ == "__main__":
    from tests._harness import run_module
    run_module(globals())

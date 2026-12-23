"""Tests for the display view-model BFF (server/api/viewmodel.py)."""
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server.api import viewmodel as V  # noqa: E402
from server.control import control_store as store  # noqa: E402
from server.storage import writer as W  # noqa: E402
from tests._harness import run_module  # noqa: E402

DEV = "dehumidifier_office"
SRC = "meter_pro_living_room"
POLICY = {"enabled": True, "source_sensor": SRC,
          "control": {"strategy": "hysteresis", "on_above": 44, "off_below": 40},
          "sensor_stale_min": 10}


def _now_and_iso():
    t = datetime(2026, 6, 22, 12, 0, 0, tzinfo=timezone.utc)
    return t.timestamp(), t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _control(tmp):
    c = sqlite3.connect(":memory:")
    store.ensure_schema(c)
    store.seed_policy(c, DEV, POLICY)
    return c


def _hot(tmp, src_ts, dehum_ts):
    conn = W._open_db(Path(tmp) / "hot.db")
    W._insert_readings(conn, {"schema": 1, "device_id": SRC, "device_type": "switchbot_meter",
                              "area": "living_room", "transport": "ble-adv", "ts": src_ts,
                              "metrics": {"humidity_pct": 43.0}})
    W._insert_readings(conn, {"schema": 1, "device_id": DEV, "device_type": "dehumidifier",
                              "area": "living_room", "transport": "midea-lan", "ts": dehum_ts,
                              "metrics": {"humidity_pct": 30.0}, "meta": {"authoritative": False}})
    return conn


def test_full_snapshot_ok():
    now, iso = _now_and_iso()
    with tempfile.TemporaryDirectory() as tmp:
        cc, hc = _control(tmp), _hot(tmp, iso, iso)
        store.append_log(cc, DEV, True, "rule", "RH 43 in deadband -> hold ON", False, "noop")
        vm = V.build_display(cc, hc, DEV, now + 30)            # 30s after the reading
        assert vm["running"] is True
        assert vm["health"] == "ok"
        assert vm["sensor"]["device_id"] == SRC and vm["sensor"]["humidity_pct"] == 43.0
        assert vm["sensor"]["age_s"] == 30
        assert vm["onboard"]["humidity_pct"] == 30.0          # device's own read, surfaced
        assert vm["control"]["on_above"] == 44
        assert vm["last_decision"]["source"] == "rule"
        assert vm["override"] is None


def test_stale_sensor_health():
    now, iso = _now_and_iso()
    with tempfile.TemporaryDirectory() as tmp:
        cc, hc = _control(tmp), _hot(tmp, iso, iso)
        vm = V.build_display(cc, hc, DEV, now + 11 * 60)       # 11m > 10m stale window
        assert vm["health"] == "stale"


def test_override_health_and_passthrough():
    now, iso = _now_and_iso()
    with tempfile.TemporaryDirectory() as tmp:
        cc, hc = _control(tmp), _hot(tmp, iso, iso)
        store.set_override(cc, DEV, "off", now + 20 * 60)
        vm = V.build_display(cc, hc, DEV, now + 30)
        assert vm["health"] == "overridden"
        assert vm["override"]["action"] == "off"


def test_disabled_health():
    now, iso = _now_and_iso()
    with tempfile.TemporaryDirectory() as tmp:
        cc, hc = _control(tmp), _hot(tmp, iso, iso)
        pol = store.get_policy(cc, DEV); pol["enabled"] = False
        store.set_policy(cc, DEV, pol)
        vm = V.build_display(cc, hc, DEV, now + 30)
        assert vm["health"] == "disabled"


def test_unknown_device_returns_none():
    now, _ = _now_and_iso()
    with tempfile.TemporaryDirectory() as tmp:
        cc = _control(tmp)
        assert V.build_display(cc, None, "nope", now) is None


def test_no_hot_db_degrades_gracefully():
    now, _ = _now_and_iso()
    with tempfile.TemporaryDirectory() as tmp:
        cc = _control(tmp)
        vm = V.build_display(cc, None, DEV, now)               # no hot.db connection
        assert vm["sensor"] is None and vm["onboard"] is None
        assert vm["health"] == "stale"                          # no sensor -> stale, fail-safe


def test_sensor_list_groups_and_excludes_self_reports():
    now, iso = _now_and_iso()
    with tempfile.TemporaryDirectory() as tmp:
        hc = _hot(tmp, iso, iso)                                 # SRC meter (auth) + DEV onboard (non-auth)
        # a second trusted meter in another area, plus a battery metric on SRC
        W._insert_readings(hc, {"schema": 1, "device_id": "meter_attic", "device_type": "switchbot_meter",
                                "area": "attic", "transport": "ble-adv", "ts": iso,
                                "metrics": {"humidity_pct": 55.0, "temperature_c": 30.0, "battery_pct": 80}})
        sensors = V.build_sensor_list(hc, now + 5)
        ids = [s["device_id"] for s in sensors]
        assert SRC in ids and "meter_attic" in ids
        assert DEV not in ids                                    # device self-report excluded
        attic = next(s for s in sensors if s["device_id"] == "meter_attic")
        assert attic["area"] == "attic" and attic["metrics"]["battery_pct"] == 80
        assert attic["metrics"]["humidity_pct"] == 55.0
        assert [s["area"] for s in sensors] == sorted(s["area"] for s in sensors)   # grouped by area


class _Ctl:
    def __init__(self, traits):
        self.traits_cfg = traits


def test_display_includes_traits_and_actuator():
    now, iso = _now_and_iso()
    with tempfile.TemporaryDirectory() as tmp:
        cc, hc = _control(tmp), _hot(tmp, iso, iso)
        W._insert_readings(hc, {"schema": 1, "device_id": DEV, "device_type": "dehumidifier",
                                "area": "living_room", "transport": "midea-lan", "ts": iso,
                                "metrics": {"target_humidity_pct": 55, "fan_speed": 2},
                                "meta": {"authoritative": False}})
        reg = {DEV: _Ctl({"switchable": {"safe_on": False}, "setpoint": {"min": 35, "max": 85},
                          "ranged": {"min": 1, "max": 3}})}
        vm = V.build_display(cc, hc, DEV, now + 5, registry=reg)
        assert vm["traits"]["setpoint"]["max"] == 85 and vm["traits"]["ranged"]["min"] == 1
        assert vm["actuator"]["target_pct"] == 55 and vm["actuator"]["fan_speed"] == 2
        # without a registry, traits is None (capabilities just absent, no crash)
        assert V.build_display(cc, hc, DEV, now + 5)["traits"] is None


def test_sensor_list_hides_unknown_devices():
    now, iso = _now_and_iso()
    with tempfile.TemporaryDirectory() as tmp:
        hc = _hot(tmp, iso, iso)
        W._insert_readings(hc, {"schema": 1, "device_id": "unknown_f2b204065a61",
                                "device_type": "switchbot_meter", "area": "unknown", "transport": "ble-adv",
                                "ts": iso, "metrics": {"humidity_pct": 50.0}})
        ids = [s["device_id"] for s in V.build_sensor_list(hc, now + 5)]
        assert SRC in ids and not any(i.startswith("unknown") for i in ids)


def test_sensor_list_applies_meta_overlay():
    now, iso = _now_and_iso()
    with tempfile.TemporaryDirectory() as tmp:
        hc = _hot(tmp, iso, iso)
        W._insert_readings(hc, {"schema": 1, "device_id": "meter_attic", "device_type": "switchbot_meter",
                                "area": "attic", "transport": "ble-adv", "ts": iso,
                                "metrics": {"humidity_pct": 55.0}})
        meta = {SRC: {"name": "Living Room Pro", "room": "den", "hidden": False},
                "meter_attic": {"name": None, "room": None, "hidden": True}}
        sensors = V.build_sensor_list(hc, now + 5, meta=meta)
        ids = [s["device_id"] for s in sensors]
        assert "meter_attic" not in ids                      # hidden -> dropped
        src = next(s for s in sensors if s["device_id"] == SRC)
        assert src["name"] == "Living Room Pro" and src["room"] == "den"  # overlay applied


def test_sensor_list_drops_retired():
    now, iso = _now_and_iso()
    with tempfile.TemporaryDirectory() as tmp:
        hc = _hot(tmp, iso, iso)
        W._insert_readings(hc, {"schema": 1, "device_id": "meter_dead", "device_type": "switchbot_meter",
                                "area": "garage", "transport": "ble-adv", "ts": iso,
                                "metrics": {"humidity_pct": 55.0}})
        meta = {"meter_dead": {"name": None, "room": None, "hidden": False, "retired": True}}
        ids = [s["device_id"] for s in V.build_sensor_list(hc, now + 5, meta=meta)]
        assert "meter_dead" not in ids                       # retired -> dropped from the view


def test_display_includes_meta_name_room():
    now, iso = _now_and_iso()
    with tempfile.TemporaryDirectory() as tmp:
        cc, hc = _control(tmp), _hot(tmp, iso, iso)
        vm = V.build_display(cc, hc, DEV, now + 5, meta={DEV: {"name": "Office Dehum", "room": "office"}})
        assert vm["name"] == "Office Dehum" and vm["room"] == "office"
        assert V.build_display(cc, hc, DEV, now + 5)["name"] is None   # no overlay -> null, UI falls back


def test_build_alerts():
    sensors = [
        {"device_id": "meter_a", "name": "Bedroom", "metrics": {"battery_pct": 8.0}, "age_s": 30},   # crit batt
        {"device_id": "meter_b", "metrics": {"battery_pct": 15.0}, "age_s": 30},                      # warn batt
        {"device_id": "meter_c", "metrics": {"battery_pct": 90.0}, "age_s": 4000},                    # unreachable
        {"device_id": "meter_d", "metrics": {"battery_pct": 90.0}, "age_s": 30},                      # fine
    ]
    displays = [
        {"device_id": "dehum", "name": "Dehum", "last_decision": {"source": "safety",
            "reason": "interlock tank_full -> OFF"}, "override": None},                               # tank
        {"device_id": "d2", "last_decision": {"source": "rule", "reason": "x"},
            "override": {"action": "off", "expires_in_min": 3}},                                      # override exp
    ]
    a = V.build_alerts(sensors, displays, 0.0)
    kinds = {x["kind"] for x in a}
    assert kinds == {"low_battery", "unreachable", "tank_full", "override_expiring"}
    assert a[0]["severity"] == "critical"                       # critical sorted first
    crit = [x for x in a if x["severity"] == "critical"]
    assert {x["kind"] for x in crit} == {"low_battery", "tank_full"}
    assert next(x for x in a if x["kind"] == "low_battery")["name"] == "Bedroom"  # friendly name used
    assert V.build_alerts([s for s in sensors if s["device_id"] == "meter_d"], [], 0.0) == []  # all-fine


def test_sensor_list_applies_calibration():
    now, iso = _now_and_iso()
    with tempfile.TemporaryDirectory() as tmp:
        hc = _hot(tmp, iso, iso)                              # SRC humidity 43
        sensors = V.build_sensor_list(hc, now + 5, calib={SRC: {"humidity_pct": -3.0}})
        src = next(s for s in sensors if s["device_id"] == SRC)
        assert src["metrics"]["humidity_pct"] == 40.0        # 43 + (-3) display offset
        assert src["offsets"] == {"humidity_pct": -3.0}


def test_dewpoint_formula():
    assert abs(V.dewpoint_c(25.0, 50.0) - 13.9) < 0.2     # 25°C/50% ≈ 13.9°C dew point
    assert V.dewpoint_c(20.0, 0) is None                  # RH<=0 undefined
    assert V.dewpoint_c(None, 50) is None


def test_dewpoint_added_when_temp_and_rh_present():
    now, iso = _now_and_iso()
    with tempfile.TemporaryDirectory() as tmp:
        hc = _hot(tmp, iso, iso)
        W._insert_readings(hc, {"schema": 1, "device_id": "meter_both", "device_type": "switchbot_meter",
                                "area": "den", "transport": "ble-adv", "ts": iso,
                                "metrics": {"temperature_c": 25.0, "humidity_pct": 50.0}})
        sensors = V.build_sensor_list(hc, now + 5)
        both = next(s for s in sensors if s["device_id"] == "meter_both")
        assert abs(both["metrics"]["dewpoint_c"] - 13.9) < 0.3
        src = next(s for s in sensors if s["device_id"] == SRC)
        assert "dewpoint_c" not in src["metrics"]         # SRC has only humidity -> no dew point


def test_sensor_list_empty_without_hot():
    now, _ = _now_and_iso()
    assert V.build_sensor_list(None, now) == []


# ── shared UI spec (ADR-0019 merge) ──────────────────────────────────────────────
def test_metric_catalog_shape():
    """Every catalog entry carries the full render contract the two renderers depend on."""
    for key, spec in V.METRIC_CATALOG.items():
        assert set(spec) == {"label", "unit", "color", "precision", "graph"}, key
        assert isinstance(spec["label"], str) and spec["label"]
        assert isinstance(spec["precision"], int) and spec["precision"] >= 0
        assert isinstance(spec["graph"], bool)


def test_metric_spec_default_for_unknown():
    s = V.metric_spec("no_such_metric")
    assert s["key"] == "no_such_metric" and s["graph"] is False and s["label"] == "no_such_metric"
    known = V.metric_spec("temperature_c")
    assert known["key"] == "temperature_c" and known["unit"] == "°C" and known["graph"] is True


def test_ui_metric_catalog_matches_pwa_graphable_contract():
    """The catalog order + keys must equal the PWA's baked-in GRAPHABLE fallback (server/web/app.js)
    so the refactor is a byte-for-byte swap. If GRAPHABLE changes, update METRIC_CATALOG in lockstep."""
    cat = V.ui_metric_catalog()
    assert [c["key"] for c in cat] == [
        "temperature_c", "humidity_pct", "dewpoint_c", "air_quality", "air_quality_v2", "air_quality_v3", "air_quality_tc", "air_quality_pm25",
        "aq_local_excess", "aq_hour_anomaly", "vent_coupling", "vent_ah_excess", "voc_night_shift", "co2_ppm",
        "radon_bqm3", "pressure_hpa", "pm25_ugm3", "aqi", "voc_index", "voc_raw",
        "nox_index", "nox_raw", "eco2", "tvoc", "gas_ohm", "power_w", "brightness_pct", "energy_today_kwh",
        "supply_cfm", "exhaust_cfm", "supply_rpm", "exhaust_rpm", "supply_temp_c"]
    for c in cat:
        assert {"key", "label", "unit", "color", "precision", "graph"} <= set(c)
        assert c["graph"] is True


def test_sensor_graphs_filtered_and_ordered():
    """sensor_graphs = present graphable metrics in catalog order (== PWA GRAPHABLE.filter(present))."""
    g = V.sensor_graphs({"humidity_pct": 50.0, "temperature_c": 21.0, "battery_pct": 90})
    assert [x["key"] for x in g] == ["temperature_c", "humidity_pct"]   # catalog order; battery not graphable
    assert V.sensor_graphs({}) == []


def test_build_sensor_list_emits_graphs_field():
    now, iso = _now_and_iso()
    with tempfile.TemporaryDirectory() as tmp:
        hc = _hot(tmp, iso, iso)
        W._insert_readings(hc, {"schema": 1, "device_id": "meter_both", "device_type": "switchbot_meter",
                                "area": "den", "transport": "ble-adv", "ts": iso,
                                "metrics": {"temperature_c": 25.0, "humidity_pct": 50.0}})
        both = next(s for s in V.build_sensor_list(hc, now + 5) if s["device_id"] == "meter_both")
        keys = [g["key"] for g in both["graphs"]]
        assert keys == ["temperature_c", "humidity_pct", "dewpoint_c"]   # derived dewpoint is graphable too
        assert all({"label", "unit", "color"} <= set(g) for g in both["graphs"])


if __name__ == "__main__":
    run_module(globals())


# ── ADR-0029: paginated panel tiles (bounded per-page transfer) ──
from server.api.viewmodel import paginate_panel_tiles, PANEL_TILES_MAX_PER


def _sens(did, graphs=True):
    return {"device_id": did, "room": did, "metrics": {"temperature_c": 20.0},
            "graphs": [{"key": "temperature_c", "unit": "C", "precision": 1}] if graphs else []}


def test_paginate_empty_is_one_page():
    assert paginate_panel_tiles([], 0, 6) == {"page": 0, "pages": 1, "per": 6, "total": 0, "sensors": []}


def test_paginate_drops_non_renderable():           # no graphs -> not shown -> not counted
    r = paginate_panel_tiles([_sens("a"), _sens("b", graphs=False), _sens("c")], 0, 6)
    assert r["total"] == 2 and [s["device_id"] for s in r["sensors"]] == ["a", "c"]


def test_paginate_slices_pages_in_order():
    sensors = [_sens(f"d{i}") for i in range(13)]
    r0 = paginate_panel_tiles(sensors, 0, 6)
    assert r0["pages"] == 3 and len(r0["sensors"]) == 6
    assert [s["device_id"] for s in r0["sensors"]] == [f"d{i}" for i in range(6)]
    r2 = paginate_panel_tiles(sensors, 2, 6)
    assert len(r2["sensors"]) == 1 and r2["sensors"][0]["device_id"] == "d12"


def test_paginate_clamps_page_overflow_to_last():
    r = paginate_panel_tiles([_sens(f"d{i}") for i in range(3)], 99, 6)
    assert r["page"] == 0 and len(r["sensors"]) == 3


def test_paginate_clamps_per_to_bounds():
    sensors = [_sens(f"d{i}") for i in range(50)]
    assert paginate_panel_tiles(sensors, 0, 999)["per"] == PANEL_TILES_MAX_PER   # O(1) buffer guarantee
    assert paginate_panel_tiles(sensors, 0, 0)["per"] == 1


def test_paginate_preserves_sensor_shape_for_panel_parse():
    r = paginate_panel_tiles([_sens("a")], 0, 6)
    assert r["sensors"][0]["graphs"][0]["key"] == "temperature_c"

"""ha-controller — the automation runtime (ADR-0011).

Each tick, for every enabled device: read its live state (interlocks) via the driver, gather the latest
trusted sensor reading + active override + schedule, run the PURE resolver, and — if it says act —
issue the command through the signed/ACL issuer. Persists cycle timestamps + control_log, emits
comms-events, publishes device state (incl the onboard RH as NON-authoritative), and fails safe on
stale/unreachable. The decision logic is automation.resolve(); this is its plumbing.
"""
from __future__ import annotations

import argparse
import calendar
import json
import logging
import os
import sqlite3
import threading
import time
from pathlib import Path

from server.comms import events as ev
from server.control import (actuator_state, bootstrap, control_store as store, dewpoint_law, dry_boost, follow,
                            manual_restore, study_rotation, wet_trim)
from server.control.law import bands as law_bands
from server.control.law import holds as law_holds
from server.control.law import models as law_models
from server.control.law import shadow as law_shadow
from server.control.law import solve as law_solve
from server.control.law import thermo as law_thermo
from server.control.midea_driver import GarbledStatus
from server.control.registry import load_control_registry
from server.util.psychro import dewpoint_c
from server.util.registry_reload import RegistryReloader
from server.control.automation import (
    DEFAULT_SCENE, DeviceState, Override, Policy, Reading, Resolution, _gate, _level_for, apply_scene, house_tod,
    in_window,
    resolve, schedule_off_now)
from server.control.secret_store import available_master

log = logging.getLogger("ha.controller")

# first-run defaults for the dehumidifier (agreed 2026-06-22: living_room source, ON>=44 / OFF<40).
DEFAULT_POLICY = {
    "enabled": True,
    "source_sensor": "meter_pro_living_room",
    "control": {"strategy": "hysteresis", "on_above": 44, "off_below": 40,
                "min_on_min": 10, "min_off_min": 5},
    "schedule": [],
    "defaults": {"running": False},
    "sensor_stale_min": 10,
}

# first-run defaults for the Levoit purifier (Hugh 2026-06-27: PM2.5 speed-stepping, self-sourced).
# source_sensor is filled in at seed time with the purifier's OWN device_id (self-sourced), resolved from
# the registry by device_type — never a hardcoded id (ADR-0026: renames flow through with no code change).
LEVOIT_POLICY = {
    "enabled": True,
    "source_sensor": None,                       # set to the purifier's own device_id at seed time
    "control": {"strategy": "threshold_ranged", "metric": "pm25_ugm3",
                "bands": [{"max": 12, "level": 1}, {"max": 35, "level": 2},
                          {"max": 55, "level": 3}, {"max": None, "level": 4}]},
    "schedule": [],
    "defaults": {"running": True},
    "sensor_stale_min": 15,
}

# Broan ERV (device_type erv). Seeded DISABLED: the ERV has no sensor of its own, so the operator picks which
# air-quality sensors to average (ADR-0014 R2 — never auto-wired) and enables it in the PWA. Bands run on the
# unified 0-100 index (higher = cleaner) at the ADR-0035 edges, so worse air -> higher level; level N is the
# ERV's mode `levels[N-1]` (low/med/high/turbo). LOW is the floor: the air-quality rule never turns it off — an
# explicit Off override / scene / schedule does (Hugh, 2026-10-04), and so can the opt-in wet trim (`wet_trim`,
# server/control/wet_trim.py: one level per step_c of outdoor-over-indoor dew point, down to off; Hugh, 2026-11-10).
ERV_POLICY = {
    "enabled": False,
    "source_sensor": None,
    "source_sensors": [],
    "aggregate": "mean",
    "control": {"strategy": "threshold_ranged", "metric": "air_quality",
                "bands": [{"max": 40, "level": 3}, {"max": 60, "level": 2}, {"max": None, "level": 1}]},
    "schedule": [],
    "defaults": {"running": True},
    "sensor_stale_min": 30,
}

# Aprilaire E070 (device_type dehum) — DISABLED until the operator picks the RH sensors to average (R2).
# Hysteresis on the AVERAGE of those sensors; the call is a lease the controller renews. `ventilation`
# couples it to the ERV it sits in series with (Hugh, 2026-10-04): while dehumidifying the ERV runs at AT
# LEAST `during_level`; after each stop at AT LEAST `after_level` for `after_min` to blow the coil dry. A
# floor, never a ceiling — the ERV runs max(own air-quality level, floor).
DEHUM_POLICY = {
    "enabled": False,
    "source_sensor": None,
    "source_sensors": [],
    "aggregate": "mean",
    "control": {"strategy": "hysteresis", "metric": "humidity_pct", "on_above": 55, "off_below": 50,
                "min_on_min": 10, "min_off_min": 10},
    # during_level 1 (Low), not Med (2026-10-05): the dehum's own blower moves air through its coil, and less
    # fresh air means less humid outdoor air to remove in summer. Dry-out stays High (≈ Turbo's airflow here).
    "ventilation": {"device": None, "during_level": 1, "after_level": 3, "after_min": 15},
    # every call is a FORCE-RUN (RS-485 on=0x02): run regardless of the E070's own dew-point setpoint.
    "force_run": True,
    # Skip calling when the OUTDOOR dew point is below min_dewpoint_c (40 °F): that air is so dry that
    # ventilation alone dries the house, and it is where the E070's E8 inlet lockout starts. Outdoor dew point
    # is a deliberately conservative proxy — the unit's real inlet is post-ERV air (in cold weather the ERV
    # adds moisture), so this errs toward skipping. Gates on dew point ONLY: outdoor TEMPERATURE would wrongly
    # block cold days, since the ERV warms the air before the coil. A manual Boost override bypasses it; a
    # stale/missing outdoor reading fails OPEN (the unit protects itself; 'Called but not running' surfaces it).
    "outdoor_gate": {"sensor": None, "min_dewpoint_c": 4.4},
    "schedule": [],
    "defaults": {"running": False},
    "sensor_stale_min": 30,
}
LEASE_RENEW_BELOW_S = 300


def _level_words(text: str, labels: list) -> str:
    """'sensor 76 -> speed 1' -> 'sensor 76 -> low' for a level-mode device (labels = its mode `levels`)."""
    import re

    def word(m):
        n = int(m.group(2))
        return labels[n - 1] if 1 <= n <= len(labels) else m.group(0)
    return re.sub(r"\b(speed|level) (\d+)\b", word, text)      # renew a leased call once less than this is left on it

# Which sensor metric the loop drives on. The policy may name it explicitly (control.metric — e.g. an
# air-quality device choosing pm25_ugm3 vs aqi); otherwise it defaults by strategy. Default = RH.
_DEFAULT_METRIC_BY_STRATEGY = {"threshold_ranged": "pm25_ugm3"}
DEFAULT_CONTROL_METRIC = "humidity_pct"

# Metrics that are DERIVED server-side and therefore never appear in an MQTT /state payload. The
# controller's reading cache is fed exclusively by on_message, so a policy driving on one of these would
# find nothing there and fail safe to its default forever — silently, since "no reading" is
# indistinguishable from "sensor offline". These are resolved out of hot.db instead, where the sampler
# stores them (ha-gas-quality-sampler, every 60s, with its own frozen-input freshness gate).
#
# The stored row's OWN ts is used, so the normal sensor_stale_min logic still governs: if the sampler
# stops writing, the source goes stale and the resolver fails safe exactly as it would for a dead radio.
DERIVED_METRICS = frozenset({"air_quality"})

# Metrics where a LOWER value is the worse one (cleanliness scores: ADR-0035's 0-100, higher = cleaner). For
# everything else (RH, PM2.5, AQI, VOC index) higher is worse. Used by aggregate "worst".
LOWER_IS_WORSE = frozenset({"air_quality", "air_quality_v2", "air_quality_v3", "air_quality_pm25",
                            "air_quality_tc"})


def worst_value(metric: str, members: list) -> tuple:
    """The worst of [(value, ts, sid), ...] for `metric`. Pure."""
    return (min if metric in LOWER_IS_WORSE else max)(members, key=lambda m: m[0])
_DERIVED_MAX_AGE_S = 3600.0      # ignore stored points older than this outright (cheap query bound)


def control_metric(pol: dict) -> str:
    c = (pol or {}).get("control", {}) or {}
    return c.get("metric") or _DEFAULT_METRIC_BY_STRATEGY.get(c.get("strategy"), DEFAULT_CONTROL_METRIC)


class Controller:
    def __init__(self, issuer, drivers: dict, registry: dict, db: str, mqtt_client=None,
                 hot_db: str | None = None):
        self.issuer = issuer
        self.drivers = drivers                 # device_id -> MideaDriver
        self.registry = registry               # device_id -> DeviceCtl
        self._registry_reloader = None         # optional live control.yaml reload (attach_registry_reloader)
        self.db = db
        self.hot_db = hot_db                   # readings store, for DERIVED_METRICS (None = MQTT only)
        self.mqtt = mqtt_client
        self.readings: dict[str, Reading] = {}  # sensor device_id -> latest control Reading
        self.telemetry: dict[str, dict] = {}    # device_id -> {running, fan, ts} for driverless MQTT devices
        self._night_active = False               # night-mode edge state (dusk->LEDs off, dawn->on)
        self._lock = threading.Lock()
        self._study = study_rotation.StudyRotation(store)   # dehumidifier study Phase 3 (off unless enabled)
        self._last_status: dict[str, dict] = {}  # device_id -> last local-driver status (study: Midea bucket)
        self._law = law_shadow.Shadow(store)   # unified control law (docs/design/unified-control-law.md): shadow, and
                                               # the driver of every device enrolled `law` (_apply_law)
        self._started: float | None = None     # first tick: a law-driven device holds until the law's first decision
        self._law_thermo: dict[str, dict] = {}   # thermostat -> {channel: last issue ts, "note", "seen", "wrote"}
        self._avail: dict[str, tuple[bool, float]] = {}   # device -> (online, ts) from a bridge's meta.online
        self._presence: dict[str, dict] = {}     # Manual devices: {online, returned, tries, last_try}

    def _conn(self):
        c = sqlite3.connect(self.db)
        store.ensure_schema(c)
        return c

    # ── MQTT sensor intake ──────────────────────────────────────────────────────
    def on_message(self, client, userdata, msg):
        try:
            p = json.loads(msg.payload.decode())
        except Exception:
            return
        did = p.get("device_id")
        if not did:
            return
        meta = p.get("meta") if isinstance(p.get("meta"), dict) else {}
        if "online" in meta:                    # a bridge's availability (the purifiers' ESPHome LWT)
            with self._lock:
                self._avail[did] = (bool(meta["online"]), time.time())
        metrics = p.get("metrics") or {}
        # store ALL numeric metrics for this source + a receive ts; _pick_source extracts whichever metric
        # the consuming device's policy selects (humidity_pct, pm25_ugm3, aqi, …) at tick time.
        nums = {k: float(v) for k, v in metrics.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool)}
        if nums:
            with self._lock:
                self.readings[did] = {"m": nums, "ts": time.time()}
        # leased-call actuators (the Aprilaire) report the call pin + lease remaining
        if metrics.get("dh_call") is not None:
            with self._lock:
                self.telemetry[did] = {"running": bool(metrics["dh_call"]), "fan": None,
                                       "lease_left_s": metrics.get("call_left_s"),
                                       "force": metrics.get("dh_force"), "ts": time.time()}
        # level-mode actuators (the ERV) report their MODE; translate it to running + level for the resolver
        if metrics.get("fan_mode") is not None:
            lm = self._level_modes(did)
            if lm is not None:
                fm = int(metrics["fan_mode"])
                with self._lock:
                    self.telemetry[did] = {
                        "running": fm != lm["off_val"],
                        "fan": (lm["vals"].index(fm) + 1) if fm in lm["vals"] else None,
                        "fan_mode": fm, "ts": time.time(),
                    }
        # actuator telemetry for driverless MQTT devices (e.g. Levoit) that have no local-driver status()
        fan_on, fan_speed = metrics.get("fan_on"), metrics.get("fan_speed")
        if fan_on is not None or fan_speed is not None:
            with self._lock:
                self.telemetry[did] = {
                    "running": (bool(fan_on) if fan_on is not None else None),
                    "fan": (int(fan_speed) if fan_speed is not None else None),
                    "ts": time.time(),
                }

    def inject_reading(self, sensor_id: str, value: float, ts: float, metric: str = "humidity_pct"):
        """Test/seed hook. Stores `value` under `metric` (default RH, matching the dehumidifier)."""
        with self._lock:
            self.readings[sensor_id] = {"m": {metric: value}, "ts": ts}

    def _latest_stored(self, sensor_id: str, metric: str, now: float):
        """Newest stored reading of `metric` for `sensor_id` from hot.db, as {"m": {...}, "ts": epoch} —
        the same shape on_message caches, so _pick_source treats both identically. Only used for
        DERIVED_METRICS, which never reach MQTT. Returns None if absent, unparseable, or older than
        _DERIVED_MAX_AGE_S. Read-only and best-effort: a missing/locked hot.db must never kill a tick."""
        if not self.hot_db:
            return None
        try:
            conn = sqlite3.connect(f"file:{self.hot_db}?mode=ro", uri=True, timeout=2.0)
            try:
                row = conn.execute(
                    "SELECT value, ts FROM readings WHERE device_id=? AND metric=? "
                    "ORDER BY ts DESC LIMIT 1", (sensor_id, metric)).fetchone()
            finally:
                conn.close()
        except Exception:
            log.debug("hot.db lookup failed for %s/%s", sensor_id, metric, exc_info=True)
            return None
        if not row or row[0] is None:
            return None
        # readings.ts is ISO-8601 UTC ('...Z'). timegm, NOT mktime — mktime reads the tuple as LOCAL
        # time, which silently shifts the age by the box's UTC offset and would make a fresh point look
        # hours stale (or a stale one fresh) the moment this runs anywhere but a UTC box.
        try:
            ts = calendar.timegm(time.strptime(str(row[1]), "%Y-%m-%dT%H:%M:%SZ"))
        except Exception:
            return None
        if now - ts > _DERIVED_MAX_AGE_S:
            return None
        return {"m": {metric: float(row[0])}, "ts": float(ts)}

    def _pick_source(self, pol, stale_s, now):
        """Pick the control input: the FIRST FRESH reading of the policy's control metric across
        [source_sensor] + fallback_sensors. If none are fresh, return the first one seen (possibly stale)
        so the resolver fail-safes to default. Returns (Reading|None, used_id|None, via_fallback).

        Sources are resolved from the MQTT cache, EXCEPT for DERIVED_METRICS (air_quality), which are
        computed server-side and never published — those come from hot.db carrying their stored ts, so
        freshness is judged the same way for both."""
        metric = control_metric(pol)
        derived = metric in DERIVED_METRICS
        if pol.get("aggregate") in ("mean", "worst") and pol.get("source_sensors"):
            return self._mean_source(pol["source_sensors"], metric, derived, stale_s, now,
                                     worst=pol["aggregate"] == "worst")
        primary = pol.get("source_sensor")
        order = [primary, *(pol.get("fallback_sensors") or [])]
        first = None
        with self._lock:
            live = dict(self.readings) if not derived else {}
        for sid in order:
            if not sid:
                continue
            rec = live.get(sid)
            if rec is None or metric not in rec["m"]:
                # derived metrics are never in the cache; go to the stored series instead
                rec = self._latest_stored(sid, metric, now) if derived else None
            if rec is None or metric not in rec["m"]:
                continue                                  # this source doesn't carry the control metric
            r = Reading(rec["m"][metric], rec["ts"])
            if first is None:
                first = (r, sid)
            if (now - rec["ts"]) <= stale_s:
                return r, sid, sid != primary
        if first:
            return first[0], first[1], first[1] != primary
        return None, None, False

    def _mean_source(self, sids, metric, derived, stale_s, now, worst=False):
        """The MEAN of the fresh readings of `metric` across `sids` (an operator-chosen set — e.g. the rooms
        an ERV ventilates) — or, with `worst`, the WORST fresh one (aggregate "worst", Hugh 2026-10-26: one bad
        room must ramp the ERV even when the average looks fine; worst = lowest for a cleanliness score, highest
        otherwise — see worst_value). Stale/missing members are left out, not counted as zero; the result's ts
        is the OLDEST fresh member's, so staleness stays conservative. No fresh member -> the first stale one,
        so the resolver fail-safes exactly as for a single dead source."""
        with self._lock:
            live = dict(self.readings) if not derived else {}
        fresh, first = [], None
        for sid in sids:
            rec = live.get(sid)
            if rec is None or metric not in rec["m"]:
                rec = self._latest_stored(sid, metric, now) if derived else None
            if rec is None or metric not in rec["m"]:
                continue
            if first is None:
                first = (Reading(rec["m"][metric], rec["ts"]), sid)
            if (now - rec["ts"]) <= stale_s:
                fresh.append((rec["m"][metric], rec["ts"], sid))
        if fresh and worst:
            v, _, sid = worst_value(metric, fresh)
            return (Reading(v, min(t for _, t, _ in fresh)),
                    f"worst of {len(fresh)}/{len(sids)} ({sid})", False)
        if fresh:
            avg = sum(v for v, _, _ in fresh) / len(fresh)
            return Reading(avg, min(t for _, t, _ in fresh)), f"mean of {len(fresh)}/{len(sids)}", False
        if first:
            return first[0], first[1], False
        return None, None, False

    # ── tick ────────────────────────────────────────────────────────────────────
    def attach_registry_reloader(self, reloader):
        """Watch control.yaml for changes so an actuator RELOCATE (its area edited in control.yaml) takes
        effect on live control without a restart — the controller is the 6th area-stamper (its self-report
        _publish_state stamps area from self.registry), the sibling of the ingest bridges' devices.yaml
        reload. Only self.registry (area + the indicator loop) is swapped; the issuer/drivers/transports
        are unchanged, so a relocate flows through but adding/removing a device still needs a restart."""
        self._registry_reloader = reloader
        return self

    def _refresh_registry(self):
        if self._registry_reloader is not None:
            self.registry = self._registry_reloader.current()

    def tick(self, now: float | None = None, dry_run: bool = False):
        self._refresh_registry()               # pick up a live control.yaml edit (actuator relocate)
        now = now if now is not None else time.time()
        if self._started is None:
            self._started = now
        conn = self._conn()
        try:
            tod = house_tod(now, store.get_setting(conn, "timezone"))   # house wall-clock, NOT the box's (UTC)
            scene = store.get_scene(conn, DEFAULT_SCENE)        # whole-house Home/Away/Sleep
            pols = store.all_policies(conn)
            if not dry_run:                                     # the study writes overrides BEFORE devices tick
                self._study.tick(conn, now, lambda cfg: self._study_readings(pols, now, cfg))
            # devices that set a ventilation FLOOR (the dehumidifier) tick before the device they floor (the
            # ERV), so the ERV sees this tick's demand rather than the last one
            for device_id, pol in sorted(pols.items(), key=lambda kv: not (kv[1] or {}).get("ventilation")):
                if not pol.get("enabled", True):
                    self._tick_manual(conn, device_id, now, dry_run)    # Manual: remember it, restore after power loss
                    continue
                self._tick_device(conn, device_id, pol, now, tod, scene, dry_run)
            self._apply_night_mode(conn, tod, dry_run)          # LED night mode (all indicator devices)
            self._apply_follow(conn, now, dry_run)              # switches that follow another device (blower)
            self._apply_law_thermostats(conn, now, dry_run)     # thermostats enrolled `law`: the band's setpoints
            if not dry_run:
                self._apply_study_zero_fan(conn, now)           # the study's fan-only zero windows (blower)
            if not dry_run and self._law.due(now):              # the unified law decides (devices enrolled `law`
                                                                # act on it next tick; the rest are compared)
                try:
                    house, current = self._law_context(conn, pols, now)
                    self._law.run(conn, now, self.registry, house, current, self._study.arm)
                except Exception:
                    log.exception("law context failed")
        finally:
            conn.close()

    def _apply_night_mode(self, conn, tod, dry_run):
        """Edge-triggered LED night mode: at dusk (entering the window) set every indicator-capable device's
        LED OFF; at dawn (leaving) set it ON. Between edges it does nothing, so manual LED toggles are free
        during the day. Disabled -> never touches LEDs. Reuses the schedule in_window helper."""
        nm = store.get_setting(conn, "night_mode") or {}
        if not nm.get("enabled"):
            self._night_active = False
            return
        try:
            night = in_window(tod, nm.get("window") or "22:00-07:00")
        except Exception:
            return                                              # malformed window -> ignore
        if night == self._night_active:
            return                                              # no dusk/dawn edge
        self._night_active = night
        want_on = not night
        for device_id, ctl in self.registry.items():
            if "indicator" not in (getattr(ctl, "traits_cfg", {}) or {}):
                continue
            if dry_run:
                continue
            r = self.issuer.issue(device_id=device_id, trait="indicator", action="set", args={"on": want_on})
            store.append_log(conn, device_id, want_on, "night",
                             f"night-mode -> LED {'on' if want_on else 'off'}", True, r.status)
            log.info("night-mode: %s LED -> %s (%s)", device_id, "on" if want_on else "off", r.status)

    def _apply_follow(self, conn, now, dry_run):
        """Follow coupling (server/control/follow.py): each switchable with `follow: {device}` turns on while
        that device runs. Leader = its telemetry `running` (the Aprilaire: the DH call); follower = the metric
        its switchable `now_metric` names (the Venstar blower: fan_on_setting). Edge-triggered; persisted."""
        for fid, ctl in self.registry.items():
            sc = (getattr(ctl, "traits_cfg", {}) or {}).get("switchable") or {}
            leader = (sc.get("follow") or {}).get("device")
            if not leader:
                continue
            with self._lock:
                tel = dict(self.telemetry.get(leader) or {})
                rec = self.readings.get(fid)
            leader_on = (bool(tel["running"]) if tel.get("running") is not None
                         and now - tel.get("ts", 0) <= follow.FRESH_S else None)
            m = sc.get("now_metric")
            follower_on = (bool(rec["m"][m]) if rec and m and m in rec["m"]
                           and now - rec["ts"] <= follow.FRESH_S else None)
            key = f"follow:{fid}"
            cmd, new_state, why = follow.decide(leader_on, follower_on, store.get_setting(conn, key), now)
            if cmd is None:
                if new_state != store.get_setting(conn, key, follow.initial()):
                    store.set_setting(conn, key, new_state)
                    store.append_log(conn, fid, bool(follower_on), "coupling", f"{leader}: {why}", False, "noop")
                continue
            if dry_run:
                continue
            r = self.issuer.issue(device_id=fid, trait="switchable", action="set", args={"on": cmd})
            if r.status == "ok":
                store.set_setting(conn, key, new_state)
            store.append_log(conn, fid, cmd, "coupling", f"{leader}: {why}", True, r.status)
            log.info("follow: %s -> %s (%s) %s", fid, "ON" if cmd else "OFF", why, r.status)

    # ── device coupling: a dehumidifier in series with an ERV (Hugh, 2026-10-04) ───────────────────────────
    def _track_ventilation_demand(self, device_id, pol, was_running, wants_running, now):
        """Record the floor this device puts on its ventilation partner: `during_level` while it runs (or is
        about to), then `after_level` for `after_min` once it stops (coil dry-out). The floor itself is the
        memory: a 'during' floor still present when the device no longer wants to run IS the stop edge.
        (In-memory: a controller restart mid-dry-out drops the rest of that window — the coil still dries.)"""
        v = pol.get("ventilation") or {}
        partner = v.get("device")
        floors = self.__dict__.setdefault("_vent_floor", {})
        if not partner:
            # coupling removed (or re-pointed) mid-run: drop the floor this device left behind — an open
            # 'during' floor has no expiry and nothing else would ever clear it
            for k in [k for k, f in floors.items() if f[2] == device_id]:
                floors.pop(k)
            return
        if wants_running:
            floors[partner] = (int(v.get("during_level", 2)), None, device_id)
        elif partner in floors and floors[partner][1] is None:
            floors[partner] = (int(v.get("after_level", 3)), now + float(v.get("after_min", 15)) * 60,
                               device_id)

    def _ventilation_floor(self, device_id, now):
        f = (self.__dict__.get("_vent_floor") or {}).get(device_id)
        if not f:
            return None
        level, until, source = f
        if until is not None and now >= until:
            self._vent_floor.pop(device_id, None)
            return None
        return level, until, source

    def _apply_ventilation_floor(self, conn, device_id, res, dev_state, override, now, lm):
        """Raise a level-mode device (the ERV) to its partner's floor. A floor never lowers it, and an explicit
        operator OFF override still wins (the partner's interlock then holds the dehumidifier off)."""
        f = self._ventilation_floor(device_id, now)
        if f is None:
            return res
        if override is not None and override.active(now) and override.action == "off":
            return res
        level, until, source = f
        want = max(int(res.level or 0) if res.running else 0, level)
        if res.running and res.level is not None and res.level >= level:
            return res
        why = (f"{source} running -> at least level {level}" if until is None
               else f"{source} coil dry-out -> at least level {level} for {max(0, (until - now) / 60):.0f}m")
        return Resolution(True, dev_state.level != want or not dev_state.running, "rule",
                          f"{res.reason}; {why}", level=want)

    def _apply_outdoor_gate(self, pol, res, dev_state, now):
        g = pol.get("outdoor_gate") or {}
        sid = g.get("sensor")
        if not sid or not res.running or res.source == "override" or dev_state.running:
            return res                                   # gates STARTS only; a running call ends by hysteresis
        with self._lock:
            rec = self.readings.get(sid)
        if rec is None or (now - rec["ts"]) > float(pol.get("sensor_stale_min", 30)) * 60:
            return res                                   # fail open — see DEHUM_POLICY["outdoor_gate"]
        dp = dewpoint_c(rec["m"].get("temperature_c"), rec["m"].get("humidity_pct"))
        lim = float(g.get("min_dewpoint_c", 4.4))
        if dp is None or dp >= lim:
            return res
        return Resolution(False, dev_state.running, "rule",
                          f"{res.reason}; skipped: outdoor dew point {dp:.1f}°C < {lim:.1f}°C "
                          f"(dry outside — ventilation dries the house; E8 territory)")

    def _weather_reference(self):
        """Open-Meteo's latest (temperature_c, humidity_pct, epoch) from weather.db (ha-2 pulls it via the air-gap
        relay, ADR-0033), or None. Read-only; any failure means "no reference" and the boost uses the sensor alone."""
        path = os.environ.get("HA_WEATHER_DB", "instance/db/weather.db")
        try:
            c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
            try:
                rows = dict(((m, (v, ts)) for m, v, ts in c.execute(
                    "SELECT metric, value, ts FROM weather WHERE source='openmeteo' AND metric IN "
                    "('temperature_c','humidity_pct') AND ts >= strftime('%Y-%m-%dT%H:%M:%SZ','now','-6 hours') "
                    "ORDER BY ts")))
            finally:
                c.close()
            (t, ts_t), (h, ts_h) = rows["temperature_c"], rows["humidity_pct"]
            ts = calendar.timegm(time.strptime(min(ts_t, ts_h)[:19], "%Y-%m-%dT%H:%M:%S"))
            return float(t), float(h), ts
        except Exception:
            return None

    def _apply_dry_boost(self, device_id, pol, policy, sensor, res, dev_state, override, now, conn=None):
        """Raise a level-mode ventilator (the ERV) to `dry_boost.level` while outdoor air is drier than the
        house (server/control/dry_boost.py). Applies only to a running rule/default resolution: safety, an
        operator override, a scene or a schedule beat it. When a boost ends, the air-quality band level is
        re-applied directly — its deadband would otherwise "hold" the boosted level."""
        raw = pol.get("dry_boost") or {}
        if not raw.get("outdoor_sensor"):
            return res
        cfg = dry_boost.config(raw)
        states = self.__dict__.setdefault("_dry_boost", {})
        active, since = states.get(device_id, (False, None))
        if (override is not None and override.active(now)) or not res.running or res.source not in ("rule",
                                                                                                    "default"):
            if active:
                states[device_id] = (False, now)
            return res
        with self._lock:
            readings = dict(self.readings)
        cond, why = dry_boost.conditions(readings, cfg, now,
                                         self._weather_reference() if cfg.get("reference") == "openmeteo" else None)
        want, note = dry_boost.decide(cfg, cond, active, since, now, why)
        level = int(cfg["level"])
        if want and cfg.get("cost_check") and conn is not None:
            worth, why_c = self._boost_worth(conn, device_id, res.level or 0, level, active, now)
            if not worth:
                want, note = False, f"dry boost not worth it in band ({why_c}); {note}"
            elif why_c:
                note = f"{note}; worth it ({why_c})"
        if want != active:
            states[device_id] = (want, now)
        if want:
            if res.level is not None and res.level >= level:
                return Resolution(res.running, res.act, res.source, f"{res.reason}; {note}", level=res.level)
            return Resolution(True, (not dev_state.running) or dev_state.level != level, "rule",
                              f"{res.reason}; {note} -> level {level}", level=level)
        if active and policy.strategy == "threshold_ranged" and sensor is not None \
                and (now - sensor.ts) <= policy.sensor_stale_s:
            lvl = _level_for(sensor.value, policy.bands)
            return Resolution(True, (not dev_state.running) or dev_state.level != lvl, "rule",
                              f"sensor {sensor.value:.0f} -> speed {lvl}; {note}", level=lvl)
        return Resolution(res.running, res.act, res.source, f"{res.reason}; {note}", level=res.level)

    BOOST_WORTH_S = 300                     # the law's own cadence: the cost check is re-asked every 5 min

    def _boost_worth(self, conn, device_id, base, top, active, now):
        """(boost worth it, detail) — the unified law's in-band cost check (law/solve.py drying_worth) for the live
        dry boost: RH on the law's band sensor in band → the extra water at `top` over `base` must beat the fan +
        heat-loss cost. Above the band, unknown RH, or any failure → worth it (the boost runs as before).
        Re-asked every BOOST_WORTH_S, and whenever the boost state flips."""
        cache = self.__dict__.setdefault("_boost_worth_cache", {})
        hit = cache.get(device_id)
        if hit and now - hit[0] < self.BOOST_WORTH_S and hit[1] == active:
            return hit[2], hit[3]
        try:
            st = law_bands.get(conn, store)
            bd = st["bands"]
            house, _ = self._law_context(conn, store.all_policies(conn), now)
            if house.rh is None or house.rh > float(bd["rh"]["max"]):
                out = (True, "")
            else:
                prm = law_models.params(store.get_setting(conn, "law:params"))
                models = law_models.build(self.registry, prm, {"w_in": house.w_in, "w_out": house.w_out,
                                                               "t_in": house.t_in_c, "t_out": house.t_out_c})
                vent = next((m for m in models if m.device_id == device_id and m.function == "ventilate"), None)
                dehums = [m for m in models if m.function == "dehumidify"]
                top = min(top, len(vent.options) - 1) if vent else top
                od = {**(bd.get("outdoor_drying") or {}), "cost_check": True}
                worth, d = law_solve.drying_worth({**bd, "outdoor_drying": od}, st["cost"], prm, house, dehums,
                                                  vent, min(base, top), top, active)
                unit = "$" if st["cost"].get("basis") == "money" else "kWh"
                out = (worth, f"+{d['extra_gph']} g/h worth {d['value_h']:.3f} vs {d['cost_h']:.3f} {unit}/h"
                       if d else "")
        except Exception:
            log.exception("dry boost cost check failed; boosting as before")
            out = (True, "")
        cache[device_id] = (now, active, *out)
        return out

    def _apply_study_hold(self, device_id, policy, sensor, res, dev_state, override, now):
        """The dehumidifier study's rotation owns a ventilator's level (server/control/study_rotation.py): outside
        its arm E the ERV runs its air-quality band level, with the dry boost, wet trim and dew-point law held —
        they would confound the arms. Their state is dropped, and the band level is re-applied directly (the
        band deadband would otherwise "hold" a boosted level)."""
        for k in ("_dry_boost", "_wet_trim", "_dewpoint_law"):
            self.__dict__.get(k, {}).pop(device_id, None)
        note = f"study arm {self._study.arm}: dry boost/trim/law held"
        if (override is None or not override.active(now)) and res.running and res.source in ("rule", "default") \
                and policy.strategy == "threshold_ranged" and sensor is not None \
                and (now - sensor.ts) <= policy.sensor_stale_s:
            lvl = _level_for(sensor.value, policy.bands)
            return Resolution(True, (not dev_state.running) or dev_state.level != lvl, "rule",
                              f"sensor {sensor.value:.0f} -> speed {lvl}; {note}", level=lvl)
        return Resolution(res.running, res.act, res.source, f"{res.reason}; {note}", level=res.level)

    # ── the unified law driving enrolled devices (stage L4, docs/design/unified-control-law.md §6) ────────────
    def _apply_law(self, conn, device_id, policy, layer, res, dev_state, now, lm):
        """For a device enrolled `law`, the law's held answer replaces its own rule's (`res`, after the rule's
        refinements: dry boost, wet trim, dew-point law, outdoor gate). Above the law, unchanged: safety interlocks,
        overrides, scenes, schedules and the study (`layer` not rule/default, or the study holding the device).
        Below it, still applied by the caller: the airflow interlock and the coil dry-out ventilation floor.
        No fresh decision: hold for the first STALE_S after a start (the law decides 2 min in), then the device's own
        rule — a law fault can't strand a device. Compressor min on/off still gate the dehumidifiers."""
        try:
            mode = law_bands.enrolment(law_bands.get(conn, store), device_id)
        except Exception:
            log.exception("law enrolment unreadable -> %s on its own rule", device_id)
            return res
        if mode != "law":
            self._law.rule_said.pop(device_id, None)
            return res
        if layer not in ("rule", "default") or self._study.holds_ventilation(device_id):
            return res
        self._law.rule_said[device_id] = (0 if not res.running else res.level if res.level is not None else 1)
        hold = law_holds.active(conn, store, device_id, now)
        if hold is not None:                   # a person set it: the law yields until the hold ends
            return Resolution(dev_state.running, False, "law",
                              f"{law_holds.describe(hold, store.get_setting(conn, 'timezone'))}; own rule: {res.reason}",
                              level=dev_state.level if dev_state.running else None)
        ch = self._law.decision(device_id, now)
        if ch is None or ch.get("level") is None:
            if self._started is not None and now - self._started <= law_shadow.STALE_S:
                return Resolution(dev_state.running, False, "law", "law: no decision yet since start -> hold",
                                  level=dev_state.level if dev_state.running else None)
            return Resolution(res.running, res.act, res.source, f"{res.reason}; law decision stale -> own rule",
                              level=res.level)
        lvl = int(ch["level"])
        why = (f"law -> {ch.get('label') or lvl}"
               + (f" (held {round(ch['held_s'] / 60)}m more)" if ch.get("held_s") else "")
               + f"; own rule: {res.reason}")
        if lm is not None or policy.strategy == "threshold_ranged":
            if lm is not None and lm["labels"]:
                lvl = min(lvl, len(lm["labels"]))
            if lvl <= 0:
                return _gate(policy, now, dev_state, False, "law", why)
            return Resolution(True, (not dev_state.running) or dev_state.level != lvl, "law", why, level=lvl)
        return _gate(policy, now, dev_state, lvl > 0, "law", why)

    def _apply_law_thermostats(self, conn, now, dry_run):
        """A thermostat enrolled `law` is held at the temperature band: heat setpoint = band min, cool = band max.
        The law never changes its MODE (heat/cool/off stays the person's), and holds off while the thermostat's own
        schedule or away mode is on (they'd fight). A setpoint changed at the wall is set back on the next pass:
        A setpoint changed at the wall (Hugh 2026-11-26: "record into the PWA a manual set") is detected — the value
        moved and it wasn't our write — and becomes a manual hold (law/holds.py), shown in the PWA with "resume law";
        a set from the PWA places the same hold at the API. One write per channel per 10 min. The goals are the ones
        in force now (goal schedules). After a controller restart the first reading is the baseline: a wall change
        during the restart itself isn't seen."""
        try:
            st = law_bands.get(conn, store)
            bands, _ = law_bands.effective_now(conn, store, now, st)
        except Exception:
            return
        for did, ctl in self.registry.items():
            if getattr(ctl, "function", None) != "condition_temperature" or law_bands.enrolment(st, did) != "law":
                continue
            mem = self._law_thermo.setdefault(did, {})
            with self._lock:
                rec = self.readings.get(did)
            m = (rec or {}).get("m") or {}
            if rec is None or now - rec["ts"] > 900:
                note = "law: no fresh thermostat state -> hold"
            else:
                # wall changes are watched even while the law can't act, so it never overwrites one later
                note = self._thermostat_hold_note(conn, did, m, mem, now)
                if note is None and (m.get("schedule_on") or m.get("away")):
                    note = "law: the thermostat's own schedule/away is on -> hold"
                if note is None and self._law.decision(did, now) is None:
                    note = "law: no fresh decision -> thermostat left as it is"
            if note is not None:
                if mem.get("note") != note:
                    mem["note"] = note
                    store.append_log(conn, did, False, "law", note, False, "hold")
                continue
            mem.pop("note", None)
            sp = (getattr(ctl, "traits_cfg", {}) or {}).get("setpoint") or {}
            chans = (sp.get("channels") or {}) if isinstance(sp, dict) else {}
            unit_c = str(sp.get("unit", "degF")).lower() in ("degc", "c", "celsius")
            have_c = {"heat": m.get("heat_setpoint_c"), "cool": m.get("cool_setpoint_c")}
            have_f = {ch: (law_solve.c2f(float(v)) if v is not None else None) for ch, v in have_c.items()}
            # the rooms, not the thermostat's spot (law/thermo.py): its reading − the rooms' mean, smoothed
            ocfg = bands.get("thermostat_offset") or {}
            rooms = self._law_rooms_f(bands, now)
            if rooms is not None and m.get("temperature_c") is not None:
                mem["offset"] = law_thermo.smooth(mem.get("offset"), mem.get("offset_ts"),
                                                  law_solve.c2f(float(m["temperature_c"])) - rooms, now,
                                                  float(ocfg.get("tau_min", 30.0)))
                mem["offset_ts"] = now
            near = lambda v: round(v) if v is not None and abs(v - round(v)) < 0.15 else v   # °C → °F round trip
            want_f, off = law_thermo.setpoints(float(bands["temp_f"]["min"]), float(bands["temp_f"]["max"]),
                                               mem.get("offset"), ocfg, near(have_f["heat"]), near(have_f["cool"]))
            pub = {"heat": want_f["heat"], "cool": want_f["cool"], "offset_f": off,
                   "rooms_f": round(rooms, 1) if rooms is not None else None,
                   "stat_f": round(law_solve.c2f(float(m["temperature_c"])), 1) if m.get("temperature_c") is not None
                   else None, "set_heat": near(have_f["heat"]), "set_cool": near(have_f["cool"])}
            if pub != mem.get("pub") and not dry_run:   # the PWA's Comfort panel row (shadow.view "thermostats")
                mem["pub"] = pub
                store.set_setting(conn, law_thermo.KEY_PREFIX + did, {**pub, "ts": now})
            todo = [ch for ch in ("heat", "cool") if ch in chans and have_c[ch] is not None
                    and abs(law_solve.c2f(float(have_c[ch])) - want_f[ch]) >= 0.5
                    and now - mem.get(ch, 0.0) >= 600]
            if todo == ["heat", "cool"] and want_f["heat"] > law_solve.c2f(float(have_c["heat"])):
                todo = ["cool", "heat"]           # raising heat: move cool up first (the setpoint delta)
            for ch in todo:
                v = want_f[ch]
                val = round(law_solve.f2c(v), 1) if unit_c else v
                why = (f"law: {ch} setpoint {law_solve.c2f(float(have_c[ch])):.0f} -> {v:g} °F "
                       f"(heat to {float(bands['temp_f']['min']):g} / cool to {float(bands['temp_f']['max']):g} °F"
                       + (f"; the thermostat reads {abs(off):.1f} °F {'warmer' if off > 0 else 'cooler'} than "
                          f"the rooms" if abs(off) >= 0.05 else "") + ")")
                mem[ch] = now
                mem.setdefault("wrote", {})[ch] = v
                if dry_run:
                    store.append_log(conn, did, True, "law", why, False, "dry-run")
                    continue
                r = self.issuer.issue(device_id=did, trait="setpoint", action="set", args={"channel": ch, "value": val})
                store.append_log(conn, did, True, "law", why, True, r.status)
                log.info("%s: %s (%s)", did, why, r.status)

    def _law_rooms_f(self, bands, now) -> float | None:
        """The rooms' mean (°F) the band is held on — the law's `temp_sensors`, fresh (≤ 15 min) ones only."""
        with self._lock:
            rd = dict(self.readings)
        ts = [rd[s]["m"]["temperature_c"] for s in bands.get("temp_sensors") or []
              if rd.get(s) and now - rd[s]["ts"] <= 900 and "temperature_c" in rd[s]["m"]]
        return law_solve.c2f(sum(ts) / len(ts)) if ts else None

    def _thermostat_hold_note(self, conn, did, m, mem, now) -> str | None:
        """Wall-change detection + the hold it records; returns the hold's note (None = no hold, the law acts)."""
        seen = mem.get("seen") or {}
        wrote = mem.get("wrote") or {}
        obs = {ch: law_solve.c2f(float(m[k])) for ch, k in (("heat", "heat_setpoint_c"), ("cool", "cool_setpoint_c"))
               if m.get(k) is not None}
        moved = {ch: round(v, 1) for ch, v in obs.items() if ch in seen and abs(v - seen[ch]) >= 0.5
                 and not (ch in wrote and abs(v - wrote[ch]) < 0.5)}
        mem["seen"] = obs
        hold = law_holds.active(conn, store, did, now)
        if moved and hold is None:
            hold = law_holds.place(conn, store, did, "wall", now, moved)
            what = ", ".join(f"{ch} {v:g} °F" for ch, v in moved.items())
            store.append_log(conn, did, True, "law", f"law: set at the thermostat ({what}) -> "
                             f"{law_holds.describe(hold, store.get_setting(conn, 'timezone'))}", False, "hold")
            mem["note"] = None
        if hold is None:
            return None
        return f"law: {law_holds.describe(hold, store.get_setting(conn, 'timezone'))}"

    # ── Manual devices: remember the setting, restore it after a power loss (server/control/manual_restore.py) ──
    def _manual_observe(self, device_id, now):
        """(observed {running, level, mode} or None, here). None + here = nothing restorable (unknown kind)."""
        drv = self.drivers.get(device_id)
        if drv is not None:
            if self._mode_cfg(device_id) is None:
                return None, True
            try:
                st = drv.status()
                self._last_status[device_id] = st
            except Exception:
                return None, False
            return {"running": bool(st.get("running")), "level": None,
                    "mode": int(st["mode"]) if st.get("mode") is not None else None}, True
        with self._lock:
            tel = dict(self.telemetry.get(device_id) or {})
            av = self._avail.get(device_id)
        if not tel or now - tel.get("ts", 0) > manual_restore.AWAY_S or (av is not None and av[0] is False):
            return None, False
        lm = self._level_modes(device_id)
        if lm is not None:
            if tel.get("fan_mode") in lm["external"]:
                return None, False             # its own start-up (power-on) / OVR: away until it ends
            return {"running": bool(tel.get("running")), "level": tel.get("fan") if tel.get("running") else None,
                    "mode": None}, True
        if tel.get("lease_left_s") is not None or tel.get("running") is None:
            return None, True                  # a leased call (the Aprilaire): Manual means no call; nothing to restore
        return {"running": bool(tel["running"]), "level": tel.get("fan"), "mode": None}, True

    def _manual_restore_cmd(self, device_id, mem) -> str:
        on = bool(mem.get("running"))
        if self.drivers.get(device_id) is not None:            # the Midea: power, then its mode
            r = self.issuer.issue(device_id=device_id, trait="switchable", action="set", args={"on": on})
            if on and mem.get("mode") is not None and r.status == "ok":
                r = self.issuer.issue(device_id=device_id, trait="mode", action="set", args={"mode": int(mem["mode"])})
            return r.status
        lm = self._level_modes(device_id)
        if lm is not None:
            lvl = int(mem.get("level") or 1)
            target = lm["labels"][max(1, min(len(lm["labels"]), lvl)) - 1] if on else lm["off_label"]
            if target is None:
                return "rejected"
            return self.issuer.issue(device_id=device_id, trait="mode", action="set", args={"mode": target}).status
        r = self.issuer.issue(device_id=device_id, trait="switchable", action="set", args={"on": on})
        if on and mem.get("level") is not None and r.status == "ok":
            r = self.issuer.issue(device_id=device_id, trait="ranged", action="set", args={"level": int(mem["level"])})
        return r.status

    def _tick_manual(self, conn, device_id, now, dry_run):
        obs, here = self._manual_observe(device_id, now)
        # a controller start counts as a return: the power cut may have taken ha-2 too
        pr = self._presence.setdefault(device_id, {"online": True, "returned": now, "tries": 0, "last_try": 0.0})
        if not here:
            if pr["online"]:
                store.append_log(conn, device_id, False, "manual", "manual: device away (offline / starting up)",
                                 False, "away")
            pr["online"] = False
            return
        if not pr["online"]:
            pr.update(online=True, returned=now, tries=0, last_try=0.0)
        k = manual_restore.key(device_id)
        mem = store.get_setting(conn, k)
        act, why = manual_restore.decide(mem, obs, pr["returned"], pr["tries"], pr["last_try"], now)
        if act == "remember":
            store.set_setting(conn, k, {**obs, "ts": now})
        elif act == "done":
            if pr["tries"]:
                store.append_log(conn, device_id, bool(obs["running"]), "manual",
                                 f"manual: restored ({manual_restore.describe(obs)})", False, "ok")
            pr["returned"] = None
        elif act == "give_up":
            store.append_log(conn, device_id, bool(obs["running"]), "manual", f"manual: {why}", False, "gave-up")
            store.set_setting(conn, k, {**obs, "ts": now})
            pr["returned"] = None
        elif act == "restore":
            pr["tries"] += 1
            pr["last_try"] = now
            status = "dry-run" if dry_run else self._manual_restore_cmd(device_id, mem)
            store.append_log(conn, device_id, bool(mem.get("running")), "manual", f"manual: {why}", True, status)
            log.info("%s manual: %s (%s)", device_id, why, status)

    def _law_context(self, conn, pols: dict, now: float):
        """(House, {device_id: level now}) for the unified law's shadow. Readings older than 15 min don't count;
        outdoor air comes from the ERV's dry-boost sensors with the Open-Meteo cross-check (WETTER on doubt)."""
        st = law_bands.get(conn, store)
        bd = st["bands"]
        with self._lock:
            rd, tel = dict(self.readings), dict(self.telemetry)
        fresh = lambda sid: rd.get(sid) if rd.get(sid) is not None and now - rd[sid]["ts"] <= 900 else None
        temps = [r["m"]["temperature_c"] for r in map(fresh, bd["temp_sensors"]) if r and "temperature_c" in r["m"]]
        rr = fresh(bd["rh_sensor"])
        t_rh, rh = ((rr["m"].get("temperature_c"), rr["m"].get("humidity_pct")) if rr else (None, None))
        by_fn = {fn: [d for d, c in self.registry.items() if getattr(c, "function", None) == fn]
                 for fn in ("ventilate", "dehumidify", "purify_air", "condition_temperature")}
        w_out = t_out = aq = None
        for erv in by_fn["ventilate"]:
            pol = pols.get(erv) or {}
            raw = pol.get("dry_boost") or {}
            if raw.get("outdoor_sensor"):
                dcfg = dry_boost.config(raw)
                cond, _ = dry_boost.conditions(rd, dcfg, now, self._weather_reference()
                                               if dcfg.get("reference") == "openmeteo" else None)
                if cond is not None and cond.t_out is not None:
                    t_out = cond.t_out
                    w_out = law_solve.ah_dp(cond.dp_out, t_out)
            if pol and aq is None:
                p = Policy.from_dict(pol)
                r, _, _ = self._pick_source(pol, p.sensor_stale_s, now)
                if r is not None and now - r.ts <= p.sensor_stale_s:
                    aq = r.value
        t_in = sum(temps) / len(temps) if temps else None
        heating = cooling = False
        for th in by_fn["condition_temperature"]:
            m = (fresh(th) or {}).get("m", {})
            mode = m.get("hvac_mode")
            if t_in is not None and t_out is not None and mode is not None:
                heating = heating or (int(mode) in (1, 3) and t_out < t_in - 3)
                cooling = cooling or (int(mode) in (2, 3) and t_out > t_in)
        aq_by = {}
        for pur in by_fn["purify_air"]:                     # each purifier's own room (its card's sensor picker)
            pol = pols.get(pur) or {}
            if pol:
                p = Policy.from_dict(pol)
                r, _, _ = self._pick_source(pol, p.sensor_stale_s, now)
                if r is not None and now - r.ts <= p.sensor_stale_s:
                    aq_by[pur] = r.value
        house = law_solve.House(t_in, rh, t_rh, w_out, t_out, aq, heating, cooling, aq_by)
        current = {}
        for d in by_fn["dehumidify"]:
            # the unit's own state first (the Midea's mode, the Aprilaire's call pin); else the last decision that
            # actually saw the device (a restart's "no telemetry yet" rows say nothing about it)
            mst, t = self._last_status.get(d), tel.get(d) or {}
            mcfg = self._mode_cfg(d)
            if mst is not None and mcfg and mst.get("mode") is not None:
                current[d] = int(int(mst["mode"]) == mcfg["run_val"] and mst.get("running") is not False)
            elif t.get("running") is not None:
                current[d] = int(bool(t["running"]))
            else:
                r = conn.execute("SELECT desired FROM control_log WHERE device_id=? AND status != 'no-status' "
                                 "ORDER BY rowid DESC LIMIT 1", (d,)).fetchone()
                current[d] = int(bool(r[0])) if r else None
        for d in by_fn["ventilate"] + by_fn["purify_air"]:
            t = tel.get(d) or {}
            current[d] = (int(t["fan"]) if t.get("running") and t.get("fan") is not None
                          else 0 if t.get("running") is False else None)
        return house, current

    def _apply_study_zero_fan(self, conn, now):
        """The study's fan-only zero window (study_rotation.zero_decide): blower fan ON in the unscored start of the
        non-Aprilaire arms, back to Auto after. Runs after the follow coupling, so a follow OFF at the end of an
        Aprilaire block has already happened (the window starts 5 min in). Paused/disabled: want=False → Auto."""
        fid = self._study.cfg.get("blower")
        key = "study:zero_fan"
        st = store.get_setting(conn, key) or {}
        want = self._study.wants_zero_fan(now)
        if not fid or (not want and not st.get("on")):
            return
        sc = (getattr(self.registry.get(fid), "traits_cfg", {}) or {}).get("switchable") or {}
        m = sc.get("now_metric")
        with self._lock:
            rec = self.readings.get(fid)
        fan_on = (bool(rec["m"][m]) if rec and m and m in rec["m"] and now - rec["ts"] <= follow.FRESH_S else None)
        blk = self._study.block or {}
        cmd, new, why = study_rotation.zero_decide(want, blk.get("id"), fan_on, st, now)
        if cmd is None:
            if new != st:
                store.set_setting(conn, key, new)
            return
        r = self.issuer.issue(device_id=fid, trait="switchable", action="set", args={"on": cmd})
        if r.status == "ok":
            store.set_setting(conn, key, new)
        store.append_log(conn, fid, cmd, "study", f"block {blk.get('id')} ({blk.get('arm')}): {why}", True, r.status)
        log.info("study zero fan: %s -> %s (%s) %s", fid, "ON" if cmd else "Auto", why, r.status)

    def _study_readings(self, pols: dict, now: float, cfg: dict) -> dict:
        """What the study rotation needs each tick: living-room RH and dew point, the ERV arm's eligibility
        (indoor − outdoor dew point, the dry boost's sensors; outdoor = the WETTER of the sensor and Open-Meteo, no
        wet-bias swap, so E needs both to say drier), and whether the Midea's bucket is full."""
        with self._lock:
            rd = dict(self.readings)
        out = {"rh": None, "dp_in": None, "dp_out": None, "t_out": None, "dp_gap": None, "e_ok": False,
               "bucket_full": False}
        rec = rd.get(cfg["rh_sensor"])
        if rec is not None and now - rec["ts"] <= 600:
            t, h = rec["m"].get("temperature_c"), rec["m"].get("humidity_pct")
            out["rh"] = h
            if t is not None and h is not None:
                out["dp_in"] = dewpoint_c(t, h)
        erv_pol = pols.get(cfg["devices"].get("erv")) or {}
        raw = erv_pol.get("dry_boost") or {}
        if raw.get("outdoor_sensor"):
            dcfg = dry_boost.config(raw)
            cond, _ = dry_boost.conditions(rd, dcfg, now, self._weather_reference()
                                           if dcfg.get("reference") == "openmeteo" else None, doubt="both")
            if cond is not None:
                out["dp_out"], out["t_out"] = cond.dp_out, cond.t_out
                out["dp_gap"] = cond.delta
                out["e_ok"] = cond.delta >= float(cfg["e_min_gap_c"])
        mst = self._last_status.get(cfg["devices"].get("midea")) or {}
        out["bucket_full"] = bool(mst.get("tank_full"))
        return out

    def _apply_wet_trim(self, device_id, pol, policy, sensor, res, dev_state, override, now):
        """Lower a level-mode ventilator (the ERV) one level per `wet_trim.step_c` of outdoor-over-indoor dew point,
        down to off (server/control/wet_trim.py). Applies only to a running threshold_ranged rule resolution with a
        fresh sensor: safety, an operator override, a scene or a schedule beat it. The trim starts from the
        air-quality BAND level, never the device's level: the band-edge hold compares against the device, so a
        trimmed device would otherwise be held at its trimmed level and trimmed again."""
        cfg = wet_trim.config(pol.get("wet_trim"), pol.get("dry_boost"))
        states = self.__dict__.setdefault("_wet_trim", {})
        cur, since, base = states.get(device_id, (0, None, None))
        if not wet_trim.enabled(cfg):
            states.pop(device_id, None)
            return res
        if ((override is not None and override.active(now)) or not res.running or res.source != "rule"
                or policy.strategy != "threshold_ranged" or sensor is None
                or (now - sensor.ts) > policy.sensor_stale_s):
            if cur:
                states[device_id] = (0, now, None)
            return res
        # the band level, with the rule's own band-edge hold applied against the remembered base
        lvl = _level_for(sensor.value, policy.bands)
        db = policy.deadband
        if cur and base is not None and base != lvl and db > 0 and base in (
                _level_for(sensor.value - db, policy.bands), _level_for(sensor.value + db, policy.bands)):
            lvl = base
        elif not cur and res.level is not None:
            lvl = res.level
        with self._lock:
            readings = dict(self.readings)
        cond, why = dry_boost.conditions(readings, cfg, now,
                                         self._weather_reference() if cfg.get("reference") == "openmeteo" else None,
                                         doubt="drier")
        want, note = wet_trim.decide(cfg, cond, sensor.value, cur, since, now, why)
        states[device_id] = (want, now if want != cur else since, lvl)
        if not want and not cur:
            return Resolution(res.running, res.act, res.source, f"{res.reason}; {note}", level=res.level)
        target = max(0, lvl - want)
        if target == 0:
            return Resolution(False, dev_state.running, "rule", f"sensor {sensor.value:.0f} -> speed {lvl}; "
                              f"{note} -> off")
        return Resolution(True, (not dev_state.running) or dev_state.level != target, "rule",
                          f"sensor {sensor.value:.0f} -> speed {lvl}; {note}"
                          + (f" -> level {target}" if want else ""), level=target)

    def _dehumidifiers_want(self, conn, now, scene):
        """The "dehumidifiers" RH floor of the dew-point law: True while RH is above at least one RUNNING
        dehumidifier automation's shut-off point (off_below), each read on that unit's own sensor; False when
        below all of them; None when no dehumidifier automation is running. A dehumidifier = a control.yaml device
        with `function: dehumidify` (server/control/functions.py); running = policy enabled, no active override
        (a parked unit isn't drying), a hysteresis policy and a fresh sensor."""
        found = False
        for did, ctl in self.registry.items():
            if getattr(ctl, "function", None) != "dehumidify":
                continue
            pol = store.get_policy(conn, did) or {}
            if not pol.get("enabled", True) or store.get_override(conn, did, now):
                continue
            policy = Policy.from_dict(apply_scene(pol, scene)[0])
            if policy.strategy != "hysteresis":
                continue
            sensor, _, _ = self._pick_source(pol, policy.sensor_stale_s, now)
            if sensor is None or now - sensor.ts > policy.sensor_stale_s:
                continue
            found = True
            if sensor.value > policy.off_below:
                return True
        return False if found else None

    def _apply_dewpoint_law(self, conn, device_id, pol, policy, sensor, res, dev_state, override, now, scene, lm):
        """Move a level-mode ventilator (the ERV) one level per `step_c` of indoor/outdoor dew-point gap, up and
        down, against the cold and air-quality forces (server/control/dewpoint_law.py). Applies only to a running
        threshold_ranged rule resolution with a fresh sensor: safety, an operator override, a scene or a schedule
        beat it. The change is from the air-quality BAND level, with the band-edge hold applied against a
        remembered base — never the device's level, which would compound the change every tick."""
        cfg = dewpoint_law.config(pol.get("dewpoint_law"), pol.get("dry_boost"))
        states = self.__dict__.setdefault("_dewpoint_law", {})
        cur, since, base = states.get(device_id, (0, None, None))
        if ((override is not None and override.active(now)) or not res.running or res.source != "rule"
                or policy.strategy != "threshold_ranged" or sensor is None
                or (now - sensor.ts) > policy.sensor_stale_s):
            if cur:
                states[device_id] = (0, now, None)
            return res
        lvl = _level_for(sensor.value, policy.bands)
        db = policy.deadband
        if cur and base is not None and base != lvl and db > 0 and base in (
                _level_for(sensor.value - db, policy.bands), _level_for(sensor.value + db, policy.bands)):
            lvl = base
        elif not cur and res.level is not None:
            lvl = res.level
        with self._lock:
            readings = dict(self.readings)
        ref = self._weather_reference() if cfg.get("reference") == "openmeteo" else None
        wet, why = dry_boost.conditions(readings, cfg, now, ref, doubt="wetter")
        dry, _ = dry_boost.conditions(readings, cfg, now, ref, doubt="drier")
        x, t_src = None, ""
        if wet is not None and dry is not None:
            t_out, t_src = (dewpoint_law.outdoor_temperature(wet.t_out, ref, cfg, now) if wet.t_out is not None
                            else (None, ""))
            x = dewpoint_law.Inputs(gap_boost=wet.delta, gap_trim=dry.delta, t_out=t_out, aq=sensor.value,
                                    rh_in=wet.rh_in, t_room_min=wet.t_min,
                                    dehum_ok=(self._dehumidifiers_want(conn, now, scene)
                                              if cfg.get("trim_rh_floor") == "dehumidifiers" else None))
        want, note, _ = dewpoint_law.decide(cfg, x, cur, since, now, why)
        if wet is not None and wet.out_src != "sensor":
            note += f"; outdoor dp from {wet.out_src}"
        if t_src and t_src != "sensor":
            note += f"; outdoor temp from {t_src}"
        states[device_id] = (want, now if want != cur else since, lvl)
        top = len(lm["labels"]) if lm.get("labels") else lvl + max(0, want)
        target = max(0, min(top, lvl + want))
        head = f"sensor {sensor.value:.0f} -> speed {lvl}; {note}"
        if not want and not cur:
            return Resolution(res.running, res.act, res.source, f"{res.reason}; {note}", level=res.level)
        if target == 0:
            return Resolution(False, dev_state.running, "rule", f"{head} -> off")
        return Resolution(True, (not dev_state.running) or dev_state.level != target, "rule",
                          head + (f" -> level {target}" if want else ""), level=target)

    def _apply_airflow_interlock(self, conn, device_id, pol, res, dev_state, now):
        """A dehumidifier in series with an ERV must not run on stagnant air. Allowed while the ERV is moving
        air, or when the ERV's own automation will be raised by the floor. Blocked when the ERV is in an
        operator OFF override or its automation is disabled AND it isn't moving."""
        partner = (pol.get("ventilation") or {}).get("device")
        if not partner or not res.running:
            return res
        with self._lock:
            tel = dict(self.telemetry.get(partner) or {})
        lm = self._level_modes(partner)
        moving = bool(tel.get("running")) and (tel.get("fan") is not None or
                                                (lm is not None and tel.get("fan_mode") in lm["external"]))
        ppol = store.get_policy(conn, partner) or {}
        ov = store.get_override(conn, partner, now)
        can_raise = ppol.get("enabled", True) and not (ov and ov[0] == "off")
        if moving or can_raise:
            return res
        return Resolution(False, dev_state.running, "safety",
                          f"{res.reason}; held: {partner} not moving air (off/intermittent, automation can't raise it)")

    def _level_modes(self, device_id):
        """A device whose `mode` trait carries an ordered `levels` list (the ERV: [low, med, high, turbo])
        is driven by threshold_ranged through its MODE: band level N -> levels[N-1], off -> `off_mode`.
        Returns {labels, vals, off_label, off_val, external} or None."""
        ctl = self.registry.get(device_id)
        mcfg = (getattr(ctl, "traits_cfg", {}) or {}).get("mode") if ctl else None
        if not mcfg or not mcfg.get("levels"):
            return None
        values = mcfg.get("values") or {}
        labels = [str(x) for x in mcfg["levels"] if str(x) in values]
        off_label = str(mcfg.get("off_mode", "off"))
        return {"labels": labels, "vals": [int(values[x]) for x in labels],
                "off_label": off_label if off_label in values else None,
                "off_val": int(values[off_label]) if off_label in values else None,
                "external": {int(k) for k in (mcfg.get("external") or {})}}

    def _mode_cfg(self, device_id):
        """If this device declares a `mode` enum trait wired for graceful on/off (run_mode + idle_mode
        naming labels in its `values` map), return the resolved mapping; else None. Lets the controller
        drive the compressor down GRACEFULLY — switch to Set mode — instead of a hard power cut on 'off'
        (Midea dehumidifier, verified live 2026-07-18)."""
        ctl = self.registry.get(device_id)
        mcfg = (getattr(ctl, "traits_cfg", {}) or {}).get("mode") if ctl else None
        if not mcfg:
            return None
        values = mcfg.get("values") or {}
        run_mode, idle_mode = mcfg.get("run_mode"), mcfg.get("idle_mode")
        if run_mode not in values or idle_mode not in values:
            return None                                # mode trait present but not wired for on/off
        return {"run_mode": run_mode, "idle_mode": idle_mode,
                "run_val": int(values[run_mode]), "idle_val": int(values[idle_mode])}

    def _park_value(self, device_id):
        """The setpoint that makes this device INERT while a manual override parks it, or None if the
        device doesn't opt in. Declared on the `setpoint` trait as `park: max | min | <number>`.

        Which end is inert depends on what the device does: a dehumidifier idles when its target RH is
        at the TOP of the range (nothing to remove), a humidifier or heater when it's at the BOTTOM. So
        the direction is config, not code — see instance/control.yaml. Without this, a graceful 'off'
        only switches the appliance to its idle MODE, where it keeps self-regulating to whatever target
        it was left at: the Midea sat at target 35% and went right on running (found live 2026-08-02)."""
        ctl = self.registry.get(device_id)
        cfg = (getattr(ctl, "traits_cfg", {}) or {}).get("setpoint") if ctl else None
        if not cfg:
            return None
        park = cfg.get("park")
        if park is None:
            return None                                # setpoint device that has not opted in
        lo, hi = cfg.get("min"), cfg.get("max")
        if park == "max":
            return None if hi is None else float(hi)
        if park == "min":
            return None if lo is None else float(lo)
        try:
            v = float(park)
        except (TypeError, ValueError):
            log.warning("%s: bad setpoint park %r (want max|min|<number>)", device_id, park)
            return None
        if lo is not None:
            v = max(v, float(lo))
        if hi is not None:
            v = min(v, float(hi))
        return v

    def _apply_setpoint_park(self, conn, device_id, res, st, now, dry_run):
        """Park/restore the setpoint around any off (rule, law or manual override) — the other half of a graceful 'off'.

        Evaluated EVERY tick from the resolved state rather than only on transitions, so it is idempotent
        and self-heals: a controller restart mid-pause, or a park command that failed to land, is fixed on
        the next tick instead of leaving the device parked forever. The pre-park setpoint lives in
        control.db (store.get_park), so restore survives a restart and rides the standby snapshot."""
        target = self._park_value(device_id)
        if target is None:
            return                                     # device hasn't opted into parking
        saved = store.get_park(conn, device_id)
        # Parked whenever it isn't running — the law's or a rule's off too, not just a manual pause (Hugh 2026-12-01:
        # "truly get it out of the way"). 12-01 evening the law held the Midea off at 46–47 % while, in Set mode at
        # its old 35 % target, it ran itself on its own sensor (~10 points low) — fan cycling, a 3-min compressor run.
        want_park = not res.running
        cur = st.get("target")
        # No setpoint in this status sample -> we cannot tell whether the park already landed, so we
        # cannot act without re-commanding blindly. Observed live: the Midea intermittently omits
        # `target`, and re-issuing on every such tick produced a stream of
        # "setpoint None -> 85.0 (park) status=mismatch" and pointless repeat commands to the appliance.
        # Wait for a sample we can actually compare against; the next tick is 45s away and the park/
        # restore is idempotent, so nothing is lost by skipping.
        if cur is None:
            return
        if want_park:
            if saved is None:
                if float(cur) == target:
                    return                             # already at the park value; nothing to remember
                if not dry_run:
                    store.set_park(conn, device_id, float(cur), now)
                saved = float(cur)
            desired = target
        else:
            if saved is None:
                return                                 # not parked, nothing to restore
            desired = float(saved)
        if float(cur) == desired:
            if not want_park and not dry_run:
                store.clear_park(conn, device_id)      # restore already true — drop the row
            return
        if dry_run:
            log.info("%s: setpoint park %s -> %s (dry-run)", device_id, cur, desired)
            return
        r = self.issuer.issue(device_id=device_id, trait="setpoint", action="set",
                              args={"value": desired})
        log.info("%s: setpoint %s -> %s (%s) status=%s", device_id, cur, desired,
                 "park" if want_park else "restore", r.status)
        if r.status == "ok" and not want_park:
            store.clear_park(conn, device_id)          # only forget the original once it is back on

    def _tick_device(self, conn, device_id, pol, now, tod, scene, dry_run):
        drv = self.drivers.get(device_id)
        if drv is not None:
            try:
                st = drv.status()                              # live interlocks + state (local driver)
                self._last_status[device_id] = st
            except GarbledStatus as e:                         # it answered, with garbage: skip this tick.
                # Not UNREACHABLE, and no control_log row: the PWA's "running" is the newest row's desired,
                # so a desired=False row would flash the card OFF. The next tick is 45s away.
                log.warning("%s %s -> skip tick", device_id, e)
                return
            except Exception as e:                             # unreachable -> fail safe, don't act
                log.warning("%s status failed: %s", device_id, e)
                self._emit(device_id, "midea-lan", ev.UNREACHABLE, str(e))
                store.append_log(conn, device_id, False, "safety", f"unreachable: {e}", False, "no-status")
                return
            transport = "midea-lan"
        else:
            # driverless MQTT device (e.g. Levoit purifier): state comes from bridged telemetry
            with self._lock:
                tel = dict(self.telemetry.get(device_id) or {})
            if not tel:
                store.append_log(conn, device_id, False, "safety", "no telemetry yet", False, "no-status")
                return
            st = {"running": tel.get("running"), "fan": tel.get("fan"), "fan_mode": tel.get("fan_mode"),
                  "lease_left_s": tel.get("lease_left_s"), "force": tel.get("force")}
            transport = "wifi-mqtt"
            lm = self._level_modes(device_id)
            if lm is not None and st["fan_mode"] in lm["external"]:
                # the device entered a state on its own (ERV: OVR latch / power-on start-up) and ignores mode
                # writes until it ends — commanding into it just logs mismatches. Hold; the PWA shows why.
                store.append_log(conn, device_id, bool(st["running"]), "safety",
                                 f"device in external state {st['fan_mode']} -> hold", False, "hold")
                return

        interlocks = []
        if st.get("tank_full"):
            interlocks.append("tank_full")
        if st.get("error"):
            interlocks.append("error")
        last_on, last_off = store.get_cycle(conn, device_id)
        # For a graceful-mode device, "running" (for hysteresis + cycle gating) means actively
        # dehumidifying = the appliance is in its run_mode (Continuous), NOT merely powered — so the
        # rule drives the MODE (Set<->Continuous) and the compressor spins down gracefully on 'off'.
        mcfg = self._mode_cfg(device_id)
        # ...and POWERED: a unit that switched itself off still reports its last mode (Hugh, 2026-10-06 — the
        # Midea read Continuous/fan High for 10 min while silent, so the card said ON and nothing re-powered it).
        if mcfg and st.get("mode") is not None:
            running_now = int(st["mode"]) == mcfg["run_val"] and st.get("running") is not False
        else:
            running_now = bool(st.get("running"))
        dev_state = DeviceState(running=running_now, interlocks=tuple(interlocks),
                                last_on_ts=last_on, last_off_ts=last_off,
                                level=(int(st["fan"]) if st.get("fan") is not None else None))
        # fold the active house scene into the effective policy (relaxed thresholds and/or force-off)
        eff_pol, scene_off = apply_scene(pol, scene)
        policy = Policy.from_dict(eff_pol)
        sensor, used_id, via_fallback = self._pick_source(pol, policy.sensor_stale_s, now)
        if sensor is not None and (now - sensor.ts) > policy.sensor_stale_s:
            self._emit(device_id, "ble-adv", ev.STALE, f"{used_id} stale")
        ov = store.get_override(conn, device_id, now)
        override = Override(ov[0], ov[1]) if ov else None
        sched_off = schedule_off_now(pol.get("schedule"), tod)

        res = resolve(policy, now, sensor, dev_state, override, sched_off, scene_off, scene)
        if (mcfg and st.get("running") is False and res.source == "rule" and not res.act and not res.running
                and sensor is not None and policy.off_below < sensor.value < policy.on_above
                and last_on is not None and (last_off is None or last_on > last_off)):
            # deadband "hold" holds the DEVICE's state, but this OFF wasn't ours: our last transition was ON
            # and the unit powered itself off (or was switched off at the unit). Keep the call: re-power it.
            res = Resolution(True, True, "rule", f"{res.reason}; unit powered off while called -> ON")
        if (override is None and policy.strategy == "hysteresis" and res.source == "rule" and not res.act
                and sensor is not None and policy.off_below < sensor.value < policy.on_above):
            # deadband "hold" after an override ended: the device holds the OVERRIDE's state, so a Boost that ends
            # with RH between the thresholds kept the Aprilaire called (2026-10-18). Return to the rule's own choice.
            pre = store.pre_override_desired(conn, device_id)
            if pre is not None and pre != dev_state.running:
                res = _gate(policy, now, dev_state, pre, "rule",
                            f"{res.reason}; override ended -> back to pre-override {'ON' if pre else 'OFF'}")
        layer = res.source                     # which resolver layer decided: the law only replaces rule/default
        res = self._apply_airflow_interlock(conn, device_id, pol, res, dev_state, now)
        res = self._apply_outdoor_gate(pol, res, dev_state, now)
        lm = self._level_modes(device_id) if drv is None else None
        if lm is not None and self._study.holds_ventilation(device_id):
            res = self._apply_study_hold(device_id, policy, sensor, res, dev_state, override, now)
        elif lm is not None and dewpoint_law.enabled(dewpoint_law.config(pol.get("dewpoint_law"), pol.get("dry_boost"))):
            res = self._apply_dewpoint_law(conn, device_id, pol, policy, sensor, res, dev_state, override, now,
                                           scene, lm)            # supersedes the one-way boost and trim below
        elif lm is not None:
            res = self._apply_dry_boost(device_id, pol, policy, sensor, res, dev_state, override, now, conn)
            res = self._apply_wet_trim(device_id, pol, policy, sensor, res, dev_state, override, now)
        if lm is not None and res.level is not None and lm["labels"] and res.level > len(lm["labels"]):
            # a band asking above the device's top level (e.g. bands written when Turbo was a level) means
            # "the top level" — clamp BEFORE deciding to act, or it re-commands the same mode every tick
            top = len(lm["labels"])
            res = Resolution(res.running, (not dev_state.running) or dev_state.level != top, res.source,
                             res.reason, level=top)
        res = self._apply_law(conn, device_id, policy, layer, res, dev_state, now, lm)
        if res.source == "law":                # the law sits below safety: a dehumidifier still needs moving air
            res = self._apply_airflow_interlock(conn, device_id, pol, res, dev_state, now)
        if lm is not None:
            res = self._apply_ventilation_floor(conn, device_id, res, dev_state, override, now, lm)
        if lm is not None and res.running and res.level is None and res.source == "override" and lm["labels"]:
            # BOOST override on a level-mode device means its TOP level (ERV: turbo), not merely "on"
            top = len(lm["labels"])
            res = Resolution(True, dev_state.level != top, res.source, res.reason + f" -> level {top}",
                             level=top)
        # an operator BOOST on a leased-call device (the Aprilaire) means FORCE-RUN: run regardless of the
        # unit's own dew-point logic (RS-485 on=0x02).
        # ...and with policy force_run (Hugh, 2026-10-06) EVERY automation call is a force-run: the house-RH
        # decision is ours, the unit's dew-point logic must not veto it.
        boosted = override is not None and override.action == "boost_on" and override.active(now)
        want_force = bool(res.running and st.get("lease_left_s") is not None
                          and (boosted or pol.get("force_run")))
        reason = res.reason + (f" (via fallback {used_id})" if via_fallback and res.source == "rule" else "")
        if lm is not None:
            # a level-mode device's "speed N"/"level N" are its MODES — log what the operator sees in the PWA
            reason = _level_words(reason, lm["labels"])
        status = "noop"
        if res.act and not dry_run and lm is not None:
            # level-mode device (ERV): everything goes through its MODE — off -> off_mode, level N ->
            # levels[N-1]. No switchable trait exists; the ERV is never power-cut by automation.
            if not res.running:
                target = lm["off_label"]
            else:
                lvl = res.level if res.level is not None else 1
                target = lm["labels"][max(1, min(len(lm["labels"]), int(lvl))) - 1]
            if target is None:                         # no off_mode configured: cannot express OFF
                from types import SimpleNamespace
                result = SimpleNamespace(status="rejected")
            else:
                result = self.issuer.issue(device_id=device_id, trait="mode", action="set",
                                           args={"mode": target})
            status = result.status
            if result.status == "ok" and res.running != dev_state.running:
                store.record_transition(conn, device_id, res.running, now)
            self._emit(device_id, transport, ev.from_issue_status(result.status), res.reason)
        elif res.act and not dry_run:
            if res.level is not None:
                # speed-stepping (ranged): ensure the fan is ON, then set the level
                if res.running and not dev_state.running:
                    self.issuer.issue(device_id=device_id, trait="switchable", action="set",
                                      args={"on": True})
                result = self.issuer.issue(device_id=device_id, trait="ranged", action="set",
                                           args={"level": res.level})
            elif mcfg is not None:
                # graceful on/off via operating mode: ON -> run_mode (Continuous, actively dehumidify),
                # OFF -> idle_mode (Set, compressor idles at its setpoint and spins down gracefully).
                # The appliance stays powered either way — never a hard compressor cut from automation.
                if res.running and not bool(st.get("running")):
                    self.issuer.issue(device_id=device_id, trait="switchable", action="set",
                                      args={"on": True})
                target_mode = mcfg["run_mode"] if res.running else mcfg["idle_mode"]
                result = self.issuer.issue(device_id=device_id, trait="mode", action="set",
                                           args={"mode": target_mode})
            else:
                args = {"on": res.running}
                if want_force:
                    args["force"] = True
                result = self.issuer.issue(device_id=device_id, trait="switchable", action="set", args=args)
            status = result.status
            if result.status == "ok" and res.running != dev_state.running:
                store.record_transition(conn, device_id, res.running, now)
            self._emit(device_id, transport, ev.from_issue_status(result.status), res.reason)
        elif res.act and dry_run:
            status = "dry-run"
        leased = st.get("lease_left_s") is not None
        if (not res.act and not dry_run and res.running and dev_state.running and leased
                and st.get("force") is not None and bool(st["force"]) != want_force):
            # Boost began (or ended) while the call was already running: re-issue so the node switches its
            # RS-485 answer between force-run (0x02) and a normal call (0x01). Pre-v11 nodes report no force.
            r = self.issuer.issue(device_id=device_id, trait="switchable", action="set",
                                  args={"on": True, "force": want_force})
            status = f"force->{want_force}:{r.status}"
        elif (not res.act and not dry_run and res.running and dev_state.running and leased
                and st["lease_left_s"] < LEASE_RENEW_BELOW_S):
            # a leased call (the Aprilaire's DH) runs out on its own unless renewed — that IS its fail-safe
            args = {"on": True}
            if want_force:
                args["force"] = True
            r = self.issuer.issue(device_id=device_id, trait="switchable", action="set", args=args)
            status = f"renewed:{r.status}"
        if pol.get("ventilation"):
            self._track_ventilation_demand(device_id, pol, bool(dev_state.running), res.running, now)
        # The other half of a graceful off: idle MODE alone leaves the appliance self-regulating to its
        # old target, so any off also parks the setpoint at its inert end (and restores it when it runs
        # again). Runs every tick, not just on a transition — see _apply_setpoint_park.
        self._apply_setpoint_park(conn, device_id, res, st, now, dry_run)
        store.append_log(conn, device_id, res.running, res.source, reason, res.act, status)
        log.info("%s -> %s | %s | act=%s status=%s%s", device_id,
                 (_level_words(f"speed {res.level}", lm["labels"]) if lm is not None and res.level is not None
                  else f"speed {res.level}" if res.level is not None else ("ON" if res.running else "OFF")),
                 reason, res.act, status,
                 f" | sensor={sensor.value:.0f}" if sensor else " | sensor=none")
        if drv is not None:                                    # Midea self-reports; bridged devices already publish
            self._publish_state(device_id, st)

    # ── outputs ────────────────────────────────────────────────────────────────
    def _emit(self, device_id, transport, kind, detail):
        if self.mqtt is None:
            return
        try:
            self.mqtt.publish(f"home/_event/{device_id}",
                              json.dumps({"device_id": device_id, "transport": transport,
                                          "kind": kind, "detail": detail, "ts": time.time()}), qos=0)
        except Exception:
            pass

    def _publish_state(self, device_id, st):
        if self.mqtt is None:
            return
        metrics = {}
        if "humidity" in st:
            metrics["humidity_pct"] = st["humidity"]           # ONBOARD = non-authoritative
        if "temp" in st:
            metrics["temperature_c"] = st["temp"]
        if "target" in st:
            metrics["target_humidity_pct"] = st["target"]      # device setpoint (telemetry, for the UI)
        if "fan" in st:
            metrics["fan_speed"] = st["fan"]                   # current fan level
        if "mode" in st:
            metrics["mode"] = st["mode"]                       # operating mode (Set=1/Continuous=2/Dry=4)
        # the unit's own fault/alert code + bucket flag, recorded every poll (0 = none). The dehumidifier study
        # uses them to tell a full bucket (P2) from an early pull (E6) instead of inferring it from the
        # interlock log (Hugh, 2026-10-31; docs/design/dehumidifier-efficiency-study.md §3C).
        if "error" in st:
            metrics["error_code"] = st["error"]
        if st.get("tank_full") is not None:
            metrics["tank_full"] = int(st["tank_full"])
        # ADR-0027: single shared stamp. area from the reload-aware control registry (self.registry, kept
        # fresh by _refresh_registry each tick); the helper stamps a fresh ts per call (the writer keys on
        # (device_id, ts, metric), so a stale ts would collide and freeze onboard RH). writer reads area
        # from the PAYLOAD, not the topic — the helper puts it in both.
        topic, payload = actuator_state.actuator_state(
            device_id=device_id, device_type="dehumidifier",
            area=actuator_state.resolve_area(self.registry, device_id),
            metrics=metrics, transport="midea-lan", meta={"authoritative": False},
            extra={"running": st.get("running"), "target_pct": st.get("target"),
                   "mode": st.get("mode")})
        try:
            self.mqtt.publish(topic, json.dumps(payload), qos=0)
        except Exception:
            pass

    # ── run loop ─────────────────────────────────────────────────────────────────
    def run(self, broker, port, tick_s=45, dry_run=False):
        import paho.mqtt.client as mqtt
        from server.util.mqtt_creds import apply_credentials
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        apply_credentials(c)
        c.on_message = self.on_message

        # Subscribe to EVERY device's state, not to the set of source_sensors read at startup. That set
        # was computed once and never recomputed, which meant (a) fallback_sensors were never subscribed
        # at all, so a failover chain could not fail over, and (b) re-pointing a device's source from the
        # PWA did nothing until someone restarted ha-controller — the edit saved, the card kept reading
        # "stale", and nothing said why. on_message already keys the cache by the payload's device_id and
        # ignores anything a policy isn't asking for, so the wildcard costs one dict entry per device.
        def on_connect(cl, u, f, rc, props=None):
            cl.subscribe("home/+/+/state", qos=0)
            log.info("subscribed to home/+/+/state (all devices; sources resolve per-tick from policy)")
        c.on_connect = on_connect
        self.mqtt = c
        c.connect(broker, port, 60)
        c.loop_start()
        log.info("ha-controller running; tick=%ss dry_run=%s", tick_s, dry_run)
        while True:
            try:
                self.tick(dry_run=dry_run)
            except Exception:
                log.exception("tick failed")
            time.sleep(tick_s)


def main():
    ap = argparse.ArgumentParser(description="Home automation controller")
    ap.add_argument("--dry-run", action="store_true", help="decide + log but never issue a command")
    ap.add_argument("--once", action="store_true", help="run a single tick then exit (waits for a sensor)")
    ap.add_argument("--tick-s", type=int, default=int(os.environ.get("HA_CONTROL_TICK_S", "45")))
    ap.add_argument("--db", default=os.environ.get("HA_CONTROL_DB", "instance/db/control.db"))
    ap.add_argument("--hot-db", default=os.environ.get("HA_HOT_DB", "instance/db/hot.db"),
                    help="readings store, read-only — resolves DERIVED_METRICS (air_quality)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, stream=__import__("sys").stdout,
                        format="%(asctime)s %(levelname)s %(name)s — %(message)s")
    master = available_master()
    if not master:
        log.error("no master passphrase — controller cannot build the issuer")
        return
    broker = os.environ.get("HA_BROKER", "localhost")
    port = int(os.environ.get("HA_BROKER_PORT", "1883"))
    issuer, registry, drivers = bootstrap.build_issuer(
        master, control_registry=Path("instance/control.yaml"),
        node_secrets_lut=Path("instance/node_secrets.enc"),
        control_policy=Path("instance/control_policy.yaml"),
        control_secrets=Path("instance/control_secrets.yaml"),
        midea_device_env=Path("instance/midea-device.env"), broker=broker, port=port)

    conn = sqlite3.connect(a.db)
    store.ensure_schema(conn)
    # First-run policy seeds are keyed to the CONFIGURED actuator ids (resolved by device_type in
    # control.yaml), not hardcoded strings — so a rename/relocate via the maintenance tools flows through
    # with no code edit, and the controller never re-seeds an old id back into control.db (ADR-0026).
    midea_id = bootstrap.midea_device_id_of(registry)
    levoit_id = next((d for d, c in registry.items()
                      if getattr(c, "device_type", None) == "air_purifier"), None)
    if midea_id:
        store.seed_policy(conn, midea_id, DEFAULT_POLICY)
    if levoit_id:                                    # only seed if the purifier is registered on this box
        store.seed_policy(conn, levoit_id, {**LEVOIT_POLICY, "source_sensor": levoit_id})
    erv_ids = [d for d, c in registry.items() if getattr(c, "device_type", None) == "erv"]
    for erv_id in erv_ids:
        store.seed_policy(conn, erv_id, ERV_POLICY)     # disabled until the operator picks sensors
    for dh_id in (d for d, c in registry.items() if getattr(c, "device_type", None) == "dehum"):
        store.seed_policy(conn, dh_id, {**DEHUM_POLICY,
                                        "ventilation": {**DEHUM_POLICY["ventilation"],
                                                        "device": erv_ids[0] if erv_ids else None}})

    conn.close()
    ctrl = Controller(issuer, drivers, registry, a.db, hot_db=a.hot_db)
    # live-reload control.yaml so an actuator relocate (area edit) takes effect without a controller
    # restart — the control-plane sibling of the ingest bridges' devices.yaml reload.
    ctrl.attach_registry_reloader(RegistryReloader(Path("instance/control.yaml"),
                                                   load_control_registry, logger=log))
    if a.once:
        import paho.mqtt.client as mqtt
        from server.util.mqtt_creds import apply_credentials
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        apply_credentials(c)
        c.on_message = ctrl.on_message
        c.on_connect = lambda cl, u, f, rc, props=None: cl.subscribe("home/+/+/state")
        ctrl.mqtt = c
        c.connect(broker, port, 60)
        c.loop_start()
        time.sleep(8)                       # let a sensor reading arrive
        ctrl.tick(dry_run=a.dry_run)
        c.loop_stop()
        return
    ctrl.run(broker, port, tick_s=a.tick_s, dry_run=a.dry_run)


if __name__ == "__main__":
    main()

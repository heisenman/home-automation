"""Capability contract — the trait vocabulary (ADR-0002, plan §11.1).

Devices are described by a small set of traits, not product names: `switchable`, `ranged`, `timed`,
`positionable`, `lockable`, `setpoint`. Policies and commands target traits, so new hardware of a
known shape is inducted with no new admin code. A bespoke driver may live *below* this interface,
but the interface itself never leaks product specifics upward.

This module is the single source of truth for:
  - what state shape each trait reports,
  - what actions each trait accepts and how their args are validated/normalised,
  - which actions are *sensitive* (require a freshness nonce + confirm — e.g. unlock),
  - each trait's fail-safe state (used by standing orders / disconnected fallback).

Pure functions, no I/O — unit-testable in isolation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


class TraitError(ValueError):
    """A command/state failed validation against the capability contract."""


# An action validator takes (raw_args, trait_config) and returns the normalised args dict,
# or raises TraitError. trait_config is the per-device per-trait config from the registry
# (e.g. {"min": 10, "max": 30, "unit": "degC"} for a setpoint).
Validator = Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class Trait:
    name: str
    state_keys: tuple[str, ...]                 # keys a reported/intended state must carry
    actions: dict[str, Validator]               # action name -> arg validator
    sensitive_actions: frozenset[str]           # actions needing nonce + confirm
    safe_state: Callable[[dict[str, Any]], dict[str, Any]]  # cfg -> fail-safe state

    def validate_command(self, action: str, args: dict[str, Any],
                         cfg: dict[str, Any]) -> dict[str, Any]:
        if action not in self.actions:
            raise TraitError(f"trait '{self.name}' has no action '{action}' "
                             f"(valid: {sorted(self.actions)})")
        return self.actions[action](args or {}, cfg or {})

    def is_sensitive(self, action: str) -> bool:
        return action in self.sensitive_actions


# ── helpers ──────────────────────────────────────────────────────────────────────
def _as_bool(v: Any, field_name: str) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int,)) and v in (0, 1):
        return bool(v)
    if isinstance(v, str) and v.lower() in ("true", "false", "on", "off", "1", "0"):
        return v.lower() in ("true", "on", "1")
    raise TraitError(f"'{field_name}' must be a boolean, got {v!r}")


def _as_number_in_range(v: Any, field_name: str, lo: float, hi: float,
                        integer: bool) -> float | int:
    try:
        n = float(v)
    except (TypeError, ValueError):
        raise TraitError(f"'{field_name}' must be a number, got {v!r}")
    if integer and n != int(n):
        raise TraitError(f"'{field_name}' must be an integer, got {v!r}")
    if not (lo <= n <= hi):
        raise TraitError(f"'{field_name}'={n} out of range [{lo}, {hi}]")
    return int(n) if integer else n


# ── trait definitions ─────────────────────────────────────────────────────────────
def _switchable_set(args, cfg):
    out = {"on": _as_bool(args.get("on"), "on")}
    if args.get("force") is not None:
        # FORCE-RUN on: a device-specific "run regardless of your own conditions" (the Aprilaire's Boost =
        # R-frame on=0x02). Optional; a driver that has no such notion ignores it.
        out["force"] = _as_bool(args.get("force"), "force")
    return out


def _switchable_cycle(args, cfg):
    """{off_s}: off, then back on after off_s seconds — timed by the DEVICE (a smart plug), so it completes even
    when the device feeds the box or network the command came through. Only where the trait cfg declares
    `cycle` (its default/maximum off time)."""
    cyc = cfg.get("cycle")
    if not cyc:
        raise TraitError("this device has no power-cycle")
    hi = int((cyc or {}).get("max_s", 120)) if isinstance(cyc, dict) else 120
    return {"off_s": _as_number_in_range(args.get("off_s", 10), "off_s", 1, hi, integer=True)}


def _ranged_set(args, cfg):
    lo, hi = cfg.get("min", 0), cfg.get("max", 100)
    return {"level": _as_number_in_range(args.get("level"), "level", lo, hi, integer=True)}


def _color_temp_set(args, cfg):
    """{kelvin}: a tunable-white light's colour temperature, snapped to `step` (default 100 K)."""
    lo, hi, step = cfg.get("min", 2700), cfg.get("max", 6500), int(cfg.get("step", 100))
    k = _as_number_in_range(args.get("kelvin"), "kelvin", lo, hi, integer=True)
    return {"kelvin": round(k / step) * step}


def _positionable_set(args, cfg):
    lo, hi = cfg.get("min", 0), cfg.get("max", 100)
    return {"position": _as_number_in_range(args.get("position"), "position", lo, hi, integer=True)}


def _setpoint_set(args, cfg):
    """{value} — or, for a device with several setpoints (a thermostat's heat + cool, ADR-0043), {channel,
    value} where cfg `channels` maps each channel name to its own {min, max}. The bounds here are the MANUAL
    range (what a person may set); automation's narrower comfort limits live in the policy, not the trait."""
    channels = cfg.get("channels")
    if channels:
        ch = args.get("channel")
        if ch not in channels:
            raise TraitError(f"'channel' must be one of {sorted(channels)}, got {ch!r}")
        c = channels[ch] or {}
        lo, hi = c.get("min", float("-inf")), c.get("max", float("inf"))
        return {"channel": ch, "value": _as_number_in_range(args.get("value"), "value", lo, hi, integer=False)}
    lo, hi = cfg.get("min", float("-inf")), cfg.get("max", float("inf"))
    val = _as_number_in_range(args.get("value"), "value", lo, hi, integer=False)
    return {"value": val}


def _mode_set(args, cfg):
    """Enum operating-mode: cfg carries a `values` map of label->int (e.g. {set:1, continuous:2, dry:4}).
    Accepts either the label or the raw int; normalises to {"mode": <int>}."""
    values = cfg.get("values") or {}
    if not values:
        raise TraitError("mode trait needs a non-empty 'values' map in the device config")
    ints = {int(v) for v in values.values()}
    raw = args.get("mode")
    if raw is None:
        raise TraitError("'mode' is required")
    if isinstance(raw, str) and raw in values:
        return {"mode": int(values[raw])}
    try:
        n = int(raw)
    except (TypeError, ValueError):
        raise TraitError(f"'mode' must be a label {sorted(values)} or an int {sorted(ints)}, got {raw!r}")
    if n not in ints:
        raise TraitError(f"'mode'={raw!r} not an allowed value (labels {sorted(values)}, ints {sorted(ints)})")
    return {"mode": n}


def _timed_set(args, cfg):
    """A self-releasing ON: {minutes: 0..max}. 0 = release now. The device owns the timer (and its hard
    cap) — the trait only bounds the request, so a lost server can never leave it asserted."""
    return {"minutes": _as_number_in_range(args.get("minutes"), "minutes", 0, cfg.get("max", 60),
                                           integer=True)}


def _mode_safe(cfg):
    values = cfg.get("values") or {}
    safe = cfg.get("safe")
    if safe in values:
        return {"mode": int(values[safe])}
    return {}


_TRAITS: dict[str, Trait] = {
    "switchable": Trait(
        name="switchable", state_keys=("on",),
        actions={"set": _switchable_set, "cycle": _switchable_cycle},
        sensitive_actions=frozenset(),
        safe_state=lambda cfg: {"on": bool(cfg.get("safe_on", False))},
    ),
    "ranged": Trait(
        name="ranged", state_keys=("level",),
        actions={"set": _ranged_set},
        sensitive_actions=frozenset(),
        safe_state=lambda cfg: {"level": int(cfg.get("safe_level", cfg.get("min", 0)))},
    ),
    "color_temp": Trait(
        name="color_temp", state_keys=("kelvin",),
        actions={"set": _color_temp_set},
        sensitive_actions=frozenset(),
        safe_state=lambda cfg: {},                   # no colour is safer than another: leave it as it is
    ),
    # an indicator/status LED (e.g. a purifier's panel light, a host's NIC LEDs). Boolean on/off, same
    # shape as switchable but a DISTINCT trait so a device can carry BOTH a power switch (switchable) and an
    # LED (indicator) without their command mappings colliding. Driven manually + by night mode.
    "indicator": Trait(
        name="indicator", state_keys=("on",),
        actions={"set": _switchable_set},
        sensitive_actions=frozenset(),
        safe_state=lambda cfg: {"on": bool(cfg.get("safe_on", False))},
    ),
    "positionable": Trait(
        name="positionable", state_keys=("position",),
        actions={"set": _positionable_set},
        sensitive_actions=frozenset(),
        safe_state=lambda cfg: {"position": int(cfg.get("safe_position", cfg.get("min", 0)))},
    ),
    "lockable": Trait(
        name="lockable", state_keys=("locked",),
        actions={
            "lock": lambda args, cfg: {"locked": True},
            "unlock": lambda args, cfg: {"locked": False},
        },
        sensitive_actions=frozenset({"unlock"}),   # unlock is the canonical sensitive action
        safe_state=lambda cfg: {"locked": True},     # fail-safe is LOCKED
    ),
    "setpoint": Trait(
        name="setpoint", state_keys=("value",),
        actions={"set": _setpoint_set},
        sensitive_actions=frozenset(),
        safe_state=lambda cfg: {"value": cfg["safe_value"]} if "safe_value" in cfg else {},
    ),
    # an enum operating-mode (e.g. a dehumidifier's Set/Continuous/Dry). The device declares its own
    # label->int `values` map + a `safe` label in the registry, so the trait carries no product specifics.
    # Used to switch the Midea between continuous run and setpoint (Set) mode — Set lets the compressor
    # spin down GRACEFULLY at target instead of a hard power cut (verified live 2026-07-18).
    "mode": Trait(
        name="mode", state_keys=("mode",),
        actions={"set": _mode_set},
        sensitive_actions=frozenset(),
        safe_state=_mode_safe,
    ),
    # a TIMED boolean: on for N minutes, then the device releases it itself (e.g. the ERV's OVR boost relay,
    # capped on-node). Distinct from switchable because "on" without an end is exactly what it must never
    # be. Fail-safe is released (minutes 0).
    "timed": Trait(
        name="timed", state_keys=("minutes",),
        actions={"set": _timed_set},
        sensitive_actions=frozenset(),
        safe_state=lambda cfg: {"minutes": 0},
    ),
}


def get_trait(name: str) -> Trait:
    t = _TRAITS.get(name)
    if t is None:
        raise TraitError(f"unknown trait '{name}' (known: {sorted(_TRAITS)})")
    return t


def known_traits() -> list[str]:
    return sorted(_TRAITS)


def validate_device_traits(traits: list[str]) -> None:
    """Raise if a device declares an unknown trait (used at registry load / onboarding)."""
    for t in traits:
        get_trait(t)

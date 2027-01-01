"""Shared construction of the CommandIssuer — used by BOTH the API control mount and the ha-controller,
so the security-critical wiring (registry + secrets + policy + transport routing) lives in ONE place
and can't drift between the two entry points.
"""
from __future__ import annotations

import logging
from pathlib import Path

import yaml

from server.control.dehum_driver import DehumEdgeTransport, dehum_devices_of
from server.control.erv_driver import ErvEdgeTransport, erv_devices_of
from server.control.plug_driver import PlugEdgeTransport, TasmotaPlugTransport, plug_devices_of, tasmota_plugs_of
from server.control.host_led import HostLedTransport
from server.control.issuer import CommandIssuer, MqttTransport, RoutingTransport
from server.control import esphome_light
from server.control.levoit_driver import LevoitMqttTransport, load_levoit_devices
from server.control.midea_driver import MideaTransport, load_drivers_from_env
from server.control.policy import PolicyStore
from server.control.registry import (check_secrets_present, load_control_registry, load_secrets,
                                      secrets_from_lut)
from server.control.secret_store import load_lut
from server.control.tuya_driver import TuyaTransport, tuya_devices_of
from server.control.venstar_driver import VenstarTransport, client_from_env, mqtt_state_publisher, venstar_devices_of

log = logging.getLogger("ha.control.bootstrap")


def parse_env_file(path: Path) -> dict:
    """Parse a KEY=value env file (instance/*.env) into a dict. Missing file -> {}."""
    out: dict[str, str] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                out[k.strip()] = v.strip()
    return out


def midea_device_id_of(registry: dict) -> str | None:
    """The device_id of the Midea appliance — resolved from the registry by `device_type: dehumidifier`,
    NOT hardcoded, so renaming/relocating it in control.yaml flows through with no code change (ADR-0026)."""
    return next((d for d, c in registry.items() if getattr(c, "device_type", None) == "dehumidifier"), None)


def build_issuer(master: str, *, control_registry: Path, node_secrets_lut: Path, control_policy: Path,
                 control_secrets: Path, midea_device_env: Path, broker: str = "localhost",
                 port: int = 1883, midea_device_id: str | None = None,
                 levoit_registry: Path | None = None):
    """Return (issuer, registry, midea_drivers). Secrets = per-NODE cmd_secret (encrypted LUT) +
    per-device secrets (control_secrets.yaml, for local-driver appliances). Transport routes each
    device to its backend: Midea LAN appliances -> MideaTransport, BLE nodes -> MqttTransport."""
    registry = load_control_registry(control_registry)
    lut = load_lut(node_secrets_lut, master)
    secrets = {**secrets_from_lut(registry, lut), **load_secrets(control_secrets)}
    policy_data = yaml.safe_load(control_policy.read_text()) if control_policy.exists() else None
    policy = PolicyStore(policy_data or {"version": 1})
    # the Midea id is config-driven (device_type in control.yaml); caller may still override for tests
    midea_device_id = midea_device_id or midea_device_id_of(registry)
    midea_drivers = load_drivers_from_env(parse_env_file(midea_device_env), midea_device_id) \
        if midea_device_id else {}
    default_tr = MqttTransport(broker=broker, port=port)
    overrides: dict = {}
    if midea_drivers:
        mt = MideaTransport(midea_drivers)
        overrides.update({d: mt for d in midea_drivers})
    # local-ESPHome purifiers (Levoit): plain-MQTT local drivers, routed like Midea by device_id.
    levoit_registry = levoit_registry or (control_registry.parent / "levoit-devices.yaml")
    levoit_devices = load_levoit_devices(levoit_registry)
    if levoit_devices:
        lt = LevoitMqttTransport(levoit_devices, broker=broker, port=port)
        overrides.update({d: lt for d in levoit_devices})
        # ESPHome lights share the purifiers' name map and transport; only the trait mapping differs.
        lights = esphome_light.lights_of(registry) & set(levoit_devices)
        if lights:
            lg = LevoitMqttTransport(levoit_devices, broker=broker, port=port,
                                     trait_map=esphome_light.LIGHT_TRAITS, require_online=True)
            overrides.update({d: lg for d in lights})
    # Broan ERV via its enrolled edge node (hvac_c6): signed {p,s} commands, confirmed by the ERV's own
    # readback. Routed by device_type "erv" (ADR-0026), signed with the NODE's cmd_secret from the LUT.
    erv_devices = erv_devices_of(registry)
    if erv_devices:
        et = ErvEdgeTransport(erv_devices, lut, broker=broker, port=port)
        overrides.update({d: et for d in erv_devices})
    # Aprilaire via its edge node (dehum_c6): a LEASED DH call the controller renews (device_type dehum)
    dehum_devices = dehum_devices_of(registry)
    if dehum_devices:
        dt = DehumEdgeTransport(dehum_devices, lut, broker=broker, port=port)
        overrides.update({d: dt for d in dehum_devices})
    # smart plugs (Hugh, 2026-11-05): PG03 on our firmware = signed edge commands (device_type plug); Tasmota
    # S31s = plain MQTT on the authenticated broker (device_type tasmota_plug). Both power-cycle PLUG-side.
    plug_devices = plug_devices_of(registry)
    if plug_devices:
        pt = PlugEdgeTransport(plug_devices, lut, broker=broker, port=port)
        overrides.update({d: pt for d in plug_devices})
    tasmota_plugs = tasmota_plugs_of(registry)
    if tasmota_plugs:
        tt = TasmotaPlugTransport(tasmota_plugs, broker=broker, port=port)
        overrides.update({d: tt for d in tasmota_plugs})
    # Venstar thermostat (ADR-0043): a LAN-HTTP local driver serving two entities — the thermostat (mode +
    # heat/cool setpoints) and the furnace blower (fan on/auto). Address + credentials: instance/venstar.env.
    venstar_devices = venstar_devices_of(registry)
    vclient = client_from_env(parse_env_file(control_registry.parent / "venstar.env")) if venstar_devices else None
    if vclient is not None:
        units = {d: (registry[d].traits_cfg.get("setpoint") or {}).get("unit", "degF") for d in venstar_devices}
        vt = VenstarTransport(venstar_devices, vclient, units, areas={d: registry[d].area for d in venstar_devices},
                              publish=mqtt_state_publisher(broker, port))
        overrides.update({d: vt for d in venstar_devices})
    # Tuya LAN dimmers (ADR-0044): commands go through ha-tuya-bridge, which owns the device's one connection.
    tuya_devices = tuya_devices_of(registry)
    if tuya_devices:
        yt = TuyaTransport(tuya_devices, broker=broker, port=port)
        overrides.update({d: yt for d in tuya_devices})
    # host indicator LEDs: device_id host_* -> HostLedTransport (runs tools/host-leds.sh locally via sudo).
    host_led_ids = [d for d in registry if d.startswith("host_")]
    if host_led_ids:
        ht = HostLedTransport(host_led_ids)
        overrides.update({d: ht for d in host_led_ids})
    transport = RoutingTransport(default_tr, overrides) if overrides else default_tr
    issuer = CommandIssuer(registry=registry, secrets=secrets, policy=policy, transport=transport)
    # Loudly flag declared-but-uncommandable devices at BOOT, so a missing secret surfaces here and not
    # silently as "unknown-device" the first time something tries to actuate (the 2026-06-24 cutover
    # incident: control_secrets.yaml was never copied, so the Midea couldn't be driven). cluster-doctor
    # asserts the file is present on-box; this asserts the loaded config can actually command each device.
    missing = check_secrets_present(registry, secrets)
    if missing:
        log.warning("CONTROL: %d/%d declared device(s) have NO command secret and CANNOT be actuated "
                    "(unknown-device): %s — check instance/control_secrets.yaml / node enrollment",
                    len(missing), len(registry), ", ".join(sorted(missing)))
    return issuer, registry, midea_drivers

# ADR-0044 — Tuya LAN dimmer: local control on the air-gap, one bridge owns the connection

**Date:** 2026-12-23 · **Owner:** dev2 · **Decider:** Hugh · **Status:** Accepted (built; deploy pending the device's move)
**Relates to:** ADR-0002/0014 (traits, control conventions), ADR-0027 (one area source), ADR-0033 (no routing out of
the air-gap), ADR-0040 (recording watch), ADR-0043 (the other vendor-LAN device).

## Context

The H office light has a Lotus DNA042CU2-W-600-R-P wall dimmer: a Tuya WiFi+BT device (category `tgkg`, protocol
3.3). It has no local web page; it is paired with the Smart Life app, and local control needs the `local key` made
at pairing. On the home WiFi it keeps a cloud connection that can control it.

## Decision

1. **It lives on the air-gap network and ha-2 controls it directly.** Hugh: "I don't want home automation controls on
   the main network." Rejected: leaving it on home WiFi with `.210` relaying (cloud-reachable; adds `.210` to the
   light's path).
2. **Keep the vendor firmware.** Its chip is unknown and reflashing may mean opening a mains device.
3. **Our own small 3.3 client** (`server/control/tuya_lan.py`). ha-2 is offline and its venv already has
   `cryptography`; `tinytuya` would be a gated package install. 3.4/3.5 are refused, not guessed at.
4. **One process owns the device's connection: `ha-tuya-bridge`.** Such devices accept very few local connections,
   and commands come from both ha-api and ha-controller. So `TuyaTransport` asks the bridge over the LAN broker
   (`tuya/<id>/set` → `tuya/<id>/ack`) and never opens a socket to the device. The persistent connection also
   shows wall-button and remote changes as they happen.
5. **Honest state.** A command is acked only if the device's own report, received after the command, matches. An
   unreachable device publishes nothing; a last-known value is never re-sent as current.
6. **A new function, `illuminate`** — none of the existing ones describe a room light.

## Security once-over

- The command topic is plain MQTT on the LAN broker, the same standing as the Levoit and Tasmota lanes: the issuer
  authorizes (admin-gated API), the appliance can't verify an HMAC. Anyone who can publish on the air-gap broker can
  switch the light. The bridge refuses retained, malformed, out-of-range and >10 s old commands.
- The local key and device id live only in `instance/tuya-devices.yaml` (0600); no log or error prints them.
- `tools/tuya_key_fetch.py` (run on `.210`, internet needed) links a Home Assistant client to the Smart Life
  account; revoke that in the app once the key is saved.

## Consequences

- **Re-pairing replaces the local key** (and usually the address). Fetch it again, update
  `instance/tuya-devices.yaml`, restart `ha-tuya-bridge`. A stale key shows as "cannot decrypt" or no reply.
- Pairing needs the internet, which the air-gap doesn't have. Plan: a phone hotspot with the air-gap's SSID and
  password, then switch it off. **Unproven for Tuya.**
- **Unverified:** how the dimmer behaves with no internet for days (some Tuya devices restart their WiFi).
- Setting brightness while the light is off stores the level. Expected from the datapoints; not yet tried live.
- The light flickers slightly every 1–2 s at every level, on the vendor's own firmware and not on a plain switch: the
  dimmer/fixture pairing, not this integration.

## Verified live (2026-12-23, home WiFi, via tinytuya)

DP 1 on/off, DP 2 brightness 10–1000, DP 3 / DP 5 min/max brightness (not exposed). 100/70/40/10 %, off and on all
read back correctly in ~0.3 s. Re-check procedure: runbook Entry 8.

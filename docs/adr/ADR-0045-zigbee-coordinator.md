# ADR-0045 — Zigbee: a ZBDongle-E on ha-2 run by Zigbee2MQTT

**Date:** 2026-12-25 · **Owner:** dev2 · **Decider:** Hugh · **Status:** Proposed (built and dry-run on .210; not yet installed on ha-2)
**Relates to:** ADR-0001 (dictator authority), ADR-0002/0014 (traits), ADR-0012 (transports), ADR-0033 (no routing
out of the air-gap), ADR-0044 (the other vendor-firmware dimmer).

## Context

Zigbee devices are coming, first an Inovelli Blue dimmer (VZM31-SN). Hugh plugged a SONOFF ZBDongle-E into ha-2.
Verified on ha-2 2026-12-25: CP210x `10c4:ea60`, "Dongle Plus V2"; the radio answers as EZSP v13, EmberZNet **7.4.4**,
the version Zigbee2MQTT recommends as a minimum, so no reflash.

## Decision

1. **Zigbee2MQTT 2.14.4** as `ha-zigbee2mqtt`, publishing to ha-2's own broker. It lists the VZM31-SN by name.
   Rejected: ZHA (needs Home Assistant); our own stack on the C6 radios (rebuilding what exists).
2. **Built on .210, installed offline.** `provisioning/zigbee/build_bundle.sh` pins tag + commit and packs runtime
   dependencies; `install.sh` checks the hash. Same Debian and Node on both boxes; no new Debian packages.
3. **Channel 25.** The air-gap AP's 2.4 GHz radio is on auto (channel 1 when checked); 25 is clear of 1, 6 and 11.
4. **MQTT v4, pinned.** ha-2's broker caps messages at 64 KB and `bridge/definitions` is ~228 KB. Tested on mosquitto
   2.0.21: a v4 client carries on after the drop, a v5 client stalls. The broker config stays as it is.
5. **Zigbee2MQTT stays a transport.** A bridge of ours will map `zigbee2mqtt/<name>` to `home/<area>/<id>/state` and take
   commands through the issuer, as the Tuya and Tasmota lanes do. **Not built yet**: written against the real dimmer.

## Security once-over

- The web page has no login, so it listens on localhost only: `ssh -L 8099:127.0.0.1:8099` to ha-2.
- Joining is closed by default and opened for a few minutes per pairing. The broker is anonymous on the air-gap LAN, so
  anyone there can open joining or switch a light: the same standing as the other appliance lanes.
- The network key is in `instance/zigbee2mqtt/` (0700). The service can write only there and open only USB serial ports.

## Consequences

- **No failover for Zigbee.** The radio is in ha-2; while ha-2 is down nothing is controllable remotely. The dimmer's own
  paddle is expected to keep working. Moving the dongle and `instance/zigbee2mqtt/` to another box moves the network.
- **Losing that directory means re-pairing everything.** `backup.sh` (sneakernet) does not include it yet.
- The dongle sits behind a hub at the box. A short USB extension away from the case usually helps range; untested here.

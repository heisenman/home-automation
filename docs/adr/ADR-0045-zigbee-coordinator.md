# ADR-0045 — Zigbee: a ZBDongle-E on ha-2 run by Zigbee2MQTT

**Date:** 2026-12-25 · **Owner:** dev2 · **Decider:** Hugh · **Status:** Accepted (live on ha-2 2026-12-25; no devices paired yet)
**Relates to:** ADR-0001 (dictator authority), ADR-0002/0014 (traits), ADR-0012 (transports), ADR-0033 (no routing
out of the air-gap), ADR-0044 (the other vendor-firmware dimmer).

## Context

Zigbee devices are coming, first an Inovelli Blue dimmer (VZM31-SN). Hugh plugged a SONOFF ZBDongle-E into ha-2.
Verified on ha-2 2026-12-25: CP210x `10c4:ea60`, "Dongle Plus V2"; the radio answers as EZSP v13, EmberZNet **7.4.4**,
the version Zigbee2MQTT recommends as a minimum. It misbehaved until it was replugged (Findings).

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
- A short USB extension away from the case usually helps range; untested here.

## Findings (2026-12-25, on ha-2): failed on the first port, clean after a replug into another

- First start: network formed on channel 25, 2 CRC errors. **Every restart after that failed** (5 service starts + 2 debug
  runs): `[INIT TC] Network init timed out after 10000ms`.
- Cause seen on the wire: the "network status" callback arrives as `1b 90 01 19 00`, valid checksum, status byte missing,
  so the driver never sees "network up". Supplying the byte in memory for one run showed the network HAD resumed with matching
  settings, then more CRC errors and `ERROR_WRONG_DIRECTION`.
- Bad content under a valid checksum means it is wrong before the dongle sends it: its firmware or hardware, not the cable,
  the serial settings or Zigbee2MQTT. Which of the two is not known. A driver workaround was rejected for that reason.
- **Resolved by a replug:** Hugh moved it from the internal hub's port (`3-1.4`) to a direct port (`1-2`); the pass test below then
  gave 6 clean starts out of 6 with 0 CRC errors. Not known whether the port or the power cycle fixed it.
- **If it comes back, in order:** replug into another USB port (a real power cycle); reflash SONOFF's NCP 7.4.4
  (`itead/Sonoff_Zigbee_Dongle_Firmware`, `Dongle-E/NCP_7.4.4`); replace the dongle.
- **Pass test:** start, then restart the service 5 times; every start reaches `Zigbee2MQTT started!` with no CRC errors.

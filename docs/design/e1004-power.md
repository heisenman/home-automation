# E1004 power: battery mode + switchable duties

**Date:** 2026-12-23. **Status:** built; simulated on USB; real discharge measurement pending.
**Why:** Hugh (2026-12-23): the panel ran out of battery in about a day, but an ePaper display shouldn't need much power.
Every duty should be either needed or switchable. Related: [e1004-photo-frame.md](e1004-photo-frame.md),
[e1004-intake.md](e1004-intake.md), ADR-0024 (battery policy). Re-check: runbook Entry 7.

## What it ran before (2026-12-22 firmware)

On battery the panel never slept: WiFi connected with power save OFF (~80–100 mA, datasheet figure, not measured on
this board), CPU at 240 MHz, BLE still scanning (unplugging stopped only the *relay*), MQTT + DEBUG log streaming,
web server, SD card powered, sensors polled every 10–60 s. The ePaper itself only draws during a ~31 s refresh.
5000 mAh / ~100 mA is about 2 days from full. The 10 s server fetch was already skipped on battery, so the map and rooms
pages also went stale. No battery history existed (the panel's readings are not in ha-2's database), so the first
discharge could not be reconstructed.

## What changed

| Duty | Now | Switch (MQTT `e1004-bench/...`) |
|---|---|---|
| Sleep on battery | ON by default. On USB the panel is always awake, as before. | `switch/sleep_enable` |
| Photo page on battery | Sleeps until Photo Change Hour, wakes, changes the photo, one draw, sleeps | `number/photo_change_hour` |
| Map / rooms on battery | Wakes every Sleep Duration, fetches, redraws only if something visible changed | `number/sleep_duration` (900 s) |
| Key on battery | Wakes it and acts (next / prev / refresh), stays awake Key Awake Window for uploads | `number/key_awake_window` (120 s) |
| BLE scanning | Only when enabled AND on wall power (scanner stops, not just the relay) | `switch/ble_scan` |
| WiFi power save | Auto = off on USB, light on battery | `select/wifi_power_save` Auto/None/Light/High |
| Log streaming | DEBUG streams a line per BLE advert seen; INFO is much quieter | `select/log_level` DEBUG/INFO/WARN |
| Room sensor (SHT40) | Read + publish every 60 s, or suspended | `switch/room_sensor` |
| Photo on show | Persisted: survives restarts and sleep (was: back to the first photo) | — |

All settings persist. `switch/test_battery_mode` runs the battery path on USB: three wakes of at most 60 s sleep, then
back to normal. It is self-ending.

## Design decisions

- **The E1004 owns its wake policy.** The shared `sleep.yaml` wake cycle (fetch, fixed 25 s grace, sleep) would cut an
  E1004 refresh (31–40 s) short. It is now a device hook (`wake_cycle`): the E1001 keeps its old body; the E1004's
  governor (`e1004_battery.yaml`) sleeps only when the page's work is done. The work is done when the fetch has landed,
  any draw has finished, no upload is in progress and the key window has passed. A wake that drags on sleeps anyway
  after 150 s.
- **Unchanged wakes never flash.** What is on the glass is hashed into RTC memory (`e1004_power.h`), which survives
  deep sleep. A wake whose page would look the same skips the boot draw. A cold boot (power loss, flash) always draws.
- **Low battery is unchanged.** The low-battery policy (CHARGE ME once, dark and silent) runs before the governor.
  The governor stands aside while a low-voltage streak is being confirmed.
- **Uploads need it awake.** On battery, press a key and then upload within Key Awake Window. On USB it is always reachable.

## Gotchas found building it

- An ESPHome template switch with a lambda defaults to restore OFF and **runs turn_off at boot**. That reset BLE Scan
  and Room Sensor, and would have cancelled the test on every wake. Every switch here uses `restore_mode: DISABLED`;
  the persisted global is the truth.
- A restoring global that was never changed from its default is never saved. Changing the default changes the value on
  the next flash (Sleep Enable came up ON this way, which is the intended new default).

## Measurement

`tools/e1004_battlog.sh` (run as transient unit `e1004-battlog` on `.210`) appends battery voltage, power-good, charge
state and online/offline to `instance/e1004-battlog/battlog.csv`; `--summary` prints the drain rate. Plan: a few hours
unplugged on the old behaviour (Sleep Enable OFF) vs the same with battery mode, then a USB power meter for real
currents (Hugh is getting one).

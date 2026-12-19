# epaper-common — shared ESPHome packages for the reTerminal E-series ePaper panels

Split **verbatim** out of `e1001/e1001.yaml` on 2026-12-19, so the E1004 (and any later E-series panel) gets
the proven connectivity, power-safety, sleep and data layers without forking the E1001's 1,378-line config.
Proof of no behavior change: the E1001's resolved config (`esphome config`) was **semantically identical**
before and after the split, on the same image (order-insensitive compare; only the moved component/font paths differ).

| Package | What it owns | Needs (substitutions / ids from elsewhere) |
|---|---|---|
| `base.yaml` | esp32, logger, api (`reboot_timeout: 0s`), ota, safe_mode, wifi (dual-net), mqtt client, http_request, I2C0/I2C1 buses, diag sensors, status LED, restart + I2C scan | `device_name`, `friendly_name`, `wifi_ap_ssid`, `panel_model`, `status_led_pin`, `status_led_inverted`; `fetch_spec`/`g_booted_fetch` (rooms) |
| `rtc_pcf85063.yaml` / `rtc_pcf8563.yaml` | RTC holdover read at boot + SNTP correction written back (E1001 = PCF85063T, E1004 = PCF8563) | `timezone`, `ntp_server` |
| `power.yaml` | battery ADC, SY6974B charger, ADR-0024 loadable profile (`cmd/profile`) + safety policy (warn / boot-gate / CHARGE ME), edge power event, boot draw | `edge_node`, `charger_i2c`, `batt_soc_lut`, `prof_*`, `pp_*`; ids `epaper`, `ds`, `buzzer_chime`, `sb_relay` |
| `ble_relay.yaml` | SwitchBot BLE relay (enabled only on wall power, by `power.yaml`) | `edge_node` |
| `sleep.yaml` | deep-sleep wake cycle, held-key-at-boot OTA escape hatch, runtime Sleep Enable/Duration/Grace | `sleep_default`, `sleep_dur_default_s`, `grace_default_s`; ids `btn_green`/`btn_right`/`btn_left` (GPIO3/4/5), `fetch_spec` |
| `buzzer.yaml` | GPIO45 buzzer, chime script, Buzzer Enable (easy-disable) | — |
| `rooms.yaml` | status **data**: fetch `/api/v1/panel/rooms` + `/house` + `/alerts` into globals; 10-min refresh on wall power | `bff_base_url`; ids `epaper`, `uptime_s`, `buzzer_chime` |
| `sht40.yaml` | onboard SHT40 → `home/edge/<node>/sht40/adv` | `edge_node` |

The **device file** keeps only: substitutions (incl. hardware deltas), the `display:` + render lambda (ADR-0019:
the panel renders the server's data itself), fonts, and the button UI. Contract: the display id is `epaper`.

**Hardware deltas so far** (schematic-confirmed, each a substitution or a package choice):

| | E1001 | E1004 |
|---|---|---|
| Charger SY6974B bus (`charger_i2c`) | `bus_i2c1` (GPIO39/40) | `bus_i2c0` (GPIO19/20) |
| Status LED (`status_led_pin`) | GPIO6 | GPIO48, active-high |
| RTC package | `rtc_pcf85063` | `rtc_pcf8563` |
| Display | `waveshare_epaper` 7.50inv2, 800×480 mono | `epaper_spi` Seeed-reTerminal-E1004, 1200×1600 6-colour (needs ESPHome ≥ 2026.7) |
| GPIO17 | free (E1001 bench discharge load) | panel SPI_D2 — **never drive** |

**Build:** `tools/esphome` mounts all of `provisioning/` when run from inside it, so `../epaper-common/` resolves
in the container. Run from the device dir as before (`../../../tools/esphome compile e1001.yaml`).

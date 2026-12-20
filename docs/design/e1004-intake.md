# E1004 intake — reTerminal E1004 (13.3" colour ePaper) as a status panel + picture frame

**Date:** 2026-12-19  **Status:** Status panel BUILT + live on the bench (map + table); key handling needs an instrumented re-test (FOLLOWUPS 2026-12-19).  **Owner:** dev.
**Method:** [DEVICE-INTAKE.md](../DEVICE-INTAKE.md). Sibling of the E1001 ([e1001-capability-roadmap.md](e1001-capability-roadmap.md)).
**Firmware:** [`provisioning/reterminal/e1004/e1004.yaml`](../../provisioning/reterminal/e1004/e1004.yaml), composed from the shared
[`epaper-common/`](../../provisioning/reterminal/epaper-common/README.md) packages.
**Re-check what's claimed live here:** [runbook-device-verification.md → Entry 7](../runbook-device-verification.md).

## Goal and Hugh's scope decisions (2026-12-19)
- **Two jobs:** a home-automation **status display** (D1001-class render) and a **picture frame**.
- **Status mode first.** The picture frame is a later, separate track.
- **The HA server may relay photos, never store them** (clarified 2026-12-19, superseding an earlier misreading):
  "not ready to make the home automation server my fileserver at the same time." The PWA converts each image **in
  the browser** (resize/crop + dither to the 6 inks); the BFF passes the bytes through to the E1004, which keeps
  them on its **microSD card** — the card is the photo library, not the server.
- **Portrait** orientation (the panel's native 1200×1600). **USB wall power** (deep sleep off by default).
- **Keys: the FRONT defines what each key does.** The back buttons duplicate them; their printed labels are not honoured.

## Stage 0 — hardware (schematic-confirmed)
Source: [`docs/hardware/reTerminal_E1004_V1_0_SCH_260105.pdf`](../hardware/reTerminal_E1004_V1_0_SCH_260105.pdf)
(Seeed, CC BY-SA 4.0). Where Seeed's wiki disagrees, **the schematic wins** (noted ⚠).

| Block | Part | Bus / pins | In firmware? |
|---|---|---|---|
| MCU | ESP32-S3R8, 8 MB octal PSRAM, 32 MB flash | — | ✅ (PSRAM required for the ~960 KB framebuffer) |
| ePaper | 13.3" E Ink Spectra 6, **T133A01**, 1200×1600, 6 colours | SPI clk7/mosi9, **dual CS** CS10 + CS1 GPIO2, DC11, RST38, BUSY13 (active-low), EN12; GPIO17/18 = SPI_D2/D3 | ✅ ESPHome `epaper_spi` `Seeed-reTerminal-E1004` (needs ≥ 2026.7) |
| Keys | 3 front **capacitive** (bezel board on J4, 100K pull-ups) + 3 back physical (10K) | **SN74LVC1G08 AND** per pair → GPIO3/4/5 = KEY0/1/2, active-low | ✅ (mapping below) |
| Back-only | BOOT, RESET | not on GPIO3/4/5 | — |
| T&RH | SHT40 @ `0x44` | I2C0 GPIO19/20 | ✅ |
| RTC | **PCF8563** @ `0x51` (⚠ not the E1001's PCF85063T), CR1220 holder | I2C0 | ✅ (`rtc_pcf8563`) |
| Charger | SY6974B @ `0x6B`, INT GPIO47 | **I2C0** via R135/R136 0R (⚠ E1001: I2C1) | ✅ (`charger_i2c: bus_i2c0`) |
| Battery | 5000 mAh 1S Li-ion | ADC GPIO1 (×2 divider), enable GPIO21 | ✅ |
| Status LED | green, via BC817 NPN | GPIO48, **active-high** (⚠ wiki: active-low) | ✅ |
| Buzzer | passive | GPIO45 (strapping pin) | ✅ |
| microSD | 16 GB fitted | SPI shared, CS14, MISO8, DET15, EN16 | ❌ (photo track) |
| Expansion J3 | I2C1 GPIO39/40 (4.7K), UART1 41/42, ADC GPIO6, switched 3V3 via GPIO46 | — | — |
| Mic | **none** on the E1004 | — | — |
| USB-UART | CH340K | UART0 GPIO43/44 | ✅ console |

**Key mapping — verified live 2026-12-19**, one press at a time with Hugh naming each key:

| GPIO | Input | Front (touch) | Back (printed label) |
|---|---|---|---|
| GPIO3 | KEY0 | **right** | "left" |
| GPIO4 | KEY1 | **middle** | "right" |
| GPIO5 | KEY2 | **left** | "refresh" |

## Abilities → conformance ([CONFORMANCE.md](../CONFORMANCE.md))
| Ability | Exercised? | Conformance status |
|---|---|---|
| **A** senses | SHT40 → `home/edge/e1004-bench/sht40/adv` | ⚠ reads **29.7 °C** on the bench while fast-charging — likely self-heating; **not trusted as a room sensor** until checked against a reference. Not in the registry yet (gated). |
| **D** BLE relay | `switchbot_ble`, wall-power-gated (shared with E1001) | Relaying adverts live. No reach census (same gap as the E1001). |
| **E** display | thin renderer of the BFF: `/api/v1/panel/rooms`, `/house`, `/alerts` | ✅ renders server data locally (ADR-0019 tier b). ⚠ `/panel/rooms` is a panel-specific endpoint, which E's SHALL forbids — a **pre-existing E1001 deviation** this inherits; the house map will use the general `/api/v1/rooms`. Manifest-driven UI: not yet (same as the E1001). |
| **F** battery | ADC + SY6974B + four-part policy + loadable profile (shared `power.yaml`) | ⚠ the policy runs, but the **curve is the E1001's v1 as a provisional default** — the E1004 cell is **uncharacterized**, so SoC % is approximate until profiled. |
| **G** clock | PCF8563 + SNTP from `.1.210` (display-only, best-effort) | ✅ SNTP syncs and writes the RTC. ⚠ the RTC reported its **voltage-low flag**; no coin cell visible without opening the case → holdover unproven. Degrades gracefully. |
| **I** OTA | ESPHome OTA, password-protected; safe_mode + bootloader rollback | Same posture as the E1001 (not ADR-0010-signed). Verified: OTA works. |
| **J** comms events | edge power event (`home/edge/<node>/event`) | Same as the E1001. |
| B, C, H, K | — | not exercised. |

## Reuse (Principle 1)
Did **not** fork `e1001.yaml`. Split it verbatim into the shared `epaper-common/` packages (commit `d38e91c`;
E1001 resolved config proven semantically identical, compiles). The E1004 file holds only its hardware deltas,
display + render, and keys. Toolchain: the pinned `ghcr.io/esphome/esphome:2026.12.1` (E1001 stays on its image).

## Verified live (2026-12-19)
- OEM SenseCraft v1.2.2 **backed up**: full 32 MB, 0 unreadable sectors, sha256 alongside — `instance/oem-backups/e1004/`.
- Cable flash + **OTA** over WiFi both work. On the air-gap at `192.168.1.102`, MQTT on the `.1.200` VIP.
- I2C0 scan: `0x44`, `0x51`, `0x6B`; I2C1 empty. PSRAM 8 MB.
- Fetches `/panel/rooms` (11 rooms), `/house`, `/alerts` from ha-2.
- **Full refresh = 31.2 s** (twice). Hugh confirmed all **six colours** render correctly.
- Boot-gate false trip found + fixed (`50d8b11`): it read the charger before its first poll.

## Open items
1. ✅ **Keys** (2026-12-19, `ef4f96f`) — instrumented re-test: no multi-pulse; the reverts were presses made during a ~31 s refresh, queued then drawn. Presses during a refresh are now ignored; keys bound by printed symbol (right arrow next, left arrow prev, refresh = refresh / next photo).
2. **Coin cell** — check when the case is opened after dev.
3. **SHT40 self-heating** — compare against a reference sensor before registering it.
4. **Battery characterization** — profile the 5000 mAh cell (`tools/e1001_profile.py`) and push as data.
5. **Registry/area** — rename `e1004-bench` → `e1004-<area>` and register (gated) once placed.
6. **Compiler warnings** (newer GCC) in the shared JSON lambdas: `-Wformat` + `-Wdangling-reference`.
7. ✅ **E1001 OTA** (2026-12-20, ESPHome 2026.6.5, OTA to `.1.131`): picked up the boot-gate fix (`50d8b11`) and the `/house` 8 kB buffer (`ed5ab38`); verified `scene=Sleep`, 11 rooms, online on USB.
8. ✅ **Photo frame** (2026-12-19/20, `91dc05b` + `85836a5`) — live and verified by Hugh: page 3, PWA 🖼 Photos intake (crop/fit per photo), BFF relay only, SD card is the library. See [e1004-photo-frame.md](e1004-photo-frame.md).

## The house map
The data already exists: `GET /api/v1/rooms` (ADR-0026) returns the canonical room graph — **21 rooms, 20 with
polygons** (`instance/house-geometry.json`), across 4 levels (main floor, outdoor, attic, crawlspace), with
per-room climate + air quality + devices — ~29 KB. It's the same payload the PWA/D1001 maps use, so drawing it
on the E1004 conforms to ability E with **no new server endpoint**. The fit rules (what fits in each room
polygon) are in [map-room-fill.md](map-room-fill.md). Panel-side work: fetch ~29 KB into PSRAM, scale the
polygons to portrait, fill rooms by air-quality/temperature colour (Spectra 6 has the colours), label them.

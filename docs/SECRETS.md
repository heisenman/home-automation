# SECRETS — discovery index (where each secret CLASS lives)

Canonical stores only — **actual values live in gitignored files**, never here. This index tells you where
to look so nobody has to hunt (and so a device is never bricked by a lost credential). Verify a store still
exists before relying on it. Keep this updated when a new secret class appears.

| Class | Canonical store (gitignored) | Contents | Notes |
|---|---|---|---|
| **Edge nodes** (ESP32-C6/S3 native-C) | `instance/node_secrets.enc` (encrypted; master = `instance/.master_pass`) | per-node `cmd_secret` (HMAC) + `mqtt_pass` | Managed by `tools/enroll_node.py`. `secrets.h` is re-emitted per build (gitignored, `edge/<board>/main/secrets.h`) — never the source of truth. **Two copies — .210 and ha-2 — kept identical by `tools/sync_node_secrets.py`** (union both ways, conflicts refused; `enroll_node` runs it automatically; `--check` lists differences by name). |
| **ESPHome devices** | per-project `secrets.yaml` next to the config (gitignored; `.example.yaml` is the committed template) | `wifi_*`, `ota_password`, `fallback_ap_password` | **Levoit purifier:** `provisioning/levoit/secrets.yaml` — its per-unit OTA keys (`ota_password` = levoit-office, `ota_password_c_office` = levoit-c-office) are the **never-open-again keys** (lost once → forced a teardown 2026-07-09; now recorded). **E1001 panel:** `provisioning/reterminal/e1001/secrets.yaml`. **E1004 panel:** `provisioning/reterminal/e1004/secrets.yaml` (WiFi shared with the E1001; its own `ota_password` + `fallback_ap_password`, generated 2026-12-19; plus `photo_token`, the photo-frame upload bearer token, whose canonical copy is `instance/e1004_photo_token` (mode 600) — the BFF pass-through reads that file). |
| **Broker creds** | `instance/mqtt.env` | `HA_MQTT_USER` (`dictator`) + `HA_MQTT_PASS` | Household + ha-2 brokers are `allow_anonymous true` on-LAN today; edge nodes still use per-node creds. |
| **Air-gap router** | `instance/openwrt/airgap_router.env` | `WIFI_PSK` (`autohome_airgap`), regulatory, static-lease MACs (`HA2_MAC`, `BRIDGE_MAC`, `MIDEA_MAC`, `VENSTAR_MAC`) | Substituted into `provisioning/openwrt/etc/config/*` by `router_reconcile.py`. |
| **Midea dehumidifier** | `instance/midea-device.env` | `MIDEA_DEVICE_ID` / `KEY` / `TOKEN` / `IP` | LAN control creds (survive a WiFi change, NOT a factory reset). Synced to ha-2. |
| **Server-side actuators** (`node: server`) | `instance/control_secrets.yaml` (owner-only, on the dictator) | per-device issuer secret | The issuer signs every command with a per-device secret; edge nodes take theirs from `node_secrets.enc`, devices driven by the server (Midea, Levoit, Venstar, host LEDs, **Tasmota smart plugs** since 2026-11-05) from here. A device without one is "unknown-device" (boot warns). For Tasmota plugs it only gates the issuer — Tasmota itself can't verify a signature. Random values; regenerate freely. ha-2 holds the live copy. |
| **Venstar thermostat** | `instance/venstar.env` (owner-only) | `VENSTAR_HOST` / `PROTO` / `USER` / `PASS` / `PIN` | Local-API digest credentials + screen-lock PIN, set on the unit's API menu (ADR-0043). Template: `config-examples/venstar.env.example`. Needed on ha-2 (the driver + bridge run there). |
| **Android app signing** (ADR-0038) | `instance/android-release.keystore` + `instance/android-release.properties` (both `0600`) | release signing key (`ha-shell`, RSA-4096) + its passwords (= master pass) | **BACK THIS UP.** Android refuses to update an installed app whose signature changed, so losing the key forces every phone to uninstall — losing its settings — before it can take an update. v3 signing is enabled, which is the scheme that permits rotation if it ever comes to that. |
| **Master passphrase** | `instance/.master_pass` | unlocks `node_secrets.enc` | Also `$HA_MASTER_PASSPHRASE`. Guard this — it gates the whole edge fleet. |

**Rule (per project directive):** store each secret canonically in its class store above; when a new device/
class is onboarded, add its store here. Env files must be `source`d, not awk/tr-scrubbed (mangles quoted
values). See memory `secrets-canonical-and-documented`.

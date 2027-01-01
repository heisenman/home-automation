# QuinLED An-Penta-Mini — ESPHome light controller

ESP32-C3, 12-48 V, 5 PWM channels (L1/L2 5 A, L3-L5 3 A, positives fused 5 A each). First unit: `light-h-office-overhead`, the
**H office overhead**: a 24 V 96 W driver and one NFLS-VCTH1200 strip (24 V, 2700-6500 K, 71 W per 5 m), cool on L1, warm on L2.

- **Build:** Docker ESPHome on `.210` (`sudo systemctl start docker`, off by default):
  `docker run --rm -u $(id -u):$(id -g) -e HOME=/tmp -v $PWD/provisioning/quinled:/config ghcr.io/esphome/esphome:stable compile light-h-office-overhead.yaml`
- **First flash:** USB-C, `esptool write_flash --erase-all 0x0 .../firmware.factory.bin`. No button needed from the factory firmware;
  if it boot-loops, hold BOOT while plugging in, or jumper B3 to GND.
- **Later updates:** same image with `--network host`, `upload light-h-office-overhead.yaml --device <ip>` (proven 2027-01-01). **Leave it powered for
  over a minute after an update:** restart sooner and ESPHome rolls back to the previous firmware (happened 2027-01-01;
  the boot log says "OTA rollback detected").
- **Factory firmware:** WLED 0.15.0-b4, full 4 MB backup in `instance/oem-backups/an-penta-mini/` (off-git).
- **Control:** `light-h-office-overhead/light/light/command` `{"state":"ON","brightness":0-255,"color_temp":154-370}` (mireds), state on
  `.../state`. State reports cool/warm levels, not a colour temperature.
- **Power-up:** always on at `boot_brightness` (35 % perceived, ~5 % power), 4000 K.
- **Re-check:** `mosquitto_sub -h 192.168.1.200 -t 'light-h-office-overhead/#' -v -W 65`: `status online`, a light state, temperature, WiFi.

**Security once-over:** same standing as the Levoits: plain MQTT on the air-gap broker, so anyone who can publish there can switch it;
the PWA path is admin-gated. Air-gap WiFi only, no web page, no fallback hotspot, OTA behind a per-unit key. Worst case is a light.
**Power:** feed the 24 V driver from a switched or always-live circuit, never from a wall dimmer.

# E1004 photo frame — design

Status: **phase 1 DONE + verified on the glass (Hugh, 2026-12-19: "photos look great, refresh advances through them"; `91dc05b`). Phase 2 (PWA + BFF pass-through) live on ha-2 `85836a5` and verified by Hugh 2026-12-20 ("works well").** Parent: [e1004-intake.md](e1004-intake.md).

## Requirements (Hugh, 2026-12-19)

- **Load photos from a computer onto the E1004's microSD card.** The card is the photo library.
- **The HA server may pass photos through, but must never store them.** In Hugh's words, he's "not ready to make
  the home automation server my fileserver at the same time." The server keeps no copy and no catalogue.
- **The PWA does the conversion** (format + resolution are restricted to what the panel can show), so the
  device only ever receives ready-to-draw images.
- Defaults chosen while Hugh's answers are pending (change freely): **crop to fill** the portrait screen, with a
  per-photo **fit (white borders)** option. Card listing / delete in the PWA = phase 2.

## Shape

```
 browser (PWA)                       ha-2 BFF                         E1004 (air-gap .1.102)
 ─────────────                       ────────                         ──────────────────────
 pick photo → resize/crop →          POST /api/v1/e1004/photos        HTTP PUT /photos/<name>.bmp
 tone → dither to 6 inks →  ──────▶  streams the body through  ──────▶ (token) → write to SD
 preview (measured inks) →           (no disk write, no copy)          photo page draws BMP from SD
 4-bit BMP (~960 KB)
```

## File format on the card

**4-bit indexed BMP, 1200×1600, portrait, 6 palette entries** (`/sdcard/photos/<name>.bmp`, 960 078 bytes).
- Palette entries are the **pure** RGB primaries of the six inks (black, white, red, yellow, blue, green),
  so the `epaper_spi` T133A01 driver's `color_to_index()` maps each one exactly; no further colour work on the device.
- Still a normal picture file: any computer can open it to see what's on the card.
- Device draw = read the header's pixel offset, read rows bottom-up, one `draw_pixel_at` per pixel. No decoder.
- Why not JPEG/PNG on the card: on-device decode + dither of 1200×1600 on an S3 is slow and memory-hungry, and
  the browser can do better dithering with a live preview.

## Conversion (browser, `server/web/photo_convert.js`, pure ES module)

1. **Resize:** cover-crop (default) or fit, to 1200×1600; landscape photos are cropped/fitted into portrait.
2. **Tone:** saturation boost + S-curve with highlight compression (the panel's white is a light grey and its
   colours are dark, so a straight map looks washed out and muddy).
3. **Dither:** serpentine Floyd–Steinberg against the **measured** ink colours, output = palette index.
4. **Preview:** render the indices with the measured colours, which approximates the glass.

Starting values, **to be tuned on our glass** with Hugh (they come from someone else's Spectra 6 photo frame,
measured from photographs, not a colorimeter, and possibly on a different panel):

| Ink | Measured RGB | Source |
|---|---|---|
| black | 2, 2, 2 | aitjcize/esp32-photoframe `docs/MEASURED_PALETTE.md` |
| white | 179, 182, 171 | 〃 |
| yellow | 201, 184, 0 | 〃 |
| red | 117, 10, 0 | 〃 |
| blue | 0, 47, 107 | 〃 |
| green | 33, 69, 40 | 〃 |

Tone defaults from the same source: S-curve strength 0.9, highlight compress 1.7, midpoint 0.5, saturation 1.2.

## Modules (decomposition, ADR-0020 / Principle 3)

| # | Module | Where | Phase |
|---|---|---|---|
| 1 | Converter (resize, tone, dither, preview, BMP encode) — one implementation, used by the PWA and the CLI | `server/web/photo_convert.js` | 1 |
| 2 | CLI harness for the converter (bench/test; node) | `tools/e1004_photo/convert.mjs` | 1 |
| 3 | SD card over **shared SPI** — extend `ha_sdcard` with an SDSPI mode (the E1004's card shares the display bus: CS14, MISO8, EN16, DET15) rather than fork it | `firmware/components/ha_sdcard` | 1 |
| 4 | ESPHome component `e1004_photos`: mount (via `ha_sdcard`), token-gated HTTP upload/list/delete, `draw_bmp4()` | `provisioning/reterminal/epaper-common/components/e1004_photos` | 1 |
| 5 | Photo page in `e1004.yaml` (page 3; rotation interval as a runtime number) | `provisioning/reterminal/e1004/` | 1 |
| 6 | BFF pass-through routes (upload, list, delete), streaming, no disk write | `server/api/` | 2 |
| 7 | PWA photo page (pick, crop/fit, preview, upload, card list) | `server/web/` | 2 |

Phase 1 is proven end to end by converting the two test photos with the CLI and uploading them from `.210`
straight to the device; phase 2 puts the BFF and PWA in front.

## Reuse (ADR-0025)

- `ha_sdcard` (D1001) — reused and extended (SDSPI mode); its SDMMC/LDO path is P4-only.
- `cmd/fs` / `fs_ops` (D1001 SD read/write over MQTT) — not reused: it is an IDF-firmware MQTT handler; the
  E1004 is ESPHome and a 960 KB file wants HTTP streaming, not MQTT chunks. Same idea (named-file put/list/delete).
- ESPHome 2026.12's `storage`/`filesystem` components have no SD block device yet (RAM disk only), and its IDF
  build excludes fatfs/sdmmc by default → the component calls `esp32.require_fatfs()` and re-includes sdmmc.
- `epaper_spi` T133A01 driver — drawing uses the public `draw_pixel_at`; no driver changes.

## Conformance (docs/CONFORMANCE.md)

The E1004 gains an ability: **stores user content pushed to it.** It is not an enrolled signing node (C does not
bind — same as the D1001), and a photo is not actuation (B does not bind). Still:
- The upload endpoint **SHALL** require a bearer token (secret in `instance/`, indexed in `docs/SECRETS.md`,
  compiled in from `secrets.yaml`, never in git or logs), and accept only `.bmp` names matching `[A-Za-z0-9_-]{1,40}`
  (no paths), with a size cap.
- The BFF routes are admin-gated like other device-admin routes, and stream without writing to disk.
- Security once-over before phase 2 ships.

## Open

- Palette/tone: the published starting values looked great on our glass with both test photos — keep unless a photo shows a problem.
- Hugh's answers: crop vs fit default; card listing/delete in the PWA (assumed yes, phase 2).
- ✅ Rotation (2026-12-20, Catherine via Hugh: the flashing ~31 s change is unpleasant to watch): **once a day at 02:00 local**
  (`Photo Change Hour` number, persisted; needs a valid clock, else it never changes by itself). Refresh key / PWA
  "Show now" still change it on demand. The page (map / rooms / photo) now persists across reboots.
- After a reboot the photo list restarts at the first name (alphabetical) — persist the current photo if that matters.

## Phase 1 learnings (gotchas)

- ESPHome 2026.12 builds IDF with **fatfs/sdmmc excluded, VFS dir ops disabled and FAT 8.3-only** — a component needs
  `esp32.require_fatfs()`, `esp32.require_vfs_dir()` (else `rename`/`unlink`/`mkdir`/`opendir` fail with ENOSYS while
  `fopen`/`fwrite` work — misleading) and `CONFIG_FATFS_LFN_HEAP`.
- `web_server_idf` registers only GET/POST/OPTIONS, and only sends status 200 204 400 401 403 404 409 422 503 —
  anything else goes out as **500** with your body.
- A raw (non-form) POST body reaches a custom handler in chunks via `handleBody`, then `handleRequest`.
- Card detect GPIO15 reads 0 with a card fitted (active-low, verified live); power EN GPIO16 is active-high.
- Upload ≈ 4.7 s per photo from `.210`; the card is written only while the display is idle.

## Phase 2 — built 2026-12-19

- **BFF** `server/api/e1004_photos.py` (mounted with the control plane, admin-gated): `GET /api/v1/e1004/photos`,
  `GET …/thumb?name=`, `POST …?name=` (raw BMP body), `POST …/delete?name=`, `POST …/show?name=`. Upload body is
  read with a hard bound (exactly one photo) into request memory, relayed, dropped. Panel URL: `HA_E1004_URL`,
  default `http://192.168.1.102`. Token: `instance/e1004_photo_token` (must exist on the BFF host).
- **Panel** adds `GET /photos/thumb` (300×400 indices, every 4th pixel/row, ~1.5 s; rows read forward — reading
  them backwards walked the FAT chain each seek, 9 s) and `POST /photos/show` (select + jump to the photo page).
- **PWA** `server/web/photos.js` (🖼 Photos, admin): pick → both conversions previewed side by side in the measured
  inks → choose crop/fit (Hugh: decide per photo at intake) → name → upload (+ optional show now). Card list with
  thumbnails (fetched one at a time — the panel's httpd is single-threaded), Show now, Delete (confirm).

### Security once-over (2026-12-19)

| Surface | Check | Result |
|---|---|---|
| Panel HTTP API | every route needs the Bearer token; constant-time compare; token compiled from git-ignored secrets | ✅ (401 verified) |
| Panel file names | `[A-Za-z0-9_-]{1,40}` only, fixed dir + `.bmp` — no paths, no traversal | ✅ (`../x` → 400 verified) |
| Panel upload | exact size + BMP header (1200×1600, 4 bpp) checked before anything touches the card; PSRAM-bounded | ✅ |
| Panel extras | only `web_server_base` is loaded (no `web_server` UI, no web OTA, no captive portal); origin guard on | ✅ |
| BFF routes | admin-gated (same gate as device admin); name validated before relaying; panel URL not user-controlled (no SSRF) | ✅ |
| BFF storage | body bounded to one photo, never written/logged/cached; responses `Cache-Control: no-store` | ✅ |
| Transport | panel leg is plain HTTP on the WPA2 air-gap (token visible to anyone already on that network) — same posture as the ESPHome OTA password there | accepted (air-gap) |
| Residual | a job that times out (> 60 s waiting for an idle display) could, in theory, run late while the next upload refills the PSRAM buffer | low; not reachable in practice (refresh ≈ 31 s) — revisit if it ever logs a timeout |

# Follow-ups & clarifications for Hugh

> **🔵 2026-07-09 — AUTHORITATIVE air-gap/migration state lives in
> [`docs/airgap/MIGRATION-DESIGN-LOG.md`](airgap/MIGRATION-DESIGN-LOG.md) → "✅ VERIFIED CURRENT STATE".**
> Any migration/device-state claim in the dated checkpoints BELOW predates the air-gap live deployment
> (2026-07-08+) and is HISTORICAL — do not plan from it. In particular the `.210 ↔ .245` warm-standby framing
> is superseded: the real cluster is **.210 (dev/bridge) ↔ ha-2 (air-gap dictator)**. Verify state live/`git`,
> not from these notes (they are suspect leads).

## ✅ 2027-01-01 — H office overhead light (`light_h_office_overhead`): QuinLED An-Penta-Mini on ha-2 + PWA

- Tunable-white strip, ESPHome node `light-h-office-overhead`; [provisioning/quinled/README.md](../provisioning/quinled/README.md).
  Cool/warm/full/off/power-up level confirmed on the strip by Hugh. Re-check: runbook Entry 10.
- No new service: `ha-levoit-bridge` carries ESPHome lights too; new trait `color_temp`.
- **Open:** not in the `.210` standby's registry (like the Lotus dimmer), so no control of it during a failover; adopting one
  from the PWA "Standby hardware" list isn't built (registered by hand).
- **Installed 2027-01-01, on the Lotus dimmer's circuit for now** (`light_h_office`, kept at 100 %). Tested there: power-up at 35 %,
  then 60/100/35 % acked with no dropout; the driver buzzes when dimmed, faint at 100 %. **Driver = DiodeDrive DVPL-96W-24V,
  which the maker lists as NOT dimmable** (superbrightleds.com/dvpl-xw-24v; the triac version is DVPL-96W-24VT). Not for regular
  use on the dimmer: leave it switched off there until the swap. No long full-power heat check reported.
- **Open (Hugh):** swap the Lotus for the old standard switch. Then retire `light_h_office` on ha-2 (`control.yaml`,
  `tuya-devices.yaml`, its line in `control_secrets.yaml`), which also retires its command secret (exposed in a session log
  2027-01-01, so rotate it if the dimmer stays). `ha-tuya-bridge` then has no device. Keep the DHCP lease only if the dimmer is reused.

## ✅ 2027-01-01 — `.210`'s copy of the ha-2 archive is complete again (`d6aad30`)

- `ha-ag-reconcile-parquet` had copied nothing since at least 2026-11-17 (probably since the 2026-07-10 port-47222 lock):
  `reconcile-agent.sh` refused `=` in paths and the job logged that as ok. `.210` was ~6.5M rows short of ha-2.
- Fixed: `=` allowed; failed copies/merges retry, then fail the unit; the supervisor alerts on a failed `oneshot`; the merge
  runs one device at a time (December peaks at ~2.6 GB; the old whole-month query needed >10 GB and died).
- Verified: 12/12 months, 0 failures, every month on `.210` >= ha-2. Re-check: `journalctl -u ha-ag-reconcile-parquet -n 15`.
- **Open:** `.210` holds 18,460 rows ha-2 lacks (mostly July and September; part of July is `gas_standby`). Not pushed: some may be
  deliberate purges on ha-2. The phone alert for a failed pull has not been triggered for real.
- **Open:** delete `~/ha-airgap-standby/instance/db/parquet.bak-pre-pull-20270101` (481 MB) once happy.
- ✅ `cluster-doctor.sh` now checks ha-2 ⇄ `.210` by default (`--household` = `.210` ⇄ `.245`); the drill passes its own pair. Its
  archive gate was being skipped as a WARN on large archives (progress bar in the output): fixed, and unreadable is now a FAIL.

## ✅ 2026-12-25 — Zigbee coordinator LIVE on ha-2, no devices yet (ADR-0045)

- `ha-zigbee2mqtt` runs and starts at boot; channel 25, joining closed. Re-check: runbook Entry 9.
- It failed every restart on the first USB port, then passed 6/6 after a replug into another. Port or power cycle: unknown.
  Watch for a repeat, especially after an ha-2 reboot (not tested).
- **Open:** add the unit to the required-services manifest (needs its own role: only the box with the dongle runs it).
- **When the Inovelli Blue (VZM31-SN) arrives:** pair it, then write the Zigbee → canonical bridge + control driver + PWA.
- **Open:** add `instance/zigbee2mqtt/` to `provisioning/airgap/sneakernet/backup.sh`; USB extension for the dongle.
- QuinLED An-Penta-Mini: see the 2027-01-01 entry.

## ✅ 2026-12-23 — Lotus dimmer `light_h_office` LIVE on ha-2 (ADR-0044)

- Air-gap `192.168.1.112` (static lease), `ha-tuya-bridge` installed on ha-2; on/off and brightness verified through
  the ha-2 API with device readback (0.1–0.5 s); Hugh: "looks good" apart from the flicker. Re-check: runbook Entry 8.
- **Pairing method that worked:** activation needs internet, so pair to a phone hotspot with the air-gap SSID + password.
  The dimmer prefers the real AP, so first ban it there: `ubus call hostapd.phy1-ap0 del_client` with `ban_time` (ms;
  self-expiring, 0 clears). Fetch the key (`tools/tuya_key_fetch.py USER_CODE --web 192.168.0.210:8899`), then hotspot off.
- **Open:** long-run behaviour with no internet (watch for drops); a ~1–2 s flicker at every
  level is the dimmer + fixture pairing (a plain switch is steady), Hugh is living with it; no light control from the
  .210 standby in a failover (its registry has no entry); revoke the Home Assistant link in Smart Life.

## 🟡 2026-12-19 — reTerminal E1004 status panel: built, keys fixed; photo frame DONE + verified; next = placement/rename

Bench unit `e1004-bench` on `.210` USB (air-gap `192.168.1.102`). Full record: [design/e1004-intake.md](design/e1004-intake.md);
re-check: [runbook Entry 7](runbook-device-verification.md).
- **Shipped + verified live (Hugh looked at the glass):** OEM backup (`instance/oem-backups/e1004/`); shared
  `provisioning/reterminal/epaper-common/` packages (E1001 proven unchanged, `d38e91c`); boot-gate fix (`50d8b11`);
  page 1 house map (AQ fill: Fair yellow / Poor red, name + °F + RH with fit ladder) and page 2 room table (`7170293`).
  Redraw policy: check every 10 s, redraw on visible change at most every 15 min (MQTT `Redraw Gap`).
- **✅ Keys resolved (2026-12-19 PM, instrumented one-press re-test with Hugh):** every press was one clean edge pair
  (no multi-pulse). The morning "reverts" were presses made DURING a ~31 s refresh: queued, then drawn ~30 s later.
  Fix: presses during a refresh are now ignored (`key_accept`). Keys rebound by printed symbol: GPIO3 right arrow =
  next, GPIO4 left arrow = prev, GPIO5 refresh = fetch+redraw. Key logging stays on (debug topic, tag `key`).
- **✅ Photo frame phase 1 (2026-12-19, `91dc05b`):** SD over the shared SPI bus, token-gated upload, page 3 = photo,
  refresh = next photo. Both test photos uploaded from `.210` and verified on the glass by Hugh.
- **✅ Photo frame phase 2 built + live on ha-2 (2026-12-19, `85836a5`):** PWA 🖼 Photos (admin) — per-photo crop/fit
  preview at intake, upload, card list with thumbnails, Show now, Delete; BFF relays only (no copy). Token on ha-2 at
  `instance/e1004_photo_token`. Security once-over in the design doc.
- **✅ PWA photo page verified by Hugh (2026-12-20):** photos added + selected from his browser, "works well"; card now
  holds 4 photos; no photo file on ha-2.
- **✅ Low battery + single boot draw (2026-12-21):** CHARGE ME once, then dark + silent until powered; one draw per boot, after
  the card / full fetch is ready. Verified live with `Test PP Floor` (simulated cell; not yet a real drain). Shared `power.yaml` /
  `buzzer.yaml` changed: the E1001 builds with them but has NOT been flashed with them.
- **🟡 Battery mode + power switches built (2026-12-23, [design/e1004-power.md](design/e1004-power.md)):** sleeps on battery,
  BLE / WiFi power save / log level / room sensor switchable, photo persists. Simulated on USB only. NEXT: unplugged
  measurement with `tools/e1004_battlog.sh` (recorder unit `e1004-battlog` on `.210`, transient: gone after a reboot),
  then real currents with a USB power meter (Hugh getting one). Key-wake on battery not yet tried by hand.
- **Next (when Hugh's ready):** panel placement + rename `e1004-bench` → `e1004-<area>` (update `HA_E1004_URL` if its IP
  changes); lower-priority items below.
- **Open, lower priority:** coin cell unknown (don't open the case during dev); SHT40 reads ~29.7 °C (self-heat?);
  battery curve is the E1001's as a placeholder; new-GCC `-Wformat`/`-Wdangling-reference` in the shared JSON
  lambdas; E1001 OTA'd 2026-12-20 with the boot-gate + /house fixes (done); photo frame DONE (see above)
  register/rename once placed (gated).

## 🔴 2026-11-23 — air-gap standby falsely promotes and fences ha-2's controller (FIX LIVE 2026-12-23, watching)

- **Symptom:** .210's air-gap keepalived instance (`HA_DICTATOR_AIRGAP`, wlp2s0, priority 100) misses > 3.6 s of
  ha-2's VRRP adverts, enters MASTER for under a second, and `notify.sh` fences ha-2 (`systemctl stop
  ha-controller`). ha-2's healer restarts it 5–20 s later. Promotions (UTC): 11-14 13:01, 11-19 15:57, 11-20 14:13,
  11-22 01:28 and five 13:23–14:03, 11-23 nine 06:28–12:44. All of 11-22/23 sit on one 5-min beat that drifts
  ~1 s/hour.
- **Ruled out:** ha-2 (wired, nothing logged before a blip); the router's clock or cron (NTP-synced, one hourly job);
  a WiFi scan on .210 (scan cache holds only the AP; no network manager; `iw event` silent); group-key rekey
  (not configured, so daily); the latency guard (reads only).
- **Open:** .210's MT7922 has power save ON (DTIM 2); the link is nearly idle (a unicast frame every ~3 s).
  Lead: group-frame delivery to a dozing client. Not shown yet.
- **Capture running:** `tools/vrrp_advert_watch.py` as transient unit `diag-vrrp-advert-watch` on .210 →
  `instance/vrrp-advert-watch.log` (per-second unicast/broadcast/multicast counts around each advert gap > 1.5 s),
  plus `diag-iw-event` → `instance/vrrp-iw-event.log`. Transient: a reboot drops them; restart per the tool's
  docstring. Hugh: find the cause, no bandage (no timer change until then).
- **Also check:** whether .210's `ha-ag-controller` commands anything in its ~4 s as master. (11-23: no rule
  commands; it did try night-mode LED commands at two promotions.)
- **Capture, first 13 h (11-23 15:27 → 11-24 04:20 UTC):** 64 advert gaps > 1.5 s, almost all a single missed
  advert (~2.0 s). One promotion, 16:09:10 UTC, still on the 5-min beat. Nothing on .210 or ha-2 logged before it.
  Adverts stopped for 3.6 s and no unicast arrived either, but at idle unicast only comes every ~3 s anyway, so this
  doesn't separate "multicast lost" from "radio deaf".
- **Second mechanism found:** ha-2's reconcile pull (4 ssh sessions into .210 every ~15 min 18 s) sends a bulk
  burst over the WiFi leg (~3,800 unicast frames/s, 1,400–2,300 tx retries/s). Adverts were lost during two of the
  bursts: 3.0 s at 17:31:29 and 2.9 s at 21:52:03, just short of the 3.6 s master-down. This mechanism doesn't
  explain the 5-min beat.
- **Not related:** the router log shows the Midea (2.4 GHz, `.1.119`) reconnecting every 3 min. .210 is on the
  5 GHz radio (ch 153, not DFS).
- **A/B running:** power save turned OFF on wlp2s0 at 11-24 04:20:36 UTC (`iw dev wlp2s0 set power_save off`;
  runtime only, a reboot restores it ON). Compare the rate of single-advert gaps outside reconcile bursts (baseline
  ~5/h) and promotions. If they vanish, power save is the mechanism and the fix is to make it persistent. If they
  don't, power save is exonerated and the next suspect is the router side (capture `logread -f` there).
- **A/B, first 11.5 h with power save off (to 11-24 15:54 UTC):** 0 promotions. 32 gaps (~2.8/h vs ~4.8/h), all
  exactly 2.00 s, where before they ranged 1.8–2.9 s (the jitter was the dozing client's DTIM buffering). One
  3.0 s gap, at 14:08:44, fell inside a reconcile burst again. The leftover single misses look like plain frame
  loss: 802.11 multicast has no ACK or retry, so a lost advert stays lost.
- **Candidate fix for Hugh (not applied):** give the air-gap VRRP instance `unicast_peer` adverts, which 802.11
  ACKs and retries. That addresses all three mechanisms (power save, burst contention, no multicast retry). Keep the
  A/B running a few more days first for the promotion rate.
- **2026-12-23: it came back, and the fix is live.** A .210 reboot (12-23 03:38 UTC) had power save back ON; 8 false
  promotions 07:31-15:43 UTC (also 7 on 11-29, 3 on 12-17; none while power save was off 11-24 -> 11-26). Hugh approved:
  (1) `airgap-bridge-up.sh` turns power save off at every start (verified across a bridge restart); (2) unicast
  adverts both ways (`failover/README.md`), verified arriving 1/s at .210 as unicast. Not proven which mechanism caused
  today's. Backups: `/etc/keepalived/keepalived.conf.bak-unicast-*` on both boxes.
- **Open:** capture `diag-vrrp-advert-watch` runs again since 15:51:35 UTC: expect ~0 gaps and 0 promotions over a week.
  Live failover drill (`failover-drill.sh --run --airgap`) not run since the change; needs Hugh's OK + a window.
  `ha-api` on ha-2 hung on stop for 90 s when the keepalived reload restarted it (SIGKILL). .210's standby controller
  can't drive the Midea: `venv/bin/midea-beautiful-air-cli` is missing in `~/ha-airgap-standby`.

## ✅ 2026-12-06 — H bed: replace `hbed_c6` (BME680) with the spare SGP41 `sgp41_stdby1` (Hugh)

Step 1 ✅ (dev2, ~20:58 PST): the spare on .210's USB was the board listed as `sgp40_stdby2`, already announcing as
`sgp41_stdby1` on v27. It's re-flashed with the PWA flasher's code path (`edge_flash.flash_node`): generic v30,
gas `sgp41`, the `prod` profile, back online on ha-2 and unclaimed. Manifest entry added; runbook Entry 6.
**Hugh does the rest through the PWA** (plus the physical moves):
1. Place it in H bed beside `hbed_c6`; run both for at least 24 h (the SGP41 learns its baseline).
2. Adopt it in the PWA's Standby hardware intake → H bed (expect `gas_h_bed_sgp41`); then sync the node LUT to
   .210 (`tools/sync_node_secrets.py`).
3. Move history recovery off `hbed_c6`: `instance/backfill-routes.yaml` routes 5 meters (meter_pro_h_bed,
   meter_h_bed_closet, meter_attic, meter_master_bath, meter_h_bathroom) through it. **Gap: there is no PWA control
   for these routes**, so if they move with no PWA path, it's a file edit. Open.
4. Retire `hbed_c6` by relocating `gas_hbed` to standby (the PWA relocate), then unplug it. H bed's AQ then
   switches source BME → SGP41 and will likely read worse (more sensitive), as in h_office and the mech closet.
- Hugh (21:05): **retire** `hbed_c6` + its BME680 for now (may repurpose); the SGP41 is the better sensor, and
  something on that board (C6 or BME) makes a coil whine.
- **Progress 21:05 PST:** placed in H bed and adopted via the PWA as **`gas_h_bed`** (h_bed, recording from 05:05Z);
  node LUT synced to .210 (22/22). Pre-adoption readings from the desk (04:54–05:04Z) sit in quarantine as
  `SGP41_STDBY1-GAS`; purge them, don't merge (they're not H bed air). In a 65 s sample it hears 4 of the 5 route
  meters (all but meter_master_bath, a slow advertiser): re-sample longer and test a recovery per meter before
  moving the routes.
- The broker still holds a stale retained `home/edge/sgp40_stdby2/{hello,status}` (same board, old name):
  clearing it was left for Hugh.
- **12-08 check-in (dev2, ~08:45 PST):** `gas_h_bed` healthy (~70 k rows/24 h, VOC + NOx; tc index 49 % into its
  3-day learn). The old `gas_hbed` BME's T/RH read ~29 °C / 27 % (self-heated), unused. Only `backfill-routes.yaml`
  still names `hbed_c6`. 5 min listen: `sgp41_stdby1` hears every meter `hbed_c6` does plus meter_pro_h_bed and
  meter_h_bathroom; **neither** hears meter_master_bath (relayed by s3-crawlspace + sgp41_stdby2). Test pulls:
  meter_h_bed_closet 3274 / meter_attic 2964 / meter_h_bathroom 2806 rows via `sgp41_stdby1` ✅; meter_master_bath
  via s3-crawlspace 49 notifs ✅; **meter_pro_h_bed returns nothing via EITHER node** (last good pull 11-13 via
  hbed_c6; the 11-29 gap-watcher pull also empty) — pre-existing, separate follow-up. Planned route edit (4 →
  sgp41_stdby1, master_bath → s3-crawlspace, meter_pro_h_bed → sgp41_stdby1 with a note; backup
  `backfill-routes.yaml.pre-2026-12-08.bak`) was blocked by the auto-mode classifier → awaiting Hugh's OK.
  Then Hugh relocates `gas_hbed` to standby in the PWA and unplugs.
- **12-08 evening: routes moved** (Hugh OK'd): ha-2 `instance/backfill-routes.yaml` names no `hbed_c6` (backup
  `.pre-2026-12-08.bak`; YAML parses; gap_watcher dry-run clean); .210's copy mirrored. **Both sensors are in the
  hallway** while H bed's paint cures. The reach and pull tests above were done there. **Weekend (Hugh):** move both
  back into H bed. Then re-check `sgp41_stdby1`'s reach from inside the room (5 min listen + one pull for
  closet/attic/h_bathroom) and move any meter it lost. Then do the full switchover: relocate `gas_hbed` → standby
  in the PWA, and unplug `hbed_c6`.
- **12-13 evening — in-room ✅ (dev2):** both sensors are back in H bed, and Hugh moved the **external antenna** to
  `sgp41_stdby1`. The old `hbed_c6` went offline (its Wi-Fi died without the antenna) and Hugh is removing it to the
  testbed. In a 5 min listen, `sgp41_stdby1` hears all 5 route meters (incl. master_bath) plus 13 more devices.
  Test pulls all OK: closet 18, attic 17, h_bathroom 17 notifs (3250 rows), master_bath 17 notifs (3302 rows),
  **meter_pro_h_bed 2254 rows**. That pull had failed since ~11-29, so the missing antenna was the cause. The route
  comment is updated (ha-2 + .210 copy); master_bath stays on s3-crawlspace (both work). **Left (Hugh, PWA):**
  relocate `gas_hbed` → standby. Then close this entry; clear the stale retained `sgp40_stdby2` topics and the
  quarantined desk readings when convenient. Lesson: C6 nodes need the external antenna for Wi-Fi and for BLE GATT
  reach.
- **✅ 12-13 18:42 PST — retired:** `gas_hbed` is marked **Retired** via the PWA meta API (`PUT /api/v1/devices/gas_hbed/meta`
  `{retired:true}`; the PWA has no area-move-to-standby, since `staging` isn't a canonical area). Fix @6b37d4e (deployed):
  ha-recording-watch now skips PWA-retired devices (control.db `device_meta.retired`); before, gas_hbed would have
  sat in the digest as broken for 7 days. Verified: roster 44, ok=43, gas_hbed gone. History stays in h_bed.
  Still open, low priority, each needs Hugh's OK: purge the quarantined `SGP41_STDBY1-GAS` desk readings; clear the
  stale retained `home/edge/sgp40_stdby2/*`.
- Minor (12-08): `ha-gas-quality-sampler` hits `database is locked` while the 18:00 PST compactor writes (2 lost
  1-min samples/night). Fix: a sqlite busy timeout in the sampler. Not urgent.

## 🟡 2026-12-01 evening — Midea parked at 85 % on every off; RH tiers force the dehumidifiers on (0bb5bae, Hugh)

The law held the Midea off at 46–47 % (the ERV's estimated drying "covered" the need while RH rose), and the Midea,
left in Set mode at target 35 % on a sensor reading ~10 points low, cycled itself. Now every off parks it at 85 %
(verified live 21:42 PST: mode Set, target 85), and `rh.force_1` / `rh.force_2` force the Midea / Aprilaire on above
the top; Hugh set them to +1 / +2 (47 / 48 %). Forced runs carry on to the stop (42 %), both units (Hugh: "this is
good"). **Open checks:** the first forced start at 47 % runs to 42 %; Midea compressor runs (study_midea outlet
≥ 1.5 °C over inlet) only line up with law `ok` rows (runbook Entry 4f).
**12-03 check-in:** compressor ran only 03:50–04:39 PST, inside the law's 03:49–04:37 run (46 → 42, carried to the stop),
none between: the park holds. RH never reached 47 since, so the first forced start is still to see. **12-05: ✅ seen** — 12-03 12:07 PST tier 1 forced the Midea at 47, RH still rose to 48 and tier 2 forced the Aprilaire at 12:12; both ran to 42 (13:07). Every compressor run 12-03 → 12-05 sits inside a law run. Compactors 1.1–1.4 GB nightly, no failover. Compactors
✅: ha-2 12-02 18:00 PST 51 s / 1.1 GB peak (was 14.7 GB), no keepalived BACKUP; .210 standby 19:00 1.2 GB.

## 🟡 2026-12-02 — ha-2 failed over to .210 for ~70 s at 18:01 PST on 11-28, 11-30, 12-01: the compactor's memory (Hugh)

Hugh: "I just saw the house go offline." The daily `ha-compactor` (18:00 PST) loaded the whole month's parquet into
Arrow to merge one day: November reached 31 M rows; the run peaked at 14.7 GB of ha-2's 16 GB, swap peak rising
nightly since 11-19 (1.2 → 10.7 GB). The thrash failed keepalived's `chk_dictator`, so .210 took the VIP until it
passed again. It also rewrote each month IN PLACE (a kill mid-write would tear the month). 12-01's run wrote every
partition and pruned hot.db, then failed at `latest_cache.prune` ("database is locked", 5 s default) — cosmetic,
retried next run. **Fixed (9736722, then the streaming rework):** memory is bounded by the day being compacted,
never the month: rows leave hot.db a month at a time in 100k-row batches straight into Arrow; re-deliveries are found by
reading only the archived row groups whose ts range overlaps them; the month is rewritten one row group at a time with
the new rows spliced in, to `.tmp` then `os.replace`; 60 s sqlite busy timeout; no DuckDB in the merge (its ORDER BY
spilled 6.4 GB and still ran out under a 2 GB cap). Bench on .210, ha-2's real November (31,012,823 rows) + 2 M new
(half re-deliveries): 50 s, ≈ 1.1 GB, every original row unchanged, sorted, no duplicate keys. **The .210 standby
(`ha-ag-compactor`, ~/ha-airgap-standby, 245 commits behind) had failed every night since ~11-24** (10.8 GB + 10.4 GB
swap, then DuckDB spilling to a read-only `.tmp`); its hot.db held 9.2 M rows. The new compactor.py was copied into
that checkout (old file: `instance/compactor.py.pre-2026-12-02.bak` there) and run 12-01 18:26 PST: 9,221,170 rows in
3.7 min, 4.2 GB peak, no swap, Nov archive current. **Open:** confirm ha-2's 12-02 18:00 run (`journalctl -u
ha-compactor` memory peak; no keepalived BACKUP on ha-2) and the standby's 19:00 run. Separately: 11-20 06:23 and 11-26 13:03 PST keepalived flaps, cause not
yet looked at.

## 🟡 2026-11-27 — Law live on every device since 11-26 10:33 PST; drying now runs past the RH band's bottom (Hugh)

Hugh put every device on Law on 11-26 (with a Night 21:00–06:00 goal schedule). First 9 h on Law: about 700
decisions per device, 0 errors or stale decisions, no holds. The thermostat was written to 70/74 °F. The ERV and
purifiers ran one level above their own rules: the house AQ was below the floor of 80 (67–79) and stayed in the ±5
hold. The one problem: the Midea short-cycled (6 runs of 16–27 min) because the law stopped drying at the band's
middle. Fixed: drying now runs to `rh.min − rh.dry_past` (1 → 42 %), and the need is still sized as before
(docs/design/unified-control-law.md, the 11-27 note). **Open:** verify on the next humid spell that the Midea runs
46 → 42 % in one go with the Aprilaire off. Re-check: control_log for `dehumidifier_living_room` acted rows (runbook
Entry 4c). **11-27 morning check:** Night schedule seen live both ways (21:00 → 68/72, 06:00 → 70/74 °F). Midea long runs seen:
20:13–21:08 and 04:27–05:53 PST, each 46 → 42 % (a tank-full interlock 21:09–21:30, then cleared). Bug fixed the same
morning: at 06:00 the temperature term ran the Midea as a heater and then switched the ERV off below the AQ floor
(design doc, 11-27 note). Purifiers followed the ERV's AQ (mean of 4 rooms), not their own — overnight c_bed (room 68)
dropped to speed 1 where its own rule says 2. Fixed (Hugh: per room): each purifier uses its card's sensor. Thermostat: the goals are now explicit heat-to / cool-to, written as
set by the thermostat's own reading (Hugh). The hall-vs-rooms offset (live 08:23 to that change) is kept as an
option, off by default. **12-01 check (11-29 07:30 → 12-01 07:30 PST):** 0 errors; Night schedule 4/4; the furnace never
ran at night (rooms 68.5–70.0 by 05:00). AQ dips to 18–28 in the evenings = interior painting (Hugh), not a fault.
Midea short-cycled whenever the ERV was on high (the ERV's estimated drying ended runs early) — fixed 12-01: a run in
progress carries on to the stop (design doc, 12-01 note). **Open:** next ERV-on-high humid evening, confirm one
Midea run 46 → 42 % (runbook Entry 4c). Purifier PM2.5 reading 983 (invalid) is now seen on c_bed too, not only
living_room; display only, control uses the room gas sensors.

## 🟡 2026-11-26 — unified law L4 back end built; nothing enrolled `law` yet (Hugh)

- **Built:** enrolment `law` for every law device (ERV, both dehumidifiers, purifiers, thermostat), the controller
  hook, the stale fallback, and the thermostat setpoint hold (unified-control-law.md "As built (L4 back end)"). The
  RH band-top edge is fixed: drying starts at ≥ top, like the rules (11-26 05:12 Midea split).
- **Shadow, 11-21 17:40 → 11-26 05:20 (1,200 ticks):** Aprilaire 100 %, Midea 1198/1200 (the edge, now fixed),
  ERV 98 % (law one level lower inside the ±5 AQ hold), purifiers 74/83 % (no PM model). `purifier_c_bed` read 0
  throughout: its policy is `enabled: false` (manual), and it never came back after a brownout; Hugh turned it on 11-26.
- **PWA built (same day):** ⚖ Comfort = goals + schedules + per-device Manual / Own / Law, holds ("Resume law",
  thermostat wall sets recorded), Manual devices restored after a power cut (runbook 4d). Unproven live: the restore
  needs a real power blip (test: power-cycle a Manual purifier at its plug); wall-set detection needs the thermostat
  on Law.
- **Next (Hugh):** flip the ERV to Law from the panel. Dehumidifiers after a few real drying events agree;
  purifiers wait for a PM model.

## 🟡 2026-11-12 — study rotation + unified law (shadow) running; open items (Hugh)

- **Running:** study Phase 3 rotation (runbook 4b) and the unified law in shadow (runbook 4c), both on ha-2 since
  ~08:17 PST. Design: `docs/design/unified-control-law.md`; fits: `unified-control-law-l3-fits.md`.
- **Hugh to check:** furnace rating plate (low-fire input; the law assumes ~11 kW delivered from the model number).
- **Decide:** how to compare the law with the rules while the rotation drives the units (rule-only windows, or
  wait for the study to end). The dew-point law stays idle while the rotation holds the ERV.
- **Hardware (Hugh's call):** 0.1 %-resolution RH pair at the HVAC return/supply (study meters quantise to 1 %,
  ≈ 0.4 L/kWh per step); outdoor sensor shield; NDIR CO₂ (the VOC index can't see ventilation).
- **Faults:** `purifier_living_room` PM2.5 stuck at 983 since 10-19 (mark invalid / check the sensor).
- **Next code:** AC model for the law (single-stage AC, ADR-0043); score study blocks under both outdoor references.

## 🟡 2026-11-09 — E070 to the crawlspace, controlled on dew point (Hugh; after the dehumidifier study)

- **Why:** the E070 manages ~0.6 L/kWh in the house (inlet dew point ≈ 8 °C, ~1/3 of its rating). The crawlspace
  runs 14.5–17.5 °C / 56–74 % RH (dew point ≈ 9–11 °C), inside the E070's limits (inlet ≥ 50 °F, dew point ≥ 40 °F).
  Hugh plans to seal the crawlspace openings, and to replace the house unit with a more efficient one.
- **Control:** a dew-point target from the crawlspace's existing temp/RH sensors, using whichever is most accurate
  (cross-check them first), not the E070's own RH sensor. The target can move with conditions: a margin below the
  coldest surface temperature (overnight low of the crawlspace meters, or a rim-joist meter), floored at the
  E070's 40 °F (4.4 °C) dew-point limit, with hysteresis. Lower targets cost more energy per litre.

## 🟡 2026-11-07 — found during the ha-2 package update + reboot (kernel 6.12.115, via tools/ha2_apt_relay.py)

- **ha-2 keepalived ignores its 30 s preempt delay.** Boot log: "preempt delay will not work with initial state
  MASTER - clearing"; ha-2 reclaimed the VIP 4 s after keepalived started (standby held it ~61 s, fine this time).
  **Fixed 2026-11-07 ~11:50 PST (Hugh approved):** ha-2's HA_DICTATOR now `state BACKUP` (backup
  `/etc/keepalived/keepalived.conf.bak-<ts>`), config-tested, reloaded with no VIP change; `failover/deploy.sh`
  renders the primary as BACKUP/150 from now on. Takes effect at keepalived's next start — unproven until a restart
  drill (expect ha-2 BACKUP → MASTER ~30 s after start).
- **ha-battery-refresh fails on ha-2** (last 2026-11-06 10:32 UTC): `OSError: [Errno 30] Read-only file system:
  instance/.cbed_c6_cmd_seq` — the unit's sandbox (ProtectHome/ReadWritePaths) doesn't let it write the command
  sequence file. Fix in the unit's ReadWritePaths (systemd unit change → gated). **Fix committed 2026-11-08**
  (`systemd/ha-battery-refresh.service`, ReadWritePaths=instance like 17 other units); handed to Hugh as a drop-in
  (`/etc/systemd/system/ha-battery-refresh.service.d/rw-instance.conf`), installed by Claude on ha-2 at Hugh's request
  (he has no direct ha-2 access). **Proven 2026-11-08 07:39 PST:** a test sweep commanded 21/21 nodes, exit 0.
- **Outdoor sensor `switchbot_outdoor` overreads humidity when it's wet** (found 2026-11-08). On a fixture on the
  garage's north wall, exposed to rain and dew. Against Open-Meteo, 30 days: temperature agrees (±1 °C), but RH reads
  +14 % at ≥ 95 %, +11 % at 80–95 %, +1 % below 80 %, so the dew point reads +1.4 °C (median), +2.2 °C when wet.
  Ground truth 11-08 13:00: with windows open the kitchen dew point fell to 7.1 °C while the sensor said 10 °C outside.
  Consumers: the ERV dry-boost (`erv_attic` policy `dry_boost.outdoor_sensor`, under-boosts), `tools/dehum_readiness.py`,
  `dehum_phase1.py`, `dehum_audit.py`, `stack_effect_aq.py`. Fix: a rain/radiation shield or a sheltered spot (Hugh);
  then decide whether dry-boost should cross-check Open-Meteo.
- Bundle `~/apt-bundle-20261107-0458` (276 MB) left on ha-2; delete once the update has settled.

## 🟡 2026-10-31 — SwitchBot Water Leak Detectors (4 live: kitchen sink, master bath sink, hall bath sinks 1+2)

Live on ha-2 from 15:17 PDT. Units (all hidden, "Leak: …" names): `leak_kitchen_sink` (kitchen),
`leak_master_bath` (master_bath, 16:36), `leak_h_bathroom_1` / `_2` (h_bathroom = hall bath, 16:47 / 16:51).
Reception at install: kitchen — s3-crawlspace −68…−72 (best), ha-2 −90…−98. Master bath — ha-2 −80…−88,
s3-crawlspace ~−90. Hall bath — ha-2 −72…−82 (best), sgp41_stdby2 ~−101, and the H bed relays hear none.
sink 1 is the most marginal (1–2 readings/2 min); add a relay near the hall bath if it drops out. Records `leak`, `tampered`, `battery_pct` and `leak_event_count` to hot.db (the
event log for now, per Hugh). It's hidden from the device views. Decoded by registry type
`switchbot_leak` (byte 8 bit 0 = leak, verified with two wet tests; layout from pySwitchbot leak.py). More
units coming: intake each with `tools/intake_sensor.py register --device-type switchbot_leak --capabilities
leak,battery` and set the overlay to hidden.
- **Open — leak alert in the GUI.** Hugh wants leak events pushed to the GUI as something the user sees
  (not the devices as tiles). Shape: a `build_alerts` kind `leak` (critical) → the existing ntfy bridge tag.
- **Edge raw relay (bdbf5db, fw `v30-rawmfr`):** nodes forward the manufacturer-data bytes (`meta.raw_mfr`),
  and edge_mapper decodes leak detectors from them. Nodes without it fall back to inverting their meter
  guess (leak/tampered only). The update also carries d94b2c6 (signed commands must carry ts).
  **Rollout:** ✅ `s3-crawlspace` 2026-10-31 15:32 PDT (OTA from ha-2, WiFi from NVS,
  `WIFI_IN_NVS=1`); verified full leak metrics via s3-crawlspace. **Next, one at a time with Hugh on hand
  for USB:**
  - **C6 relays** (`edge/esp32c6`): cbed_c6, hbed_c6, hoffice_c6, standby_c6 (v23); coffice_c6, sgp41_mech,
    sgp41_stdby2 (v29).
  - hbed_s3 (`edge/esp32s3-eth`, v20).
  - Special builds: **not needed for v30.** hvac_c6, dehum_c6 and plug_01 don't run the BLE scanner, so
    the raw relay changes nothing on them (checked 2026-10-31). shades_s3 is offline.
  - **Separate, planned with Hugh present:** hvac_c6 (v9, 10-05) and dehum_c6 (v11, 10-06) predate d94b2c6
    (ts-mandatory signed commands, 10-12). All server signers already stamp ts, so this is defence in
    depth. They drive the ERV/Aprilaire/dehum, so update them at a planned time. plug_01 v3 (10-19) already
    has it.
  - plug_02..08 and sgp40_stdby2 read offline on 2026-10-31.
  - **Done 2026-10-31:** s3-crawlspace, sgp41_stdby2 (GENERIC=1), coffice_c6, standby_c6, hoffice_c6,
    cbed_c6, hbed_c6, hbed_s3. All passed self-test; every gas sensor reported again afterwards.
  - **✅ sgp41_mech (the mech-closet SGP41) 2026-10-31 16:0x PDT**, OTA'd while on USB power at .210. In the
    closet it had ignored three OTA commands. There it restarts every 40–80 s (fresh `hello` on every
    reconnect; 652 broker connects on 10-31; at least since 10-30). On bench USB power it ran stable for 3+ min.
    `standby_c6` on the same closet splitter reconnected 10× on 10-31, against ~2 for other nodes. **Suspect: the
    USB-C splitter powering both C6s + sensors in the mech closet (Hugh).** After re-installing, watch the
    reconnect counts (`grep "New client connected" /var/log/mosquitto/mosquitto.log` on ha-2, per IP: .116
    = sgp41_mech, .111 = standby_c6). Note: opening the C6's USB serial port resets it. **Tool bug:** edge_ota
    reports "ROLLED BACK" when the node never started the OTA; it should say "OTA never started".
  - Recipe: `tools/ota_edge_node.sh <node> <board> v30-rawmfr`. It now sets HA_FW_VERSION and restores the
    tree's secrets.h/version.txt.
- **Not leak-related:** `tests/test_grid_shed.py::test_window_spec_wrapping_midnight_lands_on_the_next_day`
  fails on 2026-10-31 because tonight's 22:00–02:00 window spans the DST fall-back (5 h, not 4). Check
  whether `_local_window` handles DST, or only the test assumes 4 h.

## 🟡 2026-10-26 — Central HVAC: Venstar T7850 heat fixed with the RIBU1C isolation relay (ADR-0043)

Installed in the hallway 2026-10-26 (192.168.1.118, local API HTTP, no login). The furnace ran ~20 min with the unit
reporting Off/idle. **First diagnosis (W output failed ON) was WRONG.** Root cause (2026-10-27): **off-state leakage**
of the unit's solid-state W output — 24 V on an *unloaded* W (meter only), enough to trigger the furnace's
high-impedance W input, but it collapses under the RIBU1C's 55 mA coil. Proven 2026-10-26 18:31–18:32 PDT with the
**original unit**: front on, Off → relay off, furnace quiet; heat call → LED on, furnace fired; Off → LED off, burner
stopped. Wiring + diagnosis: [intake §5](design/venstar-thermostat-intake.md). Heat is back via the relay;
blower (G) + cooling (Y1) verified; `ha-venstar-bridge` live since 2026-10-25 22:06 PDT; blower follows `dehum_attic`.
**Open:** Hugh: keep or return the replacement unit (the original is fine behind the relay) · Y1 has no relay — the
contactor coil is a real load so leakage hasn't mattered; add one only if the AC ever runs uncommanded · new 18/8
cable with service loops (Hugh, optional) · static lease 192.168.1.118 set — redo only if the unit is swapped
(router `uci` host `venstar` mac + `VENSTAR_MAC` in instance/openwrt/airgap_router.env) · **furnace call monitor**
(24 V sense on R/W/Y/G at the board + supply-air probe) — the API can't prove what a wire does · driver: minimum
heat/cool run time · §5 step 7 (clock + schedule) · D1001 alert reader · comfort defaults heat 62–74 / cool 72–82 °F
(Hugh to adjust) · **pinned:** automation overriding setpoints/mode · second red wire on the furnace R (unidentified).

## 🟢 2026-10-10 — Air-quality Study 2 + v2 shadow experiment (dev2; Hugh: "document it and start Phase 0")

- **Study:** [`docs/air-quality/SENSOR-METHODOLOGY.md` §9](air-quality/SENSOR-METHODOLOGY.md) — east (BME680) vs
  west (Sensirion) AQ difference is mostly instrument + math. v1 BME680 baseline was `LIMIT 720` rows ≈ 2.1 h
  (not 24–48 h) → east rooms ~90 % Excellent. ADR-0035 amended with a 5-phase plan.
- **Phase 0 SHIPPED (shadow):** `air_quality_v2` written every minute by `ha-gas-quality-sampler` on ha-2 —
  BME680 = 48 h rung baseline + own-die absolute-humidity correction; Sensirion = v1 carried.
- **Phase 3 SHIPPED (shadow):** `air_quality_pm25` per purifier (1 h mean, EPA 2024 breakpoints); report shows
  room worst-of gas v2 ⊕ PM.
- **Phase 2 SHIPPED (shadow):** `aq_local_excess` / `aq_hour_anomaly` per gas node → room-only vs house-wide +
  unusual-for-hour. Tune found **c_bed worse than the house 22–06 h** (occupied-bedroom signature → CO₂ case) and
  **F12 (corrected):** room meters' water vapour sees both sleepers overnight (c_bed door shut +0.46 g/m³,
  h_office door open +0.20, empty h_bed ≈ 0); gas sensors mostly don't (c_bed's signal is only RELATIVE to the
  house; h_office BME680 shows nothing). CO₂ is the real bedroom metric (c_bed first).
- **Phase 2b SHIPPED (shadow):** humidity "accumulating / closed off" per room meter (`vent_coupling`,
  `vent_ah_excess`); flags c_bed (shut) 43/68 nights vs h_office (open) 19/68 — a proxy, not a door detector.
  Gas coupling to be re-tested once the SGP41s land. Optional: a door contact sensor on c_bed for ground truth. BME680 context needs ~3–7 d of v2. **Next:** Phase 4 rides the
  hardware decision (Phase 1 BME part shipped 2026-10-12, below).
- **2nd same-air pair LIVE 2026-10-10 15:36 PDT:** spare SGP41 `sgp41_stdby2` (board = old `bench_c6`,
  MAC a0:f2:62:86:f5:74, fw v27-sgp41id) adopted via the ADR-0036 intake on ha-2 → `gas_h_office_sgp41` in
  h_office (TOFU-claimed, relocate job 4bf132c4dadb clean). Report auto-adds the h_office head-to-head; first 24 h
  excluded as baseline learning. The room's LIVE map band is now worst-of BME+SGP41 → expect h_office to read
  worse (more sensitive sensor, not dirtier air). **PERMANENT** (Hugh). **Cleaned 2026-10-10:** manifest
  `bench_c6` → `sgp41_stdby2` (sgp41, h_office, PROD broker .1.200 / ota_host .1.210 baked — not the stale .0.210);
  dead retained topics cleared (ha-2: sgp40_stdby1, sgp40_stdby3; .210: bench_c6 hello/status/relay, sgp40_stdby1).
  Kept: `sgp40_stdby2` (board 10:bd:a3:a1:6e:3c, offline, fw v25-generic — if this is the 2nd spare SGP41 it
  needs a v27-sgp41id reflash before intake, or it misreads as SGP40 and drops NOx), `shades_s3` (real, off).
  Manifest also gained `sgp41_mech` (10:BD:A3:A0:96:BC, mech_closet, same prod broker/ota_host). .210's broker
  keeps pre-air-gap retained status/relay for the live fleet (stale, harmless — fleet is on ha-2's broker).
  **Node-LUT drift (structural, open):** an intake on ha-2 writes only ha-2's LUT (ha-2 can't reach .210 inbound),
  so `sgp41_stdby2` was missing on .210 until `tools/sync_node_secrets.py` ran (now 13/13, in sync). Same thing
  happened to `sgp41_mech` (fixed by hand in 4aa6d86). Candidate fix: a .210 timer running the (union-only,
  backup-keeping, never-resolves-conflicts) sync after intakes — not built yet.
- **Phase 1 (BME part) SHIPPED 2026-10-12 (shadow) — `air_quality_v3`:** BME680 through Sensirion's VOC Index
  algorithm (pure-Python port, stateless 3 d rung replay). vs a T-compensated closet SGP41: Pearson 0.63 (v1 0.29),
  event hit-rate 82 % (v1 31 %), 0 false alarms. **New finding F13:** the closet SGP41's October afternoon "VOC
  rise" is mostly its own temperature response (per-day ρ −0.95; closet warms ~5 °C on warm afternoons) — west
  side unaffected. → Phase 4 (real T/RH into SGP `measure_raw`) is now the bigger accuracy lever. **Open:** SGP30
  relative basis; whether SGP index 100 should keep landing exactly on the 80 Excellent/Good cut (F15).
- **Phase 4a SHIPPED 2026-10-12 (shadow) — `air_quality_tc`:** SGP40/41 corrected server-side for same-room
  temperature (−90 ticks/°C). Back-calc (F16): temperature explains ~¼ of c_office's afternoon swing, little of
  the kitchen's, most of the closet's in October — the house-wide afternoon rise survives. Caveat: room-meter T,
  not the node's own. **Phase 4b (open, Hugh):** an SHT4x on each SGP node → real on-chip compensation.
- **Phase 4b experiment LIVE 2026-10-12:** fw v29-ambient-ntp on coffice_c6 / s3-crawlspace / sgp41_stdby2 (OTA'd
  from ha-2, all confirmed); ha-2 pushes signed same-room T/RH each minute (kill switch `instance/aq-ambient.off`);
  nodes publish voc_raw + voc_raw_comp; the report fits the chip's correction. Each OTA restarted that node's VOC
  Index learning (~hours of warm-up on the live AQ). **Result 2026-10-13 (F18):** the chip's compensation is
  humidity-only (+35…+52 ticks per g/m³ AH, ρ ≈ +0.98), moves the index 1–3 pts, and leaves the temperature cycle
  untouched → an SHT4x per node for on-chip compensation is not worth buying; T stays server-side (4a). Experiment
  left running (harmless) to see a wider humidity range; switch off with `instance/aq-ambient.off`. **Open:**
  - Clock-locked recovery used a one-off wrapper (OTA stamped on the node's own clock) — worth a
    `--node-clock-offset` flag in edge_ota.py if it recurs.
  - The NTP broker-host fallback is wired only in the c6 + s3-eth app_mains; dehum/hvac/shades/c3 still lack it.
  - `sgp41_mech` RECOVERED 2026-10-12 (v29 via a node-clock-stamped OTA; its weak closet Wi-Fi drops ~⅓ of
    readings and lost the OTA's log lines — edge_ota reported "rolled back" while it had in fact landed).
  - **ts now MANDATORY on signed commands — firmware COMMITTED, NOT SHIPPED (Hugh: "do it, don't push now").**
    `ha_mqtt` handle_cmd + shared `ha_cmd` (panel) refuse a signed command without `ts` (it used to skip freshness
    AND anti-replay → a captured one replayed forever). Server side already deployed: `battery_refresh` (the one
    signer that sent no ts) now stamps via `edge_cmd.signed_command`. Ships with each node's next OTA; the
    D1001 panels with their next panel build.
- **Night VOC baseline tracker SHIPPED 2026-10-17 (shadow)** — `voc_night_base`/`voc_night_shift` per gas node,
  report section + house-wide flag (Study 2 §9). **Open:** tune NIGHT_STEP (250 ticks) after a few weeks; watch
  whether the 10-16 furniture step persists (off-gassing) or fades (cleaning).
- **Levoit panel flashes at night on speed changes — mitigated 2026-10-17 @2822552.** The Vital 200S MCU lights
  its panel 1–6 s on every fan-level change even with `display` OFF, then re-darkens itself (seen in `led_on`;
  our controller sends nothing) — not fixable from the display switch. Cause of the volume: `threshold_ranged` had
  no hysteresis (~60 % of night changes reversed within 15 min); now a 5-pt `deadband` on air_quality ladders
  (replay: night changes 183 → 66 over 2 wk). **Open:** (a) purifier_c_bed automation was DISABLED in the PWA at
  21:40 on 10-16 after the flashes — re-enable is the household's call; (b) if the remaining ~3/night (living
  room) still bother, options: a night minimum-dwell or step-up-only at night, or the Levoit's own sleep mode;
  (c) ~~run_all order-dependent failures~~ RESOLVED 2026-10-17: not order-dependent — the harness lacked
  pytest's `monkeypatch` fixture; added. run_all = ALL PASS (856).
- **IDEA (Hugh, 2026-10-17): data-driven filter-replacement prompts — not started, design first.** Feasibility read
  (2026-10-17, scratch `filt.py`/`pmdecay.py`):
  - **ERV (`erv_attic`) — best physics signal.** It reports CFM, rpm and W per side; a loading filter needs more rpm/W
    for the same CFM. 12 d of data (since 10-04) show no loading yet — at the 92 cfm setpoint supply rpm actually
    FELL 1249 → 1148, so it must be normalised for outdoor temperature/pressure before it means anything; at the
    ~67 cfm setting supply sits on its 600 rpm floor (uninformative). Its own `filter_life_s` is a timer (62 d left).
  - **Purifiers — PM2.5 decay rate after a spike** (≈ clean-air delivery ÷ room volume) is the textbook measure.
    Only living_room has enough spikes (cooking; 3.5 months); a naive per-peak fit is too noisy (continuing
    emission) — needs a clean-decay event filter, per fan speed. Bedrooms/c_office purifiers see ~no spikes →
    time-based or a deliberate test. Levoit `filter_life_pct` is runtime-based (living_room 88 %).
  - **Gas/VOC:** HEPA doesn't remove VOCs (the Levoit carbon layer a little), so the c_bed VOC rise reads as
    ventilation, not filter, until a filter change shows a step.
  - **Clean-filter baseline (post-HVAC-install, 2026-10-17):** living_room PM2.5 decay ~9–12 /h (pre-install 4.4 /h).
    VOC recovery did NOT speed up — ventilation (ERV boost on a VOC event?) is the VOC lever, not filters; Hugh's call.
  - **Cheapest first step:** log each filter change (date + which filter) as ground truth → before/after step in ERV
    rpm/CFM and PM decay calibrates the signal. Then a shadow series per filter, like the AQ experiment.
- **Experiment tracking:** `.210` `ha-aq-experiment-report.timer` (daily 14:30 UTC) →
  `instance/aq-experiment/reports/latest.md` (Flags section first). Promotion criterion in the ADR amendment.
- **DECIDED (Hugh, 2026-11-04): consolidate onto Sensirion SEN69C, one per room, starting with the BME680s.**
  The SEN69C covers PM1–10, T/RH, VOC index, NOx index, formaldehyde in ppb, and real CO₂. It costs < 15 % more
  than the SEN66, so the cheaper variant isn't worth it. Its VOC/NOx are the same self-normalizing Gas Index as the
  SGP41; the absolute VOC-class number is the formaldehyde.
  - **ON HOLD (Hugh, 2026-11-04):** the SEN69C isn't stocked in the US yet and tariffs are steep, so the purchase waits.
    Nothing changes in the meantime: the current sensors and `gas_compensation.py` stay as they are.
  - Current gas sensors, inferred from metric shapes:
    - BME680 in `gas_h_office`, `gas_hbed`, `gas_mech_closet`;
    - SGP41 `gas_h_office_sgp41`, `gas_mech_closet_sgp41` (the doubles added to cover the BME680s);
    - SGP40-class `gas_c_office`, `gas_kitchen`;
    - SGP30 `gas_c_bed`;
    - no gas sensor in the living room or attic.
  - **Stage 1:** replace the 3 BME680s: H office, H bed, mech closet. Then retire the H-office SGP41. Keep the
    mech-closet SGP41 until the closet study (SENSOR-METHODOLOGY §10) has its after-plug re-run. The closet unit
    also gives CO₂ during heat calls: a sealed two-pipe furnace should show none.
  - **Stage 2:** replace C bed (SGP30), C office and kitchen. Add the living room and attic (July foam). Optional
    spare as a travelling reference. Target is 8–9 units.
  - **Each swap:**
    - co-locate all new units 2–3 d first (formaldehyde is ±20 % per unit);
    - run old and new side by side a few weeks, then retire the old;
    - give the new device its own id; keep the old history, and move the room's AQ-index basis over.
  - **End state:** one sensor family per room. Most of the cross-family compensation (`server/gas_compensation.py`,
    ADR-0035 basis flags, the BME drift work) can then be retired. That's the payoff of consolidating.
  - **Before code:**
    - DEVICE-INTAKE and CONFORMANCE for the new ability set (PM, CO₂, HCHO);
    - a new SEN6x driver module in the gas-node firmware;
    - check supply current (fan + laser) against each node's power;
    - remember deployed C6 gas nodes may reject OTA (cable-flash; see memory c6-fleet-ota-reject).
  - T/RH meter for the mech closet: superseded by the SEN69C there.
- **OPEN:** NOx spike 09-14 15:15 likely a restart transient — unverified.
- **NOT updated:** the `.210` air-gap-standby checkout (`~/ha-airgap-standby`, `ha-ag-gas-quality-sampler`) still
  runs v1 only — dev convenience, not needed for the experiment.

## 🟠 2026-10-06 — ha-2 CPU + Midea state/data (dev2; all deployed to ha-2 via ha2_deploy.sh)

- **FIXED @1a77316:** ha-api burned ~1.7 cores on PWA polls — `viewmodel._latest` scanned every row of a device
  per miss; index `readings(device_id, metric, authoritative, ts)` → /rooms|/displays|/alerts 0.45 s → 0.01–0.04 s.
- **FIXED @c6c9f27 + @2c9509d:** Midea garbled (mode 0 / target 2 / RH 1 / fan 2 / −20.7 °C) and stateless status
  replies are skipped (`GarbledStatus`), not acted on — they caused ON re-commands + one-tick OFF flickers on the card.
- **FIXED @4e30366 (Hugh: power-on + Continuous = running):** the Midea read as running from MODE alone, so a unit that
  powered itself off still showed ON; now needs the power flag too, and a self-power-off in the deadband while our
  last transition was ON is re-powered. Manual off = the PWA override (the unit's own button is undone in ≤45 s).
- **PURGED (Hugh-approved) with `server/maintenance/purge_frames.py` @18a15c4:** 2,156 garbage frames (06-23 → 10-06)
  from ha-2 hot.db + parquet, device rungs rebuilt; also .210 (34 frames). Verified 0 left; verify_hashes 10/10 both.
  Backups: `instance/db/backups/purge-20261006T19*` on each box.
- **DONE @33c4234 (Hugh: add a manifest epoch):** rung manifest `epoch`; panels (v117-rung-epoch, both OTA'd)
  re-seed from `full.db` when it differs. Contract: `docs/design/rollup-ladder-and-replica-sync.md` §4 "Epoch".
  **+ @ca588f6:** `full.db` now streams a consistent sqlite-backup snapshot — the live 124 MB file outgrew its
  Content-Length during every ~5-min panel pull (ha-rollup writes every 5 min), so ALL seeds were failing.
  **Verified 2026-10-07:** d1001-beachhead re-seeded 04:16 (rungs.db 86 → 130 MB = snapshot, epoch 1791343162).
  **d1001_2 has NO SD card** (fs df → ESP_ERR_INVALID_STATE) → no replica at all; insert one if it should chart offline.
- **Panel sync quirk (not fixed):** `replica_task` runs the files lane on the SAME task right after the rung sync,
  so a big files-lane pull (e.g. 5 parquet re-copies after a purge, ~15 min) delays the next rung sync.
- **OPEN — Midea power meter:** Tasmota ESP32-C3 plugs (PG03V3-US16A-TAS-2) inbound; one meters the Midea →
  reuse `switchable.verify_power {meter, min_w, grace_min}` (as `dehum_attic`/`dehum_pm`) for real running truth.
  The Midea's own status has no compressor/real-fan state (power flag + fan SETTING only).

## 📌 CURRENT OPEN — 2026-10-05 checkpoint (authoritative; details in the dated sections below)

Live + verified today on ha-2: Broan ERV `erv_attic` (hvac_c6 v9, RS-485 controller @0x11, manual + automation
on 3 averaged AQ sensors, levels low/med/high); Aprilaire `dehum_attic` (dehum_c6 v3, leased DH call, automation
on living-room RH + outdoor dew-point gate, floors the ERV); plugs `erv_pm` + `dehum_pm`; Outdoor area + sensor;
node-secret LUTs synced (12 = 12). run_all 785/15 (the 15 pre-existing).

1. **Aprilaire RS-485 (Model 76 emulation)** — adapter wired to `dehum_c6` (D10/D9 UART1) and **BENCH-PROVEN
   2026-10-06** on v5-apr-txtest: TX = 18 KB/20 s, A–B idle +3.4 V swung negative on a meter; RX = AA-battery
   taps (+B/−A) → 37 B, other polarity silent, RX LED agrees. No self-echo (adapter mutes RX while driving).
   **LIVE 2026-10-06:** installed; E070 silent with `REMOTE` off; with `REMOTE` on → 1 Hz M-frames
   `STX M ? 2B 03 65 ETX` (idle, RH 43 %, err 03 = display E3), checksum verified — design §2.8. Wiring/polarity
   proven. **DECIDED + BUILT (Hugh: RS-485 preferred):** `dehum_c6` v7-apr-remote answers every M-frame; E070 now
   in `REMOTE`; call → on+dryness 7, release → off; relay still driven in parallel (EXTERNAL fallback = menu flip
   only). **Now v10-apr-mute** (cable-flashed 2026-10-06: v7's bus task busy-looped at prio 6 and starved OTA —
   fixed v9; OTA re-proven on v10). Link verified after reinstall (36/36, code 0). Experiments ready (v8+ ops):
   `force` on=00 + relay closed (does DH matter in REMOTE?), `force` on=02 dryness 1 (Model 76 Test Mode?),
   `mute`. **RESULTS 2026-10-06:** relay ignored in REMOTE; `on=02` force-runs regardless of dryness (Test Mode?);
   mute → E3 in 5 s, off. `02` held 17 min stable → **SHIPPED: Boost = force-run** (v11 + server @1d70f88,
   deployed); PWA running = `unit_running`, E-code alarm. Open: Boost end-to-end from the PWA (Hugh to try);
   whether `02` honors the 50–105 °F inlet limits; automation implications (Hugh to discuss). Surface `unit_err`/`unit_running` in the PWA + an E-code alert; prefer `unit_running` over
   `dh_call` for "running"; settle VENT mode (stays ON — see REVISIT below).
2. **.210 ha-2-failover instance stale** (code + registry) — section 🔴 below. Now also lacks erv_attic /
   dehum_attic / dehum_pm / erv_pm and the Outdoor area.
3. **Wall-control switch** (FET on the Broan wall control's 12 V) — research only, nothing on hand (Hugh: last).
4. **Shades intake** — `shade` ability not in `_NODE_ABILITIES`; node powered off until install.
5. **Levoit PWA flashing** — built, unproven until the next physical unit.
6. **Not built (ideas):** humidity-aware ERV bias (ventilate more when outdoor dew point < indoor); PWA editor
   for the dehum→ERV floor (API-editable today); Aprilaire fan-only.
7. **2nd D1001 panel `d1001_2`** (2026-10-06) — per-unit identity built (v115-unitid, `panel.sh flash-unit`).
   Open: (a) **Hugh wants to discuss panel location/purpose** — panels have rooms; make a panel's place more
   relevant to what it shows/does; (b) both units share the COMPILED `HA_CMD_SECRET` — move panels to the
   ADR-0036 node-born secret + LUT entry per unit; (c) the first panel still runs v114 (no need to OTA unless
   wanted — v115 is identical for it, no NVS node_id); (d) `bat_profile.c` log string still says d1001-beachhead.

## 🟠 2026-10-06 — E070 blower OFF leaks ERV supply back out of the E070 intake (Hugh, observed in the attic)

With the E070 in series on the ERV supply, a STOPPED E070 blower lets some/all ERV supply air escape out of the
E070's own intake instead of reaching the house — fresh air to the house drops. Explains why the E070 blower
"assists" supply (erv-airflow doc): it also blocks the backflow. Matters MORE under REMOTE control: "not called"
= R `on=0` = blower fully off (3 W). Options (to discuss with Hugh, no behaviour change yet): keep the blower
moving whenever the ERV supplies (fan-only — maybe an undocumented R `on` value; `on=01`+dryness 1 only samples
intermittently), a backdraft damper / duct change at the E070 intake, or treat E070-off as reduced ventilation
and compensate on the ERV. **2026-10-06 sweep: no RS-485 fan-only value exists and REMOTE does no VENT
cycling (45 min, one sample only) ⇒ protocol can't fix it — needs a backdraft damper / duct change (Hugh).**
Meanwhile automation uses force-run (`force_run: true`, deployed).

## 🟡 REVISIT — Aprilaire VENT (air-cycling) mode costs ~67 W net, adds no fresh air (2026-10-05)

> **SUPERSEDED 2026-10-06:** "adds no fresh air" was measured AT THE ERV. With the E070 in series, a stopped E070
> blower lets ERV supply escape out of its intake (Hugh, observed) — so VENT is what makes the ERV's air reach the
> house. **Decision (Hugh): EXTERNAL + VENT, compressor via the `DH` relay** — continuous blower (no backflow),
> immediate compressor on call, no unit veto. Trade: no RS-485 telemetry (bus silent in EXTERNAL); `dehum_pm`
> stays the independent witness. No firmware change: v11 drives the relay on every call.
> **APPLIED 2026-10-06 ~17:11Z (Hugh at the unit):** REMOTE off, EXTERNAL on, VENT on at **50 min** (menu offers
> 0–50 in 5-min steps — likely vent-minutes per hour ⇒ blower OFF ~10 min/h; verify from `dehum_pm`). Verified:
> link down, blower 87 W, relay call → compressor 550 W at 17:15:34 (~3.5 min restart delay after power-up).
> Display flashes **E9** (Table 2: outdoor temp sensor open/short — no 8052 on `ODT`; VENT wants it). Does NOT block
> the compressor. Options: ignore / fit an 8052 / ~15.5 kΩ resistor on `ODT` (reads 60 °F, never locks VENT out).
> **Hugh 2026-10-06:** some back-pressure into the attic during VENT-off minutes is acceptable (watch only that it
> doesn't load the ERV fan motors). **TODO (Hugh): ask the HVAC head tech about a bypass loop** around the E070.
> TODO (dev): confirm the VENT-50 on/off pattern from `dehum_pm` (expect ~10 min/h at 3 W).

Airflow test: the ERV meets its CFM targets without it; the dehum blower only offloads the ERV supply fan
(Med 61→43 W) at 86 W. ≈1.6 kWh/day if continuous. Hugh's call (2026-10-05): **leave it ON for now**; once
RS-485 digital control lands, find out whether vent can be switched digitally — if yes, drive it (e.g. only for
coil dry-out, or only when outdoor air is drier than indoor); if not, Hugh turns it off at the unit menu. Applied the same day: Turbo out of ERV automation
(levels low/med/high; bands merged <60 high, <75 med, else low); dehum's ERV floor during dehumidifying = Low.

## 🟡 2026-10-04 — Aprilaire E070 plan (dehum_c6), decided with Hugh

**Plumbing fact:** the HVAC installers ran the E070 IN SERIES on the ERV's fresh-air supply. So the unit dries
post-ERV OUTDOOR air, not house air: its own RH sensor is the wrong input → **External mode via `DH` relay,
driven by HOUSE RH sensors**. No Model 76 remote is installed, so `A`/`B` is free.

- **2026-10-04 progress:** `dehum_c6` v3-dehum-call (leased DH call, relay verified OTA); `dehum_pm` (S31 ex
  s31_spare3, attic, air-gap) live — compressor reads ~594 W; node adopted as `dehum_attic` (intake `dehum` lane).
  ✅ `DH` metered by Hugh (~24 V open) after the relay was connected — within the relay's rating.
  **External/`DH` WORKS** (22:14Z): E070 `NC|NO` switch exists, shipped `NC` → set `NO`; `DH` = ~24 V open;
  call → 457 W in 8 s, ~600 W steady; release → 3 W in 8 s. RS-485 Remote stays an optional upgrade (feed
  house RH + read run state/RH), not required.
- **Control = `DH` relay only** (External mode is a binary request; no more relays help). **Feedback = Sonoff**
  `s31_spare3` → `dehum_pm` on the cord (idle <3 W / fan / compressor ~620 W; catches silent E8/E7).
- **RS-485: listen-only first**, 2nd Waveshare TTL TO RS485 (C) **on order** (Hugh). D10/D9 UART1 like
  hvac_c6; `PE`→`−`, `+` (9 VDC) unconnected; A/B polarity to be found by the sniff verdict. Question to answer:
  does the E070 broadcast M-frames (run state + RH) with no remote attached? Control over 485 is mutually
  exclusive with External mode AND needs a ~2 ms reply path the firmware doesn't have — only if it earns it.
- ✅ **DONE 2026-10-04 —** Sonoff on the cord · meter `DH`–`DH` powered, relay off, AC+DC and to chassis
  (>~30 V = stop) · confirm the `NC|NO` switch exists → `NO` · enable `EXTERNAL` in the installer menu (E070's
  manual doesn't document it — confirming it is itself a finding) · float jumper stays.
- **✅ Automation LIVE (Hugh enabled it 2026-10-04; now on living-room RH; outdoor dew-point gate added + set to
  switchbot_outdoor / 40 °F; ERV floor while dehumidifying lowered to Low on 2026-10-05):** averaged RH vs 55/50
  hysteresis → leased `DH` call (renewed <5 min left); ERV FLOOR med while running, high 15 min after each stop
  (coil dry-out), ERV = max(own AQ level, floor); operator ERV-OFF wins and holds the dehum; "Called but not
  running" alarm via `dehum_pm` (<100 W after 5 min). ✅ outdoor dew-point gate BUILT 2026-10-05 — **DROPPED
  2026-10-19** (sensor → null; inlet is indoor air since the 10-17 duct split; ERV coupling dropped 10-18).
  ✅ 2026-10-21 (32f983c): the alarm reads PEAK power over `window_min` (15) — REMOTE's own blower-only phases
  no longer false-alarm; a Boost ending inside the RH deadband returns to the rule's pre-boost choice. Not built:
  PWA editor for the ventilation floor (API-editable), fan-only.
- **(superseded design note)** call `DH` only while the ERV is moving air (not Off/Intermittent) — first
  cross-device interlock. Expect E8 lockouts in cool seasons (inlet <50 °F or dew point <40 °F); harmless but
  silent except via `dehum_pm` watts.
- ✅ **Airflow test DONE 2026-10-05** (`docs/design/erv-airflow-2026-10-04.md`) — was: dehum fan on vs off at each ERV mode, compare ERV supply RPM / power /
  CFM. At Turbo the ERV already delivers 130/132 CFM — near its limit. A 24 VAC bypass damper is the only
  relay worth adding, and only if this test says the penalty matters.

## 🟠 2026-10-04 — Broan ERV live (`erv_attic`); open items from the bring-up

`hvac_c6` (v7-hvac-mode) is the ERV's RS-485 controller at `0x11`, wall control unpowered. Adopted on ha-2 as
**`erv_attic`** (attic), history merged from 19:49Z; `erv_pm` (S31) meters its wall power. Re-check: runbook
Entry 3. Design log: hvac-shade-device-integration §1.8 + §7.2.

- ~~**🔴 Node secrets don't reach ha-2 (structural).**~~ ✅ **FIXED 2026-10-05:** `tools/sync_node_secrets.py`
  (union both ways, conflicts never silent) + `enroll_node` calls it after every enrollment. Ran it: both = 12.
  Old note: `enroll_node` writes `.210`'s `instance/node_secrets.enc`
  only; ha-2's copy was last written 08-02. Intake then attempts a TOFU *claim* that a build-time-enrolled
  node can never answer ("no enroll reply … already claimed"). Patched by hand today: `hvac_c6`, `dehum_c6`,
  `shades_s3` copied into ha-2's LUT (backup `node_secrets.enc.bak-20261004`). `.210` still lacks
  `sgp41_mech`. **Fix:** enroll writes both, or intake fetches/merges, or the LUT joins a sync manifest.
- ~~**PWA ERV control (CONFORMANCE B / R1).**~~ ✅ **DONE 2026-10-04** — `erv_attic` is a `manual: true`
  actuator in ha-2's `control.yaml` (mode + new `timed` boost trait), driven by `server/control/erv_driver.py`
  (signed edge transport, confirmed by the ERV's readback). Verified on ha-2 through the real issuer: low/med
  confirmed in 5–7 s, boost 15/stop in ~1 s. PWA: manual-only device card (sw v59).
- ✅ **ERV automation LIVE** (Hugh enabled it 2026-10-04 on 3 averaged sensors: c_bed, h_bed, h_office).
  Since 2026-10-05: levels Low/Med/High (Turbo manual-only — same airflow as High here); bands <60 high, <75
  med, else low; LOW floor. Overrides Boost (= High) / Off for min·hour·day. Holds during OVR /
  start-up. ⚠ Overrides act through the controller loop, which skips DISABLED policies — enable automation
  for Off/Boost overrides to take effect (true of every device).
- ~~Warning register `0`~~ ✅ v9 treats `0` and `-1` as no warning (W-codes start at 61 — inferred).
- ~~Supply temp units~~ ✅ **°C** — v9 publishes `supply_temp_c`; today's `supply_temp_raw` rows relabelled on ha-2.
- **Wall-control switch (Hugh: research, do last).** Node and wall control can't both be live at `0x11`; idea is
  a FET on the wall control's 12 V so the node can hand control back. Nothing on hand.
- **Shades intake** has the same gap `erv` had (`shade` ability, 6 entities) — not in `_NODE_ABILITIES`.
- ~~Telemetry cadence~~ ✅ back to 30 s in v9 (mode changes still publish at once).
- ✅ **Airflow test done** (`docs/design/erv-airflow-2026-10-04.md`): the dehum doesn't limit fresh air; the ERV's
  EXHAUST fan (3000 RPM) caps High/Turbo at ~124 CFM (Turbo = High here); the dehum blower assists the supply
  (Med: 2082→1149 RPM, 61→43 W) at a net +67 W.

## 🔴 2026-10-04 — ha-2 FAILOVER (on .210, `~/ha-airgap-standby`) is stale: code AND registry

Found at the 10-04 checkpoint while syncing the day's work. The **ha-2 dictator** is current: every file changed
today was copied with scp and md5-verified, the API restarted under `.maintenance-fit`, and the VIP was held. The
**failover instance on .210** is not current:
- **Code:** HEAD `edc61ee`, **245 commits behind** origin/main, plus ~20 surgically patched files
  (`git status` there). Example: its `server/api/control.py` = `ead521f`, which predates the 10-01 ESPHome intake.
- **Registry:** `instance/control.yaml` was last written 2026-08-02 and `levoit-devices.yaml` 2026-07-08. Neither has
  `purifier_c_office` or `purifier_c_bed`. **No `sync-standby` timer exists for the ha-ag stack**, and nothing
  else keeps `failover/dictator-files.manifest` rows fresh there.
- **Impact:** if ha-2 fails over, both new purifiers are quarantined as unregistered, and control runs code
  from before 10-01.

**Fix (own window, not a hurried patch):** reconcile the standby checkout to main without losing its box-local
failover customizations (diff the ~20 modified files first; [[airgap-checkout-drift]]). Then install a periodic
`sync-standby.sh` for the ha-ag stack, and re-run `cluster-doctor`.

## 🟡 2026-10-04 — Levoit: flash from the PWA (BUILT, awaiting the next physical unit)

**Add device → Flash new hardware → "Levoit Vital 200S purifier"** is live on .210. It writes one generic ESPHome
image (the unit names itself `levoit-<mac6>`) after a gated OEM backup. Design:
[pwa-levoit-flashing.md](design/pwa-levoit-flashing.md). Host-tested (`tests/test_levoit_flash.py`, esptool faked).
**Open:** the first live run is the proof. It covers the connect-check flow (backup → panel asks for an EN re-pulse → write)
on real hardware, and checking that `levoit-<mac6>` appears in Standby hardware once on mains. Do it with the next Levoit.

## ✅ 2026-09-27 — Shades (ADR-0041): FIRMWARE COMPLETE; install-side items OPEN

`shades_s3` runs `v4-shades`. The 18-line map is verified by pintest, and a signed command moved a paired motor
([node README](../edge/esp32s3-shades/README.md), [runbook Entry 2](runbook-device-verification.md#entry-2--shade-node-shades_s3-runs-the-verified-map-and-drives-the-qct)).
The node is powered down until the shade assembly is built. **Nothing firmware-side is open.**

**Open — install (Hugh, when the assembly is built):**
- Mount each motor in its tube → set direction (`Prog/TX` hold + brief `ST`) → set limits (`Prog/FC`, design #20).
- Pair CH2–CH6: **one motor powered at a time** (pairing is broadcast RF). CH1 is paired.
- Label the QCT enclosure: `Com` is GROUND now, and the documented "short UP to Com" procedure is unsafe on this unit.
- Per-shade travel times → `tools/shade_cmd.py cal <ch> <up_ms> <down_ms>` (design #12).

**Open — optional tuning (dev, after install):** min pulse sweep (#3, needs a runtime pulse knob; 500 ms proven
sufficient), `St`-hold interim recall (#4), panel error release-vs-power-cycle (#2). Server-side: a `shade`
ability/UI is not yet built (no BFF/PWA surface consumes `shade<N>/adv`).

**Next project:** Broan ERV (`hvac_c6`) + Aprilaire (`dehum_c6`). Both are built and parked offline; see ADR-0041 Status.

## ✅ 2026-07-26 — history RECOVERY (backfill) RESOLVED + LIVE (was gated 2026-07-23)

Shipped `4531ef6`, deployed prod (`RECOVER_ENABLED=true`, `:443`). The 2026-07-23 "recover no-op" was a
**metadata frame-type change on current meter firmware** (meter_pro active-bank descriptor flipped
`0x69`→`0x6a`; the `0x69`-only parser dropped the write-pointer frame → `newest=0`). Diagnosed by driving the
live meter through the generic GATT forwarder (`op:gatt`/`tools/edge_gatt.py`) — no OTA needed to RE.

Fixes: firmware `ha_gatt.c` (v23-mphist: accept `0x6a`, ignore the `ptr==0` now-echo, window back from the
single write pointer + tunable `op:history {"window":N}`); server `edge_history.py` (meter_pro anchor-last-
to-newest + **frozen-buffer guard**); `gap_watcher.dispatch` signs per-node from the LUT (fixes the button
AND supersedes the missing `gap-watcher.env`). Proven end-to-end on `meter_pro_h_bed` (recovered newest
matched live). Full write-up: `docs/switchbot-ble-history-protocol.md` (RESOLVED section).

**Still open (smaller):**
- ~~**`meter_pro_c_office` meter has a DEAD history buffer**~~ — **RESOLVED 2026-08-01, flag was stale.**
  Hugh noticed its display clock reads correctly; a live pull confirmed the buffer is fine:
  `pull start: ptr 19788..21326, 1538 record-addrs` → `256 notifs -> 1536 samples -> inserted 2862 new rows`.
  The write pointer is non-zero and advancing, so it is **not** frozen and the guard no longer refuses it.
  **But the underlying clock fault is real and still there** — the pull logged
  `device clock drift +999.35 h — re-anchoring newest sample to connection time` (~41.6 days, i.e. still
  accumulating since the "~35d" observation). Two different clocks: the **display** is correct, the
  **internal history timebase** is 41.6 days adrift. Recovery works anyway because v23 re-anchors the newest
  sample to connection time, so recovered timestamps are correct *relative to now* (intra-window spacing
  still governed by the `MP_INTERVAL_S` placeholder below). A SwitchBot-app time resync is now a
  **root-cause cleanup, not a blocker** — worth doing so recovery stops depending on the re-anchor.
- **Routing is partial** — only `meter_pro_h_bed` + `meter_pro_c_office` are in `instance/backfill-routes.yaml`
  (validated). Route `meter_pro_living_room` + the outdoor meters once their reaching node is confirmed
  (mesh-probe or a manual `op:history` returning a non-zero pointer). Outdoor pull path is unchanged by v23
  but unproven live.
- **`MP_INTERVAL_S`** is a 60s placeholder — calibrate from real cadence (affects intra-window spacing only).
- `standby_c6` still on old firmware (was offline during the v23 OTA sweep).

## 2026-07-10 — ADR-0034 device object model (Node/Ability/Entity) + `model_project.py`

**Landed:** ADR-0034 (`99f22ce`) names the object-model spine — **Node** (physical unit / transport plane) *hosts*
**Abilities** (the `CONFORMANCE.md` catalog A–K, reused) which *compose* **Entities** (device_id + area / semantic
plane); category lives on the Ability, never the Node. Explainer `docs/DEVICE-MODEL.md` + AGENTS wiring (`5c99a54`).
Verified against live registries by **`tools/model_project.py`** — the descriptive acceptance test — which
projects every device onto the model: **`MODEL_LEAKS: 0`** on both this checkout and a drifted standby (the model
holds; stale/orphan data lands in named buckets, not failures).

- **✅ Phase 2 DONE 2026-07-10:** `device_push.classify()` re-framed into the Node-class enum
  (`mqtt-broker`/`edge-signed`/`ble-passive`/`local-driver`, +`unknown`); the new `local-driver` row **closes
  `device-push-actuator-class`** — LAN actuators (Midea/Levoit/host) now classify + flow through
  repoint-noop→confirm→pending-hold instead of aborting at `unknown` (dry-run push verified end-to-end; 41
  migration-suite tests green). **Open caveat:** `confirm_on_ha2` polls `/api/v1/sensors`
  (authoritative-sensors-only) — a *pure actuator* may not appear there, so for a real `local-driver` migration
  use `tools/migration_activate.py check <id>` (device_last_seen, works for any device) as the authoritative
  post-move confirm. Wiring that into `confirm_on_ha2` as a fallback needs a live ha-2 to validate → deferred.
- **Hygiene finding (from the projection):** `gas_c_office` surfaces on **two nodes** — `coffice_c6` (current) +
  `c6-bench-gas` (legacy forward-compat alias in `devices.yaml`). Benign per the model (many-to-many), but the
  legacy alias is stale-forever; **retire the `c6-bench-gas` entry** once no build references it.
- **⚠️ ha-2 deploy drift (TRACKED, not silent):** the Phase-2 `classify()` change is committed but **not yet
  deployed to ha-2** (air-gap; git-committed ≠ deployed-there). Safe to defer — no running service executes
  `classify()` (`pending_sweeper` uses only `drop_cleanup`) — but logged in
  **[`docs/airgap/HA2-DEPLOY-PENDING.md`](airgap/HA2-DEPLOY-PENDING.md)** with a **code tripwire**
  (`HA2-DEPLOY-DRIFT:adr0034-classify` at `device_push.classify()`) + a **sync test**
  (`tests/test_ha2_deploy_pending.py`). Trigger that forces deployment: a migration/failover-rebuild run *from
  ha-2* (a LAN actuator would abort at `unknown`). If you hit that: **deploy, don't re-implement.**
- **Phase 3 (deferred per Hugh):** registry/vocabulary convergence (fold into the CONFORMANCE ability-declaration
  follow-on).

## ✅ 2026-07-10 (RESOLVED — `failover-ssh-decouple` COMPLETE + drill-validated) — failover comms off SSH

**DONE (commits fa8a060 → c5138c2 → cc8c64c → b82b855).** The air-gap boundary (`.210 wlp2s0`) now carries
**NO general SSH**. Both options were taken: (a) the control fence went to the **cluster bus** (signed
fence-over-bus, `failover/cluster-ssh/fence.py` + `bus_fence` in notify.sh + `ha-fence-listener`), and (b) the
data path moved to a **dedicated port 47222**, now **ForceCommand-locked to reconcile-only**
(`reconcile-agent.sh`). `tcp/22` on `wlp2s0` is **CLOSED**; `:22` on ha-2 stays a full-shell management escape
hatch. **Validated by a live `failover-drill.sh --run --airgap`** (real ha-2 seizure) — which caught + fixed two
integration bugs manual tests missed (air-gap checkout missing fence.py; fence riding the VIP broker that moves
mid-failover → `FENCE_PEER_BROKER`). Design/recovery: `failover/cluster-ssh/README.md`; drill: `failover-runbook.md`.
Memory: [[failover-primitives-not-on-vip]], [[airgap-checkout-drift]].

> **Note (2026-07-10):** the relay design is **ADR-0033** and **ALL PHASES ARE BUILT + LIVE** — NTP anchor
> (ha-2 clock fixed), dedicated relay broker + request/response daemon, nftables default-deny on `.210 wlp2s0`,
> signed break-glass USB, weather relay, ntfy egress toggle (default OFF), sneakernet backup + cert monitor.
> The failover-SSH item is now RESOLVED (see the ✅ section just above). Only the manual break-glass step remains.
>
> **⚙️ Manual step (Hugh, 2026-07-10):** move the **break-glass recovery private key** off `.210`
> (`/etc/ha-break-glass/recovery.key.MOVE-OFFLINE.pem`, root-only) to offline storage and delete the on-box
> copy — it's the authority to recover any box (ADR-0033 §5.1).

## ✅ 2026-07-10 (RESOLVED) — 5c fallout: 3 offline gas nodes + esphome-in-shared-venv

**Offline air-gap edge nodes — RESOLVED 2026-07-10.** Verified live against the air-gap broker (VIP .200);
the "3 offline" list turned out better than the note above:
- `hoffice_c6` — **self-recovered** before intervention; live on .200, fresh telemetry, relaying BLE meters +
  `gas_h_office`. No action needed.
- `coffice_c6` — was a **~24h hung radio** (not mis-pointed). Hugh power-cycled it; it rejoined **already on
  .200** (no repoint needed), storing to ha-2 `hot.db`, and `gas_c_office` VOC index recovered after SGP40
  re-conditioning. Healthy.
- `standby_c6` — **intentionally unplugged** (a spare, "standby" = not deployed). Correct as-is.
Net: the whole native-C gas fleet is accounted for; **no node needed cable-flash / bring-back to 210** (the
OTA-reject class [[c6-fleet-ota-reject]] appears resolved — cbed/hbed/hoffice all took their repoint OTA fine).

**esphome removed from the SHARED venv — RESOLVED 2026-07-10.** `venv/pip uninstall esphome` (it was the
`paho-mqtt<2` landmine; `pip check` had already flagged it broken vs the installed paho 2.1.0). `pip check`
now clean, paho stays 2.1.0, ha-* service modules still import fine (no restart needed — they never imported
esphome). The **canonical esphome path is now docker** via the new `tools/esphome` wrapper
(`ghcr.io/esphome/esphome:latest`, image already on .210); `visko` added to the `docker` group so it runs
sudo-less. Verified: E1001 + Levoit configs both validate through the wrapper. See
`docs/coord/SHARED-VENV-ISOLATION.md` + [[shared-venv-esphome-paho]]. *(Minor: `numpy==2.4.6` is pinned in
`requirements.txt` but not installed in the shared venv — harmless, 0 usages in server/tools; left as-is.)*

## 🗂️ 2026-07-10 — Retired ops board CLEARED (dev owns everything; trust-but-verified)

The ops/dev split development model is **retired** — work happens here directly, on the live system. The ops
section of the control board was cleared 2026-07-10 (Hugh). Each item was **verified against live/repo reality**
(Hugh: "for all I know everything is done") before carry — only the genuinely-open ones survive.

**✅ DONE 2026-07-10 (this session):**
- **sudo-hardening-210** — broad `NOPASSWD: ALL` dropped; `ha-*`/`mosquitto` systemctl stay NOPASSWD, general
  sudo requires **root's** password (`Defaults:visko rootpw`) from `instance/.rootpwd`. `provisioning/sudo-hardening-210.sudoers.example`.
- ~~**broker-auth-posture**~~ — **REVERTED, still OPEN.** The 2026-07-10 cutover auto-reverted (racy
  revert-timer cancel) and re-applying surfaced credless cluster-bridge clients in the standby stack the
  census missed. Reverted to known-good anon. **Needs re-scope:** full inventory of every broker+bridge
  (dev/failover-standby/ha-2 + all bridges) cred'd BEFORE the flip, coordinated with dev2 (cluster
  coordination), and an explicit (non-racy) revert path. `provisioning/broker-auth/README.md` (CORRECTION). **POSTURE (Hugh 2026-07-10):** auth by network context — internet=required, dev=optional, air-gapped-prod=ENABLED (supersedes 'air-gap=own security'); so ha-2 prod broker gets auth (own census first), .210 dev broker optional. Memory auth-posture-by-network-context.

**Genuinely OPEN (verified 2026-07-10):**
- **vendor-harden-review** — VERIFIED no findings report exists; the gsl3670 stack-smash was patched in-tree,
  but the full review of all vendored ESP drivers (unchecked reads / device-controlled loop bounds) + upstream
  PRs is not done. Real security review.
- **secure-boot-210** — Secure-Boot + flash-encryption on `.210` (Phase 8); deferred/medium-term, not started.

**Verified DONE (dropped):** D1001 **bad-boot recovery** (ADR-0030 button-held bootloader recovery + immutable
golden partition, accepted+implemented 2026-07-08; safe_mode `8b1b4d7`; boot-count self-heal PROVEN `de99205`)
· **ota-verify-window-rollback** (recovery solved via golden partition; only a self-recovering first-OTA-retry
annoyance remains — not worth tracking) · **tls-r9-auth** (TLS+auth live on `:8443`; token rotation/refresh
present in `auth_tokens.py`) · **e1001-finish-features** (firmware/deploy complete; ≤2 low-pri bench residuals,
offset likely covered by the battery-profile run — `docs/design/e1001-gap-register.md`).

**Dropped (obsolete/speculative):** `ops-board-doc-reconcile` (this reconcile is it) · `network-init-tooling`
(nice-to-have, not started) · `e1001-sd-backup-explore` (speculative, when an SD card is in hand).

## ✅ 2026-07-10 (RESOLVED — ADR-0033) — air-gap data-transfer mechanisms (build BOTH)

**BOTH built + live 2026-07-10 (ADR-0033).** (1) Failover-bridge pass-through = the continuous relay: dedicated
relay broker + request/response daemon on `.210` (weather in, ntfy out), egress-allow-listed, never IP-routing.
(2) USB sneakernet = `provisioning/airgap/sneakernet/` (backup OUT with sha256 manifest + verify/restore +
weekly overdue nag; updates IN via signed USB is the default, `.210` mirror ships disabled per Q3). Original
requirement below, kept for context.

---
_original item:_
## 📡 2026-07-10 — (superseded, see above) air-gap data-transfer mechanisms (build BOTH)

The air-gap dictator (ha-2) has no external access by design, so external data (weather, time, updates)
can't reach it and its backups can't leave *via the dictator*. Hugh wants **both** mechanisms built
(2026-07-10; explicitly "for later"):

1. **Failover-bridge pass-through.** Air-gapped networks should **never** make the dictator the bridge. The
   dual-homed **failover instance** (`.210`, ADR-0031 Pillar 2) acts as a real, controlled **pass-through**
   for information important to the air-gap network — bringing external data IN and serving air-gap data OUT
   — so the dictator itself never reaches the outside.
2. **USB sneakernet backup + optional online populate.** The system should actively **nag the user** to run
   periodic (e.g. weekly) backups of system data to a USB flash drive (or other medium). The transfer can
   OPTIONALLY run a separate **online component** that populates the *same* flash drive with external data to
   **intake** — so one USB round-trip both pulls backup data OUT and carries fetched data IN.

Together: two disciplined air-gap data paths (bridge = continuous; USB = periodic/fully-offline) with the
dictator never touching the internet. Design + build later; not assigned. Relates to
[[prod-self-sufficient-is-the-goal]], ADR-0031.

## ✅ 2026-07-10 (RESOLVED) — fleet review — ESPHome `api:` no-client reboot

**Swept 2026-07-10: both MQTT-driven ESPHome nodes carry `reboot_timeout: 0s`** — `e1001.yaml:154` and
`levoit-vital200s-c3.yaml:42` (verified). No other first-party ESPHome configs exist (the many `.esphome/…`
hits are vendored upstream templates, not our devices). Optional nicety remaining: bake `reboot_timeout: 0s`
into a shared MQTT-node base so future nodes can't regress. Original item below.

---
_original item:_
## 🔁 2026-07-10 — (resolved, see above) fleet review — ESPHome `api:` no-client reboot

E1001 (`e1001-c-office`) was rebooting every ~15 min. Root cause: its ESPHome **`api:` block had no
`reboot_timeout`**, so the default **15-min no-native-API-client reboot** fired forever — the system is
**MQTT-driven**, so nothing ever connects to the ESPHome native API (port 6053). Reset reason:
`"Reboot request from api"` (not a crash). Fixed on E1001 with `api: reboot_timeout: 0s` + OTA (2026-07-10).

**Review EVERY ESPHome device for the same bug** — any MQTT-only ESPHome node with a bare `api:` block will
cycle identically. **Prime suspect: the Levoit (`purifier_h_office`).** Grep all ESPHome configs
(`provisioning/levoit/`, `provisioning/reterminal/e1001/`, any future ESPHome nodes) for an `api:` block
lacking `reboot_timeout: 0s`; add it. Consider baking `reboot_timeout: 0s` into a shared ESPHome base/include
for MQTT-driven nodes so new devices can't regress. Relates to [[intake-unhide-ssid]] (ESPHome intake).

## 💾 2026-07-10 — Action item (Hugh): migrated-device silent data-drop — fix + quarantine

A migrated device silently stopped logging on ha-2 for **~23 h**: the config sync copied `.210`'s
"deregistered here" comments into ha-2's `tasmota-devices.yaml`, so ha-2's bridge saw the (live, publishing)
`airgap_router_pm` + `failover_pm` as **unregistered and DROPPED their telemetry**. Found + fixed 2026-07-10
(un-commented on ha-2; swept — no other live-but-unregistered victims). Those ~23 h of readings are **lost**
(only the on-device cumulative `Total` kWh counter survived). Three durable fixes:
1. **✅ Migration must ACTIVATE on the destination — DONE 2026-07-10.** `tools/migration_activate.py check
   <device_id>` is the standalone, path-independent assertion: a migrated device is ACTIVATED only when it is
   both **registered** (in a tasmota/levoit/ble/control registry, uncommented — a commented "deregistered here"
   entry doesn't parse ⇒ correctly fails) **and logging** (fresh `device_last_seen`) on its new home; if not
   logging it also surfaces the matching **quarantine** capture. Run it on the destination BEFORE the source
   deregisters (`device_push` now points at it when its `confirm_on_ha2` gate fails, and a raw config-sync —
   the path that caused this incident — can now be asserted directly). Unit-tested (`tests/test_migration_
   activate.py`, 8/8). Serves [[data-storage-is-primary]] / [[migrated-device-silent-drop]].
2. **✅ Quarantine unregistered-device data (Hugh's robustness idea) — DONE 2026-07-10, ADR-0032.**
   Instead of silently dropping telemetry from a device that is live-on-broker but unregistered, the ingest
   bridges now append it to a **separate SQLite file** (`instance/db/quarantine.db`, never hot.db) via
   `server/ingest/quarantine.py`. `tools/quarantine.py` is the merge-or-purge workflow: `merge` registers +
   **replays the captured readings into hot.db** (lossless window recovery); `purge` is user-directed only.
   Per Hugh, **nothing is ever auto-deleted** (no retention cap) — only a successful merge or explicit purge
   removes rows. First-sighting fires a `home/_alert/new` (`kind: live_but_unregistered`) so it never fails
   silent. Additive/safe by default; **enabling on the live ingest fleet is a separate Hugh-gated deploy.**
   Serves [[data-storage-is-primary]].
3. **✅ Sanity sweep — DONE + made periodic 2026-07-10.** `tools/migration_activate.py sweep` lists every
   live-but-unregistered device on a box (quarantine captures + any fresh-but-unregistered `device_last_seen`
   id). `systemd/ha-migration-sweep.timer` runs it hourly and alerts `home/_alert/new`
   (`live_but_unregistered_sweep`). Report-only; merge/purge stays the human-driven quarantine flow. Installed
   box-local on `.210`; **adding to `required-services.yaml` + installing on ha-2 = a Hugh-gated fleet deploy**
   (would otherwise show a supervisor GAP on ha-2), same posture as the quarantine ingest enable.

## ✅ 2026-07-10 (RESOLVED) — E1001 c-office panel SHT40 enrolled (was in ha-2 quarantine)

**Done: `edge/E1001-C-OFFICE-SHT40` is enrolled as `e1001_c_office` (c_office) and logging fresh on ha-2**
(verified in `instance/devices.yaml` + `hot.db`); the quarantine backlog was merged. Original item below.

---
_original item:_
## 🟡 2026-07-10 — (resolved, see above) E1001 c-office panel SHT40 quarantine

The quarantine rollout (ADR-0032) immediately caught a **real** live-but-unregistered device on ha-2:
`edge / E1001-C-OFFICE-SHT40` — the E1001 c-office panel's onboard SHT40 (temperature + humidity). It has
been publishing to ha-2 (via the edge path) since the panel was repointed to the air-gap net, but is **not in
ha-2's `instance/devices.yaml`**, so its readings were being **silently dropped**. They are now **quarantined**
(`ha-2:instance/db/quarantine.db`) — preserved and accumulating, not lost.

**Decision (Hugh, 2026-07-10): LEAVE IT QUARANTINED until E1001 is intaken properly.** Do NOT merge/register
piecemeal. When E1001 gets its proper intake (**ops-domain** per memory `dev-ops-ownership-line`; ties into the
ops `e1001-finish-features` task), fold in the SHT40 as part of it:

```
# on ha-2, once the device identity/area/type are decided as part of E1001 intake:
tools/quarantine.py inspect edge E1001-C-OFFICE-SHT40
tools/quarantine.py merge  edge E1001-C-OFFICE-SHT40 \
    --device-id <chosen_id> --area c_office --device-type sht40 --register
```

`merge --register` replays the **entire accumulated window** into hot.db (lossless recovery) and registers the
device so future readings ingest normally. Note c_office already has `meter_pro_c_office` (SwitchBot Meter Pro)
covering temp/RH, so the panel SHT40 is **redundant** for those metrics — the intake decision includes whether
to record it at all (redundancy is a design goal, but it's a judgment call) vs `purge`. Until then it keeps
accumulating harmlessly (never auto-deleted).

## ✅ 2026-07-10 (RESOLVED — ADR-0033 Phase 3) — air-gap production notification routing

**Built: ha-2 → `.210` → ntfy egress path is live** (`relay-alert-egress` on ha-2 → `relay/alert/out` →
`.210` `relay-alert-forwarder` → local `home/_alert/new` → `ha-ntfy-bridge` → phone). Gated by
`RELAY_NTFY_EGRESS`, **default OFF** (on-network-only, Hugh's preference); flip on for off-network push.
Original item below.

---
_original item:_
## 🔔 2026-07-10 — (resolved, see above) air-gap production notification routing

`ha-ntfy-bridge` runs on the **dev box (.210)** (reading `.210`'s data); ha-2 (production) doesn't run it —
and ha-2 is **air-gapped, so it can't reach an external ntfy server** anyway. Production alerts must therefore
route **ha-2 → .210 bridge → ntfy** (ha-2 publishes alerts to a topic the bridge forwards out). Ties into the
air-gap data-transfer bridge item above. Until then, ha-2's alerts surface only in its BFF banner, not push.

## 🧪 2026-07-08 — Someday (UNASSIGNED): house-wide COMPARABLE air-quality synthesis

Today's `air_quality` (`server/gas_compensation.py` + the `viewmodel` fusion) is a useful **per-sensor** v1
index, but it is **NOT comparable across the house** (Hugh flagged 2026-07-08 — "whether it's consistent
across the house sensors"). Two structural reasons:
1. **Each sensor's index is relative to ITS OWN rolling baseline.** MOX gas resistance varies ~10× chip-to-
   chip, so we normalize each sensor against its own recent cleanest air. Good for one sensor's *trend*, but
   a "45" in the bedroom ≠ a "45" in the office — and the ~2 h baseline window isn't even stable yet (BSEC
   uses *days*).
2. **Sensor TYPES report incompatible metrics:** BME680 → `air_quality` 0–100, SGP40 → `voc_index` 0–500,
   SGP30 → `eco2`/`tvoc`, AirThings → `aqi`/`pm25`/`radon`. No common scale exists house-wide.

**The synthesis project (backend):** (a) map every gas sensor type onto ONE canonical, comparable
representation; (b) long-term per-sensor baseline tracking so "clean = 100" means the same everywhere;
(c) cross-calibrate using the house's redundancy (overlapping rooms + the reliable reference meters, cf.
`viewmodel._resolve_ambient_ref`); (d) anchor to a real scale (TVOC ppb / AQI band) so the number *means*
something. A genuine effort, not a formula tweak.

**Feasible RETROACTIVELY** — thanks to [[data-storage-is-primary]], every raw signal (`gas_ohm`, `voc_raw`,
per-sensor humidity refs) is stored, so the synthesis can be built and run over banked history later. Board
task: `air-quality-synthesis`.

## 📌 2026-07-05 — Action item (UNASSIGNED): device admin in the UI

Expose the device **rename + relocate** maintenance ops as a UI "Services"/admin action — change a device's
**name + location** from the PWA. **Not assigned yet** — where it lands (dev / ops / sw) is TBD (Hugh's call).
Backend is already API-ready: `server.maintenance.{device_migrate.rename_everywhere, device_relocate.relocate,
apply_rename_worksheet}` return structured **report dicts** by design; the runbooks note the intended
`POST /api/v1/admin/devices/{id}:rename|:relocate`. Work = admin-gated endpoints wrapping those cores
(dry-run → confirm → apply, surface the report) + PWA UI, **keeping the hands-off pipeline guarantees**
(reconcile-pause / restart-fleet / sweep-until-settled / old-path retained-clear / verify) server-side.
Board task: `ui-device-admin`.

## 🟢 2026-07-01 (rev-2) — reTerminal D1001 panel: Phases 1–2 + full PWA parity (A/B/C) LIVE + HW-VERIFIED

**The panel is a working per-room control surface + wall app.** ADR-0019 Phases 1–2 done, plus a full
PWA-parity + shared-spec-merge pass (Phases A/B/C). All **hardware-verified** by Hugh. Firmware
`v25-actuator` on device **`.8`** (ota_1), committed **`1dc438a`**; OTA+rollback safe; auto-boots the GUI.
- **Phase 1 (connectivity) + Phase 2 (renderer)** — LVGL tiles from `/api/v1/{sensors,displays}`, MQTT
  `home/+/+/state` live-state, tap-to-detail, actuator on/off via a scoped **operator** `PANEL_TOKEN`.
- **Phase 0 shared UI spec (MERGE)** — `viewmodel.py` `METRIC_CATALOG` is the single source of metric
  presentation; PWA + panel both render sensor graphs from it. **Deployed on `.210`** (`ha-api`/`ha-api-tls`
  restarted) + `GET /devices/{id}/readings?hours=N` (server-computed window for the clockless panel).
- **Phase A** inline expand-below + 72h `lv_chart` per graphable metric. **Phase B** scene bar
  (Home/Away/Sleep via `/api/v1/house`) + **admin lock/unlock** (LVGL keyboard → panel hashes the passphrase
  `SHA256("ha-api:"+pass)` → `/auth/login` → admin JWT in RAM, 5-min idle auto-lock). **Phase C** actuator
  override (`/control/{id}/override`) + hysteresis automation editor (`PUT /control/{id}/policy`),
  admin-gated.
- **Auto-boot the GUI** on first MQTT connect (net/OTA lifeline confirmed first → broken firmware still
  rolls back). **Back button** toggles the screen.
- **Strobe FULLY FIXED** — root cause (Hugh's diagnosis): SPI-flash writes disable the cache during OTA,
  stalling the PSRAM-resident MIPI-DSI framebuffer → the lit panel strobes. Fix: **`ota_task` blanks the
  panel for the whole download** (`bsp_display_sleep`). VERIFIED strobe-free on a v25→v25 flash.

**Hardware state:** factory firmware imaged off-git (`~/reterminal-d1001-factory-backup.bin`; one marginal
64 KB sector `0x600000` zero-filled, health watch item). **Hugh action (still open):** buy a **high-endurance
~32 GB microSD** (Phase 3 recovery role); an **E1001** (~2 wks out) is the abstraction proof (Phase 4).

**CURRENT OPEN / NEXT:**
- **NEXT INITIATIVE → Phase 6: D1001 as a room BLE edge node.** Approved 2026-07-01; runbook at
  [provisioning/reterminal/BLE-EDGE-NODE-PLAN.md](../provisioning/reterminal/BLE-EDGE-NODE-PLAN.md). Run the
  C6 as the P4's BLE radio (HCI-over-`esp-hosted`); port `edge/esp32c6` `switchbot_decode` + observer scan;
  relay `home/<area>/<id>/state`. **Spike 0 first** (prove NimBLE-over-hosted scans — the C6 slave already
  advertises BLE HCI per the Phase-1 boot log). BLE load is the trigger to revisit the `esp_hosted`
  2.12↔2.3 mismatch (Hugh chose "leave it" while WiFi-only was flawless).
- `esp_hosted` host 2.12 vs C6 slave 2.3 mismatch — **deferred by Hugh** (stable; revisit if instability /
  under BLE load).
- **`vendor-harden-review`** (board) — security review of the vendored Seeed drivers (gsl3670 stack-smash
  already patched); harden + report upstream.
- Phase C minor polish ("majority" working); declarative manifest (tier-b); Phase 3 SD recovery node.

---

## ✅ CHECKPOINT 2026-06-27 — AUTHORITATIVE current state (supersedes everything below)
Verified against the live cluster + bus this date.

**SHIPPED + LIVE this session:**
- **First air purifier fully integrated — Levoit Vital 200S (LAP-V201S) → local ESPHome.** Reflashed its
  onboard **ESP32-C3-SOLO-1** in place (no added hardware), cloud severed (VeSync gone; OEM firmware backed
  up off-git at `~/levoit-v201s-oem-backup.bin`). Live on the bus as `levoit-office` (IP `.252`): **reads**
  PM2.5/AQI/CADR/filter%/fan/modes/MCU-version, **writes** fan on/off + speed (proven end-to-end:
  MQTT→ESPHome→TLV→UART→MCU). Recovery via OTA + fallback AP — never needs reopening. Recipe + MQTT topic
  map committed at [provisioning/levoit/](../provisioning/levoit/README.md). Key facts: component
  `github://tuct/levoit` `model: VITAL200S`; MCU UART `tx=GPIO19/rx=GPIO18` (≠ flash pads); MQTT broker
  **`.210` not the VIP** (vip-unreachable-from-wifi); **beachhead-first** flash strategy (WiFi+OTA proven
  before adding the unproven UART component).
- **Tasmota bridge landing zone** (`server/ingest/tasmota_bridge.py`, ADR-pending) shipped earlier this
  session @566ca20 for the incoming SONOFF S31 (G11 wall-power meter → power campaign, then a purifier plug).

**HANDED TO DEV (board `levoit-integration`) — the integration half:**
1. **Prove publishing:** ESPHome→canonical bridge (mirror `tasmota_bridge.py`) → `home/office/levoit_office/state`
   → `hot.db`; add purifier metric units to `writer._UNITS`; registry entry.
2. **Control on the web app:** PWA purifier card (PM2.5/AQI/filter + fan/mode control via `…/command`).
3. **Automations:** PM2.5-threshold → fan (like the dehumidifier on humidity).

**ALSO OPEN (purifier program):** map Auto/Sleep mode control; SONOFF S31 intake (flash Tasmota, install
`ha-tasmota-bridge`); other purifiers — Winix C545 (harder, added-ESP) + 5510 (smart plug). UART adapter
note: add `visko` to `dialout` on the desktop to stop the per-replug `chmod 666 /dev/ttyUSB0` dance.

---

## ✅ CHECKPOINT 2026-06-25 (PM, ADR-0018) — current state
Verified against the live cluster + source this date. Repo `eafa369`.

**SHIPPED + VERIFIED LIVE this session (210 dictator / .245 warm standby):**
- **Node provisioning → record-keeping elevation (ADR-0018) — LIVE.** Triggered by a user report (dashboard
  graphs flat across every time range). Root cause: **210 was elevated to dictator (~06-24) holding only
  ~1.5 d of parquet archive** while `.245` held the full history since 2026-01-07 — the cutover seeded
  hot+config but never the archive (the deep-reconcile ADR-0016 had deferred). **No data was lost.** Built +
  ran the fix as a reusable, gated procedure (Hugh: "build the process, then run the one-off"):
  - `failover/reconcile-parquet.sh` — ROW-LEVEL parquet deep-reconcile, dedup keyed `(device_id,ts,metric)`
    (ADR-0007 idempotency), atomic per-partition rewrite, bidirectional over id_cluster. Matches the
    compactor's `zstd/6/100k` + sorted for column locality (a snappy-default bug bloated the archive
    ~1.5–3.7× before the fix; now a merged partition is *smaller* than the original).
  - `failover/provision-peer.sh` — config-of-record → hot → archive → **HARD GATE** (archive parity vs
    source). `--data-only` for re-provisioning a box whose config is already authoritative.
  - `cluster-doctor` "Archive completeness (ADR-0018)" gate — both dictator-capable boxes' archives must
    converge or it FAILs.
  - **One-off result:** `provision-peer --from .245 --data-only` on 210 → both boxes converged to
    **8,777,107 rows, earliest 2026-01-07**, gate PASS, `cluster-doctor` **18 pass / 0 warn / 0 FAIL**. The
    union recovered **26,128 June rows unique to 210** → pushed onto `.245` too (rsync would have dropped
    them). Dashboard deep history restored (7d/30d/180d ranges verified at the API).
  - **Hard gate proved itself:** it caught a partial first run (an `ssh`-swallows-stdin loop bug merged only
    January) and refused to certify the short archive. Bug fixed; gate worked as designed.
  - **Parquet hash manifest (ADR-0004) reconciled:** the reconcile rewrote partitions, leaving `manifest.json`
    stale → `ha-verify-hashes` would false-FAIL. dev built `tools/rebuild_parquet_manifest.py`; rebuilt + in
    sync on **both** 210 and `.245`.

**ACTUALLY OPEN / NEXT (this session):**
1. **`parquet-manifest-wiring`** (dev owns, acked) — auto-rebuild the hash manifest after a reconcile on BOTH
   boxes (push rewrites the peer's partitions → 210 self-fixed but `.245` had to be rebuilt by hand) +
   `cluster-doctor` manifest-consistency assertion + `--no-push` no-op cleanup in provision-peer.
2. **Archive de-bloat** — existing partitions on both boxes are correct-but-bloated (snappy, ~86 MB); they
   **self-heal to compact zstd on the next reconcile** (no action needed). Forcing a re-compress now is
   optional churn.
3. **Optional VIP-gated `reconcile-parquet.sh --loop`** ongoing deep-reconcile service — deferred (parquet
   diverges only on a compaction-straddling swap; low urgency).
4. **Chart axis polish (PWA)** — `AdaptiveChart` scales its x-axis to the data extent, not the requested
   window; anchoring it to `[start,end]` would make range buttons visibly responsive even with sparse data.
   Nice-to-have, no longer pressing now that the data is there.

---

## ✅ CHECKPOINT 2026-06-25 (AM) — current state
Verified against the live cluster + source this date. Repo `801545f`.

**SHIPPED + VERIFIED LIVE today (210 dictator / .245 warm standby):**
- **R9 API security (ADR-0017) — mechanism LIVE.** HTTPS:8443 (`ha-api-tls`, self-signed SAN incl VIP),
  `/auth/login`+`/auth/refresh`+dual-verify (JWT-or-legacy, admin-gated), PWA `crypto.subtle`. `:8123`
  untouched (healthcheck-safe). cert+VAPID synced in `dictator-files.manifest`. **DEFERRED to post-air-gap
  (Hugh):** operator/viewer per-route split, legacy-bearer deprecation, JWT-login PWA adoption, local-CA.
  Reads stay OPEN on the LAN.
- **Notifications: vendor Web Push DROPPED → MQTT + self-hosted ntfy (E2E verified).** SW won't register on
  a self-signed cert (needs local-CA) + Web Push needs FCM/Mozilla cloud = air-gap-fatal. Now: alert engine
  publishes `home/_alerts` (retained) + `home/_alert/new` (edge) on the dictator; `ha-ntfy-bridge` → self-
  hosted `ntfy:8095` → phone (smoke test reached ntfy HTTP 200). In-app banner kept (confirmed firing on
  the master-bath disconnect). See [air-gap-notify.md](decisions/air-gap-notify.md).
- **Failover HISTORY RECONCILIATION (ADR-0016) — LIVE + verified.** `reconcile-history.sh` bidirectional
  windowed `hot.db` merge over id_cluster SSH; `ha-reconcile-history` VIP-gated 15-min proactive loop +
  `notify.sh` MASTER/BACKUP hook; cluster-doctor convergence check. Live proof: bidirectional merge +
  **convergence Δ0** (primary=standby=14691). Shadow tuner logs a proposed adaptive interval (15 min stays
  fixed). **Closes the data-plane gap — the gate before trusting operational failover.**
- **House scenes (Home/Away/Sleep)** LIVE (ADR-0011 addendum); **phase-b-notify-failover** DONE (notify.sh
  binds ha-relay-coordinator to VRRP role); **openwrt-prestage** DONE (R7800 offline image+config+runbook,
  single-bridge design fixes vip-from-wifi); **add-device-flow** DONE (dev: sensor/actuator/node-enroll).

**ACTUALLY OPEN / NEXT:**
1. **Reconcile shadow-tuning review — DONE 2026-07-03** ([docs/reviews/2026-07-03-reconcile-shadow-tuning.md](reviews/2026-07-03-reconcile-shadow-tuning.md)).
   Verdict **SANE**: 767 samples / 8.01 d, `proposed`=120 s flat (floored), `D`≤4 s — tuner saturated at the
   `I_min` floor, ~100× clear of the `cluster-doctor` red-flag (`I_max/2`=450 s). **Flip DEFERRED** (not for data):
   the new NUC becomes the next dictator (fail over to it, not `.245`), so the reconcile pair becomes 210⇄new-NUC.
   Carry-forward: set `RECONCILE_MODE=active` (opt. `RECONCILE_INTERVAL_S=120`) as a step in the **new-NUC dictator
   bring-up**, validated by the first failover-drill on that pair. Staged, not open.
2. ✅ **Failover DRILL** (`failover-drill`) — **DONE 2026-07-10.** Harness `failover/failover-drill.sh` is
   pair-aware (`--household`/`--airgap`) + reversible with 3 recovery nets (trap/dead-man/`restore`). **RAN
   LIVE both pairs**: household PASSED; airgap (real ha-2 seizure) PASSED after catching + fixing two fence
   integration bugs. Commits 0fde447/80a9b82/b82b855; runbook has the procedure + abort matrix.
3. **OpenWRT cutover** (theme B, router ETA ~2026-07-09, Hugh + window) — prestage READY; clears
   `vip-unreachable-from-wifi` + `broker-auth-posture` + `network-init-tooling`.
4. **Deferred (post-air-gap):** the R9 role/legacy/PWA-JWT items above; **notify-HA** (ntfy+bridge on the
   standby); web-push remnant cleanup; **parquet deep-reconcile** (ADR-0016 deferred lift, device-buffer
   deadline-bounded).

---

## ✅ RECONCILED 2026-06-23 — AUTHORITATIVE current state (everything below is historical log)
Reconciliation after the firmware items below were found stale (node had moved past them). Verified
against the live system + source on this date.

**DONE since written (the older sections below are kept as a record, not a to-do list):**
- **Edge firmware = `v9-bankts`**, running on c6-bench. It already INCLUDES everything the
  "NODE-SIDE LOCKDOWN" + "OTA image-hash verify" items below asked for — verified in source:
  GATT-writes-off-by-default (`gatt_exec.c` `HA_ALLOW_GATT_WRITE=0`), OTA host-pin (`ha_ota.c`
  `HA_OTA_HOST="192.168.0.245"`), and OTA image-hash verify (`ha_ota.c` mbedtls SHA-256 + anti-downgrade).
  → the 🟡 lockdown section and the "OTA image-hash verify" queued item are **OBSOLETE**.
- **`.112` duplicate stack retired** — API (8123) + mosquitto (1883) down/refused (verified from .245).
- **c_office meter battery** = 74% (not 1–2%) — swap item moot.
- **Automation controller + full PWA** — LIVE (control loop, override/policy/manual API, view-model BFF,
  multi-source graphs, °F/°C). ADR-0011 status corrected to Accepted/live.

- **Outdoor-meter history backfill — WORKING (verified 2026-06-23).** The `02` outdoor-read reject is
  resolved in practice: h_bed / c_office / h_bath / attic all have recent **`ble-history`** rows in
  parquet (e.g. h_bed 2,795 rows 6/21→6/22, attic 11,580 6/14→6/22). Pulls run **server-side** (Bleak,
  `server:server>meter_…`); the only recent pull_log failures are transient `connect_fail`/`empty_buffer`
  (range / nothing-new), NOT the format reject. → the btsnoop root-cause + CSV-gap items are MOOT.

**ACTUALLY OPEN (updated 2026-06-24):**
1. **G11 provisioning bring-up** (hardware) — Stage 2 DONE; **`ha-dev` (210) is the LIVE DICTATOR** as of
   2026-06-24. Unblocks Secure-Boot/flash-enc (Phase 8); OTA-host pin still to move off .245 (with c6-bench).
   - ✅ **DONE:** §4 packages (bluez 5.82, mosquitto 2.0.21), §5 BlueZ `--experimental`, §6 venv on
     Py3.13 (pyarrow→18.1.0, install.sh `python3-venv`), §7 units installed; `ha-writer/api/edge-mapper/
     edge-history` + compactor/verify-hashes/gap-watcher timers **active**; `ha-scanner` **active** on the
     onboard MT7922 (`hci0`). **Registry loaded + data LIVE (eve 2026-06-24):** the real
     `instance/devices.yaml` was present but services had started before it — a `ha-writer`+`ha-scanner`
     restart loaded it; **10 of 11 meters now decode to `home/<area>/<device>/state`, `/devices` +
     `/api/v1/sensors` populated, dashboard shows data.** `gh` authed (heisenman); repo pushed through
     `ceeba71`. New: `provisioning/stage2-finish.sh` — idempotent no-LLM Stage-2 finisher (+ `04-post-install.md`).
   - ✅ **BT TRIAL PASSED (2026-06-24):** onboard MT7922 ran ~9.5h overnight with `NRestarts=0`, 0
     "discovery appears dead" stalls, all 10 meters fresh through the morning. **Decision: keep the onboard
     radio — UB500 dongle NOT needed.** ESP32-C6 Wi-Fi relay remains the documented booster for the
     attic/crawlspace corner — `edge/esp32c6/dev-box-relay.md` (deferred: c6-bench feeds .245; use a spare or
     repoint only at cutover; doc now points the C6 at the new `.210` broker).
   - ✅ **STATIC IP CUTOVER DONE (2026-06-24):** box moved `192.168.0.150` → **`192.168.0.210`** (edited
     `/etc/network/interfaces`, backup at `/etc/network/interfaces.bak-150`, applied via reboot). Reconnected
     at .210; all services + 10 meters returned. **Done BEFORE any .245 decommission, per plan.**
   - ✅ **REBOOT TEST (§9) PASSED (2026-06-24):** folded into the IP cutover — after reboot all
     `ha-*`/infra services auto-returned `active`, `ha-scanner` resumed on `hci0` (`NRestarts=0`), data
     flowing within ~40s. `ha-controller` correctly stayed inactive.
   - ✅ **PROMOTED TO DICTATOR (2026-06-24, gated cutover with desktop Claude via `docs/cutover/`):** 210's
     `ha-controller` is LIVE (sole dictator; first decision held the Midea OFF → continuity preserved),
     `ha-api` control plane **MOUNTED** (no-bearer command = 401), weather lane enabled. `.245`'s controller
     was stopped + disabled + unlinked → **no split-brain**. `.245` is now a **warm-standby
     failover — LIVE + TESTED 2026-06-24** (keepalived/VRRP, primary-supremacy auto-demote; full
     fail-over/fail-back cycle passed incl. real Midea actuation — see `failover/` + `docs/cutover/`).
   - ✅ **Aranet RESOLVED — LOCAL to 210, no relay needed:** the `0x0702` or_pattern fix (`ec8511d`) works for
     passive ext-adv after all (the Aranet just advertises slowly; the first 95 s sample missed it). 210 hears
     it directly (`transport: ble-adv`, RSSI −71/−89, MAC `F4:37:5A:68:9F:1A`). **No `.245` bridge —
     `edge/aranet-245-relay.md` is SUPERSEDED.** Robustness: −89 is edge-of-range; durable fix = the
     **ESP32-S3-ETH wired edge node** (deferred post-handoff).
   - ✅ **Weather lane DONE:** `instance/weather.env` present + populated; `ha-weather.timer` enabled, recording
     open-meteo readings to `weather.db`.
   - 🔲 **STILL OPEN (210 as dictator):** (a) **sudo hardening** — password set; narrow sudoers to `ha-services`
     + drop the broad bootstrap grant (`stage2-finish.sh --narrow-sudoers`), do **LAST** (remaining setup needs
     sudo); (b) **broker auth/ACL posture** — 210 is anonymous-on-LAN, `.245` had auth; decide replicate (we
     have `mqtt.env`) vs stay anonymous — couples with (c); (c) **c6-bench repoint** off `.245`→210 (+ OTA host
     pin .245→.210) — edge work, post-handoff; (d) ✅ **failover signaling DONE** (keepalived/VRRP
     VIP + primary-supremacy auto-demote + heartbeat RPC + state-sync; full cycle tested live 2026-06-24,
     `failover/`; remaining refinement = cross-node MQTT `ha/cluster/#` bridge + notify startup-transient);
     (e) **ESP32-C3** edge-node dev.
     §3 dual-NVMe + §8 data-migration N/A here.
2. **PWA/automation software** (ADR-0014):
   - ✅ **R8 device friendly-name/room/hide — BUILT 2026-06-23 (`e81ff34`).** (Still TODO under R8:
     add-new-device + explicit retire-vs-hide.)
   - ✅ **Alerts — BUILT 2026-06-23 (`9208852`)**: low-battery/unreachable/tank-full/override-expiring
     via `GET /api/v1/alerts` (server-side rules, reusable by MCU/push) + a PWA banner. *(Web Push
     delivery deferred — needs push subscription + SW push handler.)*
   - **R9** auth roles + token expiry/rotation + TLS — deferred to ride with the G11 (TLS wants a cert;
     reads are already open on the LAN so a viewer role is moot until reads are gated).
   - ✅ **decision-history "why is it on?"** — BUILT (`4d3da77`, v16): card expander of the last 8 control_log entries.
   - ✅ **strategy-in-UI** (hysteresis vs setpoint) — BUILT (`4d3da77`, v16).
   - ✅ **source-fallback chain** — BUILT (`d7ac15f`, v18): ordered `fallback_sensors`; controller uses
     the first fresh one, logs "(via fallback X)".
   - ✅ **calibration offsets (display-only)** — BUILT (`d7ac15f`, v18): per-(device,metric) offset added
     to chips + graphs; control reads raw. (Decision 2026-06-23: display-only.)
   - ⏸️ **richer schedules + modes/scenes (Away/Home/Sleep)** — DEFERRED (decision 2026-06-23): low value
     with a single actuator; revisit when there are multiple devices to coordinate.
   - ✅ **dew point** — BUILT (`0631caa`, v20): for any sensor with temp+RH, shown in chip + expanded
     (labeled "Dew", v21) and graphable (`?metric=dewpoint_c` computes a paired series). RH kept.
   - ✅ **admin-login bug FIXED** (`166e935`, v19): `crypto.subtle` needs HTTPS/localhost → undefined on
     plain-HTTP LAN, hung the login. Now a pure-JS SHA-256 (self-tested) + non-hanging submit. (Off-LAN
     TLS still the proper fix → with G11.) **PWA is at build v21; all features above are live.**
3. ✅ **Small code cleanups — DONE 2026-06-23 (`4b14d73`)**: removed dead `_parse_env_file`; wrapped the
   `/devices/{id}/command` handler in `run_in_threadpool` so a Midea LAN command (≤40s subprocess) no
   longer stalls the async API. *(Midea token ~18h rotation → folded into the alerts work under #2.)*
4. **(deferred)** per-node nonce/counter to close the 60s ts-replay window; Secure-Boot v2 + flash-enc +
   anti-rollback eFuse → G11 / Phase 8.
- *Operational note:* server-side history pulls see occasional transient BLE `connect_fail` (range) — a
  retry/scheduling concern, not a bug. Not tracked as an action item.

---

## 📋 ~~TOMORROW (2026-06-22)~~ — DONE/MOOT (outdoor history now backfills server-side; see reconciled section)
## 📋 TOMORROW (2026-06-22) — two app-side tasks while Hugh is in the SwitchBot app
1. **Backfill attic/h_bed gap from app CSV** — tonight's broker cutover/flash left ~6–12 min ingestion
   gaps (all sensors briefly; live feed fully recovered). attic/h_bed minutes are BLE-unrecoverable (the
   `02` outdoor-read reject), so re-import an app CSV. ⚠️ **Use `--tz America/Los_Angeles`** (the app
   exports phone-local; wrong TZ reintroduced the original duplicate-band). `import_switchbot_csv.py` is
   idempotent (INSERT OR IGNORE) so overlap is safe.
2. **Capture an app HCI-btsnoop of an attic OR h_bed history pull** (NOT living_room) → the missing piece
   to root-cause the `02` reject (ADR-0009). Android: Developer Options → enable "Bluetooth HCI snoop log"
   → open the attic meter's history in the SwitchBot app → pull the btsnoop log
   (`/sdcard/.../btsnoop_hci.log` or via `adb bugreport`). Then diff the app's read sequence for THIS
   variant vs ours. Why it matters: our format works for living_room_outdoor but attic/h_bed reject it —
   they return ONE 0x69 metadata packet vs living_room's TWO, i.e. a firmware/revision variant the app
   adapts to and we don't. Implement the corrected sequence in `gatt_history.c` (dedicated path still
   writes; no need to re-enable the v4 forwarder write-lockdown).

## ✅ NODE-SIDE RAW-GATT/OTA LOCKDOWN — DONE, shipped in `v9-bankts` (reconciled 2026-06-23; section below is the original 2026-06-21 plan)
Two cheap least-privilege guards (defense-in-depth on top of the existing HMAC signature). Code in
`edge/esp32c6/main/`, `HA_FW_VERSION` → `v4-lockdown`. **Not yet built/flashed** (ESP-IDF + C6 live on
.112 — build there after `git pull`):
- **GATT writes OFF by default** (`gatt_exec.c`, `HA_ALLOW_GATT_WRITE=0`): `write`/`writeseq` steps refuse
  ("telemetry-only node"); `sub`/`read`/`collect` unaffected. Removes the arbitrary-BLE-write authority a
  validly-signed cmd could otherwise wield. An actuator firmware sets `HA_ALLOW_GATT_WRITE=1`.
- **OTA host pin** (`ha_ota.c`, `HA_OTA_HOST="192.168.0.245"`): rejects OTA URLs whose host ≠ the dictator.
  Image-hash gate still applies on top. **Decision (Hugh): pin to .245 now; the G11 supersedes it once
  configured** (then change the define + serve from G11).
- **⚠️ Post-v4 OTA workflow change:** once v4 runs, OTAs must be SERVED FROM .245. Build on .112 → `scp`
  the `.bin` to .245 → run `edge_ota.py --serve-ip 192.168.0.245` there. (The v4 flash itself works from
  .112 — the current v3 node has no pin yet.) Dev alt: build with `-DHA_OTA_HOST=\"192.168.0.112\"`.
- Still-open cheap item (deferred): per-node nonce/counter to close the 60 s ts replay window on authority
  ops. Heavy items (Secure Boot v2 + flash-enc + anti-rollback eFuse) → G11 provisioning phase.

## ✅ CONTROL PLANE GO-LIVE — DEPLOYED & VERIFIED on .245 (2026-06-21)
Live: `dashboard=200`, `no-bearer=401`, `bearer+unknown-device=404` (cryptography installed; control
router mounted). Authenticated control API wired + tested (68 tests green); built in the **server folder**
(`/home/visko/Desktop/Profile/home_automation` = the CIFS-mounted `.245:~/home_automation`, per your
"new work → server folder" instruction). What's live in code:
- `/devices/{id}/command` mounts into the live API **only when the master passphrase is present** (else
  read API runs unchanged — never unauthenticated control). Graceful-degrades on any config error.
- **Admin auth** = `Authorization: Bearer SHA256("ha-api:"+master)` (your SHA-derive choice). **Confirm
  token** `SHA256("ha-confirm:"+master)` stays the separate 2nd factor for sensitive actions.
- PEP sources each device's HMAC key from the encrypted **LUT** by node (`secrets_from_lut`).
- `ha-api.service` gains `HA_MASTER_PASS_FILE` + `EnvironmentFile=-instance/mqtt.env`.
- Fixed a latent FastAPI bug (typed Request/Response params + `from __future__ annotations` → 422) and
  hardened `MqttTransport` (broker-down → clean 504, not a 500).
**TO GO LIVE (supervised, `provisioning/control-go-live.md`):** place `instance/{.master_pass,
node_secrets.enc,control.yaml}` on `.245` → `sudo ./install.sh` + `sudo systemctl restart ha-api` →
verify `control plane MOUNTED` + 401-without-bearer. **Node-side caveat:** no actuator firmware consumes
`home/<area>/<dev>/cmd` yet (c6-bench only does edge gatt/history/ota), so `control.yaml` stays minimal
until the first actuator — the server plane is the deliverable here.

## ✅ BROKER AUTH/ACL CUTOVER — COMPLETE (2026-06-21)
Broker flipped from anonymous to authenticated + topic-ACL'd on `.245`, live and verified. Identities:
**dictator** (all server services — writer/scanner/edge-mapper all authenticated + connected) and
**c6-bench** (the edge node — reconnected, `online ota_1 v3-otahash`). Anonymous pubs now refused;
ACL enforced. Code prerequisite (`server/util/mqtt_creds.py` wired into every client + `EnvironmentFile`
on the units) shipped in `db2db25`. Two gotchas hit + documented in `provisioning/broker-auth-cutover.md`:
(1) `mosquitto_passwd -c` writes the passwd file `root:root 0600` → broker (runs as `mosquitto`) can't
read it → rejects everyone even with correct creds; fix `chown mosquitto:root` + `chmod 0640`. (2) the
`instance/mqtt.env` `CHANGE_ME` placeholder connects fine on the anon broker (false positive) then fails
the instant auth flips — set the real pass before flipping. **Next gate for control go-live: API auth +
mount the control router (issuer sources node secret from the LUT; confirm = SHA(master)).**

## ✅ Attic "duplicate data" — FULLY RESOLVED (2026-06-21)
API hot-wins dedup deployed (you ran it) + deeper remediation run (`fix_meter_reimport.py`): backed up,
purged **438,068** tangled attic `csv-import` rows from parquet (~2.4× overlap), re-imported the clean
**179,396**. Verified: 6/18 band gone (single 16.78 °C), Apr 21 clean, 1440 rows/1440 unique-ts per day
(no dupes). Backup at `instance/db/backup-20260621-202947`. Next compaction folds the corrected hot
rows into parquet cleanly.

## Attic "duplicate data / one set wrong" — ROOT-CAUSE (kept for reference)
- **Cause:** a timezone-corrected CSV **re-import** landed in `hot.db` for dates already compacted to
  **parquet**, so the readings API returned BOTH rows at each timestamp → the duplicate band.
- **Which was wrong:** parquet (the pre-fix import) held **time-shifted** values; hot (the corrected
  re-import) matches the **live ble-adv sensor to ~0.2 °C** (verified 6/21). So hot is correct.
- **Fix (`005d031`):** the API now dedups hot/parquet by `(ts,metric)` — **hot wins**. Stops the band
  wherever the corrected re-import overlaps (the last ~7d).
- **Deeper remediation — TOOL READY (`tools/fix_meter_reimport.py`, validated on synthetic data).**
  Backs up first, purges the device's csv-import rows from BOTH hot.db + parquet, then re-imports a
  fresh CSV correctly. Your fresh full dump is on `.245` at `~/home_automation/attic s wall_data.csv`
  (Apr20→now, 89,700 rows, format matches the importer). **Run on `.245`** (autonomous prod writes are
  classifier-blocked, so this is yours to run — or say "run it" and approve):
  ```
  git -C ~/home_automation pull            # get the tool
  cd ~/home_automation
  venv/bin/python tools/fix_meter_reimport.py --device-id meter_attic_south_wall \
      --csv "$HOME/home_automation/attic s wall_data.csv" --area attic \
      --device-type switchbot_meter_outdoor --dry-run      # preview, then drop --dry-run for real
  ```
  No API restart needed (it reads the DB live; the hot-wins dedup is already deployed). Next 02:00 UTC
  compaction folds the corrected hot rows into parquet cleanly.

## Decision — confirm-PIN = SHA(master) ✅ (your idea, 2026-06-21)
Accepted and actually elegant: set `confirm = SHA256("ha-confirm:" + master_passphrase)`. SHA is
one-way, so the **hot** confirm value (typed/transmitted often) never reveals the **cold** master
(which encrypts the secrets LUT) — that resolves my blast-radius concern while keeping ONE secret to
manage. Master passphrase = `CHANGE_ME_master_passphrase` (stored gitignored / via env, never committed). TODO: wire the
SHA-derived confirm into the verifier + bake per-device secrets via the enrollment tool.



Running list maintained during autonomous work sessions. Newest section on top. Guiding philosophies
(stated 2026-06-21): **security over the air** + **flexible modular infrastructure** between
dictator / failover / edge nodes / endpoints.

## Decisions — ANSWERED 2026-06-21
1. **Unsupervised flashing** — ✅ Cleared to OTA without you, IF all edge-node (server-side) work is done
   first, then firmware batched. (For OTA-security I still use a safe 2-step: prove signed-OTA verify
   additively, then remove the unsigned fallback — no lockout even unsupervised.)
2. **Actuator config layout** — ✅ separate files (`instance/control.yaml` + `instance/control_secrets.yaml`). Done.
3. **Second factor = SOFTWARE only** — ✅ not all endpoints have buttons → confirm is a software PIN/token
   at the API (built: `confirm_pin` + verifier). The only *physical* path is firmware flashing, which
   should EVENTUALLY be cable-from-the-G11 (the "scary" op). OTA = dev/break-glass. (Captured in ADR-0011/0005.)
4. **Mode mechanism** — ✅ built (deadband + dwell). Real power/UPS input drivers still TBD hardware.

## ✅ Enrollment + confirm — BUILT (2026-06-21)
5. Per-device secrets: `tools/enroll_node.py` → encrypted LUT (`instance/node_secrets.enc`, master
   `CHANGE_ME_master_passphrase` in `instance/.master_pass`). Physical-presence: emit `secrets.h`, cable-flash from G11.
   c6-bench seeded. 6. Confirm = `SHA256("ha-confirm:"+master)` (`secret_store.make_confirm_verifier`).
   DEFERRED to control-go-live: mount control router + issuer sources node secret from LUT; LUT→.245.

## Done live this session (2026-06-21)
- ✅ **Signed-only commands incl OTA** — deployed C6 (now `ota_1 v2-sec`) requires a valid HMAC
  signature for every directive; unsigned OTA rejected. OTA directive authenticated.
- ✅ **Latent broker creds** compiled into the C6 (`HA_MQTT_USER/PASS`, ignored on anon broker) —
  the cutover prerequisite is now in firmware.

## Queued (need you / coordination)
- **OTA image-hash verify** (the remaining OTA-security gap): firmware should verify the downloaded
  image's SHA-256 against the signed value before flashing (defends a compromised image-server/URL).
  Needs the chunked `esp_https_ota` path (hash-before-commit). `edge_ota.py` already sends the signed
  sha256; only the firmware check is missing. Best done as the next supervised flash. (Endgame per
  ADR-0011: firmware via cable-from-G11; OTA = break-glass.)
- **Broker auth/ACL cutover** — ✅ **DONE & verified 2026-06-21** (see resolved section at top). Broker
  is authenticated + ACL'd; dictator + c6-bench live. New nodes: enroll → set their broker pass with
  `mosquitto_passwd -b /etc/mosquitto/passwd <node> '<secrets.h pass>'` + add an ACL stanza.
- **Control API** goes live only AFTER broker auth + API auth (else unauthenticated control).
- **Confirm-PIN store + admin API auth** (decision #6 above).

## Open / deferred (lower priority)
- ✅ Outdoor history read (`02` reject on attic/h_bed) — RESOLVED 2026-06-23: all outdoor meters now
  backfill `ble-history` via server-side Bleak pulls (no btsnoop needed). See reconciled section at top.
- c_office meter **battery swap** (1–2%) — physical.
- **✅ ARANET FULLY INTEGRATED (live via ha-scanner on .245 + web app + 90d history).**
- **Aranet — DECODER + LIVE RELAY DONE & validated (2026-06-21).** Corrected to mfr 0x0702 ext-adv;
  `tools/aranet_relay.py` decodes + publishes canonical state (radon/temp/pressure/humidity/battery).
  Live-validated from `.112` (radon 10 Bq/m³). Registry MAC fixed locally (placeholder→F4:37:5A…).
  **SCANNER LOCATION — RESOLVED (2026-06-21):** with the Aranet moved downstairs, **`.245` (server)
  sees it at RSSI −64** (better than `.112` at −78) and its BlueZ already receives the `0x0702` ext-adv.
  So NO dedicated crawlspace node is needed for this spot — the server can scan it. CLEANEST PERMANENT
  PATH: **teach the running `ha-scanner` to also decode manufacturer `0x0702`** (it already receives the
  packets via BlueZ) → one scanner, both SwitchBot + Aranet, no extra process. Small `scanner.py` change
  + a deploy (restart ha-scanner — your OK). History (`get_all_records`) can also run from `.245`. (90-day
  radon history already imported.)
  - **History pull DONE** (`tools/aranet_history.py`): 30 days / 4320 records backfilled from the desk
    via the `aranet4` lib (GATT), idempotent. `aranet_radon` now on the dashboard. Re-run anytime in
    range to top up. ONGOING live data needs the relay running somewhere in range (placement decision).
  - **Deploy note:** `.245`'s registry also needs the real Aranet MAC if a scanner runs there.
- Retire `.112` duplicate services (`sudo systemctl disable --now ha-api ha-writer mosquitto`) — your sudo.
- G11 provisioning bring-up (arrives ~2026-06-23) — your hardware step + on-device LLM.

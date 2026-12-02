# Unified control law — temperature, humidity, air quality across every actuator

**Status (2026-11-12): L1–L2 built and running in shadow on ha-2** (Hugh: "implement L1-L3 and let's run them a
few days collecting data"). L3 fits done ([unified-control-law-l3-fits.md](unified-control-law-l3-fits.md)),
loaded into `server/control/law/models.py`. Nothing commands a device; the law logs what it would do in
control.db `law_shadow` every 5 min, next to what the rules did. Switch-over (L4) is per device, with Hugh's
approval. Code: `server/control/law/` (`bands`, `models`, `solve`, `shadow`); API `GET /api/v1/law`, `PUT
/api/v1/control/house/law`; PWA "⚖ Comfort" (top bar). Runbook Entry 4c.

**Origin (Hugh, 2026-11-12):** the house can be controlled for temperature and humidity, with the systems already
installed, by one unified law. Air quality dials in later; until then a rough rule applies: worse air drives the ERV
and the purifiers higher. "The law is an algorithm and the critical inputs are user-selected bands for
temperature, RH, AQ (the last being more fuzzy and fungible)." "This should eventually go into the PWA."

It generalises the dehumidifier study's Phase 4 law ([dehumidifier-efficiency-study.md §5](dehumidifier-efficiency-study.md))
from water alone to all three quantities, and absorbs the ERV dew-point law (`server/control/dewpoint_law.py`) as
the ventilator's part of it.

## 1. Principles

1. **An algorithm with user settings, not a tuned controller.** The user sets the bands. The algorithm holds the
   house inside them at the least cost. Nothing house-specific is hard-coded: the actuators, their models and the
   bands are all data.
2. **Bands are the inputs.**
   - Temperature and RH bands are **firm**. Leaving one is a violation the law must act on, cheapest lever first.
   - The AQ band is **soft and fungible**. Its weight lets it give way when a firm band needs the same actuator
     (for example, the ERV off for a wet night while the air is only mildly worse).
3. **Actuators are found by function, not by name.** The law gathers its levers from control.yaml's `function`
   tag (`server/control/functions.py`): `condition_temperature`, `dehumidify`, `ventilate`, `circulate_air`,
   `purify_air`, and later `shade`. A unit added later (an AC, a second ERV) joins without code changes once it
   has a function tag and a model.
4. **Each actuator carries a model of its effect, with a confidence.** Missing or weak model: that device keeps
   its current simple rule. So the law improves as the data fills in, without new code paths.
5. **Doubt pushes nowhere.** A stale or contradictory input zeroes its term (the dew-point law's rule, kept).
6. **Precedence is unchanged.** Safety interlocks, operator overrides, scenes, schedules and grid shed
   (ADR-0037) all beat the law, exactly as they beat today's rules.
7. **Shadow first, then one device at a time** (study §5). The PWA shows the shadow decision next to the actual
   one until Hugh switches a device over.

## 2. Inputs (user settings)

| Setting | Shape | Default (today's behaviour) |
|---|---|---|
| Temperature band | low/high °F, house-wide or per room, optional day/night | the thermostat's own setpoints (the comfort ranges in control.yaml: heat 62–74 °F) |
| RH band | low/high %, house-wide or per room | the dehumidifiers' current thresholds (48/45 Aprilaire, 46/43 Midea) |
| AQ band | a floor on the unified AQ index (ADR-0035, 0–100, lower = worse), plus a weight | the ERV's live bands (≤ 60 → high, ≤ 75 → med) |
| Cost basis | `kwh` or `money` (electric $/kWh, gas $/therm) | `kwh` |
| Per-device enrolment | `rule` (today's policy) / `shadow` / `law` | `shadow` |

- **RH or dew point?** The user sets RH, because that's what people feel and read. Internally the law controls
  the water content that RH implies: dew point at the band's temperature. RH then doesn't swing just because the
  temperature moved (study §5). In winter the RH ceiling is also limited by window condensation, which the law
  reports as a warning when the user's band would cross it.
- Settings live in control.db `house_setting` (key `law:bands`, `law:cost`), reusing `control_store`'s JSON
  key/value. No new table for settings.

## 3. Actuator models

One model per actuator kind, chosen by `function` + `device_type`. A model answers, for the current conditions
(indoor T/RH, outdoor T/RH, AQ, time of day):

- **effect** per hour at each of its levels: Δ house temperature, Δ house water (g/h), Δ AQ;
- **cost** per hour at each level: kWh electric, therms gas;
- **limits and interlocks:** minimum on/off times, needs-the-blower, cold limits, safe states;
- **confidence:** `good` / `rough` / `none`, plus where the numbers came from.

The current inventory:

| Actuator | Temperature | Water | AQ | Confidence today | Source / gap |
|---|---|---|---|---|---|
| Furnace (`condition_temperature`) | heat | small drying | **a VOC source**: closet VOC +119 at 10 min when the blower starts with the call (16 calls), +53 when it's already running (28) | **none** for heat | gap: a heat-loss model (UA, thermal mass), fittable from thermostat runs + outdoor T, data on file |
| Blower (`circulate_air`) | mixes | required by the Aprilaire | spreads ERV/purifier air | rough | rated tap airflow, 150 W assumed (not metered) |
| Aprilaire (`dehumidify`) | +0.6–0.8 kW into the supply | ~0.7 L/kWh at dew point 7.5–9.5 °C | — | rough | study G2b; method-B evening dips unexplained (study §6b 11-12) |
| Midea (`dehumidify`) | +0.48 kW, one room | ~1.04 L/kWh (bucket) | — | good (efficiency), one room | study 11-10 bucket |
| ERV (`ventilate`) | heat recovery | moisture exchange ∝ cfm × outdoor−indoor AH (fitted 0.035–0.055 per 100 cfm) | the only fresh-air source | rough (water), none (temperature, AQ) | gaps: sensible recovery (`supply_temp_c`, which air stream it reads is unverified); AQ response (the off/min/high nights 11-10 → 11-12); the ERV's own cold schedule |
| Purifiers (`purify_air`) | — | — | particles only; the VOC-based AQ index barely sees them | none | gap: is the Levoit PM2.5 populated? (living-room unit was stuck at 983) |
| Shades (`shade`) | solar gain | — | — | none | not installed |

**Heat is not waste in winter.** A dehumidifier's heat replaces furnace heat while the house is calling for it,
so its net cost is its kWh minus the gas it saves. That makes the ranking depend on the cost basis. In summer
(or with the house above its temperature band) the same heat is a penalty.

## 4. The algorithm (one tick)

1. **Read** the house: per-room T/RH, house dew point, AQ, outdoor (sensor cross-checked with Open-Meteo), each
   input's age. Stale input → its term is 0.
2. **Errors:** for each band, how far outside it (0 inside), scaled by the band's width. A firm band is an error
   to clear. The soft AQ band is a weighted error.
3. **Candidates:** for each enrolled actuator, its levels' predicted effects and costs from its model, within its
   limits and interlocks (Aprilaire on ⇒ blower on; ERV inside its cold limit; minimum on/off times).
4. **Choose** the cheapest set of levels that clears the firm errors within a horizon (the house buffers water
   ~26× its air volume, so the humidity horizon is hours, not minutes), then spend on the AQ error by its
   weight. Small, greedy, explainable: the actuators are few, so try combinations rather than optimise
   generally.
5. **Hysteresis and holds:** same rule as the dew-point law. A bigger move in the same direction is taken at
   its edge. A smaller or reversing one only once the inputs, nudged back, no longer support the current one.
   Then the minimum hold.
6. **Explain:** every decision carries the errors, the levers considered with their cost per unit, and the
   reason the winner won. This goes to control_log and the PWA, the way the dew-point law reports its terms.

**Outdoor drying (Hugh 2026-11-17):** while RH is in or above its band and outdoor air is drier (indoor − outdoor
dew point ≥ `outdoor_drying.on_dp_c` 1.5 °C, held to `off_dp_c` 0.75 °C while the ERV already runs at its top
level: the ERV dry boost's live thresholds), the ERV is wanted at its top level, priced like an AQ want. Below the
band the firm "no drying" term ramps it down. Hugh: the house's water generation has been steady, so getting
ahead of it is always temporary; no more complexity until a different condition shows up. Before this, the law
disagreed with the dry boost on 249/267 ticks of 11-16/17 (it wanted low/med for AQ only); replayed with it, 267/267.

*Aligned to the rules (Hugh 2026-11-19):* outdoor drying stops when the living room reaches the band's min (40 %)
and restarts above min + `restart_rh_pts` (41 %), as the rules ramped down that morning while the law kept high; the
AQ step is 15 (was 10) and the floor edge counts, so the ERV wants med at AQ <= 75 and high at <= 60, the ERV rule's
own bands. Replayed on 11-18/19's 413 ticks: 396 agree; the rest are the law ramping down at 40 % in the living room
while the dry boost (house-mean RH, 39 % floor) kept going.

*AQ edge hold (Hugh 2026-11-21):* a running ventilation or purifier level holds while the AQ index is within
`aq.deadband` (5) points of the band edge it would cross, the rules' own ±5 hold (`automation.py`,
`threshold_ranged`). So med goes to low at AQ > 80, not 76, and low to med at <= 70. Before it, on 11-21 09:00–17:36
PST the index sat at 74–80 and the law changed the ERV level 8 times against the rule's 2 (ERV 66/96 agreed);
replayed with the hold: 2 changes, 97/97.

*Cost check (Hugh 2026-11-20):* in band, water removed early is worth at most what the cheapest dehumidifier would
spend removing it later, so outdoor drying is wanted only while the extra water (top level vs the AQ level) is worth
at least the extra fan + heat-loss cost, on the cost basis (`outdoor_drying.cost_check`, default on; started at a
ratio of 1, held to 1 − `cost_hyst` 0.2). Above the band the water need prices drying itself, so no check. On the
money basis while heating the Midea's water is cheap (its heat is credited against gas: ~$0.04/h for ~480 g/h), and
the ERV's high-vs-low fan alone (~99 W) costs more than the extra ~90–150 g/h is worth, so **in-band outdoor drying
is off whenever the house is heating**; it comes back outside heating in mild, very dry weather. Hugh's ask was cold
weather ending it sooner; the numbers say heating alone does. The law still runs at least low for AQ: "off entirely"
is a separate decision. Shadow fix the same day: the law's hysteresis (drying to the middle, the outdoor-drying
restart) now runs on its own held answers, not the rules' levels; on the rules' ERV-high it read "already at top"
and restarted at 41 % after a one-tick dip to 40 (11-20 03:27, 04:59).

*Live too (Hugh 2026-11-20 evening: "move the ERV toward the law"):* the live dry boost takes the same check —
`dry_boost.cost_check: true` on erv_attic's policy. While RH on the law's band sensor is in its band, the controller
asks `drying_worth` (the law's own models, `law:cost` and `law:params`, re-asked every 5 min and on each boost
flip) before boosting; above the band, or on any failure, the boost runs as before. The rule keeps its own
house-mean RH floor (39 %) — the law's living-room 40/41 % is not copied in.

*Below the band, AQ ventilation stays (Hugh 2026-11-21: "air quality trumps heat savings"):* the firm "no drying"
term now counts the dehumidifiers and ventilation **beyond** the AQ level, not the AQ level's own water. Overnight
11-20/21 the living room reached 39 % and the law had the ERV off on 41 ticks while AQ fell to 58; it now keeps the
AQ level (the rule's behaviour).

**The rough AQ rule (until the AQ model exists):** AQ below its band raises the ERV and the purifiers one level
per `aq_step`. The ERV half is the dew-point law's AQ force, which already exists. **Furnace link:** a heat call
is a predicted VOC rise, larger when the blower starts with the call, so the law may give the ERV and purifiers a
short pre-emptive push on the call. Off by default. Whether the rooms see what the closet sees still needs
checking.

## 5. Modules (decomposition before code, Principle 3)

| Module | Job | Reuses |
|---|---|---|
| `server/control/law/bands.py` | settings schema, defaults from today's policies, per-room/day-night resolution, validation | `control_store` `house_setting` |
| `server/control/law/models.py` | the actuator model registry (by function + device_type): effect, cost, limits, confidence | `functions.py`; study fits (constants first, refit later); `dry_boost.conditions` for outdoor cross-check |
| `server/control/law/solve.py` | **pure** tick: (house state, bands, models, current levels) → plan + explanation | `dewpoint_law` (the ventilator part; its forces become the ERV model's effect) |
| `server/control/law/shadow.py` | runs the solver every tick, logs plan vs actual into control.db `law_shadow` | the AQ v2 shadow pattern |
| controller hook | for devices enrolled `law`, the plan replaces the rule's output at the same point the dew-point law hooks in today, below overrides/scenes/schedules | `controller._apply_dewpoint_law` placement |
| `server/api/control.py` + viewmodel | GET/PUT the bands/cost/enrolment, expose the shadow view | existing policy validation + `vm.controls` (ADR-0013: author once in the BFF) |
| PWA: "House comfort" panel | bands (sliders, °F, per room optional), cost basis, per-device rule/shadow/law, each actuator's model confidence, today's shadow vs actual with the explanations | `RangedSettings` patterns in `server/web/app.js` |

## 6. Stages

| Stage | What changes live | Needs Hugh |
|---|---|---|
| L0 | this design | review |
| L1 | settings + API + PWA panel; defaults mirror today's rules, so nothing changes | — |
| L2 | models from the existing fits + solver + shadow log | — |
| L3 | fill the gaps from data on file: house heat-loss fit, ERV AQ response (the three ERV nights), ERV sensible recovery, furnace VOC reach into the rooms, purifier PM | — |
| L4 | per-device switch-over from the PWA, ERV first (it's already law-shaped) | approve each device |

The study's Phase 3 rotation still runs underneath: it's what turns the dehumidifier models from rough to good.

### As built (L1–L2, 2026-11-12)

- **Bands** (`law:bands`): temperature °F on the five-room mean, RH on `meter_pro_living_room` (the meter both
  dehumidifiers run on), AQ floor 75 / weight 1 kWh-per-missing-level / a level per 10 points, horizon 3 h.
  Defaults: 68–76 °F, 40–46 % RH. House-wide only for now; per-room and day/night bands come later.
- **Cost** (`law:cost`): `kwh` (electricity only, the default) or `money` (electric $/kWh + gas $/therm; heat
  credited against the furnace's gas while heating, charged at AC COP 3 while cooling).
  **Set on ha-2 2026-11-16 ~21:15 PST (Hugh):** `money`, electricity $0.18/kWh (Portland General Electric, Hugh's
  figure), gas $1.60/therm (NW Natural, an estimate: the OPUC-approved 10-31 increase of $6.30/month = 7.3 % on
  54 therms implies ≈ $1.60 all-in; EIA's 2025 Oregon average $1.61; replace from a bill). Furnace heat then costs
  ≈ $0.057/kWh, a third of electricity. The AQ weight moved 1.0 → 0.18 with it ($ per level short, so the trade-off
  against cost is the same as 1.0 kWh/h was).
- **Water need:** the excess over the band's top × the house's buffered volume (520 m³ × `buffer_x`) ÷ horizon;
  `buffer_x` = 2.2 since 2026-11-15 (Phase 4, l3-fits §8; 3.7 from 11-13, §7; the Phase 1 26× is the
  multi-day figure and made 1 % RH ≈ 880 g/h, so the law ran both units or neither). Both dehumidifiers together
  count the Midea at `midea.with_aprilaire` (0.26): they dry the same air (§8). Drying starts AT the band's top
  (the rules' `on_above` is ≥; until 2026-11-26 the law waited for > top and missed the Midea's 05:12 start at
  46.0 %) and runs to the band's middle (today's on-high/off-part-way hysteresis); the need is the excess over the
  middle from the start. Below the band: no drying. Replay 11-21 → 11-26: Midea 1198 → 1202/1202, nothing else moved.
  **2026-11-27 (Hugh): a run goes past the band's bottom, to `rh.min − rh.dry_past`** (default 1; the meter reads
  whole %, so 43 − 1 stops at a reading of 42). The first humid day on Law (11-26 14:39–19:26 PST) stopped at the
  middle (≈ 44 %): 6 Midea runs of 16–27 min where the rule (46 → 43) makes one long one, and a compressor spends
  each run's first minutes chilling its coil. Only the stop point moved. The need's SIZE is still the excess over
  the middle, held at the band-top start's size (half the band) below it and tapering to 0 at the stop, so the
  deeper stop never calls the Aprilaire in alongside the Midea when the start didn't. Below the band with no run
  going: still no drying. PWA: Comfort → Goals → "Dry past bottom".
  **2026-11-27 — a modelled thermostat owns temperature.** At 06:00 PST the day goals raised the band to 70 °F with
  the house at 69.7: the firm temperature term ran the Midea in band (RH 44) as a heater, and when RH reached 42 it
  switched the ERV OFF with AQ 77 under the floor of 80, to stop its heat loss — against "air quality trumps heat
  savings" (Hugh 2026-11-21). With a `condition_temperature` device modelled the term is gone (the thermostat holds
  the band; the heat stays in the cost, credited against gas while heating); without one it stays firm.
  **2026-11-27 — each purifier runs on its own room's AQ** (Hugh: "tied to their paired sensor"): the sensor its
  automation policy names — the card's picker, so single / fallback / mean / worst all carry over (`House.aq_by`,
  read by `_pick_source` like the rule). Overnight 11-26 c_bed (room 68) ran speed 1 on the ERV's mean of 4 rooms
  (80) where its own rule says 2. No fresh room reading: the house AQ, labelled "(house AQ)" in the reasons.
  **2026-11-27 — thermostat setpoints hold the rooms, not the hall** (Hugh: "round up for the thermostat"). The
  Venstar reads its hall sensor (72.0 °F at 07:30 PST) while the band is the rooms' mean (69.5): heat set to 70, it
  sat idle with the rooms under the band. `law/thermo.py`: setpoints = band + the smoothed (30 min) thermostat −
  rooms offset, capped ±4 °F; heat rounded up, cool down, whole °F, 0.25 °F slack at a degree edge, cool ≥ heat + 2.
  `bands.thermostat_offset` {enabled, max_f, tau_min}. The PWA row shows the setpoints and the offset
  (`law:thermo:<id>`). Re-check: runbook Entry 4e.
  **Same day, superseded as the default — explicit heat-to / cool-to** (Hugh: "many people prefer a specific
  temperature … heating or cool regardless … I could just set 74 as my heating setpoint, based on my experience
  where I am, and that doesn't require a computer to try to guess"). `temp_f.min` = HEAT TO and `temp_f.max` = COOL
  TO, written to the thermostat as set and read by its own sensor. They're whole °F and **independent** (Hugh: "do not
  in any way couple the heat to and cool to values. They are not correlated" — a first cut imposed cool ≥ heat + 2
  and refused his save). The thermostat's own `setpointdelta` is an Auto-mode rule only (Venstar spec; 10-26 live:
  Off took 73/74), so venstar_api enforces it only in Auto. A schedule may set either alone. The stored keys are
  unchanged, so the saved goals and schedules carry over. `thermostat_offset.enabled` defaults to
  false, kept as an option. With a thermostat modelled, the rooms' mean is not held to these numbers: no temperature
  error, and the reasons say "the thermostat holds heat to X / cool to Y °F (rooms Z °F)". The PWA labels say
  "Heat to" / "cool to", and the thermostat row shows its reading and the rooms'.
  **2026-12-01 (Hugh: agreed) — a dehumidifier run in progress carries on to the stop.** While the ERV ran high for
  AQ (11-28 and 11-30 evenings, painting), the Midea started at 46 % and, once its 10-min min-on hold ran out, the
  ERV's ESTIMATED drying (110–160 g/h at a 3–5 °C dew-point gap) "covered" the ~109 g/h need, so the cheaper ERV
  alone won and the Midea went off. RH didn't fall (44–47 % for 3 h on 11-30, 19:38–22:37 PST: 4 runs of 16–38 min
  before one full one). Now any combination that turns OFF a running dehumidifier while the run's need is > 0 carries
  that need as firm shortfall. The ERV's estimate still decides whether a run STARTS; it never ends one early. Open:
  the ERV's latent estimate looks high at these gaps (no RH fall on high alone) — an L3 fit, not changed here.
  **2026-12-01 evening (Hugh) — tier thresholds, and every off parks the Midea.** The law held the Midea off from
  46 to 47 % (ERV on high put at −306 g/h against a need of 106–176 g/h; RH rose with it, paint drying). In the
  meantime the Midea ran itself: the law's off is Set mode, and its own target had been left at 35 %, on a sensor
  that reads ~10 points low (fan cycling, a 3-min compressor run at 21:28 PST). Two changes:
  - **Tiers:** `rh.force_1` (Midea) and `rh.force_2` (Aprilaire), % points above `rh.max` (defaults 2 and 4).
    At or above a tier's threshold, a combination with that dehumidifier off carries firm shortfall, whatever
    the ERV's estimate. Once on, the run carries on to the stop.
  - **Park on every off:** the controller now parks the setpoint at its inert end (85 %) on every off, not just
    a manual pause (Hugh: "truly get it out of the way"). Without a controller the Midea is therefore inert, not
    a backstop. Re-check: runbook Entry 4f.
- **Search:** every combination of the dehumidifiers (off/on) × the ERV's levels, ranked by (firm shortfall, cost
  + AQ shortfall × weight, changes). Purifiers by the rough AQ rule. The thermostat gets the band as its setpoints.
- **Shadow:** 15-min hold on the law's own answers; enrolment `rule` leaves a device out of the comparison.
- **Models** (`server/control/law/models.py`): Midea 480 W at 1.04 L/kWh (good); Aprilaire 580 W + blower 150 W
  at 0.75 (rough); ERV 0/66/92/125 cfm, latent pass-through 0.3 (rough), sensible recovery unknown; furnace and
  house heat: none. L3's fits land in `house_setting` `law:params` with the same keys.

### As built (L4 back end, 2026-11-26)

Hugh 2026-11-26: "create the law on the back-end for all of the devices". Built; **nothing is enrolled `law`** — each
device's switch-over is Hugh's choice (from the PWA, design pending: §6 L4).

- **Enrolment** (`law:enrol`, `bands.ENROL_MODES`): `rule` (own automation, not compared), `shadow` (default: own
  automation, compared), `law` (the law drives it). `PUT /control/house/law` refuses device ids not in the control
  registry. "Manual" stays what it is today: the device's automation policy `enabled: false` (the controller then
  doesn't tick it at all, law or not — 11-26: `purifier_c_bed` sat off for days after a brownout because its
  policy was disabled, so nothing re-powered it).
- **Hook** (`controller._apply_law`): for a device enrolled `law`, the law's held answer (`Shadow.decision`)
  replaces its rule's final answer (after dry boost / wet trim / dew-point law / outdoor gate) — only when the
  resolver's layer was `rule` or `default`. Above the law, unchanged: safety interlocks, overrides (incl. the
  study's), scenes, schedules, the study's ventilation hold. Below it: the airflow interlock (re-applied to the
  law's answer) and the coil dry-out ventilation floor. Dehumidifiers still pass `_gate` (min on/off); level
  devices (ERV) and ranged ones (purifiers) take the level directly. Log source `law`, reason
  `law -> <label>; own rule: <what the rule said>`.
- **No fresh decision:** for `STALE_S` (15 min) after a controller start the device holds as it is (the law
  first decides 2 min in, and a rule answer in between would flap it); after that, or if the law stops deciding
  for 15 min, the device runs its own rule (`…; law decision stale -> own rule`). A law fault can't strand a device.
- **Thermostats** (`controller._apply_law_thermostats`): enrolled `law` → heat setpoint = band min, cool = band
  max, one write per channel per 10 min, cool first when raising heat (setpoint delta). The law never changes the
  MODE, and holds off (logged once) while the thermostat's own schedule or away is on, or its state is > 15 min old.
  A setpoint changed at the wall is set back within ~10 min — that is what `law` means for a thermostat.
- **The record:** `law_shadow` gains a `rule` column (migrated in place): for each law-driven device, the level its
  own rule would have chosen. `GET /api/v1/law` adds `rule_agreement_24h` (law vs that rule) next to
  `agreement_24h` (law vs what the device did).

### As built (PWA, holds, schedules, Manual restore — 2026-11-26)

Hugh 2026-11-26: a PWA panel that sets the goals and, per device, Manual / own automation / Law; Manual comes back
after a power cut (q1 "yes"); a manual set of the thermostat is recorded in the PWA (q2); one set of goals now,
with schedules available (q3); the ERV waits for the panel, Hugh flips it (q4).

- **Modes** (`law/modes.py`): a view over existing settings — Manual = policy `enabled: false`; Own automation =
  enabled + enrolment `shadow`; Law = enabled + `law`. `PUT /control/house/law {modes: {id: manual|auto|law}}`.
  A device without a policy (the thermostat) has no "own": Manual leaves it alone, Law holds it at the band.
- **Holds** (`law/holds.py`): a successful PWA command (`POST /devices/{id}/command`) on a Law device places
  `law:hold:<id>` {by: pwa, until}; the thermostat's wall changes are detected (the setpoint moved, and not to the
  value we wrote) and held the same way {by: wall}. While held the law yields that device (it keeps its state; log
  `manual hold (…) until HH:MM`). Ends at `bands.hold_h` (2 h) or the next goal-schedule change if sooner, or
  `DELETE /control/house/law/hold/{id}` ("Resume law" in the panel). Wall changes are watched even while the law's
  decision is stale, so it never overwrites one later; after a controller restart the first reading is the baseline.
- **Goal schedules** (`bands.schedules`, `bands.effective`): up to 12 `{name, window HH:MM-HH:MM, days?, enabled,
  temp_f?, rh?, aq.floor?}`, house time; the first enabled match replaces the goals it names. A window past
  midnight belongs to the day it starts. The law solves on the goals in force (reason `goals: the Night schedule`);
  the thermostat's setpoints follow them. None are set yet.
- **Manual restore** (`server/control/manual_restore.py`, `controller._tick_manual`): while Manual, the observed
  setting is remembered (`manual:last:<id>`; a person's change — PWA or the device's buttons — is the new setting).
  When the device returns from being away in a different state, it's put back after 60 s (3 tries, 60 s apart; given
  up after 15 min). Away = the purifier's ESPHome LWT (the Levoit bridge now forwards it as `meta.online`),
  telemetry > 10 min old, a level device in an `external` state (ERV start-up/OVR), or the Midea unreachable. A
  controller start counts as a return. Verification: runbook entry 4d.
- **PWA** (`LawPanel` in `server/web/app.js`): Goals (temp, RH, AQ floor, hold length) → Schedules (add/remove,
  window, days, goals; blank = base) → Devices (Manual / Own / Law, the law's answer, now, 24 h agreement incl. "own
  rule %" for Law devices, holds with Resume law, what a Manual device restores to) → last decision → a "Cost and
  tuning" fold (basis, prices, AQ weight/step, horizon, model confidence). Device cards show a "⚖ Law" chip (+ hold).

## 7. Open questions

- **L3 results (2026-11-12, mostly rough):** house UA ≈ 175 W/K, C ≈ 5.5 kWh/K (τ ≈ 32 h), gains ≈ 1 kW, balance
  point ≈ 17.5 °C; furnace low stage ≈ 11 kW delivered (from the model number — **verify on the rating plate**);
  ERV sensible recovery ≈ 0.65, no detectable effect on the AQ index (so the AQ term stays a soft, user-weighted
  preference, not a modelled effect); the furnace's VOC reaches C office only, ~1–2 AQ points for ~20 min — **no
  pre-emptive ERV/purifier push on heat calls** (§4's option stays off); purifiers: no PM signal to model
  (living-room PM2.5 stuck at 983 = fault).
- **Water buffer (2026-11-13):** 3.7× (±0.6) over 1-h windows, loaded into `law:params` on ha-2 (shadow only).
  Refit 2026-11-15 (Phase 4, l3-fits §8): 2.2× per g/h the Midea removes, with a both-running term; forward check
  against the next days' blocks (`FIT_THROUGH = 54`).
  With it the law runs the Midea alone up to ~50 % RH and adds the Aprilaire above. Two time scales: the "load"
  term (~360 g/h) includes the slow buffer releasing after drying blocks. ERV latent pass-through ≈ 0.5 (model
  says 0.3) but every E block was at night; not loaded until daytime E blocks exist.
- Cooling: **the house has a single-stage AC** (ADR-0043). The model inventory has no AC model yet; summer needs one.
- Per-room bands vs one house band: rooms differ by ~2–3 °F on cold nights with one thermostat. The law can
  only steer what its actuators reach (the furnace is whole-house; the Midea is one room).
- The ERV's own cold behaviour: on 11-12 07:01 PST, in LOW at ~51 °F intake, it stopped both fans (0 cfm, 7.7 W)
  for the first time in 14 days of LOW. If that's Broan's intermittent schedule, the ERV model must include it,
  and the law's cold force stacks on it.

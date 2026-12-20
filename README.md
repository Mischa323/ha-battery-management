# Battery Management

A Home Assistant custom integration that turns **two or more Anker SOLIX Max AC**
batteries into **one coordinated system** — without them ever charging each other.

It is **solar-agnostic**: it steers on your household **grid-power sensor** (P1
meter), so it works with any solar setup (Enphase, string inverter, none at all).

## What it does

* **One brain.** A single anti-windup control loop drives the grid meter toward
  ~0 (with a small configurable import bias so you never accidentally export).
* **No cross-charging.** Both units are always commanded the *same* direction
  (both charge, or both discharge) — so one unit can never charge the other.
* **SoC-balanced split.** The fuller unit discharges more; the emptier charges
  more, so the packs even out over time.
* **No micro-cycling.** Tiny shares are consolidated onto one unit instead of
  making the other flip between idle and active.
* **Kill-switch.** A single switch to hand control back to the batteries'
  native Self-Consumption mode (safe fallback).
* **Fast charge (emergency).** One switch to charge both packs to full as fast
  as possible (from the grid if needed), then *hold* them there until you
  release it.
* **Fails safe.** If the integration is unloaded or errors out, the units are
  reverted to Self-Consumption.

## Requirements

* The batteries must be reachable through an integration that exposes, per unit:
  an **operating-mode select** (with `self_consumption` / `third_party_control`),
  a **grid-flow select** (`charge` / `discharge`), a **target-grid-power number**,
  and a **state-of-charge sensor**. The
  [Anker SOLIX Official (Modbus TCP)](https://github.com/anker) entities provide
  exactly these.
* A **grid-power sensor** in watts where **+ = import** and **- = export**
  (a P1 meter / HomeWizard / DSMR sensor).

> The batteries are driven in **Third-Party Control** mode while the coordinator
> is enabled. Turning the kill-switch off returns them to Self-Consumption.

## Install (via HACS)

1. HACS → three-dot menu → **Custom repositories**.
2. Add `https://github.com/Mischa323/ha-battery-management` as an **Integration**.
3. Install **Battery Management**, then restart Home Assistant.
4. Settings → Devices & Services → **Add Integration** → *Battery Management*.
5. Pick your grid-power sensor, the number of units, and per unit its four (or
   six) control entities. Done.

Manual install: copy `custom_components/battery_management` into your HA
`config/custom_components/` folder and restart.

## Tunables (Configure)

*Configure* opens a menu, one entry per question somebody actually has. Every
field carries its own explanation underneath it in Home Assistant, so this is
only a map of where to look:

| Screen | What lives there |
| --- | --- |
| **Regulating** | How hard and how often the packs are corrected: bias, deadband, the two gains, the tick interval, the minimum output. |
| **The packs** | What the hardware can take: max per unit, minutes from empty to full, the discharge-recovery band, whether a fast charge holds. |
| **Dynamic tariff** | When to buy and what counts as dear — including the fallback buy ceiling and *fill up before a dearer day*. |
| **Solar** | The forecast sensors, and the fallback kWh limit. This is what the buy ceiling leaves room for. |
| **Fuse protection per phase** | The per-leg sensors and the limit under them. |
| **Battery unit entities** | Correcting a mis-picked entity on a pack, without deleting the entry. |
| **Remove a pack** | Taking one pack out while another is left, keeping every setting and everything measured and learned. Shown only with two packs or more. For two packs joined into one home in the Anker app, which then shows them as one device: remove the second, raise **Max per unit** to their combined power (7000 W for two Max AC), and check the first points at the combined entities. |
| **Logging and safety nets** | The trace file, and the two staleness timeouts. |
| **Shadow running** | Only relevant while *Dry run* is on. |

The regulating defaults:

| Option | Default | Meaning |
| --- | --- | --- |
| Import bias | 30 W | aim for a tiny import so you never export |
| Deadband | 100 W | ignore errors smaller than this |
| Gain (Kp) | 0.25 | lower = gentler/slower, less overshoot |
| Return gain | 2 × Kp | how fast the command is wound back *down* (see below) |
| Interval | 15 s | control tick period |
| Min output | 150 W | below this a unit is idled (avoids micro-cycling) |
| Max per unit | 3500 W | hard ceiling per unit (under *The packs*) |

**The packs' size comes from their rating, not from this minute's offer.**
A pack's number entity carries the most it will take, and on the Anker packs
that is for the way it is going and tapers near full. On 26 November, set to
charge at 98–99 %, they offered 2.5–3.2 kW; set to discharge, 3.5 kW. The
size is that power times *Minutes from empty to full*, so the packs counted
as 20–23 kWh one tick and 28 the next. Seen small, the evening peak looked
too big for them: the whole morning was kept while the house bought at
EUR 0.53. At 10:15 the plan then flipped between selling and keeping on every
tick, because every tick changed which way the packs went. The control still
takes what a pack offers now. The size, and the power the plan counts on,
take the most the pack has been seen to offer, capped by *Max per unit*.
That figure is kept across restarts (`rated_w`), so a pack that comes back
near full does not look small either.

### Why the two gains differ

Going out on a command and coming back from one are not the same risk. Every
step *up* is a bet on packs that answer 10–30 s later, which is what makes a
high gain oscillate. Coming back down cannot run away — the far end of "less"
is a pack sitting at 0 W.

It is also where the exports come from: a pack still discharging into a load
that has already gone away. Measured by replaying one site's own hour through
the real loop:

| | exported | ticks below −300 W | mean deviation |
| --- | --- | --- | --- |
| symmetric (both 0.25) | 323 Wh | 58 | 833 W |
| return gain 0.5 | **244 Wh** | **44** | 861 W |
| best possible without seeing the future | 210 Wh | 51 | 718 W |

A quarter less export for 3 % on the mean, and within reach of the arithmetic
limit for any loop that only reacts. It is a factor rather than a fixed number
so that raising Kp cannot silently flatten the asymmetry back out; set it equal
to Kp for the old symmetric behaviour.

## The trace file

Every tick is written to `config/battery_management_trace/YYYY-MM-DD.csv`, one
row per tick, kept for 14 days. The diagnostics download only holds the last
four hours and dies with the process — which is no use at all when the question
is "why did the packs do that on Saturday".

Get at it with the **File editor**, **Samba share** or **Terminal** add-on, or
`ha` over SSH. Every column is flat, so `pandas.read_csv` or a spreadsheet can
plot any of it without unpacking anything.

What each row carries:

| column | meaning |
| --- | --- |
| `doing` | what this tick did, in one Dutch sentence. It is the second column, so it is the first thing to read, e.g. *koopt 7000 W voor het dagdoel (nog 9.4 kWh), ook al loont het niet*, *verkoopt 7000 W aan het net*, *laadt 1200 W zon-overschot op (na leeg: ontlaadt pas weer vanaf 20 %)*, *staat stil (SoC-reserve van 60 % bereikt)*. It is built from what the packs were told, so a setpoint too small to send reads as *staat stil*. A dry run starts with *proefdraai:* |
| `grid_w` | the meter, as used (reconstructed in a shadow run) |
| `observed_grid_w` | what the meter actually said |
| `error_w`, `sp_before_w`, `sp_wanted_w`, `setpoint_w` | the whole integrator step |
| `sp_reason` | `integrate` · `deadband` · `clamped_upper` · `clamped_lower` · `dynamic_buy` · `external_plan` |
| `gain` | which of the two gains was applied |
| `upper_w`, `lower_w` | the bounds in force |
| `free_discharge_w`, `fuse_discharge_w` | what the packs could give, and what the fuse left of it |
| `phase1_w`…`phase3_w` | each leg |
| `<pack>_target_w` | what we told that pack — **signed: + discharging, − charging** |
| `schema` | the row format; `2` signed the column above, `1` did not |
| `<pack>_actual_w` | what the pack says it is doing — **the lag, measured** |
| `grid_age_s`, `grid_changed_s` | how old the meter reading was, and when it last actually moved — equal means nothing arrived, different means it arrived and held steady |
| `run` | which coordinator run wrote the row; two values interleaved means two loops |
| `<pack>_readback_w` | what the device holds as its target |
| `<pack>_ack_s` | seconds until the target entity echoed the command — acceptance, **not** proof the hardware moved; use `<pack>_actual_w` for that |
| `<pack>_actual_age_s`, `<pack>_soc_age_s` | how stale that pack's readings were |
| `<pack>_cap_w`, `<pack>_soc`, `<pack>_phase`, `<pack>_recovering` | its ceiling and state |
| `mode`, `policy`, `status`, `dry_run`, `offline` | context |
| `price_eur_kwh`, `price_role` | what this hour cost, and whether it was ranked `cheap` · `dear` · `normal` — so a trace can be read against the tariff without cross-checking the price chart by hand |
| `market_price_eur_kwh` | the exchange price of the same slot, which is what export is settled against — what a kWh sent back was worth while a bought one cost `price_eur_kwh`. Direct supplier route only |
| `house_w`, `house_draw_w` | the house less the sun (meter plus packs) this tick, and the hour-long average that buying works from |
| `buy_now`, `buy_why` | Dynamic mode only: whether it bought this tick, and why or why not. The reasons for buying are `pays` (the margin says it pays), `minimum` (up to *Minimum charge*), `day_goal` (for the *Day goal*; both whether or not it pays) and `trade_fill` (to sell in the coming peak). The reasons for not buying are `not_a_buy_slot`, `goal_done` (the goal's slot, but its amount is already in), `sun_enough`, `no_ceiling` (see `buy_ceiling_why`), `topped_up` (done for this slot), `at_ceiling` and `no_prices`. A purchase keeps the reason it started with until the end of its slot |
| `buy_slot` | why this slot is a buying slot: `margin`, `floor` (*Minimum charge*), `goal` (*Day goal*), `trade_fill`, or `latched` (a purchase already under way) |
| `buy_ceiling_pct`, `buy_ceiling_why` | how full buying may make the packs, and what set that limit (`solar_headroom`, `cheaper_later`, `cheaper_tomorrow`, `trade_fill`, ...) |
| `buy_cost_eur_kwh`, `price_margin_eur_kwh` | what a kWh bought now costs once it is back out of the packs (the round trip plus wear), and the margin it must leave |
| `minimum_pct` | *Minimum charge* |
| `goal_kwh`, `goal_done_kwh`, `goal_left_kwh` | the *Day goal*, how much of it is in, and how much is still to buy |
| `plan_hold`, `forecast_empty_at` | the slots kept for the coming peak, and when the forecast has the packs run dry |
| `plan_buy`, `plan_buy_later`, `plan_sell` | the plan's slots ahead as they stood at this tick, in local time, e.g. `12:45-13:00 13:15-14:30`. `plan_buy_later` lists the slots the plan expects to buy in later. A slot on another day starts with its date |
| `solar_produced_today_kwh` | the configured solar sensor's cumulative reading for the day, if one is set — diff two rows to get the rate; the only way to confirm "was that solar" rather than guessing from `grid_w` |

Rows with `event=phase_probe` record a phase measurement: the deltas per leg,
the winning leg, the runner-up and the verdict.

`<pack>_actual_w` needs the optional **Power sensor** on each unit (the wizard
finds `..._ac_output` by itself). Without it the column is empty and the trace
cannot show whether a pack followed its orders — which is usually the question.

## Notes / status

The control loop is a port of a field-tested YAML setup, but this integration
itself has not yet run a full season on real hardware. **It ships with dry run
switched on** so a new site watches before it acts — see the reference below.

Every setting carries its own explanation in Home Assistant, under the field.
Every entity is explained in the reference section further down.

Not affiliated with Anker.

## Development and testing

### In the devcontainer (full Home Assistant)

Open the repo in VS Code and *Reopen in Container* (Dev Containers extension).
Setup installs Home Assistant plus the test tooling and symlinks the integration
into `config/custom_components/`, so an HA restart picks up your edits.

```bash
scripts/develop     # Home Assistant on http://localhost:8123
scripts/test        # the pytest suite
```

`config/` is a throwaway instance and ships a **simulator**
(`config/packages/simulator.yaml`): a fake P1 meter and two fake Max AC units as
template `select`/`number`/`sensor` entities. You can complete the config-flow
wizard against them and watch the loop regulate — no hardware needed.

It is a closed loop: `sensor.p1_meter_power` is the house load *minus* whatever
the packs are commanded to do, so the setpoint actually settles. Drive it with
`input_number.sim_house_load` (negative = PV export) and
`input_number.sim_0X_soc`.

| Wizard field | Simulator entity |
| --- | --- |
| Grid power sensor | `sensor.p1_meter_power` |
| Operating-mode select | `select.sim_0X_operating_mode` |
| Grid-flow select | `select.sim_0X_grid_flow` |
| Target grid power | `number.sim_0X_target_grid_power` |
| State of charge | `sensor.sim_0X_soc` |
| Charge / discharge limit | leave blank (falls back to 100 % / 5 %) |

### On the host (no Home Assistant needed)

Home Assistant only installs on Linux/macOS with a matching Python, so the test
suite deliberately does not require it: [conftest.py](conftest.py) stubs the
handful of HA symbols the control loop imports when the real package is absent.

```bash
python -m pip install -r requirements-test.txt
python -m pytest
```

CI runs the suite both ways — stubbed and against a real Home Assistant — plus
hassfest and HACS validation.

## The cards, and where to find them

The integration ships its Lovelace cards and registers them itself, so there is
no manual resource step:

| Card | What it is for |
| --- | --- |
| **Battery Management Card** | The control panel: on/off, fast charge, state of charge per pack, and the price chart underneath. |
| **Battery Management Prices** | Only the prices — current price large, today's bars, and the cheapest and dearest hour with their times. |
| **Battery Management Verwachting** | How full the packs are, and are expected to be: the recorder's history solid, the forecast dashed, with the coming peak shaded red, the hours kept for it orange and the minimum dashed. Zoom with 6u/12u/24u/48u, the mouse wheel or two fingers, drag to look back or ahead, and hover or tap for the figure at that time. *nu* goes back to now. The chart is on this card only; the plan card keeps the sentence about what is kept for the peak. |
| **Battery Management Trading** | Selling to the grid: Off / Shadow / On, whether it pays right now with the sum written out, and what it sold (or would have, in shadow) today. Belongs beside the controls. See [Selling to the grid](#selling-to-the-grid). |
| **Battery Management Savings** | What the packs saved today, this month and since the start — green when they saved, red when they lost — and the payback time. Under the tiles, the same periods as the Anker app counts them (discharged × price, charging not taken off). Made for a dashboard of its own. |

### Adding one

Edit the dashboard → **+ Add card** → the **By card** tab → type `battery`.

That tab is the one that matters, and it is worth saying why: **By entity**
builds a standard card around an entity you pick, and a custom card is not an
entity — it can never appear there, however hard you look. The **By card** tab
may also open on *Suggestions* for whatever was selected; either search in it,
or use the **"Can't find the card you want? → Browse all cards"** link at the
bottom, where custom cards are grouped at the end.

Pick either card and press **Save**. They fill themselves in: the switches, the
packs, the meter and the price chart are all found from the entities that exist,
so there is no YAML to write. Both can sit on the same dashboard.

### If the card is not in that list

Almost always a stale script. The browser caches the card file hard, so an
update can appear to do nothing — the old script keeps running, and a card
added in a later release is simply not in it.

1. **Check the version** in HACS. Cards appeared in `0.8.0`; the cache fix that
   makes updates take effect at all landed in `0.8.3`. Below that, one manual
   hard refresh (Ctrl+Shift+R) is needed after each update.
2. **Check the file is served.** Open
   `http://<your-ha>:8123/battery_management/battery-management-card.js`
   directly. You should get JavaScript; search it for `prices-card` to confirm
   it is the current one. A 404 means the static path was not registered — the
   log will say so, and the fallback is to add that URL by hand under
   *Settings → Dashboards → Resources*.
3. **Restart Home Assistant**, not just reload the integration. The card is
   registered during setup.
4. **Check for a hand-added copy** under *Settings → Dashboards → Resources*.
   The integration registers the script itself, so a manual entry pointing at
   the same file loads it a second time. That used to be fatal - the second
   copy died on a duplicate element definition before it reached the second
   card, so the card list showed a stale entry and the prices card was simply
   missing. Harmless from `0.9.1`, but the manual entry is still redundant.

**From `0.11.2` the server answers this itself.** Download the diagnostics and
read the `card` block: it says where the file was looked for, how many bytes
were served, which URL was offered to the frontend, and what failed if
anything did. `"error": "file_missing"` means HACS did not copy the script;
`"error": "static_path: …"` means it is not being served; a complete block with
no error means the file is fine and the browser is holding an old copy, so
hard-refresh. The same appears in the log at startup.

Before `0.11.4` the card was registered during setup, which on a cold boot can
run *before* the frontend exists — and a card offered to a frontend that has
not initialised is simply lost. If cards worked after reloading the integration
but not after a reboot, that was why. It now waits for the frontend instead.

Deliberately **not** by making the frontend a hard dependency: that was tried
in `0.11.2` and is the worse trade, because the batteries then stop being
coordinated at all if the frontend fails to start. A battery controller has no
business depending on a web interface.

From `0.8.3` the script URL carries the version, so an update busts the cache on
its own and none of this should be needed again.

## Management card

The integration **ships and auto-registers** a Lovelace card, so after install
you can add it straight away (no manual resource step needed):

```yaml
type: custom:battery-management-card
title: Battery Management
enable: switch.battery_management_coordinator_enabled
fast_charge: switch.battery_management_fast_charge
status: sensor.battery_management_status
setpoint: sensor.battery_management_setpoint
grid_power: sensor.p1_meter_power
# the mode as a control, and the policy that explains what it is actually doing
mode: select.battery_management_mode
policy: sensor.battery_management_active_policy
# how much went in, and how much of it was bought - see the package below
charged_total: sensor.battery_management_charged
charged_grid: sensor.battery_management_charged_from_grid
units:
  - name: Batterij 01
    soc: sensor.anker_solix_solarbank_max_ac_093_soc
    target: sensor.battery_management_batterij_01_target
    status: binary_sensor.battery_management_batterij_01_online
  - name: Batterij 02
    soc: sensor.tuin_batterij_02_soc
    target: sensor.battery_management_batterij_02_target
    status: binary_sensor.battery_management_batterij_02_online
# optional solar-forecast line:
forecast_today: sensor.zonverwachting_vandaag
forecast_tomorrow: sensor.zonverwachting_morgen
```

`target` points at the coordinator's own per-unit sensor rather than the Anker
number, so it shows the **commanded** value with a sign (+ discharge, − charge).
Comparing that against the unit's own power sensor is how you spot a pack that
is not following orders — those Modbus sensors lag 10–30 s.

`mode` makes the card a control rather than a readout: it is the same
`select.battery_management_mode` described below, with the options the entity
itself offers, so an install without a price source is not shown a Dynamic it
cannot take. Its labels come from Home Assistant's own translations, not from a
list inside the card.

`policy` is the read-only companion, and it is what makes a flat graph legible.
The mode says what is *allowed*; the policy says what is actually binding right
now. “Follow the meter” with a setpoint pinned at zero reads as a broken card
until the line underneath says **Accu's leeg**.

### How much came off the roof

`charged_total` and `charged_grid` draw a split bar: how much energy went into
the packs, and how much of it was bought rather than caught.

**Nothing to install.** Give each pack its **Charge power sensor** in the
wizard — on an Anker device that is *Battery Charging Power*, and the setup
wizard suggests it for you — and the integration counts it itself, publishing
`sensor.battery_management_charged` and
`sensor.battery_management_charged_from_grid`. Both are proper energy sensors,
so they can go on the Energy dashboard, and a `utility_meter` helper on top of
either gives you a daily or monthly figure.

Skip the field and nothing is counted: the two sensors report **unavailable**
rather than nought, because zero is a claim about the packs, and a graph flat
on the floor must not also be able to mean “nobody is counting”.

The sun is the **remainder**, not a third measurement, so the two halves always
add up to the total that really went in. Two independent counters would drift
apart within a day and the card would then be splitting something that is not
the whole. Give the card only one of the two and it shows that figure without a
split.

**These numbers are measured by the packs, never derived from what this
integration commanded.** That distinction is the whole point. A command is a
plan; the packs answer 10–30 s later and their Modbus sensors update in
bursts, so integrating our own orders would put an authoritative-looking kWh
figure on the dashboard that is not what happened.

The split itself is exact rather than a convention: while the packs draw *Y* W
and the meter reads *X* W of import, the house without them would have been at
*X* − *Y*, so `min(X, Y)` came off the meter and the rest came out of the
surplus. Export means all of it was sun. The honest caveat is timing — the
meter is near-live and the pack sensors lag, so by the minute the attribution
is noisy. Over a day it settles.

Counting keeps running while the coordinator is switched off, and throughout a
shadow run. The question is how the packs got charged, not who ordered it — a
counter that only ran while we were steering would make a month of shadow
running look like a month of nothing. Two things are deliberately **not**
counted: a pack whose sensor cannot be read (under-report rather than hold a
stale value forward), and any tick following a long gap, because multiplying
the power read *now* by two hours of downtime would manufacture kilowatt-hours
that were never stored.

## Modes and time windows

`select.battery_management_mode` picks one strategy at a time:

| Mode | What it does |
| --- | --- |
| Follow the meter | charge on surplus, discharge on deficit (the default) |
| Charge only | still fills from surplus, never discharges |
| Discharge only | still covers a deficit, never charges |
| Pause | holds at zero, but stays in control of the units |

Every mode is that same grid-zero regulation with a bound on it, so the packs
keep responding to the house and the sun inside whatever you pick — they never
sit idle merely because they are inside a window. Pause is **not** the
kill-switch: the units stay under third-party control holding at 0, whereas the
kill-switch hands them back to self-consumption entirely.

`number.battery_management_soc_reserve` applies in every mode: charge kept back
for the evening peak, so grid-zero cannot empty the packs by late afternoon.
`sensor.battery_management_active_policy` says which rule is currently limiting
things, so "why is it doing nothing?" has an answer without reading logs.

### Time windows come from Home Assistant, not from this integration

Two automation blueprints flip the mode on a schedule. Import them from
Settings → Automations & scenes → Blueprints → Import blueprint:

- [`mode_during_schedule.yaml`](blueprints/automation/battery_management/mode_during_schedule.yaml)
  — draw blocks in a Schedule helper, pick a mode for inside and outside them.
  Re-syncs after a restart, so a window that began while HA was down still applies.
- [`mode_between_times.yaml`](blueprints/automation/battery_management/mode_between_times.yaml)
  — one start and end time with optional weekdays; no helper to create.
- [`ai_advice.yaml`](blueprints/automation/battery_management/ai_advice.yaml)
  — every hour, ask a local language model whether today calls for turning a
  knob, and pass its answer to `set_advice` (see *Advice from a local language
  model*).
- [`ai_airco_steward.yaml`](blueprints/automation/battery_management/ai_airco_steward.yaml)
  — when nobody is home and power is dear, the model proposes airconditioners to
  switch off; your phone asks first, and they come back by themselves.
- [`be_full_by_time.yaml`](blueprints/automation/battery_management/be_full_by_time.yaml)
  — start a fast charge late enough to be efficient and early enough to finish.
  Needs **Minutes from empty to full** filled in under Configure → Control
  parameters; measure it once. Until you do, `sensor.…_minutes_to_full`
  (**Fast charge duration**) stays
  unavailable and the automation does nothing, on purpose — arriving late on a
  guessed duration defeats the point.

Deliberately *not* a scheduler inside the integration: less to maintain, and
anything the blueprints did not anticipate you can still build with an ordinary
automation.

## Where the prices come from

Dynamic mode needs to know what electricity costs. There are two ways to tell
it, chosen under *Configure → Dynamic tariff*.

**A sensor from another integration** is the original route and still the
default. Nord Pool, ENTSO-e, EnergyZero, Tibber, Zonneplan — anything that
publishes a list of upcoming prices in its attributes works, because
`prices.py` recognises the *shapes* rather than the integrations. Changing
supplier means pointing this at a different entity. A shape it does not
recognise gives an **empty** forecast, which disables buying rather than
guessing at a price.

**Fetched directly** is for suppliers who publish their prices openly. Today
that is **Frank Energie**, whose market-price API needs no account. It exists
because "first install another custom integration" is a real obstacle at a
house you do not live in, and this is meant to be maintained centrally across
several of them.

The direct route uses the **all-in** price — market price plus VAT, sourcing
markup and energy tax — not the bare exchange price. That matters less than it
sounds for *deciding*: tax and markup are a fixed adder and VAT a fixed
multiplier, so the transform is monotonic and the cheap-to-expensive ranking is
identical either way. It matters for *reading*: the number on the Plan sensor is
then what you actually pay.

The direct route asks for **quarter-hourly** prices — 96 slots a day rather
than 24 — because that is how the market settles and how Frank publishes. *How
to read the prices* still decides what happens to them, but it decides it here
rather than at the supplier: folding quarters into hours is a choice this
integration can make, whereas a feed that never carried the quarters cannot be
unfolded, and a cheap quarter inside an ordinary hour is exactly what an hourly
average hides.

Today and tomorrow are fetched as **two separate requests**. Tomorrow is not
published until the afternoon, and Frank answers a date it has no prices for
with an error rather than an empty day — so asking for both in one GraphQL
document would lose today along with it, every morning. Two requests let the
missing day fail on its own.

Each answer is **laid over the one before**, slot by slot, rather than
replacing it. An answer can carry one day without the other — on 19, 20 and
22 November the request that brought tomorrow, at 13:16, came back without
today, and until the hourly refresh at 14:10 the packs had no price for the
quarter they were in and ran on bare grid-zero. A published price does not
change, so what was known stays known, a fresh price wins for its own slot,
and what was known from before today is let go.

Prices are re-fetched hourly, which is about noticing that tomorrow has been
published rather than tracking anything. From 13:00, while tomorrow is still
missing, the supplier is asked every five minutes instead. On the hourly
refresh alone tomorrow arrived up to an hour after it was published, and the
plan stood on half a day until then. A supplier that cannot be reached is
not an error state — no forecast disables cheap-hour charging and leaves
grid-zero regulating exactly as it does without a dynamic contract. The previous
answer is kept, because prices do not change retroactively and old slots fall
out of the ranking window by themselves. `prices_error` and `prices_fetched_at`
in the diagnostics say which of those is happening.

### The price chart

The chart lives on the card that ships with the integration, not on the device
page — a device page lists entities, and a chart is not one.

Added the same way as the other cards — see **The cards, and where to find
them** above.

It draws **the whole day** — one bar per hour, from midnight, coloured by the
decision that hour belongs to. Hours that have already gone are drawn faint and
carry no colour of their own: the ranking looks forward, so calling a past hour
"cheap" would be inventing a decision that was never made.

**Green and red are about prices; the blue ring is about the plan.** Green
marks today's cheapest hours and red its dearest — both ranked over the
calendar day, so the band is a stable statement rather than one that creeps as
a rolling window slides. What the coordinator will actually buy on is the blue
ring, a separate channel drawn on top, because the plan is a *subset* of the
cheap band and a bar cannot be two fills at once. Everything else stays grey:
following the meter, no price decision involved. All of it is computed by the
integration, so the chart cannot draw a different plan than the one being
executed; a card picking its own threshold could.

The green band **will not split a tie**. Where more hours share the cheapest
price than the configured hours allow — six at €0.129 against a budget of four
— all six are drawn green, because nothing but the count tells them apart and
the band is a claim about price. The budget still binds what gets *bought*:
that is hours you agreed to spend, and they are spent earliest-first among
equals. A flat day is painted nothing at all, since the margin rules out a day
with nothing to choose between.

The two hues clear a colourblind-separation check on both a light and a dark
card (CVD ΔE 9.7, contrast ≥ 3:1 on both), but colour never carries the meaning
on its own — every bar names its role in its tooltip and the legend spells all
three out. The current hour is marked by an outline rather than another colour, and
**tapping any bar** reads out that hour instead — price, time span and what the
coordinator intends there. Tap it again to hand the readout back to the clock.
A tapped bar gets a dashed outline so it is never mistaken for the current one.
The hover tooltip is still there for a mouse, but a tap is what works on a
phone, which is where a price chart actually gets read.
Negative prices hang below the zero line instead of being clipped, because on a
dynamic tariff they are real.

To place it by hand instead, the only line the chart needs is `prices:`, and it
points at the **Plan** sensor rather than a price sensor — that is where the
whole series lives, each hour carrying its role:

```yaml
type: custom:battery-management-card
prices: sensor.battery_management_plan
```

### Looking back, and forward

Both charts show one day at a time, with `‹` and `›` under them; tapping the
label in the middle returns to today.

Forward costs nothing — the plan sensor already carries every slot the supplier
has published, so tomorrow appears there by itself once it is released, usually
in the early afternoon. Backward is fetched on demand from **long-term
statistics** of `sensor.battery_management_current_price`, once per day viewed
and cached for the session. Statistics rather than raw history on purpose: the
recorder purges after ten days by default and statistics are kept indefinitely,
so a month ago is still there. They are hourly means, which is also why a
quarter-hourly feed folds to 24 bars once it is in the past.

**History is drawn grey, and that is deliberate.** Green on these charts does
not mean "a low price", it means *this is where the coordinator buys* — a
decision taken at the time, against the ranking published at the time, and
recorded nowhere. Colouring yesterday with today's ranking would draw decisions
that were never taken. A past day gets its **average** as the headline instead,
which is the number that day is actually about, and every bar can still be
tapped for its own price.

### Quarter-hourly prices

The market settles in 15-minute blocks and suppliers are starting to publish
that way. Nothing in the ranking ever assumed hours — `cheap_hours` is a
duration, converted into however many slots the feed happens to use — so a
quarter-hourly feed works with no change: ask for 3 cheap hours and it picks
the 12 cheapest quarters.

*How to read the prices* under **Dynamic tariff** chooses between the two:

- **As the supplier publishes them** (the default) is the more precise: the
  coordinator will buy on a single cheap quarter.
- **By the hour** folds them, weighted by duration, before anything is decided.
  You lose the peaks inside each hour in exchange for a simpler day.

Whichever you pick applies to the decisions *and* the chart, because they must
never be able to disagree about what "cheap" meant.

### Zooming the chart

That setting is about the **decisions**. How many bars you care to look at is a
separate question, so the chart has its own zoom.

**Pinch it with two fingers**, the way you would anything else. One spread of
the fingers covers the whole range — from the fitted day to the last quarter —
and one pinch back returns; the travel is squared, so a comfortable 2.8× spread
does what a straight mapping would have needed eight times the reach for.
Dragging with one finger scrolls through the day and is left entirely to the
browser, so it keeps its momentum and its rubber-band. A trackpad pinch
(ctrl+wheel) does the same thing, and **−** / **+** under the day picker are
there for a mouse, a keyboard, or a hand that is already full.

While the fingers are down the bars are only re-widened, not rebuilt: within
one resolution they are the same bars at a new width, and a width is a CSS
variable. Rebuilding ninety-six elements per touch event is what made the zoom
arrive in steps. The bars are rebuilt where they genuinely differ — crossing
between hours and quarters — and once more when the fingers lift, which is what
puts the axis labels back at the right spacing.

Zoom is one continuous number rather than two settings: `1` fits the day to the
width, `4` draws it four times as wide and scrolls. The resolution then falls
out of the arithmetic instead of being a second thing to choose — once a
quarter has enough pixels to be told apart from its neighbours, quarters are
what gets drawn, and the label under the chart says which you are looking at.

It always **opens on hours**, on every screen. 96 bars across a phone is about
two pixels each, which is a texture rather than a chart; and even on a wall
tablet wide enough to fit them comfortably it still opens folded, so the day
reads the same way everywhere and the quarters are something you go and ask
for. The zoom only appears when the feed actually has quarters in it.

A folded hour is a summary, and summaries are where a chart gets to overstate
things, so two rules keep it honest:

- Its colour is the verdict covering **most** of the hour. An hour split evenly
  between cheap and dear is drawn as neither, and its tooltip says it is mixed —
  which is the nudge to go and look at the quarters.
- Its blue ring survives if **any** quarter inside will be bought on, because
  hiding that charging happens in an hour is the one error worth avoiding here.
  The tooltip then says how much of the hour it was — *"hier gaat hij laden
  (1 van de 4 kwartieren)"* — so the ring cannot read as a promise about the
  whole hour.

`price_zoom: quarter` in the card's YAML opens zoomed in instead, for a screen
wide enough to take it. Like the charge-period pills, pinching changes it for
the session only — a card cannot rewrite its own YAML, and pretending otherwise
would lose the choice on the next reload without saying why.

### A prices-only card

For a dashboard that just wants to know whether to run the dishwasher, there is
a second card: **Battery Management Prices**.
Current price large at the top, the same chart underneath, and the cheapest and
dearest hour of the day with the times they fall.

### Wiring it into the Energy dashboard

*Settings → Dashboards → Energy → Grid consumption → **Use an entity with
current price*** and pick **Current price**. That is the all-in price, which is
what import is billed at.

**Or match your supplier's app.** Frank's app shows *het dynamische deel*: the
price without the energy tax, which is the same every hour and billed apart. On
2026-09-23 that put the same 11.7 kWh at €1.29 in the app and €2.52 here — the
difference is 11.7 kWh × ~€0.11 of tax. Pick **Price without energy tax** and
the two agree; the tax is still on the invoice either way.

**Gas** works the same way: *Gas consumption → Use an entity with current
price* and pick **Gas price**, or **Gas price without energy tax** to match the
app. It is fetched in requests of its own, so anything that goes wrong with gas
can only lose the gas price — never the electricity prices the packs are
steered on.

**Export is a different number.** Energy tax and VAT are not paid back to you,
so pointing export compensation at the same entity overstates what you earn —
and a wrong figure on an energy dashboard looks exactly like a right one. Use
**Market price** instead, which is the exchange component on its own.

What your supplier actually pays back is calculated *from* that, with their own
fee or deduction on top. This integration does not know your contract and does
not guess at it: if Frank deducts a fixed amount per kWh, a static rate or a
template sensor built on Market price will be closer than either raw number.

## Staying inside the main fuse

The control loop regulates the household **total**. The packs are
**single-phase**, and each one sits on one leg of the supply. Nothing in the
Modbus data connects those two facts, so on its own the loop will happily tell a
pack to charge at 3500 W on a leg that is already pulling 20 A — taking that leg
to 35 A while the other two sit half idle and the total looks perfectly
reasonable. That is how a main fuse drops.

This is **off unless you configure it**. Point *Configure → Fuse protection per
phase* at your meter's per-phase power sensors, in L1, L2, L3 order, and each
leg gets its own ceiling.

### How the limit works

The ceiling is a **bound on the setpoint**, applied per unit — the same
mechanism as the SoC reserve and the modes, at the same anti-windup clamp. So
grid-zero keeps regulating inside it and the integrator can never build pressure
against a fuse it may not cross.

For each leg it works out what the household is drawing *without us*:

```
without us = leg reading + our own command on that leg
room to charge    = fuse limit - without us
room to discharge = fuse limit + without us
```

Two things are worth knowing about that:

- **Both directions count.** A main fuse carries the net current through it, so
  a leg exporting 25 A is as far into the fuse as a leg importing 25 A.
  Discharging into a leg already full of sun is a real way to trip one.
- **It only bites when it matters.** A leg doing 500 W of a 5175 W budget has
  more room than a pack can use, so nothing is limited and you will never notice
  this is running. It appears exactly when it was going to matter.

The margin (10 % by default) is deliberate. A fuse is not a cliff — a B-curve
holds well above its rating for a long time — but running it to the last ampere
leaves nothing for the kettle somebody switches on while we are deciding, and
our picture of the leg is up to 30 s stale anyway (gotcha 2).

**Fast charge respects this too.** It is the one place that commands full rating
outright, so it is the single most likely thing to drop a leg.

### Which pack is on which phase

The limit is worthless without knowing where each pack is, and nothing reports
it. So it is **measured**: every other pack is held at 0, one pack is commanded,
and after 20 s the leg that moved with it is the answer. It takes about a minute
per pack, during which the packs do not regulate.

The probe is itself bounded by the fuse — the legs are unknown, so its power is
capped by whichever leg has least room. On a busy evening there may be no room
to push into, and then it simply declines and tries again later.

It **refuses to answer** rather than guess. The winning leg has to show at least
half of what was asked for, and stand clearly above the runner-up, or the oven
that switched on halfway through gets a vote. A pack placed on the wrong leg
would mean guarding the leg that was never in danger, so no answer is much better
than a wrong one. Whatever it saw is kept in the **Phase detection** sensor's
`probes` attribute, and in the diagnostics download.

**A unit on several legs.** Two packs joined into one home in the Anker app
show up as one battery of 28 kWh and 7 kW, wired to two legs. A probe sees both
legs move and rightly refuses, so such a unit is set by hand: the **Phase**
field under *Battery unit entities* takes 1+2, 1+3, 2+3 or 1+2+3 as well as a
single leg. Half the power of a two-leg unit is then counted on each leg, its
ceiling is the tighter leg's room times two, and both legs are guarded. With
leg 1 alone, as before, all 7 kW was counted on leg 1 and leg 3 went unseen.
The *phase* sensor then reads `L1+L3`.

It measures when:

- a placement is missing — including on a fresh install,
- a pack dropped offline and came back (it is no longer provably the same pack
  on the same wiring),
- Home Assistant restarted — an integration that has been down cannot vouch for
  what changed while it was. Switch *Measure again after a restart* off once the
  wiring is known and stable, otherwise every restart parks the packs for a
  minute,
- you press the **Detect phases** button.

It never measures during a **dry run**: a shadow run writes nothing, and this
has to write to see anything. So during a shadow month the detection sensor
reads *Not while in dry run* — either type the phases in by hand on each unit,
or accept that the first probe happens when you go live.

**Typing them in wins.** Each unit's page in the wizard has a *Phase* field;
anything other than 0 there overrides every measurement. If you have read the
meter cupboard, you know better than a probe does.

### When a pack has not been placed

A pack whose leg is unknown is treated as if it were on whichever leg has least
room — because it might be. That is deliberately the pessimistic reading, and it
is why it is worth letting the detection finish or typing the phases in. On a
quiet house it changes nothing at all; on a loaded one it will hold that pack
back.

If the phase sensors are configured but **cannot be read**, the packs are held
at 0. Falling back to "no limit" would disarm the guard at exactly the moment
the meter is misbehaving.

## The icon

Home Assistant does not read an integration icon from its own repository — it
fetches brand images from `brands.home-assistant.io`, which is fed by the
[home-assistant/brands](https://github.com/home-assistant/brands) repository.
Until an icon lands there, the integration page shows a grey placeholder.

The files are ready in [`brands/`](brands/), laid out exactly as that repository
expects. To publish them:

1. Fork `home-assistant/brands`
2. Copy `brands/custom_integrations/battery_management/` into the same path there
3. Open a pull request

`scripts/make_brand_icon.py` regenerates them (needs Pillow, which is
deliberately not a dependency of the integration itself, so the manifest can
keep `requirements: []`).

Once merged, drop `ignore: brands` from the HACS step in
`.github/workflows/ci.yml` — it is only there because the brand does not exist
yet.

## Reference: every control and what it means

Settings carry their own explanation in Home Assistant, under each field in the
setup wizard and under Configure. Entities have nowhere to put that, so they are
listed here.

### Switches

| Switch | What it does |
| --- | --- |
| **Coordinator enabled** | The kill switch. Off hands the packs back and stops all coordination. This is not a mode: it is "let go entirely", which is why it is a separate switch. |
| **Fast charge (emergency)** | Charges every pack at full power to its limit, from the grid if needed. Once full it *holds* them there until you switch it off, topping up if they drift down — you pressed it to be ready for something. Never resumed after a restart. |
| **Dry run** | Decide everything, command nothing. On by default. Blocks every write including the safe revert, so it cannot fight another controller. The suppressed-command counter on this switch is its proof of life: a shadow run that suppressed nothing is a broken one. Switching it back **on** hands the packs back first — otherwise they would hold the last live command indefinitely. |
| **One pack at low load** | Off by default. A discharge up to 1500 W is carried by the fullest pack alone, the other rests; above that both share again, and it goes back to one below 1125 W. The attributes compare, night by night, what the packs delivered against how far their charge fell, with it on and off — see [One pack at low load](#one-pack-at-low-load). |

### Mode

One strategy at a time. Every mode is grid-zero regulation with a bound on it,
so the packs keep responding to the house and the sun inside whatever you pick —
they never sit idle merely because they are inside a window.

| Mode | What it does |
| --- | --- |
| **Follow the meter** | Charge on surplus, discharge on deficit. The floor under every other mode. |
| **Charge only** | Still fills from surplus, never discharges. |
| **Discharge only** | Still covers a deficit, never charges. |
| **Pause** | Holds at zero. Not the kill switch: the packs stay under control. |
| **Dynamic tariff** | Grid-zero plus buying on the cheapest hours and saving the charge for the dearest. Only offered once a price sensor is configured. |
| **External plan** | Executes a plan from elsewhere (EMHASS) through the `set_setpoint` service. Hands control back if no plan arrives. |

A second select, **Smart trading**, sits beside it: Off, Shadow or On. It only
acts in Dynamic tariff — see [Selling to the grid](#selling-to-the-grid).

### Numbers

| Number | What it does |
| --- | --- |
| **SoC reserve** | Charge held back, in every mode **and in every hour, the peak included**: what is under it never comes out. Raises each pack's *own* discharge floor rather than clamping the pair, so the split tapers towards it and a fuller pack carries the load alone. For charge in hand *for a peak*, use **Minimum charge** instead. The status names it with its value, *staat stil (SoC-reserve van 60 % bereikt)*, and so do the plan in words and the AI card. 0 = off. |
| **Minimum charge** (*Minimaal laden*) | A level. Below it, the packs are bought up to it in the cheapest hours before the coming peak, whether or not the margin says it pays — but never in a slot at peak level, never when it lies at or under the discharge floor (nothing bought there comes out), and after the packs emptied, up to where they are let out again or not at all. It is also the floor under the computed charge ceiling. 0 = off. |
| **Day goal** (*Dagdoel*) | An amount in kWh to put into the packs each day, sun included. It is bought only in the day's cheapest hours, and only when tomorrow is not cheaper. Whatever does not fit is let go. 0 = off. |
| **Buy up to: at most** | Cap on the computed charge ceiling. Use it when the forecast under-reads, which would otherwise let it buy more than needed. |
| **Sell down to: at least** | How far selling to the grid may empty a pack. The reserve still applies underneath; the higher of the two wins. |

The last two bound grid buying only. Charging from your own surplus is never
capped — that would be throwing sun away.

### Sensors

| Sensor | What it means | Unavailable when |
| --- | --- | --- |
| **Setpoint** | Total power the packs are told to deliver. Positive discharging, negative charging. This is the integrator's own state, not a reading of the packs. | never |
| **Status** | idle · charging · discharging · fast_charge · hold · off · degraded | never |
| **Active policy** | Which rule is limiting things right now — see the table below. | never |
| **‹unit› target** | What that pack was told to do, signed. Keeps its last value when the pack drops offline, because it is still executing that command. | never |
| **Grid power (as read)** | The meter reading as this integration read it. Should sit exactly on your own P1 sensor. | the meter cannot be read |
| **Grid power (regulated against)** | What it actually steered on. Equal to the above when live; the reconstruction during a shadow run. | the meter cannot be read |
| **Other controller** | What the site's own automations are commanding, signed. | not shadow running |
| **Fast charge duration** | How long a *fast charge* would take from now — at full power, which is what the be-full-by blueprint triggers. Slowest pack, since they charge in parallel. Its `at_current_rate_minutes` attribute answers the other question: how long at the rate being commanded right now, which on solar surplus alone is far longer. | the charge time has not been measured |
| **Solar remaining** | Sun still expected today. Its attributes break down every forecast sensor separately, so "0 kWh" can be told apart from a sensor that is not reading. | no forecast sensors configured |
| **Charge ceiling** | How full it is worth buying to: 100 % − (remaining sun × the measured share that reaches the packs) ÷ capacity, within your two bounds. Its `solar_capture_share` and `solar_capture_days` attributes say how much of the forecast it expects to arrive, and on how many measured days that rests. | the charge time has not been measured |
| **Market price** | The exchange component of this hour, without tax or markup. For the Energy dashboard's *export compensation* — see below. | not on the direct route |
| **Current price** | What this hour costs, in EUR/kWh. Its attributes say which decision the hour belongs to, when it changes, and what the next one is. | no prices available |
| **Price without energy tax** | This hour's all-in price less the energy tax — what Frank's app shows as *het dynamische deel*. The tax is the same every hour and billed apart, so the app leaves it out; point the Energy dashboard at this sensor to make the two agree. The tax is still paid, on the invoice. | not on the direct route |
| **Gas price** | This gas day's all-in price per m³, from Frank. For the Energy dashboard's gas cost only — nothing here steers on gas. Set per gas day, so the same number all day. | not on the direct route, or Frank gave no gas price (the diagnostics say why under `gas_error`) |
| **Gas price without energy tax** | The same less the energy tax, to agree with Frank's app. | as above |
| **Savings today / this month / since start** | What the packs saved, in EUR, against the same house without them: the import they replaced at the all-in price, less the export they gave up at what your contract pays. Shown on the footing that applies today (with saldering until it ends); the attributes carry both, plus what selling earned (`traded_kwh`, `traded_eur`) and what shadow would have (`shadow_kwh`, `shadow_eur`). | never (nought until the first counted tick) |
| **Payback time** | In how many years the packs pay for themselves on a dynamic contract **without** saldering: purchase price ÷ the yearly saving on that footing. The attributes add the same with saldering, `years_to_go` from today (saldering at its rate until it ends, then without, less what is already saved), the yearly savings and `counted_days`. `reliable` turns true after 30 counted days. Shows no value (unknown) until there is a purchase price and a day counted; the attributes stay, so the card can say which of the two it is waiting for. | never |
| **Standby load** | What the house draws while everyone sleeps, in W: last night's lowest five minutes between 01:00 and 05:00, meter plus packs. The attributes add when that was (`lowest_at`), the `night_average_w`, the `average_7_nights_w`, what it comes to in a year (`per_year_kwh`), `tonight_lowest_w` while the night is being measured, and the last 30 nights in `history`. See [Standby load](#standby-load-sluipverbruik). | never (unknown until the first night) |
| **Smart trading status** | `selling`, `would_sell` (shadow), `waiting`, `off` or `not_dynamic`. The attributes carry the three prices it weighed — `export_value_eur_kwh`, `refill_eur_kwh`, `wear_eur_kwh` — the `margin_eur_kwh` they come to, and `why` it is not selling. | never |
| **AI assistant** | `off`, `ready`, `busy`, `downloading` (Ollama fetching the model) or `error`. The attributes carry the `provider` and `model`, whether the `adviser` and `airco` steward are on, `last_asked`, `last_reason`, `last_answer`, `last_dropped` (what the checks left out, and why), `last_duration_s`, `last_error`, `download_progress`, and what the airco steward is asking (`airco_question`) or has switched off (`airco_off`). See [Advice from a local language model](#advice-from-a-local-language-model). | never |
| **Plan in words** | What the packs do this hour, in words: *levert aan het huis*, *houdt vast voor de piek van 17:00 (het net levert het huis)*, *laadt van het net*, *verkoopt aan het net*, *accu leeg: het net levert het huis* - or, when it is the SoC reserve that stops them, *accu op de SoC-reserve van 60 %: het net levert het huis*. The attributes carry the stretches of the next 24 hours (`blocks`: day, from, to, what, mean price) and the same as one sentence (`text`). | when there are no prices |
| **Changes** (*Wijzigingen*) | Who changed which setting, and when: the last change in one line, *13-12 18:02 Mischa: SoC-reserve 60 → 0 %*. The attributes carry the last fifty (`changes`: at, what, from, to, unit, who, by), for the AI card; the list is not kept in the database. See *Who changed what* below. | before the first change |
| **AI house profile** | When the house's patterns were last worked out. The attributes are what the model reads: `presence` (when somebody is home, in words, and `presence_shared`), `airco` (running hours against the outdoor temperature), the hour-by-hour figures behind them, and the `diary` of the last seven days. | until the first night |
| **Expected charge** | The charge the forecast expected for now, three hours before — its history is the expected line, to set beside the packs' own charge. Attributes: `actual_soc`, `deviation` (points above or below), `lead_hours`. | nothing taken down for now yet (unknown) |
| **Plan** | Today's cheap and dear hours with their prices, plus the numbers the ceiling was computed from, all in attributes. The series (`hours`, `forecast`, `cheap_hours`, `dear_hours`) are kept out of the recorder: two days of quarters is some 50 kB, and it takes 16. Its `hours` attribute is the whole series, each slot carrying the `role` it belongs to — `cheap`, `dear` or `normal` — which is what the card's chart is drawn from. | never |
| **Fuse headroom** | Amps still available on **the busiest single leg** — not a total, and not per leg. It is the one that would trip first; `tightest_phase` in the attributes says which. Measured against the usable limit (the fuse less your margin), so the margin is still there underneath. Per-leg detail — `amps` through the fuse, `amps_without_us`, headroom, and which packs sit on it — is in the attributes. | no per-phase sensors configured |
| **Phase detection** | Whether it knows which pack is on which leg, and how it found out. The `probes` attribute holds the measurements behind each placement. | never |
| **‹unit› phase** | Which leg that pack is on — `L1`, `L2` or `L3`. Its `source` attribute says whether that was measured or typed in. | no per-phase sensors configured |

### Binary sensors

| Sensor | What it means |
| --- | --- |
| **Healthy** | Off is good. On means the control loop is degraded — usually the grid sensor cannot be read. |
| **‹unit› online** | Whether that pack's state of charge could be read on the last tick. Off means it was skipped; it keeps running its last command regardless, so check its target sensor too. |

### Buttons

| Button | What it does |
| --- | --- |
| **Detect phases** | Measures again which pack sits on which leg of the supply. Takes about a minute per pack, during which they hold at 0. A phase you typed in yourself is left alone — set that field back to 0 first if you want it re-measured. |
| **Ask AI advice now** | Asks the assistant for advice straight away instead of at the next hour - the quickest check that the connection works. Unavailable until a provider is set under Configure → AI assistant. |

### What the active policy is telling you

| Policy | Meaning |
| --- | --- |
| Following the meter | Regulating normally, nothing limiting it |
| Difference too small to act on | Inside the deadband |
| Holding the SoC reserve | Would discharge, but the reserve says no |
| Packs empty / Packs full | Nothing left to give, or nowhere to put it |
| Mode: … | Your chosen mode is the limit |
| Held back by the main fuse | One leg of your supply is close to its fuse; see the Fuse headroom sensor |
| Measuring which pack is on which phase | A detection run is in progress; the packs hold at 0 for about a minute |
| Buying now, prices are low | A cheap hour, packs low, little sun coming |
| Cheap hour, so not discharging | An hour bought in: not selling what it came to buy |
| Keeping the charge for the coming peak | Cheaper than the coming peak, and without it the packs would run dry in the peak: the house takes the grid now |
| Holding back, a cheaper day is coming | Tomorrow buys cheaper, so tonight takes only what the floor asks for |
| Holding back, cheaper later today | A cheaper window follows the coming peak; buying stops at the floor until then |
| Not buying, the sun still fits | What is coming free would not fit if it bought now |
| Dynamic, but no prices available | The mode is on but the price sensor is mute |
| Selling to the grid, it pays | Smart trading is On and this slot earns more than the refill and the wear |
| Filling up to sell in the peak, it pays | Smart trading is On and the coming peak's sale earns more than buying now costs; buying goes past the house's own ceiling, up to **Buy up to: at most** |
| Following an external plan | EMHASS or similar is driving |
| External plan went quiet | It stopped arriving; back to following the meter |
| Fast charging / Charged, keeping full | The override is running |
| No grid reading | The meter cannot be read; nothing is commanded |
| Coordinator off | The kill switch is off |

## Big consumers

An airco, a car charger, a heat pump: set their power sensors (in W, or kW
where the sensor says so) under *Configure → Regelen → Grote verbruikers*.
This has two effects. Both were asked for on 1 November, after the airco
dehumidifying all night had already pushed the standby measurement up.

- **Their use stays out of what is learned about the house.** That covers the
  per-hour profile, the hourly average and the standby measurement. An
  evening of the car charging would otherwise teach every evening to expect
  it.
- **The switch *Accu's voeden grote verbruikers* decides who covers them.** On
  (the default) works as before: the packs follow the meter, whatever draws.
  Off, the packs give the house what it draws without them, and the big
  consumers run on the grid. A car at 11 kW would otherwise empty the packs
  in an hour, at whatever that hour costs. The status is then *Grote
  verbruiker loopt via het net*.

The trace carries `big_load_w`.

## Notifications

Since 1 November the integration says so when something is off. It says it
once per occurrence: per episode, per slot, per peak.

| When | Message |
| --- | --- |
| A pack has been unreachable for 10 minutes | *Batterij 2 is niet bereikbaar* |
| The meter has been unreadable for 5 minutes | *Geen meterstand* |
| It buys at peak level (within the price margin of the dearest hours) | *Koopt tegen piekprijs*, with the price and what it buys for |
| The forecast has the packs dry in the coming peak by at least 1 kWh, even with what is kept for it | *Accu's leeg in de piek*, with when, and how much the grid supplies then |

The messages always go to Home Assistant's own notifications. Under
*Configure → Logboek en vangnetten* they can be switched off, and a notify
service can be added for the phone, e.g. `notify.mobile_app_<phone>`. The
diagnostics carry `last_alert`.

## Checking the meter is read correctly

Three sensors, which together are how a shadow run is verified:

| Sensor | What it is |
| --- | --- |
| `…_grid_power_as_read` | the meter reading as this integration read it |
| `…_grid_power_regulated_against` | what it actually steered on |
| `…_other_controller` | what the site's own automations are commanding, signed |

The first should track your own P1 sensor exactly — same value, same sign
(+ import). If it does not, the entity or the sign convention is wrong and
nothing downstream can be trusted. It goes **unavailable** the moment the meter
cannot be read, which is the fastest way to notice a dropout.

During a shadow run the second is the *reconstruction*: the meter as it would
read if this coordinator were in charge instead of the site's automations. It
should differ from the first — that difference is roughly what the other
controller is doing. When running live the two are identical.

```yaml
type: history-graph
title: Is the meter read correctly?
hours_to_show: 6
entities:
  - entity: sensor.p1_meter_power
    name: Your own P1 sensor
  - entity: sensor.battery_management_grid_power_as_read
    name: What the integration read
  - entity: sensor.battery_management_grid_power_regulated_against
    name: What it steered on (reconstructed)
  - entity: sensor.battery_management_other_controller
    name: What your automations command
```

The first two lines should sit exactly on top of each other. If they ever
separate, that is a bug worth reporting.

## Seeing today's plan

The **Battery Management Plan** card reads it for you, top to bottom:

1. **What rule is in force** and the mode, then one line on **what comes
   next** — *"Nu: laden van het net tot 14:15"* or *"Hierna: 18:45–19:30
   verkopen aan het net"*.
2. **Vandaag** — one timeline of buying from and selling to the grid, in time
   order. Consecutive quarters with the same verdict are one row, with the
   price range of the stretch (or, for a sale, its best margin). What has
   gone is greyed and says what became of it: *geladen*, *niet geladen*,
   *verkocht*.
3. **Hoeveel wil hij nog laden** — how much the sun and the grid are still
   meant to put in, and why.

**Via het net** is what the planned hours will actually buy, not the room up
to the ceiling. The ceiling says how full buying *may* make the packs. On a
flat day, buying stops short of it: a quarter is bought on only if it beats
the dear hours it saves for by **Minimale besparing** (*Configure → Dynamisch
tarief*, 5 cents by default). Below that, the 12 % round trip and the wear
cost more than the stored kWh saves. Reported on 9 October: the card said
"Laadt tot 89 %" and 19.7 kWh from the grid, with the packs at 18 % and a
single quarter planned. Now the tile reads what the plan will buy, and the
sentence under it says why it stops there and which setting decides it:
*"Mag laden tot 89 %, maar vandaag loont maar 1.8 kWh van het net: alleen in
de tijden hierboven is stroom minstens €0,05 per kWh goedkoper dan de dure
uren waarvoor hij laadt…"*.

**The margin is what is left over, not a bare price gap.** With the packs'
purchase price filled in (*Configure → Smart trading*), a quarter qualifies
only when *price ÷ 0.88 + wear + Minimale besparing* stays under the dear
hours it saves for. That is the same sum a sale is held to. A fixed five-cent
gap covered the round trip at 0.20, but not at 0.34: on 18 October the old
rule topped up at 0.338 for an evening at about 0.39. Such a kWh costs 0.384
after the round trip, and 0.414 with three cents of wear, so the grid would
have been cheaper. The chart's green hours do not: they stay what the
legend says, the cheapest hours of the day (a flat day still paints none),
and the blue ring shows which of them it will actually buy on. Without a
purchase price there is no wear to count, and the margin keeps its old
meaning: the bare gap, which has to cover those costs itself. Since the
margin is now net, a lower setting (two or three cents) buys about as
often as five did before on cheap days, and stops the losing top-ups on
dear ones. Buying for tonight's sale (*Filling up to sell*) picks its own
quarters against what the evening pays, so this rule does not ask about
them a second time. The plan sensor carries the sum as `buy_cost`.

**It weighs energy, not hours.** One quarter of buying at full power is
1.75 kWh. A house drawing 1 kW uses that up over seven quarters, dearest
first. So the cheapest quarter is set against the mean of the seven dearest
quarters ahead, the next against the seven after those, and buying stops
where the stored energy would only replace hours it does not beat. The
house's draw is the measured one: the slow average of meter plus packs that
the sale's refill also uses. Reported on 19 October: with one reference for
every slot (the weakest of the `cheap_hours` dearest), a four-hour peak left
the fifth "dear" hour an ordinary one. The packs then sat at 5 % before an
evening at 0.46 with nothing bought at 0.30. Until the draw has been measured,
the single reference still applies.

**The house's draw is learned per hour of the day.** What the house draws at
dinner time is not what it draws at noon. A single figure for both (the last
hour's average) bought one quarter at noon on 19 October for a peak that
needed four. Each hour of the day keeps its own slow average of meter plus
packs, with about three days of memory, which survives a restart. The margin
weighs each dear slot by the draw of its own hour, and never by less than
last night's standby load. The profile is in the diagnostics as
`house_draw_profile_w`. Since 1 November Saturdays and Sundays keep their own
profile (`house_draw_profile_weekend_w`), because a weekend evening is not a
Tuesday evening. Until a weekend hour has been learned, the weekday hour
stands in for it.

**The round trip is measured.** The 0.88 above, and in selling, is where it
starts. Each day the integration counts three things:

- what was commanded into the packs, except into a pack already at its
  charge limit;
- what came out of their AC outputs;
- how their charge moved between the start and the end of the day.

The charge left over is valued at one leg of the loss. *(out + left over ×
0.94) ÷ in* is that day's round trip: the house's own loads, the packs' own
upkeep and the low-load hours included, not a datasheet figure. A day
needs at least 5 kWh in and a result between 70 % and 97 %. Once three days
are measured, the median of the last fourteen replaces the 0.88 everywhere:
buying, selling, the forecast and the cards. It needs the packs' AC output
sensors. The diagnostics carry `round_trip`, `round_trip_history` and
`round_trip_today`, and the Plan sensor's `buy_cost` says how many days the
figure rests on.

**Two sliders the owner sets, both binding: one fixed, one that looks at
prices.** They were asked for on 21 October, after a single slider had been a
level first and then an amount.

*Minimum charge* is a level. Below it, the cheapest hours before the coming
peak are bought until the packs reach it, at full power and whether or not the
margin says it pays. Above it the margin decides. A slot bought for the
minimum alone stops at the minimum. Before the peak the minimum is also
kept: at or under it, the packs do not discharge, and the house takes those
quarters from the grid. The status is *Houdt het minimum vast voor de piek*.
On 2 November, without this, the house drew the packs under 25 % again and
again in the run-up to the morning peak. The minimum bought them back each
time: 8.2 kWh at up to EUR 0.47. A peak already under way does not count,
so the minimum never buys at that peak's price. A slot within the price margin
of the peak's cheapest dear slot counts as peak too. On 1 November, 19:30 at
EUR 0.487 fell just outside the dearest hours, and the minimum bought it. Once a peak has passed, the
next one is tomorrow's.

The minimum buys only what can come out in the peak (12 December). With the
**SoC reserve** at about 60 % and the minimum at 25 %, it still bought 1.7 kWh
"tot het minimum van 25 %" at EUR 0.343 - all of it under the reserve. Now a
minimum at or under the discharge floor buys nothing. And packs that emptied
discharge again only from their release level (their floor plus **Discharge
recovery**): on 11 December at 21:45 the minimum bought the one quarter before
a 22:00 peak, 1.7 kWh at EUR 0.371, which lifted the packs to 11 % - under the
20 % they are let out from, so all of it stayed in until the morning. Now,
after empty, the minimum buys up to the release level when that is above it,
and buys nothing when the slots before the peak cannot get the packs there.
The status says so: *koopt 7000 W tot 30 %: het minimum is 25 %, maar na leeg
ontlaadt hij pas vanaf 30 %*.

Until 1 November it aimed at midnight instead, as asked on 24 September. On
the evenings of 30 and 31 October that had it buying 20 kWh at EUR 0.42-0.43
after the peak, for the house to draw back out overnight, while on 1 November
the packs met the EUR 0.49 peak empty.

*Day goal* is an amount. At 14 kWh, 14 kWh go into the packs each day, sun
included. That is counted by the charging sensors where they are configured,
and otherwise by what was commanded into the packs. It is bought whether or not
the margin says it pays, but only in a slot that passes two tests, both at the
packs' full power:

- The slot is among the day's cheapest for the whole goal, ranked over the
  whole local day with past slots included. Whatever did not fit while those
  slots went by is let go. On 21 October the amount was chased into the
  evening instead: 21:45 at EUR 0.343 was bought for kWh the packs had had no
  room for at noon.
- The slot is among the cheapest of the next 24 hours for what is still left.
  Once tomorrow's prices are out, a cheaper afternoon tomorrow beats this
  evening.

Once tomorrow's prices are out, the plan also counts **tomorrow's** goal, in
tomorrow's cheapest slots, as the purchase it will be (20 December). Until
then it saw it only after midnight. On 19 December it so kept the packs at
50 % through the evening peak at EUR 0.32 for the next day's at 0.39, and that
night the goal bought them up to 93 % all the same - so full that the next
noon they ran in the normal hours to make room. Now the peak tomorrow sees the
night's purchase in front of it, and today's charge goes out today. The plan
card and the plan in words show it: *morgen 03:00-05:00 laadt van het net*.

Neither is ever more than the room below "Buy up to: at most". The plan card
says what each one is doing. The Plan sensor carries `floor` (`to`, `hours`)
and `goal` (`kwh`, `done_kwh`, `remaining_kwh`, `hours`). Set both to 0 to
leave everything to the margin.

**Keeping the charge for the peak.** Grid-zero gives the house whatever it
asks, whenever it asks. On 1 November that meant the packs carried the house
through the afternoon at EUR 0.40 and met the EUR 0.49 peak empty. Now the
plan walks the packs' charge forward, slot by slot, for 24 hours, using the
same parts as the buying: the house's draw for each hour of the day, the
purchases and sales the plan has in it, and half the round trip lost each
way.

When that walk runs the packs dry inside the coming peak, the cheapest slots
before it are left to the grid until what they keep covers the peak. Only
slots at least the price margin below the peak's average qualify. In such a
slot the packs give the house nothing, and surplus sun still goes in. The
charge is not lost: it goes out in the peak instead. The status is *Keeping
the charge for the coming peak*, and the trace's sentence names the peak's
day when it is not today, and its average price: "bewaart voor de piek van
morgen 16:00, gem. €0.49". On 22 November at 19:00, in the dearest quarter
of the day at 0.417, it had said only "bewaart voor de piek van 15:45".
That was tomorrow's peak, at about 0.49 against 0.42 tonight. Read as
today's, long gone, it looked like holding for nothing.

Inside a peak the plan buys nothing until the peak is over. So the walk
counts the purchases the night after it will make: the same cheap slots and
margin, up to the next peak, as full as buying may go. On 8 November, without
them, it saw the packs empty in the next morning's peak. It kept charge back
in the evening at EUR 0.50, which the night then bought anyway at 0.39.

**What counts as a peak, on a flat day.** A peak is the dearest *Expensive
hours* of the 24 hours ahead, with every slot within the price margin of the
cheapest of them. Three rules keep that honest. They come from 12 November, a
day between EUR 0.30 and 0.44:

- **Fewer when less is visible:** before tomorrow's prices are published,
  only the rest of today is known. Of that shorter window proportionally
  fewer slots are dear: four hours of a day is two of twelve hours. At 10:13
  the old count made 11:00 at 0.391 a peak. The minimum was bought at
  0.36–0.415 to be ready for it, with 13:00–15:15 at 0.31–0.34 still to come
  before the real peak at 17:15.
- **Nothing is kept in a slot at peak level:** such a slot is the peak, not
  a slot to hold the charge in for a later one. At 07:00, at 0.401, it had
  said "bewaart voor de piek van 10:00". That was one quarter at 0.415,
  while the morning peak began at 07:15.
- **A peak lasts an hour or more:** a quarter or two at peak level is not
  a peak to buy the minimum for. On 17 November the next day was cheap, so
  the afternoon and evening at 0.35–0.39 were the dear part. That stretch
  ended at 20:30; 20:45 fell a tenth of a cent under the line, and 21:00
  alone rose over it again. The minimum took that lone quarter for the next
  peak and planned 20:45 at 0.347. Yet 0.27–0.34 came from 21:30, and a night
  at 0.21 came before the next real peak. The same price at 14:30 was a good
  purchase, because the long stretch of the evening came after it. A
  stretch that runs past the last published price is taken to last.
- **The minimum is never bought at peak level:** at 07:24, under the minimum
  and inside the peak, it bought at 0.418 and gave it back to the house the
  same hour. What the slots outside a peak cannot reach is left unbought.

**What the packs hold already goes first.** A purchase is weighed against
the kWh the house would otherwise import at the dearest prices. What is in
the packs already covers the dearest of those, so a purchase is for the kWh
after them. Counted from nought, every tick weighed its buying as if the
packs were empty. On 13 November at 11:15, at 47 %, it bought 12.2 kWh at
EUR 0.322, which is 0.43 back out of the packs. The charge it had already
covered the evening to 22:30, so the purchase went to the night after.
*Minimum charge* and the *Day goal* are bought whatever this says.

**Not kept when it comes back cheaper.** Keeping the charge pays when there
is nothing better to do with it until the peak. When a slot still to come
before that peak puts a kWh back for less than the present one costs the
house, with the round trip, the wear and the price margin counted, the packs
give it out now and buy it back then. This holds for the minimum too. On 12
November at 18:00 the minimum was kept at EUR 0.414 with the night ahead at
0.295, which is 0.40 back out of the packs. Packs at their floor are no
longer said to keep a minimum either: they are empty.

The walk leaves out sun beyond the usual, so on a bright day the packs end up
fuller than it says. A row's charge is where the walk stands when its slot
ends, and it is drawn and compared there (`at`, beside `start`). Drawn at the
slot's start it ran a quarter early, which is six points of charge during a
purchase or a sale at full power. The *Verwachting* card draws the walk beside the
charge the recorder measured. The chart works like Home Assistant's own
graphs: it zooms, drags, and gives a read-out under the pointer. The peak is
shaded red and the kept hours orange. The plan card has no chart; it says in
a sentence what is kept, or when the packs run dry, or how low they get. The Plan sensor carries it as `forecast` (`soc`,
`empty_at`, `short_kwh`, `lowest`, `peak`, `hold_hours`, and `soc_entities`
for the history), and each hour has `hold`.

**Above or below what was expected.** Asked for on 10 November: open the
expected charge like any entity, and see whether the packs run above or
below it. Each slot's charge is taken down once, the first time it is within
three hours. It is never overwritten: a forecast made a minute before would
always be right. These are kept for two days.

- **The sensor:** *Expected charge* (*Verwacht accuniveau*) carries the one
  for now. Home Assistant keeps its history like any other sensor, so it
  opens with its own graph and fits in a history card beside the packs' own
  charge. Its attributes add `actual_soc`, `deviation` (actual minus
  expected, in points) and `lead_hours`.
- **The card:** the *Verwachting* card draws those expectations as a grey
  dotted line under the measured one. The read-out gives both. Under the
  big figure, which is now the packs' own charge, a line says "Verwacht was
  81 % (3 uur eerder): 3 punten onder de verwachting". The ⤢ button and the
  big figure open the sensor.
- **On the Plan sensor:** `forecast` gains `expected`, `expected_now`,
  `actual_soc`, `expected_lead_hours` and `expected_entity`.

The line starts when the update is installed. Right after a restart the
next three hours are taken down with less lead.

The margin is measured against the dear hours of the next 24 hours. Once
tomorrow's prices are published, a dear morning tomorrow lets today's cheap
afternoon qualify, and it fills further. On the Plan sensor the figure is
`expected.grid_planned_kwh`, beside `expected.grid_kwh` (the room) and
`price_margin`.

`sensor.battery_management_plan` carries the day's intentions as attributes:
which hours it picked as cheap and dear, how much sun is still expected, the
usable capacity, and the resulting charge ceiling. A markdown card renders it:

```yaml
type: markdown
title: Plan for today
content: >-
  {% set p = state_attr('sensor.battery_management_plan','cheap_hours') %}
  {% set d = state_attr('sensor.battery_management_plan','dear_hours') %}
  {% set sun = state_attr('sensor.battery_management_plan','solar_remaining_kwh') %}
  {% set cap = state_attr('sensor.battery_management_plan','usable_capacity_kwh') %}
  {% set ceil = state_attr('sensor.battery_management_plan','charge_ceiling') %}

  **Sun still to come:** {{ sun if sun is not none else '?' }} kWh
  {%- if cap %} of {{ cap | round(1) }} kWh storage{% endif %}

  **Buy up to:** {{ ceil | round(0) if ceil is not none else 'not computed' }} %

  {% if p %}**Cheap hours** — buy here
  {% for h in p %}
  - {{ as_timestamp(h.start) | timestamp_custom('%H:%M') }} · {{ h.price }}
  {%- endfor %}
  {% endif %}

  {% if d %}**Dear hours** — the charge is saved for these
  {% for h in d %}
  - {{ as_timestamp(h.start) | timestamp_custom('%H:%M') }} · {{ h.price }}
  {%- endfor %}
  {% endif %}
```

### How much of the sun actually arrives

The ceiling reserves room for the sun still to come. Reserving room for *all*
of it assumes every kilowatt hour the panels make reaches a pack — but the
house is first in the queue, and at most sites it takes the larger share.

That assumption has a cost. On one site the ceiling held buying back at 45 %
through a five-hour window at €0.129/kWh, because the forecast promised ~15 kWh
more sun. 7.4 kWh arrived, and 1.7 kWh of *that* reached the packs. They were
flat by 08:00 the next morning.

So the reservation is scaled by what recent days actually delivered:

    buy up to 100 % − (sun still coming × measured share) ÷ capacity

The share is `(charged − bought) ÷ produced with room`, taken as the **median
of the last 14 days** that had at least 1 kWh of such sun and actually recorded
charging.

**"With room"** is the part of the panels' output that fell while at least one
pack was more than three points below its own charge limit. Sun that arrives at
full packs is exported whatever the packs would have wanted, so it cannot say
what share a pack with room takes — and counting it fed on itself. On
2026-09-21 the grid had filled the packs by 12:45; 7.6 of the day's 17.2 kWh
came after that, 5.5 kWh went back out, and the share read 32 % where 61 % had
gone in while there was room. A low share raises the ceiling, which buys the
packs full again, which keeps the share low.

The production sensor steps every few minutes, so each step is shared out over
the ticks it covers by how many of them had room. Days closed before this was
measured have no with-room figure and are skipped, so right after the update
the share starts again from nothing and needs three new days.

- **A fortnight** covers two weekends, so weekend habits cannot pass for the
  whole picture, and it is short enough that the season shows through — once
  the heating is on the house takes a larger share, and that reaches the
  ceiling within a couple of weeks. Being a *share*, shrinking daylight moves
  both halves together, so it stays comparable through the autumn.
- **The median, not the mean**, because a fortnight contains the odd day away
  from home or with a car on the charger, and one of those must not move a
  number the packs are steered by.
- **Under three measured days it is not used at all**, and the ceiling behaves
  exactly as it did before this existed. Days that recorded no charging are
  skipped rather than counted as zero — the charge-power sensors are optional,
  and missing data is not the same as a sun that delivered nothing.

The share never exceeds 1, so **this can only ever raise the ceiling** — it can
talk the packs into buying more, never into buying less, and cannot introduce a
new way to be caught empty. It is floored at 0.05 so a fortnight of cloud
cannot say "buy to full" on the morning of a blazing day.

`sensor.battery_management_charge_ceiling` carries `solar_capture_share` and
`solar_capture_days` in its attributes, so what it learned is visible rather
than implied. The **Plan card** says it in words under the split:

> Er komt nog 7.4 kWh zon; daarvan belandt naar verwachting 1.7 kWh in de
> accu's (23 %, gemeten over 14 dagen). De rest gaat rechtstreeks het huis in.

and while it is still unmeasured, says *that* instead — room is being held for
the whole forecast, which is the assumption worth seeing rather than hiding.

The Plan sensor's `expected` block publishes both figures: `solar_remaining_kwh`
is what the panels will make and `solar_expected_kwh` what is expected to get
past the house. The split shown on the card is read off the second, the same
number the ceiling was set from — reading it off the first would have the card
promise sun the ceiling had already written off.

### Not ranking across the peak

The cheap hours are ranked over a rolling 24 hours, which is right for deciding
*when* — at 16:00 what matters is what is still ahead. It was wrong across an
expensive stretch. Energy bought now serves what comes after it is bought and
before it is spent, so a cheap hour on the far side of tonight's peak is not an
alternative to one on this side. They are not substitutes, and ranking them
together meant tomorrow morning's cheaper quarters took the budget that
tonight needed.

Reported on 2026-09-19: the packs sat at their floor for four and a quarter
hours, charged for 75 minutes, and stopped at 31 % on a quarter boundary — the
price unchanged, the ceiling at 79 %, the market price at −0.0012 and no dear
quarter yet that day. So the buying now stops at the **next expensive
stretch**: only the hours before it compete for the budget.

The margin is still measured against the *whole* window, deliberately. What the
bound cuts off is the dear hours the buying is for, and comparing the cheap
hours only with each other would rule every one of them out and buy nothing at
all.

### How much, when a cheaper window follows the peak

Stopping the ranking at the peak fixed *when* it buys, and quietly broke *how
much*. Whatever is cheapest of what is left on this side wins by default —
however dear it has become in absolute terms — and as the genuinely cheap
quarters go by, "cheapest of what remains" climbs.

Reported on the morning of 2026-09-22: 6.1 kWh bought overnight at an average
of €0.337 with the packs already at 77 %, hours before an afternoon a third
cheaper that they held far more than enough charge to reach. The last four
purchases were at €0.348, €0.363, €0.369 and €0.398 — each one the cheapest
thing still left before the peak.

So the deadline stays and the *amount* now looks past it. When the cheap hours
on the far side of the coming peak are cheaper than this side by more than the
margin, it holds back — and how far depends on *when* that cheaper window is.

**Later the same day: buy nothing now.** *Minimum charge* is a target for
the **end of the day**, in the owner's words: "die ondergrens moet voor het
eind van de dag zijn niet in de ochtend". A cheaper window later that day is
still in time to reach it, at a better price, so the morning peak is met on
whatever the packs hold — floor or no floor. "The same day" is the peak's own
day, so seen from 22:00, tomorrow morning's peak is weighed against tomorrow
afternoon.

**Only past midnight: buy the floor, no more.** Then the end of the day comes
before any cheaper chance, and the floor is what the packs meet it with — the
bridge into the evening. With *Minimum charge* at 0 nothing is held back
here, because "buy nothing before the evening peak" is exactly the fault above
arriving from the other direction.

If you want charge in hand for the *morning* peak regardless, raise **Minimum
charge**: it is bought in the cheapest hours before the peak and goes out in
it. Not the **SoC reserve**: that stops the packs discharging below it at
*every* hour, the peak included. On 12 December, with it raised to about 60 %,
the packs stood still at 24 % through the whole evening peak.

**When the packs can carry the peak alone, any cheaper window will do.** The
margin on the hold exists so the packs do not meet a peak emptier for a
penny. When the charge above their floor sees the house through to the end of
the peak — the measured house draw over the time to the peak plus the peak
itself, with half again on top — meeting it emptier costs nothing, and the
hold applies to *any* cheaper window after it. Reported on 1 October: two
top-ups at €0.34 with the packs at 85 %, before a peak they would have crossed
with charge to spare. Until the house draw has been measured, the margin
applies as before.

The comparison either side of the peak is made over what is actually to be
bought (at least one slot, at most `cheap_hours`), so it does not jump from a
quarter to five hours as a pack crosses the band — that flipped the verdict
between "buy" and "wait" with every percent the house drew. And a hold that
cuts a purchase short frees its slot: the packs go back to covering the house
rather than sitting at nought while the meter imports.

### What the card says while it holds

The hold changes *when* the packs are filled, not *how full*, and the card has
to read that way from the first look in the morning. On 2026-09-23 it did not:
before the peak it showed the floor the hold stops at as though it were the
day's ceiling, and an empty hour list with "the packs reach the ceiling without
the grid" — and after the peak, the real ceiling and noon. Both true of their
moment; read an hour apart, a contradiction.

So while a hold is on:

- **Charge ceiling** (sensor and card) is *today's* target. The hold has its
  own attributes on the sensor: `held_to` and `held_until`.
- The card adds *"Vóór de piek van 07:45 koopt hij niets — later vandaag is het
  goedkoper."* — or, before the last peak of the day, *"hooguit tot 50 %"*.
- The hours it is waiting for are listed as **verwacht**, outlined rather than
  filled: expected, not promised, because the need is measured again when they
  arrive. Once the peak passes the same hours become *gaat laden*.

### Resting on the ceiling

The packs report whole percentage points. A bank sitting on a ceiling of 90.9
therefore reads 90 and 91 in alternate ticks, and each 90 used to restart a
purchase at full power that each 91 then stopped. Going out is immediate and
coming back is integrated, so each one cost some 45 seconds of importing at
7 kW.

Anything within two percentage points of the ceiling now counts as *at* it.
Both halves measure that room through one helper on purpose: when the
earmarking and the draw disagreed, an hour was marked for buying that the tick
then refused, which is the flapping itself.

That band only gates **starting**. With one line for both ends it merely moved
the flapping two points down: on the night of 2026-09-24, floor at 50 %, a pack
at 47 % started a purchase, stopped one point later at 48 %, was drawn back to
47 % by the house and started again — three 7 kW bursts in an hour. A purchase
under way now runs to the line itself, and once there it is not restarted in
the same slot.

### How full, when tomorrow is cheaper

Whether to buy before the peak is settled by the peak. How *full* is a fair
question for tomorrow's prices to answer: with a much cheaper day coming there
is no sense filling to the brim tonight.

So when the cheap hours beyond local midnight are cheaper than the rest of
today by more than the margin, the ceiling drops to what tonight needs, and
the rest is topped up on the cheap day. *What tonight needs* is the coming
peak's draw, from the learned profile, through one leg of the measured loss,
on top of the packs' floor. It is never less than **Minimum charge**. Until
2 November it was the minimum alone. With the minimum at 25 % and a one-cent
margin, that bought the packs to 25 % in the day's cheapest hours, and the
forecast had them dry at 21:00. That comparison is made across the
day boundary rather than across the peak: everything beyond a peak is dearer
than the cheap hour before it on every ordinary day, so that comparison fires
constantly and says nothing. It also stands down when either side is too thin a
slice to judge — two night hours seen from 02:00 are not a day.

The solar ceiling still has the last word on *how much*. A full day of sun into
packs that hold exactly that much means buy nothing, peak ahead or not; half a
day of sun means buy to half and leave the rest to the roof. The peak boundary
decides **when** it may buy, never how much.

**This does nothing until you set a floor.** *Minimum charge* ships at 0, and
reading that as a level to stop at would mean "buy nothing", which is the fault
it was reported alongside. With no floor stated, nothing is lowered.

### Filling up before a dearer day

The other direction is a setting rather than a behaviour, because it overrides
*Buy up to (fallback)* — a threshold somebody chose — and that should be opted
into rather than arrive with an update.

**Fill up before a dearer day** (off by default, under *Configure → Dynamic
tariff*): when
tomorrow's cheap hours are clearly dearer than what is left of today, buy to
*Buy up to: at most* instead of stopping at *Buy up to (fallback)*.

It **never buys room the sun is expected to fill**. That is not caution, it is
arithmetic: that energy is free, and buying it does not make tomorrow cheaper —
it exports the afternoon instead of storing it. So it only lifts a ceiling the
plain SoC threshold was holding down, never one the sun was, and with a solar
forecast configured it changes little. *Buy up to: at most* is still the last word
on how full.

### Bounding it by hand

Two sliders bound the computed ceiling, because it is only as good as the solar
forecast behind it: **Minimum charge** and **Buy up to: at most**. Leave them at
0 and 100 and the calculation passes through untouched. They only limit buying
from the grid — charging from your own surplus is never capped, since that would
be throwing sun away.

`sensor.battery_management_solar_remaining` and
`sensor.battery_management_charge_ceiling` carry the same two numbers on their
own, so they can be graphed.

The plan deliberately does **not** predict the setpoint. That depends on the
house minute by minute, and a graph claiming otherwise would look authoritative
and be wrong.

## Selling to the grid

Off by default, and it stays off until you fill in what the packs cost. With
**Smart trading** on, Dynamic tariff also sells: in a slot where a kilowatt
hour sent back earns more than buying it back later costs, it discharges the
packs at full power — within the fuse — down to **Sell down to: at least**.

Per slot it weighs three prices, all in *Configure → Smart trading*:

| | Where it comes from |
| --- | --- |
| **What it earns** | Your contract's rule: the bare market price, the market price with VAT, or a fixed rate, plus a correction (a feed-in fee goes in negative). While saldering lasts the energy tax of that slot is added, because it is netted. |
| **What refilling costs** | The mean of the cheapest hours still ahead — the same hours buying ranks — divided by 0.88 for the round trip. When the sun will refill the sale instead, that share costs what the sun would have earned going to the grid between 10:00 and 16:00 — see *Refilled by the sun* below. |
| **What it wears off** | The packs' purchase price ÷ (rated cycles × the measured capacity). EUR 5000 over 6000 cycles of 28 kWh is 3 cents a kWh. |

A slot *pays* when *earns − refill ÷ 0.88 − wear* is at least the **minimum
profit** (5 cents by default). Of the slots that pay up to the next midday it
then picks the **best**, the way buying picks the cheapest hours: as many as
it takes until the first pack reaches its sell line at full power — at full
power every pack gives its own maximum, so the emptier pack decides how long a
sale lasts, not the total above the line. It sells only in those, so the
evening's best quarters get the energy rather than the first one that clears
the threshold; while it waits for a better one the card says so. It starts
only with every pack more than two points above its sell line. It then carries on to the line and does not restart in that
slot. It never sells in an hour it is buying in, and only in Dynamic tariff.

**The next midday the sun refills by.** The window ends at midday because
the sun refills the packs after it: what is sold in the morning comes back
that afternoon. That only holds when the sun will put back at least an
hour's selling at full power. On 26 November, with 0.2 kWh of sun to reach
the packs, the window still closed at 12:00. What the night had bought for
the sale went out at 10:15 at EUR 0.52, while the evening peak was at 0.59.
The house's own draw after noon was out of sight too. On such a day the
morning's charge is still there in the evening, so the window runs on to the
next midday. The evening peak and the house's evening then compete for the
same kWh. Without a solar forecast it closes at midday, as before.

**Filling up to sell.** Buying for the house alone stops where the house
needs it to: on a day before a cheaper one only at **Minimum charge**.
If that is also the sell line, the evening has nothing to sell. Reported on
8 October: both at 70 %, a sale on the plan, and nothing above the line. So
with trading **On** (not in shadow, which sells nothing), a cheap afternoon is
filled further when tonight pays for it. It is the same test a sale is held
to, with today's purchase in place of tomorrow's refill:

- **Paired kWh by kWh:** the green hours still to come before the peak,
  cheapest first, are set against the best-paying slots of the evening, up to
  the next midday. Both are weighed at the packs' full power. The evening's
  best slots go first to what is above the sell line already.
- **Only while it pays:** a kWh is bought only while *earns − purchase ÷ 0.88 −
  wear* is at least the minimum profit.
- **Within your bounds:** no further than **Buy up to: at most**, and never
  into the room the sun is expected to fill. Sun is free, and buying its room
  would export it instead.
- **Never in a dear hour:** only in the hours the chart colours green. The
  arithmetic alone would buy at 18:00 for 0.40 to sell at 21:00 for 0.60.
- **Holds do not stop it:** "cheaper tomorrow" and "cheaper later today" are
  about the house's energy, so they do not hold this back. The policy reads
  *Filling up to sell in the peak, it pays*, and the plan card says how full,
  for which peak, and why. The Plan sensor carries it as `trade.fill_to` and
  `trade.fill_for` (when that peak starts). The trace names the peak too:
  *koopt 7000 W bij om in de piek van 07:15 te verkopen*.
- **Sold at what it cost:** reported on 10 November, the fill bought 12 kWh
  at EUR 0.40 in the night for the morning peak. In the morning the sale
  weighed each kWh against the refill after it, 0.47, and sold nothing. A kWh
  bought for a sale needs no refill after it, because the purchase was the
  refill. So until those kWh are sold, a sale weighs them against what they
  cost, the same test that bought them. This holds until the sale window
  closes, and for no more kWh than are still above the sell line. What
  the fill still means to buy counts the same way, so the plan shows the sale
  the purchase is for. The trace's `refill_eur_kwh` then shows the purchase
  price.

**The house's own evening first, when it is worth more.** A kWh sold earns
its export value. A kWh kept spares the house that hour's whole price,
markup and VAT included. So the evening's sale slots and the house's own
hours until the next refill are ranked together, best first. The house's
hours draw on what sits under the sell line first. Only what they need beyond
it is taken from the sale.

Under saldering the export is the price less the markup, about 3 cents. A
quarter at 0.60 is therefore not sold when the house pays 0.58 or more later
that evening, and the evening has more than the sell line leaves it. Asked
for on 10 November: "is het dan niet handiger dat hij het vasthoudt zodat we
hem langzaam door de avond leeg trekken?". Without a learned draw profile
the sale is chosen as before.

In a slot that is sold in, the house's draw is inside the sale's kWh: full
power covers the house first and sends out the rest.

**After a purchase or a sale** grid-zero stands at nought for two ticks
before it follows the meter again (`sp_reason` `settle` in the trace). The
meter still reads the packs' own 7 kW for a reading or two. Integrating from
there took them through half power in the old direction and then past the
house the other way. That happened 24 times over 8–13 November: 0.32 kWh
charged outside a buying slot and 0.18 kWh sent to the grid at night.

The plan also no longer lists a sale the tick would not start. A sale only
starts with more than two points above the line, so packs resting just above
it are not shown as about to sell.

**Refilled by the sun.** A kWh sold tonight need not come back from the
grid: if tomorrow's sun fills the packs anyway, it comes back for what that sun
would have earned exported — usually less than the cheapest grid hour. Only
the sun *beyond* the room the packs already have by sunrise refills a sale:
first the room there is now, then what the house draws from them overnight
(measured, as a slow average of meter plus packs), and only then the slice the
sale emptied. A sale before noon counts on the same day's sun, one after noon
on the next day's. The sun into the packs is the forecast times the measured
capture share (see *How much of the sun actually arrives*), so nothing is
counted until that share has a few days behind it — the forecast alone is
what the panels make, and most of it the house takes first. Tomorrow's
forecast comes from *Configure → Solar → Solar forecast tomorrow*, or, left
empty, from the `…_tomorrow` twins of the today sensors, which is how
Forecast.Solar names them. The trading card shows the sum as a receipt — *Opbrengst per kWh*,
*Terugvullen (60 % zon, incl. 12 % verlies)*, *Slijtage accu's*, and the
*Winst per kWh* beside the minimum it has to reach; the trace has
`refill_solar_share`.

**Saldering.** Until the date in the settings (1 January 2027 by law) the
energy tax comes back on everything fed in, which roughly doubles what a peak
earns. After that date selling stops paying on most evenings by itself — the
same peak that earned 18 cents a kWh earns 2. Nothing needs switching off.

**Shadow first.** In Shadow it decides exactly as On would and commands
nothing; what it would have sold is counted in `shadow_kwh` and `shadow_eur`
on the savings sensors. Shadow never empties a pack, so it keeps its own
account of what it has "sold" and stops where the real packs would have, until
the next buy fills them again. Dry run with trading On counts as shadow too.

**In the plan.** With trading on or in shadow, the **Plan card** gets a
*Wanneer verkopen* list: the slots still to come that would pay to sell in —
the live decision asked of every slot ahead, with that slot's own prices,
the cheapest refill *after* it, and saldering as it will be on that day —
and the slots it did sell in (or would have, in shadow). Consecutive quarters
read as one row, with the best margin of the run. Only the slots it will
actually sell in are listed — the best ones, as many as the packs can fill —
not every slot that would pay. A buy hour is never listed:
the tick gives that hour to buying. What no price list can know is whether the
packs will be above **Sell down to** when the hour comes, so the card says how
many kWh sit above it right now. The same is on the Plan sensor: `sell`,
`sell_margin` and `sold` per hour, and a `trade` block.

**What was saved.** The savings sensors count every tick, whoever is driving:
the same house without packs would have drawn *meter + packs*, and the
difference in what the two cost is the saving. Pack power is the measured
battery power sensor where one is configured, the command read back otherwise.
Both footings are kept — with saldering and without — so a payback time can be
read on the one that will actually apply. A day can come out negative: sun
stored costs the export it replaced, and is only repaid when it is used.

**Beside the Anker app.** The app's *Inkomsten* counts something else. It
takes every kWh out of the packs at the price of the moment, and takes
nothing off for what charging them cost, for the round trip, or for the
export that stored sun replaced. Over 8–10 November that came to EUR 27,
against a real saving of about 5. So the savings sensors also carry
`discharged_kwh` and `gross_eur`, counted the app's way. The savings card
shows them under the tiles, marked as the app's figure, so the two can be
compared. The payback time stays on the real saving.

Every tick's verdict is in the trace (`export_value_eur_kwh`,
`refill_eur_kwh`, `sell_margin_eur_kwh`, `trade_why`) and in the diagnostics
under `trading`. `trade_why` says what stopped it: `no_battery_price`,
`no_capacity` (measure the full-charge time), `no_export_value` (a third-party
price sensor has no market price — only a fixed rate works there), or
`margin_too_small`.

### The payback time

**Payback time** answers the question as asked: with a dynamic contract, and
once feeding back no longer nets, in how many years do the packs repay what
they cost? It is the purchase price over the yearly saving *without*
saldering, where the yearly saving is what has been saved per counted hour,
times a year. With saldering sits beside it, and `years_to_go` is the one that
will actually come true from today: saldering's rate until the end date,
the rate without it after, less what is already saved.

It extrapolates, so read it with the measurement: a few weeks in September say
little about a winter, when there is less sun to shift and the peaks differ.
The card says how many days it rests on, and calls anything under a month too
short to build on.

### Where the cards go

Trading and saving are two different questions, looked at at different times,
so they are two cards:

- **Battery Management Trading** goes on the battery dashboard, beside the
  other controls: *+ Add card → By card → "battery"*. It finds its own
  entities, so there is nothing to fill in.
- **Battery Management Savings** gets a dashboard of its own. Make a new
  dashboard and paste [`dashboards/besparing.yaml`](dashboards/besparing.yaml)
  into its raw configuration editor: the card, savings per day and per month
  as bars, the running total, and the standby load per night. The card colours each figure green when the
  packs saved money and red when they lost it; half a cent either way counts as
  nought and stays uncoloured. The graphs name entity ids; on a Dutch install
  check them under *Settings → Entities* first, as the file explains.

## Standby load (sluipverbruik)

**Standby load** is what the house draws while everyone is asleep: the
fridge, the router, the ventilation, the circulation pump, everything left on
standby. It stands all day as well, so every 100 W of it is about 875 kWh a
year.

It is measured every night between 01:00 and 05:00, as the meter plus what the
packs give. That is the house's own draw whether the packs or the grid are
covering it, and it does not depend on which. The figure is the **lowest
five-minute average** of the night. Five minutes is long enough that the
fridge's compressor switching off is not taken for the floor, and short
enough that the compressor switching on does not lift it.

- **A purchase is left out.** The packs' power sensor trails the meter by
  10–30 s, so for that long a purchase starting or stopping looks like a
  house drawing 7 kW more or less than it does. Any five minutes in which the
  packs' power moved by more than 1 kW does not count.
- **A night needs an hour of steady readings,** or it is not reported. The
  previous night's figure stays.
- **It is reported once the night is over,** at 05:00. Until then,
  `tonight_lowest_w` shows how low it has been so far.
- **A restart in the night keeps the night.**

What the packs themselves use is not in it: the conversion losses of covering a
few hundred watts are paid from the battery, not drawn from the meter. Comparing
what the packs delivered overnight with how far their charge fell puts that at
roughly 100 W for two Max AC packs.

**Tracking it down.** Late in the evening, switch the groups in the meter
cupboard off one at a time, watching the per-phase power of the P1 meter, and
see where the most disappears. The next morning's figure shows whether what
was switched off for good made a difference; the dashboard below has a bar per
night.

## One pack at low load

At night the house draws a few hundred watts, and by default both packs cover
it, about 225 W each. That is the least efficient part of a pack's range: what
it loses converting is large compared with what it delivers. Over the nights
in the September traces the packs' charge fell by about 560 W worth while they
delivered about 450 W.

The **One pack at low load** switch lets the fullest pack carry any discharge
up to 1500 W alone while the other rests:

- **Above 1500 W both share again,** and it only goes back to one pack below
  1125 W, so a demand resting near the line does not swap every tick.
- **The pack carrying it keeps doing so** until the other is five SoC points
  fuller. Then they swap, so both are used about equally.
- **Two packs are used whenever one cannot do it alone:** when only one may
  discharge, or when the fullest one's own ceiling (the fuse protection, most
  often) is below the demand.
- **Charging and selling are not affected.**

Whether it saves anything depends on what a resting pack still uses, which is
why it is a switch and not a default. Every night between 01:00 and 05:00 the
integration sets what the packs delivered (their AC output sensors) against how
far their charge fell. The switch's attributes average that per setting:
`efficiency_one_pack_pct` and `efficiency_both_pct`, with the number of
nights behind each (`nights_one_pack`, `nights_both`) and the nights themselves
in `history`.

- **What a night needs:** a power sensor on each pack, no charging in the
  window, and at least 1 kWh drained. SoC comes in whole points, so a single
  night can be a few percent off either way; compare a few nights of each.
- **What does not count:** a night in which the switch was flipped is kept
  as `mixed` and counted towards neither.

**What it measured.** The line started at 800 W. Measured per 1 % of charge
across the September and October traces, a pack returned about:

| per pack | returned |
| --- | --- |
| 150–300 W | ~79 % |
| 300–500 W | ~87 % |
| 500–800 W | ~93 % |
| 800–1500 W | ~98 % |

These figures assume 1 % is 140 Wh, so read them against each other rather
than as absolutes. Nights with both packs sharing ~450 W came out at 78–80 %,
and nights with the switch on at 86–90 %. That is some 45–50 W less lost
through a sleeping house. One pack at 1200 W also loses less than two at
600 W, so the line is now 1500 W; above that there were too few measurements
to say.

## External plan (EMHASS)

The **External plan** mode does not plan anything itself. It executes a plan
produced elsewhere — typically [EMHASS](https://github.com/davidusb-geek/emhass),
which optimises against price, solar and load forecasts.

**EMHASS is a separate project.** It is not installed with this integration and
is not a dependency (`requirements: []`). Install it yourself, then have it call
`battery_management.set_setpoint` — positive discharges, negative charges.

What this integration keeps doing underneath the plan: the SoC-weighted split
across packs, the per-unit and total capacity clamps, never commanding two packs
in opposite directions, the SoC reserve (which overrules the plan), and the safe
revert on unload.

If no plan arrives for `external_timeout` minutes (default 15) it hands control
back to normal grid-zero regulation rather than freezing the packs on the last
instruction — they have no watchdog of their own. Home Assistant raises a repair
issue explaining what is missing, and clears it once a plan arrives.

## Advice from a local language model

A language model running on your own hardware (Ollama, through Home
Assistant's Ollama integration and its AI Task) may help on dear days. It
reads what the algorithm knows and knows things the algorithm does not:
guests, a cold snap, a car to charge. It cannot steer the packs. It may turn
five knobs, within bounds, until a time no more than a day away. Every
decision every 15 seconds is still the algorithm's; only its inputs move.

| Knob (`set_advice` field) | Bounds | What it is |
| --- | --- | --- |
| `price_margin` | 0 – 0.10 EUR/kWh | what a purchase must clear |
| `trade_margin` | 0 – 0.20 EUR/kWh | what a sale must earn |
| `sell_floor` | 20 – 100 % | how far selling may empty the packs |
| `minimum_charge` | 0 – 80 % | the level bought up to before the peak, whether or not it pays (*Minimum charge*) |
| `day_goal` | 0 – 60 kWh | the day goal |

- **Your own values stay.** The sliders keep showing what you set. An advice
  lies over them, and is saved apart from them.
- **Shadow first.** The **AI advice applied** switch is off by default. Then an
  advice is only shown on the **AI advice** sensor (`shadow`) and written to
  the trace's `advice` column. Switched on, the algorithm works with it
  (`live`).
- **It ends.** At midnight unless it says otherwise, never more than 24 hours
  on. A new advice replaces the last; `clear_advice` drops it.
- **Out of bounds is refused, not clamped.** A model asking for a sell floor of
  5 % has misunderstood something, and quietly making it 20 % would hide that.
- **`get_context`** hands the model conclusions rather than rows. That covers
  the hours ahead with their price and what the plan does in them, when the
  packs run dry, today's goal, and the knobs with their own and effective
  values and bounds. A small model reads well and adds up badly.

**Setting it up - the easy way.** Battery Management asks the model itself
(6 December). Open **Configure → AI assistant**:

1. **Connection.** Pick where the answers come from, then fill in what that
   one needs. On saving it asks one small test question, so a wrong address
   or model shows up on the screen, not at three in the morning.

   | Provider | What you fill in |
   | --- | --- |
   | **Ollama** on a server of your own | its address, e.g. `http://192.168.1.50:11434`, then a model from the list. A model the server does not have yet (`qwen2.5:14b-instruct` is offered) is downloaded by itself after saving; the **AI assistant** sensor shows the progress. Ollama must listen on the network: `OLLAMA_HOST=0.0.0.0:11434` in its service. |
   | **Claude** (Anthropic API) | an API key from console.anthropic.com, then a model from your account (Claude Opus 5.5 first). The Anthropic library is installed the first time Claude is chosen, never before. The key stays in Home Assistant and is left out of the diagnostics. Hourly advice with Opus 5.5 costs roughly € 0.50-1 a day, with Haiku 5.5 a few cents. |
   | **OpenAI-compatible** | the address up to `/v1` and a key if it wants one: OpenAI, LM Studio, vLLM, llama.cpp, LocalAI, OpenRouter, Gemini's compatibility endpoint. Asked for a JSON schema first, then for plain JSON if the server refuses that. |
   | **Home Assistant AI Task** | an AI Task entity another integration already provides: Ollama, OpenAI, Google, Anthropic. |

2. **Adviser.** Switch it on, hourly or twice a day (06:05 and 13:35), with
   any extra entities and a note about the house. Each extra entity reaches
   the model with its unit ("Outdoor: 4.5 °C", not "4.5"); a weather entity
   brings its forecast for the coming days (`weather.get_forecasts`), a
   calendar its event, an airco what it is doing. It does what the blueprint
   below does: the five knobs, within bounds, shadow until **AI advice
   applied** is on. **Ask AI advice now** tries it straight away.
3. **Airco's.** The airco's it may propose, the residents, the phone (only
   Home Assistant app phones are offered: only they can answer *Ja* or
   *Nee*), the price to ask from and the comfort bounds. Same rules as the
   blueprint: nothing is switched without a *Ja*. A *Nee* holds until the dear
   hours are over, and so does no answer in ten minutes (until 20 December it
   counted for an hour, and on 19 December the phone was asked three times),
   and what went off comes back exactly as it was - through Home Assistant's
   own reproduce-state, from a snapshot that survives a restart - as soon as
   someone comes home or the price drops under the threshold.

The **AI assistant** sensor says `off`, `ready`, `busy`, `downloading` or
`error`, with the provider, the model, what it last answered and why, the
last error, and what the airco steward asked and switched off.

**The algorithm checks the model.** The first real advice (6 December, 20:44)
wanted to "buy more in the cheap hours", and to do so raised the purchase
margin - which buys *less* - and the day goal, on a night where buying at 0.39
to save 0.41 loses money through the round trip. It also expired at 02:43,
before the cheap hours began. So now:

- the model also says what it wants (`intents`: buy more or less, sell more or
  less), and a knob turned the other way is dropped. *Minimum charge* counts as
  buying, like the day goal: it is a level the packs are bought up to before
  the peak, whether or not it pays. Until 11 December it was explained to the
  model as "holding", and it kept raising it while it meant to buy less;
- buying more - a higher day goal or minimum charge, a lower purchase margin -
  is dropped when the context says buying to store does not pay. Buying more pays
  only for hours where the packs would otherwise fall short *and* that cost
  more than the cheapest hour divided by the round trip, plus wear: a
  shortfall in normal hours, with the peak already covered, is no reason
  (6 December, 21:20);
- an advice about buying lasts at least through the cheap stretch it is about,
  one about holding or selling through the dear stretch (never beyond 24 h);
- a knob set to the owner's own value is no advice and is left out;
- an answer that leaves no advice - nothing to advise, or all of it dropped -
  does not take back the advice standing: that runs until it ends, or a new
  one replaces it. Until 20 December it did, and the model, leaning towards
  buying more one hour and less the next, flipped the day goal between 10 and
  20 kWh twenty-two times on 19 December. The history says *het advies van
  13:05 blijft staan tot 01:05*.

What was dropped, and why, is on the **AI assistant** sensor (`last_dropped`)
and in the logbook. The context it reads now says, per hour, what the house is
expected to use and what the packs cannot give (`house_kwh`, `short_kwh`), the
shortfall split by price role (`short_kwh_by_role`), the cheap and dear
stretches (`windows`), and whether buying to store pays, in a sentence
(`buying.says`), worked out from the measured round trip and the wear.

**The AI logbook.** Every question and every answer is kept, one JSON line each,
in `config/battery_management_ai/YYYY-MM-DD.jsonl`, for as long as the trace
files: when, which job (advice, airco), provider and model, how long it took,
the whole question, the whole answer, and what was done with it (`advice`,
`no_advice`, `refused`, `error`, and for the airco `asked_phone`, `ja`, `nee`,
`no_answer`, `switched_off`, `restored`) with what was dropped and why.

**What it learns from the house.** A language model does not learn from data
the way a person does; it reads a summary. Every night at 04:20 (and shortly
after a start) Battery Management works out from Home Assistant's own history
of the last 28 days:

- when somebody is home, per hour, weekdays and weekends apart, from the
  residents (or every person when none are chosen);
- how long the airco runs a day, and how much of that in the evening, per band
  of outdoor temperature (from the airco's and the **Outdoor temperature**
  sensor's history - empty, it looks for an "outdoor" or "buiten" sensor among
  the extra information);
- a diary, minute by minute: what came from the grid in the cheap, normal and
  dear hours, how full the packs were when the dear hours began, and how low
  they got - beside what was advised that day, so the model can see whether
  its advice was needed.

The **AI house profile** sensor shows it all. The presence pattern goes along
with Ollama by default, where it stays at home; to Claude, OpenAI or another
cloud provider only when **Send the presence pattern along** is switched on.

**Chat with it.** Battery Management adds a conversation agent to Assist,
**Battery Management AI chat** (11 December). Pick it in Assist - in the app,
by voice, or in the chat on the AI card - and ask it anything: *why do you
charge tonight?*, *when do you discharge today?*, *what did you advise this
afternoon, and why?* It answers from what the adviser reads, plus the plan in
words, the advice standing and its own last steps. Ask it to change something
- *zet minimaal laden tot morgen op 40%* - and it does: for at most 24 hours,
within the bounds, applied at once (also while **AI advice applied** is off,
because you asked), and the adviser leaves it alone until it ends. *Zet terug*
takes it back. Your own settings are never touched. Every question and answer
goes in the logbook.

**When it charges and discharges.** The **Plan in words** sensor says what the
packs do this hour, and its attributes the stretches of the next 24 hours:
*laadt van het net*, *levert aan het huis*, *houdt vast voor de piek van 17:00
(het net levert het huis)*, *verkoopt aan het net*, or *accu leeg: het net
levert het huis*. The adviser and the chat read the same sentence.

**The AI dashboard.** The **Battery Management AI** card
(`custom:battery-management-ai-card`) puts it on one card: who answers and how
it went, the advice beside your own values and what the checks left out, when
the packs charge and discharge, what it learned about the house and the diary,
a chat, the **history** of what it did - every advice, every chat, every
airco question - newest first, five to a page, and **who changed what** (below),
also five to a page. A SoC reserve above 0 is named at the top, with the
reminder that it holds in the peak too. It finds its entities by itself. For a dashboard
of its own: Settings → Dashboards → Add dashboard → *New dashboard from
scratch*, open it, ⋮ → Edit → ⋮ → *Raw configuration editor*, and paste:

```yaml
views:
  - title: AI-assistent
    path: ai
    type: panel
    cards:
      - type: custom:battery-management-ai-card
```

Or add it to an existing dashboard from the card picker ("Battery Management
AI").

**Who changed what.** "maak ook een log aan wie dit heeft aangepast" (13
December, after the SoC reserve had gone up to about 60 % on 12 December and
nothing said by whom). Every change to one of the integration's settings - its
numbers, switches and selects - is written down with who made it:

- **a person**, by name: the change carries their user id, from the
  dashboard, the app or Assist;
- **an automation or a script**, by its name: *automatisering 'Reserve voor de
  avond'*; a script a person started reads *Mischa via script 'Reserve omhoog'*;
- **the AI**: an advice laid over the settings, from the *AI-adviseur* or the
  *AI-chat*, with what and until when, and whether it was applied;
- **the options**: what changed under Configure, *via Configureren* (Home
  Assistant does not say who there). API keys are never written down, only
  that they changed;
- **Battery Management zelf** for whatever is left.

One file a day in `config/battery_management_changes/YYYY-MM-DD.jsonl`, the
last fifty on the **Changes** sensor and the AI card, and in what the adviser
and the chat read - so *wie heeft de reserve aangepast?* gets an answer. It
starts with this version; for a change before it, Home Assistant's own
**Logbook** (Settings → Logbook, pick the entity) shows who did it.

Use either this or the blueprints below, not both: two advisers would
overrule each other every hour.

**Setting it up - with blueprints.** Add Home Assistant's own **Ollama** integration, pointed at
the server that runs it. A 14B model fits a 12 GB card, e.g.
`qwen2.5:14b-instruct`. Ollama's integration provides an **AI Task** entity.
Then import two blueprints:

- **AI adviser** (`ai_advice.yaml`). Every hour at :05, and at 13:35 once
  tomorrow's prices are in, it hands the model the context and any extra
  entities you choose: a weather forecast, a calendar, the car. It asks for an
  answer in a fixed shape and passes it to `set_advice`. "No reason today"
  clears an advice the model set before. Leave **AI advice applied** off for a
  while and watch the AI advice sensor: that is shadow.
- **AI airco steward** (`ai_airco_steward.yaml`). Every quarter hour, when none
  of the residents is home and the price is above your threshold, it offers the
  model the airconditioners that are on. An airco in a room already outside
  your comfort bounds is not offered. The model proposes which to switch off,
  and your phone asks **"Airco uitzetten?"** with *Ja* and *Nee*. Only after
  *Ja* is a snapshot taken and the airco switched off. The snapshot is restored
  as soon as someone comes home or the price drops under the threshold.

## Services

| Service | What it does |
| --- | --- |
| `battery_management.set_setpoint` | Force the integrator's setpoint (+ discharge, − charge). The next tick clamps it to what the packs can deliver and regulation carries on. |
| `battery_management.start_fast_charge` | Charge every unit at full power to its limit, then switch off by itself. |
| `battery_management.stop_fast_charge` | End fast charging. |
| `battery_management.get_context` | What a language model needs to advise on, as a response (see *Advice from a local language model*). |
| `battery_management.set_advice` | Lay an advice over up to five knobs, within bounds, until it expires. Responds with the advice as it stands. |
| `battery_management.clear_advice` | Drop the advice; your own settings hold again. |

Each takes an optional `config_entry_id`; leave it out to act on every
coordinator.

The card shows status + setpoint, an enable toggle, a fast-charge button (with a
confirm dialog), and a per-unit SoC bar / target / status. If the card doesn't
appear after install, hard-refresh the browser; if it still doesn't, add
`/battery_management/battery-management-card.js` (JavaScript Module) under
Settings → Dashboards → Resources.

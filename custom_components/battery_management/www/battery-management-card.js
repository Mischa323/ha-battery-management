/**
 * Battery Management management card.
 * Vanilla web component (no build step). Ships with the integration and is
 * auto-registered, so `type: custom:battery-management-card` just works.
 */

/**
 * When this file ran, and as what. Measured, not assumed.
 *
 * Four fixes were shipped at this problem on reasoning alone and none of them
 * landed, so the file now reports its own circumstances instead. Two facts
 * decide almost everything:
 *
 * - `document.currentScript` is an element inside a classic script and null
 *   inside a module. That is the difference between running *during* parsing
 *   and running after it, and Lovelace builds its cards in between.
 * - `document.readyState` says how far the page had got. "loading" means this
 *   ran early enough by construction; "interactive" or "complete" means it
 *   cannot have been.
 */
const BOOT = {
  at: typeof performance !== "undefined" ? Math.round(performance.now()) : -1,
  readyState: typeof document !== "undefined" ? document.readyState : "?",
  loadedAs:
    typeof document !== "undefined" && document.currentScript ? "script" : "module",
  src:
    typeof document !== "undefined" && document.currentScript
      ? document.currentScript.src
      : "",
};

const FILL = {
  charging: "var(--info-color, #039be5)",
  discharging: "var(--warning-color, #ff9800)",
  fast_charge: "var(--info-color, #039be5)",
  // a coordinator that has stopped steering must not look like a calm one
  degraded: "var(--error-color, #f44336)",
  off: "var(--secondary-text-color)",
};

/** Config values end up in innerHTML, so keep markup out of them. */
const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]
  );

/** The three decisions a price slot can belong to, and how they are drawn. */
const PRICE_COLOUR = {
  cheap: "#089408",
  dear: "#e07070",
  normal: "var(--disabled-text-color, #8a8a8a)",
  // an hour that has gone and has no recorded verdict - the integration was
  // not running during it, or it comes from the recorder rather than the plan
  past: "var(--disabled-text-color, #8a8a8a)",
};
// The hours the charging is actually aimed at, drawn as a ring around the bar
// rather than a fourth fill colour. Two reasons. The plan is a *subset* of the
// cheap band, so it has to sit on top of green rather than replace it - a bar
// cannot be two fills at once. And green/red already carries the band, which
// is the worst pair for deuteranopia; blue is the one hue that stays distinct
// from both under every common CVD, so the third channel does not need hue to
// be told apart in the first place - it is a ring, and nothing else is.
const PRICE_BUY_RING = "#3b82f6";
// Both bands are prices now, and neither says what the packs will do - that is
// the ring's job. "cheap" said "goedkoop genoeg om te kopen" while it was
// ranked over a rolling window and meant "an hour we would buy on"; ranked over
// the calendar day it simply names the cheapest hours of today, and wording it
// as an offer would promise something three other conditions still gate.
// "dear" lost its claim earlier the same day, when the discharge hold went.
const PRICE_SAYS = {
  cheap: "bij de goedkoopste uren van vandaag",
  dear: "duur uur",
  normal: "gewoon de meter volgen",
  past: "geweest",
};
// The same in the past tense. The colour survives the hour because a price
// does, but the wording must not: "de goedkoopste uren van vandaag" reads as
// something still on offer when it is said about 09:00 at teatime.
const PRICE_WAS = {
  cheap: "was een van de goedkoopste uren",
  dear: "was een duur uur",
  normal: "gewoon de meter gevolgd",
  past: "geweest",
};

/** The sun expected to reach the packs, falling back to the bare forecast.
 *
 * The two were the same number until the share was measured, so an older
 * integration publishes only the forecast - and half a sentence with a dash in
 * it is worse than the slightly optimistic figure it replaced.
 */
const arriving = (expected) =>
  expected.solar_expected_kwh === null || expected.solar_expected_kwh === undefined
    ? expected.solar_remaining_kwh
    : expected.solar_expected_kwh;

/**
 * Why the ceiling is holding room open, in the reader's terms.
 *
 * The ceiling is the one number on this card that decides whether the packs
 * get filled, and it is set by a forecast of sun that mostly never reaches
 * them - the house is first in the queue. Left unsaid, "koopt bij tot 45 %"
 * reads as a setting rather than as a bet, and the owner who lost a night to
 * exactly that had no way to see the bet being placed.
 *
 * So: what the panels will make, how much of it history says gets past the
 * house, and - while that is still unmeasured - that it is assuming all of it,
 * which is the case worth warning about rather than hiding.
 */
function sunShareSays(expected) {
  const coming = Number(expected.solar_remaining_kwh);
  if (!Number.isFinite(coming) || coming <= 0.05) return "";
  const share = expected.solar_capture_share;
  // an integration too old to publish the share at all, or a card cached from
  // before it existed: say nothing rather than warn about a measurement this
  // pairing was never going to make
  if (!("solar_capture_share" in expected)) return "";
  if (share === null || share === undefined) {
    return (
      "Er komt nog " + kwh(coming) + " zon en er wordt ruimte voor alles " +
      "vrijgehouden — nog niet gemeten hoeveel daarvan de accu's haalt."
    );
  }
  return (
    "Er komt nog " + kwh(coming) + " zon; daarvan belandt naar verwachting " +
    kwh(expected.solar_expected_kwh) + " in de accu's (" +
    Math.round(share * 100) + " %, gemeten over " + expected.solar_capture_days +
    " dagen). De rest gaat rechtstreeks het huis in."
  );
}

/** What one bar says: its hour, its price, its verdict, and whether we bought.
 *
 * Three facts, strongest last and only one of them shown. "bought" is the grid
 * actually being paid and only ever appears on an hour that has happened, so
 * it can never read as a promise. "buy" is an intention and is worded as one -
 * the pack still has to be low enough when the hour comes round, and the sun
 * may have made it moot by then.
 */
function planSays(item, past) {
  if (item.bought) return " — toen geladen";
  if (!item.buy) return "";
  // On a folded hour the ring means "some of this hour", and saying which
  // part keeps it from reading as a promise about the whole of it.
  const share =
    item.parts > 1 && item.buyParts && item.buyParts < item.parts
      ? ` (${item.buyParts} van de ${item.parts} kwartieren)`
      : "";
  return (past ? " — hier zou hij laden" : " — hier gaat hij laden") + share;
}

/** Why a folded hour has no single verdict, and what to do about it. */
const mixedSays = (bar) =>
  bar.mixed ? " — gemengd uur, zoom in voor de kwartieren" : "";

function slotLabel(bar) {
  const says = (bar.past ? PRICE_WAS : PRICE_SAYS)[bar.role] || "";
  return (
    `${hhmm(bar.start)} — ${bar.price.toFixed(3)} €/kWh — ${says}` +
    planSays(bar, bar.past) +
    mixedSays(bar)
  );
}

/** Chart styles, shared by both cards. */
/**
 * Every rule of `css` under `scope`, so a card styles only itself.
 *
 * The cards are drawn in the page's light DOM: a style element in one reaches
 * every other card on the dashboard. That is how the main card's `.bar` - a
 * 10 px progress bar - cut the forecast card's buttons in half (10 November),
 * and on a dashboard with several of them the plan card's `.split` moved the
 * main card's charge bar. Each card now puts its own root class in front of
 * every selector it writes. Plain rules only: no at-rules are used here.
 */
function scopeCss(css, scope) {
  return css
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/([^{}]+)\{/g, (whole, selectors) => {
      const scoped = selectors
        .split(",")
        .map((part) => part.trim())
        .filter(Boolean)
        .map((part) => (part === scope || part.startsWith(scope + " ") || part.startsWith(scope + ".")
          ? part
          : scope + " " + part));
      return scoped.length ? "\n" + scoped.join(", ") + " {" : whole;
    });
}

const PRICE_CSS = `
          .phead { display:flex; justify-content:space-between; align-items:baseline;
                   font-size:.92em; margin-bottom:8px; }
          /* pan-x: the browser keeps horizontal dragging, which is what makes
             scrolling through the day feel native. Pinching is ours, and is
             taken off the browser in the handler rather than here, so a
             one-finger drag is never stolen from it. */
          .pscroll { overflow-x:auto; overscroll-behavior-x:contain; touch-action:pan-x; }
          .plot { display:flex; align-items:flex-end; gap:2px; height:96px; position:relative; }
  /* Zoomed in, the bars stop sharing the width and take the one the zoom
     works out, so the strip scrolls instead of shrinking. A max-content width
     is what keeps the zero line and the axis as long as the bars rather than
     as long as the window they are seen through. */
  .plot.wide, .paxis.wide { width:max-content; min-width:100%; }
  .plot.wide .slot, .paxis.wide span { flex:0 0 var(--bw, 11px); }
          .zero { position:absolute; left:0; right:0; height:1px; background: var(--divider-color); }
          .slot { flex:1 1 0; height:100%; position:relative; min-width:0; }
          .pbar { position:absolute; left:0; right:0; }
          .pbar.up { border-radius:4px 4px 0 0; }
          .pbar.down { border-radius:0 0 4px 4px; }
  .pbar.past { opacity:.35; }
          .slot { cursor:pointer; touch-action:manipulation; }
  .slot.now .pbar { outline:2px solid var(--primary-text-color); outline-offset:1px; }
  /* dashed, so a tapped bar never gets mistaken for the current one */
  .slot.picked .pbar { outline:2px dashed var(--primary-text-color); outline-offset:1px; }
  /* box-shadow and not outline: "now" and "picked" have both already claimed
     the outline, and a planned hour can be either of those at the same time.
     A ring drawn this way sits inside theirs instead of overwriting it. */
  .pbar.buy { box-shadow:0 0 0 2px ${PRICE_BUY_RING}; }
          .paxis { display:flex; gap:2px; margin-top:4px; font-size:.72em;
                   color: var(--secondary-text-color); }
          .paxis span { flex:1 1 0; text-align:center; min-width:0; }
          .legend { display:flex; flex-wrap:wrap; gap:12px; margin-top:8px; font-size:.78em;
                    color: var(--secondary-text-color); }
          .legend i { display:inline-block; width:10px; height:10px; border-radius:3px;
                      margin-right:5px; vertical-align:middle; font-style:normal; }
          .pnav { display:flex; align-items:center; justify-content:center; gap:14px;
                  margin-top:8px; font-size:.86em; }
          .pnav .pbtn { cursor:pointer; user-select:none; padding:1px 10px 3px;
                        border-radius:8px; touch-action:manipulation;
                        background: var(--secondary-background-color);
                        color: var(--primary-text-color);
                        border:1px solid var(--divider-color); }
          .pnav .pbtn.off { opacity:.3; cursor:default; }
          .pnav .pday { min-width:8.5em; text-align:center; cursor:pointer;
                        color: var(--secondary-text-color); }
          .pnav.pzoom { margin-top:4px; }
          .pnav .plevel { min-width:7em; text-align:center;
                          color: var(--secondary-text-color); }
`;

/** The day picker, shared by both charts. */
const PRICE_NAV = `
            <div class="pnav">
              <span class="pbtn" id="pprev" title="dag terug">‹</span>
              <span class="pday" id="pday" title="terug naar vandaag"></span>
              <span class="pbtn" id="pnext" title="dag verder">›</span>
            </div>
            <div class="pnav pzoom" id="pzoom" style="display:none">
              <span class="pbtn" id="pout" title="uitzoomen naar hele uren">−</span>
              <span class="plevel" id="plevel"></span>
              <span class="pbtn" id="pin" title="inzoomen naar de kwartieren">+</span>
            </div>`;

const PRICE_LEGEND = `
            <div class="legend">
              <span><i style="background:${PRICE_COLOUR.cheap}"></i>Goedkoopste uren van vandaag</span>
              <span><i style="background:transparent;box-shadow:inset 0 0 0 2px ${PRICE_BUY_RING}"></i>Hier gaat hij laden</span>
              <span><i style="background:${PRICE_COLOUR.dear}"></i>Duur uur</span>
              <span><i style="background:${PRICE_COLOUR.normal}"></i>Verder de meter volgen</span>
              <span><i style="background:${PRICE_COLOUR.cheap};opacity:.35"></i>Geweest (vervaagd, kleur blijft)</span>
            </div>`;

/**
 * A published timestamp, shown in the reader's own clock.
 *
 * Slicing the ISO string was two hours wrong for half of Europe: Frank
 * publishes in UTC, so midnight arrived on the chart labelled 22:00 and the
 * evening peak looked like an afternoon one. Parse it, then format it.
 */
/**
 * Every entity we could refer to.
 *
 * Home Assistant hands `getStubConfig` the entities *not already used* on the
 * dashboard, which is not the same thing at all: once the Plan sensor is on a
 * card, it disappears from that list and a second card can no longer find it.
 * The suggestion is a fine starting point, so it goes first, with everything
 * Home Assistant knows about behind it.
 */
function knownEntities(hass, entities) {
  const suggested = Array.isArray(entities) ? entities : [];
  const everything = Object.keys((hass && hass.states) || {});
  return [...suggested, ...everything.filter((id) => !suggested.includes(id))];
}

/**
 * A state, or one particular option of it, in the reader's own language.
 *
 * The integration already ships nl/en translations for every mode and every
 * policy. Repeating them here would give the card a second vocabulary that
 * drifts from the entity's the first time one is reworded, so this asks Home
 * Assistant's own resolver instead. It takes an explicit value, which is what
 * lets the dropdown label the options the coordinator is *not* currently in.
 *
 * Older frontends have no such method — then the raw key, tidied up. Ugly, but
 * never wrong, and the raw key is what the documentation calls it anyway.
 */
function stateLabel(hass, stateObj, value) {
  const raw = value === undefined ? stateObj && stateObj.state : value;
  if (raw === undefined || raw === null || raw === "") return "";
  if (stateObj && typeof hass.formatEntityState === "function") {
    try {
      const out = hass.formatEntityState(stateObj, value);
      if (out) return out;
    } catch (err) {
      /* fall through to the raw key */
    }
  }
  return String(raw).replace(/_/g, " ").replace(/^./, (ch) => ch.toUpperCase());
}

/**
 * The entity-id suffixes for each length of the charge split.
 *
 * Written out rather than built from the period name, so the ids the card
 * looks for cannot move if the period keys are ever reworded - and so this
 * file and `const.py` can be diffed against each other by eye. Mirrors
 * `PERIOD_SUFFIX` there.
 */
const CHARGE_SUFFIX = {
  day: ["_charged_today", "_charged_from_grid_today"],
  week: ["_charged_this_week", "_charged_from_grid_this_week"],
  month: ["_charged_this_month", "_charged_from_grid_this_month"],
};
const DEFAULT_PERIOD = "month";

/**
 * How much of the charge came off the roof rather than off the meter.
 *
 * The sun is the *remainder*, not a third measurement, so the two halves add
 * up to the total that really went in. Two independent sensors would drift
 * apart within a day and the card would then be splitting something that is
 * not the whole.
 *
 * Both inputs are measured by the packs themselves and integrated by Home
 * Assistant — never derived from what this integration commanded. That
 * distinction is the whole point: a command is a plan, and the packs answer
 * 10–30 s later, so integrating our own orders would produce an
 * authoritative-looking number that is not what happened.
 *
 * One figure without the other is still shown, but it gets no split: knowing
 * only what came off the meter says nothing about the share, and "0 % from the
 * sun" is a far worse answer than no answer.
 */
function chargeSplit(total, grid) {
  if (total === null && grid === null) return null;
  if (total === null || grid === null) {
    return { total, grid, solar: null, share: null };
  }
  // two meters that never quite agree can put grid fractionally over the
  // total; the split has to remain a split, so it is capped rather than
  // allowed to render a negative sun
  const net = Math.min(Math.max(grid, 0), Math.max(total, 0));
  const solar = Math.max(total - net, 0);
  return {
    total,
    grid: net,
    solar,
    share: total > 0 ? (solar / total) * 100 : null,
  };
}

/**
 * Kilowatt-hours, at a precision that does not lie about small ones.
 *
 * One decimal renders a freshly-installed counter at 0.01 kWh as "0.0 kWh",
 * three times over, which reads as broken rather than as new - and new is
 * exactly what it will be for everyone the first time they switch this on.
 * Below a kilowatt-hour the second decimal is the whole number.
 */
const kwh = (value) => {
  if (value === null || value === undefined) return "—";
  return `${value.toFixed(Math.abs(value) < 1 ? 2 : 1)} kWh`;
};

const hhmm = (iso) => {
  const at = new Date(iso);
  if (isNaN(at.getTime())) return String(iso).slice(11, 16);
  return `${String(at.getHours()).padStart(2, "0")}:${String(
    at.getMinutes()
  ).padStart(2, "0")}`;
};

/** Comparing ISO strings as text only works while every one carries the same
 *  offset. A sensor publishing +02:00 alongside our own Z would sort wrong, so
 *  moments are compared as moments. */
const at = (iso) => new Date(iso).getTime();
const covers = (slot, moment) => at(slot.start) <= moment && moment < at(slot.end);

/**
 * A sibling entity: same integration, same device, known suffix.
 *
 * Asks the entity registry which device the anchor is on, rather than reading
 * a name off it. A slug is a snapshot of what the device was called when that
 * particular entity was created, so entities from before a rename keep the old
 * one while later ones get the new - one install, two prefixes, and half of it
 * unreachable by name. That cost four rounds of "not found" on an install
 * whose counters were working the whole time.
 *
 * The name-derived route stays as a fallback: older frontends expose no
 * registry, and an install that was never renamed resolves there fine. A
 * registry entry without a state is skipped, so a disabled entity is never
 * handed back as though it could be read.
 */
function resolveRelated(hass, anchor, anchorSuffix, suffix, domain = "sensor") {
  if (!hass || !anchor || !anchor.endsWith(anchorSuffix)) return undefined;
  // A plain string, not a template literal, and [0-9] rather than a backslash
  // escape: the backslash did not survive being written into a source file,
  // twice, and a template literal ate it silently rather than complaining.
  const tail = new RegExp(suffix + "(_[0-9]+)?$");

  const reg = hass.entities;
  const device = reg && reg[anchor] && reg[anchor].device_id;
  if (device) {
    const onDevice = Object.keys(reg)
      .filter(
        (id) =>
          id.startsWith(domain + ".") &&
          reg[id].device_id === device &&
          tail.test(id) &&
          hass.states[id]
      )
      .sort((a, b) => a.length - b.length)[0];
    if (onDevice) return onDevice;
  }

  const prefix = anchor.slice(anchor.indexOf(".") + 1, -anchorSuffix.length);
  const exact = `${domain}.${prefix}${suffix}`;
  if (hass.states[exact]) return exact;
  // Home Assistant appends _2 when the id it wants is already taken.
  const head = `${domain}.${prefix}`;
  return Object.keys(hass.states)
    .filter((id) => id.startsWith(head) && tail.test(id))
    .sort((a, b) => a.length - b.length)[0];
}

/** A moment's calendar day in the reader's own zone, as YYYY-MM-DD. */
const localDay = (moment) => {
  const pad = (n) => String(n).padStart(2, "0");
  return `${moment.getFullYear()}-${pad(moment.getMonth() + 1)}-${pad(
    moment.getDate()
  )}`;
};

const dayOf = (iso) => {
  const moment = new Date(iso);
  return isNaN(moment.getTime()) ? "" : localDay(moment);
};

/** The day `offset` days from now, same format. */
const dayKey = (offset, now = Date.now()) => {
  const moment = new Date(now);
  moment.setDate(moment.getDate() + offset);
  return localDay(moment);
};

/** Local midnight to local midnight, which is what a reader means by a day. */
function dayRange(day) {
  const [y, m, d] = String(day).split("-").map(Number);
  return {
    start: new Date(y, m - 1, d).toISOString(),
    end: new Date(y, m - 1, d + 1).toISOString(),
  };
}

/** Only the published slots falling on one calendar day. */
const slotsOnDay = (hours, day) =>
  (hours || []).filter((h) => h && dayOf(h.start) === day);

/** How long a slot lasts, defaulting to a quarter when it does not say. */
const slotSpan = (slot) => {
  const ms = at(slot.end) - at(slot.start);
  return Number.isFinite(ms) && ms > 0 ? ms : 900000;
};

/** Whether this feed has anything finer than an hour to zoom into. */
const hasQuarters = (slots) =>
  (slots || []).some((s) => s && slotSpan(s) < 3540000);

/**
 * Quarter-hourly slots folded into the hours they fall in.
 *
 * 96 bars across a phone is about two pixels each, which is a texture rather
 * than a chart - the owner could not read his own prices off it. So the day
 * opens as 24 hours and the quarters are one tap away. That is the order the
 * day is actually read in: the shape first, the exact quarter only when it
 * turns out to matter.
 *
 * The price is the duration-weighted mean, the same fold `to_hourly` does on
 * the integration side, so the card and the coordinator cannot end up
 * disagreeing about what an hour cost.
 *
 * The verdict is the one covering most of the hour, and a tie gets `normal`:
 * an hour split evenly between cheap and dear is not honestly either, and
 * refusing to call it is what sends the reader to the quarters. `buy` is the
 * deliberate exception - it survives if *any* quarter is bought on, because
 * the hour will see charging and hiding that is the one error worth avoiding
 * here. The label then says how many quarters, so the ring cannot over-promise.
 */
function foldToHours(slots) {
  const buckets = new Map();
  for (const slot of slots || []) {
    const start = at(slot.start);
    if (isNaN(start)) continue;
    const hour = new Date(start);
    hour.setMinutes(0, 0, 0);
    const key = hour.getTime();
    if (!buckets.has(key)) buckets.set(key, []);
    buckets.get(key).push(slot);
  }
  return [...buckets.keys()].sort((a, b) => a - b).map((key) => foldOne(buckets.get(key)));
}

/** One hour's worth of slots, as a single slot the chart can draw. */
function foldOne(group) {
  let weighted = 0;
  let total = 0;
  const held = {};
  for (const part of group) {
    const ms = slotSpan(part);
    const price = Number(part.price);
    if (!isNaN(price)) {
      weighted += price * ms;
      total += ms;
    }
    const role = PRICE_COLOUR[part.role] ? part.role : "normal";
    held[role] = (held[role] || 0) + ms;
  }
  // a strict majority of the hour, or no verdict at all
  const ranked = Object.entries(held).sort((a, b) => b[1] - a[1]);
  const role =
    ranked.length === 1 || (ranked.length > 1 && ranked[0][1] > ranked[1][1])
      ? ranked[0][0]
      : "normal";

  const starts = group.map((part) => at(part.start));
  const ends = group.map((part) => at(part.end)).filter((v) => !isNaN(v));
  const from = Math.min(...starts);
  const buyParts = group.filter((part) => part.buy === true).length;
  return {
    start: new Date(from).toISOString(),
    end: new Date(ends.length ? Math.max(...ends) : from + 3600000).toISOString(),
    price: total ? weighted / total : 0,
    role,
    mixed: Object.keys(held).length > 1,
    buy: buyParts > 0,
    buyParts,
    parts: group.length,
    bought: group.some((part) => part.bought === true),
    past: group.every((part) => part.past === true),
  };
}

/** How the chart is read: whole hours, or the quarters inside them. */
const ZOOM_HOUR = "hour";
const ZOOM_QUARTER = "quarter";
const ZOOM_LABEL = { hour: "per uur", quarter: "per kwartier" };

/**
 * Zoom is one continuous number, not two settings.
 *
 * `1` means the day fits the width; `4` means it is drawn four times as wide
 * and scrolls. Pinching multiplies it, so it behaves the way a pinch does
 * everywhere else - and the resolution then falls out of the arithmetic rather
 * than being a second thing to choose: once a quarter has enough pixels to be
 * told apart, quarters are what gets drawn.
 */
const ZOOM_FIT = 1;
const ZOOM_MAX = 8;
//: below this a quarter is a hairline, and four of them are a smudge rather
//: than four prices - which is the whole complaint this answers
const QUARTER_MIN_PX = 6;
//: what a button press is worth, in pinch terms
const ZOOM_STEP = 1.6;
//: How far the fingers travel, against how far the chart travels.
//:
//: Mapped straight across, spanning the whole range in one go would need the
//: fingers to move eight times as far apart - which no hand does, so the zoom
//: had to be pinched several times over. Squaring it means a comfortable
//: spread of about 2.8x covers the lot, in one movement, and the same pinch
//: back out returns to the fitted day.
const PINCH_GAIN = 2;

const clampScale = (value) =>
  Math.min(ZOOM_MAX, Math.max(ZOOM_FIT, Number(value) || ZOOM_FIT));

const scaleOf = (card) => clampScale(card._scale);

/**
 * What the current scale means for this day: which slots, and how wide.
 *
 * `width` is the strip's own width, so the same scale means the same thing on
 * a phone and on a wall tablet: "the day, twice over" rather than a pixel
 * count that shows half a day on one and a third on the other.
 */
function zoomLayout(card, slots, width) {
  const scale = scaleOf(card);
  const content = Math.max(1, width) * scale;
  const list = slots || [];
  // Two conditions, and the first is a choice rather than arithmetic. The day
  // opens as hours on every screen, even a wall tablet wide enough to fit 96
  // bars comfortably - so the chart reads the same way everywhere and the
  // quarters are something you go and ask for. The second is the arithmetic:
  // asked for or not, they are only drawn once they are wide enough to tell
  // apart, or zooming would hand back the smudge this replaced.
  if (
    scale > ZOOM_FIT &&
    hasQuarters(list) &&
    list.length &&
    content / list.length >= QUARTER_MIN_PX
  ) {
    return { slots: list, level: ZOOM_QUARTER, scale, barPx: content / list.length };
  }
  const folded = hasQuarters(list) ? foldToHours(list) : list;
  return {
    slots: folded,
    level: ZOOM_HOUR,
    scale,
    barPx: folded.length ? content / folded.length : 0,
  };
}

/**
 * Recorder statistics, in the shape the chart already draws.
 *
 * Deliberately **without a role**, and that is the thing not to get clever
 * about. Green here does not mean "a low price", it means "this is where the
 * coordinator buys" - a decision taken at the time, against the ranking
 * published at the time, and recorded nowhere. Re-colouring yesterday with
 * today's ranking would draw decisions that were never taken. Grey is honest,
 * and it is the same grey today's spent hours already get.
 *
 * `start` arrives as epoch milliseconds on current cores and as an ISO string
 * on older ones, and `end` is sometimes absent. Normalised here so nothing
 * downstream has to know which core it is talking to.
 */
function historySlots(rows) {
  return (rows || [])
    .filter((r) => r && r.mean !== null && r.mean !== undefined && r.start != null)
    .map((r) => {
      const start = new Date(r.start);
      const end =
        r.end != null ? new Date(r.end) : new Date(start.getTime() + 3600000);
      return {
        start: start.toISOString(),
        end: end.toISOString(),
        price: Number(r.mean),
        role: "past",
      };
    })
    .filter((h) => !isNaN(at(h.start)) && !isNaN(h.price))
    .sort((a, b) => at(a.start) - at(b.start));
}

/** "vandaag", "morgen", "gisteren", or the date spelled out. */
function dayLabel(day, now = Date.now()) {
  for (const [offset, word] of [[0, "vandaag"], [1, "morgen"], [-1, "gisteren"]]) {
    if (day === dayKey(offset, now)) return word;
  }
  const [y, m, d] = String(day).split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString("nl-NL", {
    weekday: "short",
    day: "numeric",
    month: "short",
  });
}

/**
 * Bar geometry. The baseline is zero and negative prices hang below it rather
 * than being clipped: on a dynamic tariff they are real, and they are exactly
 * the hours worth noticing.
 */
function priceBars(hours) {
  const prices = hours.map((h) => Number(h.price) || 0);
  const top = Math.max(0, ...prices);
  const bottom = Math.min(0, ...prices);
  const span = top - bottom || 1;
  const zero = ((0 - bottom) / span) * 100;
  const now = Date.now();
  return {
    zero,
    bars: hours.map((h) => {
      const price = Number(h.price) || 0;
      const size = (Math.abs(price) / span) * 100;
      const role = PRICE_COLOUR[h.role] ? h.role : "normal";
      // "past" is now a flag rather than a role, because an hour that has gone
      // keeps the verdict it was given at the time. It is drawn faded, not
      // grey: the shape of the day and the hours that were bought on are both
      // worth seeing, and only one of them survives being greyed out.
      const past = h.past === true || role === "past" || at(h.end) <= now;
      const bar = {
        role,
        past,
        buy: h.buy === true,
        bought: h.bought === true,
        // only set on a folded hour, and only read by the label
        mixed: h.mixed === true,
        buyParts: h.buyParts,
        parts: h.parts,
        start: h.start,
        price,
        bottom: zero + (price < 0 ? -size : 0),
        height: size,
        down: price < 0,
        current: covers(h, now),
      };
      bar.label = slotLabel(bar);
      return bar;
    }),
  };
}

/** Fill a plot and its axis from the plan's `hours`. */
function drawPrices(plot, axis, hours, picked, barPx) {
  const { zero, bars } = priceBars(hours);
  // Wide means "wider than the window", which is exactly when the strip has to
  // scroll and the bars stop sharing the width. At the fitted scale they share
  // it as before, and a quarter-hourly day that somehow reaches this unfolded
  // would be 96 hairlines - so the 2 px surface separator gives way once the
  // bars get that thin.
  const wide = Number(barPx) > 0;
  plot.classList.toggle("wide", wide);
  if (axis) axis.classList.toggle("wide", wide);
  if (wide) {
    const width = `${barPx.toFixed(2)}px`;
    plot.style.setProperty("--bw", width);
    if (axis) axis.style.setProperty("--bw", width);
  }
  plot.style.gap = !wide && hours.length > 48 ? "1px" : "2px";
  plot.innerHTML =
    `<div class="zero" style="bottom:${zero}%"></div>` +
    bars
      .map(
        (b, i) =>
          `<div class="slot${b.current ? " now" : ""}` +
          `${i === picked ? " picked" : ""}" data-i="${i}" title="${esc(b.label)}">` +
          `<div class="pbar ${b.down ? "down" : "up"}${b.past ? " past" : ""}` +
          `${b.buy ? " buy" : ""}" ` +
          `style="bottom:${b.bottom}%;height:${b.height}%;` +
          `background:${PRICE_COLOUR[b.role]}"></div></div>`
      )
      .join("");
  if (!axis) return;
  // A label roughly every 56 px, so zooming in reveals more of them instead of
  // spreading six across a strip four screens wide. That is what turns
  // scrolling through the day into something you can navigate by.
  const every = wide
    ? Math.max(1, Math.round(56 / barPx))
    : Math.max(1, Math.round(hours.length / 6));
  axis.innerHTML = hours
    .map((h, i) => `<span>${i % every === 0 ? hhmm(h.start) : ""}</span>`)
    .join("");
}

/**
 * Make the bars answer to a tap, not only to a hover.
 *
 * The `title` attribute is a desktop-only affordance: a phone has no hover, so
 * on a phone the chart could be looked at but not read - and a phone is where
 * it is mostly looked at. Tapping a bar moves the readout above the chart to
 * that slot, tapping it again goes back to now.
 *
 * Shared by both cards deliberately. The prices card had the CSS for a picked
 * bar, the `cursor: pointer`, and even printed "tik nogmaals voor nu" to the
 * reader - with nothing listening for the tap. Wiring it in one place is what
 * stops the two drifting apart again.
 */
function wirePlot(card) {
  const plot = card.querySelector("#plot");
  if (!plot) return;
  plot.addEventListener("click", (event) => {
    const slot = event.target.closest(".slot");
    if (!slot) return;
    const index = Number(slot.dataset.i);
    card._picked = card._picked === index ? null : index;
    card._update();
  });
}

/**
 * Move the chart a day at a time, and back to today on the label.
 *
 * Shared, because both charts need it and the last time one card got the
 * wiring and the other did not, the second was decorative for a fortnight
 * before anyone noticed - it had every affordance except the listener.
 */
function wireNav(card) {
  const step = (delta) => {
    const [y, m, d] = (card._day || dayKey(0)).split("-").map(Number);
    card._day = localDay(new Date(y, m - 1, d + delta));
    // a tapped bar belongs to the day it was tapped on
    card._picked = null;
    card._update();
  };
  const on = (id, fn) => {
    const el = card.querySelector(id);
    if (el) el.addEventListener("click", fn);
  };
  on("#pprev", () => step(-1));
  on("#pnext", () => step(1));
  on("#pday", () => {
    card._day = dayKey(0);
    card._picked = null;
    card._update();
  });
}

/**
 * Set the zoom, keeping whatever the reader was looking at under their fingers.
 *
 * `anchor` is where on the whole strip the zoom is centred, 0..1. Without it a
 * pinch walks the day sideways: the content grows from the left edge, so the
 * slot between your fingers slides away from them while you are still holding
 * it. The new scroll position is worked out from the *new* content width, so
 * it has to be applied after the redraw rather than before.
 */
function setScale(card, value, anchor) {
  const next = clampScale(value);
  if (next === scaleOf(card)) return;
  card._scale = next;
  card._anchor = typeof anchor === "number" ? anchor : null;
  if (rewidth(card)) return;
  card._update();
}

/**
 * Re-width the bars in place, without rebuilding them.
 *
 * A pinch fires every few milliseconds. A full update rebuilds ninety-six
 * elements and re-reads every entity behind the card, and doing that per event
 * is what made the zoom move in steps rather than follow the fingers. Within
 * one resolution none of that work changes anything: they are the same bars at
 * a different width, and a width is a CSS variable.
 *
 * Returns false when the resolution itself has to change - crossing between
 * hours and quarters really is a different set of bars, and that one needs the
 * real update.
 *
 * The axis thins its labels by bar width, so those go slightly stale during
 * the gesture; `settle` puts them right once the fingers lift, which is soon
 * enough for something nobody can read mid-pinch anyway.
 */
function rewidth(card) {
  const strip = card.querySelector("#pscroll");
  const plot = card.querySelector("#plot");
  const published = card._published;
  if (!strip || !plot || !published || !published.length) return false;
  const view = zoomLayout(card, published, strip.clientWidth);
  if (view.level !== card._level) return false;

  const axis = card.querySelector("#paxis");
  const wide = view.scale > ZOOM_FIT;
  plot.classList.toggle("wide", wide);
  if (axis) axis.classList.toggle("wide", wide);
  if (wide) {
    const width = `${view.barPx.toFixed(2)}px`;
    plot.style.setProperty("--bw", width);
    if (axis) axis.style.setProperty("--bw", width);
  }
  restoreView(card);
  card._stale = true;
  return true;
}

/** Put back what `rewidth` let go stale, once the gesture is over. */
function settle(card) {
  if (!card._stale) return;
  card._stale = false;
  card._update();
}

/**
 * Pinch to zoom, and drag to move through the day.
 *
 * Dragging is the browser's - `touch-action: pan-x` on the strip leaves
 * one-finger horizontal scrolling exactly as native as it is anywhere else in
 * Home Assistant, which also means it keeps its momentum and its rubber-band.
 * Only the two-finger case is taken, and only while two fingers are down, so a
 * drag is never stolen from the scroller.
 *
 * `preventDefault` on those two fingers is what stops the pinch reaching the
 * page and zooming the whole dashboard instead of the chart - which is the
 * behaviour that makes a chart feel like a picture of a chart.
 */
function wirePinch(card) {
  const strip = card.querySelector("#pscroll");
  if (!strip || typeof strip.addEventListener !== "function") return;

  const gap = (touches) =>
    Math.hypot(
      touches[0].clientX - touches[1].clientX,
      touches[0].clientY - touches[1].clientY
    );

  /** Where between the two fingers sits on the whole strip, 0..1. */
  const between = (touches) => {
    const box = strip.getBoundingClientRect ? strip.getBoundingClientRect() : { left: 0 };
    const middle = (touches[0].clientX + touches[1].clientX) / 2 - box.left;
    const total = strip.scrollWidth || strip.clientWidth || 1;
    return Math.min(1, Math.max(0, (strip.scrollLeft + middle) / total));
  };

  let from = 0;
  let was = ZOOM_FIT;
  let anchor = 0.5;

  strip.addEventListener(
    "touchstart",
    (event) => {
      if (!event.touches || event.touches.length !== 2) return;
      from = gap(event.touches);
      was = scaleOf(card);
      anchor = between(event.touches);
      if (event.preventDefault) event.preventDefault();
    },
    { passive: false }
  );

  strip.addEventListener(
    "touchmove",
    (event) => {
      if (!from || !event.touches || event.touches.length !== 2) return;
      if (event.preventDefault) event.preventDefault();
      const now = gap(event.touches);
      if (now > 0) setScale(card, was * Math.pow(now / from, PINCH_GAIN), anchor);
    },
    { passive: false }
  );

  const release = () => {
    from = 0;
    settle(card);
  };
  strip.addEventListener("touchend", release);
  strip.addEventListener("touchcancel", release);

  // A trackpad pinch arrives as ctrl+wheel, which is how every browser reports
  // it. Same gesture, same result, so a desktop reader is not left with only
  // the buttons.
  strip.addEventListener(
    "wheel",
    (event) => {
      if (!event.ctrlKey) return;
      if (event.preventDefault) event.preventDefault();
      const box = strip.getBoundingClientRect
        ? strip.getBoundingClientRect()
        : { left: 0 };
      const total = strip.scrollWidth || strip.clientWidth || 1;
      const where = Math.min(
        1,
        Math.max(0, (strip.scrollLeft + (event.clientX - box.left)) / total)
      );
      setScale(card, scaleOf(card) * Math.exp(-event.deltaY / 200), where);
      // A wheel has no "lifted off" to listen for, so wait for it to go quiet.
      if (card._quiet) clearTimeout(card._quiet);
      card._quiet = setTimeout(() => {
        card._quiet = null;
        settle(card);
      }, 160);
    },
    { passive: false }
  );
}

/**
 * The buttons, for anyone not pinching: a mouse, a keyboard, one hand full.
 *
 * They step the same continuous scale the pinch does, so the two cannot end up
 * meaning different things.
 */
function wireZoom(card) {
  const on = (id, fn) => {
    const el = card.querySelector(id);
    if (el) el.addEventListener("click", fn);
  };
  // centred on the middle of what is on screen, which is where a reader
  // pressing a button is looking
  const middle = () => {
    const strip = card.querySelector("#pscroll");
    if (!strip || !strip.scrollWidth) return 0.5;
    return (strip.scrollLeft + strip.clientWidth / 2) / strip.scrollWidth;
  };
  const step = (by) => () => {
    setScale(card, scaleOf(card) * by, middle());
    // one press is the whole gesture, so there is nothing to wait for
    settle(card);
  };
  on("#pin", step(ZOOM_STEP));
  on("#pout", step(1 / ZOOM_STEP));
}

/**
 * Offer the zoom only where there is something finer than an hour to see, and
 * say which of the two you are looking at.
 */
function renderZoom(card, slots, level) {
  const group = card.querySelector("#pzoom");
  if (!group) return;
  const quarters = hasQuarters(slots);
  group.style.display = quarters ? "" : "none";
  if (!quarters) return;
  const label = card.querySelector("#plevel");
  if (label) label.textContent = ZOOM_LABEL[level] || ZOOM_LABEL[ZOOM_HOUR];
  const scale = scaleOf(card);
  const off = (id, done) => {
    const button = card.querySelector(id);
    if (button) button.classList.toggle("off", done);
  };
  off("#pin", scale >= ZOOM_MAX);
  off("#pout", scale <= ZOOM_FIT);
}

/**
 * Put the strip back where the reader was, after the redraw changed its width.
 *
 * Two cases. A pinch or a button press carries an anchor - the point it was
 * centred on - and that point has to land back under the fingers. A level
 * change with no anchor falls back to the current slot, because zooming into
 * 96 bars and arriving at midnight is technically a zoom and practically a
 * loss.
 */
function restoreView(card) {
  const strip = card.querySelector("#pscroll");
  const plot = card.querySelector("#plot");
  if (!strip || !plot) return;
  const total = strip.scrollWidth || 0;
  const window_ = strip.clientWidth || 0;
  if (typeof card._anchor === "number" && total) {
    strip.scrollLeft = Math.max(0, Math.min(total - window_, card._anchor * total - window_ / 2));
    card._anchor = null;
    card._recentre = false;
    return;
  }
  if (!card._recentre) return;
  card._recentre = false;
  if (typeof plot.querySelector !== "function" || !window_) return;
  const here = plot.querySelector(".slot.now") || plot.querySelector(".slot.picked");
  if (!here) return;
  strip.scrollLeft = Math.max(0, here.offsetLeft - window_ / 2 + here.offsetWidth / 2);
}

/** Which day is on show, and whether there is a later one to go to. */
function renderNav(card, hours) {
  const label = card.querySelector("#pday");
  if (!label) return;
  const day = card._day || (card._day = dayKey(0));
  label.textContent = dayLabel(day);
  const next = card.querySelector("#pnext");
  if (!next) return;
  // forward only as far as the supplier has published; back is unbounded,
  // because that is a question for the recorder rather than for the feed
  const published = (hours || []).map((h) => dayOf(h.start)).sort();
  const last = published[published.length - 1] || dayKey(0);
  next.classList.toggle("off", day >= last);
}

/**
 * The slots to draw: published if the day is covered, else the recorder.
 *
 * Forward is free - the plan sensor already carries every slot the supplier
 * has released, today and usually tomorrow. Backward has to be asked for, and
 * `sensor.…_current_price` is the one to ask about: it carries a state class,
 * so Home Assistant keeps long-term statistics of it, and those survive the
 * recorder's purge. Raw history would only reach back ten days.
 */
function chartSlots(card, hours) {
  const day = card._day || (card._day = dayKey(0));
  const published = slotsOnDay(hours, day);
  if (published.length) return published;
  const cached = (card._history || {})[day];
  if (cached) return cached;
  fetchDay(card, day);
  return [];
}

/** Ask the recorder for one day of hourly means, once. */
async function fetchDay(card, day) {
  card._history = card._history || {};
  card._fetching = card._fetching || {};
  if (card._fetching[day] || card._history[day]) return;

  const hass = card._hass;
  const entity = resolveRelated(
    hass,
    card._config && card._config.prices,
    "_plan",
    "_current_price"
  );
  if (!hass || !entity || typeof hass.callWS !== "function") {
    // nothing to ask, or nobody to ask: remember that, so a reader flicking
    // through days does not fire a request per tick for the rest of the day
    card._history[day] = [];
    return;
  }

  card._fetching[day] = true;
  const window = dayRange(day);
  try {
    const answer = await hass.callWS({
      type: "recorder/statistics_during_period",
      start_time: window.start,
      end_time: window.end,
      statistic_ids: [entity],
      // hourly on purpose: a quarter-hourly feed is 96 bars a day, which is
      // unreadable at this width and tells you nothing a mean does not
      period: "hour",
      types: ["mean"],
    });
    card._history[day] = historySlots(answer && answer[entity]);
  } catch (err) {
    card._history[day] = [];
  }
  delete card._fetching[day];
  card._update();
}

/** The plain average of a day, which is the number a past day is about. */
function dayAverage(slots) {
  const values = (slots || []).map((h) => Number(h.price)).filter((v) => !isNaN(v));
  if (!values.length) return null;
  return values.reduce((a, b) => a + b, 0) / values.length;
}

/**
 * Which slot the readout is about: the one tapped, else the one happening now.
 *
 * Kept apart from the drawing so it can be tested, and so both cards answer the
 * question the same way.
 */
function pickedSlot(hours, index) {
  const priced = hours.map((h) => ({ ...h, value: Number(h.price) || 0 }));
  if (Number.isInteger(index) && priced[index]) {
    return { slot: priced[index], live: false };
  }
  const now = Date.now();
  return { slot: priced.find((h) => covers(h, now)), live: true };
}


/** The numbers worth reading out loud: now, the extremes, and when they fall. */
function priceSummary(hours) {
  if (!hours.length) return null;
  const now = Date.now();
  const priced = hours.map((h) => ({ ...h, value: Number(h.price) || 0 }));
  const low = priced.reduce((a, b) => (b.value < a.value ? b : a));
  const high = priced.reduce((a, b) => (b.value > a.value ? b : a));
  const current = priced.find((h) => covers(h, now));
  return { current, low, high };
}

class BatteryManagementCard extends HTMLElement {
  setConfig(config) {
    if (!config) throw new Error("Invalid configuration");
    this._config = config;
    this._built = false;
    // Which length of the charge split to show. The month by default - a day
    // says little on its own and the lifetime total stops moving in any useful
    // way after a few months. `charge_period` sets what it opens on; tapping
    // changes it for the session, and deliberately does not write itself back
    // into the config, because a card cannot edit its own YAML and pretending
    // otherwise would lose the choice on the next reload without saying why.
    this._period = CHARGE_SUFFIX[config.charge_period]
      ? config.charge_period
      : DEFAULT_PERIOD;
    // Fitted to the width unless the config asks to open on the quarters. Like
    // `charge_period`, pinching changes it for the session only - a card
    // cannot write its own YAML.
    this._scale = config.price_zoom === ZOOM_QUARTER ? 2.5 : ZOOM_FIT;
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._built) this._build();
    this._update();
  }

  /**
   * The hourly prices, coloured by the decision each hour belongs to.
   *
   * Green is not "a low number" - it is the hours this will actually buy on,
   * and red the hours it is keeping the charge for. The integration works that
   * out (a card picking its own threshold would draw a different plan than the
   * one being executed), so this only has to render what it is told.
   *
   * The two hues clear a colourblind-separation check on both a light and a
   * dark card (CVD dE 9.7), but they still never carry the meaning alone: every
   * bar names its role in its tooltip and the legend spells all three out.
   */
  _renderPrices() {
    const wrap = this.querySelector("#prices");
    if (!wrap) return;
    const hours = this._attrs(this._config.prices).hours;
    if (!Array.isArray(hours) || !hours.length) {
      wrap.style.display = "none";
      return;
    }
    wrap.style.display = "block";
    renderNav(this, hours);
    const published = chartSlots(this, hours);
    // kept so a pinch can re-lay them out without asking the card for them
    // again - see `rewidth`
    this._published = published;
    const view = zoomLayout(
      this,
      published,
      (this.querySelector("#pscroll") || {}).clientWidth
    );
    // the indices belong to a resolution, so a tapped bar cannot survive a
    // change of one: bar 40 is 10:00 at quarters and does not exist at hours
    if (this._level && this._level !== view.level) this._picked = null;
    this._level = view.level;
    renderZoom(this, published, view.level);
    const slots = view.slots;
    drawPrices(
      this.querySelector("#plot"),
      this.querySelector("#paxis"),
      slots,
      this._picked,
      view.scale > ZOOM_FIT ? view.barPx : 0
    );
    restoreView(this);
    const { slot, live } = pickedSlot(slots, this._picked);
    const average = dayAverage(slots);
    this.querySelector("#pnow").textContent = slot
      ? `${live ? "nu" : hhmm(slot.start)} ${slot.value.toFixed(3)} €/kWh`
      : average !== null
      ? `gemiddeld ${average.toFixed(3)} €/kWh`
      : slots.length
      ? ""
      : "geen gegevens";
  }

  /**
   * What you get when the card is picked out of Home Assistant's card list.
   *
   * Without this it arrives empty and every entity has to be typed by hand,
   * which is not what "add a card" means anywhere else in Home Assistant.
   * Everything is derived from one anchor - the Setpoint sensor - so a renamed
   * device still resolves, and nothing is written into the config unless the
   * entity actually exists.
   */
  static getStubConfig(hass, entities) {
    const all = knownEntities(hass, entities);
    const config = { type: "custom:battery-management-card" };

    const setpoint = all.find(
      (id) => id.startsWith("sensor.") && id.endsWith("_setpoint")
    );
    if (!setpoint) return config;
    const prefix = setpoint.slice(7, -"_setpoint".length);
    const has = (id) => (all.includes(id) ? id : undefined);
    const put = (key, id) => {
      if (id) config[key] = id;
    };

    put("setpoint", setpoint);
    put("status", has(`sensor.${prefix}_status`));
    put("enable", has(`switch.${prefix}_coordinator_enabled`));
    put("fast_charge", has(`switch.${prefix}_fast_charge_emergency`));
    put("grid_power", has(`sensor.${prefix}_grid_power_as_read`));
    // the plan carries the whole price series, which is what the chart draws
    put("prices", has(`sensor.${prefix}_plan`));
    put("mode", has(`select.${prefix}_mode`));
    put("policy", has(`sensor.${prefix}_active_policy`));

    // The charge split, counted by the integration itself from the packs' own
    // charging power. Only present once a pack has that sensor configured, and
    // `has` already refuses to write an entity that does not exist - so a site
    // that never picked one simply gets a card without the split.
    // The month in progress, not the lifetime totals. "How much have these
    // packs ever charged" is a number that stops moving in any useful way
    // after a few months; "what did they do this month" is the one somebody
    // reads a battery card for. The lifetime pair is still published and is
    // what the Energy dashboard should be pointed at.
    put("charged_total", has(`sensor.${prefix}_charged_this_month`));
    put("charged_grid", has(`sensor.${prefix}_charged_from_grid_this_month`));

    // one row per pack, found by its target sensor - the state of charge comes
    // out of that sensor's own attributes, so no Anker entity has to be guessed
    const units = all
      .filter((id) => id.startsWith(`sensor.${prefix}_`) && id.endsWith("_target"))
      .sort()
      .map((target) => {
        const slug = target.slice(`sensor.${prefix}_`.length, -"_target".length);
        const name = slug.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
        const row = { name, target };
        const online = has(`binary_sensor.${prefix}_${slug}_online`);
        if (online) row.status = online;
        return row;
      });
    if (units.length) config.units = units;
    return config;
  }

  getCardSize() {
    const c = this._config;
    return (
      4 +
      (c?.units?.length || 0) +
      (c?.prices ? 3 : 0) +
      (c?.charged_total || c?.charged_grid ? 1 : 0)
    );
  }

  _s(id) {
    const st = this._hass && id ? this._hass.states[id] : undefined;
    return st ? st.state : undefined;
  }

  _num(id) {
    const v = parseFloat(this._s(id));
    return isNaN(v) ? null : v;
  }

  _attrs(id) {
    const st = this._hass && id ? this._hass.states[id] : undefined;
    return (st && st.attributes) || {};
  }

  _svc(domain, service, data) {
    this._hass.callService(domain, service, data);
  }

  /**
   * An entity this card needs: named in the config, or found next to the
   * setpoint sensor it was given.
   *
   * `getStubConfig` fills these in, but only for a card being *added*. A card
   * already on a dashboard keeps the config it was created with, so every
   * release introducing an entity would otherwise mean hand-editing YAML on
   * every dashboard that already has one - the thing this integration exists
   * to avoid, being installed at several sites and maintained from one place.
   */
  _entity(key, suffix, domain = "sensor") {
    const c = this._config;
    if (c[key]) return c[key];
    return resolveRelated(this._hass, c.setpoint, "_setpoint", suffix, domain);
  }


  _build() {
    const c = this._config;
    this.innerHTML = `
      <ha-card header="${esc(c.title || "Battery Management")}">
        <style>${scopeCss(`
          .sbc { padding: 8px 16px 16px; }
          .row { display:flex; align-items:center; justify-content:space-between; padding:8px 0; }
          .row.top { border-bottom:1px solid var(--divider-color); }
          .status { font-weight:600; }
          .muted { color: var(--secondary-text-color); }
          .btns { display:flex; gap:8px; margin:12px 0 4px; }
          .btn { flex:1; text-align:center; padding:10px; border-radius:10px; cursor:pointer;
                 background: var(--secondary-background-color); color: var(--primary-text-color);
                 border:1px solid var(--divider-color); user-select:none; }
          .btn.on { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); }
          .btn.warn { background: var(--warning-color, #ff9800); color:#fff; border-color: transparent; }
          .unit { padding:10px 0; border-top:1px solid var(--divider-color); }
          .uhead { display:flex; justify-content:space-between; align-items:baseline; }
          .uname { font-weight:600; }
          .bar { height:10px; border-radius:6px; background: var(--divider-color); overflow:hidden; margin:6px 0 4px; }
          .fill { height:100%; width:0%; background: var(--success-color, #4caf50); transition:width .4s; }
          .sel { font: inherit; max-width:62%; padding:6px 8px; border-radius:8px;
                 background: var(--secondary-background-color); color: var(--primary-text-color);
                 border:1px solid var(--divider-color); }
          .charge { padding:10px 0; border-top:1px solid var(--divider-color); }
          .bar.split { display:flex; }
          .bar.split .fill.sun { background: var(--success-color, #4caf50); }
          .bar.split .fill.net { background: var(--info-color, #039be5); }
          /* the swatches repeat the bar's colours, but the words carry the
             meaning on their own - nobody should have to match a hue */
          .cnote { font-size:.82em; margin-top:4px; }
          .pergroup { display:flex; gap:6px; margin:6px 0 8px; }
          .pergroup .pill { font-size:.78em; padding:2px 10px; border-radius:10px;
                            cursor:pointer; touch-action:manipulation;
                            color: var(--secondary-text-color);
                            border:1px solid var(--divider-color); }
          .pergroup .pill.on { background: var(--primary-color);
                               border-color: var(--primary-color);
                               color: var(--text-primary-color, #fff); }
          .cleg i { display:inline-block; width:9px; height:9px; border-radius:3px;
                    margin-right:5px; vertical-align:middle; font-style:normal; }
          .prices { margin-top:12px; padding:10px 10px 6px; border-radius:10px;
                    background: var(--secondary-background-color); }
${PRICE_CSS}
          .plan { margin-top:12px; padding:10px; border-radius:10px; background: var(--secondary-background-color); font-size:.92em; }
        `, ".sbc")}</style>
        <div class="sbc">
          <div class="row top">
            <span>Status</span><span class="status" id="status">—</span>
          </div>
          <div class="row">
            <span class="muted">Setpoint / net</span><span id="power" class="muted">—</span>
          </div>
          <div class="row" id="moderow" style="display:none">
            <span>Modus</span>
            <select class="sel" id="mode"></select>
          </div>
          <div class="row" id="policyrow" style="display:none">
            <span class="muted">Actief beleid</span><span class="muted" id="policy">—</span>
          </div>
          <div class="btns">
            <div class="btn" id="enable">Coördinator</div>
            <div class="btn warn" id="fast">Snelladen</div>
          </div>
          <div id="units"></div>
          <div class="charge" id="charge" style="display:none">
            <div class="uhead"><span>Geladen</span><span class="muted" id="ctotal">—</span></div>
            <div class="pergroup" id="cper">
              <span class="pill" data-period="day">Dag</span>
              <span class="pill" data-period="week">Week</span>
              <span class="pill" data-period="month">Maand</span>
            </div>
            <div class="bar split" id="cbar"><div class="fill sun" id="csun"></div><div class="fill net" id="cnet"></div></div>
            <div class="muted cnote" id="cnote" style="display:none"></div>
            <div class="uhead muted cleg">
              <span><i style="background:var(--success-color,#4caf50)"></i><span id="csunt">—</span></span>
              <span><span id="cnett">—</span><i style="background:var(--info-color,#039be5);margin:0 0 0 5px"></i></span>
            </div>
          </div>
          <div class="prices" id="prices" style="display:none">
            <div class="phead"><span>Prijs per uur</span><span id="pnow" class="muted"></span></div>
            <div class="pscroll" id="pscroll">
              <div class="plot" id="plot"></div>
              <div class="paxis" id="paxis"></div>
            </div>
${PRICE_NAV}
${PRICE_LEGEND}
          <div class="plan" id="plan" style="display:none"></div>
        </div>
      </ha-card>`;

    this.querySelector("#enable").addEventListener("click", () => {
      if (!c.enable) return;
      this._svc("switch", "toggle", { entity_id: c.enable });
    });
    wirePlot(this);
    wireNav(this);
    wireZoom(this);
    wirePinch(this);
    // Delegated to the group rather than bound per pill, so the handler
    // survives `_update` rewriting the pills' classes - and so adding a period
    // later is a markup change and nothing else.
    this.querySelector("#cper").addEventListener("click", (event) => {
      const pill = event.target.closest(".pill");
      if (!pill) return;
      this._period = pill.dataset.period;
      this._renderCharge();
    });
    // Changing the mode is the one control here that is not a toggle, so it is
    // a plain <select>: it is what every phone already knows how to open.
    this.querySelector("#mode").addEventListener("change", (event) => {
      const option = event.target.value;
      const entity = this._entity("mode", "_mode", "select");
      if (!entity || !option) return;
      this._svc("select", "select_option", { entity_id: entity, option });
    });
    this.querySelector("#fast").addEventListener("click", () => {
      if (!c.fast_charge) return;
      const on = this._s(c.fast_charge) === "on";
      if (on) {
        this._svc("switch", "turn_off", { entity_id: c.fast_charge });
      } else if (
        confirm(
          "Snelladen starten? Beide batterijen stoppen met ontladen en laden zo snel mogelijk vol op — ook vanaf het net indien nodig. Bij vol schakelt hij automatisch terug."
        )
      ) {
        this._svc("switch", "turn_on", { entity_id: c.fast_charge });
      }
    });

    // unit rows
    const uwrap = this.querySelector("#units");
    (c.units || []).forEach((u, i) => {
      const el = document.createElement("div");
      el.className = "unit";
      el.innerHTML = `
        <div class="uhead"><span class="uname">${esc(u.name || "Unit " + (i + 1))}<span class="muted" id="uph${i}"></span></span>
          <span class="muted" id="ust${i}">—</span></div>
        <div class="bar"><div class="fill" id="ufill${i}"></div></div>
        <div class="uhead muted"><span id="usoc${i}">—</span><span id="utar${i}">—</span></div>`;
      uwrap.appendChild(el);
    });
    this._built = true;
  }

  /**
   * The mode, as a control rather than a readout.
   *
   * The options are rebuilt only when the option list itself changes. `_update`
   * runs on every state change in the entire house - dozens per minute - and
   * replacing the innerHTML of an open dropdown closes it under the reader's
   * finger. That would make the mode readable but not actually changeable on a
   * phone, which is exactly where it gets changed.
   *
   * The list comes from the entity, never from a constant here: Dynamic only
   * exists once a price source is configured, so a hard-coded list would offer
   * a mode half the installs cannot take.
   */
  _renderMode() {
    const row = this.querySelector("#moderow");
    const sel = this.querySelector("#mode");
    const st = this._hass.states[this._entity("mode", "_mode", "select")];
    if (!st) {
      row.style.display = "none";
      return;
    }
    row.style.display = "flex";
    const options = Array.isArray(st.attributes.options) ? st.attributes.options : [];
    // stringified rather than joined: no separator to be wrong about
    const key = JSON.stringify(options);
    if (key !== this._modeOptions) {
      this._modeOptions = key;
      sel.innerHTML = options
        .map(
          (o) =>
            `<option value="${esc(o)}">${esc(stateLabel(this._hass, st, o))}</option>`
        )
        .join("");
    }
    if (sel.value !== st.state) sel.value = st.state;
  }

  /**
   * What is actually there, when what we looked for is not.
   *
   * The site's own diagnostics said the counters were working - 0.052 kWh
   * counted - while the card reported them missing, so the fault was in
   * guessing the entity id. Two rounds went by narrowing that down by
   * hypothesis. Listing the neighbours turns the next round into a reading:
   * either the real id is in the list and the matching is wrong, or nothing
   * is and the entity does not live under this prefix at all.
   */
  _nearby(word) {
    const c = this._config;
    if (!c.setpoint || !this._hass) return "";
    const head = "sensor." + c.setpoint.slice("sensor.".length, -"_setpoint".length);
    const near = Object.keys(this._hass.states)
      .filter((id) => id.startsWith(head) && id.includes(word))
      .sort();
    return near.length
      ? "Wel gevonden: " + near.slice(0, 4).join(", ") +
        (near.length > 4 ? " (+" + (near.length - 4) + ")" : "") + "."
      : "Er staat niets met '" + word + "' onder deze prefix.";
  }

  /**
   * Which rule is currently holding the packs where they are.
   *
   * The mode above says what is *allowed*; this says what is actually binding
   * right now, and the two are often different - "Volg de meter" with a flat
   * setpoint reads as a broken card until this line says "Accu's leeg". That
   * is the whole reason the sensor exists, so it belongs next to the graph it
   * explains rather than three screens away in the entity list.
   */
  _renderPolicy() {
    const row = this.querySelector("#policyrow");
    const st = this._hass.states[this._entity("policy", "_active_policy")];
    if (!st) {
      row.style.display = "none";
      return;
    }
    row.style.display = "flex";
    this.querySelector("#policy").textContent = stateLabel(this._hass, st);
  }

  /**
   * How much went into the packs this month, and how much of it was bought.
   *
   * The *monthly* pair, which starts again on the 1st. The lifetime totals are
   * still published under `_charged` / `_charged_from_grid` and are the ones
   * to point the Energy dashboard at; a card is read for "how are we doing",
   * and an all-time figure stops answering that after a few months.
   *
   * Both numbers are counted by the integration from the packs' own charging
   * power - `sensor.…_charged_this_month` and `…_charged_from_grid_this_month`.
   * Deliberately
   * *not* derived from its own commands: those are the plan, and the packs
   * answer 10-30 s later, so integrating them would put an authoritative-
   * looking number on the dashboard that is not what happened.
   */
  _renderCharge() {
    const wrap = this.querySelector("#charge");
    const note = this.querySelector("#cnote");
    const bar = this.querySelector("#cbar");
    const period = CHARGE_SUFFIX[this._period] ? this._period : DEFAULT_PERIOD;
    const [totalSuffix, gridSuffix] = CHARGE_SUFFIX[period];
    // `charged_total` / `charged_grid` pin the **month** pair only. They are
    // what `getStubConfig` writes and what older configs carry, so honouring
    // them for every period would show the month under all three labels.
    const explicit = period === DEFAULT_PERIOD;
    const total = this._entity(explicit ? "charged_total" : null, totalSuffix);
    const grid = this._entity(explicit ? "charged_grid" : null, gridSuffix);
    const split = chargeSplit(this._num(total), this._num(grid));

    for (const pill of this.querySelectorAll("#cper .pill")) {
      pill.classList.toggle("on", pill.dataset.period === period);
    }

    if (!split) {
      // Says why, rather than vanishing. A block that hides itself when it
      // cannot find its entities looks exactly like a card that is broken,
      // and the reader has no way to tell which - three rounds of "I still
      // do not see it" went by before this was written. Naming the id it
      // looked for turns the next question into a one-line answer.
      // Only where there is something to explain. Without a setpoint the card
      // does not know which integration it belongs to, so it has no id to
      // name and no business nagging about one.
      if (!this._config.setpoint) {
        wrap.style.display = "none";
        return;
      }
      wrap.style.display = "block";
      bar.style.display = "none";
      note.style.display = "block";
      // Two different faults, and they need two different answers. Found but
      // unreadable means the counter exists and has nothing to say yet, which
      // is what an unconfigured charge-power sensor looks like. Not found at
      // all means the card is looking in the wrong place, which is a bug here
      // rather than a setting there.
      note.textContent = total
        ? "Nog niets geteld: " + total + " heeft nog geen waarde. Vul per " +
          "accu de laadvermogen-sensor in bij de integratie."
        : "Laadtelling niet gevonden - gezocht naar sensor." +
          this._config.setpoint.slice("sensor.".length, -"_setpoint".length) +
          "_charged_this_month. " + this._nearby("charg");
      this.querySelector("#ctotal").textContent = "";
      this.querySelector("#csunt").textContent = "";
      this.querySelector("#cnett").textContent = "";
      return;
    }
    wrap.style.display = "block";
    bar.style.display = "flex";
    note.style.display = "none";
    this.querySelector("#ctotal").textContent = kwh(split.total);
    const sun = this.querySelector("#csun");
    const net = this.querySelector("#cnet");
    // no split without both halves; a half-drawn bar would read as a real
    // proportion, and it would be the wrong one
    const share = split.share === null ? 0 : split.share;
    sun.style.width = share + "%";
    net.style.width = (split.share === null ? 0 : 100 - share) + "%";
    this.querySelector("#csunt").textContent =
      split.solar === null ? "" : `zon ${kwh(split.solar)}`;
    this.querySelector("#cnett").textContent =
      split.grid === null ? "" : `net ${kwh(split.grid)}`;
  }

  _update() {
    if (!this._hass || !this._built) return;
    const c = this._config;

    this._renderMode();
    this._renderPolicy();
    this._renderCharge();

    const status = this._s(c.status) || "—";
    this.querySelector("#status").textContent = status;
    this.querySelector("#status").style.color = FILL[status] || "var(--primary-text-color)";

    const sp = this._num(c.setpoint);
    const grid = this._num(c.grid_power);
    const parts = [];
    if (sp !== null) parts.push((sp >= 0 ? "ontladen " : "laden ") + Math.abs(sp) + " W");
    if (grid !== null) parts.push("net " + grid + " W");
    this.querySelector("#power").textContent = parts.join(" · ") || "—";

    const enBtn = this.querySelector("#enable");
    const enOn = this._s(c.enable) === "on";
    enBtn.textContent = "Coördinator: " + (enOn ? "aan" : "uit");
    enBtn.classList.toggle("on", enOn);

    const fBtn = this.querySelector("#fast");
    const fOn = this._s(c.fast_charge) === "on";
    fBtn.textContent = fOn ? "Snelladen: bezig (stop)" : "Snelladen starten";

    (c.units || []).forEach((u, i) => {
      // the pack's own SoC sensor if one was named, otherwise the value our
      // target sensor already publishes alongside what it commanded
      const attr = this._attrs(u.target).soc;
      const soc = u.soc ? this._num(u.soc) : attr === undefined ? null : Number(attr);
      const tar = this._num(u.target);
      const ust = this._s(u.status);
      this.querySelector(`#usoc${i}`).textContent = soc !== null ? soc + "%" : "—";
      this.querySelector(`#utar${i}`).textContent = tar !== null ? "doel " + tar + " W" : "";
      this.querySelector(`#ust${i}`).textContent = ust || "";
      // which leg of the supply this pack is on, once it is known. Blank rather
      // than a guess: an unplaced pack is held back, not placed somewhere.
      const phase = this._s(u.phase);
      this.querySelector(`#uph${i}`).textContent =
        phase && phase !== "unknown" && phase !== "unavailable" ? "  ·  " + phase : "";
      const fill = this.querySelector(`#ufill${i}`);
      fill.style.width = (soc !== null ? Math.max(0, Math.min(100, soc)) : 0) + "%";
      fill.style.background =
        soc === null ? "var(--error-color,#f44)" :
        soc < 15 ? "var(--warning-color,#ff9800)" : "var(--success-color,#4caf50)";
    });

    this._renderPrices();

    const plan = this.querySelector("#plan");
    if (c.forecast_today || c.forecast_tomorrow) {
      const t = this._s(c.forecast_today);
      const m = this._s(c.forecast_tomorrow);
      plan.style.display = "block";
      // Only state what the integration actually does. It charges on grid
      // surplus; charging on the cheapest hours of a dynamic tariff is not
      // built yet, and claiming otherwise would be a lie on the dashboard.
      plan.innerHTML =
        `<b>Zonverwachting</b> — <b>${esc(t ?? "?")} kWh vandaag</b>` +
        (m ? `, <b>${esc(m)} kWh morgen</b>` : "") +
        `.<br><span class="muted">Laden volgt het netoverschot; laden op goedkope uren zit er nog niet in.</span>`;
    } else {
      plan.style.display = "none";
    }
  }
}

/**
 * Defining an element twice throws, and the throw kills the rest of the file.
 *
 * That is not hypothetical: if this script is loaded once by the integration
 * and once again as a hand-added Lovelace resource, the second copy dies here -
 * before it reaches the prices card - so the card list shows a stale entry and
 * the second card is simply missing. Registering is made idempotent instead.
 */
function defineCard(tag, cls, entry) {
  try {
    if (!customElements.get(tag)) customElements.define(tag, cls);
  } catch (err) {
    // Recorded rather than thrown. A throw here kills the rest of the file,
    // taking the second card with it - and the browser reports the casualty,
    // not the cause.
    (BOOT.failed = BOOT.failed || []).push(`${tag}: ${err && err.message}`);
  }
  window.customCards = window.customCards || [];
  const already = window.customCards.findIndex((c) => c.type === tag);
  if (already >= 0) window.customCards.splice(already, 1);
  window.customCards.push(entry);
}

defineCard("battery-management-card", BatteryManagementCard, {
  type: "battery-management-card",
  name: "Battery Management Card",
  description:
    "Controls, per-pack state of charge, and the hourly price chart.",
  preview: false,
});

console.info(
  "%c BATTERY-MANAGEMENT-CARD %c loaded ",
  "background:#039be5;color:#fff",
  ""
);


/**
 * Just the prices - so the supplier's app can stay shut.
 *
 * Deliberately its own card. Somebody deciding whether to run the dishwasher
 * wants the prices, not a battery control panel, and a chart bolted inside a
 * control panel cannot be put on a dashboard on its own.
 *
 * Same colours and the same meaning as the chart in the management card: green
 * is the hours the coordinator will buy on, not "a low number".
 */
class BatteryManagementPricesCard extends HTMLElement {
  setConfig(config) {
    if (!config) throw new Error("Invalid configuration");
    this._config = config;
    this._built = false;
    this._scale = config.price_zoom === ZOOM_QUARTER ? 2.5 : ZOOM_FIT;
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._built) this._build();
    this._update();
  }

  static getStubConfig(hass, entities) {
    const all = knownEntities(hass, entities);
    const plan = all.find((id) => id.startsWith("sensor.") && id.endsWith("_plan"));
    const config = { type: "custom:battery-management-prices-card" };
    if (plan) config.prices = plan;
    return config;
  }

  getCardSize() {
    return 4;
  }

  _build() {
    const c = this._config;
    this.innerHTML = `
      <ha-card header="${esc(c.title || "Stroomprijs")}">
        <style>${scopeCss(`
          .pc { padding: 4px 16px 16px; }
          .big { font-size:2em; font-weight:600; line-height:1.15; }
          .sub { color: var(--secondary-text-color); font-size:.85em; margin-bottom:14px; }
          .ends { display:flex; gap:20px; margin-top:10px; font-size:.85em; }
          .muted { color: var(--secondary-text-color); }
${PRICE_CSS}
        `, ".pc")}</style>
        <div class="pc">
          <div class="big" id="pnow">—</div>
          <div class="sub" id="psub"></div>
          <div class="pscroll" id="pscroll">
            <div class="plot" id="plot"></div>
            <div class="paxis" id="paxis"></div>
          </div>
${PRICE_NAV}
          <div class="ends" id="pends"></div>
${PRICE_LEGEND}
        </div>
      </ha-card>`;
    wirePlot(this);
    wireNav(this);
    wireZoom(this);
    wirePinch(this);
    this._built = true;
  }

  _update() {
    if (!this._hass || !this._built) return;
    const st = this._hass.states[this._config.prices];
    const hours =
      (st && Array.isArray(st.attributes.hours) && st.attributes.hours) || [];
    const big = this.querySelector("#pnow");
    const sub = this.querySelector("#psub");

    if (!hours.length) {
      big.textContent = "—";
      // which of the two it is; "no chart" on its own is not an answer
      sub.textContent = st
        ? "Nog geen prijzen ontvangen."
        : "Prijssensor niet gevonden — controleer de kaartinstelling.";
      for (const id of ["#plot", "#paxis", "#pends"]) {
        this.querySelector(id).innerHTML = "";
      }
      renderZoom(this, [], ZOOM_HOUR);
      return;
    }

    renderNav(this, hours);
    const published = chartSlots(this, hours);
    // kept so a pinch can re-lay them out without asking the card for them
    // again - see `rewidth`
    this._published = published;
    const view = zoomLayout(
      this,
      published,
      (this.querySelector("#pscroll") || {}).clientWidth
    );
    // the indices belong to a resolution, so a tapped bar cannot survive a
    // change of one: bar 40 is 10:00 at quarters and does not exist at hours
    if (this._level && this._level !== view.level) this._picked = null;
    this._level = view.level;
    renderZoom(this, published, view.level);
    const slots = view.slots;
    drawPrices(
      this.querySelector("#plot"),
      this.querySelector("#paxis"),
      slots,
      this._picked,
      view.scale > ZOOM_FIT ? view.barPx : 0
    );
    restoreView(this);

    if (!slots.length) {
      // a day with nothing on it: say which of the two it is, rather than
      // leaving an empty frame that reads as a broken chart
      big.textContent = "—";
      sub.textContent = (this._history || {})[this._day]
        ? "Geen prijzen bewaard voor deze dag."
        : "Bezig met ophalen…";
      this.querySelector("#pends").innerHTML = "";
      return;
    }

    const { slot, live } = pickedSlot(slots, this._picked);
    const s = { ...priceSummary(slots), current: slot };
    const average = dayAverage(slots);
    big.textContent = s.current
      ? `${s.current.value.toFixed(3)} €/kWh`
      : `${average.toFixed(3)} €/kWh`;
    big.style.color = s.current
      ? PRICE_COLOUR[PRICE_COLOUR[s.current.role] ? s.current.role : "normal"]
      : "var(--primary-text-color)";
    // a tapped hour that has gone gets the past tense, and says whether the
    // grid was actually paid during it - which is what the reader is asking
    // when they tap a green bar in this morning
    const gone = s.current && (s.current.past === true || at(s.current.end) <= Date.now());
    const says = s.current
      ? ((gone ? PRICE_WAS : PRICE_SAYS)[s.current.role] || "") +
        planSays(s.current, gone)
      : "";
    sub.textContent = s.current
      ? (live ? "nu" : `${hhmm(s.current.start)}–${hhmm(s.current.end)}`) +
        ` — ${says}` +
        (live ? `, tot ${hhmm(s.current.end)}` : " · tik nogmaals voor nu")
      // A day that is over, or one that has not started. The average is what
      // that day is about. Days before today come from the recorder, which
      // stores prices and not verdicts, so those bars stay grey: colouring
      // them against today's ranking would invent decisions never taken.
      : "gemiddeld over " + dayLabel(this._day) + " · tik een staaf aan";
    this.querySelector("#pends").innerHTML =
      `<span><span class="muted">laagste</span> <b>${s.low.value.toFixed(3)}</b>` +
      ` <span class="muted">om ${hhmm(s.low.start)}</span></span>` +
      `<span><span class="muted">hoogste</span> <b>${s.high.value.toFixed(3)}</b>` +
      ` <span class="muted">om ${hhmm(s.high.start)}</span></span>`;
  }
}

defineCard("battery-management-prices-card", BatteryManagementPricesCard, {
  type: "battery-management-prices-card",
  name: "Battery Management Prices",
  description:
    "Today's electricity prices per hour, with the cheap and dear ones marked.",
  preview: false,
});


/**
 * Why the split cannot be shown, in the reader's terms rather than as a key.
 *
 * Each of these is a fixable configuration gap, so the message names the thing
 * to go and fix. "Onbekend" would be true and useless.
 */
const NO_SPLIT = {
  no_capacity:
    "Vul eerst in hoe lang een volle lading duurt (Laadtijd leeg→vol, in de " +
    "opties). Zonder dat is niet te zeggen hoeveel er nog in kan.",
  no_forecast:
    "Geen zonprognose ingesteld. Zonder die kan hij niet bepalen hoeveel hij " +
    "aan de zon overlaat en hoeveel hij zelf koopt.",
  no_units: "Geen accu bereikbaar — dit zegt niets over de accu's zelf.",
};

/**
 * What an hour of buying became, told in the tense that hour is in.
 *
 * Split from the price chart's `planSays` on purpose: this card is a checklist
 * read down the page, so each row states its own outcome rather than appending
 * a clause to a price. `bought` outranks `buy` for the same reason it does
 * there - one is what was intended, the other is the grid actually being paid.
 */
function buyRowSays(hour) {
  if (hour.bought) return { text: "geladen", tone: "done" };
  // Expected is weaker than planned and has to look it: these are the hours
  // on the far side of a peak that a hold is waiting for, and the need is
  // measured again when they arrive. "gaat laden" would promise that.
  if (hour.expected && !hour.buy) return { text: "verwacht", tone: "later" };
  if (!hour.past) return { text: "gaat laden", tone: "todo" };
  return { text: "niet geladen", tone: "miss" };
}

/**
 * What a slot means for selling, in the plan card's "wanneer verkopen" list.
 *
 * Asked for by the owner: "wanneer hij gaat ontladen voor slim handelen".
 * In shadow the words say "zou", because nothing is sold - a list that read
 * "verkoopt" while the packs sat still would be the card lying.
 */
function sellRowSays(hour, mode) {
  const shadow = mode === "shadow";
  if (hour.sold) {
    return {
      text: hour.past
        ? shadow ? "zou verkocht hebben" : "verkocht"
        : shadow ? "zou nu verkopen" : "verkoopt nu",
      tone: "done",
    };
  }
  return { text: shadow ? "zou verkopen" : "gaat verkopen", tone: "todo" };
}

/**
 * Consecutive slots with the same verdict, as one row.
 *
 * Quarter-hour prices would otherwise list an evening peak as eight rows of
 * the same words. The margin shown is the best of the run - the reason the
 * run is there at all.
 */
function sellRuns(hours, mode) {
  const runs = [];
  for (const h of hours) {
    const says = sellRowSays(h, mode);
    const last = runs[runs.length - 1];
    if (last && last.end === h.start && last.says.text === says.text) {
      last.end = h.end;
      if (h.sell_margin != null) last.margin = Math.max(last.margin ?? -Infinity, h.sell_margin);
    } else {
      runs.push({ kind: "sell", start: h.start, end: h.end, says, margin: h.sell_margin ?? null });
    }
  }
  return runs;
}

/**
 * Consecutive quarters with the same verdict on buying, as one row.
 *
 * The plan listed every quarter on its own line - thirteen for one
 * afternoon's charge on 30 September - and the owner found it "zeer
 * onduidelijk". A run keeps the cheapest and dearest price in it, which is
 * what a reader wants to know about the stretch.
 */
function buyRuns(hours) {
  const runs = [];
  for (const h of hours) {
    const says = buyRowSays(h);
    const last = runs[runs.length - 1];
    if (last && last.end === h.start && last.says.text === says.text) {
      last.end = h.end;
      last.lo = Math.min(last.lo, h.price);
      last.hi = Math.max(last.hi, h.price);
    } else {
      runs.push({ kind: "buy", start: h.start, end: h.end, says, lo: h.price, hi: h.price });
    }
  }
  return runs;
}

/** A price range in euros per kWh: one figure when it is one price. */
function priceRange(lo, hi) {
  return Math.abs(hi - lo) < 0.0005
    ? euro(lo, 3)
    : euro(lo, 3) + "–" + euro(hi, 3).replace("€", "");
}

/**
 * Buying and selling on one line of time, the way the day will be lived.
 *
 * Two separate lists - "wanneer van het net" and "wanneer verkopen" - made the
 * reader do the merging, and the evening sale ended up below a morning that
 * had long gone. One list in time order, the past greyed, answers "what
 * happens when" without any assembling.
 */
function timeline(buyRows, sellRows, tradeMode, now = Date.now()) {
  const runs = [...buyRuns(buyRows), ...sellRuns(sellRows, tradeMode)];
  runs.sort((a, b) => at(a.start) - at(b.start));
  for (const r of runs) r.past = at(r.end) <= now;
  return runs;
}

function timelineRow(run) {
  const what = run.kind === "sell" ? "aan het net" : "van het net";
  const detail =
    run.kind === "sell"
      ? run.margin != null ? "+" + euro(run.margin, 3) + "/kWh" : ""
      : priceRange(run.lo, run.hi);
  return (
    '<div class="hr' + (run.past ? " past" : "") + '">' +
    '<span class="when">' + hhmm(run.start) + "–" + hhmm(run.end) + "</span>" +
    '<span class="what">' + what + "</span>" +
    '<span class="muted">' + detail + "</span>" +
    '<span class="tag ' + run.says.tone + '">' + esc(run.says.text) + "</span></div>"
  );
}

/**
 * One line on what comes next, at the top of the card.
 *
 * The thing the card is opened for: not the whole day, but "what will it do
 * next, and when". Current first, then the next one still to come.
 */
function nextSays(runs, tradeMode, now = Date.now()) {
  const label = (r) =>
    r.kind === "sell"
      ? tradeMode === "shadow" ? "zou verkopen (schaduw)" : "verkopen aan het net"
      : r.says.tone === "later" ? "verwacht te laden van het net" : "laden van het net";
  const live = runs.filter((r) => !r.past && r.says.tone !== "miss");
  const current = live.find((r) => at(r.start) <= now);
  if (current) return "Nu: " + label(current) + " tot " + hhmm(current.end) + ".";
  const next = live[0];
  if (next) {
    return "Hierna: " + hhmm(next.start) + "–" + hhmm(next.end) + " " + label(next) + ".";
  }
  return "Vandaag verder niets van of naar het net gepland.";
}

/**
 * What goes with selling beneath the timeline: why there is none, and the
 * one condition no price list can know. Nothing at all with trading off.
 */
function sellNotes(plan, sellRows) {
  const trade = plan.trade;
  if (!trade || !trade.mode || trade.mode === "off") return "";
  const shadow = trade.mode === "shadow";
  const empty =
    plan.mode !== "dynamic"
      ? "Verkoopt alleen in de modus Dynamisch."
      : sellRows.length
        ? ""
        : "Vandaag wordt niet verkocht: geen kwartier levert minstens " +
          euro(trade.min_margin_eur_kwh, 2) + " winst per kWh op.";
  const floor =
    "Verkoopt hooguit tot de accu's op " + Math.round(trade.sell_floor) + " % staan" +
    (trade.above_floor_kwh != null
      ? "; daarboven zit nu " + kwh(trade.above_floor_kwh) + "."
      : ".") +
    (shadow ? " Schaduw stuurt niets aan, het houdt alleen bij." : "");
  return (
    (empty ? '<div class="muted note">' + esc(empty) + "</div>" : "") +
    '<div class="muted note">' + esc(floor) + "</div>"
  );
}

/**
 * The buy ceiling as a sentence someone can act on.
 *
 * It used to read "koopt bij tot 100 % en laat de rest aan de zon" - which at
 * 100 % leaves nothing to the sun and at 54 % did not say how much it left.
 * Now it names both halves: how full from the grid, and how much is kept free
 * for the sun, or plainly "vol" when nothing is.
 */
function ceilingSays(ceiling) {
  const to = Math.round(ceiling);
  if (to >= 100) return "Laadt de accu's vol (tot 100 %).";
  return "Laadt tot " + to + " % en houdt de laatste " + (100 - to) + " % vrij voor de zon.";
}

/**
 * When the plan buys less than the ceiling has room for, and why.
 *
 * Reported on 9 October: "Laadt tot 89 %" and 19.7 kWh from the grid, with
 * the packs at 18 % and one quarter planned. On a flat day only the quarters
 * that beat the dear hours by the price margin are bought on - the rest costs
 * more in the round trip and the wear than it saves - so the ceiling is what
 * buying *may* reach, not what it will. Then this replaces the ceiling
 * sentence, and the tile shows what the plan will really buy. It names the
 * setting the margin comes from - asked the same day whether those five cents
 * were fixed: they are not. With the packs' price known the margin is what is
 * left after the round trip and the wear (18 October), and the sentence says
 * that sum rather than a bare price gap.
 */
function paysSays(expected, margin, cost) {
  const to = Math.round(expected.ceiling);
  const euro = (v) => "€" + Number(v).toFixed(2).replace(".", ",");
  const by = margin != null ? euro(margin) : "genoeg";
  // Since 18 October the margin is what is left after the round trip and the
  // wear, when the packs' price is known - say so, with the wear in cents
  const why = (cost
    ? " blijft er na " + Math.round((1 - cost.round_trip) * 100) + " % verlies en " +
      euro(cost.wear_eur_kwh) + " slijtage minstens " + by +
      " per kWh over ten opzichte van de dure uren waarvoor hij laadt."
    : " is stroom minstens " + by + " per kWh goedkoper dan de dure uren " +
      "waarvoor hij laadt. Meer laden kost meer (12 % verlies plus slijtage) dan het bespaart.") +
    " Dat bedrag is de Minimale besparing, in te stellen onder Configureren → Dynamisch tarief.";
  return expected.grid_planned_kwh > 0.05
    ? "Mag laden tot " + to + " %, maar vandaag loont maar " + kwh(expected.grid_planned_kwh) +
      " van het net: alleen in de tijden hierboven" + why
    : "Mag laden tot " + to + " %, maar vandaag loont laden van het net niet: in geen enkel kwartier" + why;
}

/**
 * "Minimaal laden" is binding (19 October), and a level: up to it the
 * cheapest hours before the coming peak are bought on whether or not the
 * margin says it pays. Say so, so a purchase on a dear day does not read like the margin
 * being ignored.
 */
function floorSays(floor) {
  if (!floor || !floor.to) return "";
  // #31 sent the day goal here, as an amount; the integration and the card
  // ship together, but a cached card meets a newer integration all the same
  if (floor.kwh != null) return goalSays(floor);
  return (floor.hours || []).length
    ? " Laadt in elk geval tot " + Math.round(floor.to) +
      " % (Minimaal laden) in de goedkoopste uren vóór de piek, ook als dat niet loont."
    : "";
}

/**
 * The day goal (21 October): so many kWh into the packs each day, in the
 * day's cheapest hours, whether or not the margin says it pays - and let go
 * rather than chased once those hours are gone or tomorrow is cheaper. Say
 * which of those it is, so an evening without a purchase does not read as
 * the goal forgotten.
 */
function goalSays(goal) {
  if (!goal || !goal.kwh) return "";
  const amount = kwh(goal.kwh);
  const left = goal.remaining_kwh || 0;
  if (left > 0.05) {
    return (goal.hours || []).length
      ? " Dagdoel " + amount + ": laadt nog " + kwh(left) +
        " in de goedkoopste uren, ook als dat niet loont."
      : " Dagdoel " + amount + ": nog " + kwh(left) + " open, maar de goedkoopste uren " +
        "van vandaag zijn voorbij of morgen is goedkoper - dat laat hij gaan.";
  }
  if (goal.done_kwh != null && goal.done_kwh < goal.kwh - 0.05) {
    return " Dagdoel " + amount + ": " + kwh(goal.done_kwh) +
      " erin; meer past er niet onder \"Inkopen tot: hoogstens\".";
  }
  return " Dagdoel " + amount + " zit er al in.";
}

/**
 * Why it is buying past what the house needs: tonight's sale pays for it.
 *
 * Asked for on 8 October, after the packs stopped at 70 % - the sell line -
 * and the evening's sale had nothing to sell. With trading on, a cheap
 * afternoon is worth filling when the evening pays more than the purchase
 * costs after the round trip and the wear; the ceiling sentence then says
 * how full, and this says why. Empty when nothing is bought for selling.
 */
function fillSays(trade) {
  if (!trade || trade.fill_to == null) return "";
  // the peak it is for: on 10 November that was the morning, not "vanavond"
  const peak = trade.fill_for ? "in de piek van " + hhmm(trade.fill_for) : "in de piek";
  return " Laadt bij tot " + Math.round(trade.fill_to) +
    " % om " + peak + " te verkopen: de piek levert meer op dan het inkopen kost.";
}

/**
 * What a hold on the purchase means, in the two places the card says it.
 *
 * Reported on the morning of 23 September: the card said there was nothing to
 * buy, and once the morning peak had passed it listed noon. Both were true of
 * the moment - a cheaper window after the peak was holding the purchase back,
 * and the list only ever reached as far as the peak - but read an hour apart
 * they contradicted each other. So a hold now says what it is holding for:
 * how full until when, and when it expects to buy instead.
 *
 * `why` rides on the ceiling sentence; `none` replaces the empty-list message,
 * which in this state used to be "the packs reach the ceiling without the
 * grid" - untrue, they had only reached the floor the hold was keeping them at.
 */
function waitingSays(waiting, now = Date.now()) {
  const peak = hhmm(waiting.until);
  // Nothing at all is the usual case since the floor became an end-of-day
  // target: with a cheaper window later the same day there is no bridge to
  // buy, and "hooguit tot 0 %" would be a strange way to say so.
  const why =
    waiting.held_to > 0
      ? " Tot de piek van " + peak + " laadt hij hooguit tot " +
        Math.round(waiting.held_to) + " %, want daarna is stroom goedkoper."
      : " Tot de piek van " + peak + " laadt hij niets, want later vandaag is stroom goedkoper.";
  const first = (waiting.hours || [])[0];
  const when = first
    ? hhmm(first.start) + (dayOf(first.start) === dayKey(0, now) ? "" : " (morgen)")
    : null;
  const none = when
    ? "Nu nog niets: wacht tot na de piek van " + peak +
      ", verwacht te laden vanaf " + when + "."
    : "Nu nog niets: wacht tot na de piek van " + peak +
      " en vult daarna tot " + Math.round(waiting.then_to) + " %.";
  return { why, none };
}

/**
 * Today's plan: how much goes in, from where, and at what times.
 *
 * Asked for by the owner - "zodat ik kan controleren wat hij doet", and then
 * specifically how much from the sun, how much from the grid, and when.
 *
 * **It deliberately does not draw a predicted setpoint.** That depends on the
 * house minute by minute, so a curve claiming to know today's would look
 * authoritative and be wrong - the same reason `plan()` itself refuses to
 * produce one. What genuinely *is* decided ahead of time is the split: the buy
 * ceiling is the statement "fill this much from the meter, leave that much for
 * the roof", and the cheap hours are when the first half happens. So that is
 * what this shows, and nothing past it.
 *
 * The hour list covers the whole of today rather than only what is left, each
 * row carrying what became of it. A plan card that forgets the morning by
 * teatime cannot be used to check anything.
 */
/**
 * What the forecast means, in a sentence: what is kept for the peak, or when
 * the packs run dry, or how low they get.
 */
function holdSays(forecast) {
  if (!forecast) return "";
  const holds = forecast.hold_hours || [];
  const peak = forecast.peak;
  if (holds.length && peak) {
    const runs = [];
    for (const h of holds) {
      const last = runs[runs.length - 1];
      if (last && Date.parse(last.end) === Date.parse(h.start)) last.end = h.end;
      else runs.push({ start: h.start, end: h.end });
    }
    const when = runs.map((r) => hhmm(r.start) + "–" + hhmm(r.end)).join(", ");
    return "Bewaart lading voor de piek van " + hhmm(peak.start) + " (gem. €" +
      peak.price.toFixed(2).replace(".", ",") + "): ontlaadt niet " + when +
      ", het huis neemt dan goedkoper van het net.";
  }
  if (forecast.empty_at) {
    return "Verwacht leeg om " + hhmm(forecast.empty_at) +
      (forecast.short_kwh ? "; daarna nog " + kwh(forecast.short_kwh) + " van het net." : ".");
  }
  return forecast.lowest
    ? "Raakt de komende 24 uur niet leeg; laagste stand " + Math.round(forecast.lowest.soc) +
      " % om " + hhmm(forecast.lowest.at || forecast.lowest.start) + "."
    : "";
}

class BatteryManagementPlanCard extends HTMLElement {
  setConfig(config) {
    if (!config) throw new Error("Invalid configuration");
    this._config = config;
    this._built = false;
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._built) this._build();
    this._update();
  }

  static getStubConfig(hass, entities) {
    const all = knownEntities(hass, entities);
    const find = (suffix, domain) =>
      all.find(
        (id) => id.startsWith((domain || "sensor") + ".") && id.endsWith(suffix)
      );
    const config = { type: "custom:battery-management-plan-card" };
    const plan = find("_plan");
    if (plan) config.plan = plan;
    const policy = find("_active_policy");
    if (policy) config.policy = policy;
    const mode = find("_mode", "select");
    if (mode) config.mode = mode;
    return config;
  }

  getCardSize() {
    return 4;
  }

  _build() {
    const c = this._config;
    this.innerHTML =
      '<ha-card header="' + esc(c.title || "Plan van vandaag") + '">' +
      `<style>${scopeCss(`
          .plc { padding: 4px 16px 16px; }
          .plc .muted { color: var(--secondary-text-color); }
          .plc .row { display:flex; justify-content:space-between; gap:12px;
                      align-items:baseline; padding:3px 0; }
          .plc h4 { margin:14px 0 4px; font-size:.8em; font-weight:600;
                    text-transform:uppercase; letter-spacing:.04em;
                    color: var(--secondary-text-color); }
          .split { display:flex; gap:10px; margin:6px 0 2px; }
          .half { flex:1 1 0; border-radius:10px; padding:10px 12px;
                  background: var(--secondary-background-color, #f2f2f2); }
          .half .n { font-size:1.5em; font-weight:600; line-height:1.2; }
          .half .l { font-size:.8em; }
          .half.sun { border-left:4px solid var(--success-color,#4caf50); }
          .half.net { border-left:4px solid var(--info-color,#039be5); }
          .hr { display:flex; justify-content:space-between; gap:10px;
                padding:3px 0; font-variant-numeric: tabular-nums; }
          .hr .when { min-width:6.5em; }
          .hr .what { flex:1 1 auto; }
          .hr.past { opacity:.55; }
          .plc .next { margin:6px 0 2px; font-weight:600; }
          .hr .tag { font-size:.82em; padding:1px 8px; border-radius:9px;
                     white-space:nowrap; }
          .tag.done { background:var(--success-color,#4caf50); color:#fff; }
          .tag.todo { background:var(--info-color,#039be5); color:#fff; }
          .tag.miss { background:var(--divider-color); }
          .tag.later { border:1px solid var(--info-color,#039be5);
                       color:var(--info-color,#039be5); }
          .note { font-size:.86em; margin:4px 0 0; }
        `, ".plc")}</style>
        <div class="plc">
          <div class="row"><b id="plnow">—</b><span class="muted" id="plmode"></span></div>
          <div class="next" id="plnext"></div>
          <h4>Vandaag</h4>
          <div id="plhours"></div>
          <div class="muted note" id="plnone"></div>
          <div id="plsell"></div>
          <h4>Hoeveel wil hij nog laden</h4>
          <div class="split">
            <div class="half sun"><div class="n" id="plsun">—</div>
              <div class="l muted">via de zon</div></div>
            <div class="half net"><div class="n" id="plnet">—</div>
              <div class="l muted">via het net</div></div>
          </div>
          <div class="muted note" id="plwhy"></div>
          <div class="muted note" id="plsunshare"></div>
          <div class="muted note" id="plhold"></div>
        </div>
      </ha-card>`;
    this._built = true;
  }

  _state(key) {
    const id = this._config[key];
    return id && this._hass && this._hass.states[id];
  }

  _update() {
    const el = (id) => this.querySelector("#" + id);
    const planState = this._state("plan");
    const plan = (planState && planState.attributes) || {};

    // What is binding right now, which is what makes the rest legible: "Volg
    // de meter" beside a flat setpoint reads as a broken card until something
    // underneath says "Accu's leeg".
    const policy = this._state("policy");
    el("plnow").textContent = policy
      ? stateLabel(this._hass, policy)
      : planState
        ? "Plan"
        : "Plan-sensor niet ingesteld op deze kaart";
    const mode = this._state("mode");
    el("plmode").textContent = mode
      ? stateLabel(this._hass, mode)
      : plan.mode
        ? String(plan.mode).replace(/_/g, " ")
        : "";

    // ---- the split ----
    const expected = plan.expected || {};
    if (expected.known) {
      el("plsun").textContent = kwh(expected.solar_kwh);
      // what the plan will buy; an older integration only knows the room
      const planned =
        expected.grid_planned_kwh != null ? expected.grid_planned_kwh : expected.grid_kwh;
      const limited = expected.grid_kwh > planned + 0.05;
      el("plnet").textContent = kwh(planned);
      // Only where the two differ. Left alone they are the same number by
      // construction - the ceiling *is* "100 % minus the sun still coming" -
      // so saying it every time would be noise that buries the one case worth
      // seeing, where the owner's own bounds have overridden the calculation.
      const short =
        expected.room_for_solar_kwh > expected.solar_kwh + 0.05
          ? " Er staat " + kwh(expected.room_for_solar_kwh) +
            " ruimte vrij, maar er komt maar " +
            kwh(arriving(expected)) + " zon in de accu's."
          : "";
      el("plwhy").textContent =
        (limited ? paysSays(expected, plan.price_margin, plan.buy_cost) : ceilingSays(expected.ceiling)) + short +
        (plan.waiting ? waitingSays(plan.waiting).why : "") + floorSays(plan.floor) + goalSays(plan.goal) + fillSays(plan.trade);
      el("plsunshare").textContent = sunShareSays(expected);
    } else {
      el("plsun").textContent = "—";
      el("plnet").textContent = "—";
      el("plsunshare").textContent = "";
      el("plwhy").textContent = planState
        ? NO_SPLIT[expected.reason] || "Nog niet te zeggen."
        : "";
    }

    // ---- when, and what became of it ----
    const today = slotsOnDay(plan.hours || [], dayKey(0));
    const rows = today.filter((h) => h.buy || h.bought || h.expected);
    const trading = plan.trade && plan.trade.mode && plan.trade.mode !== "off";
    const sellRows = trading ? today.filter((h) => h.sold || (!h.past && h.sell)) : [];
    const tradeMode = trading ? plan.trade.mode : "off";
    const runs = timeline(rows, sellRows, tradeMode);
    el("plhours").innerHTML = runs.map(timelineRow).join("");
    el("plnext").textContent = planState ? nextSays(runs, tradeMode) : "";

    // An empty list has four quite different meanings, and telling them apart
    // is most of what this card is for: "nothing planned" must never be able
    // to stand in for "no prices", "wrong mode" or "already full enough".
    //
    // A hold is a fifth, and it goes first: the list is empty *because* it is
    // waiting, so the other four would each be a wrong explanation of it. It
    // also shows beside this morning's history, since an expected hour can be
    // tomorrow's and so not in today's list at all.
    // ---- when it sells, if slim handelen is on ----
    el("plsell").innerHTML = planState ? sellNotes(plan, sellRows) : "";

    // what is kept for the peak, in words; the chart is the Verwachting
    // card's (10 November: "deze had gescheiden moeten worden in twee losse
    // kaarten")
    el("plhold").textContent = holdSays(plan.forecast);

    const ahead = rows.filter((h) => !h.past);
    el("plnone").textContent = !planState
      ? ""
      : plan.waiting && !ahead.length
        ? waitingSays(plan.waiting).none
        : rows.length
        ? ""
        : plan.mode !== "dynamic"
          ? "Koopt niet van het net in deze modus — volgt alleen de meter."
          : plan.has_prices === false
            ? "Geen prijzen binnen, dus er wordt niets van het net gekocht."
            : (plan.cheap_hours || []).length
              ? "Niets te kopen: de accu's halen het plafond al zonder het net."
              : "Geen uur is goedkoop genoeg om op te kopen.";
  }
}

defineCard("battery-management-plan-card", BatteryManagementPlanCard, {
  type: "battery-management-plan-card",
  name: "Battery Management Plan",
  description:
    "What it intends today: how much from the sun, how much from the grid, and when.",
  preview: false,
});

/**
 * The charge as Home Assistant's own graphs show a sensor (3 November): what
 * already happened from the recorder, solid, and what is expected, dashed,
 * with "now" between them. Zoom with the buttons, the wheel or two fingers,
 * drag to look back or ahead, and hover or tap for the figure at that time.
 *
 * Asked for after the forecast got a card of its own: "kan je de plankaart
 * ook meer interactief maken met inzoomen en history zien zoals
 * homeassistant werkt". The pure parts are functions so they can be tested
 * without a browser; `wireSocChart` only connects them to the pointer.
 */
const SOC_SPANS = [["6u", 6], ["12u", 12], ["24u", 24], ["48u", 48]];
const SOC_STEP = 15 * 60e3;
const SOC_MIN_SPAN = 60 * 60e3;

/** The packs' combined charge from the recorder, every quarter, weighted by size. */
function socHistory(answer, entities, from, to) {
  const series = (entities || []).map((e) => ({
    kwh: Number(e.kwh) || 1,
    pts: ((answer && answer[e.entity]) || [])
      .map((r) => ({
        t: r.lu != null ? Number(r.lu) * 1000 : Date.parse(r.last_updated || r.last_changed),
        v: parseFloat(r.s !== undefined ? r.s : r.state),
      }))
      .filter((p) => !isNaN(p.t) && !isNaN(p.v))
      .sort((p, q) => p.t - q.t),
  }));
  if (!series.length || series.some((s) => !s.pts.length)) return [];
  const out = [];
  const idx = series.map(() => -1);
  for (let t = from; t <= to; t += SOC_STEP) {
    let sum = 0;
    let size = 0;
    let known = true;
    series.forEach((s, n) => {
      while (idx[n] + 1 < s.pts.length && s.pts[idx[n] + 1].t <= t) idx[n] += 1;
      if (idx[n] < 0) known = false;
      else {
        sum += s.pts[idx[n]].v * s.kwh;
        size += s.kwh;
      }
    });
    if (known && size) out.push({ t, soc: sum / size });
  }
  return out;
}

/**
 * The forecast as points in time. A row's charge is where the packs stand
 * when its slot ends, which the integration gives as `at`; an older one has
 * only `start`, and is drawn there as it always was.
 */
function socAhead(forecast) {
  return ((forecast && forecast.soc) || [])
    .map((r) => ({ t: Date.parse(r.at || r.start), soc: Number(r.soc) }))
    .filter((p) => !isNaN(p.t) && !isNaN(p.soc));
}

/** How far it can be zoomed out or panned: the history and the forecast together. */
function socBounds(past, ahead, now) {
  const all = past.concat(ahead);
  const lo = all.length ? Math.min(now, ...all.map((p) => p.t)) : now - 12 * 3600e3;
  const hi = all.length ? Math.max(now, ...all.map((p) => p.t)) : now + 24 * 3600e3;
  return { lo, hi };
}

/** A span of `hours` around now: a quarter behind, the rest ahead - as HA opens a graph. */
function socSpan(hours, now, bounds) {
  const span = hours * 3600e3;
  return socClamp({ from: now - span / 4, to: now + (span * 3) / 4 }, bounds);
}

function socClamp(view, bounds) {
  let span = Math.max(view.to - view.from, SOC_MIN_SPAN);
  span = Math.min(span, bounds.hi - bounds.lo || span);
  let from = Math.max(bounds.lo, Math.min(view.from, bounds.hi - span));
  return { from, to: from + span };
}

/** Zoom by `factor` (<1 in) about `anchor`, 0..1 across the view. */
function socZoom(view, factor, anchor, bounds) {
  const span = view.to - view.from;
  const next = Math.max(span * factor, SOC_MIN_SPAN);
  const at = view.from + span * anchor;
  return socClamp({ from: at - next * anchor, to: at - next * anchor + next }, bounds);
}

/** Move by `fraction` of the view; positive is later. */
function socPan(view, fraction, bounds) {
  const shift = (view.to - view.from) * fraction;
  return socClamp({ from: view.from + shift, to: view.to + shift }, bounds);
}

/**
 * The charge at `t`, from whichever line covers it, and whether it is
 * expected - and, in the past, what was expected for that time beforehand.
 */
function socAt(past, ahead, t, now, was = []) {
  const line = t <= now && past.length ? past : ahead;
  if (!line.length) return null;
  const near = (pts) => {
    let best = pts[0];
    for (const p of pts) if (Math.abs(p.t - t) < Math.abs(best.t - t)) best = p;
    return best;
  };
  const best = near(line);
  const out = { t: best.t, soc: best.soc, expected: line === ahead && best.t >= now - SOC_STEP };
  if (line === past && was.length) {
    const then = near(was);
    if (Math.abs(then.t - best.t) <= SOC_STEP) out.was = then.soc;
  }
  return out;
}

/** "3 punten onder de verwachting", or on it - from the charge and what was expected. */
function socVersus(actual, expected) {
  if (actual == null || expected == null || isNaN(actual) || isNaN(expected)) return "";
  const gap = Math.round(actual - expected);
  if (Math.abs(gap) < 1) return "precies op de verwachting";
  const n = Math.abs(gap) + (Math.abs(gap) === 1 ? " punt " : " punten ");
  return n + (gap < 0 ? "onder" : "boven") + " de verwachting";
}

function socSvg(view, past, ahead, extras, now) {
  const span = view.to - view.from || 1;
  const x = (t) => ((t - view.from) / span) * 100;
  const y = (soc) => 100 - Math.max(0, Math.min(100, soc));
  const inView = (p) => p.t >= view.from - SOC_STEP * 4 && p.t <= view.to + SOC_STEP * 4;
  const pts = (line) => line.filter(inView).map((p) => x(p.t).toFixed(2) + "," + y(p.soc).toFixed(1)).join(" ");
  const band = (from, to, cls) => {
    const a = Math.max(0, x(Date.parse(from)));
    const b = Math.min(100, x(Date.parse(to)));
    return b > a ? `<rect class="${cls}" x="${a}" y="0" width="${b - a}" height="100"/>` : "";
  };
  const grid = [25, 50, 75].map((v) => `<line class="grid" x1="0" x2="100" y1="${y(v)}" y2="${y(v)}"/>`).join("");
  const peak = extras.peak ? band(extras.peak.start, extras.peak.end, "peak") : "";
  const holds = (extras.holds || []).map((h) => band(h.start, h.end, "hold")).join("");
  const floor = extras.minimum > 0
    ? `<line class="minimum" x1="0" x2="100" y1="${y(extras.minimum)}" y2="${y(extras.minimum)}"/>` : "";
  const nowX = x(now);
  const nowLine = nowX >= 0 && nowX <= 100 ? `<line class="nowline" x1="${nowX}" x2="${nowX}" y1="0" y2="100"/>` : "";
  const past_ = pts(past);
  const ahead_ = pts(ahead);
  const was_ = pts(extras.was || []);
  const empty = extras.empty && x(Date.parse(extras.empty)) >= 0 && x(Date.parse(extras.empty)) <= 100
    ? `<circle class="empty" cx="${x(Date.parse(extras.empty)).toFixed(2)}" cy="98" r="2.2"/>` : "";
  return '<svg viewBox="0 0 100 100" preserveAspectRatio="none">' + grid + peak + holds + floor + nowLine +
    (was_ ? `<polyline class="was" points="${was_}"/>` : "") +
    (past_ ? `<polyline class="past" points="${past_}"/>` : "") +
    (ahead_ ? `<polyline class="line" points="${ahead_}"/>` : "") + empty + "</svg>";
}

/** Labels along the bottom: every hour zoomed in, every three or six out. */
function socTicks(view) {
  const span = view.to - view.from;
  const every = span <= 8 * 3600e3 ? 1 : span <= 26 * 3600e3 ? 3 : 6;
  const out = [];
  const first = new Date(view.from);
  first.setMinutes(0, 0, 0);
  for (let t = first.getTime(); t <= view.to; t += 3600e3) {
    const d = new Date(t);
    if (t <= view.from || d.getHours() % every) continue;
    const left = ((t - view.from) / span) * 100;
    if (left > 97) continue;
    out.push(`<span style="left:${left.toFixed(2)}%">${hhmm(d.toISOString())}</span>`);
  }
  return out.join("");
}

const SOC_STYLE = `
  /* Own names, and reset: every card here is drawn in the page's light DOM,
     so the main card's ".bar" - a 10 px progress bar with its overflow hidden
     - reached this row and cut the buttons in half (10 November), and the
     price card's ".plot" and ".legend" would reach the rest. */
  .fc .socbar { display:flex; flex-wrap:wrap; gap:4px; justify-content:flex-end; margin:6px 0 0;
    height:auto; overflow:visible; background:none; border-radius:0; }
  .fc .socbar button { -webkit-appearance:none; appearance:none; flex:0 0 auto; line-height:1.4;
    font:inherit; font-size:.75em; padding:2px 8px; border-radius:10px;
    border:1px solid var(--divider-color,#ccc); background:none; color:var(--primary-text-color);
    cursor:pointer; }
  .fc .socbar button.on { background:var(--primary-color,#03a9f4); color:#fff; border-color:transparent; }
  .fc .socplot { display:block; position:relative; margin:6px 0 0 34px; touch-action:pan-y; cursor:grab;
    user-select:none; gap:0; }
  .fc .svg { position:absolute; left:0; right:0; top:0; bottom:0; overflow:hidden; }
  .fc svg { position:absolute; left:0; top:0; width:100%; height:100%; display:block; }
  .fc .grid { stroke:var(--divider-color,#ddd); stroke-width:1; vector-effect:non-scaling-stroke; }
  .fc .minimum { stroke:var(--secondary-text-color,#727272); stroke-width:1; stroke-dasharray:4 3; vector-effect:non-scaling-stroke; }
  .fc .nowline { stroke:var(--primary-text-color,#212121); stroke-width:1; opacity:.5; vector-effect:non-scaling-stroke; }
  .fc .past { fill:none; stroke:var(--info-color,#039be5); stroke-width:2.5; vector-effect:non-scaling-stroke; }
  .fc .was { fill:none; stroke:var(--secondary-text-color,#727272); stroke-width:1.5; stroke-dasharray:2 3; opacity:.8; vector-effect:non-scaling-stroke; }
  .fc .line { fill:none; stroke:var(--info-color,#039be5); stroke-width:2.5; stroke-dasharray:6 4; vector-effect:non-scaling-stroke; }
  .fc .peak { fill:var(--error-color,#db4437); opacity:.12; }
  .fc .hold { fill:var(--warning-color,#ffa600); opacity:.28; }
  .fc .empty { fill:var(--error-color,#db4437); }
  .fc .yaxis { position:absolute; left:-34px; top:0; bottom:0; width:30px; font-size:.72em; pointer-events:none; }
  .fc .yaxis span { position:absolute; right:0; transform:translateY(-50%); }
  .fc .xaxis { position:relative; height:1.4em; margin-left:34px; font-size:.72em; }
  .fc .xaxis span { position:absolute; transform:translateX(-50%); top:2px; }
  .fc .tip { position:absolute; top:0; transform:translateX(-50%); pointer-events:none; white-space:nowrap;
    background:var(--card-background-color,#fff); border:1px solid var(--divider-color,#ccc);
    border-radius:6px; padding:2px 6px; font-size:.75em; display:none; }
  .fc .cursor { position:absolute; top:0; bottom:0; width:1px; background:var(--primary-text-color,#212121);
    opacity:.35; pointer-events:none; display:none; }
`;

/** The chart's frame: span buttons, the plot, the axes. Filled by `drawSocChart`. */
function socFrame(height, chart) {
  const on = (h) => Math.abs(chart.view.to - chart.view.from - h * 3600e3) < 60e3 ? ' class="on"' : "";
  return '<div class="fc"><div class="socbar">' +
    SOC_SPANS.map(([label, h]) => `<button data-hours="${h}"${on(h)}>${label}</button>`).join("") +
    '<button data-now="1">nu</button>' +
    (chart.more ? '<button data-more="1" title="Geschiedenis openen, zoals elke entiteit">⤢</button>' : "") +
    "</div>" +
    `<div class="socplot" style="height:${height}px">` +
    '<div class="yaxis muted"><span style="top:25%">75 %</span><span style="top:50%">50 %</span>' +
    '<span style="top:75%">25 %</span></div>' +
    `<div class="svg">${socSvg(chart.view, chart.past, chart.ahead, chart.extras, chart.now)}</div>` +
    '<div class="cursor"></div><div class="tip"></div></div>' +
    `<div class="xaxis muted">${socTicks(chart.view)}</div></div>`;
}

/** Draw the current view into a frame made by `socFrame`. */
function drawSocChart(root, chart) {
  if (!root || typeof root.querySelector !== "function") return;
  const svg = root.querySelector(".svg");
  const xaxis = root.querySelector(".xaxis");
  if (svg) svg.innerHTML = socSvg(chart.view, chart.past, chart.ahead, chart.extras, chart.now);
  if (xaxis) xaxis.innerHTML = socTicks(chart.view);
  for (const b of root.querySelectorAll ? root.querySelectorAll("button[data-hours]") : []) {
    const hours = Number(b.dataset ? b.dataset.hours : b.getAttribute("data-hours"));
    const on = Math.abs(chart.view.to - chart.view.from - hours * 3600e3) < 60e3;
    if (b.classList) b.classList.toggle("on", on);
  }
}

/** Buttons, wheel, drag, two fingers and the hover read-out. Once per frame. */
function wireSocChart(root, chart) {
  if (!root || typeof root.querySelector !== "function") return;
  const plot = root.querySelector(".socplot");
  if (!plot || typeof plot.addEventListener !== "function" || plot._wired) return;
  plot._wired = true;
  const tip = root.querySelector(".tip");
  const cursor = root.querySelector(".cursor");
  const redraw = () => drawSocChart(root, chart);
  const fraction = (clientX) => {
    const box = plot.getBoundingClientRect();
    return Math.min(1, Math.max(0, (clientX - box.left) / (box.width || 1)));
  };
  const show = (clientX) => {
    const f = fraction(clientX);
    const t = chart.view.from + (chart.view.to - chart.view.from) * f;
    const p = socAt(chart.past, chart.ahead, t, chart.now, chart.extras.was || []);
    if (!p || !tip) return;
    tip.style.display = cursor.style.display = "block";
    tip.style.left = cursor.style.left = (f * 100).toFixed(2) + "%";
    // kept inside the card at either edge
    tip.style.transform = f > 0.75 ? "translateX(-100%)" : f < 0.25 ? "translateX(0)" : "translateX(-50%)";
    tip.textContent = hhmm(new Date(p.t).toISOString()) + " · " + Math.round(p.soc) + " %" +
      (p.expected ? " (verwacht)" : "") +
      (p.was != null ? " (verwacht was " + Math.round(p.was) + " %)" : "");
  };
  const hide = () => {
    if (tip) tip.style.display = "none";
    if (cursor) cursor.style.display = "none";
  };
  for (const b of root.querySelectorAll("button")) {
    b.addEventListener("click", () => {
      if (b.getAttribute("data-more")) {
        socMoreInfo(chart.card, chart.more);
        return;
      }
      chart.touched = true;
      hide();     // the read-out was for the old view
      const hours = b.getAttribute("data-hours");
      chart.view = hours
        ? socSpan(Number(hours), chart.now, chart.bounds)
        : socSpan((chart.view.to - chart.view.from) / 3600e3, chart.now, chart.bounds);
      redraw();
    });
  }
  plot.addEventListener("wheel", (e) => {
    e.preventDefault();
    chart.touched = true;
    chart.view = socZoom(chart.view, e.deltaY > 0 ? 1.25 : 0.8, fraction(e.clientX), chart.bounds);
    redraw();
    show(e.clientX);
  }, { passive: false });
  const pointers = new Map();
  let last = null;
  let pinch = null;
  plot.addEventListener("pointerdown", (e) => {
    chart.touched = true;
    pointers.set(e.pointerId, e.clientX);
    if (plot.setPointerCapture) plot.setPointerCapture(e.pointerId);
    last = e.clientX;
    if (pointers.size === 2) {
      const [a, b] = [...pointers.values()];
      pinch = { gap: Math.abs(a - b) || 1, view: chart.view, anchor: fraction((a + b) / 2) };
    }
    show(e.clientX);
  });
  plot.addEventListener("pointermove", (e) => {
    if (!pointers.has(e.pointerId)) {
      if (e.pointerType === "mouse") show(e.clientX);
      return;
    }
    pointers.set(e.pointerId, e.clientX);
    if (pointers.size === 2 && pinch) {
      const [a, b] = [...pointers.values()];
      chart.view = socZoom(pinch.view, pinch.gap / (Math.abs(a - b) || 1), pinch.anchor, chart.bounds);
      redraw();
      return;
    }
    const box = plot.getBoundingClientRect();
    const moved = (last - e.clientX) / (box.width || 1);
    last = e.clientX;
    if (Math.abs(moved) > 0) {
      chart.view = socPan(chart.view, moved, chart.bounds);
      redraw();
    }
    show(e.clientX);
  });
  const up = (e) => {
    pointers.delete(e.pointerId);
    if (pointers.size < 2) pinch = null;
    if (e.pointerType === "mouse" && e.type === "pointerleave") hide();
  };
  plot.addEventListener("pointerup", up);
  plot.addEventListener("pointercancel", up);
  plot.addEventListener("pointerleave", (e) => { up(e); hide(); });
}

/**
 * Open an entity the way Home Assistant does when one is tapped: its own
 * dialog, with its history (10 November: "waarom kan ik net als een entiteit
 * in HA niet de grafiek van de verwacht accu niveau openen").
 */
function socMoreInfo(card, entityId) {
  if (!card || !entityId || typeof card.dispatchEvent !== "function") return false;
  card.dispatchEvent(new CustomEvent("hass-more-info", {
    detail: { entityId }, bubbles: true, composed: true,
  }));
  return true;
}

/**
 * What a card keeps for its chart, and the recorder fetch behind it. The
 * history is asked for once every five minutes, not on every state change.
 */
function socChartState(card, plan, now = Date.now()) {
  const forecast = plan.forecast || {};
  const chart = card._socChart || (card._socChart = { past: [], fetched: 0 });
  chart.now = now;
  chart.card = card;
  chart.more = forecast.expected_entity || null;
  chart.ahead = socAhead(forecast);
  // the expected line starts where the packs are now
  if (forecast.actual_soc != null && chart.ahead.length && chart.ahead[0].t > now) {
    chart.ahead.unshift({ t: now, soc: Number(forecast.actual_soc) });
  }
  chart.extras = {
    peak: forecast.peak, holds: forecast.hold_hours || [],
    minimum: Number(plan.buy_ceiling_min) || 0, empty: forecast.empty_at,
    // what was expected for the hours gone by, a few hours before each
    was: socAhead({ soc: forecast.expected }),
  };
  chart.bounds = socBounds(chart.past, chart.ahead, now);
  chart.view = chart.view ? socClamp(chart.view, chart.bounds) : socSpan(24, now, chart.bounds);
  const entities = forecast.soc_entities || [];
  const hass = card._hass;
  if (entities.length && hass && typeof hass.callWS === "function" &&
      now - chart.fetched > 5 * 60e3 && !chart.fetching) {
    chart.fetching = true;
    const from = now - 48 * 3600e3;
    hass.callWS({
      type: "history/history_during_period",
      start_time: new Date(from).toISOString(),
      end_time: new Date(now).toISOString(),
      entity_ids: entities.map((e) => e.entity),
      minimal_response: true,
      no_attributes: true,
    }).then((answer) => {
      chart.past = socHistory(answer, entities, from, now);
      chart.bounds = socBounds(chart.past, chart.ahead, chart.now);
      // opened before the history was in: show some of it, unless the owner
      // has already zoomed or dragged
      if (!chart.touched) chart.view = socSpan(24, chart.now, chart.bounds);
      if (card._socRoot) drawSocChart(card._socRoot, chart);
    }).catch(() => {}).finally(() => {
      chart.fetched = Date.now();
      chart.fetching = false;
    });
  }
  return chart;
}

/** Put the interactive chart into `el`, building its frame the first time. */
function mountSocChart(card, el, plan, height) {
  if (!el) return;
  if (!(plan.forecast && (plan.forecast.soc || []).length > 1)) {
    el.innerHTML = "";
    card._socRoot = null;
    return;
  }
  const chart = socChartState(card, plan);
  if (!card._socRoot || card._socRoot !== el || !el._framed) {
    el.innerHTML = socFrame(height, chart);
    el._framed = true;
    card._socRoot = el;
  }
  drawSocChart(el, chart);
  wireSocChart(el, chart);
}

class BatteryManagementForecastCard extends HTMLElement {
  setConfig(config) {
    if (!config) throw new Error("Invalid configuration");
    this._config = config;
    this._built = false;
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._built) this._build();
    this._update();
  }

  static getStubConfig(hass, entities) {
    const all = knownEntities(hass, entities);
    const plan = all.find((id) => id.startsWith("sensor.") && id.endsWith("_plan"));
    const config = { type: "custom:battery-management-forecast-card" };
    if (plan) config.plan = plan;
    return config;
  }

  getCardSize() {
    return 4;
  }

  _build() {
    const c = this._config;
    this.innerHTML =
      '<ha-card header="' + esc(c.title || "Verwacht accuniveau") + '">' +
      `<style>${scopeCss(`
          .fcc { padding: 4px 16px 16px; }
          .fcc .muted { color: var(--secondary-text-color); }
          .fcc .now { display:flex; justify-content:space-between; align-items:baseline; }
          .fcc .big { font-size:2em; font-weight:600; line-height:1.1; }
          .fcc .note { font-size:.9em; margin:8px 0 0; }
          ${SOC_STYLE}
          .fcc .fclegend { display:block; font-size:.75em; margin-top:4px; }
          .fcc .vs { font-size:.85em; }
          .fcc .big.link { cursor:pointer; }
        `, ".fcc")}</style>
        <div class="fcc">
          <div class="now"><span class="big" id="fcnow">—</span>
            <span class="muted" id="fclow"></span></div>
          <div class="muted vs" id="fcvs"></div>
          <div id="fcchart"></div>
          <div class="muted fclegend" id="fclegend"></div>
          <div class="note" id="fcsays"></div>
        </div>
      </ha-card>`;
    this._built = true;
  }

  _update() {
    const el = (id) => this.querySelector("#" + id);
    const id = this._config.plan;
    const state = id && this._hass && this._hass.states[id];
    const plan = (state && state.attributes) || {};
    const forecast = plan.forecast;
    const rows = (forecast && forecast.soc) || [];
    if (el("fcvs")) el("fcvs").textContent = "";
    if (!state) {
      this._socRoot = null;
      el("fcnow").textContent = "—";
      el("fclow").textContent = "";
      el("fcchart").innerHTML = "";
      el("fclegend").textContent = "";
      el("fcsays").textContent = "Plan-sensor niet ingesteld op deze kaart.";
      return;
    }
    if (rows.length < 2) {
      this._socRoot = null;
      el("fcnow").textContent = "—";
      el("fclow").textContent = "";
      el("fcchart").innerHTML = "";
      el("fclegend").textContent = "";
      el("fcsays").textContent =
        "Nog geen verwachting: die komt zodra er prijzen zijn en de tijd van leeg tot vol gemeten is.";
      return;
    }
    // the packs as they are, when the integration says so; the first slot
    // of the forecast from one that does not
    const actual = forecast.actual_soc != null ? forecast.actual_soc : rows[0].soc;
    el("fcnow").textContent = Math.round(actual) + " %";
    const more = forecast.expected_entity;
    el("fcnow").className = "big" + (more ? " link" : "");
    el("fcnow").onclick = more ? () => socMoreInfo(this, more) : null;
    const versus = socVersus(forecast.actual_soc, forecast.expected_now);
    el("fcvs").textContent = versus
      ? "Verwacht was " + Math.round(forecast.expected_now) + " % (" +
        (forecast.expected_lead_hours || 3) + " uur eerder): " + versus + "."
      : "";
    el("fclow").textContent = forecast.lowest
      ? "laagste " + Math.round(forecast.lowest.soc) + " % om " +
        hhmm(forecast.lowest.at || forecast.lowest.start)
      : "";
    const minimum = Number(plan.buy_ceiling_min) || 0;
    mountSocChart(this, el("fcchart"), plan, Number(this._config.height) || 160);
    const legend = [];
    if (forecast.peak) legend.push("rood: piek");
    if ((forecast.hold_hours || []).length) legend.push("oranje: bewaart voor de piek");
    if (minimum > 0) legend.push("stippellijn: minimum " + Math.round(minimum) + " %");
    legend.push("doorgetrokken: gemeten, gestreept: verwacht");
    if ((forecast.expected || []).length) {
      legend.push("grijs gestippeld: " + (forecast.expected_lead_hours || 3) + " uur eerder verwacht");
    }
    if (forecast.empty_at) legend.push("rode stip: leeg");
    el("fclegend").textContent = legend.join(" · ");
    el("fcsays").textContent = holdSays(forecast);
  }
}

defineCard("battery-management-forecast-card", BatteryManagementForecastCard, {
  type: "battery-management-forecast-card",
  name: "Battery Management Verwachting",
  description:
    "How full the packs are expected to be over the next 24 hours, with the peak and what is kept for it.",
  preview: false,
});

/**
 * Euros, Dutch style: a comma for the decimals, and the sign in front of the
 * symbol so a loss reads as one.
 */
const euro = (value, decimals = 2) => {
  if (value === null || value === undefined || isNaN(value)) return "—";
  const text = Math.abs(value).toFixed(decimals).replace(".", ",");
  return (value < 0 ? "−€" : "€") + text;
};

/** Years, one decimal, Dutch style. */
const years = (value) =>
  value === null || value === undefined ? "—" : value.toFixed(1).replace(".", ",");

/** What each trade status means, as one headline. */
const TRADE_HEADLINE = {
  selling: "Verkoopt nu aan het net",
  would_sell: "Zou nu verkopen (schaduw: stuurt niets aan)",
  // not "wacht op een piek die loont": the reason line says what it is
  // waiting for, and at the sell floor there is no peak that would help
  waiting: "Verkoopt nu niet",
  off: "Slim handelen staat uit",
  not_dynamic: "Verkoopt alleen in de modus Dynamisch",
};

/**
 * Why it is not selling, in words that say what to do about it.
 *
 * Only the reasons that need the owner are worded as an instruction. "Too
 * little margin" is the normal state of most hours and must not read as a
 * fault.
 */
const TRADE_WHY = {
  no_battery_price:
    "Vul de aanschafprijs van de accu's in bij Instellen → Slim handelen. " +
    "Zonder die prijs is de slijtage onbekend en verkoopt hij nooit.",
  no_capacity:
    "De capaciteit is nog niet bekend: meet eerst de tijd van leeg tot vol, " +
    "anders is de slijtage per kWh niet uit te rekenen.",
  no_export_value:
    "Geen marktprijs beschikbaar. Met een prijssensor van buiten werkt alleen een vaste vergoeding.",
  no_refill_price: "Nog geen prijzen voor de komende uren, dus terugkopen is niet uit te rekenen.",
  margin_too_small: "Te weinig winst om te verkopen.",
  at_sell_floor: "Niets (meer) te verkopen: een accu staat op \"Verkopen tot\".",
  later:
    "Verkopen loont nu, maar later vandaag levert het meer op. " +
    "Daar bewaart hij de lading voor — zie het plan van vandaag.",
};

/**
 * The reason, with its numbers where it has them.
 *
 * "Te weinig winst" alone left the owner working out how far off it was;
 * the margin and the threshold are on the sensor, so they go in the sentence.
 */
function whySays(attrs) {
  const why = attrs.why;
  if (why === "margin_too_small" && attrs.margin_eur_kwh != null) {
    return (
      "Te weinig winst: " + euro(attrs.margin_eur_kwh, 3) + " per kWh, minimaal " +
      euro(attrs.min_margin_eur_kwh, 2) + " nodig."
    );
  }
  if (why === "at_sell_floor" && attrs.sell_floor != null) {
    return (
      "Niets (meer) te verkopen: een accu staat op " + Math.round(attrs.sell_floor) +
      " % (\"Verkopen tot\")."
    );
  }
  return TRADE_WHY[why] || why || "";
}

/**
 * The sum behind "sell or not", one line per part, as a receipt.
 *
 * It used to be one formula - "Opbrengst €0,437 − terugkopen €0,190 ÷ 0,88 −
 * slijtage €0,030 = €0,191" - correct, and read by nobody. Each line now says
 * what it is in words, the refill already includes its loss, and the profit
 * stands at the bottom beside what it has to reach.
 *
 * Returns null when there is nothing to show - trading off, or an input
 * missing - so the card can say *why* instead of printing a row of dashes.
 */
function tradeSum(attrs) {
  const v = attrs.export_value_eur_kwh;
  const r = attrs.refill_eur_kwh;
  const w = attrs.wear_eur_kwh;
  if (v === null || v === undefined || r === null || r === undefined ||
      w === null || w === undefined) {
    return null;
  }
  // Where the refill comes from, when the sun has a share in it: "terugkopen"
  // alone would read as a grid purchase at a price no grid hour has.
  const share = attrs.refill_solar_share;
  // measured since 1 November; an older integration only knows the 12 %
  const trip = attrs.round_trip || 0.88;
  const loss = Math.round((1 - trip) * 100) + " % verlies";
  const refill =
    share > 0
      ? "Terugvullen (" + Math.round(share * 100) + " % zon, incl. " + loss + ")"
      : "Terugkopen (incl. " + loss + ")";
  return [
    ["Opbrengst per kWh", euro(v, 3)],
    [refill, euro(-r / trip, 3)],
    ["Slijtage accu's", euro(-w, 3)],
    ["Winst per kWh (minimaal " + euro(attrs.min_margin_eur_kwh, 2) + ")", euro(attrs.margin_eur_kwh, 3)],
  ];
}

/** Saldering, in one line: whether the tax still comes back, and until when. */
function salderingSays(attrs) {
  const until = attrs.saldering_until
    ? new Date(attrs.saldering_until + "T00:00:00").toLocaleDateString("nl-NL", {
        day: "numeric", month: "long", year: "numeric",
      })
    : "?";
  return attrs.saldering
    ? "Saldering tot " + until + ": de energiebelasting telt mee in wat terugleveren oplevert."
    : "Saldering is voorbij (sinds " + until + "): terugleveren levert alleen de vergoeding op.";
}

/**
 * The payback time, as the owner asked it, with how far to trust it.
 *
 * The sensor is unavailable until there is a purchase price and a day's
 * measurement, and an unavailable entity carries no attributes - so that case
 * is told from the state alone.
 */
function paybackSays(stateObj) {
  if (!stateObj) return { main: "Terugverdientijd-sensor niet gevonden.", note: "" };
  const p = stateObj.attributes || {};
  if (!p.known) {
    // Say which of the two it is waiting for, when the attributes can tell.
    // An install from before the sensor always published them still shows
    // it unavailable, with none - then both, as before.
    const note =
      p.battery_price_eur !== undefined && !(p.battery_price_eur > 0)
        ? "Vul de aanschafprijs van de accu's in bij Instellen → Slim handelen."
        : p.counted_days !== undefined
          ? "Eerst een dag meten: nu " + Math.round(p.counted_days * 24) +
            " van de 24 uur gemeten."
          : "Vul de aanschafprijs in en laat hem minstens een dag meten.";
    return { main: "Nog niet te zeggen.", note };
  }
  const without = p.years_without_saldering;
  const main =
    without === null || without === undefined
      ? "Zonder saldering verdient hij zich met deze besparing niet terug."
      : "Zonder saldering in " + years(without) + " jaar terugverdiend" +
        (p.years_with_saldering != null
          ? " (met saldering " + years(p.years_with_saldering) + " jaar)."
          : ".");
  const togo =
    p.years_to_go === null || p.years_to_go === undefined
      ? ""
      : p.years_to_go === 0
        ? "Al terugverdiend. "
        : "Vanaf nu nog " + years(p.years_to_go) + " jaar te gaan. ";
  const days = Math.round(p.counted_days || 0);
  const trust = p.reliable
    ? "Gemeten over " + days + " dagen; een jaar met winter valt lager uit dan een zomer."
    : "Gemeten over " + days + (days === 1 ? " dag" : " dagen") +
      " — nog te kort om op te bouwen.";
  return { main, note: togo + trust };
}

/**
 * Find the trade entities by what they carry rather than by their ids.
 *
 * Entity ids are generated from the names, and the names are translated, so
 * the same sensor is `…_payback` on one install and `…_terugverdientijd` on
 * another. What the attributes are called is fixed by the integration.
 */
function findTradeEntities(hass) {
  const found = {};
  for (const [id, st] of Object.entries((hass && hass.states) || {})) {
    const a = st.attributes || {};
    if (id.startsWith("select.") && Array.isArray(a.options) &&
        a.options.join() === "off,shadow,on") found.trade_mode = id;
    else if (!id.startsWith("sensor.")) continue;
    else if ("min_margin_eur_kwh" in a && "trade_mode" in a) found.trade = id;
    else if ("years_to_go" in a || /_(payback|payback_time|terugverdientijd)(_\d+)?$/.test(id))
      found.payback = id;
    else if ("saved_actual_eur" in a && a.period === "day") found.savings_today = id;
    else if ("saved_actual_eur" in a && a.period === "month") found.savings_month = id;
    else if ("saved_actual_eur" in a && !a.period) found.savings_total = id;
  }
  return found;
}

/**
 * Selling to the grid: the switch, and whether it pays right now.
 *
 * Built for the question the owner will ask on the first evening in shadow:
 * "would it have sold, and what for?" - so the sum is written out, not only
 * its answer, and every reason it does not sell says whether that is normal
 * or something to fix. It belongs beside the controls, on the battery
 * dashboard; what the packs have *saved* is a different question with its
 * own card, and on the owner's wish its own dashboard.
 */
class BatteryManagementTradeCard extends HTMLElement {
  setConfig(config) {
    if (!config) throw new Error("Invalid configuration");
    this._config = config;
    this._built = false;
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._built) this._build();
    this._update();
  }

  static getStubConfig(hass) {
    return { type: "custom:battery-management-trade-card", ...findTradeEntities(hass) };
  }

  getCardSize() {
    return 5;
  }

  _build() {
    const c = this._config;
    this.innerHTML =
      '<ha-card header="' + esc(c.title || "Slim handelen") + '">' +
      `<style>
          .trc { padding: 4px 16px 16px; }
          .trc .muted { color: var(--secondary-text-color); }
          .trc h4 { margin:14px 0 4px; font-size:.8em; font-weight:600;
                    text-transform:uppercase; letter-spacing:.04em;
                    color: var(--secondary-text-color); }
          .trc .head { font-size:1.15em; font-weight:600; }
          .trc .note { font-size:.86em; margin:4px 0 0; }
          .trc .modes { display:flex; gap:6px; margin:8px 0 2px; }
          .trc .modes button { flex:1 1 0; padding:6px 0; border-radius:8px;
                    border:1px solid var(--divider-color); cursor:pointer;
                    background: var(--card-background-color); color: inherit; font: inherit; }
          .trc .modes button.on { background: var(--primary-color); color:#fff;
                    border-color: var(--primary-color); }
          .trc .row { display:flex; justify-content:space-between; gap:12px;
                      padding:3px 0; font-variant-numeric: tabular-nums; }
          .trc .big { font-size:1.4em; font-weight:600; }
          .trc .row.total { border-top:1px solid var(--divider-color); margin-top:2px;
                    padding-top:4px; }
        </style>
        <div class="trc">
          <div class="head" id="trhead">—</div>
          <div class="modes" id="trmodes"></div>
          <div class="note" id="trsum"></div>
          <div class="muted note" id="trwhy"></div>
          <div class="muted note" id="trsal"></div>
          <div class="note" id="trsold"></div>
        </div>
      </ha-card>`;
    this._onClick = (ev) => {
      const target = ev && ev.target;
      const button = target && target.closest ? target.closest("[data-option]") : target;
      const option = button && button.dataset && button.dataset.option;
      const id = this._ids().trade_mode;
      if (!option || !id || !this._hass) return;
      this._hass.callService("select", "select_option", { entity_id: id, option });
    };
    if (typeof this.addEventListener === "function") {
      this.addEventListener("click", this._onClick);
    }
    this._built = true;
  }

  /** What the config names, with anything it leaves out found by attribute. */
  _ids() {
    return { ...findTradeEntities(this._hass), ...this._config };
  }

  _state(key) {
    const id = this._ids()[key];
    return id && this._hass && this._hass.states[id];
  }

  _update() {
    const el = (id) => this.querySelector("#" + id);
    const trade = this._state("trade");
    const attrs = (trade && trade.attributes) || {};

    el("trhead").textContent = trade
      ? TRADE_HEADLINE[trade.state] || stateLabel(this._hass, trade)
      : "Slim handelen-sensor niet gevonden";

    const select = this._state("trade_mode");
    el("trmodes").innerHTML = select
      ? (select.attributes.options || [])
          .map(
            (opt) =>
              '<button data-option="' + esc(opt) + '"' +
              (opt === select.state ? ' class="on"' : "") + ">" +
              esc(stateLabel(this._hass, select, opt)) + "</button>"
          )
          .join("")
      : "";

    const sum = trade && trade.state !== "off" && trade.state !== "not_dynamic"
      ? tradeSum(attrs)
      : null;
    el("trsum").innerHTML = sum
      ? sum
          .map(([label, value], i) =>
            '<div class="row' + (i === sum.length - 1 ? " total" : "") + '"><span>' +
            esc(label) + "</span><b>" + esc(value) + "</b></div>")
          .join("")
      : "";
    el("trwhy").textContent =
      trade && trade.state !== "off" && trade.state !== "not_dynamic" && attrs.why
        ? whySays(attrs)
        : "";
    el("trsal").textContent = trade ? salderingSays(attrs) : "";

    // Sold and shadow-sold today, only when there is something to say: a row
    // of noughts every evening it did not sell would bury the one that did.
    const today = (this._state("savings_today") || {}).attributes || {};
    const parts = [];
    if (today.traded_kwh > 0.005) {
      parts.push("Verkocht vandaag " + kwh(today.traded_kwh) + ", winst " + euro(today.traded_eur) + ".");
    }
    if (today.shadow_kwh > 0.005) {
      parts.push("Schaduw vandaag: zou " + kwh(today.shadow_kwh) + " verkocht hebben, winst " +
        euro(today.shadow_eur) + ".");
    }
    el("trsold").textContent = parts.join(" ");
  }
}

defineCard("battery-management-trade-card", BatteryManagementTradeCard, {
  type: "battery-management-trade-card",
  name: "Battery Management Trading",
  description:
    "Selling to the grid: Off / Shadow / On, and whether it pays right now.",
  preview: false,
});


/**
 * Green for money saved, red for money lost, nothing for nought.
 *
 * The owner's ask: "de cijfers groen als je geld bespaart en rood als je
 * verliest". Half a cent either way is still nought - a figure flickering
 * between colours at the start of every day would say nothing.
 */
const moneyTone = (value) =>
  value === null || value === undefined || isNaN(value) || Math.abs(value) < 0.005
    ? ""
    : value > 0
      ? "gain"
      : "loss";

/**
 * The figure the Anker app shows, beside the real saving.
 *
 * Asked for on 10 November: the app's "Inkomsten" stood well above the
 * saving here. It counts every kWh out of the packs at the price of the
 * moment and leaves out what charging them cost - over 8-10 November EUR 27
 * against about 5. Both are worth seeing; this says which is which. Empty
 * from an integration that does not count it yet.
 */
function grossSays(today, month, total) {
  const all = [today, month, total].map((a) => (a || {}).gross_eur);
  if (all.every((v) => v === undefined || v === null)) return "";
  const at = (v) => (v === undefined || v === null || isNaN(v) ? "—" : euro(v));
  return "Zoals de Anker-app telt (ontladen × stroomprijs, inkoop niet afgetrokken): vandaag " +
    at(all[0]) + ", deze maand " + at(all[1]) + ", sinds start " + at(all[2]) + ".";
}

/**
 * What the packs have saved, and when they will have paid for themselves.
 *
 * Its own card so it can have its own dashboard: this is looked at once a
 * week to see whether the packs are worth it, not every evening to see
 * whether they are selling.
 */
class BatteryManagementSavingsCard extends HTMLElement {
  setConfig(config) {
    if (!config) throw new Error("Invalid configuration");
    this._config = config;
    this._built = false;
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._built) this._build();
    this._update();
  }

  static getStubConfig(hass) {
    const found = findTradeEntities(hass);
    const config = { type: "custom:battery-management-savings-card" };
    for (const key of ["savings_today", "savings_month", "savings_total", "payback"]) {
      if (found[key]) config[key] = found[key];
    }
    return config;
  }

  getCardSize() {
    return 4;
  }

  _build() {
    const c = this._config;
    this.innerHTML =
      '<ha-card header="' + esc(c.title || "Besparing") + '">' +
      `<style>
          .svc { padding: 4px 16px 16px; }
          .svc .muted { color: var(--secondary-text-color); }
          .svc h4 { margin:14px 0 4px; font-size:.8em; font-weight:600;
                    text-transform:uppercase; letter-spacing:.04em;
                    color: var(--secondary-text-color); }
          .svc .tiles { display:flex; gap:10px; }
          .svc .tile { flex:1 1 0; border-radius:10px; padding:10px 12px;
                    background: var(--secondary-background-color, #f2f2f2); }
          .svc .tile .n { font-size:1.5em; font-weight:600; line-height:1.2;
                    font-variant-numeric: tabular-nums; }
          .svc .tile .l { font-size:.8em; }
          .svc .gain { color: var(--success-color, #2e7d32); }
          .svc .loss { color: var(--error-color, #c62828); }
          .svc .note { font-size:.86em; margin:4px 0 0; }
        </style>
        <div class="svc">
          <div class="tiles">
            <div class="tile"><div class="n" id="svtoday">—</div><div class="l muted">vandaag</div></div>
            <div class="tile"><div class="n" id="svmonth">—</div><div class="l muted">deze maand</div></div>
            <div class="tile"><div class="n" id="svtotal">—</div><div class="l muted">sinds start</div></div>
          </div>
          <div class="muted note" id="svfooting"></div>
          <div class="muted note" id="svgross"></div>
          <h4>Terugverdientijd</h4>
          <div id="svpay">—</div>
          <div class="muted note" id="svpaynote"></div>
        </div>
      </ha-card>`;
    this._built = true;
  }

  _ids() {
    return { ...findTradeEntities(this._hass), ...this._config };
  }

  _state(key) {
    const id = this._ids()[key];
    return id && this._hass && this._hass.states[id];
  }

  _update() {
    const el = (id) => this.querySelector("#" + id);
    for (const [key, id] of [
      ["savings_today", "svtoday"],
      ["savings_month", "svmonth"],
      ["savings_total", "svtotal"],
    ]) {
      const st = this._state(key);
      const v = st ? parseFloat(st.state) : NaN;
      el(id).textContent = isNaN(v) ? "—" : euro(v);
      el(id).className = ("n " + moneyTone(v)).trim();
    }

    // Which footing the three figures are on - they change on the day
    // saldering ends, and a jump nobody explained reads as a fault.
    const total = (this._state("savings_total") || {}).attributes || {};
    el("svfooting").textContent =
      total.saldering === undefined
        ? ""
        : total.saldering
          ? "Gerekend met saldering: teruggeleverde stroom levert ook de energiebelasting op."
          : "Gerekend zonder saldering: teruggeleverde stroom levert alleen de vergoeding op.";

    el("svgross").textContent = grossSays(
      (this._state("savings_today") || {}).attributes,
      (this._state("savings_month") || {}).attributes,
      total,
    );

    const pay = paybackSays(this._state("payback"));
    el("svpay").textContent = pay.main;
    el("svpaynote").textContent = pay.note;
  }
}

defineCard("battery-management-savings-card", BatteryManagementSavingsCard, {
  type: "battery-management-savings-card",
  name: "Battery Management Savings",
  description:
    "What the packs have saved - green when they save, red when they lose - and the payback time.",
  preview: false,
});

/**
 * The AI assistant on one card (11 December): what it advises and why, what the
 * checks left out, when the packs charge and discharge, what it learned about
 * the house, the history of what it did - and a chat to ask it anything.
 *
 * "en een ha ai dashboard maken" / "ik wil ook een history zien wat de ai gedaan
 * heeft". Every entity is found by what it carries, not by its id: ids follow
 * the translated names and the area ("sensor.meterkast_battery_management_…").
 */
const AI_KNOBS = {
  minimum_charge: ["Minimaal laden", "%"],
  sell_floor: ["Verkopen tot", "%"],
  trade_margin: ["Minimale winst verkopen", "€/kWh"],
  price_margin: ["Prijsmarge inkopen", "€/kWh"],
  day_goal: ["Dagdoel", "kWh"],
};
const AI_ACTIONS = {
  advice: "advies", no_advice: "geen advies", refused: "geweigerd", error: "fout",
  owner_holds: "jouw aanpassing geldt nog", answered: "antwoord", set: "aangepast",
  cleared: "teruggezet", unchanged: "niets veranderd", nothing_to_clear: "niets om terug te zetten",
  asked_phone: "vraag op je telefoon", nothing: "niets uitzetten", ja: "ja, uit",
  nee: "nee", no_answer: "geen antwoord", switched_off: "uitgezet", restored: "teruggezet",
};
const AI_JOBS = { advice: "Adviseur", chat: "Chat", airco: "Airco's", download: "Download" };
const AI_STATES = {
  off: "Uit", ready: "Klaar", busy: "Bezig", downloading: "Model downloaden", error: "Fout",
  none: "Geen advies", shadow: "Schaduw (getoond, niet toegepast)", live: "Toegepast",
};
const AI_PLAN_COLOUR = {
  laadt: "#089408", levert: "var(--info-color, #039be5)", houdt: "var(--warning-color, #ff9800)",
  verkoopt: "#8e44ad", accu: "var(--disabled-text-color, #8a8a8a)",
};

function findAiEntities(hass) {
  const found = {};
  const states = (hass && hass.states) || {};
  for (const [id, st] of Object.entries(states)) {
    const a = (st && st.attributes) || {};
    if (!id.startsWith("sensor.")) continue;
    if ("bounds" in a && "effective" in a && "own" in a) found.advice = id;
    else if ("provider" in a && "airco_off" in a) found.assistant = id;
    else if ("presence_shared" in a) found.profile = id;
    else if ("blocks" in a && "text" in a) found.words = id;
    else if (Array.isArray(a.changes)) found.changes = id;
  }
  const reg = (hass && hass.entities) || {};
  for (const [id, entry] of Object.entries(reg)) {
    if (!entry || entry.platform !== "battery_management" || !states[id]) continue;
    if (id.startsWith("conversation.")) found.chat = id;
    else if (id.startsWith("switch.") && entry.translation_key === "ai_advice") found.apply = id;
    else if (id.startsWith("button.") && entry.translation_key === "ai_ask") found.ask = id;
    else if (id.startsWith("number.") && entry.translation_key === "soc_reserve") found.reserve = id;
  }
  // older frontends expose no registry: fall back on the ids
  for (const id of Object.keys(states)) {
    if (!found.chat && id.startsWith("conversation.") && id.includes("battery_management")) found.chat = id;
    if (!found.apply && id.startsWith("switch.") && /ai_advi(ce|es)_(applied|toepassen)/.test(id)) found.apply = id;
    if (!found.ask && id.startsWith("button.") && /(ask_ai_advice|ai_advies_nu)/.test(id)) found.ask = id;
    if (!found.reserve && id.startsWith("number.") && /soc_reserve$/.test(id)) found.reserve = id;
  }
  return found;
}

/** One knob's value as the owner reads it. */
function aiValue(knob, value) {
  const [, unit] = AI_KNOBS[knob] || [knob, ""];
  if (value === null || value === undefined) return "—";
  const number = Number(value);
  return unit === "€/kWh"
    ? `€ ${number.toFixed(2).replace(".", ",")}`
    : `${number.toLocaleString("nl-NL")} ${unit}`;
}

/** "13:05" from an ISO time, in the reader's own zone. */
function aiTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return "";
  return d.toLocaleTimeString("nl-NL", { hour: "2-digit", minute: "2-digit" });
}

/** How many history items and changes a page of the AI card shows. */
const AI_PAGE = 5;

/** One page of a list, newest first, with buttons to the next and previous. */
function aiPage(items, page, list) {
  const pages = Math.max(1, Math.ceil(items.length / AI_PAGE));
  const at = Math.min(Math.max(0, page || 0), pages - 1);
  const shown = items.slice(at * AI_PAGE, at * AI_PAGE + AI_PAGE);
  const pager = pages > 1
    ? `<div class="pager">` +
      `<button data-act="${list}-prev"${at === 0 ? " disabled" : ""}>‹ Nieuwer</button>` +
      `<span class="muted">${at + 1} / ${pages}</span>` +
      `<button data-act="${list}-next"${at === pages - 1 ? " disabled" : ""}>Ouder ›</button>` +
      `</div>`
    : "";
  return { shown, pager, at, pages };
}

/** A line of history: when, who, what, and why. */
function aiHistoryLine(item) {
  const job = AI_JOBS[item.job] || item.job || "";
  const what = AI_ACTIONS[item.action] || item.action || "";
  let line = `${item.time || ""} · ${job}: ${what}`;
  if (item.advice && typeof item.advice === "object") {
    line += " — " + Object.entries(item.advice)
      .map(([k, v]) => `${(AI_KNOBS[k] || [k])[0].toLowerCase()} ${aiValue(k, v)}`)
      .join(", ");
    if (item.until) line += ` tot ${aiTime(item.until)}`;
    if (item.job === "advice") line += item.applied ? " (toegepast)" : " (schaduw)";
  }
  if (item.chosen && item.chosen.length) line += " — " + item.chosen.join(", ");
  return line;
}

class BatteryManagementAiCard extends HTMLElement {
  setConfig(config) {
    if (!config) throw new Error("Invalid configuration");
    this._config = config;
    this._built = false;
    this._messages = [];
    this._conversation = null;
    this._pages = { history: 0, changes: 0 };
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._built) this._build();
    this._update();
  }

  static getStubConfig() {
    return { type: "custom:battery-management-ai-card" };
  }

  getCardSize() {
    return 12;
  }

  _ids() {
    return { ...findAiEntities(this._hass), ...this._config };
  }

  _state(key) {
    const id = this._ids()[key];
    return id && this._hass ? this._hass.states[id] : undefined;
  }

  _build() {
    const c = this._config;
    this.innerHTML =
      '<ha-card header="' + esc(c.title || "AI-assistent") + '">' +
      `<style>
          .aic { padding: 4px 16px 16px; }
          .aic .muted { color: var(--secondary-text-color); }
          .aic h4 { margin:16px 0 6px; font-size:.8em; font-weight:600;
                    text-transform:uppercase; letter-spacing:.04em;
                    color: var(--secondary-text-color); }
          .aic .head { font-size:1.1em; font-weight:600; }
          .aic .note { font-size:.88em; margin:4px 0 0; }
          .aic .row { display:flex; justify-content:space-between; gap:12px;
                      padding:3px 0; font-variant-numeric: tabular-nums; }
          .aic .row .new { font-weight:600; }
          .aic .row > span:first-child { white-space:nowrap; }
          .aic .drop { font-size:.85em; color: var(--secondary-text-color); margin:2px 0; }
          .aic .buttons { display:flex; gap:8px; margin:10px 0 2px; flex-wrap:wrap; }
          .aic button { padding:6px 12px; border-radius:8px; cursor:pointer; font: inherit;
                    border:1px solid var(--divider-color); background: var(--card-background-color);
                    color: inherit; }
          .aic button.on { background: var(--primary-color); color:#fff; border-color: var(--primary-color); }
          .aic .block { display:flex; gap:8px; align-items:baseline; padding:2px 0; font-size:.92em; }
          .aic .dot { width:10px; height:10px; border-radius:50%; flex:0 0 10px; margin-top:4px; }
          .aic .when { flex:0 0 auto; min-width:7.5em; font-variant-numeric: tabular-nums;
                    color: var(--secondary-text-color); }
          .aic .hist { font-size:.88em; padding:5px 0; border-bottom:1px solid var(--divider-color); }
          .aic .hist .why { color: var(--secondary-text-color); margin-top:2px; }
          .aic .pager { display:flex; justify-content:space-between; align-items:center;
                    gap:8px; margin-top:8px; font-size:.9em; }
          .aic .pager button[disabled] { opacity:.4; cursor:default; }
          .aic .warn { color: var(--warning-color, #b26a00); }
          .aic .warn:empty { display:none; }
          .aic .chat { border:1px solid var(--divider-color); border-radius:10px; padding:8px;
                    max-height: 320px; overflow-y:auto; }
          .aic .msg { margin:4px 0; padding:6px 10px; border-radius:10px; max-width:85%;
                    white-space:pre-wrap; }
          .aic .msg.me { margin-left:auto; background: var(--primary-color); color:#fff; }
          .aic .msg.ai { background: var(--secondary-background-color, rgba(127,127,127,.12)); }
          .aic .ask { display:flex; gap:8px; margin-top:8px; }
          .aic .ask input { flex:1 1 auto; padding:8px; border-radius:8px; font: inherit;
                    border:1px solid var(--divider-color); background: var(--card-background-color);
                    color: inherit; }
        </style>
        <div class="aic">
          <div class="head" id="aihead">—</div>
          <div class="muted note" id="aistatus"></div>
          <div class="note warn" id="aireserve"></div>
          <div class="buttons" id="aibuttons"></div>
          <h4>Advies</h4>
          <div id="aiadvice"></div>
          <h4>Wanneer laadt en ontlaadt de accu</h4>
          <div id="aiplan"></div>
          <h4>Wat hij over het huis geleerd heeft</h4>
          <div id="aiprofile"></div>
          <h4>Chat</h4>
          <div class="chat" id="aichat"></div>
          <div class="ask">
            <input id="aichatin" type="text" placeholder="Vraag iets, bijv. waarom laad je vannacht?">
            <button data-act="send">Stuur</button>
          </div>
          <h4>Geschiedenis</h4>
          <div id="aihistory"></div>
          <h4>Wijzigingen: wie paste wat aan</h4>
          <div id="aichanges"></div>
        </div>
      </ha-card>`;
    this._onClick = (ev) => {
      const target = ev && ev.target;
      const button = target && target.closest ? target.closest("[data-act]") : target;
      const act = button && button.dataset && button.dataset.act;
      if (act) this._act(act);
    };
    this._onKey = (ev) => {
      if (ev && ev.key === "Enter" && ev.target && ev.target.id === "aichatin") this._act("send");
    };
    if (typeof this.addEventListener === "function") {
      this.addEventListener("click", this._onClick);
      this.addEventListener("keydown", this._onKey);
    }
    this._built = true;
  }

  _act(act) {
    const ids = this._ids();
    const hass = this._hass;
    if (!hass) return;
    if (act === "ask" && ids.ask) hass.callService("button", "press", { entity_id: ids.ask });
    if (act === "apply" && ids.apply) {
      const on = (hass.states[ids.apply] || {}).state === "on";
      hass.callService("switch", on ? "turn_off" : "turn_on", { entity_id: ids.apply });
    }
    const paged = /^(history|changes)-(prev|next)$/.exec(act);
    if (paged) {
      this._pages[paged[1]] = (this._pages[paged[1]] || 0) + (paged[2] === "next" ? 1 : -1);
      this._update();
      return;
    }
    if (act === "send") {
      const input = this.querySelector("#aichatin");
      const text = input && String(input.value || "").trim();
      if (text) {
        input.value = "";
        return this.ask(text);
      }
    }
  }

  /** Put a question to the chat agent, as Assist would. */
  async ask(text) {
    const agent = this._ids().chat;
    this._messages.push({ who: "me", text });
    if (!agent || typeof this._hass.callWS !== "function") {
      this._messages.push({ who: "ai", text: "De AI-chat is (nog) niet beschikbaar. Staat er een verbinding ingesteld onder Configureren → AI-assistent?" });
      this._renderChat();
      return;
    }
    this._messages.push({ who: "ai", text: "…", pending: true });
    this._renderChat();
    let reply;
    try {
      const result = await this._hass.callWS({
        type: "conversation/process",
        text,
        agent_id: agent,
        conversation_id: this._conversation,
        language: this._hass.language || "nl",
      });
      this._conversation = result && result.conversation_id || this._conversation;
      const speech = result && result.response && result.response.speech;
      reply = (speech && speech.plain && speech.plain.speech) || "Geen antwoord.";
    } catch (err) {
      reply = `Dat lukte niet: ${err && err.message ? err.message : err}`;
    }
    this._messages = this._messages.filter((m) => !m.pending);
    this._messages.push({ who: "ai", text: reply });
    this._messages = this._messages.slice(-30);
    this._renderChat();
  }

  _renderChat() {
    const box = this.querySelector("#aichat");
    if (!box) return;
    box.innerHTML = this._messages.length
      ? this._messages.map((m) => `<div class="msg ${m.who}">${esc(m.text)}</div>`).join("")
      : '<div class="muted note">Vraag bijvoorbeeld: wanneer ontlaad je vandaag? Waarom adviseerde je dat? Zet minimaal laden tot morgen op 40%.</div>';
    if ("scrollTop" in box) box.scrollTop = box.scrollHeight || 0;
  }

  _update() {
    const el = (id) => this.querySelector("#" + id);
    const ids = this._ids();
    const assistant = this._state("assistant");
    const advice = this._state("advice");
    const a = (assistant && assistant.attributes) || {};
    const v = (advice && advice.attributes) || {};

    // who answers, and how it went
    el("aihead").textContent = assistant
      ? `${AI_STATES[assistant.state] || assistant.state}` +
        (a.provider && a.provider !== "none" ? ` · ${a.provider} · ${a.model || ""}` : "")
      : "Geen AI-assistent gevonden";
    const status = [];
    if (a.last_asked) status.push(`laatst gevraagd ${aiTime(a.last_asked)}` +
      (a.last_duration_s ? ` (${String(a.last_duration_s).replace(".", ",")} s)` : ""));
    if (a.last_error) status.push(`fout: ${a.last_error}`);
    if (a.download_progress !== null && a.download_progress !== undefined) status.push(`model downloaden ${a.download_progress}%`);
    el("aistatus").textContent = status.join(" · ");

    // the SoC reserve holds back in every hour, the peak too (12 December)
    const reserve = ids.reserve && this._hass.states[ids.reserve];
    const held = reserve ? Number(reserve.state) : 0;
    el("aireserve").textContent = held > 0
      ? `SoC-reserve ${held.toLocaleString("nl-NL")}%: daaronder ontlaadt de accu nooit, ook niet in de piek.`
      : "";

    const apply = ids.apply && this._hass.states[ids.apply];
    el("aibuttons").innerHTML =
      (ids.ask ? '<button data-act="ask">Vraag nu advies</button>' : "") +
      (apply ? `<button data-act="apply" class="${apply.state === "on" ? "on" : ""}">` +
        `AI-advies toepassen: ${apply.state === "on" ? "aan" : "uit"}</button>` : "");

    // the advice standing, beside the owner's own values
    let html = "";
    if (advice) {
      const values = v.values || {};
      html += `<div class="note"><b>${esc(AI_STATES[advice.state] || advice.state)}</b>` +
        (v.source === "chat" ? " — via de chat" : "") +
        (v.until ? ` · tot ${esc(aiTime(v.until))}` : "") + "</div>";
      for (const [knob, [name]] of Object.entries(AI_KNOBS)) {
        const own = (v.own || {})[knob];
        const advised = values[knob];
        if (advised === undefined && !Object.keys(values).length) continue;
        html += `<div class="row"><span>${esc(name)}</span><span>${esc(aiValue(knob, own))}` +
          (advised !== undefined ? ` → <span class="new">${esc(aiValue(knob, advised))}</span>` : "") +
          "</span></div>";
      }
      if (v.reason) html += `<div class="note">${esc(v.reason)}</div>`;
    }
    if (a.last_reason && (!advice || advice.state === "none")) {
      html += `<div class="note muted">Laatste antwoord: ${esc(a.last_reason)}</div>`;
    }
    for (const d of a.last_dropped || []) html += `<div class="drop">✕ ${esc(d)}</div>`;
    el("aiadvice").innerHTML = html || '<div class="muted note">Nog geen advies.</div>';

    // when the packs charge and discharge
    const words = this._state("words");
    const blocks = (words && words.attributes && words.attributes.blocks) || [];
    el("aiplan").innerHTML = blocks.length
      ? blocks.map((b) => {
          const colour = AI_PLAN_COLOUR[String(b.what).split(" ")[0]] || "var(--divider-color)";
          return `<div class="block"><span class="dot" style="background:${colour}"></span>` +
            `<span class="when">${b.day === "tomorrow" ? "morgen " : ""}${esc(b.from)}–${esc(b.to)}</span>` +
            `<span>${esc(b.what)}</span></div>`;
        }).join("")
      : '<div class="muted note">Nog geen plan.</div>';

    // what it learned
    const profile = this._state("profile");
    const p = (profile && profile.attributes) || {};
    let learned = "";
    if (p.presence) learned += `<div class="note">${esc(p.presence)}</div>`;
    if (p.airco) learned += `<div class="note">${esc(p.airco)}</div>`;
    const diary = Object.entries(p.diary || {}).reverse();
    for (const [day, entry] of diary) {
      const imp = (entry.import_kwh || {}).dear || 0;
      learned += `<div class="row"><span>${esc(day.slice(8, 10) + "-" + day.slice(5, 7))}</span>` +
        `<span>dure uren ${esc(Number(imp).toFixed(1).replace(".", ","))} kWh uit het net` +
        (entry.soc_at_dear !== null && entry.soc_at_dear !== undefined
          ? ` · accu bij begin ${esc(entry.soc_at_dear)}%, laagste ${esc(entry.lowest_in_dear)}%` : "") +
        "</span></div>";
    }
    el("aiprofile").innerHTML = learned || '<div class="muted note">Nog niets geleerd: dat begint de eerste nacht.</div>';

    // what it did, five to a page
    const history = aiPage((a.history || []).slice().reverse(), this._pages.history, "history");
    this._pages.history = history.at;
    el("aihistory").innerHTML = history.shown.length
      ? history.shown.map((h) =>
          `<div class="hist"><div>${esc(aiHistoryLine(h))}</div>` +
          (h.question ? `<div class="why">Jij: ${esc(h.question)}</div>` : "") +
          (h.reply ? `<div class="why">AI: ${esc(h.reply)}</div>` : "") +
          (h.reason && !h.reply ? `<div class="why">${esc(h.reason)}</div>` : "") +
          (h.dropped || []).map((d) => `<div class="why">✕ ${esc(d)}</div>`).join("") +
          (h.kept ? `<div class="why">↺ ${esc(h.kept)}</div>` : "") +
          (h.error ? `<div class="why">fout: ${esc(h.error)}</div>` : "") +
          "</div>").join("") + history.pager
      : '<div class="muted note">Nog niets gedaan.</div>';

    // who changed which setting
    const changes = this._state("changes");
    const list = aiPage(
      ((changes && changes.attributes && changes.attributes.changes) || []).slice().reverse(),
      this._pages.changes, "changes");
    this._pages.changes = list.at;
    el("aichanges").innerHTML = list.shown.length
      ? list.shown.map((c) => `<div class="hist"><div>${esc(c.said || "")}</div></div>`).join("") +
        list.pager
      : '<div class="muted note">Nog geen wijzigingen vastgelegd.</div>';

    if (!this._chatShown) {
      this._renderChat();
      this._chatShown = true;
    }
  }
}

defineCard("battery-management-ai-card", BatteryManagementAiCard, {
  type: "battery-management-ai-card",
  name: "Battery Management AI",
  description:
    "The AI assistant: its advice and why, when the packs charge and discharge, what it learned, its history, and a chat.",
  preview: false,
});

/**
 * One line that answers "did this arrive in time, and did it work".
 *
 * Also left on `window.batteryManagementCardBoot`, so it can be read back
 * afterwards rather than caught in the moment.
 */
window.batteryManagementCardBoot = {
  ...BOOT,
  finishedAt: typeof performance !== "undefined" ? Math.round(performance.now()) : -1,
  readyStateAtEnd: typeof document !== "undefined" ? document.readyState : "?",
  defined: [
    "battery-management-card",
    "battery-management-prices-card",
    "battery-management-plan-card",
    "battery-management-trade-card",
    "battery-management-savings-card",
    "battery-management-ai-card",
  ].filter((tag) => !!customElements.get(tag)),
  advertised: (window.customCards || [])
    .map((c) => c.type)
    .filter((type) => String(type).startsWith("battery-management")),
};
console.info(
  "%c BATTERY-MANAGEMENT-CARD %c %s | readyState %s -> %s | defined %s | %s ",
  "background:#039be5;color:#fff",
  "",
  window.batteryManagementCardBoot.loadedAs,
  BOOT.readyState,
  window.batteryManagementCardBoot.readyStateAtEnd,
  window.batteryManagementCardBoot.defined.length,
  (BOOT.failed || []).join("; ") || "no define errors"
);

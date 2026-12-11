// The AI card (11 December): "en een ha ai dashboard maken" and "ik wil ook een
// history zien wat de ai gedaan heeft". Its advice beside the owner's values,
// what the checks left out, when the packs charge and discharge, what it
// learned, the history - and a chat through Home Assistant's own conversation
// API. Every entity is found by what it carries, never by its id.
import { readFileSync } from "node:fs";
process.env.TZ = "Europe/Amsterdam";
const src = readFileSync(
  "custom_components/battery_management/www/battery-management-card.js",
  "utf8"
);
globalThis.window = globalThis;
const _defined = new Map();
globalThis.customElements = {
  define: (tag, cls) => _defined.set(tag, cls),
  get: (tag) => _defined.get(tag),
};
globalThis.HTMLElement = class {};
globalThis.console.info = () => {};

let fails = 0;
const check = (name, cond, got) => {
  if (!cond) { console.log("FAIL", name, JSON.stringify(got)); fails++; }
  else console.log("ok  ", name);
};

const { findAiEntities, aiHistoryLine, aiValue } = new Function(
  src + ";return {findAiEntities, aiHistoryLine, aiValue};"
)();
const Ai = _defined.get("battery-management-ai-card");
check("the card is registered", !!Ai, [..._defined.keys()]);
check("and advertised in the picker",
  (globalThis.customCards || []).some((c) => c.type === "battery-management-ai-card"),
  globalThis.customCards);

// --- a DOM just big enough for the card to write into ---------------------
let nodes = new Map();
function fakeCard() {
  const card = new Ai();
  Object.defineProperty(card, "innerHTML", {
    set(html) { this._html = html; },
    get() { return this._html || ""; },
    configurable: true,
  });
  card.querySelector = (sel) => {
    const id = sel.replace("#", "");
    if (!nodes.has(id)) nodes.set(id, { textContent: "", innerHTML: "", value: "" });
    return nodes.get(id);
  };
  return card;
}
const text = (id) => (nodes.get(id) || {}).textContent || "";
const html = (id) => (nodes.get(id) || {}).innerHTML || "";

const ADVICE = {
  apply: false,
  values: { day_goal: 15, minimum_charge: 20 },
  reason: "De accu schiet niet tekort in de dure uren en inkopen loont niet.",
  source: "ai",
  until: "2026-12-10T21:05:00+00:00",
  own: { price_margin: 0.01, trade_margin: 0.01, sell_floor: 50, minimum_charge: 25, day_goal: 20 },
  effective: { price_margin: 0.01, trade_margin: 0.01, sell_floor: 50, minimum_charge: 25, day_goal: 20 },
  bounds: { day_goal: [0, 60] },
};
const ASSISTANT = {
  provider: "ollama", model: "qwen2.5:14b-instruct", adviser: true, airco: true,
  last_asked: "2026-12-10T11:05:00+00:00", last_duration_s: 7.6,
  last_reason: "Inkopen loont niet.", last_error: null, download_progress: null,
  last_dropped: ["minimum_charge 30 weggelaten: dat is meer_inkopen, en de bedoeling was minder_inkopen"],
  airco_off: [], airco_question: null,
  history: [
    { time: "10-12 11:05", job: "advice", action: "advice", advice: { day_goal: 15 },
      until: "2026-12-10T21:05:00+00:00", applied: false, reason: "Inkopen loont niet." },
    { time: "10-12 12:30", job: "chat", action: "set", advice: { minimum_charge: 40 },
      until: "2026-12-10T18:30:00+00:00", question: "Zet minimaal laden op 40%",
      reply: "Aangepast tot 19:30: minimaal laden 40." },
  ],
};
const WORDS = {
  text: "12:00-16:00 houdt vast voor de piek van 17:00",
  blocks: [
    { day: "today", from: "12:00", to: "16:00", what: "houdt vast voor de piek van 17:00 (het net levert het huis)", price: 0.34 },
    { day: "today", from: "16:00", to: "20:00", what: "levert aan het huis", price: 0.38 },
    { day: "tomorrow", from: "03:00", to: "05:00", what: "laadt van het net", price: 0.30 },
  ],
};
const PROFILE = {
  presence: "Wanneer er iemand thuis is (uit 28 dagen geschiedenis): Doordeweeks: 09-17 u meestal niemand thuis.",
  presence_shared: true,
  airco: "Hoe lang de airco aan staat tegen de buitentemperatuur ...",
  diary: { "2026-12-09": { import_kwh: { dear: 0.3 }, soc_at_dear: 44, lowest_in_dear: 13 } },
};

function hassWith(overrides = {}) {
  const states = {
    "sensor.meterkast_battery_management_ai_advice": { state: "shadow", attributes: { ...ADVICE } },
    "sensor.meterkast_battery_management_ai_assistant": { state: "ready", attributes: { ...ASSISTANT } },
    "sensor.meterkast_battery_management_ai_house_profile": { state: "2026-12-10T03:20:00+00:00", attributes: { ...PROFILE } },
    "sensor.meterkast_battery_management_plan_in_words": { state: "houdt vast", attributes: { ...WORDS } },
    "switch.meterkast_battery_management_ai_advies_toepassen": { state: "off", attributes: {} },
    "button.meterkast_battery_management_ai_advies_nu_vragen": { state: "unknown", attributes: {} },
    "conversation.meterkast_battery_management_ai_chat": { state: "unknown", attributes: {} },
    ...overrides,
  };
  return {
    states,
    language: "nl",
    entities: {
      "switch.meterkast_battery_management_ai_advies_toepassen": { platform: "battery_management", translation_key: "ai_advice" },
      "button.meterkast_battery_management_ai_advies_nu_vragen": { platform: "battery_management", translation_key: "ai_ask" },
      "conversation.meterkast_battery_management_ai_chat": { platform: "battery_management", translation_key: "chat" },
    },
  };
}

function render(overrides) {
  nodes = new Map();
  const calls = [];
  const ws = [];
  const card = fakeCard();
  card.setConfig({ type: "custom:battery-management-ai-card" });
  card.hass = {
    ...hassWith(overrides),
    callService: (...args) => calls.push(args),
    callWS: async (msg) => {
      ws.push(msg);
      return { conversation_id: "conv-1",
               response: { speech: { plain: { speech: "Tot 20:00 levert de accu aan het huis." } } } };
    },
  };
  return { card, calls, ws };
}

// --- finding the entities ---------------------------------------------------
{
  const found = findAiEntities(hassWith());
  check("found by what they carry, whatever the area put in the ids", found.advice ===
    "sensor.meterkast_battery_management_ai_advice" && found.assistant ===
    "sensor.meterkast_battery_management_ai_assistant" && found.profile ===
    "sensor.meterkast_battery_management_ai_house_profile" && found.words ===
    "sensor.meterkast_battery_management_plan_in_words", found);
  check("the switch, the button and the chat agent through the registry",
    found.apply && found.ask && found.chat === "conversation.meterkast_battery_management_ai_chat", found);
}

// --- what it shows ----------------------------------------------------------
{
  const { card, calls } = render();
  check("who answers, and that it is ready",
    text("aihead") === "Klaar · ollama · qwen2.5:14b-instruct", text("aihead"));
  check("when it was last asked, and how long it took",
    text("aistatus").includes("laatst gevraagd") && text("aistatus").includes("7,6 s"), text("aistatus"));
  check("the advice beside the owner's own values",
    html("aiadvice").includes("Dagdoel") && html("aiadvice").includes("20 kWh") &&
    html("aiadvice").includes('<span class="new">15 kWh</span>') &&
    html("aiadvice").includes("Schaduw"), html("aiadvice"));
  check("what the checks left out", html("aiadvice").includes("✕ minimum_charge 30 weggelaten"), html("aiadvice"));
  check("when it charges and discharges, with tomorrow marked",
    html("aiplan").includes("levert aan het huis") && html("aiplan").includes("morgen 03:00–05:00") &&
    html("aiplan").includes("houdt vast voor de piek van 17:00"), html("aiplan"));
  check("what it learned, and the diary",
    html("aiprofile").includes("meestal niemand thuis") && html("aiprofile").includes("09-12") &&
    html("aiprofile").includes("accu bij begin 44%"), html("aiprofile"));
  check("the history, newest first, with the chat in it",
    html("aihistory").indexOf("Chat: aangepast") < html("aihistory").indexOf("Adviseur: advies") &&
    html("aihistory").includes("Jij: Zet minimaal laden op 40%") &&
    html("aihistory").includes("AI: Aangepast tot 19:30"), html("aihistory"));

  card._onClick({ target: { dataset: { act: "ask" } } });
  card._onClick({ target: { dataset: { act: "apply" } } });
  check("ask now presses the button",
    JSON.stringify(calls[0]) === JSON.stringify(["button", "press", { entity_id: "button.meterkast_battery_management_ai_advies_nu_vragen" }]), calls);
  check("the apply switch toggles",
    calls[1][0] === "switch" && calls[1][1] === "turn_on", calls);
}

// --- the chat ---------------------------------------------------------------
{
  const { card, ws } = render();
  card.querySelector("#aichatin").value = "Wanneer ontlaad je vandaag?";
  await card._act("send");
  check("a question goes to the agent through conversation/process",
    ws[0].type === "conversation/process" && ws[0].agent_id ===
    "conversation.meterkast_battery_management_ai_chat" && ws[0].text === "Wanneer ontlaad je vandaag?" &&
    ws[0].conversation_id === null, ws);
  check("the answer is shown, and the question emptied",
    html("aichat").includes("Tot 20:00 levert de accu aan het huis.") &&
    html("aichat").includes('class="msg me"') && nodes.get("aichatin").value === "", html("aichat"));
  await card.ask("En morgen?");
  check("the conversation continues where it was", ws[1].conversation_id === "conv-1", ws);
  check("the chat escapes what it shows", (() => {
    card._messages.push({ who: "me", text: "<b>x</b>" });
    card._renderChat();
    return html("aichat").includes("&lt;b&gt;x&lt;/b&gt;");
  })(), html("aichat"));
}

{
  const { card } = render({ "conversation.meterkast_battery_management_ai_chat": undefined });
  card.hass = { ...card._hass, entities: {}, states: Object.fromEntries(
    Object.entries(card._hass.states).filter(([id, s]) => s && !id.startsWith("conversation."))) };
  await card.ask("Hallo");
  check("without a chat agent it says so rather than hanging",
    html("aichat").includes("niet beschikbaar"), html("aichat"));
}

// --- the lines themselves ---------------------------------------------------
check("a history line says when, who, what, and until",
  aiHistoryLine({ time: "10-12 11:05", job: "advice", action: "advice", advice: { day_goal: 15 },
                  until: "2026-12-10T21:05:00+00:00", applied: false }) ===
  "10-12 11:05 · Adviseur: advies — dagdoel 15 kWh tot 22:05 (schaduw)",
  aiHistoryLine({ time: "10-12 11:05", job: "advice", action: "advice", advice: { day_goal: 15 },
                  until: "2026-12-10T21:05:00+00:00", applied: false }));
check("money as euros, with a comma", aiValue("price_margin", 0.03) === "€ 0,03", aiValue("price_margin", 0.03));

if (fails) {
  console.log(`${fails} failed`);
  process.exit(1);
}

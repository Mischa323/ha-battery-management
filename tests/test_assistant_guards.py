"""The algorithm checks the model (6 December).

The first real advice, at 20:44 on 6 December, wanted to "meer opladen in de
goedkope uren" and to do it raised the purchase margin - which buys LESS - and
the day goal, for a night where buying at 0.39 to save 0.41 loses money through
the round trip; and it expired at 02:43, before the cheap hours began. It also
filled in the owner's own values for the knobs it did not mean to turn.

A model is a suggestion, not an authority. These pin what is checked: the
direction of each knob against what the model says it wants, whether buying to
store pays at all, whether there are dear hours to hold for, and that an advice
lasts through the stretch it is about. And they replay that evening.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from custom_components.battery_management import coordinator as coordinator_module
from custom_components.battery_management.assistant import (
    Assistant,
    Provider,
    advice_until,
    vet_advice,
)
from custom_components.battery_management.const import CONF_AI_ADVISER, CONF_AI_PROVIDER

from .test_trade_sell import NOW, PRICE_SENSOR, trading  # noqa: F401

OWN = {"price_margin": 0.01, "trade_margin": 0.01, "sell_floor": 50.0,
       "minimum_charge": 25.0, "day_goal": 20.0}


def context(pays=True, windows=()):
    return {"buying": {"pays": pays}, "windows": list(windows)}


def window(role, start: datetime, end: datetime):
    return {"role": role, "day": "tomorrow", "from": f"{start:%H:%M}", "to": f"{end:%H:%M}",
            "avg_price": 0.4, "ends": end.isoformat()}


# -- each knob against what the model wants -------------------------------------------


def test_the_owners_own_value_is_no_advice():
    kept, notes = vet_advice({"sell_floor": 50, "trade_margin": 0.01}, ["minder_verkopen"],
                             OWN, context())

    assert kept == {} and notes == []


def test_a_knob_turned_against_the_intent_is_dropped():
    """20:44: 'meer opladen' - and the purchase margin up, which buys less."""
    kept, notes = vet_advice({"price_margin": 0.03}, ["meer_inkopen"], OWN, context())

    assert kept == {}
    assert notes == [
        "price_margin 0.03 weggelaten: dat is minder_inkopen, en de bedoeling was meer_inkopen"
    ]


def test_the_right_direction_stands():
    kept, _ = vet_advice({"price_margin": 0.0, "day_goal": 25}, ["meer_inkopen"], OWN, context())

    assert kept == {"price_margin": 0.0, "day_goal": 25.0}


def test_buying_more_is_dropped_when_it_does_not_pay():
    kept, notes = vet_advice({"day_goal": 25}, ["meer_inkopen"], OWN, context(pays=False))

    assert kept == {}
    assert notes == ["day_goal 25 weggelaten: meer inkopen loont niet"]


def test_buying_less_is_fine_whatever_it_pays():
    kept, _ = vet_advice({"day_goal": 10}, ["minder_inkopen"], OWN, context(pays=False))

    assert kept == {"day_goal": 10.0}


def test_minimum_charge_is_a_purchase_like_the_day_goal():
    """11 December: minimum charge is a level the packs are bought up to before
    the peak, whether or not it pays - not something held. Told it held energy,
    the model kept raising it to 30 while it meant to buy less."""
    # 8 December, 03:05: "minder inkopen", and minimum charge up to 30
    kept, notes = vet_advice({"minimum_charge": 30, "day_goal": 15}, ["minder_inkopen"],
                             OWN, context(pays=False))
    assert kept == {"day_goal": 15.0}
    assert notes == [
        "minimum_charge 30 weggelaten: dat is meer_inkopen, en de bedoeling was minder_inkopen"
    ]

    # 10 December: both down, buying less - both stand
    kept, notes = vet_advice({"minimum_charge": 20, "day_goal": 15}, ["minder_inkopen"],
                             OWN, context(pays=False))
    assert kept == {"minimum_charge": 20.0, "day_goal": 15.0} and notes == []


def test_raising_the_minimum_charge_needs_buying_to_pay():
    dropped, notes = vet_advice({"minimum_charge": 60}, ["meer_inkopen"], OWN, context(pays=False))
    kept, _ = vet_advice({"minimum_charge": 60}, ["meer_inkopen"], OWN, context(pays=True))

    assert dropped == {} and notes == ["minimum_charge 60 weggelaten: meer inkopen loont niet"]
    assert kept == {"minimum_charge": 60.0}


def test_holding_is_no_longer_an_intent():
    """There is no knob that only holds; an old answer asking for it turns nothing."""
    from custom_components.battery_management.assistant import ADVISER_FIELDS, INTENTS

    assert INTENTS == ("meer_inkopen", "minder_inkopen", "meer_verkopen", "minder_verkopen")
    (intents,) = [f for f in ADVISER_FIELDS if f.name == "intents"]
    assert intents.options == INTENTS


def test_selling_less_is_both_a_higher_floor_and_a_higher_margin():
    kept, _ = vet_advice({"sell_floor": 80, "trade_margin": 0.05}, ["minder_verkopen"],
                         OWN, context())

    assert kept == {"sell_floor": 80.0, "trade_margin": 0.05}


def test_without_an_intent_nothing_is_turned():
    kept, notes = vet_advice({"sell_floor": 80}, [], OWN, context())

    assert kept == {}
    assert "niet opgegeven" in notes[0]


# -- how long it holds ------------------------------------------------------------------


def test_an_advice_to_buy_lasts_through_the_cheap_hours():
    """20:44 asked for six hours: 02:43, before the cheap hours from 03:00."""
    now = datetime(2026, 12, 6, 19, 44, tzinfo=timezone.utc)
    cheap = window("cheap", now.replace(hour=2) + timedelta(days=1),
                   now.replace(hour=6, minute=0) + timedelta(days=1))

    until, note = advice_until({"day_goal": 25}, 6, context(windows=[cheap]), now)

    assert until == now.replace(hour=6, minute=0) + timedelta(days=1)
    assert note == "verlengd tot na het goedkope blok (06:00)"


def test_an_advice_to_sell_less_lasts_through_the_dear_hours():
    now = datetime(2026, 12, 6, 6, tzinfo=timezone.utc)
    dear = window("dear", now.replace(hour=15), now.replace(hour=18))

    until, _ = advice_until({"sell_floor": 80}, 2, context(windows=[dear]), now)

    assert until == now.replace(hour=18)


def test_an_advice_on_the_minimum_charge_lasts_through_the_cheap_hours():
    now = datetime(2026, 12, 6, 20, tzinfo=timezone.utc)
    cheap = window("cheap", now.replace(hour=2) + timedelta(days=1),
                   now.replace(hour=5) + timedelta(days=1))

    until, note = advice_until({"minimum_charge": 20}, 2, context(windows=[cheap]), now)

    assert until == now.replace(hour=5) + timedelta(days=1)
    assert note == "verlengd tot na het goedkope blok (05:00)"


def test_never_longer_than_a_day():
    now = datetime(2026, 12, 6, 6, tzinfo=timezone.utc)
    far = window("cheap", now + timedelta(hours=30), now + timedelta(hours=34))

    until, _ = advice_until({"day_goal": 25}, 6, context(windows=[far]), now)

    assert until == now + timedelta(hours=6)       # the stretch is beyond a day: not chased


def test_long_enough_already_is_left_alone():
    now = datetime(2026, 12, 6, 6, tzinfo=timezone.utc)
    dear = window("dear", now + timedelta(hours=1), now + timedelta(hours=3))

    until, note = advice_until({"sell_floor": 80}, 12, context(windows=[dear]), now)

    assert until == now + timedelta(hours=12) and note is None


# -- 6 December, 20:44, replayed ----------------------------------------------------------


#: the evening of 6 December as the trace has it, laid on the fixture's day
EVENING = datetime(2026, 8, 5, 19, 44, tzinfo=timezone.utc)


def december_prices(dear: float = 0.527) -> list[dict]:
    """Normal around 0.40-0.43, cheap 0.389 from 02:00 to 06:00, dear from 15:00."""
    midnight = EVENING.replace(hour=0, minute=0)
    rows = []
    for i in range(48):
        start = midnight + timedelta(hours=i)
        hour = start.hour
        if 2 <= hour < 6 and i >= 24:
            value = 0.389
        elif 15 <= hour < 18:
            value = dear
        else:
            value = 0.41 + 0.005 * (hour % 4)
        rows.append({"start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(),
                     "value": value})
    return rows


class Says(Provider):
    kind = "test"

    def __init__(self, answer) -> None:
        super().__init__(None, {})
        self.answer = answer
        self.asked = []

    async def async_generate(self, task, system, prompt, fields):
        self.asked.append(prompt)
        return self.answer


#: what the model answered at 20:44 - with the intent its reason states
ANSWER_2044 = {
    "advise": True,
    "intents": ["meer_inkopen"],
    "reason": "Er is een tekort van 15.79 kWh voor 13:00 en de prijzen zijn normaal tot "
              "13:00, dus proberen meer op te laden in de goedkope uren.",
    "hours": 6,
    "price_margin": 0.03, "trade_margin": 0.01, "sell_floor": 50,
    "minimum_charge": 25, "day_goal": 25,
}


def evening(trading, monkeypatch, tmp_path, dear: float = 0.527):
    system = trading()
    co = system.coordinator
    system.hass.states.set(PRICE_SENSOR, 0.41, {"raw_today": december_prices(dear)})
    monkeypatch.setattr(coordinator_module.dt_util, "utcnow", lambda: EVENING)
    # the round trip the packs measured that week: three quarters comes back
    co.round_trip_history = {f"2026-08-0{d}": {"round_trip": 0.77} for d in range(1, 5)}
    co._price_margin, co._trade_margin = 0.01, 0.01
    co.sell_floor, co.buy_ceiling_min, co.day_goal_kwh = 50, 25, 20
    entry = SimpleNamespace(entry_id="x", data={},
                            options={CONF_AI_PROVIDER: "ollama", CONF_AI_ADVISER: True})
    return system, entry


async def test_the_2044_advice_no_longer_gets_through(trading, monkeypatch, tmp_path):
    system, entry = evening(trading, monkeypatch, tmp_path)
    co = system.coordinator
    context = co.ai_context()
    assert context["buying"]["pays"] is False, context["buying"]["says"]
    assert "loont NIET" in context["buying"]["says"]

    helper = Assistant(system.hass, entry, co, provider=Says(ANSWER_2044),
                       logbook_dir=str(tmp_path))
    await helper.async_advise()

    assert co.advice_report()["state"] == "none"
    dropped = helper.report()["last_dropped"]
    assert any(d.startswith("price_margin 0.03 weggelaten: dat is minder_inkopen") for d in dropped)
    assert "day_goal 25 weggelaten: meer inkopen loont niet" in dropped
    # the three knobs it copied from the owner are not mentioned at all
    assert not any(k in " ".join(dropped) for k in ("trade_margin", "sell_floor", "minimum_charge"))

    (record,) = [json.loads(line) for f in tmp_path.iterdir() for line in f.read_text().splitlines()]
    assert record["job"] == "advice" and record["action"] == "no_advice"
    assert record["answer"]["price_margin"] == 0.03
    assert "Context van de accu" in record["question"]
    assert record["dropped"] == dropped


async def test_on_a_day_where_it_pays_the_day_goal_stands_and_lasts(trading, monkeypatch, tmp_path):
    """4 December peaked at 0.98: buying at night to store then pays, and the
    advice is stretched past the cheap hours it is about."""
    system, entry = evening(trading, monkeypatch, tmp_path, dear=0.98)
    co = system.coordinator
    # a house that needs more in the peak than the packs hold
    co.draw_profile = {h: 600.0 for h in range(24)} | {15: 15000.0, 16: 15000.0, 17: 15000.0}
    co.draw_profile_weekend = dict(co.draw_profile)
    assert co.ai_context()["buying"]["pays"] is True

    helper = Assistant(system.hass, entry, co, provider=Says(ANSWER_2044),
                       logbook_dir=str(tmp_path))
    await helper.async_advise()

    report = co.advice_report()
    assert report["values"] == {"day_goal": 25.0}          # the margin still not
    cheap_ends = next(w for w in co.ai_context()["windows"] if w["role"] == "cheap")["ends"]
    assert report["until"] == cheap_ends                    # not 02:43
    assert any("verlengd tot na het goedkope blok" in d for d in helper.report()["last_dropped"])


async def test_the_context_says_where_the_shortfall_falls(trading, monkeypatch, tmp_path):
    system, _ = evening(trading, monkeypatch, tmp_path)
    co = system.coordinator
    co.draw_profile = {h: 900.0 for h in range(24)}
    co.draw_profile_weekend = {}

    context = co.ai_context()

    assert set(context["short_kwh_by_role"]) == {"dear", "normal", "cheap"}
    first = context["hours"][0]
    assert first["house_kwh"] is not None and first["house_kwh"] > 0
    assert context["house"]["weekday_w_by_hour"][12] == 900
    roles = [w["role"] for w in context["windows"]]
    assert "cheap" in roles and "dear" in roles


@pytest.mark.parametrize("answer, action", [
    ({"advise": False, "intents": [], "reason": "gewone dag"}, "no_advice"),
    ({"advise": True, "intents": ["meer_verkopen"], "reason": "x", "sell_floor": 5}, "refused"),
])
async def test_every_answer_is_in_the_logbook(trading, monkeypatch, tmp_path, answer, action):
    system, entry = evening(trading, monkeypatch, tmp_path)
    full = {"hours": None, "price_margin": None, "trade_margin": None, "sell_floor": None,
            "minimum_charge": None, "day_goal": None, **answer}
    helper = Assistant(system.hass, entry, system.coordinator, provider=Says(full),
                       logbook_dir=str(tmp_path))

    await helper.async_advise()

    records = [json.loads(line) for f in tmp_path.iterdir() for line in f.read_text().splitlines()]
    assert [r["action"] for r in records] == [action]
    assert records[0]["provider"] == "test" and "duration_s" in records[0]


def morning_peak_prices() -> list[dict]:
    """Cheap 02:00-05:00, a dear morning peak 05:00-07:00, normal at 0.41 after."""
    midnight = EVENING.replace(hour=0, minute=0)
    rows = []
    for i in range(48):
        start = midnight + timedelta(hours=i)
        hour = start.hour
        value = (0.389 if 2 <= hour < 5 else 0.98 if 5 <= hour < 7 else 0.41) if i >= 24 else 0.41
        rows.append({"start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(),
                     "value": value})
    return rows


async def test_the_2120_advice_a_shortfall_in_normal_hours_buys_nothing(
    trading, monkeypatch, tmp_path
):
    """21:20, 6 December: 'een tekort van 15.62 kWh in normale uren', and the
    day goal up. The peak was dear enough to pass the old check, but the packs
    covered it; the shortfall was all at 0.41, and a kWh bought at 0.39 costs
    0.53 by the time it comes back out."""
    system, entry = evening(trading, monkeypatch, tmp_path)
    system.hass.states.set(PRICE_SENSOR, 0.41, {"raw_today": morning_peak_prices()})
    co = system.coordinator
    co.draw_profile = {h: 1500.0 for h in range(24)}
    co.draw_profile_weekend = dict(co.draw_profile)
    # without a day goal of its own: since 20 December the plan counts
    # tomorrow's goal purchase, which would fill the night's shortfall
    co.day_goal_kwh = 0.0
    context = co.ai_context()
    assert context["short_kwh_by_role"]["dear"] == 0.0
    assert context["short_kwh_by_role"]["normal"] > 10
    assert context["buying"]["pays"] is False
    assert "in de dure uren schiet hij niet tekort. Extra inkopen loont dus NIET." in (
        context["buying"]["says"]
    )

    answer = {**ANSWER_2044, "price_margin": None,
              "reason": "Er is een tekort van 15.62 kWh in normale uren en de accu is slechts "
                        "44% geladen. Het is goedkoper om nu in te kopen dan later."}
    helper = Assistant(system.hass, entry, co, provider=Says(answer), logbook_dir=str(tmp_path))
    await helper.async_advise()

    assert co.advice_report()["state"] == "none"
    assert helper.report()["last_dropped"] == ["day_goal 25 weggelaten: meer inkopen loont niet"]


async def test_nowhere_short_says_so(trading, monkeypatch, tmp_path):
    system, _ = evening(trading, monkeypatch, tmp_path, dear=0.98)
    co = system.coordinator
    co.draw_profile = {h: 300.0 for h in range(24)}
    co.draw_profile_weekend = dict(co.draw_profile)

    buying = co.ai_context()["buying"]

    assert buying["pays"] is False
    assert buying["says"].endswith("De accu schiet nergens tekort, dus extra inkopen loont NIET.")
    assert buying["short_worth_buying_kwh"] == 0



# -- an advice stands until it ends (20 December) -------------------------------


@pytest.mark.parametrize("answer", [
    # "meer inkopen", rightly dropped: nothing of the answer is left
    ANSWER_2044,
    # nothing to advise at all
    {"advise": False, "intents": [], "reason": "gewone dag", "hours": None,
     "price_margin": None, "trade_margin": None, "sell_floor": None,
     "minimum_charge": None, "day_goal": None},
])
async def test_an_answer_without_advice_leaves_the_standing_one(
    trading, monkeypatch, tmp_path, answer
):
    """19 December: the model leaned towards buying more one hour and less the
    next. Each time "meer inkopen" was dropped the advice standing was
    cleared, and the next hour set again - the day goal went 10 -> 20 -> 10
    twenty-two times, and the night of the 20th bought for 20. Now an advice
    stands until it ends or a new one replaces it."""
    system, entry = evening(trading, monkeypatch, tmp_path)
    co = system.coordinator
    await co.async_set_advice(
        {"day_goal": 10.0, "minimum_charge": 20.0}, reason="loont niet",
        until=EVENING + timedelta(hours=8), source="ai",
    )
    helper = Assistant(system.hass, entry, co, provider=Says(answer), logbook_dir=str(tmp_path))

    await helper.async_advise()

    report = co.advice_report()
    assert report["state"] != "none"
    assert report["values"] == {"day_goal": 10.0, "minimum_charge": 20.0}
    records = [json.loads(line) for f in tmp_path.iterdir() for line in f.read_text().splitlines()]
    assert records[-1]["action"] == "no_advice" and records[-1]["cleared"] is False
    assert records[-1]["kept"].startswith("het advies van 19:44 blijft staan tot 03:44")
    assert helper.report()["history"][-1]["kept"] == records[-1]["kept"]


async def test_a_new_advice_still_replaces_it(trading, monkeypatch, tmp_path):
    system, entry = evening(trading, monkeypatch, tmp_path, dear=0.98)
    co = system.coordinator
    co.draw_profile = {h: 600.0 for h in range(24)} | {15: 15000.0, 16: 15000.0, 17: 15000.0}
    co.draw_profile_weekend = dict(co.draw_profile)
    await co.async_set_advice({"day_goal": 10.0}, reason="eerder", source="ai",
                              until=EVENING + timedelta(hours=8))
    helper = Assistant(system.hass, entry, co, provider=Says(ANSWER_2044),
                       logbook_dir=str(tmp_path))

    await helper.async_advise()

    assert co.advice_report()["values"] == {"day_goal": 25.0}


async def test_without_one_standing_nothing_is_said_to_be_kept(trading, monkeypatch, tmp_path):
    system, entry = evening(trading, monkeypatch, tmp_path)
    helper = Assistant(system.hass, entry, system.coordinator, provider=Says(ANSWER_2044),
                       logbook_dir=str(tmp_path))

    await helper.async_advise()

    records = [json.loads(line) for f in tmp_path.iterdir() for line in f.read_text().splitlines()]
    assert "kept" not in records[-1]

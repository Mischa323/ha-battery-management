"""Advice from outside lies over five settings, within bounds, until it expires.

3 December: a local language model, run from Home Assistant, is to help on
dear days by turning a few knobs - what a purchase must clear, what a sale
must earn, how far selling may go, the minimum kept for the peak, the day
goal. The owner's own values stay as they are; an advice lies over them, and
only while "AI-advies toepassen" is on. Off, the advice is shadow: shown and
traced, nothing more. Every decision is still the algorithm's.

The sale at the peak is test_trade_sell's: 0.52 earned against a 0.15 refill,
a margin of about 0.32 - so a minimum profit of 0.20 still sells and one the
bounds do not allow is refused.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from custom_components.battery_management import coordinator as coordinator_module
from custom_components.battery_management.const import POLICY_TRADE_SELL

from .test_trade_sell import NOW, trading  # noqa: F401


def at(monkeypatch, moment):
    monkeypatch.setattr(coordinator_module.dt_util, "utcnow", lambda: moment)


async def test_an_advice_is_shadow_until_it_is_applied(trading):
    co = trading().coordinator
    co.sell_floor = 50

    report = await co.async_set_advice({"sell_floor": 70}, reason="dure avond")

    assert report["state"] == "shadow"
    assert report["values"] == {"sell_floor": 70.0}
    assert co.sell_floor == 50
    assert report["effective"]["sell_floor"] == 50


async def test_applied_it_moves_the_knob_and_leaves_the_owners_value(trading):
    co = trading().coordinator
    co.sell_floor = 50
    await co.async_set_ai_advice_live(True)

    report = await co.async_set_advice({"sell_floor": 70}, reason="dure avond")

    assert report["state"] == "live"
    assert co.sell_floor == 70
    assert co.own_value("sell_floor") == 50
    saved = co._state_to_save()
    assert saved["sell_floor"] == 50
    assert saved["advice"]["values"] == {"sell_floor": 70.0}


async def test_it_changes_what_the_algorithm_decides(trading):
    """The peak pays about 0.32 a kWh. A minimum profit of 0.20 still sells;
    in shadow nothing changes either way."""
    system = trading()
    co = system.coordinator
    co._trade_margin = 0.05
    await co.async_set_advice({"trade_margin": 0.20}, reason="test")
    await co._async_tick(None)
    assert co.active_policy == POLICY_TRADE_SELL

    await co.async_set_ai_advice_live(True)
    await co.async_set_advice({"sell_floor": 100}, reason="niets verkopen vandaag")
    await co._async_tick(None)

    assert co.active_policy != POLICY_TRADE_SELL
    assert co.trade_selling is False


async def test_the_bounds_are_held(trading):
    co = trading().coordinator

    with pytest.raises(ValueError):
        await co.async_set_advice({"sell_floor": 5}, reason="te laag")
    with pytest.raises(ValueError):
        await co.async_set_advice({"trade_margin": 0.5}, reason="te hoog")
    with pytest.raises(ValueError):
        await co.async_set_advice({"soc_reserve": 30}, reason="geen knop")
    with pytest.raises(ValueError):
        await co.async_set_advice({}, reason="niets")

    assert co.advice_report()["state"] == "none"


async def test_it_lasts_until_midnight_and_never_more_than_a_day(trading, monkeypatch):
    co = trading().coordinator

    report = await co.async_set_advice({"day_goal": 25}, reason="koud")
    assert report["until"].startswith((NOW + timedelta(days=1)).date().isoformat() + "T00:00")

    report = await co.async_set_advice(
        {"day_goal": 25}, reason="koud", until=NOW + timedelta(days=3)
    )
    assert report["until"] == (NOW + timedelta(hours=24)).isoformat()

    with pytest.raises(ValueError):
        await co.async_set_advice({"day_goal": 25}, reason="al voorbij", until=NOW)


async def test_it_expires_and_the_owners_value_holds_again(trading, monkeypatch):
    system = trading()
    co = system.coordinator
    co.buy_ceiling_min = 25
    await co.async_set_ai_advice_live(True)
    await co.async_set_advice(
        {"minimum_charge": 60}, reason="piek morgen", until=NOW + timedelta(hours=1)
    )
    assert co.buy_ceiling_min == 60

    at(monkeypatch, NOW + timedelta(hours=1, minutes=1))
    await co._async_tick(None)

    assert co.buy_ceiling_min == 25
    assert co.advice_report()["state"] == "none"
    assert co._advice is None


async def test_a_new_advice_replaces_the_last(trading):
    co = trading().coordinator
    await co.async_set_advice({"sell_floor": 70, "day_goal": 25}, reason="een")

    report = await co.async_set_advice({"price_margin": 0.03}, reason="twee")

    assert report["values"] == {"price_margin": 0.03}
    assert report["reason"] == "twee"


async def test_clearing_it_gives_the_owners_values_back(trading):
    co = trading().coordinator
    co.sell_floor = 50
    await co.async_set_ai_advice_live(True)
    await co.async_set_advice({"sell_floor": 80}, reason="test")

    await co.async_clear_advice()

    assert co.sell_floor == 50
    assert co.advice_report()["state"] == "none"


async def test_it_survives_a_restart_and_an_expired_one_does_not(trading, monkeypatch):
    system = trading()
    co = system.coordinator
    await co.async_set_ai_advice_live(True)
    await co.async_set_advice({"sell_floor": 80}, reason="test", until=NOW + timedelta(hours=2))
    stored = co._state_to_save()

    revived = trading().coordinator
    revived._store.data = stored
    await revived._async_restore()
    assert revived.ai_advice_live is True
    assert revived.sell_floor == 80

    again = trading().coordinator
    at(monkeypatch, NOW + timedelta(hours=3))
    again._store.data = stored
    await again._async_restore()
    assert again._advice is None


async def test_the_trace_says_what_is_advised_and_whether_it_is_applied(trading):
    co = trading().coordinator
    await co.async_set_advice({"sell_floor": 70, "trade_margin": 0.03}, reason="test")

    assert co.advice_text() == "shadow sell_floor=70 trade_margin=0.03"
    await co.async_set_ai_advice_live(True)
    assert co.advice_text() == "live sell_floor=70 trade_margin=0.03"


async def test_the_context_is_worked_out_for_a_small_model(trading):
    co = trading().coordinator

    context = co.ai_context()

    assert context["price_now"] is not None
    assert context["capacity_kwh"] == pytest.approx(28.0)
    assert context["hours"], "the hours ahead with their price"
    first = context["hours"][0]
    assert set(first) >= {"day", "hour", "price", "role", "buy", "sell", "hold"}
    assert set(context["knobs"]["bounds"]) == {
        "price_margin", "trade_margin", "sell_floor", "minimum_charge", "day_goal",
    }

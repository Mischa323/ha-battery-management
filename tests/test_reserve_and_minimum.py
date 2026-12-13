"""11-13 December: a raised SoC reserve, and a minimum that bought for nothing.

On 12 December the SoC reserve went up to about 60 %. From then on:

- the minimum still bought "tot het minimum van 25 %" - 1.7 kWh at EUR 0.343,
  all of it under the reserve, where nothing comes out in any hour;
- the packs stood still through the evening peak at 24 %, and the status
  said only "reserve bereikt", without the 60 % that did it;
- on 13 December, at 82 %, only some 6 kWh were usable and the plan said
  "accu leeg".

And on 11 December at 21:45, emptied at 21:12, the minimum bought the one
quarter before a 22:00 "peak" - 1.7 kWh at EUR 0.371 - which lifted the packs
to 11 %, under the 20 % from which they discharge again after empty. The latch
held all of it until the morning.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from custom_components.battery_management import coordinator as coordinator_module
from custom_components.battery_management.const import (
    CONF_DISCHARGE_RECOVERY,
    POLICY_MINIMUM_HOLD,
    POLICY_RECOVERING,
    POLICY_SOC_RESERVE,
)

from .conftest import GRID_SENSOR
from .test_save_for_peak import AFTERNOON_AT_040, house  # noqa: F401
from .test_trade_fill import afternoon, prices  # noqa: F401
from .test_trade_sell import trading  # noqa: F401


def floor_slots(co):
    slots = co._price_forecast()
    return co._floor_slots(slots, coordinator_module.dt_util.utcnow())


def latch(co):
    for name in co.recovering:
        co.recovering[name] = True


# -- the minimum under the reserve ---------------------------------------------


def test_the_minimum_buys_before_the_peak_as_before(house):
    """The control: 13:00, packs at 10 %, minimum 25 %, peak at 18:00."""
    co = house(soc=10.0).coordinator
    co.buy_ceiling_min = 25.0

    assert co._minimum_target() == 25.0
    assert floor_slots(co)


def test_a_minimum_under_the_reserve_buys_nothing(house):
    """12 December: the reserve at 60 %, the minimum at 25 % - everything the
    minimum buys sits under the reserve, out of reach in every hour."""
    co = house(soc=10.0).coordinator
    co.buy_ceiling_min = 25.0
    co.soc_reserve = 60.0

    assert co._minimum_target() is None
    assert floor_slots(co) == []


async def test_and_the_tick_does_not_buy_for_it(house):
    system = house(soc=10.0)
    co = system.coordinator
    co.buy_ceiling_min = 25.0
    co.soc_reserve = 60.0

    await co._async_tick(None)

    assert co.tick_log[-1]["buy_why"] != "minimum"
    assert "tot het minimum" not in co.tick_log[-1]["doing"]


def test_a_reserve_under_the_minimum_leaves_it_alone(house):
    co = house(soc=10.0).coordinator
    co.buy_ceiling_min = 25.0
    co.soc_reserve = 15.0

    assert co._minimum_target() == 25.0
    assert floor_slots(co)


# -- packs waiting to recover from empty --------------------------------------


def test_after_empty_it_buys_to_where_the_packs_are_let_out(house):
    """Floor 15 % (the reserve), 15 points to recover: out again from 30 %.
    Bought to the 25 % minimum, nothing would come out in the peak."""
    co = house(soc=8.0).coordinator
    co.buy_ceiling_min = 25.0
    co.soc_reserve = 15.0
    co._discharge_recovery = 15.0
    latch(co)

    assert co._minimum_target() == 30.0
    assert floor_slots(co)


@pytest.fixture
def quarter_before(house):
    """13:00, the peak from 14:00: one hour to buy in before it."""

    def _build(soc=5.0):
        system = house(
            soc=soc, cheap=(), ordinary=0.42, peak=(14, 15, 16, 17), peak_at=0.45,
            overrides={13: 0.40},
        )
        co = system.coordinator
        co.buy_ceiling_min = 25.0
        co._discharge_recovery = 15.0
        # 10 hours from empty to full: 15 points take 90 minutes
        co._full_charge_minutes = 600
        return system

    return _build


def test_a_purchase_too_short_to_let_the_packs_out_is_not_made(quarter_before):
    """11 December, 21:45: one slot before the peak, and it cannot lift the
    packs from 5 % to the 20 % they are let out from."""
    co = quarter_before().coordinator
    latch(co)

    assert floor_slots(co) == []


def test_without_the_latch_the_same_slot_still_buys(quarter_before):
    """Not recovering, every point above the floor comes out in the peak, so
    the part the slot can reach is still worth having."""
    co = quarter_before().coordinator

    assert floor_slots(co)


def test_a_slot_long_enough_to_get_there_still_buys(quarter_before):
    co = quarter_before().coordinator
    co._full_charge_minutes = 240      # 15 points in 36 minutes
    latch(co)

    assert floor_slots(co)


def test_a_waiting_pack_does_not_say_it_keeps_the_minimum(house):
    """11 December, 22:00-04:00: "houdt het minimum van 25 % vast" at 10-11 %,
    six hours long, when what held the packs was "na leeg"."""
    system = house(soc=24.0, draw=100.0)
    co = system.coordinator
    co.buy_ceiling_min = 25.0
    online = {cfg.name: co._unit_snapshot(cfg) for cfg in co._units}

    assert co._minimum_holds(online)            # the November case, unchanged

    latch(co)
    co._discharge_recovery = 25.0

    assert not co._minimum_holds(online)


# -- saying it -----------------------------------------------------------------


async def test_the_reserve_is_named_with_its_value(build_system):
    system = build_system(grid=500, units=(("093", 30.0), ("052", 25.0)))
    system.coordinator.soc_reserve = 30.0

    await system.coordinator._async_tick(None)

    assert system.coordinator.active_policy == POLICY_SOC_RESERVE
    assert "SoC-reserve van 30 % bereikt" in system.coordinator.tick_log[-1]["doing"]


async def test_after_empty_it_says_from_where_it_goes_again(build_system):
    system = build_system(
        grid=800, units=(("093", 5.0), ("052", 5.0)), **{CONF_DISCHARGE_RECOVERY: 15}
    )
    await system.coordinator._async_tick(None)
    system.hass.states.set(system.soc(0), 11.0)
    system.hass.states.set(system.soc(1), 11.0)

    await system.coordinator._async_tick(None)

    assert system.coordinator.active_policy == POLICY_RECOVERING
    assert "na leeg: ontlaadt pas weer vanaf 20 %" in system.coordinator.tick_log[-1]["doing"]


def test_the_plan_names_the_reserve(house):
    """13 December: "accu leeg" at 82 %, with the reserve at 60."""
    system = house(soc=30.0)
    co = system.coordinator
    co.soc_reserve = 60.0

    words = co.plan_words()["text"]

    assert "accu op de SoC-reserve van 60 %: het net levert het huis" in words
    assert "accu leeg" not in words


def test_without_a_reserve_it_is_still_empty(house):
    co = house(soc=5.0).coordinator

    assert "accu leeg: het net levert het huis" in co.plan_words()["text"]


def test_the_assistant_sees_the_reserve(house):
    co = house(soc=30.0).coordinator
    co.soc_reserve = 60.0

    assert co.ai_context()["soc_reserve_pct"] == 60.0


# -- the verdict on buying ------------------------------------------------------


def test_a_shortfall_in_the_peak_is_named_and_still_does_not_pay(trading):
    """12 December, 02:05: 8.3 kWh short in the dear evening hours, at 0.38,
    and the context said "de dure uren haalt hij al". The model read that as
    no shortfall in the peak, eight hours running. The verdict was right -
    a kWh bought at 0.33 costs 0.45 by the time it comes back out - the
    words were not."""
    co = trading().coordinator
    co.round_trip_history = {f"2026-08-0{d}": {"round_trip": 0.784} for d in range(1, 5)}
    start = datetime(2026, 12, 12, 1, tzinfo=timezone.utc)

    def hour(h, price, role, short):
        return {"start": start + timedelta(hours=h), "day": "today", "hour": f"{h + 2:02d}:00",
                "price": price, "role": role, "short_kwh": short}

    rows = [
        hour(3, 0.327, "cheap", 0.0),
        hour(14, 0.382, "dear", 1.61),
        hour(15, 0.383, "dear", 2.8),
        hour(16, 0.381, "dear", 3.87),
        hour(18, 0.350, "normal", 2.49),
    ]

    out = co._buying_conclusion(rows)

    assert out["pays"] is False
    assert "8.3 kWh tekort in de dure uren (vanaf vandaag 16:00)" in out["says"]
    assert "haalt hij al" not in out["says"]
    assert out["says"].endswith("Extra inkopen loont dus NIET.")

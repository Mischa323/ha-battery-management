"""Tomorrow's day goal, counted before tomorrow's peak (20 December).

19 December: the packs at 50 % stood still all day and through the evening
peak at EUR 0.32, "bewaart voor de piek van morgen" - the next day's at 0.39.
That night the day goal bought them up to 93 % all the same: it is bought
whatever the margin says. So full were they on the 20th that they ran in the
normal hours at noon to make room, and stood still again in the evening peak
for the 21st. The plan did not see tomorrow's goal until midnight; now it
counts it, and tomorrow's peak sees the night's purchase in front of it.
"""
from __future__ import annotations

from custom_components.battery_management import coordinator as coordinator_module

from .test_save_for_peak import house  # noqa: F401
from .test_trade_fill import afternoon, prices  # noqa: F401
from .test_trade_sell import trading  # noqa: F401

#: 13:00. Today 0.29, its evening 17-21 at 0.32; tomorrow a night at 0.31 -
#: too dear to store for 0.39 - its peak 08-12 at 0.39, 0.33 after
DECEMBER_19 = dict(
    cheap=(), peak=(), ordinary=0.29,
    overrides={
        **{h: 0.32 for h in (17, 18, 19, 20)},
        **{24 + h: 0.31 for h in range(0, 8)},
        **{24 + h: 0.39 for h in range(8, 12)},
        **{24 + h: 0.33 for h in range(12, 24)},
    },
)


def setup(house, goal):
    system = house(soc=50.0, **DECEMBER_19)
    co = system.coordinator
    co.day_goal_kwh = goal
    co.goal_done_kwh = lambda: goal         # today's is in already
    return co


def holds(co):
    slots = co._price_forecast()
    return co.peak_holds(slots, coordinator_module.dt_util.utcnow())


def tomorrow_buys(co):
    slots = co._price_forecast()
    now = coordinator_module.dt_util.utcnow()
    cut = now.replace(hour=0, minute=0) + coordinator_module.timedelta(days=1)
    return [s for s in co._buy_slots(slots, now) if s.start >= cut]


def test_without_a_goal_the_packs_keep_for_tomorrows_peak(house):
    """The control: nothing refills them before tomorrow's peak, so they keep
    today's charge for it - as before."""
    co = setup(house, goal=0.0)

    assert tomorrow_buys(co) == []
    assert holds(co)


def test_with_a_goal_tomorrows_night_refills_them_first(house):
    """15 kWh tomorrow at 7 kW is three hours of its cheapest - the night at
    0.31 - before its peak at 08:00. Today's charge goes out today."""
    co = setup(house, goal=15.0)

    bought = tomorrow_buys(co)
    assert len(bought) == 3
    assert all(s.price == 0.31 for s in bought)
    assert holds(co) == frozenset()


def test_the_plan_in_words_says_it_charges_tomorrow_night(house):
    co = setup(house, goal=15.0)

    words = co.plan_words()["text"]

    assert "morgen 00:00-03:00 laadt van het net" in words

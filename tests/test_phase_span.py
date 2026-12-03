"""One unit on two legs: two packs joined into one home in the Anker app.

3 December: after joining the packs in the Anker app they show up as one
battery of 28 kWh and 7 kW, wired to legs 1 and 3. The phase field took one
leg, so either leg 1 was guarded for all 7 kW and leg 3 not at all, or the
probe could not tell and the unit was held to the tightest leg. Now the field
takes "1+3": half the power is counted on each, and both legs are guarded.

25 A x 230 V, less the 10 % margin, is 5175 W a leg.
"""
from __future__ import annotations

from custom_components.battery_management.const import CONF_UNIT_MAX

ONE = (("093", 50.0),)
JOINED = dict(units=ONE, unit_phase=("1+3",), target_max=7000, **{CONF_UNIT_MAX: 7000})


async def test_a_quiet_house_lets_the_joined_packs_run_at_7_kw(build_system):
    system = build_system(grid=-8000, phases=(200, 200, 200), **JOINED)

    await system.coordinator._async_tick(None)

    assert system.allocation()["Batterij 1"] == 7000


async def test_a_loaded_leg_holds_the_joined_packs_to_twice_its_room(build_system):
    """L1 already pulls 4500 W: 675 W left on it, and the unit puts half of
    whatever it does there - so 1350 W in all, while L3 has room to spare."""
    system = build_system(grid=-8000, phases=(4500, 200, 200), **JOINED)

    await system.coordinator._async_tick(None)

    assert system.allocation()["Batterij 1"] == 1350


async def test_leg_3_is_guarded_too(build_system):
    """With the field at 1 alone, a loaded leg 3 went unseen."""
    system = build_system(grid=-8000, phases=(200, 200, 4500), **JOINED)

    await system.coordinator._async_tick(None)

    assert system.allocation()["Batterij 1"] == 1350


async def test_its_own_power_is_taken_back_off_both_legs_evenly(build_system):
    system = build_system(grid=-8000, phases=(200, 200, 200), **JOINED)
    await system.coordinator._async_tick(None)

    load = system.coordinator._our_load_per_phase()

    assert load == {1: -3500.0, 3: -3500.0}


async def test_the_report_puts_it_on_both_legs(build_system):
    system = build_system(grid=-8000, phases=(200, 200, 200), **JOINED)
    await system.coordinator._async_tick(None)

    report = system.coordinator.phase_report()

    assert report["phases"][1]["units"] == ["Batterij 1"]
    assert report["phases"][3]["units"] == ["Batterij 1"]
    assert report["phases"][2]["units"] == []
    assert report["unit_phase"] == {"Batterij 1": "1+3"}
    assert system.coordinator.phase_source("Batterij 1") == "manual"


async def test_a_single_leg_still_reads_as_before(build_system):
    system = build_system(
        grid=-6000, units=(("093", 50.0), ("052", 50.0)), phases=(4500, 200, 200), unit_phase=(1, 2)
    )

    await system.coordinator._async_tick(None)

    assert system.coordinator.unit_phase == {"Batterij 1": 1, "Batterij 2": 2}
    assert system.allocation()["Batterij 1"] == 675

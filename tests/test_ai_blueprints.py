"""The AI blueprints, run for real inside Home Assistant.

test_blueprints checks that they validate; this runs them. The language
model, the integration's context, the phone and the airconditioners are
stood in for, so what is tested is the blueprint itself: what it asks, what
it does with the answer, and that nothing is switched without a Ja.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.components.blueprint.models import BlueprintInputs  # noqa: E402
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from pytest_homeassistant_custom_component.common import (  # noqa: E402
    async_fire_time_changed,
)

from .test_blueprints import CASES, load  # noqa: E402

CONTEXT = {
    "now": "2026-12-03 16:30",
    "hours": [
        {"day": "today", "hour": "17:00", "price": 0.95, "role": "dear",
         "buy": False, "sell": False, "hold": False},
        {"day": "today", "hour": "18:00", "price": 0.97, "role": "dear",
         "buy": False, "sell": False, "hold": False},
    ],
    "knobs": {"state": "none", "source": None, "bounds": {}},
}


class Recorder:
    """Stands in for every service the blueprints call."""

    def __init__(self, hass: HomeAssistant, answer: dict, context: dict = CONTEXT):
        self.calls: dict[str, list[dict]] = {}
        self.answer = answer
        self.context = context
        respond = {
            ("battery_management", "get_context"): lambda call: self.context,
            ("ai_task", "generate_data"): lambda call: {"data": self.answer},
        }
        for (domain, name), reply in respond.items():
            hass.services.async_register(
                domain, name, self._respond(domain, name, reply),
                supports_response=SupportsResponse.ONLY,
            )
        for domain, name in (
            ("battery_management", "set_advice"),
            ("battery_management", "clear_advice"),
            ("notify", "mobile_app_phone"),
            ("climate", "turn_off"),
            ("scene", "create"),
            ("scene", "turn_on"),
            ("scene", "delete"),
        ):
            hass.services.async_register(domain, name, self._record(domain, name))

    def _respond(self, domain, name, reply):
        async def handler(call: ServiceCall):
            self.calls.setdefault(f"{domain}.{name}", []).append(dict(call.data))
            return reply(call)
        return handler

    def _record(self, domain, name):
        async def handler(call: ServiceCall):
            self.calls.setdefault(f"{domain}.{name}", []).append(dict(call.data))
        return handler

    def made(self, service: str) -> list[dict]:
        return self.calls.get(service, [])


async def automation_from(hass: HomeAssistant, name: str, **overrides) -> None:
    blueprint = load(name)
    inputs = BlueprintInputs(
        blueprint,
        {"use_blueprint": {"path": name, "input": {**CASES[name], **overrides}}},
    )
    inputs.validate()
    config = inputs.async_substitute()
    config["id"] = name
    config["alias"] = name
    assert await async_setup_component(hass, "automation", {"automation": [config]})
    await hass.async_block_till_done()


async def settle(hass: HomeAssistant, until, tries: int = 50) -> None:
    """Let a running automation get as far as it will, without waiting it out."""
    for _ in range(tries):
        if until():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the automation never got there")


def next_quarter(hours_ahead: int = 1):
    now = dt_util.utcnow().replace(second=0, microsecond=0)
    return now.replace(minute=0) + timedelta(hours=hours_ahead, minutes=15)


# -- the adviser ----------------------------------------------------------------


async def test_the_adviser_passes_on_what_the_model_turns(hass: HomeAssistant):
    recorder = Recorder(hass, {
        "advise": True, "reason": "Morgen een piek van 0.97", "hours": 30,
        "sell_floor": 70,
    })
    await automation_from(hass, "ai_advice.yaml")

    await hass.services.async_call(
        "automation", "trigger", {"entity_id": "automation.ai_advice_yaml"}, blocking=True
    )
    await hass.async_block_till_done()

    asked = recorder.made("ai_task.generate_data")[0]
    assert asked["entity_id"] == "ai_task.ollama"
    assert "0.97" in asked["instructions"]          # the context went in
    (advice,) = recorder.made("battery_management.set_advice")
    assert advice["sell_floor"] == 70
    assert advice["minimum_charge"] is None
    assert advice["reason"] == "Morgen een piek van 0.97"
    until = dt_util.parse_datetime(advice["until"])
    assert until - dt_util.now() <= timedelta(hours=24, minutes=1)


async def test_no_reason_today_clears_its_own_advice(hass: HomeAssistant):
    context = {**CONTEXT, "knobs": {"state": "shadow", "source": "ai", "bounds": {}}}
    recorder = Recorder(hass, {"advise": False, "reason": "Een gewone dag"}, context)
    await automation_from(hass, "ai_advice.yaml")

    await hass.services.async_call(
        "automation", "trigger", {"entity_id": "automation.ai_advice_yaml"}, blocking=True
    )
    await hass.async_block_till_done()

    assert recorder.made("battery_management.clear_advice")
    assert not recorder.made("battery_management.set_advice")


# -- the airco steward ------------------------------------------------------------


def house(hass: HomeAssistant, *, who: str = "not_home", price: str = "0.95",
          living_room: float = 20.0) -> None:
    hass.states.async_set("person.mischa", who)
    hass.states.async_set("sensor.battery_management_current_price", price)
    hass.states.async_set("climate.woonkamer", "heat", {
        "friendly_name": "Woonkamer", "temperature": 21, "current_temperature": living_room,
    })
    hass.states.async_set("climate.slaapkamer", "off", {
        "friendly_name": "Slaapkamer", "temperature": 18, "current_temperature": 17,
    })


async def test_it_asks_and_switches_off_only_after_ja(hass: HomeAssistant):
    house(hass)
    recorder = Recorder(hass, {
        "switch_off": ["climate.woonkamer", "climate.slaapkamer"],
        "reason": "De piek duurt nog twee uur",
    })
    await automation_from(hass, "ai_airco_steward.yaml")

    async_fire_time_changed(hass, next_quarter())
    await settle(hass, lambda: recorder.made("notify.mobile_app_phone"))

    (question,) = recorder.made("notify.mobile_app_phone")
    assert question["title"] == "Airco uitzetten?"
    assert "Woonkamer" in question["message"]
    assert "Slaapkamer" not in question["message"]   # it was off: not on offer
    assert not recorder.made("climate.turn_off")     # nothing before the Ja

    confirm = question["data"]["actions"][0]["action"]
    hass.bus.async_fire("mobile_app_notification_action", {"action": confirm})
    await hass.async_block_till_done()

    (off,) = recorder.made("climate.turn_off")
    assert off["entity_id"] == ["climate.woonkamer"]
    (snapshot,) = recorder.made("scene.create")
    assert snapshot["snapshot_entities"] == ["climate.woonkamer"]


async def test_nee_leaves_everything_as_it_is(hass: HomeAssistant):
    house(hass)
    recorder = Recorder(hass, {"switch_off": ["climate.woonkamer"], "reason": "duur"})
    await automation_from(hass, "ai_airco_steward.yaml")

    async_fire_time_changed(hass, next_quarter())
    await settle(hass, lambda: recorder.made("notify.mobile_app_phone"))
    decline = recorder.made("notify.mobile_app_phone")[0]["data"]["actions"][1]["action"]
    hass.bus.async_fire("mobile_app_notification_action", {"action": decline})
    await hass.async_block_till_done()

    assert not recorder.made("climate.turn_off")
    assert not recorder.made("scene.create")


async def test_it_does_not_ask_while_someone_is_home(hass: HomeAssistant):
    house(hass, who="home")
    recorder = Recorder(hass, {"switch_off": ["climate.woonkamer"], "reason": "duur"})
    await automation_from(hass, "ai_airco_steward.yaml")

    async_fire_time_changed(hass, next_quarter())
    await hass.async_block_till_done()

    assert not recorder.made("ai_task.generate_data")


async def test_it_does_not_ask_below_the_threshold(hass: HomeAssistant):
    house(hass, price="0.30")
    recorder = Recorder(hass, {"switch_off": ["climate.woonkamer"], "reason": "duur"})
    await automation_from(hass, "ai_airco_steward.yaml")

    async_fire_time_changed(hass, next_quarter())
    await hass.async_block_till_done()

    assert not recorder.made("ai_task.generate_data")


async def test_a_room_outside_the_comfort_bounds_is_not_offered(hass: HomeAssistant):
    house(hass, living_room=14.0)
    recorder = Recorder(hass, {"switch_off": ["climate.woonkamer"], "reason": "duur"})
    await automation_from(hass, "ai_airco_steward.yaml")

    async_fire_time_changed(hass, next_quarter())
    await hass.async_block_till_done()

    assert not recorder.made("ai_task.generate_data")
    assert not recorder.made("notify.mobile_app_phone")


async def test_coming_home_puts_it_back(hass: HomeAssistant):
    house(hass)
    hass.states.async_set("scene.battery_management_airco_before", "2026-12-03T16:31:00")
    recorder = Recorder(hass, {"switch_off": [], "reason": ""})
    await automation_from(hass, "ai_airco_steward.yaml")

    hass.states.async_set("person.mischa", "home")
    await hass.async_block_till_done()

    (restore,) = recorder.made("scene.turn_on")
    assert restore["entity_id"] == ["scene.battery_management_airco_before"]
    assert recorder.made("scene.delete")

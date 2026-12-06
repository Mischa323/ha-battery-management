"""The services a language model talks to, through Home Assistant itself.

`get_context` hands back what to advise on, `set_advice` lays an advice over
the knobs within the bounds - refused outside them - and `clear_advice` takes
it away. Needs a real Home Assistant, like the config flow tests.
"""
from __future__ import annotations

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

import voluptuous as vol  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import ServiceValidationError  # noqa: E402

from custom_components.battery_management.const import DOMAIN  # noqa: E402

from .test_config_flow import _create_entry  # noqa: E402


@pytest.fixture(autouse=True)
def _auto_enable(enable_custom_integrations):
    yield


async def test_the_context_comes_back_as_a_response(hass: HomeAssistant):
    await _create_entry(hass, unit_count=1)

    context = await hass.services.async_call(
        DOMAIN, "get_context", {}, blocking=True, return_response=True
    )

    assert "hours" in context
    assert set(context["knobs"]["bounds"]) == {
        "price_margin", "trade_margin", "sell_floor", "minimum_charge", "day_goal",
    }
    assert context["knobs"]["state"] == "none"


async def test_an_advice_is_set_and_reported_back(hass: HomeAssistant):
    await _create_entry(hass, unit_count=1)

    report = await hass.services.async_call(
        DOMAIN,
        "set_advice",
        {"sell_floor": 70, "reason": "dure avond morgen"},
        blocking=True,
        return_response=True,
    )

    assert report["state"] == "shadow"
    assert report["values"] == {"sell_floor": 70.0}
    assert report["reason"] == "dure avond morgen"


async def test_a_value_outside_the_bounds_is_refused(hass: HomeAssistant):
    await _create_entry(hass, unit_count=1)

    with pytest.raises((vol.Invalid, ServiceValidationError)):
        await hass.services.async_call(
            DOMAIN, "set_advice", {"sell_floor": 5, "reason": "te laag"}, blocking=True
        )


async def test_an_advice_without_knobs_is_refused(hass: HomeAssistant):
    await _create_entry(hass, unit_count=1)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "set_advice", {"reason": "niets"}, blocking=True
        )


async def test_clearing_it_leaves_nothing(hass: HomeAssistant):
    await _create_entry(hass, unit_count=1)
    await hass.services.async_call(
        DOMAIN, "set_advice", {"day_goal": 25, "reason": "koud"}, blocking=True
    )

    await hass.services.async_call(DOMAIN, "clear_advice", {}, blocking=True)
    context = await hass.services.async_call(
        DOMAIN, "get_context", {}, blocking=True, return_response=True
    )

    assert context["knobs"]["state"] == "none"

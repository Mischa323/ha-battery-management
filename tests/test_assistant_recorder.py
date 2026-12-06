"""The house profile, read from a real recorder (6 December).

Apart from the other assistant tests because the recorder has to be set up
before Home Assistant itself, and those switch on custom integrations - which
sets Home Assistant up first.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402

from custom_components.battery_management.assistant import Assistant  # noqa: E402
from custom_components.battery_management.const import (  # noqa: E402
    CONF_AI_ADVISER,
    CONF_AI_CLIMATES,
    CONF_AI_PERSONS,
    CONF_AI_PROVIDER,
    DOMAIN,
)

from .test_assistant_ha import Answers, Coordinator  # noqa: E402


async def test_the_house_profile_is_read_from_the_recorder(
    recorder_mock, hass: HomeAssistant, freezer, monkeypatch, tmp_path
):
    """Three days of a household written into a real recorder, read back."""
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
    )

    from custom_components.battery_management.const import (
        CONF_AI_EXTRA_ENTITIES,
        CONF_AI_OUTDOOR_SENSOR,
    )

    start = dt_util.start_of_local_day(dt_util.now() - timedelta(days=3))
    freezer.move_to(start)
    hass.states.async_set("person.mischa", "home")
    hass.states.async_set("climate.woonkamer", "off")
    hass.states.async_set("sensor.buiten", "2.0", {"unit_of_measurement": "°C"})
    await hass.async_block_till_done()
    for day in range(3):
        for hour, person, climate in ((8, "not_home", None), (17, "home", "heat"), (23, None, "off")):
            freezer.move_to(start + timedelta(days=day, hours=hour))
            if person:
                hass.states.async_set("person.mischa", person)
            if climate:
                hass.states.async_set("climate.woonkamer", climate, {"hvac_action": "heating"})
            await hass.async_block_till_done()
    await async_wait_recording_done(hass)
    freezer.move_to(start + timedelta(days=3))

    entry = MockConfigEntry(domain=DOMAIN, options={
        CONF_AI_PROVIDER: "ollama", CONF_AI_ADVISER: True,
        CONF_AI_PERSONS: ["person.mischa"], CONF_AI_CLIMATES: ["climate.woonkamer"],
        CONF_AI_OUTDOOR_SENSOR: "sensor.buiten", CONF_AI_EXTRA_ENTITIES: [],
    })
    entry.add_to_hass(hass)
    helper = Assistant(hass, entry, Coordinator(), provider=Answers(), logbook_dir=str(tmp_path))

    profile = await helper.async_refresh_profile()

    assert "error" not in profile, profile.get("error")
    assert profile["presence"]["days"] == 3
    assert profile["presence"]["weekday" if start.weekday() < 5 else "weekend"][12] == 0.0
    assert "meestal niemand thuis" in profile["presence_text"]
    (band,) = profile["airco"]["bands"]
    assert (band["from"], band["to"]) == (0, 5)
    assert band["evening_hours"] == 6.0
    learned = await helper.async_learned_text()
    assert learned.startswith("Wat ik zelf over het huis geleerd heb:")
    assert "meestal niemand thuis" in learned                   # Ollama: it stays home
    assert "airco aan staat tegen de buitentemperatuur" in learned

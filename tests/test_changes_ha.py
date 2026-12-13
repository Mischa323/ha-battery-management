"""Who changed which setting, in a real Home Assistant (13 December).

"maak ook een log aan wie dit heeft aangepast als dat mogelijk is". On
12 December the SoC reserve went up to about 60 %, in two steps, and nothing
here could say by whom. Now every change to one of the integration's settings
is written down with who made it: a person, an automation, the AI, the options.
"""
from __future__ import annotations

import json
import os

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import Context, HomeAssistant  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402

from custom_components.battery_management.changes import CHANGES_DIRECTORY  # noqa: E402
from custom_components.battery_management.const import (  # noqa: E402
    CONF_AI_API_KEY,
    CONF_DISCHARGE_RECOVERY,
    DOMAIN,
)

from .test_config_flow import _create_entry  # noqa: E402


@pytest.fixture(autouse=True)
def _auto_enable(enable_custom_integrations):
    yield


def reserve_of(hass: HomeAssistant, entry) -> str:
    return er.async_get(hass).async_get_entity_id("number", DOMAIN, f"{entry.entry_id}_soc_reserve")


def changes_of(hass: HomeAssistant, entry) -> str:
    return er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_changes")


def log_of(hass: HomeAssistant, entry):
    return hass.data[DOMAIN][entry.entry_id].change_log


def on_disk(hass: HomeAssistant) -> list[dict]:
    folder = hass.config.path(CHANGES_DIRECTORY)
    out = []
    for name in sorted(os.listdir(folder)):
        with open(os.path.join(folder, name), encoding="utf-8") as handle:
            out += [json.loads(line) for line in handle]
    return out


async def set_reserve(hass: HomeAssistant, entry, value: float, context: Context | None = None):
    await hass.services.async_call(
        "number", "set_value", {"entity_id": reserve_of(hass, entry), "value": value},
        blocking=True, context=context,
    )
    await hass.async_block_till_done()


async def test_a_person_who_raises_the_reserve_is_named(hass: HomeAssistant, hass_admin_user):
    """From the dashboard or the app: the change carries the person's user id."""
    entry = await _create_entry(hass, unit_count=1)

    await set_reserve(hass, entry, 60, Context(user_id=hass_admin_user.id))

    record = log_of(hass, entry).recent[-1]
    assert record["who"] == hass_admin_user.name
    assert record["by"] == "user"
    assert (record["from"], record["to"], record["unit"]) == (0, 60, "%")
    assert record["entity_id"] == reserve_of(hass, entry)
    # kept on disk, one file a day
    assert on_disk(hass)[-1]["who"] == hass_admin_user.name
    # and on the sensor the AI card reads
    state = hass.states.get(changes_of(hass, entry))
    assert state.state.endswith(f"{hass_admin_user.name}: {record['what']} 0 → 60 %")
    assert state.attributes["changes"][-1]["who"] == hass_admin_user.name


async def test_an_automation_is_named_by_its_alias(hass: HomeAssistant):
    entry = await _create_entry(hass, unit_count=1)
    assert await async_setup_component(hass, "automation", {"automation": {
        "alias": "Reserve voor de avond",
        "trigger": {"platform": "event", "event_type": "evening_comes"},
        "action": {"service": "number.set_value",
                   "target": {"entity_id": reserve_of(hass, entry)},
                   "data": {"value": 40}},
    }})

    hass.bus.async_fire("evening_comes")
    await hass.async_block_till_done()

    record = log_of(hass, entry).recent[-1]
    assert record["who"] == "automatisering 'Reserve voor de avond'"
    assert record["by"] == "automation"
    assert record["to"] == 40


async def test_a_script_started_by_a_person_names_both(hass: HomeAssistant, hass_admin_user):
    entry = await _create_entry(hass, unit_count=1)
    assert await async_setup_component(hass, "script", {"script": {"reserve_omhoog": {
        "alias": "Reserve omhoog",
        "sequence": [{"service": "number.set_value",
                      "target": {"entity_id": reserve_of(hass, entry)},
                      "data": {"value": 25}}],
    }}})

    await hass.services.async_call(
        "script", "reserve_omhoog", {}, blocking=True, context=Context(user_id=hass_admin_user.id)
    )
    await hass.async_block_till_done()

    record = log_of(hass, entry).recent[-1]
    assert record["who"] == f"{hass_admin_user.name} via script 'Reserve omhoog'"
    assert record["by"] == "user"


async def test_a_change_with_no_one_behind_it_is_the_integration(hass: HomeAssistant):
    entry = await _create_entry(hass, unit_count=1)

    await set_reserve(hass, entry, 10, Context())

    assert log_of(hass, entry).recent[-1]["who"] == "Battery Management zelf"


async def test_the_ai_is_named_for_its_advice(hass: HomeAssistant, hass_admin_user):
    entry = await _create_entry(hass, unit_count=1)
    coordinator = hass.data[DOMAIN][entry.entry_id]
    log = log_of(hass, entry)

    await coordinator.async_set_advice({"day_goal": 15}, reason="loont niet", source="ai")
    assert log.recent[-1]["who"] == "AI-adviseur"
    assert log.recent[-1]["what"] == "AI-advies (schaduw, niet toegepast)"
    assert log.recent[-1]["to"].startswith("dagdoel 15 tot ")

    await coordinator.async_set_advice({"minimum_charge": 40}, reason="vraag", source="chat")
    assert log.recent[-1]["who"] == "AI-chat"

    # through the service, by a person: the person, not the source they named
    await hass.services.async_call(
        DOMAIN, "clear_advice", {}, blocking=True, context=Context(user_id=hass_admin_user.id)
    )
    assert log.recent[-1]["who"] == hass_admin_user.name
    assert log.recent[-1]["to"] == "ingetrokken"


async def test_options_are_written_down_but_never_a_key(hass: HomeAssistant):
    """Configureren does not say who; it does say what - and an API key is
    no business of a log."""
    entry = await _create_entry(hass, unit_count=1)
    before = len(on_disk(hass)) if os.path.isdir(hass.config.path(CHANGES_DIRECTORY)) else 0

    hass.config_entries.async_update_entry(
        entry,
        options={**entry.options, CONF_DISCHARGE_RECOVERY: 15, CONF_AI_API_KEY: "sk-geheim"},
    )
    await hass.async_block_till_done()

    written = on_disk(hass)[before:]
    by_what = {record["what"]: record for record in written}
    assert by_what[f"optie {CONF_DISCHARGE_RECOVERY}"]["to"] == 15
    assert by_what[f"optie {CONF_DISCHARGE_RECOVERY}"]["who"] == "via Configureren"
    assert by_what[f"optie {CONF_AI_API_KEY}"]["to"] == "(gewijzigd)"
    assert "sk-geheim" not in json.dumps(written)
    # the options reload the integration; the new log reads the old changes back
    assert f"optie {CONF_DISCHARGE_RECOVERY}" in [r["what"] for r in log_of(hass, entry).recent]


async def test_the_chat_can_answer_who_changed_it(hass: HomeAssistant, hass_admin_user):
    entry = await _create_entry(hass, unit_count=1)
    coordinator = hass.data[DOMAIN][entry.entry_id]

    await set_reserve(hass, entry, 60, Context(user_id=hass_admin_user.id))

    context = coordinator.ai_context()
    assert context["soc_reserve_pct"] == 60
    assert any(
        line.endswith(f"{hass_admin_user.name}: {log_of(hass, entry).recent[-1]['what']} 0 → 60 %")
        for line in context["recent_changes"]
    )

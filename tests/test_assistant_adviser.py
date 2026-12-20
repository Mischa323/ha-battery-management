"""The adviser inside the integration: ask, check, and pass on (6 December).

What the blueprint of 3 December did from outside, done from inside: the
model gets the context the algorithm worked out, answers in a fixed shape,
and what it advises goes through `async_set_advice` - so the bounds, the
expiry and shadow-until-applied all hold exactly as before. A stand-in
provider answers, so what is tested is what the assistant does with an
answer, good or bad.
"""
from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from custom_components.battery_management.assistant import (
    ADVISER_FIELDS,
    ADVISER_SYSTEM,
    Assistant,
    AssistantError,
    Provider,
)
from custom_components.battery_management.const import (
    CONF_AI_ADVISER,
    CONF_AI_EXTRA_ENTITIES,
    CONF_AI_NOTE,
    CONF_AI_PROVIDER,
)

from .test_trade_sell import NOW, trading  # noqa: F401


class Answers(Provider):
    """Answers what it is told to, and remembers what it was asked."""

    kind = "test"

    def __init__(self, *answers) -> None:
        super().__init__(None, {})
        self.answers = list(answers)
        self.asked: list[dict] = []

    async def async_generate(self, task, system, prompt, fields):
        self.asked.append({"task": task, "system": system, "prompt": prompt, "fields": fields})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def knobs(**values) -> dict:
    return {"minimum_charge": None, "sell_floor": None, "trade_margin": None,
            "price_margin": None, "day_goal": None, **values}


def assistant(system, provider, **options) -> Assistant:
    entry = SimpleNamespace(
        entry_id="test",
        data={},
        options={CONF_AI_PROVIDER: "ollama", CONF_AI_ADVISER: True, **options},
    )
    return Assistant(system.hass, entry, system.coordinator, provider=provider)


async def test_what_the_model_turns_becomes_the_advice(trading):
    system = trading()
    provider = Answers({"advise": True, "intents": ["minder_verkopen"],
                        "reason": "Morgen een piek van 0.97", "hours": 30,
                        **knobs(sell_floor=70)})
    helper = assistant(system, provider)

    await helper.async_advise()

    report = system.coordinator.advice_report()
    assert report["state"] == "shadow"               # shown, not applied
    assert report["values"] == {"sell_floor": 70.0}
    assert report["reason"] == "Morgen een piek van 0.97"
    assert report["source"] == "ai"
    # 30 hours asked, 24 at most
    until = report["until"]
    assert until == (NOW + timedelta(hours=24)).isoformat()
    assert helper.state == "ready"
    assert helper.report()["last_reason"] == "Morgen een piek van 0.97"


async def test_it_is_asked_with_the_context_the_algorithm_worked_out(trading):
    system = trading()
    system.hass.states.set("weather.forecast_home", "snowy", {"friendly_name": "Weer"})
    provider = Answers({"advise": False, "reason": "gewone dag", "hours": None, **knobs()})
    helper = assistant(
        system, provider,
        **{CONF_AI_EXTRA_ENTITIES: ["weather.forecast_home"], CONF_AI_NOTE: "Twee personen."},
    )

    await helper.async_advise()

    (asked,) = provider.asked
    assert asked["system"] == ADVISER_SYSTEM
    assert asked["fields"] == ADVISER_FIELDS
    assert '"hours": [' in asked["prompt"]           # the hours ahead, as JSON
    assert '"bounds"' in asked["prompt"]
    assert "- Weer: snowy" in asked["prompt"]
    assert "Twee personen." in asked["prompt"]


async def test_no_reason_today_leaves_its_own_advice_until_it_ends(trading):
    """Until 20 December "a gewone dag" took the advice back - and a model
    that leans one way one hour and the other the next flipped the plan
    every hour. The advice stands until it ends, or a new one replaces it."""
    system = trading()
    provider = Answers(
        {"advise": True, "intents": ["minder_verkopen"], "reason": "piek", "hours": 6,
         **knobs(sell_floor=70)},
        {"advise": False, "reason": "Een gewone dag", "hours": None, **knobs()},
    )
    helper = assistant(system, provider)

    await helper.async_advise()
    assert system.coordinator.advice_report()["state"] == "shadow"
    await helper.async_advise()

    assert system.coordinator.advice_report()["values"] == {"sell_floor": 70.0}
    assert helper.report()["last_reason"] == "Een gewone dag"


async def test_it_leaves_an_advice_somebody_else_gave(trading):
    system = trading()
    await system.coordinator.async_set_advice({"sell_floor": 80}, reason="hand", source="owner")
    provider = Answers({"advise": False, "reason": "niets", "hours": None, **knobs()})

    await assistant(system, provider).async_advise()

    assert system.coordinator.advice_report()["values"] == {"sell_floor": 80.0}


async def test_out_of_bounds_is_refused_and_the_last_advice_stands(trading):
    system = trading()
    provider = Answers(
        {"advise": True, "intents": ["minder_verkopen"], "reason": "goed", "hours": 6,
         **knobs(sell_floor=70)},
        {"advise": True, "intents": ["meer_verkopen"], "reason": "fout", "hours": 6,
         **knobs(sell_floor=5)},
    )
    helper = assistant(system, provider)

    await helper.async_advise()
    await helper.async_advise()

    assert system.coordinator.advice_report()["values"] == {"sell_floor": 70.0}
    assert helper.state == "error"
    assert "out_of_bounds" in helper.report()["last_error"]


async def test_an_answer_that_is_not_a_number_is_refused(trading):
    system = trading()
    provider = Answers({"advise": True, "reason": "?", "hours": 6, **knobs(sell_floor="veel")})
    helper = assistant(system, provider)

    await helper.async_advise()

    assert system.coordinator.advice_report()["state"] == "none"
    assert "bad_answer" in helper.report()["last_error"]


async def test_numbers_as_text_and_yes_as_text_still_count(trading):
    """An AI Task returns what its selectors return; a small model writes "70"."""
    system = trading()
    provider = Answers({"advise": "true", "intents": "minder_verkopen", "reason": "piek",
                        "hours": "6", **knobs(sell_floor="70")})

    await assistant(system, provider).async_advise()

    assert system.coordinator.advice_report()["values"] == {"sell_floor": 70.0}


async def test_advise_without_a_knob_is_no_advice(trading):
    system = trading()
    provider = Answers({"advise": True, "reason": "iets", "hours": 6, **knobs()})

    await assistant(system, provider).async_advise()

    assert system.coordinator.advice_report()["state"] == "none"


async def test_a_failed_question_is_shown_and_the_next_one_clears_it(trading):
    system = trading()
    provider = Answers(
        AssistantError("cannot_connect", "http://192.168.1.50:11434"),
        {"advise": False, "reason": "gewone dag", "hours": None, **knobs()},
    )
    helper = assistant(system, provider)

    await helper.async_advise()
    assert helper.state == "error"
    assert "cannot_connect" in helper.report()["last_error"]

    await helper.async_advise()
    assert helper.state == "ready"
    assert helper.report()["last_error"] is None


async def test_applied_it_moves_the_knob(trading):
    system = trading()
    system.coordinator.sell_floor = 50
    await system.coordinator.async_set_ai_advice_live(True)
    provider = Answers({"advise": True, "intents": ["minder_verkopen"], "reason": "piek",
                        "hours": 4, **knobs(sell_floor=90)})

    await assistant(system, provider).async_advise()

    assert system.coordinator.sell_floor == 90
    assert system.coordinator.own_value("sell_floor") == 50


async def test_without_prices_there_is_nothing_to_ask(trading, monkeypatch):
    system = trading()
    monkeypatch.setattr(system.coordinator, "ai_context", lambda: {"hours": []})
    provider = Answers()

    await assistant(system, provider).async_advise()

    assert provider.asked == []


async def test_the_api_key_is_never_in_the_diagnostics(trading):
    system = trading()
    helper = assistant(system, Answers(), ai_api_key="sk-ant-geheim", ai_provider="anthropic")

    report = helper.diagnostics()

    assert report["api_key_set"] is True
    assert "sk-ant-geheim" not in repr(report)


@pytest.mark.parametrize("provider", [None])
async def test_without_a_provider_it_is_off(trading, provider):
    system = trading()
    entry = SimpleNamespace(entry_id="test", data={}, options={})

    helper = Assistant(system.hass, entry, system.coordinator)

    assert helper.provider is None
    assert helper.state == "off"
    assert not helper.adviser_on and not helper.airco_on


async def test_end_to_end_over_http_the_advice_changes_what_the_packs_do(trading, request):
    """Ollama over real HTTP, the assistant, the coordinator, the decision.

    The peak pays about 0.32 a kWh (test_trade_sell), so the packs sell. A
    model that says "niet verkopen vandaag" - sell floor 100 - stops that once
    the advice is applied, and only then.
    """
    aiohttp = pytest.importorskip("aiohttp")
    from aiohttp import web

    from custom_components.battery_management.assistant import OllamaProvider
    from custom_components.battery_management.const import POLICY_TRADE_SELL

    from .test_assistant_providers import FakeServer

    try:
        import pytest_socket  # noqa: F401
    except ImportError:
        pass
    else:
        request.getfixturevalue("socket_enabled")

    fake = FakeServer()
    fake.answer = {"advise": True, "intents": ["minder_verkopen"],
                   "reason": "Het huis heeft de stroom vanavond zelf nodig",
                   "hours": 8, **knobs(sell_floor=100)}
    runner = web.AppRunner(fake.app())
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    try:
        async with aiohttp.ClientSession() as session:
            system = trading()
            co = system.coordinator
            await co._async_tick(None)
            assert co.active_policy == POLICY_TRADE_SELL

            provider = OllamaProvider(
                None, {"ai_url": url, "ai_model": "qwen2.5:14b-instruct"}, session=session
            )
            helper = assistant(system, provider)
            await helper.async_advise()
            await co._async_tick(None)
            # shadow: shown, not applied - the packs still sell
            assert co.advice_report()["state"] == "shadow"
            assert co.active_policy == POLICY_TRADE_SELL

            await co.async_set_ai_advice_live(True)
            await co._async_tick(None)
            assert co.active_policy != POLICY_TRADE_SELL
            assert co.trade_selling is False
            (chat,) = [r for r in fake.requests if r["path"] == "/api/chat"]
            assert '"knobs"' in chat["body"]["messages"][1]["content"]
    finally:
        await runner.cleanup()


# -- what the extra entities say (6 December: "doe met eenheid") ---------------------


def state(entity_id, value, **attributes):
    return entity_id, SimpleNamespace(state=str(value), attributes=attributes)


def test_a_number_comes_with_its_unit():
    from custom_components.battery_management.assistant import describe_state

    assert describe_state(*state(
        "sensor.airco_outdoor", 4.5, friendly_name="Outdoor", unit_of_measurement="°C",
    )) == "- Outdoor: 4.5 °C"
    assert describe_state(*state(
        "sensor.airco_run", 1.3, friendly_name="Energy usage (current run)",
        unit_of_measurement="kWh",
    )) == "- Energy usage (current run): 1.3 kWh"
    # nothing to measure, so no unit after it
    assert describe_state(*state(
        "sensor.airco_outdoor", "unavailable", friendly_name="Outdoor", unit_of_measurement="°C",
    )) == "- Outdoor: unavailable"


def test_a_weather_entity_brings_its_temperature_and_wind():
    from custom_components.battery_management.assistant import describe_state

    line = describe_state(*state(
        "weather.forecast_home", "rainy", friendly_name="Weer", temperature=6.2,
        temperature_unit="°C", humidity=91, wind_speed=24, wind_speed_unit="km/h",
    ))

    assert line == "- Weer: rainy (6.2 °C, luchtvochtigheid 91 %, wind 24 km/h)"


def test_a_calendar_says_what_is_on():
    from custom_components.battery_management.assistant import describe_state

    line = describe_state(*state(
        "calendar.gezin", "on", friendly_name="Gezin", message="Visite",
        start_time="2026-12-06 18:00:00", end_time="2026-12-06 23:00:00",
    ))

    assert line == "- Gezin: on (nu: Visite van 2026-12-06 18:00:00 tot 2026-12-06 23:00:00)"


def test_an_airco_says_what_it_is_doing():
    from custom_components.battery_management.assistant import describe_state

    line = describe_state(*state(
        "climate.woonkamer", "heat", friendly_name="Airco Woonkamer", hvac_action="heating",
        current_temperature=19.5, temperature=21,
    ))

    assert line == "- Airco Woonkamer: heat (bezig: heating, binnen 19.5 °C, ingesteld op 21 °C)"


async def test_the_model_gets_the_units_in_its_question(trading):
    system = trading()
    system.hass.states.set(
        "sensor.airco_outdoor", 4.5, {"friendly_name": "Outdoor", "unit_of_measurement": "°C"}
    )
    provider = Answers({"advise": False, "reason": "gewone dag", "hours": None, **knobs()})
    helper = assistant(system, provider, **{CONF_AI_EXTRA_ENTITIES: ["sensor.airco_outdoor"]})

    await helper.async_advise()

    assert "- Outdoor: 4.5 °C" in provider.asked[0]["prompt"]

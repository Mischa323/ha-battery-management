"""The assistant inside a real Home Assistant: the settings, and the airco steward.

6 December: "kan je dit niet een stuk makkelijker maken" - connect the model
from Battery Management's own settings instead of two blueprints. These walk
the settings screens as the owner would, with the server's answers stood in
for, and run the airco steward with real states, a real event bus and the
real climate reproduce-state: nothing goes off without a Ja, and what went
off comes back exactly as it was.
"""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

import aiohttp  # noqa: E402
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402

from custom_components.battery_management import assistant as assistant_module  # noqa: E402
from custom_components.battery_management.assistant import (  # noqa: E402
    AnthropicProvider,
    Assistant,
    Provider,
)
from custom_components.battery_management.const import (  # noqa: E402
    CONF_AI_ADVISER,
    CONF_AI_AIRCO,
    CONF_AI_API_KEY,
    CONF_AI_CLIMATES,
    CONF_AI_MODEL,
    CONF_AI_NOTIFY,
    CONF_AI_PERSONS,
    CONF_AI_PROVIDER,
    CONF_AI_SCHEDULE,
    CONF_AI_TASK_ENTITY,
    CONF_AI_THRESHOLD,
    CONF_AI_URL,
    DOMAIN,
)
from custom_components.battery_management.diagnostics import (  # noqa: E402
    async_get_config_entry_diagnostics,
)

from .test_config_flow import _create_entry  # noqa: E402

OLLAMA = "http://ollama.local:11434"


@pytest.fixture(autouse=True)
def _auto_enable(enable_custom_integrations):
    yield


async def open_menu(hass: HomeAssistant, entry, step: str):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "assistant"}
    )
    assert result["type"] is FlowResultType.MENU
    assert set(result["menu_options"]) == {"ai_connection", "ai_adviser", "ai_airco"}
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def choose(hass: HomeAssistant, entry, provider: str):
    result = await open_menu(hass, entry, "ai_connection")
    assert result["step_id"] == "ai_connection"
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_PROVIDER: provider}
    )


def ollama_answers(aioclient_mock, models=("qwen2.5:14b-instruct",)) -> None:
    aioclient_mock.get(f"{OLLAMA}/api/tags", json={"models": [{"name": m} for m in models]})
    aioclient_mock.post(
        f"{OLLAMA}/api/chat", json={"done": True, "message": {"content": '{"ok": true}'}}
    )


# -- the settings ------------------------------------------------------------------


async def test_ollama_is_connected_in_three_screens(hass: HomeAssistant, aioclient_mock):
    entry = await _create_entry(hass, unit_count=1)
    ollama_answers(aioclient_mock, models=("llama3.2:3b", "qwen2.5:14b-instruct"))

    result = await choose(hass, entry, "ollama")
    assert result["step_id"] == "ai_server"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_URL: OLLAMA + "/"}
    )
    assert result["step_id"] == "ai_model"
    offered = result["data_schema"].schema[CONF_AI_MODEL].config["options"]
    assert offered == ["llama3.2:3b", "qwen2.5:14b-instruct"]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_MODEL: "qwen2.5:14b-instruct"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_AI_PROVIDER] == "ollama"
    assert entry.options[CONF_AI_URL] == OLLAMA            # no trailing slash
    assert entry.options[CONF_AI_MODEL] == "qwen2.5:14b-instruct"
    # the test question went out before it was saved
    chats = [call for call in aioclient_mock.mock_calls if str(call[1]).endswith("/api/chat")]
    assert len(chats) == 1
    # and after the reload the assistant is there and ready
    state = hass.states.get("sensor.battery_management_ai_assistant")
    assert state.state == "ready"
    assert state.attributes["provider"] == "ollama"
    assert hass.states.get("sensor.battery_management_ai_house_profile") is not None
    assert state.attributes["model"] == "qwen2.5:14b-instruct"


async def test_an_unreachable_server_says_so_on_the_screen(hass: HomeAssistant, aioclient_mock):
    entry = await _create_entry(hass, unit_count=1)
    aioclient_mock.get(f"{OLLAMA}/api/tags", exc=aiohttp.ClientError("refused"))

    result = await choose(hass, entry, "ollama")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_URL: OLLAMA}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "ai_server"
    assert result["errors"] == {"base": "ai_cannot_connect"}
    assert "refused" in result["description_placeholders"]["error"]


async def test_a_model_not_yet_downloaded_is_saved_and_fetched(hass: HomeAssistant, aioclient_mock):
    entry = await _create_entry(hass, unit_count=1)
    aioclient_mock.get(f"{OLLAMA}/api/tags", json={"models": []})
    aioclient_mock.post(
        f"{OLLAMA}/api/pull",
        text='{"status":"pulling"}\n{"status":"pulling","total":10,"completed":5}\n{"status":"success"}\n',
    )

    result = await choose(hass, entry, "ollama")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_URL: OLLAMA}
    )
    # the recommended model is offered even though the server does not have it
    assert result["data_schema"].schema[CONF_AI_MODEL].config["options"] == [
        "qwen2.5:14b-instruct"
    ]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_MODEL: "qwen2.5:14b-instruct"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    urls = [str(call[1]) for call in aioclient_mock.mock_calls]
    assert not any(url.endswith("/api/chat") for url in urls)   # it cannot answer yet
    assert any(url.endswith("/api/pull") for url in urls)       # so it is fetched
    state = hass.states.get("sensor.battery_management_ai_assistant")
    assert state.attributes["last_reason"] == "qwen2.5:14b-instruct gedownload"


async def test_claude_is_connected_with_a_key_that_never_shows(
    hass: HomeAssistant, monkeypatch
):
    entry = await _create_entry(hass, unit_count=1)
    seen: dict = {}

    async def models(self):
        seen["key"] = self.config.get(CONF_AI_API_KEY)
        return ["claude-haiku-5-5", "claude-opus-5-5"]

    async def generate(self, task, system, prompt, fields):
        seen["model"] = self.model
        return {"ok": True}

    monkeypatch.setattr(AnthropicProvider, "async_models", models)
    monkeypatch.setattr(AnthropicProvider, "async_generate", generate)

    result = await choose(hass, entry, "anthropic")
    assert result["step_id"] == "ai_key"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_API_KEY: "sk-ant-geheim"}
    )
    assert result["step_id"] == "ai_model"
    # Claude Opus 5.5 is the one offered first
    (field,) = [key for key in result["data_schema"].schema if key == CONF_AI_MODEL]
    assert field.default() == "claude-opus-5-5"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_MODEL: "claude-opus-5-5"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert seen == {"key": "sk-ant-geheim", "model": "claude-opus-5-5"}
    assert entry.options[CONF_AI_API_KEY] == "sk-ant-geheim"
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["assistant"]["api_key_set"] is True
    assert "sk-ant-geheim" not in repr(diagnostics)
    state = hass.states.get("sensor.battery_management_ai_assistant")
    assert "sk-ant-geheim" not in repr(state.attributes)

    # going back in later: an empty key keeps the one stored
    result = await choose(hass, entry, "anthropic")
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["step_id"] == "ai_model"
    assert seen["key"] == "sk-ant-geheim"


async def test_an_openai_compatible_server_gets_its_key(hass: HomeAssistant, aioclient_mock):
    entry = await _create_entry(hass, unit_count=1)
    base = "http://lmstudio.local:1234/v1"
    aioclient_mock.get(f"{base}/models", json={"data": [{"id": "qwen2.5-14b"}]})
    aioclient_mock.post(
        f"{base}/chat/completions",
        json={"choices": [{"message": {"content": '{"ok": true}'}}]},
    )

    result = await choose(hass, entry, "openai")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_URL: base, CONF_AI_API_KEY: "sk-lokaal"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_MODEL: "qwen2.5-14b"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    headers = [call[3] for call in aioclient_mock.mock_calls]
    assert all(h.get("Authorization") == "Bearer sk-lokaal" for h in headers)


async def test_an_ai_task_of_home_assistant_is_used_as_it_is(hass: HomeAssistant):
    entry = await _create_entry(hass, unit_count=1)
    hass.states.async_set("ai_task.google_ai_task", "unknown")
    asked: list = []

    async def generate(call: ServiceCall):
        asked.append(dict(call.data))
        return {"conversation_id": "x", "data": {"ok": True}}

    hass.services.async_register(
        "ai_task", "generate_data", generate, supports_response=SupportsResponse.ONLY
    )

    result = await choose(hass, entry, "ai_task")
    assert result["step_id"] == "ai_task"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_TASK_ENTITY: "ai_task.google_ai_task"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_AI_TASK_ENTITY] == "ai_task.google_ai_task"
    assert asked[0]["entity_id"] == "ai_task.google_ai_task"
    assert asked[0]["structure"]["ok"]["selector"] == {"boolean": {}}


async def test_switching_it_off_keeps_every_other_setting(hass: HomeAssistant, aioclient_mock):
    entry = await _create_entry(hass, unit_count=1)
    ollama_answers(aioclient_mock)
    result = await choose(hass, entry, "ollama")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_URL: OLLAMA}
    )
    await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_MODEL: "qwen2.5:14b-instruct"}
    )
    await hass.async_block_till_done()
    before = dict(entry.options)

    result = await choose(hass, entry, "none")
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_AI_PROVIDER] == "none"
    assert {k: v for k, v in entry.options.items() if not k.startswith("ai_")} == {
        k: v for k, v in before.items() if not k.startswith("ai_")
    }
    assert hass.states.get("sensor.battery_management_ai_assistant").state == "off"


async def test_the_adviser_screen_saves_what_it_may_do(hass: HomeAssistant):
    entry = await _create_entry(hass, unit_count=1)

    result = await open_menu(hass, entry, "ai_adviser")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_ADVISER: True, CONF_AI_SCHEDULE: "twice"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_AI_ADVISER] is True
    assert entry.options[CONF_AI_SCHEDULE] == "twice"


async def test_the_airco_screen_offers_the_phones_and_wants_all_three(hass: HomeAssistant):
    entry = await _create_entry(hass, unit_count=1)
    hass.services.async_register("notify", "mobile_app_pixel_8", lambda call: None)
    hass.services.async_register("notify", "email", lambda call: None)

    result = await open_menu(hass, entry, "ai_airco")
    phones = result["data_schema"].schema[CONF_AI_NOTIFY].config["options"]
    assert phones == ["notify.mobile_app_pixel_8"]     # only a phone can say Ja

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_AIRCO: True, CONF_AI_CLIMATES: ["climate.woonkamer"]}
    )
    assert result["errors"] == {"base": "ai_airco_incomplete"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_AI_AIRCO: True,
            CONF_AI_CLIMATES: ["climate.woonkamer"],
            CONF_AI_PERSONS: ["person.mischa"],
            CONF_AI_NOTIFY: "notify.mobile_app_pixel_8",
            CONF_AI_THRESHOLD: 0.6,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_AI_THRESHOLD] == 0.6
    assert entry.options[CONF_AI_CLIMATES] == ["climate.woonkamer"]


# -- the airco steward ---------------------------------------------------------------


class Answers(Provider):
    kind = "test"

    def __init__(self, *answers) -> None:
        super().__init__(None, {})
        self.answers = list(answers)
        self.asked: list = []

    async def async_generate(self, task, system, prompt, fields):
        self.asked.append({"prompt": prompt, "fields": fields})
        return self.answers.pop(0) if self.answers else {"switch_off": [], "reason": ""}


class Coordinator:
    """The two things the steward reads from the coordinator, and the bell."""

    def __init__(self, price: float = 0.95) -> None:
        self.price = price
        self._advice = None

    def current_price(self):
        return {"price": self.price, "role": "dear" if self.price >= 0.5 else "normal"}

    def actual_soc(self):
        return 70.0

    last_grid_observed = 400.0

    def ai_context(self):
        return {"hours": [{"day": "today", "hour": "17:00", "price": self.price, "role": "dear"}]}

    def _notify(self):
        pass


class Recorder:
    def __init__(self, hass: HomeAssistant) -> None:
        self.calls: dict[str, list[dict]] = {}
        for domain, name in (
            ("notify", "mobile_app_phone"),
            ("climate", "set_hvac_mode"),
            ("climate", "set_temperature"),
        ):
            hass.services.async_register(domain, name, self._record(f"{domain}.{name}"))

        async def turn_off(call: ServiceCall):
            self.calls.setdefault("climate.turn_off", []).append(dict(call.data))
            for entity_id in call.data["entity_id"]:
                old = hass.states.get(entity_id)
                hass.states.async_set(entity_id, "off", old.attributes)

        hass.services.async_register("climate", "turn_off", turn_off)

    def _record(self, name):
        async def handler(call: ServiceCall):
            self.calls.setdefault(name, []).append(dict(call.data))
        return handler

    def made(self, name: str) -> list[dict]:
        return self.calls.get(name, [])


def house(hass: HomeAssistant, *, who="not_home", living_room=20.0) -> None:
    hass.states.async_set("person.mischa", who)
    hass.states.async_set("climate.woonkamer", "heat", {
        "friendly_name": "Woonkamer", "temperature": 21, "current_temperature": living_room,
    })
    hass.states.async_set("climate.slaapkamer", "off", {
        "friendly_name": "Slaapkamer", "temperature": 18, "current_temperature": 17,
    })


def steward_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        options={
            CONF_AI_PROVIDER: "ollama",
            CONF_AI_URL: OLLAMA,
            CONF_AI_AIRCO: True,
            CONF_AI_CLIMATES: ["climate.woonkamer", "climate.slaapkamer"],
            CONF_AI_PERSONS: ["person.mischa"],
            CONF_AI_NOTIFY: "notify.mobile_app_phone",
            CONF_AI_THRESHOLD: 0.5,
        },
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def steward(hass: HomeAssistant, monkeypatch):
    """A running steward; stopped again afterwards so no timer is left."""
    # no Ollama to ask whether the model is there
    async def nothing(self):
        return None

    monkeypatch.setattr(Assistant, "_ensure_model", nothing)
    running: list[Assistant] = []

    async def start(provider, coordinator=None, entry=None):
        helper = Assistant(
            hass, entry or steward_entry(hass), coordinator or Coordinator(), provider=provider
        )
        await helper.async_start()
        running.append(helper)
        return helper

    yield start
    for helper in running:
        await helper.async_stop()


async def test_it_asks_and_switches_off_only_after_ja(hass: HomeAssistant, steward):
    house(hass)
    recorder = Recorder(hass)
    provider = Answers({"switch_off": ["climate.woonkamer", "climate.slaapkamer"],
                        "reason": "De piek duurt nog twee uur"})
    helper = await steward(provider)

    await helper._airco_tick()

    # only the one that was on was on offer
    assert provider.asked[0]["fields"][0].options == ("climate.woonkamer",)
    (question,) = recorder.made("notify.mobile_app_phone")
    assert question["title"] == "Airco uitzetten?"
    assert "Woonkamer" in question["message"] and "0.95" in question["message"]
    assert not recorder.made("climate.turn_off")

    confirm, decline = (a["action"] for a in question["data"]["actions"])
    hass.bus.async_fire("mobile_app_notification_action", {"action": confirm})
    await hass.async_block_till_done()

    (off,) = recorder.made("climate.turn_off")
    assert off["entity_id"] == ["climate.woonkamer"]
    assert helper.report()["airco_off"] == ["climate.woonkamer"]
    assert recorder.made("notify.mobile_app_phone")[-1]["title"] == "Airco uit"


async def test_coming_home_puts_it_back_as_it_was(hass: HomeAssistant, steward):
    house(hass)
    recorder = Recorder(hass)
    helper = await steward(Answers({"switch_off": ["climate.woonkamer"], "reason": "duur"}))
    await helper._airco_tick()
    confirm = recorder.made("notify.mobile_app_phone")[0]["data"]["actions"][0]["action"]
    hass.bus.async_fire("mobile_app_notification_action", {"action": confirm})
    await hass.async_block_till_done()

    hass.states.async_set("person.mischa", "home")
    await hass.async_block_till_done()

    assert recorder.made("climate.set_hvac_mode")[-1] == {
        "entity_id": "climate.woonkamer", "hvac_mode": "heat",
    }
    assert recorder.made("climate.set_temperature")[-1]["temperature"] == 21
    assert helper.report()["airco_off"] == []
    assert recorder.made("notify.mobile_app_phone")[-1]["title"] == "Airco terug aan"


async def test_cheaper_power_puts_it_back_too(hass: HomeAssistant, steward):
    house(hass)
    recorder = Recorder(hass)
    coordinator = Coordinator(price=0.95)
    helper = await steward(Answers({"switch_off": ["climate.woonkamer"], "reason": "duur"}),
                           coordinator)
    await helper._airco_tick()
    confirm = recorder.made("notify.mobile_app_phone")[0]["data"]["actions"][0]["action"]
    hass.bus.async_fire("mobile_app_notification_action", {"action": confirm})
    await hass.async_block_till_done()

    coordinator.price = 0.30
    await helper._airco_tick()

    assert recorder.made("climate.set_hvac_mode")
    assert helper.snapshot == []


async def test_what_went_off_comes_back_after_a_restart(hass: HomeAssistant, steward):
    house(hass)
    recorder = Recorder(hass)
    entry = steward_entry(hass)
    coordinator = Coordinator()
    first = await steward(Answers({"switch_off": ["climate.woonkamer"], "reason": "duur"}),
                          coordinator, entry)
    await first._airco_tick()
    confirm = recorder.made("notify.mobile_app_phone")[0]["data"]["actions"][0]["action"]
    hass.bus.async_fire("mobile_app_notification_action", {"action": confirm})
    await hass.async_block_till_done()
    await first.async_stop()

    again = await steward(Answers(), coordinator, entry)
    assert again.report()["airco_off"] == ["climate.woonkamer"]
    hass.states.async_set("person.mischa", "home")
    await hass.async_block_till_done()

    assert recorder.made("climate.set_hvac_mode")[-1]["hvac_mode"] == "heat"


async def test_nee_holds_for_the_dear_stretch(hass: HomeAssistant, steward):
    house(hass)
    recorder = Recorder(hass)
    coordinator = Coordinator()
    provider = Answers({"switch_off": ["climate.woonkamer"], "reason": "duur"},
                       {"switch_off": ["climate.woonkamer"], "reason": "weer duur"})
    helper = await steward(provider, coordinator)
    await helper._airco_tick()
    decline = recorder.made("notify.mobile_app_phone")[0]["data"]["actions"][1]["action"]
    hass.bus.async_fire("mobile_app_notification_action", {"action": decline})
    await hass.async_block_till_done()

    helper.last_airco_ask = None
    await helper._airco_tick()
    assert len(provider.asked) == 1                  # not again this stretch
    assert not recorder.made("climate.turn_off")

    coordinator.price = 0.30                          # the dear hours end
    await helper._airco_tick()
    coordinator.price = 0.95                          # and a new stretch begins
    await helper._airco_tick()
    assert len(provider.asked) == 2


async def test_no_answer_is_a_no_for_this_dear_stretch(hass: HomeAssistant, steward):
    """19 December: asked at 14:15, 15:26 and 16:37, nobody answered. No
    answer now holds like a Nee: not again until the dear hours end."""
    house(hass)
    Recorder(hass)
    provider = Answers({"switch_off": ["climate.woonkamer"], "reason": "duur"})
    coordinator = Coordinator(price=0.95)
    helper = await steward(provider, coordinator)
    await helper._airco_tick()

    helper.pending["asked_at"] -= timedelta(minutes=11)
    await helper._airco_tick()

    assert helper.pending is None
    assert helper.declined
    helper.last_airco_ask = None
    helper.quiet_until = None
    await helper._airco_tick()
    assert len(provider.asked) == 1                  # not again this stretch

    coordinator.price = 0.30                          # the dear hours end
    await helper._airco_tick()
    coordinator.price = 0.95                          # and a new stretch begins
    await helper._airco_tick()
    assert len(provider.asked) == 2


async def test_an_answer_to_an_old_question_does_nothing(hass: HomeAssistant, steward):
    house(hass)
    recorder = Recorder(hass)
    helper = await steward(Answers({"switch_off": ["climate.woonkamer"], "reason": "duur"}))
    await helper._airco_tick()

    hass.bus.async_fire("mobile_app_notification_action", {"action": "BM_AIRCO_OFF_19990101"})
    await hass.async_block_till_done()

    assert not recorder.made("climate.turn_off")


async def test_it_does_not_ask_while_someone_is_home(hass: HomeAssistant, steward):
    house(hass, who="home")
    Recorder(hass)
    provider = Answers()
    helper = await steward(provider)

    await helper._airco_tick()

    assert provider.asked == []


async def test_it_does_not_ask_below_the_threshold(hass: HomeAssistant, steward):
    house(hass)
    Recorder(hass)
    provider = Answers()
    helper = await steward(provider, Coordinator(price=0.30))

    await helper._airco_tick()

    assert provider.asked == []


async def test_a_room_outside_the_comfort_bounds_is_not_offered(hass: HomeAssistant, steward):
    house(hass, living_room=14.0)
    Recorder(hass)
    provider = Answers()
    helper = await steward(provider)

    await helper._airco_tick()

    assert provider.asked == []


async def test_what_the_model_names_beyond_the_offer_is_ignored(hass: HomeAssistant, steward):
    house(hass)
    recorder = Recorder(hass)
    helper = await steward(Answers({"switch_off": ["climate.keuken"], "reason": "duur"}))

    await helper._airco_tick()

    assert not recorder.made("notify.mobile_app_phone")
    assert helper.quiet_until is not None


async def test_the_ask_button_asks_now(hass: HomeAssistant, aioclient_mock, monkeypatch):
    entry = await _create_entry(hass, unit_count=1)
    asked: list = []

    async def advise(self):
        asked.append(True)
        return self.report()

    monkeypatch.setattr(assistant_module.Assistant, "async_advise", advise)
    ollama_answers(aioclient_mock)
    result = await choose(hass, entry, "ollama")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_URL: OLLAMA}
    )
    await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_MODEL: "qwen2.5:14b-instruct"}
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "button", "press", {"entity_id": "button.battery_management_ask_ai_advice_now"},
        blocking=True,
    )

    assert asked == [True]


async def test_the_adviser_asks_at_five_past_and_after_tomorrows_prices(
    hass: HomeAssistant, monkeypatch, freezer
):
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    asked: list = []

    async def advise(self):
        asked.append(dt_util.as_local(dt_util.utcnow()).strftime("%H:%M"))
        return self.report()

    async def nothing(self):
        return None

    monkeypatch.setattr(Assistant, "async_advise", advise)
    monkeypatch.setattr(Assistant, "_ensure_model", nothing)
    entry = MockConfigEntry(domain=DOMAIN, options={
        CONF_AI_PROVIDER: "ollama", CONF_AI_URL: OLLAMA, CONF_AI_ADVISER: True,
        CONF_AI_SCHEDULE: "twice",
    })
    entry.add_to_hass(hass)
    freezer.move_to(dt_util.as_utc(dt_util.now().replace(hour=5, minute=0, second=0)))
    helper = Assistant(hass, entry, Coordinator(), provider=Answers())
    await helper.async_start()
    try:
        for hour, minute in ((6, 5), (7, 5), (13, 35)):
            moment = dt_util.as_utc(dt_util.now().replace(hour=hour, minute=minute, second=0))
            freezer.move_to(moment)
            async_fire_time_changed(hass, moment)
            await hass.async_block_till_done()
    finally:
        await helper.async_stop()

    assert asked == ["06:05", "13:35"]                # twice a day: not at 07:05


async def test_switching_the_assistant_off_still_brings_the_airco_back(
    hass: HomeAssistant, steward
):
    house(hass)
    recorder = Recorder(hass)
    entry = steward_entry(hass)
    coordinator = Coordinator()
    first = await steward(Answers({"switch_off": ["climate.woonkamer"], "reason": "duur"}),
                          coordinator, entry)
    await first._airco_tick()
    confirm = recorder.made("notify.mobile_app_phone")[0]["data"]["actions"][0]["action"]
    hass.bus.async_fire("mobile_app_notification_action", {"action": confirm})
    await hass.async_block_till_done()
    await first.async_stop()

    # the owner switches the assistant off while the airco is off
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_AI_PROVIDER: "none"}
    )
    again = Assistant(hass, entry, coordinator)
    await again.async_start()
    try:
        assert again.provider is None
        hass.states.async_set("person.mischa", "home")
        await hass.async_block_till_done()
    finally:
        await again.async_stop()

    assert recorder.made("climate.set_hvac_mode")[-1]["hvac_mode"] == "heat"


def test_the_ai_task_structures_pass_home_assistants_own_checks():
    """What `ai_task.generate_data` does with a structure, done here: every
    selector must be one Home Assistant knows, and a typical answer must pass
    it - an empty airco list included, which is the most common answer."""
    import voluptuous as vol
    from homeassistant.helpers import selector

    from custom_components.battery_management.assistant import (
        ADVISER_FIELDS,
        airco_fields,
        task_structure,
    )

    def schema(fields):
        out = {}
        for key, spec in task_structure(fields).items():
            marker = vol.Required if spec["required"] else vol.Optional
            out[marker(key)] = selector.selector(spec["selector"])
        return vol.Schema(out, extra=vol.PREVENT_EXTRA)

    adviser = schema(ADVISER_FIELDS)
    adviser({"advise": True, "intents": ["minder_verkopen"], "reason": "piek", "hours": 6,
             "sell_floor": 70, "trade_margin": 0.03})
    adviser({"advise": False, "reason": "gewone dag"})
    airco = schema(airco_fields(["climate.woonkamer", "climate.slaapkamer"]))
    airco({"switch_off": ["climate.woonkamer"], "reason": "duur"})
    airco({"switch_off": [], "reason": "niets"})
    with pytest.raises(vol.Invalid):
        airco({"switch_off": ["climate.keuken"], "reason": "niet aangeboden"})


async def test_a_weather_entity_brings_the_days_ahead(hass: HomeAssistant, monkeypatch):
    """Since 2024 a forecast is asked for, not read from an attribute."""
    from homeassistant.exceptions import ServiceValidationError

    from custom_components.battery_management.const import CONF_AI_EXTRA_ENTITIES

    hass.states.async_set("weather.forecast_home", "cloudy", {
        "friendly_name": "Weer", "temperature": 5, "temperature_unit": "°C",
    })
    offered = {"daily": True}

    async def forecasts(call: ServiceCall):
        if not offered.get(call.data["type"]):
            raise ServiceValidationError("not supported")
        if call.data["type"] == "daily":
            items = [
                {"datetime": "2026-12-07T11:00:00+00:00", "condition": "snowy",
                 "temperature": 1, "templow": -3},
                {"datetime": "2026-12-08T11:00:00+00:00", "condition": "cloudy",
                 "temperature": 4, "templow": 0},
            ]
        else:
            items = [
                {"datetime": f"2026-12-06T{h:02d}:00:00+00:00", "condition": "clear-night",
                 "temperature": 3 - h % 3}
                for h in range(18, 24)
            ]
        return {"weather.forecast_home": {"forecast": items}}

    hass.services.async_register(
        "weather", "get_forecasts", forecasts, supports_response=SupportsResponse.ONLY
    )
    entry = MockConfigEntry(domain=DOMAIN, options={
        CONF_AI_PROVIDER: "ollama", CONF_AI_EXTRA_ENTITIES: ["weather.forecast_home"],
    })
    entry.add_to_hass(hass)
    helper = Assistant(hass, entry, Coordinator(), provider=Answers())

    daily = await helper.async_extra_information()
    offered["daily"], offered["hourly"] = False, True
    hourly = await helper.async_extra_information()

    assert daily.splitlines()[0] == "- Weer: cloudy (5 °C)"
    assert daily.splitlines()[1].startswith("  verwachting per dag: ")
    assert "snowy -3/1 °C" in daily and "cloudy 0/4 °C" in daily
    assert hourly.splitlines()[1].startswith("  verwachting per uur: ")
    assert hourly.count("clear-night") == 2          # 18:00 and 21:00


async def test_presence_stays_home_with_a_cloud_provider(hass: HomeAssistant, tmp_path):
    from custom_components.battery_management.const import CONF_AI_SHARE_PATTERNS

    profile = {"presence_text": "Doordeweeks: 09-17 u meestal niemand thuis.",
               "airco_text": "Hoe lang de airco aan staat ..."}
    for provider, options, shared in (
        ("anthropic", {}, False),
        ("anthropic", {CONF_AI_SHARE_PATTERNS: True}, True),
        ("ollama", {}, True),
        ("ollama", {CONF_AI_SHARE_PATTERNS: False}, False),
    ):
        entry = MockConfigEntry(domain=DOMAIN, options={CONF_AI_PROVIDER: provider, **options})
        helper = Assistant(hass, entry, Coordinator(), logbook_dir=str(tmp_path))
        helper.profile = profile
        learned = await helper.async_learned_text()
        assert ("niemand thuis" in learned) is shared, (provider, options)
        assert "airco aan staat" in learned


async def test_the_diary_is_kept_minute_by_minute(hass: HomeAssistant, steward, freezer):
    house(hass)
    Recorder(hass)
    helper = await steward(Answers(), Coordinator(price=0.95))

    await helper._diary_tick()
    freezer.tick(timedelta(seconds=60))
    await helper._diary_tick()

    (day,) = helper.diary.values()
    assert day["import_kwh"]["dear"] == pytest.approx(400 * 60 / 3_600_000, abs=1e-4)
    assert day["soc_at_dear"] == 70
    report = helper.profile_report()
    assert list(report["diary"].values())[0]["soc_at_dear"] == 70



async def test_the_airco_question_knows_when_people_come_home(hass: HomeAssistant, steward):
    house(hass)
    Recorder(hass)
    provider = Answers({"switch_off": [], "reason": "kort"})
    helper = await steward(provider)
    helper.profile = {"presence_text": "Doordeweeks: 09-17 u meestal niemand thuis."}

    await helper._airco_tick()

    assert "09-17 u meestal niemand thuis" in provider.asked[0]["prompt"]


async def test_assist_offers_the_chat_agent_and_it_answers(hass: HomeAssistant, aioclient_mock):
    """Through Home Assistant's own conversation API, as the app and the card do."""
    pytest.importorskip("hassil")
    from homeassistant.components import conversation
    from homeassistant.core import Context
    from homeassistant.setup import async_setup_component

    # always loaded in a real install; the conversation integration needs it
    assert await async_setup_component(hass, "homeassistant", {})
    entry = await _create_entry(hass, unit_count=1)
    aioclient_mock.get(f"{OLLAMA}/api/tags", json={"models": [{"name": "qwen2.5:14b-instruct"}]})
    aioclient_mock.post(f"{OLLAMA}/api/chat", json={"done": True, "message": {"content": json.dumps({
        "ok": True, "answer": "Tot 23:00 levert de accu aan het huis.", "action": "none",
        "hours": None, "minimum_charge": None, "sell_floor": None, "trade_margin": None,
        "price_margin": None, "day_goal": None,
    })}})
    result = await choose(hass, entry, "ollama")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_URL: OLLAMA}
    )
    await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_AI_MODEL: "qwen2.5:14b-instruct"}
    )
    await hass.async_block_till_done()

    agent = next(
        state.entity_id for state in hass.states.async_all("conversation")
        if "battery_management" in state.entity_id
    )
    answer = await conversation.async_converse(
        hass, "Wanneer ontlaad je vanavond?", None, Context(), language="nl", agent_id=agent
    )

    assert answer.response.speech["plain"]["speech"] == "Tot 23:00 levert de accu aan het huis."
    assert answer.conversation_id
    asked = aioclient_mock.mock_calls[-1][2]
    assert "Vraag van de eigenaar: Wanneer ontlaad je vanavond?" in asked["messages"][1]["content"]
    assert hass.states.get("sensor.battery_management_plan_in_words") is not None

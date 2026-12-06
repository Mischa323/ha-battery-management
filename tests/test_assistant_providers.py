"""Where the assistant's answers come from, over real HTTP.

6 December: Ollama on a server of the owner's, any OpenAI-compatible server,
Claude through Anthropic's SDK, or an AI Task Home Assistant already has. A
small server on 127.0.0.1 stands in for all three APIs, so what is tested is
what actually goes over the wire - the request each provider makes and what
it makes of the answer - not a mock of a mock.
"""
from __future__ import annotations

import json

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import web  # noqa: E402

from custom_components.battery_management.assistant import (  # noqa: E402
    ADVISER_FIELDS,
    AiTaskProvider,
    AnthropicProvider,
    AssistantError,
    Field,
    OllamaProvider,
    OpenAIProvider,
    airco_fields,
    json_schema,
    make_provider,
    parse_json,
    task_structure,
)
from custom_components.battery_management.const import (  # noqa: E402
    CONF_AI_API_KEY,
    CONF_AI_MODEL,
    CONF_AI_PROVIDER,
    CONF_AI_TASK_ENTITY,
    CONF_AI_URL,
)

OK = [Field("ok", "boolean", "Altijd true.")]


class FakeServer:
    """Ollama, OpenAI and Anthropic, as far as the assistant uses them."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.tags = ["llama3.2:3b", "qwen2.5:14b-instruct"]
        self.answer: dict | str = {"ok": True}
        self.reject_schema = False
        self.list_models = True
        self.key: str | None = None
        self.stop_reason = "end_turn"
        self.url = ""
        self.session = None
        self.providers: list = []

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/api/tags", self.ollama_tags)
        app.router.add_post("/api/chat", self.ollama_chat)
        app.router.add_post("/api/pull", self.ollama_pull)
        app.router.add_get("/v1/models", self.models)
        app.router.add_post("/v1/chat/completions", self.completions)
        app.router.add_post("/v1/messages", self.messages)
        return app

    async def _seen(self, request: web.Request) -> dict:
        body = await request.json() if request.can_read_body else None
        seen = {
            "method": request.method,
            "path": request.path,
            "headers": {k.lower(): v for k, v in request.headers.items()},
            "query": dict(request.query),
            "body": body,
        }
        self.requests.append(seen)
        return seen

    def _content(self) -> str:
        return self.answer if isinstance(self.answer, str) else json.dumps(self.answer)

    async def ollama_tags(self, request):
        await self._seen(request)
        return web.json_response({"models": [{"name": name} for name in self.tags]})

    async def ollama_chat(self, request):
        seen = await self._seen(request)
        if seen["body"]["model"] not in self.tags:
            return web.json_response(
                {"error": f"model '{seen['body']['model']}' not found, try pulling it first"},
                status=404,
            )
        return web.json_response(
            {"model": seen["body"]["model"], "done": True,
             "message": {"role": "assistant", "content": self._content()}}
        )

    async def ollama_pull(self, request):
        seen = await self._seen(request)
        response = web.StreamResponse()
        await response.prepare(request)
        for step in (
            {"status": "pulling manifest"},
            {"status": "pulling abc", "total": 1000, "completed": 250},
            {"status": "pulling abc", "total": 1000, "completed": 1000},
            {"status": "success"},
        ):
            await response.write((json.dumps(step) + "\n").encode())
        self.tags.append(seen["body"]["model"])
        await response.write_eof()
        return response

    def _authorised(self, seen) -> bool:
        if self.key is None:
            return True
        return seen["headers"].get("authorization") == f"Bearer {self.key}" or (
            seen["headers"].get("x-api-key") == self.key
        )

    async def models(self, request):
        seen = await self._seen(request)
        if not self.list_models:
            return web.json_response({"error": "no such route"}, status=404)
        if not self._authorised(seen):
            return web.json_response({"error": {"message": "bad key"}}, status=401)
        ids = ["claude-opus-5-5", "claude-haiku-5-5"]
        return web.json_response({
            "object": "list",
            "data": [
                {"id": i, "object": "model", "type": "model", "display_name": i,
                 "created_at": "2026-01-01T00:00:00Z"}
                for i in ids
            ],
            "has_more": False, "first_id": ids[0], "last_id": ids[-1],
        })

    async def completions(self, request):
        seen = await self._seen(request)
        if not self._authorised(seen):
            return web.json_response({"error": {"message": "bad key"}}, status=401)
        wanted = (seen["body"].get("response_format") or {}).get("type")
        if self.reject_schema and wanted == "json_schema":
            return web.json_response(
                {"error": {"message": "response_format json_schema is not supported"}},
                status=400,
            )
        return web.json_response({
            "choices": [{"index": 0, "message": {"role": "assistant", "content": self._content()}}]
        })

    async def messages(self, request):
        seen = await self._seen(request)
        if not self._authorised(seen):
            return web.json_response(
                {"type": "error", "error": {"type": "authentication_error", "message": "bad key"}},
                status=401,
            )
        return web.json_response({
            "id": "msg_1", "type": "message", "role": "assistant",
            "model": seen["body"]["model"],
            "content": [{"type": "text", "text": self._content()}],
            "stop_reason": self.stop_reason, "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 5},
        })


@pytest.fixture
async def server(request):
    try:
        import pytest_socket  # noqa: F401 - Home Assistant's test plugin blocks sockets
    except ImportError:
        pass
    else:
        request.getfixturevalue("socket_enabled")
    fake = FakeServer()
    runner = web.AppRunner(fake.app())
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    fake.url = f"http://127.0.0.1:{port}"
    async with aiohttp.ClientSession() as session:
        fake.session = session
        yield fake
        for provider in fake.providers:
            await provider.async_close()
    await runner.cleanup()


def ollama(server, model="qwen2.5:14b-instruct") -> OllamaProvider:
    return OllamaProvider(
        None, {CONF_AI_URL: server.url + "/", CONF_AI_MODEL: model}, session=server.session
    )


def openai(server, **config) -> OpenAIProvider:
    return OpenAIProvider(
        None, {CONF_AI_URL: server.url + "/v1", CONF_AI_MODEL: "local-model", **config},
        session=server.session,
    )


# -- the shape of an answer ---------------------------------------------------------


def test_every_field_is_required_and_an_untouched_knob_is_null():
    schema = json_schema(ADVISER_FIELDS)

    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {f.name for f in ADVISER_FIELDS}
    assert schema["properties"]["advise"]["type"] == "boolean"
    knob = schema["properties"]["sell_floor"]
    assert {"type": "null"} in knob["anyOf"]
    # Claude's structured outputs refuse numeric bounds: they are in words
    for prop in schema["properties"].values():
        for shape in prop.get("anyOf", [prop]):
            assert not {"minimum", "maximum"} & set(shape)
    assert "20 tot 100" in knob["description"]


def test_an_airco_choice_is_limited_to_the_ones_on_offer():
    schema = json_schema(airco_fields(["climate.woonkamer"]))

    items = schema["properties"]["switch_off"]["items"]
    assert items["enum"] == ["climate.woonkamer"]


def test_the_same_answer_as_an_ai_task_structure():
    structure = task_structure(ADVISER_FIELDS + airco_fields(["climate.a", "climate.b"]))

    assert structure["advise"] == {
        "description": ADVISER_FIELDS[0].description, "required": True,
        "selector": {"boolean": {}},
    }
    assert structure["sell_floor"]["required"] is False
    assert structure["sell_floor"]["selector"]["number"]["mode"] == "box"
    assert structure["switch_off"]["selector"] == {
        "select": {"options": ["climate.a", "climate.b"], "multiple": True}
    }


def test_json_is_found_however_the_model_wraps_it():
    assert parse_json('{"ok": true}') == {"ok": True}
    assert parse_json('```json\n{"ok": true}\n```') == {"ok": True}
    assert parse_json('Hier is het antwoord: {"ok": true} - succes') == {"ok": True}
    with pytest.raises(AssistantError) as err:
        parse_json("Ik weet het niet")
    assert err.value.kind == "bad_answer"


def test_the_settings_name_the_provider():
    assert isinstance(make_provider(None, {CONF_AI_PROVIDER: "ollama"}), OllamaProvider)
    assert isinstance(make_provider(None, {CONF_AI_PROVIDER: "openai"}), OpenAIProvider)
    assert isinstance(make_provider(None, {CONF_AI_PROVIDER: "anthropic"}), AnthropicProvider)
    assert isinstance(make_provider(None, {CONF_AI_PROVIDER: "ai_task"}), AiTaskProvider)
    assert make_provider(None, {CONF_AI_PROVIDER: "none"}) is None
    assert make_provider(None, {}) is None


# -- Ollama ---------------------------------------------------------------------------


async def test_ollama_lists_its_models(server):
    assert await ollama(server).async_models() == ["llama3.2:3b", "qwen2.5:14b-instruct"]
    assert await ollama(server).async_has_model()
    assert not await ollama(server, "mistral").async_has_model()


async def test_ollama_is_asked_for_the_schema_and_answers_in_it(server):
    server.answer = {"advise": True, "reason": "piek", "hours": 6, "minimum_charge": None,
                     "sell_floor": 70, "trade_margin": None, "price_margin": None, "day_goal": None}

    answer = await ollama(server).async_generate("advice", "systeem", "vraag", ADVISER_FIELDS)

    assert answer["sell_floor"] == 70
    (chat,) = [r for r in server.requests if r["path"] == "/api/chat"]
    body = chat["body"]
    assert body["stream"] is False
    assert body["format"] == json_schema(ADVISER_FIELDS)
    assert body["messages"] == [
        {"role": "system", "content": "systeem"},
        {"role": "user", "content": "vraag"},
    ]
    assert body["options"]["num_ctx"] >= 8192


async def test_a_model_ollama_does_not_have_says_so(server):
    with pytest.raises(AssistantError) as err:
        await ollama(server, "mistral").async_generate("t", "s", "p", OK)

    assert err.value.kind == "model_missing"


async def test_ollama_downloads_a_missing_model_and_reports_progress(server):
    seen = []

    await ollama(server, "mistral").async_pull(seen.append)

    assert 0.25 in seen and 1.0 in seen
    assert await ollama(server, "mistral").async_has_model()


async def test_nobody_at_the_address_is_cannot_connect(server):
    provider = OllamaProvider(
        None, {CONF_AI_URL: "http://127.0.0.1:9"}, session=server.session
    )

    with pytest.raises(AssistantError) as err:
        await provider.async_models()

    assert err.value.kind == "cannot_connect"


async def test_something_else_at_the_address_is_cannot_connect(server):
    # an OpenAI-compatible server has no /api/tags: not an Ollama
    provider = OllamaProvider(
        None, {CONF_AI_URL: server.url + "/v1"}, session=server.session
    )

    with pytest.raises(AssistantError) as err:
        await provider.async_models()

    assert err.value.kind == "cannot_connect"


# -- OpenAI-compatible ----------------------------------------------------------------


async def test_an_openai_server_is_asked_for_the_schema(server):
    answer = await openai(server).async_generate("connection test", "s", "p", OK)

    assert answer == {"ok": True}
    (call,) = [r for r in server.requests if r["path"] == "/v1/chat/completions"]
    wanted = call["body"]["response_format"]
    assert wanted["type"] == "json_schema"
    assert wanted["json_schema"]["schema"] == json_schema(OK)
    assert wanted["json_schema"]["name"] == "connection_test"
    assert "authorization" not in call["headers"]       # no key, no header


async def test_a_server_without_schemas_gets_plain_json_and_the_schema_in_words(server):
    server.reject_schema = True

    answer = await openai(server).async_generate("t", "s", "p", OK)

    assert answer == {"ok": True}
    first, second = [r for r in server.requests if r["path"] == "/v1/chat/completions"]
    assert first["body"]["response_format"]["type"] == "json_schema"
    assert second["body"]["response_format"] == {"type": "json_object"}
    assert '"ok"' in second["body"]["messages"][1]["content"]


async def test_the_key_goes_along_and_a_wrong_one_is_invalid_auth(server):
    server.key = "sk-secret"

    assert await openai(server, **{CONF_AI_API_KEY: "sk-secret"}).async_models()
    with pytest.raises(AssistantError) as err:
        await openai(server, **{CONF_AI_API_KEY: "sk-wrong"}).async_generate("t", "s", "p", OK)
    assert err.value.kind == "invalid_auth"


async def test_a_server_that_lists_no_models_lets_you_type_one(server):
    server.list_models = False

    assert await openai(server).async_models() == []


async def test_a_fenced_answer_from_a_local_model_still_reads(server):
    server.answer = 'Natuurlijk!\n```json\n{"ok": true}\n```'

    assert await openai(server).async_generate("t", "s", "p", OK) == {"ok": True}


# -- Claude, through Anthropic's own SDK ---------------------------------------------


class FakeHass:
    """Runs executor jobs inline; that is all the SDK client needs."""

    async def async_add_executor_job(self, func, *args):
        return func(*args)


def claude(server, model="claude-opus-5-5", key="sk-ant-test") -> AnthropicProvider:
    anthropic = pytest.importorskip("anthropic")
    client = anthropic.AsyncAnthropic(api_key=key, base_url=server.url, max_retries=0)
    provider = AnthropicProvider(
        FakeHass(), {CONF_AI_MODEL: model, CONF_AI_API_KEY: key}, client=client
    )
    server.providers.append(provider)
    return provider


async def test_claude_gets_structured_outputs_and_the_fallback(server):
    """The real SDK, whichever release is installed: what reaches the wire."""
    server.answer = {"ok": True}

    answer = await claude(server).async_generate("t", "systeem", "vraag", OK)

    assert answer == {"ok": True}
    (call,) = [r for r in server.requests if r["path"] == "/v1/messages"]
    body = call["body"]
    assert body["model"] == "claude-opus-5-5"
    assert body["system"] == "systeem"
    assert body["messages"] == [{"role": "user", "content": "vraag"}]
    assert body["output_config"]["format"] == {"type": "json_schema", "schema": json_schema(OK)}
    assert body["output_config"]["effort"] == "medium"
    assert body["fallbacks"] == "default"
    assert "thinking" not in body          # always on for Opus 5.5: not sent
    assert "server-side-fallback-2026-07-01" in call["headers"].get("anthropic-beta", "")
    # older SDK releases send the key as x-api-key, newer ones as a bearer token
    assert "sk-ant-test" in (
        call["headers"].get("x-api-key", ""), call["headers"].get("authorization", "")[7:]
    )


async def test_an_older_claude_gets_no_effort_and_no_fallback(server):
    await claude(server, model="claude-haiku-4-5").async_generate("t", "s", "p", OK)

    (call,) = [r for r in server.requests if r["path"] == "/v1/messages"]
    assert "fallbacks" not in call["body"]
    assert "effort" not in call["body"]["output_config"]
    assert "server-side-fallback" not in call["headers"].get("anthropic-beta", "")


async def test_claude_lists_the_models_of_the_account(server):
    assert await claude(server).async_models() == ["claude-opus-5-5", "claude-haiku-5-5"]


async def test_a_wrong_claude_key_is_invalid_auth(server):
    server.key = "sk-ant-right"

    with pytest.raises(AssistantError) as err:
        await claude(server, key="sk-ant-wrong").async_generate("t", "s", "p", OK)

    assert err.value.kind == "invalid_auth"


async def test_a_refusal_is_not_read_as_an_answer(server):
    server.stop_reason = "refusal"

    with pytest.raises(AssistantError) as err:
        await claude(server).async_generate("t", "s", "p", OK)

    assert err.value.kind == "refused"


# -- an AI Task Home Assistant already has -------------------------------------------


class TaskServices:
    def __init__(self, answer) -> None:
        self.answer = answer
        self.calls: list = []

    async def async_call(self, domain, service, data, blocking=False, return_response=False):
        self.calls.append((domain, service, data, blocking, return_response))
        return {"conversation_id": "x", "data": self.answer}


async def test_an_ai_task_is_asked_with_a_structure():
    hass = type("Hass", (), {})()
    hass.services = TaskServices({"ok": True})
    provider = AiTaskProvider(hass, {CONF_AI_TASK_ENTITY: "ai_task.ollama_ai_task"})

    assert await provider.async_generate("connection test", "systeem", "vraag", OK) == {"ok": True}

    ((domain, service, data, blocking, response),) = hass.services.calls
    assert (domain, service, blocking, response) == ("ai_task", "generate_data", True, True)
    assert data["entity_id"] == "ai_task.ollama_ai_task"
    assert data["structure"] == task_structure(OK)
    assert data["instructions"].startswith("systeem") and data["instructions"].endswith("vraag")


async def test_an_ai_task_that_answers_in_text_is_still_read():
    hass = type("Hass", (), {})()
    hass.services = TaskServices('{"ok": true}')

    provider = AiTaskProvider(hass, {CONF_AI_TASK_ENTITY: "ai_task.x"})

    assert await provider.async_generate("t", "s", "p", OK) == {"ok": True}

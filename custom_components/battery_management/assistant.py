"""The assistant: a language model asked from inside the integration (6 December).

The blueprints of 3 December worked, and asked a lot of the owner: an AI Task
from another integration, two blueprints to import and fill in, a notify
service to look up. This does the same from Battery Management's own settings:
pick where the answers come from, say what it may do, done.

Where the answers come from (`Provider`):

- **Ollama** on a server of your own, over its HTTP API. A missing model is
  downloaded by itself.
- **Claude**, through Anthropic's own Python SDK. It is installed the first
  time it is chosen, not before: a battery controller must never fail to
  start over a package for a feature nobody switched on.
- **Any OpenAI-compatible server**: OpenAI, LM Studio, vLLM, llama.cpp,
  LocalAI, OpenRouter, Gemini's compatibility endpoint.
- **An AI Task entity** Home Assistant already has, which covers every
  provider it has an integration for.

What it may do (`Assistant`):

- **The adviser** turns the five knobs of 3 December within their bounds, as
  the blueprint did: hourly or twice a day, shadow until "AI-advies
  toepassen" is on. Every decision is still the algorithm's.
- **The airco steward** asks on your phone whether an airco may go off while
  nobody is home and power is dear. Nothing is switched without a Ja, and
  what was switched off comes back by itself.

Every answer has a fixed shape (`Field`), asked of each provider in its own
way: a JSON schema for Ollama, OpenAI and Claude, a structure for an AI Task.
What comes back is checked here as well - a model is a suggestion, not an
authority.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.util import dt as dt_util

from .const import (
    ADVICE_KNOBS,
    CONF_AI_ADVISER,
    CONF_AI_AIRCO,
    CONF_AI_API_KEY,
    CONF_AI_CLIMATES,
    CONF_AI_EXTRA_ENTITIES,
    CONF_AI_MAX_TEMP,
    CONF_AI_MIN_TEMP,
    CONF_AI_MODEL,
    CONF_AI_NOTE,
    CONF_AI_NOTIFY,
    CONF_AI_PERSONS,
    CONF_AI_PROVIDER,
    CONF_AI_SCHEDULE,
    CONF_AI_TASK_ENTITY,
    CONF_AI_THRESHOLD,
    CONF_AI_URL,
    DEFAULT_AI_MAX_TEMP,
    DEFAULT_AI_MIN_TEMP,
    DEFAULT_AI_THRESHOLD,
    DEFAULT_ANTHROPIC_MODEL,
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OPENAI_URL,
    DOMAIN,
    PROVIDER_AI_TASK,
    PROVIDER_ANTHROPIC,
    PROVIDER_NONE,
    PROVIDER_OLLAMA,
    PROVIDER_OPENAI,
    SCHEDULE_HOURLY,
    SCHEDULE_TWICE,
)

_LOGGER = logging.getLogger(__name__)

#: the oldest SDK the calls below are written against; the version Home
#: Assistant's own Anthropic integration pinned in 2026.2 satisfies it
ANTHROPIC_REQUIREMENT = "anthropic>=0.75.0"
#: Claude models that take `fallbacks: "default"`: a declined request is run
#: again on the model Anthropic recommends for it, inside the same call
ANTHROPIC_FALLBACK_MODELS = frozenset(
    {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}
)
ANTHROPIC_FALLBACK_BETA = "server-side-fallback-2026-07-01"
#: the generation that takes `output_config.effort`
_ANTHROPIC_EFFORT = re.compile(r"^claude-(opus|sonnet|haiku|fable|mythos)-5")

#: a 14B model on a 12 GB card takes a while to load the first time
HTTP_TIMEOUT_S = 180
#: how long the phone's question stays open
QUESTION_MINUTES = 10
#: after no answer, or nothing worth switching off, before asking again
QUIET_MINUTES = 60
#: how often the airco question may be put to the model at all
ASK_EVERY_MINUTES = 15
#: what the store under the assistant is called
STORE_VERSION = 1


class AssistantError(Exception):
    """A provider could not give an answer. `kind` says what went wrong."""

    def __init__(self, kind: str, detail: str = "") -> None:
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind
        self.detail = detail


# -- the shape of an answer ------------------------------------------------------


@dataclass(frozen=True)
class Field:
    """One field of an answer. `choices` is a list picked from `options`."""

    name: str
    kind: str          # boolean | string | number | integer | choices
    description: str
    nullable: bool = False
    options: tuple[str, ...] = ()


def json_schema(fields: list[Field]) -> dict:
    """The answer as a JSON schema every structured-output API accepts.

    Every field is required and an untouched one is null, rather than
    optional: OpenAI's strict mode and Anthropic's structured outputs both want
    it that way, and a small model fills in a fixed form more reliably than it
    decides which fields to leave out. No numeric bounds either - Claude's
    structured outputs refuse them; the bounds are in the descriptions and
    `set_advice` holds them.
    """
    properties: dict[str, dict] = {}
    for item in fields:
        if item.kind == "choices":
            prop: dict = {"type": "array", "items": {"type": "string", "enum": list(item.options)}}
        else:
            prop = {"type": item.kind}
        if item.nullable:
            prop = {"anyOf": [prop, {"type": "null"}]}
        prop["description"] = item.description
        properties[item.name] = prop
    return {
        "type": "object",
        "properties": properties,
        "required": [item.name for item in fields],
        "additionalProperties": False,
    }


def task_structure(fields: list[Field]) -> dict:
    """The same answer as the `structure` of `ai_task.generate_data`."""
    out: dict[str, dict] = {}
    for item in fields:
        if item.kind == "boolean":
            chosen: dict = {"boolean": {}}
        elif item.kind == "string":
            chosen = {"text": {}}
        elif item.kind in ("number", "integer"):
            chosen = {"number": {"mode": "box", "step": 1 if item.kind == "integer" else "any"}}
        else:
            chosen = {"select": {"options": list(item.options), "multiple": True}}
        out[item.name] = {
            "description": item.description,
            "required": not item.nullable,
            "selector": chosen,
        }
    return out


def parse_json(text: str) -> dict:
    """The JSON object in a model's text, fenced or bare, or an error."""
    text = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        data = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        try:
            data = json.loads(text[start : end + 1]) if 0 <= start < end else None
        except ValueError:
            data = None
    if not isinstance(data, dict):
        raise AssistantError("bad_answer", text[:200])
    return data


def _schema_hint(fields: list[Field]) -> str:
    """For a server that ignores the requested format: say it in words."""
    return (
        "\n\nAntwoord uitsluitend met één JSON-object volgens dit schema, zonder "
        "uitleg eromheen:\n" + json.dumps(json_schema(fields), ensure_ascii=False)
    )


# -- where the answers come from -------------------------------------------------


class Provider:
    """Asks one model for a structured answer."""

    kind = PROVIDER_NONE

    def __init__(self, hass, config: dict, *, session=None) -> None:
        self.hass = hass
        self.config = config
        self._session = session

    @property
    def model(self) -> str:
        return str(self.config.get(CONF_AI_MODEL) or "")

    def describe(self) -> str:
        return f"{self.kind}:{self.model}" if self.model else self.kind

    async def async_models(self) -> list[str]:
        """The models on offer, for the settings screen. Empty when unknown."""
        return []

    async def async_close(self) -> None:
        """Let go of anything held open. Home Assistant's own session stays."""

    async def async_generate(
        self, task: str, system: str, prompt: str, fields: list[Field]
    ) -> dict:
        raise NotImplementedError

    # -- plain HTTP, for the servers that speak it -------------------------------

    def _http(self):
        if self._session is None:
            from homeassistant.helpers.aiohttp_client import async_get_clientsession

            self._session = async_get_clientsession(self.hass)
        return self._session

    async def _request(
        self,
        method: str,
        url: str,
        payload: dict | None = None,
        headers: dict | None = None,
        timeout: float = HTTP_TIMEOUT_S,
    ) -> dict:
        try:
            import aiohttp

            limit = aiohttp.ClientTimeout(total=timeout)
            failures: tuple = (aiohttp.ClientError, asyncio.TimeoutError, OSError)
        except ImportError:      # the stubbed test run, with a fake session
            limit = None
            failures = (asyncio.TimeoutError, OSError, ConnectionError)
        try:
            async with self._http().request(
                method, url, json=payload, headers=headers or {}, timeout=limit
            ) as response:
                text = await response.text()
                status = response.status
        except failures as err:
            raise AssistantError("cannot_connect", f"{url}: {err}") from err
        if status in (401, 403):
            raise AssistantError("invalid_auth", text[:200])
        if status == 404:
            raise AssistantError("not_found", f"{url}: {text[:200]}")
        if status >= 400:
            raise AssistantError("server_error", f"{status}: {text[:300]}")
        try:
            return json.loads(text) if text.strip() else {}
        except ValueError as err:
            raise AssistantError("bad_answer", text[:200]) from err


class OllamaProvider(Provider):
    """Ollama's own API: the model list, structured chat, and downloads."""

    kind = PROVIDER_OLLAMA

    @property
    def url(self) -> str:
        return str(self.config.get(CONF_AI_URL) or "").rstrip("/")

    @property
    def model(self) -> str:
        return str(self.config.get(CONF_AI_MODEL) or DEFAULT_OLLAMA_MODEL)

    async def async_models(self) -> list[str]:
        try:
            data = await self._request("GET", f"{self.url}/api/tags", timeout=15)
        except AssistantError as err:
            if err.kind == "not_found":      # something answers, but not Ollama
                raise AssistantError("cannot_connect", err.detail) from err
            raise
        return sorted(str(m.get("name")) for m in data.get("models") or [] if m.get("name"))

    async def async_has_model(self) -> bool:
        names = await self.async_models()
        wanted = self.model if ":" in self.model else f"{self.model}:latest"
        return wanted in names or self.model in names

    async def async_generate(self, task, system, prompt, fields) -> dict:
        try:
            data = await self._chat(system, prompt, fields)
        except AssistantError as err:
            if err.kind == "not_found":      # "model ... not found, try pulling it first"
                raise AssistantError("model_missing", err.detail) from err
            raise
        return parse_json(str((data.get("message") or {}).get("content") or ""))

    async def _chat(self, system, prompt, fields) -> dict:
        return await self._request(
            "POST",
            f"{self.url}/api/chat",
            {
                "model": self.model,
                "stream": False,
                "format": json_schema(fields),
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                # steady answers, and room for the 36 hours of context
                "options": {"temperature": 0.2, "num_ctx": 8192},
                # long enough to stay loaded from one hourly question to the next
                "keep_alive": "65m",
            },
        )

    async def async_pull(self, progress) -> None:
        """Download the model, reporting `progress(fraction or None)` on the way."""
        try:
            import aiohttp

            limit = aiohttp.ClientTimeout(total=None, sock_read=600)
            failures: tuple = (aiohttp.ClientError, asyncio.TimeoutError, OSError)
        except ImportError:
            limit = None
            failures = (asyncio.TimeoutError, OSError, ConnectionError)
        try:
            async with self._http().request(
                "POST",
                f"{self.url}/api/pull",
                json={"model": self.model, "stream": True},
                timeout=limit,
            ) as response:
                if response.status >= 400:
                    raise AssistantError("server_error", (await response.text())[:300])
                async for raw in response.content:
                    line = raw.decode("utf-8", "replace").strip() if isinstance(raw, bytes) else str(raw).strip()
                    if not line:
                        continue
                    try:
                        step = json.loads(line)
                    except ValueError:
                        continue
                    if step.get("error"):
                        raise AssistantError("model_missing", str(step["error"])[:300])
                    total, done = step.get("total"), step.get("completed")
                    progress(done / total if total and done is not None else None)
                    if step.get("status") == "success":
                        return
        except failures as err:
            raise AssistantError("cannot_connect", str(err)) from err
        raise AssistantError("model_missing", "the download ended without success")


class OpenAIProvider(Provider):
    """Any server that speaks OpenAI's chat completions.

    Asks for a JSON schema first, as OpenAI, LM Studio, vLLM and llama.cpp
    understand. A server that refuses that is asked for plain JSON, and one
    that refuses that too simply gets the schema in words.
    """

    kind = PROVIDER_OPENAI

    @property
    def url(self) -> str:
        return str(self.config.get(CONF_AI_URL) or DEFAULT_OPENAI_URL).rstrip("/")

    def _headers(self) -> dict:
        key = str(self.config.get(CONF_AI_API_KEY) or "").strip()
        return {"Authorization": f"Bearer {key}"} if key else {}

    async def async_models(self) -> list[str]:
        try:
            data = await self._request(
                "GET", f"{self.url}/models", headers=self._headers(), timeout=15
            )
        except AssistantError as err:
            if err.kind == "not_found":      # not every server lists them: type one in
                return []
            raise
        return sorted(str(m.get("id")) for m in data.get("data") or [] if m.get("id"))

    async def async_generate(self, task, system, prompt, fields) -> dict:
        formats = [
            {
                "type": "json_schema",
                "json_schema": {
                    "name": re.sub(r"[^a-zA-Z0-9_-]", "_", task)[:64],
                    "schema": json_schema(fields),
                    "strict": False,
                },
            },
            {"type": "json_object"},
            None,
        ]
        last: AssistantError | None = None
        for wanted in formats:
            ask = prompt if wanted and wanted["type"] == "json_schema" else prompt + _schema_hint(fields)
            payload: dict[str, Any] = {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": ask},
                ],
            }
            if wanted:
                payload["response_format"] = wanted
            try:
                data = await self._request(
                    "POST", f"{self.url}/chat/completions", payload, headers=self._headers()
                )
            except AssistantError as err:
                # a 400 about the format: try the next, plainer way of asking
                if err.kind == "server_error" and err.detail[:3] in ("400", "422"):
                    last = err
                    continue
                if err.kind == "not_found":  # OpenAI says 404 for an unknown model
                    raise AssistantError("model_missing", err.detail) from err
                raise
            choice = (data.get("choices") or [{}])[0].get("message") or {}
            content = choice.get("content")
            if isinstance(content, list):     # some servers send parts
                content = "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
            return parse_json(str(content or ""))
        raise last or AssistantError("bad_answer")


class AnthropicProvider(Provider):
    """Claude, through Anthropic's own Python SDK.

    Structured outputs (`output_config.format`) guarantee the JSON. The
    request settings that newer SDK releases have as named arguments go in
    `extra_body`, so the code runs on whichever release Home Assistant has
    installed - its own Anthropic integration pins one too, and the two must
    not fight over it.
    """

    kind = PROVIDER_ANTHROPIC

    def __init__(self, hass, config: dict, *, session=None, client=None) -> None:
        super().__init__(hass, config, session=session)
        self._client = client

    @property
    def model(self) -> str:
        return str(self.config.get(CONF_AI_MODEL) or DEFAULT_ANTHROPIC_MODEL)

    async def _sdk_client(self):
        if self._client is not None:
            return self._client
        try:
            from homeassistant.requirements import async_process_requirements

            try:
                await async_process_requirements(
                    self.hass, DOMAIN, [ANTHROPIC_REQUIREMENT], is_built_in=False
                )
            except TypeError:        # a core without the is_built_in argument
                await async_process_requirements(self.hass, DOMAIN, [ANTHROPIC_REQUIREMENT])
        except ImportError:
            pass
        except Exception as err:  # noqa: BLE001 - whatever pip said, say it
            raise AssistantError("not_installed", str(err)) from err
        key = str(self.config.get(CONF_AI_API_KEY) or "").strip()

        def build():
            import anthropic

            return anthropic.AsyncAnthropic(api_key=key, max_retries=2, timeout=HTTP_TIMEOUT_S)

        try:
            # the SDK loads certificates when it is built: not in the event loop
            self._client = await self.hass.async_add_executor_job(build)
        except ImportError as err:
            raise AssistantError("not_installed", str(err)) from err
        return self._client

    async def async_close(self) -> None:
        if self._client is not None:
            client, self._client = self._client, None
            try:
                await client.close()
            except Exception:  # noqa: BLE001 - closing is best effort
                pass

    @staticmethod
    def _failure(err: Exception) -> AssistantError:
        """The SDK's error, as one of ours - most specific first."""
        try:
            import anthropic
        except ImportError:
            return AssistantError("server_error", str(err))
        if isinstance(err, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
            return AssistantError("invalid_auth", str(err)[:300])
        if isinstance(err, anthropic.NotFoundError):
            return AssistantError("model_missing", str(err)[:300])
        if isinstance(err, anthropic.RateLimitError):
            return AssistantError("server_error", f"rate limited: {str(err)[:200]}")
        if isinstance(err, anthropic.APIStatusError):
            return AssistantError("server_error", f"{err.status_code}: {str(err)[:300]}")
        if isinstance(err, anthropic.APIConnectionError):     # timeouts included
            return AssistantError("cannot_connect", str(err)[:300])
        return AssistantError("server_error", str(err)[:300])

    async def async_models(self) -> list[str]:
        client = await self._sdk_client()
        try:
            return sorted([model.id async for model in client.models.list()], reverse=True)
        except AssistantError:
            raise
        except Exception as err:  # noqa: BLE001 - mapped below
            raise self._failure(err) from err

    async def async_generate(self, task, system, prompt, fields) -> dict:
        client = await self._sdk_client()
        output_config: dict[str, Any] = {
            "format": {"type": "json_schema", "schema": json_schema(fields)}
        }
        if _ANTHROPIC_EFFORT.match(self.model):
            # Opus 5.5 defaults to medium as well; said out loud so a model
            # change does not quietly change it
            output_config["effort"] = "medium"
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 16000,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
        }
        try:
            if self.model in ANTHROPIC_FALLBACK_MODELS:
                response = await client.beta.messages.create(
                    **request,
                    betas=[ANTHROPIC_FALLBACK_BETA],
                    extra_body={"output_config": output_config, "fallbacks": "default"},
                )
            else:
                response = await client.messages.create(
                    **request, extra_body={"output_config": output_config}
                )
        except Exception as err:  # noqa: BLE001 - mapped below
            raise self._failure(err) from err
        if response.stop_reason == "refusal":
            raise AssistantError("refused", str(getattr(response, "stop_details", "") or ""))
        if response.stop_reason == "max_tokens":
            raise AssistantError("bad_answer", "the answer was cut off at max_tokens")
        text = "".join(
            block.text for block in response.content if getattr(block, "type", "") == "text"
        )
        return parse_json(text)


class AiTaskProvider(Provider):
    """An AI Task entity Home Assistant already has: Google, OpenAI, Ollama..."""

    kind = PROVIDER_AI_TASK

    @property
    def entity_id(self) -> str:
        return str(self.config.get(CONF_AI_TASK_ENTITY) or "")

    @property
    def model(self) -> str:
        return self.entity_id

    async def async_generate(self, task, system, prompt, fields) -> dict:
        try:
            response = await self.hass.services.async_call(
                "ai_task",
                "generate_data",
                {
                    "entity_id": self.entity_id,
                    "task_name": task,
                    "instructions": f"{system}\n\n{prompt}",
                    "structure": task_structure(fields),
                },
                blocking=True,
                return_response=True,
            )
        except Exception as err:  # noqa: BLE001 - Home Assistant says what it was
            raise AssistantError("server_error", str(err)[:300]) from err
        data = (response or {}).get("data")
        if isinstance(data, str):
            data = parse_json(data)
        if not isinstance(data, dict):
            raise AssistantError("bad_answer", str(data)[:200])
        return data


PROVIDER_CLASSES: dict[str, type[Provider]] = {
    PROVIDER_OLLAMA: OllamaProvider,
    PROVIDER_OPENAI: OpenAIProvider,
    PROVIDER_ANTHROPIC: AnthropicProvider,
    PROVIDER_AI_TASK: AiTaskProvider,
}


def make_provider(hass, config: dict, **kwargs) -> Provider | None:
    """The provider the settings name, or None when there is none."""
    cls = PROVIDER_CLASSES.get(str(config.get(CONF_AI_PROVIDER) or PROVIDER_NONE))
    return cls(hass, config, **kwargs) if cls else None


# -- what is asked ----------------------------------------------------------------

ADVISER_SYSTEM = """Je bent de energie-adviseur van een thuisbatterij met een dynamisch \
stroomcontract. Een algoritme stuurt de accu zelf, elke 15 seconden. Jij mag alleen \
voor de komende uren (maximaal 24) een paar instellingen bijstellen, en alleen als \
daar een duidelijke reden voor is. Bij twijfel geef je geen advies: advise = false.

Wat je mag bijstellen (null = laten zoals het is):
- minimum_charge (0-80 %): wat de accu vasthoudt voor de piek. Hoger als er een \
uitzonderlijk dure piek komt die de accu anders niet haalt.
- sell_floor (20-100 %): tot hoe ver verkopen aan het net mag. Hoger (100 = niet \
verkopen) als het huis de stroom later zelf duurder nodig heeft.
- trade_margin (0-0.20 EUR/kWh): minimale winst per verkochte kWh. Hoger om alleen \
in de duurste kwartieren te verkopen.
- price_margin (0-0.10 EUR/kWh): hoeveel goedkoper inkopen moet zijn dan de dure \
uren. Lager om op een dure dag ruimer in te kopen.
- day_goal (0-60 kWh): hoeveel de accu vandaag laadt.

Regels:
1. Reken niet zelf met prijzen. Gebruik de conclusies uit de context: per uur de \
prijs, de rol (cheap, normal, dear) en wat het plan doet (buy, sell, hold), wanneer \
de accu leeg is (empty_at) en hoeveel er dan tekort is (short_kwh).
2. Alleen advies bij een duidelijke reden: een uitzonderlijk dure piek, een tekort \
in de piek, of iets bijzonders uit de extra informatie.
3. Blijf binnen knobs.bounds. knobs.own zijn de eigen instellingen van de eigenaar; \
wijk daar alleen van af als het echt helpt.
4. hours: hoe lang het advies geldt (1-24), tot na de piek waar het om gaat.
5. reason: een korte Nederlandse zin die zegt waarom (of waarom niet)."""

ADVISER_FIELDS = [
    Field("advise", "boolean", "Is er vandaag een duidelijke reden om iets bij te stellen?"),
    Field("reason", "string", "Een korte Nederlandse zin waarom (of waarom niet)."),
    Field("hours", "integer", "Hoeveel uur het advies geldt, 1 tot 24.", nullable=True),
    Field("minimum_charge", "number", "Minimaal laden in procent, 0 tot 80, of null.", nullable=True),
    Field("sell_floor", "number", "Verkopen tot hoogstens dit percentage, 20 tot 100, of null.", nullable=True),
    Field("trade_margin", "number", "Minimale winst bij verkopen in EUR/kWh, 0 tot 0.20, of null.", nullable=True),
    Field("price_margin", "number", "Prijsmarge bij inkopen in EUR/kWh, 0 tot 0.10, of null.", nullable=True),
    Field("day_goal", "number", "Dagdoel in kWh, 0 tot 60, of null.", nullable=True),
]

AIRCO_SYSTEM = """Je helpt een huishouden stroom te besparen. Niemand is thuis en de \
stroom is nu duur. Kies welke airco's je voorstelt uit te zetten tot er iemand \
thuiskomt of de dure uren voorbij zijn. De eigenaar krijgt het voorstel op de \
telefoon en beslist zelf.

Doe alleen een voorstel als het zinvol is: de dure uren duren nog even, en de kamer \
blijft binnen een redelijke temperatuur. Bij twijfel: een lege lijst. Reken niet \
zelf met prijzen; gebruik de rollen per uur."""


def airco_fields(candidates: list[str]) -> list[Field]:
    return [
        Field(
            "switch_off",
            "choices",
            "De airco's om uit te zetten; een lege lijst is niets doen.",
            options=tuple(candidates),
        ),
        Field("reason", "string", "Een korte Nederlandse zin waarom."),
    ]


# -- what it does with the answers -------------------------------------------------


def _with_unit(value, unit) -> str:
    return f"{value} {unit}" if unit and value not in (None, "unknown", "unavailable") else str(value)


def describe_state(entity_id: str, state) -> str:
    """One entity as one line a model can read: "- Outdoor: 4.5 °C".

    The bare state is "4.5" - a temperature, a price or a percentage, the
    model has to guess. A weather entity's state is only "rainy", a calendar's
    only "on"; what matters is in the attributes, so the useful ones come along.
    """
    attrs = state.attributes
    name = attrs.get("friendly_name") or entity_id
    domain = entity_id.split(".", 1)[0]
    line = f"- {name}: {_with_unit(state.state, attrs.get('unit_of_measurement'))}"
    extras: list[str] = []
    if domain == "weather":
        if attrs.get("temperature") is not None:
            extras.append(_with_unit(attrs["temperature"], attrs.get("temperature_unit") or "°C"))
        if attrs.get("humidity") is not None:
            extras.append(f"luchtvochtigheid {attrs['humidity']} %")
        if attrs.get("wind_speed") is not None:
            extras.append("wind " + _with_unit(attrs["wind_speed"], attrs.get("wind_speed_unit")))
    elif domain == "calendar" and attrs.get("message"):
        now_or_next = "nu" if state.state == "on" else "volgende"
        extras.append(
            f"{now_or_next}: {attrs['message']} van {attrs.get('start_time')} tot {attrs.get('end_time')}"
        )
    elif domain == "climate":
        if attrs.get("hvac_action"):
            extras.append(f"bezig: {attrs['hvac_action']}")
        if attrs.get("current_temperature") is not None:
            extras.append(f"binnen {attrs['current_temperature']} °C")
        if attrs.get("temperature") is not None:
            extras.append(f"ingesteld op {attrs['temperature']} °C")
    return line + (f" ({', '.join(extras)})" if extras else "")


class Assistant:
    """Runs what the owner switched on, with the provider the owner chose."""

    def __init__(self, hass, entry, coordinator, *, provider: Provider | None = None) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self.config = {**entry.data, **entry.options}
        self.provider = provider if provider is not None else make_provider(hass, self.config)
        self.status: dict[str, Any] = {}
        self.busy = False
        self.download: float | None = None
        self.downloading = False
        self.snapshot: list[dict] = []
        self.declined = False
        self.pending: dict | None = None
        self.quiet_until: datetime | None = None
        self.last_airco_ask: datetime | None = None
        self._unsubs: list = []
        self._tasks: set = set()
        self._store = None

    # -- settings --------------------------------------------------------------

    @property
    def adviser_on(self) -> bool:
        return self.provider is not None and bool(self.config.get(CONF_AI_ADVISER))

    @property
    def airco_on(self) -> bool:
        return (
            self.provider is not None
            and bool(self.config.get(CONF_AI_AIRCO))
            and bool(self.climates)
            and bool(self.persons)
        )

    @property
    def climates(self) -> list[str]:
        return list(self.config.get(CONF_AI_CLIMATES) or [])

    @property
    def persons(self) -> list[str]:
        return list(self.config.get(CONF_AI_PERSONS) or [])

    @property
    def threshold(self) -> float:
        return float(self.config.get(CONF_AI_THRESHOLD, DEFAULT_AI_THRESHOLD))

    # -- lifecycle -------------------------------------------------------------

    async def async_start(self) -> None:
        from homeassistant.helpers.storage import Store

        self._store = Store(self.hass, STORE_VERSION, f"{DOMAIN}.{self.entry.entry_id}.assistant")
        stored = await self._store.async_load() or {}
        self.status = dict(stored.get("status") or {})
        self.snapshot = list(stored.get("snapshot") or [])
        self.declined = bool(stored.get("declined"))
        from homeassistant.helpers.event import (
            async_track_state_change_event,
            async_track_time_change,
            async_track_time_interval,
        )

        if self.airco_on or self.snapshot:
            # a snapshot outlives switching the steward - or the whole
            # assistant - off: what it switched off must still come back
            self._unsubs.append(
                async_track_time_interval(self.hass, self._airco_tick, timedelta(minutes=1))
            )
            self._unsubs.append(
                async_track_state_change_event(self.hass, self.persons, self._person_changed)
            )
            self._unsubs.append(
                self.hass.bus.async_listen("mobile_app_notification_action", self._phone_answered)
            )
        if self.provider is None:
            return
        if self.adviser_on:
            if self.config.get(CONF_AI_SCHEDULE, SCHEDULE_HOURLY) == SCHEDULE_TWICE:
                times = [(6, 5), (13, 35)]
            else:
                times = [(None, 5), (13, 35)]
            for hour, minute in times:
                self._unsubs.append(
                    async_track_time_change(
                        self.hass, self._scheduled_advice, hour=hour, minute=minute, second=0
                    )
                )
        if isinstance(self.provider, OllamaProvider):
            self._spawn(self._ensure_model())

    async def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        for task in list(self._tasks):
            task.cancel()
        self._tasks.clear()
        if self.provider is not None:
            await self.provider.async_close()

    def _spawn(self, coro) -> None:
        task = self.hass.async_create_background_task(coro, f"{DOMAIN} assistant")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _save(self) -> None:
        if self._store is None:
            return
        await self._store.async_save(
            {"status": self.status, "snapshot": self.snapshot, "declined": self.declined}
        )

    def _changed(self) -> None:
        self.coordinator._notify()

    def _record(self, job: str, *, reason: str | None = None, error: AssistantError | str | None = None,
                answer: dict | None = None) -> None:
        now = dt_util.utcnow().isoformat()
        self.status["last_job"] = job
        self.status["last_asked"] = now
        if error is not None:
            self.status["last_error"] = str(error)[:300]
            self.status["last_error_at"] = now
            _LOGGER.warning("assistant (%s, %s): %s", job, self.provider.describe(), error)
        else:
            self.status["last_error"] = None
            self.status["last_reason"] = reason
            self.status["last_answer"] = answer
            _LOGGER.info("assistant (%s, %s): %s", job, self.provider.describe(), reason)

    # -- the report ------------------------------------------------------------

    @property
    def state(self) -> str:
        if self.provider is None:
            return "off"
        if self.downloading:
            return "downloading"
        if self.busy:
            return "busy"
        if self.status.get("last_error"):
            return "error"
        return "ready"

    def report(self) -> dict:
        """What the sensor shows: who answers, what it may do, how it went."""
        return {
            "provider": self.provider.kind if self.provider else PROVIDER_NONE,
            "model": self.provider.model if self.provider else None,
            "adviser": self.adviser_on,
            "schedule": self.config.get(CONF_AI_SCHEDULE, SCHEDULE_HOURLY) if self.adviser_on else None,
            "airco": self.airco_on,
            "last_asked": self.status.get("last_asked"),
            "last_job": self.status.get("last_job"),
            "last_reason": self.status.get("last_reason"),
            "last_error": self.status.get("last_error"),
            "last_error_at": self.status.get("last_error_at"),
            "download_progress": round(self.download * 100) if self.download is not None else None,
            "airco_question": self.pending.get("chosen") if self.pending else None,
            "airco_off": [item["entity_id"] for item in self.snapshot],
            "airco_declined": self.declined,
        }

    def diagnostics(self) -> dict:
        report = self.report()
        # the key itself never: only whether there is one
        report["api_key_set"] = bool(self.config.get(CONF_AI_API_KEY))
        report["url"] = self.config.get(CONF_AI_URL)
        report["task_entity"] = self.config.get(CONF_AI_TASK_ENTITY)
        report["climates"] = self.climates
        report["persons"] = self.persons
        report["notify"] = self.config.get(CONF_AI_NOTIFY)
        report["threshold"] = self.threshold
        return report

    # -- Ollama: fetch the model when it is not there yet ------------------------

    async def _ensure_model(self) -> None:
        provider = self.provider
        assert isinstance(provider, OllamaProvider)
        try:
            if await provider.async_has_model():
                return
        except AssistantError as err:
            self._record("download", error=err)
            self._changed()
            return
        self.downloading = True
        self.download = 0.0
        self._changed()

        last = {"shown": -1}

        def progress(fraction: float | None) -> None:
            if fraction is None:
                return
            self.download = fraction
            percent = int(fraction * 100)
            if percent != last["shown"]:
                last["shown"] = percent
                self._changed()

        try:
            await provider.async_pull(progress)
        except AssistantError as err:
            self._record("download", error=err)
        else:
            self._record("download", reason=f"{provider.model} gedownload")
        finally:
            self.downloading = False
            self.download = None
            await self._save()
            self._changed()

    # -- the adviser -------------------------------------------------------------

    async def _scheduled_advice(self, _now=None) -> None:
        await self.async_advise()

    async def async_extra_information(self) -> str:
        """The extra entities, as a model can read them: with their unit, and
        for a forecast, a calendar or an airco what the bare state leaves out."""
        lines = []
        for entity_id in self.config.get(CONF_AI_EXTRA_ENTITIES) or []:
            state = self.hass.states.get(entity_id)
            if state is None:
                continue
            lines.append(describe_state(entity_id, state))
            if entity_id.startswith("weather."):
                forecast = await self._forecast(entity_id, state)
                if forecast:
                    lines.append(forecast)
        return "\n".join(lines) or "- geen"

    async def _forecast(self, entity_id: str, state) -> str | None:
        """The days ahead - or the hours, for a weather entity without days.

        Since 2024 a forecast is no longer an attribute: it is asked for with
        `weather.get_forecasts`. An entity that offers neither is left at what
        its state already said.
        """
        unit = state.attributes.get("temperature_unit") or "°C"
        for kind in ("daily", "twice_daily", "hourly"):
            try:
                response = await self.hass.services.async_call(
                    "weather",
                    "get_forecasts",
                    {"entity_id": entity_id, "type": kind},
                    blocking=True,
                    return_response=True,
                )
            except Exception:  # noqa: BLE001 - this kind is not offered; try the next
                continue
            items = ((response or {}).get(entity_id) or {}).get("forecast") or []
            if not items:
                continue
            # three days, or the next twelve hours in steps of three
            picked = items[:3] if kind != "hourly" else items[:12:3]
            parts = []
            for item in picked:
                moment = dt_util.parse_datetime(str(item.get("datetime") or ""))
                when = (
                    dt_util.as_local(moment).strftime("%d-%m" if kind != "hourly" else "%H:%M")
                    if moment else "?"
                )
                high, low = item.get("temperature"), item.get("templow")
                temperature = f"{low}/{high} {unit}" if low is not None else f"{high} {unit}"
                parts.append(f"{when} {item.get('condition') or ''} {temperature}".strip())
            label = "per dag" if kind != "hourly" else "per uur"
            return f"  verwachting {label}: " + "; ".join(parts)
        return None

    def adviser_prompt(self, context: dict, extra: str = "- geen") -> str:
        note = str(self.config.get(CONF_AI_NOTE) or "").strip() or "niets bijzonders"
        return (
            f"Over het huis: {note}\n\n"
            f"Context van de accu:\n{json.dumps(context, ensure_ascii=False, default=str)}\n\n"
            f"Extra informatie:\n{extra}"
        )

    async def async_advise(self) -> dict:
        """Ask for advice now and act on the answer. Returns the status."""
        if self.provider is None or self.busy:
            return self.report()
        context = self.coordinator.ai_context()
        if not context.get("hours"):
            self._record("advice", reason="geen prijzen om over te adviseren")
            await self._save()
            self._changed()
            return self.report()
        self.busy = True
        self._changed()
        try:
            prompt = self.adviser_prompt(context, await self.async_extra_information())
            answer = await self.provider.async_generate(
                "battery management advice", ADVISER_SYSTEM, prompt, ADVISER_FIELDS
            )
            await self._act_on_advice(answer)
        except AssistantError as err:
            self._record("advice", error=err)
        except Exception as err:  # noqa: BLE001 - one bad answer must not stop the next
            _LOGGER.exception("assistant: advice failed")
            self._record("advice", error=AssistantError("unknown", repr(err)))
        finally:
            self.busy = False
            await self._save()
            self._changed()
        return self.report()

    async def _act_on_advice(self, answer: dict) -> None:
        reason = str(answer.get("reason") or "").strip()[:300]
        advise = answer.get("advise")
        if isinstance(advise, str):
            advise = advise.strip().lower() in ("true", "ja", "yes", "1")
        values: dict[str, float] = {}
        for knob in ADVICE_KNOBS:
            value = answer.get(knob)
            if value is None or value == "":
                continue
            try:
                values[knob] = float(value)
            except (TypeError, ValueError):
                self._record("advice", error=AssistantError("bad_answer", f"{knob}={value!r}"))
                return
        if advise and values:
            try:
                hours = int(float(answer.get("hours") or 12))
            except (TypeError, ValueError):
                hours = 12
            hours = max(1, min(24, hours))
            try:
                await self.coordinator.async_set_advice(
                    values,
                    reason=reason or "AI-advies",
                    until=dt_util.utcnow() + timedelta(hours=hours),
                    source="ai",
                )
            except ValueError as err:
                # out of bounds is refused, not clamped (3 December), and the
                # advice standing before stays as it was
                self._record("advice", error=AssistantError("out_of_bounds", str(err)))
                return
            self._record("advice", reason=reason, answer={**values, "hours": hours})
            return
        # no reason today: the newest word is the advice, so none of ours stands
        standing = getattr(self.coordinator, "_advice", None) or {}
        if standing.get("source") == "ai":
            await self.coordinator.async_clear_advice()
        self._record("advice", reason=reason or "geen advies", answer={})

    # -- the airco steward ---------------------------------------------------------

    def _someone_home(self) -> bool:
        return any(
            (state := self.hass.states.get(person)) is not None and state.state == "home"
            for person in self.persons
        )

    def _price(self) -> float | None:
        current = self.coordinator.current_price() or {}
        price = current.get("price")
        return float(price) if price is not None else None

    def candidates(self) -> list[str]:
        """On, reachable, and inside the comfort bounds: the only ones on offer."""
        low = float(self.config.get(CONF_AI_MIN_TEMP, DEFAULT_AI_MIN_TEMP))
        high = float(self.config.get(CONF_AI_MAX_TEMP, DEFAULT_AI_MAX_TEMP))
        out = []
        for entity_id in self.climates:
            state = self.hass.states.get(entity_id)
            if state is None or state.state in ("off", "unknown", "unavailable"):
                continue
            temperature = state.attributes.get("current_temperature")
            if temperature is not None:
                try:
                    if not low <= float(temperature) <= high:
                        continue
                except (TypeError, ValueError):
                    pass
            out.append(entity_id)
        return out

    async def _person_changed(self, event) -> None:
        new = event.data.get("new_state")
        if new is not None and new.state == "home":
            self.declined = False
            if self.snapshot:
                await self.async_restore("thuis")

    async def _airco_tick(self, _now=None) -> None:
        now = dt_util.utcnow()
        price = self._price()
        dear = price is not None and price >= self.threshold
        if self.snapshot:
            if self._someone_home():
                await self.async_restore("thuis")
            elif price is not None and not dear:
                await self.async_restore("goedkoop")
            return
        if self.pending is not None:
            if now - self.pending["asked_at"] > timedelta(minutes=QUESTION_MINUTES):
                # no answer is a no for now
                self.pending = None
                self.quiet_until = now + timedelta(minutes=QUIET_MINUTES)
                self._changed()
            return
        if self.declined:
            # a Nee holds for this dear stretch, until it is over or someone is back
            if not dear or self._someone_home():
                self.declined = False
                await self._save()
                self._changed()
            return
        if not self.airco_on or self.busy or not dear or self._someone_home():
            return
        if self.quiet_until is not None and now < self.quiet_until:
            return
        if self.last_airco_ask is not None and now - self.last_airco_ask < timedelta(
            minutes=ASK_EVERY_MINUTES
        ):
            return
        if not self.candidates():
            return
        await self.async_ask_airco()

    def _notify_target(self) -> tuple[str, str] | None:
        target = str(self.config.get(CONF_AI_NOTIFY) or "").strip()
        if not target:
            return None
        domain, _, service = target.partition(".")
        if not service:
            domain, service = "notify", domain
        return domain, service

    async def _tell(self, title: str, message: str, data: dict | None = None) -> None:
        target = self._notify_target()
        if target is None:
            return
        payload: dict[str, Any] = {"title": title, "message": message}
        if data:
            payload["data"] = data
        try:
            await self.hass.services.async_call(target[0], target[1], payload, blocking=True)
        except Exception as err:  # noqa: BLE001 - a missing phone is not a crash
            _LOGGER.warning("assistant: could not notify %s: %s", ".".join(target), err)

    def _name(self, entity_id: str) -> str:
        state = self.hass.states.get(entity_id)
        return str((state.attributes.get("friendly_name") if state else None) or entity_id)

    def airco_prompt(self, candidates: list[str], context: dict) -> str:
        lines = []
        for entity_id in candidates:
            state = self.hass.states.get(entity_id)
            attrs = state.attributes if state else {}
            lines.append(
                f"- {entity_id} ({self._name(entity_id)}): modus {state.state if state else '?'}, "
                f"ingesteld op {attrs.get('temperature')} °C, binnen {attrs.get('current_temperature')} °C"
            )
        hours = "\n".join(
            f"- {h.get('day')} {h.get('hour')}: {h.get('price')} ({h.get('role')})"
            for h in (context.get("hours") or [])[:12]
        )
        return (
            f"De stroom kost nu {self._price()} EUR/kWh.\n\n"
            f"Airco's die in aanmerking komen:\n" + "\n".join(lines)
            + f"\n\nDe uren hierna (prijs, rol):\n{hours or '- onbekend'}"
        )

    async def async_ask_airco(self) -> dict | None:
        """Ask the model which airco may go off, and ask the phone about that."""
        candidates = self.candidates()
        if not candidates or self.provider is None:
            return None
        self.busy = True
        self.last_airco_ask = dt_util.utcnow()
        self._changed()
        try:
            answer = await self.provider.async_generate(
                "airco steward",
                AIRCO_SYSTEM,
                self.airco_prompt(candidates, self.coordinator.ai_context()),
                airco_fields(candidates),
            )
        except AssistantError as err:
            self._record("airco", error=err)
            self.quiet_until = dt_util.utcnow() + timedelta(minutes=QUIET_MINUTES)
            return None
        finally:
            self.busy = False
            await self._save()
            self._changed()
        answered = answer.get("switch_off") or []
        if isinstance(answered, str):
            answered = [answered]
        # only what was on offer, whatever the model answered
        chosen = [entity for entity in candidates if entity in set(map(str, answered))]
        reason = str(answer.get("reason") or "").strip()[:300]
        self._record("airco", reason=reason or "niets uitzetten", answer={"switch_off": chosen})
        if not chosen:
            self.quiet_until = dt_util.utcnow() + timedelta(minutes=QUIET_MINUTES)
            await self._save()
            self._changed()
            return None
        stamp = dt_util.utcnow().strftime("%Y%m%d%H%M%S")
        self.pending = {
            "chosen": chosen,
            "reason": reason,
            "asked_at": dt_util.utcnow(),
            "confirm": f"BM_AIRCO_OFF_{stamp}",
            "decline": f"BM_AIRCO_KEEP_{stamp}",
        }
        names = ", ".join(self._name(e) for e in chosen)
        await self._tell(
            "Airco uitzetten?",
            f"Niemand thuis en {self._price():.2f} EUR/kWh. Voorstel: {names} uit. {reason}".strip(),
            {
                "tag": "battery_management_airco",
                "actions": [
                    {"action": self.pending["confirm"], "title": "Ja, uitzetten"},
                    {"action": self.pending["decline"], "title": "Nee"},
                ],
            },
        )
        await self._save()
        self._changed()
        return self.pending

    async def _phone_answered(self, event) -> None:
        if self.pending is None:
            return
        action = event.data.get("action")
        if action == self.pending["confirm"]:
            chosen = self.pending["chosen"]
            self.pending = None
            await self.async_switch_off(chosen)
        elif action == self.pending["decline"]:
            self.pending = None
            self.declined = True
            await self._save()
            self._changed()

    async def async_switch_off(self, entity_ids: list[str]) -> None:
        """A snapshot first, then off. Only ever after a Ja."""
        snapshot = []
        for entity_id in entity_ids:
            state = self.hass.states.get(entity_id)
            if state is None or state.state == "off":
                continue
            snapshot.append({
                "entity_id": entity_id,
                "state": state.state,
                # through JSON once, so the store can always write it
                "attributes": json.loads(json.dumps(dict(state.attributes), default=str)),
            })
        if not snapshot:
            return
        self.snapshot = snapshot
        await self._save()
        await self.hass.services.async_call(
            "climate", "turn_off", {"entity_id": [item["entity_id"] for item in snapshot]},
            blocking=True,
        )
        names = ", ".join(self._name(item["entity_id"]) for item in snapshot)
        await self._tell(
            "Airco uit",
            f"{names} uit. Ze gaan vanzelf terug aan zodra er iemand thuiskomt of de "
            f"prijs onder {self.threshold:.2f} EUR/kWh zakt.",
        )
        self._changed()

    async def async_restore(self, why: str) -> None:
        """Put back what was switched off, exactly as it was."""
        if not self.snapshot:
            return
        from homeassistant.core import State
        from homeassistant.helpers.state import async_reproduce_state

        states = [State(item["entity_id"], item["state"], item.get("attributes") or {})
                  for item in self.snapshot]
        snapshot, self.snapshot = self.snapshot, []
        try:
            await async_reproduce_state(self.hass, states)
        except Exception as err:  # noqa: BLE001 - keep it, and try again next minute
            _LOGGER.warning("assistant: could not put the airco back: %s", err)
            self.snapshot = snapshot
            return
        await self._save()
        reason = "er is iemand thuis" if why == "thuis" else "de stroom is niet duur meer"
        await self._tell("Airco terug aan", f"De airco's staan weer zoals ze stonden: {reason}.")
        self._changed()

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
import collections
import functools
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.util import dt as dt_util

from . import learning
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
    CONF_AI_OUTDOOR_SENSOR,
    CONF_AI_PERSONS,
    CONF_AI_PROVIDER,
    CONF_AI_SCHEDULE,
    CONF_AI_SHARE_PATTERNS,
    CONF_AI_TASK_ENTITY,
    CONF_AI_THRESHOLD,
    CONF_AI_URL,
    CONF_TRACE_DAYS,
    DEFAULT_AI_MAX_TEMP,
    DEFAULT_AI_MIN_TEMP,
    DEFAULT_AI_THRESHOLD,
    DEFAULT_ANTHROPIC_MODEL,
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OPENAI_URL,
    DEFAULT_TRACE_DAYS,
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
    kind: str          # boolean | string | number | integer | choice | choices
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
        elif item.kind == "choice":
            prop = {"type": "string", "enum": list(item.options)}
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
        elif item.kind == "choice":
            chosen = {"select": {"options": list(item.options)}}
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
stroomcontract. Een algoritme stuurt de accu zelf, elke 15 seconden, en rekent zelf al \
uit wanneer inkopen en verkopen loont. Jij mag alleen voor de komende uren (maximaal \
24) een paar instellingen bijstellen, en alleen als je iets weet dat het algoritme niet \
weet: kou of warmte uit het weerbericht, wie er thuis is, een afspraak, wat eerder \
gebeurde. Bij twijfel geef je geen advies: advise = false.

De knoppen. Vul alleen in wat je echt anders wilt dan knobs.own; de rest null.
- day_goal (0-60 kWh): hoeveel de accu vandaag laadt. HOGER = MEER inkopen. LAGER = \
MINDER inkopen.
- price_margin (0-0.10 EUR/kWh): hoeveel goedkoper een uur moet zijn voordat er \
ingekocht wordt. HOGER = MINDER inkopen (strenger). LAGER = MEER inkopen.
- minimum_charge (0-80 %): tot hoe ver de accu voor de piek wordt bijgeladen in de \
goedkoopste uren, ook als dat niet loont. HOGER = MEER inkopen. LAGER = MINDER inkopen.
- sell_floor (20-100 %): tot hoe ver verkopen aan het net mag. HOGER = MINDER verkopen \
(100 = niet verkopen). LAGER = MEER verkopen.
- trade_margin (0-0.20 EUR/kWh): minimale winst per verkochte kWh. HOGER = MINDER \
verkopen. LAGER = MEER verkopen.

intents: wat je wilt bereiken, een of meer van meer_inkopen, minder_inkopen, \
meer_verkopen, minder_verkopen. Elke knop die je verandert moet de kant van een intent \
op gaan. Een knop die de andere kant op gaat, \
wordt weggelaten.

Regels:
1. Reken niet zelf met prijzen. Gebruik de conclusies uit de context.
2. Lees buying.says. Is buying.pays false, dan kost inkopen om op te slaan geld: \
adviseer dan nooit meer_inkopen.
3. short_kwh_by_role zegt in welke uren de accu tekortschiet. Een tekort in normale of \
goedkope uren is GEEN reden om meer in te kopen: het net levert die uren voor \
ongeveer dezelfde prijs. Alleen een tekort in dure uren (dear) kan een reden zijn.
4. windows geeft de goedkope en dure blokken. Een advies over inkopen moet gelden tot \
na het goedkope blok waarin gekocht wordt, een advies over verkopen tot na het dure \
blok. Kies hours zo.
5. Lees het geheugen: wat je eerder adviseerde en wat er daarna gebeurde. Herhaal geen \
advies dat niet nodig bleek.
6. reason: een korte Nederlandse zin die zegt waarom, met het getal uit de context \
waar je op leunt."""

#: what an advice may want; every knob it turns has to point one of these ways
INTENTS = (
    "meer_inkopen",
    "minder_inkopen",
    "meer_verkopen",
    "minder_verkopen",
)

#: which way each knob pushes when it goes up: (what, +1 more / -1 less).
#: Minimum charge is a level the packs are bought up to in the cheapest hours
#: before the peak, whether or not it pays - a purchase, like the day goal.
#: It was "vasthouden" until 11 December, and the model, told it held energy
#: for the peak, kept raising it while it meant to buy less.
KNOB_EFFECT: dict[str, tuple[str, int]] = {
    "day_goal": ("inkopen", +1),
    "price_margin": ("inkopen", -1),
    "minimum_charge": ("inkopen", +1),
    "sell_floor": ("verkopen", -1),
    "trade_margin": ("verkopen", -1),
}

ADVISER_FIELDS = [
    Field("advise", "boolean", "Is er een duidelijke reden om iets bij te stellen?"),
    Field(
        "intents",
        "choices",
        "Wat je wilt bereiken; leeg als je niets adviseert.",
        nullable=True,
        options=INTENTS,
    ),
    Field("reason", "string", "Een korte Nederlandse zin waarom (of waarom niet)."),
    Field("hours", "integer", "Hoeveel uur het advies geldt, 1 tot 24.", nullable=True),
    Field("minimum_charge", "number", "Minimaal laden in procent, 0 tot 80, of null.", nullable=True),
    Field("sell_floor", "number", "Verkopen tot hoogstens dit percentage, 20 tot 100, of null.", nullable=True),
    Field("trade_margin", "number", "Minimale winst bij verkopen in EUR/kWh, 0 tot 0.20, of null.", nullable=True),
    Field("price_margin", "number", "Prijsmarge bij inkopen in EUR/kWh, 0 tot 0.10, of null.", nullable=True),
    Field("day_goal", "number", "Dagdoel in kWh, 0 tot 60, of null.", nullable=True),
]


def vet_advice(
    values: dict[str, float], intents: list[str], own: dict[str, float], context: dict
) -> tuple[dict[str, float], list[str]]:
    """What of an advice stands, and why the rest does not.

    A model is a suggestion, not an authority (6 December). The first real
    advice raised the purchase margin - which buys LESS - while its reason
    was to buy more, and it raised the day goal for hours where buying to
    store loses money. So, per knob:

    - the owner's own value again is no advice at all;
    - a knob that pushes against every intent the model gave is dropped;
    - buying more - a higher day goal or minimum charge, a lower purchase
      margin - is dropped when the context says it does not pay.
    """
    kept: dict[str, float] = {}
    notes: list[str] = []
    wanted = set(intents or ())
    buying = context.get("buying") or {}
    for knob, value in values.items():
        mine = own.get(knob)
        if mine is not None and abs(float(value) - float(mine)) < 1e-9:
            continue                      # the owner's value: nothing to advise
        what, sign = KNOB_EFFECT[knob]
        up = mine is None or float(value) > float(mine)
        effect = ("meer_" if (sign > 0) == up else "minder_") + what
        if effect not in wanted:
            notes.append(
                f"{knob} {value:g} weggelaten: dat is {effect}, en de bedoeling was "
                f"{', '.join(sorted(wanted)) or 'niet opgegeven'}"
            )
            continue
        if effect == "meer_inkopen" and buying.get("pays") is False:
            notes.append(f"{knob} {value:g} weggelaten: meer inkopen loont niet")
            continue
        kept[knob] = float(value)
    return kept, notes


def advice_until(
    kept: dict[str, float], hours: int, context: dict, now: datetime
) -> tuple[datetime, str | None]:
    """How long an advice holds: what the model asked, but at least through
    the stretch it is about - the cheap hours for buying, the dear hours for
    selling - and never beyond a day.

    The first real advice to buy more expired at 02:43, before the cheap
    hours it was about had even begun.
    """
    until = now + timedelta(hours=max(1, min(24, hours)))
    wanted = {KNOB_EFFECT[k][0] for k in kept}
    roles = set()
    if "inkopen" in wanted:
        roles.add("cheap")
    if "verkopen" in wanted:
        roles.add("dear")
    note = None
    cap = now + timedelta(hours=24)
    for role in sorted(roles):
        # the next such stretch, if it is over within the day an advice may last
        window = next(
            (w for w in context.get("windows") or []
             if w.get("role") == role and _parse_end(w) and now < _parse_end(w) <= cap),
            None,
        )
        if window and _parse_end(window) > until:
            until = _parse_end(window)
            note = f"verlengd tot na het {'goedkope' if role == 'cheap' else 'dure'} blok ({window['to']})"
    return min(until, cap), note


def _parse_end(window: dict) -> datetime | None:
    try:
        end = datetime.fromisoformat(str(window.get("ends")))
    except ValueError:
        return None
    return end if end.tzinfo else None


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


CHAT_SYSTEM = """Je bent de assistent van Battery Management, de besturing van een \
thuisbatterij met een dynamisch stroomcontract. Je praat met de eigenaar, in het \
Nederlands, kort en concreet.

Je weet alleen wat in de gegevens hieronder staat: het plan in woorden (wanneer de \
accu laadt, aan het huis levert, vasthoudt voor de piek of leeg is), de context van de \
accu, het advies dat nu geldt en waarom, wat de controles weglieten, de laatste \
adviezen, en wat er over het huis geleerd is. Verzin niets. Weet je iets niet, zeg dat.

soc_reserve_pct is de SoC-reserve van de eigenaar: daaronder ontlaadt de accu nooit, \
ook niet in de piek. recent_changes zegt wie de laatste tijd welke instelling heeft \
aangepast (een persoon, een automatisering, de AI of de opties) - gebruik dat als hij \
vraagt wie iets heeft veranderd. De SoC-reserve kun jij niet aanpassen; zeg dan waar \
hij hem zelf vindt (de instelling SoC-reserve van Battery Management).

Vraagt de eigenaar iets aan te passen, dan mag je de vijf knoppen tijdelijk \
verzetten, hoogstens 24 uur en binnen knobs.bounds: action = "set", met de nieuwe \
waarden en hours. Vraagt hij het terug te zetten of ongedaan te maken: action = \
"clear". Pas NIETS aan als hij daar niet om vraagt: action = "none".

De knoppen: day_goal (kWh die de accu vandaag laadt; hoger = meer inkopen), \
price_margin (hoeveel goedkoper een uur moet zijn om in te kopen; hoger = minder \
inkopen), minimum_charge (tot hoe ver de accu voor de piek wordt bijgeladen, ook als \
het niet loont; hoger = meer inkopen), sell_floor (tot hoe ver verkopen mag; hoger = \
minder verkopen), trade_margin (minimale winst per verkochte kWh; hoger = minder \
verkopen).

answer: je antwoord aan de eigenaar, hoogstens een paar zinnen."""

CHAT_ACTIONS = ("none", "set", "clear")

CHAT_FIELDS = [
    Field("answer", "string", "Je antwoord aan de eigenaar, in het Nederlands."),
    Field("action", "choice", "none, set (knoppen tijdelijk verzetten) of clear (terugzetten).",
          options=CHAT_ACTIONS),
    Field("hours", "integer", "Bij set: hoeveel uur het geldt, 1 tot 24.", nullable=True),
    Field("minimum_charge", "number", "Bij set: minimaal laden in procent, of null.", nullable=True),
    Field("sell_floor", "number", "Bij set: verkopen tot dit percentage, of null.", nullable=True),
    Field("trade_margin", "number", "Bij set: minimale winst verkopen in EUR/kWh, of null.", nullable=True),
    Field("price_margin", "number", "Bij set: prijsmarge inkopen in EUR/kWh, of null.", nullable=True),
    Field("day_goal", "number", "Bij set: dagdoel in kWh, of null.", nullable=True),
]

#: how much of a conversation is remembered, and how many at once
CHAT_TURNS = 6
CHAT_CONVERSATIONS = 20
#: how many of the assistant's last steps the history keeps
HISTORY_SIZE = 50


# -- the logbook --------------------------------------------------------------------

#: where the logbook is written, beside the trace files
LOGBOOK_DIR = "battery_management_ai"


class AiLogbook:
    """Every question, every answer, and what was done with it - one JSON line each.

    6 December: "hoe weet ik zeker dat de AI instructies goed werken en maakt
    het logs". The sensor shows the last answer and Home Assistant's own log
    starts afresh at every restart; this keeps them all, one file a day in
    `config/battery_management_ai/`, for as long as the trace files are kept.
    It is also what the assistant's memory is read from.
    """

    def __init__(self, hass, directory: str, days: int) -> None:
        self.hass = hass
        self.directory = directory
        self.days = max(1, int(days))
        self._pruned: str | None = None

    def path_for(self, moment: datetime) -> str:
        return os.path.join(self.directory, f"{dt_util.as_local(moment):%Y-%m-%d}.jsonl")

    async def async_write(self, record: dict) -> None:
        line = json.dumps(record, ensure_ascii=False, default=str)
        path = self.path_for(dt_util.utcnow())
        try:
            await self.hass.async_add_executor_job(self._append, path, line)
        except Exception as err:  # noqa: BLE001 - a full disk must not stop the advice
            _LOGGER.warning("assistant: could not write the logbook: %s", err)

    def _append(self, path: str, line: str) -> None:
        os.makedirs(self.directory, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        day = os.path.basename(path)
        if self._pruned != day:
            self._pruned = day
            for name in sorted(n for n in os.listdir(self.directory) if n.endswith(".jsonl"))[: -self.days]:
                try:
                    os.remove(os.path.join(self.directory, name))
                except OSError:
                    pass

    async def async_read(self, days: int = 7) -> list[dict]:
        """The records of the last `days` files, oldest first."""
        return await self.hass.async_add_executor_job(self._read, days)

    def _read(self, days: int) -> list[dict]:
        try:
            names = sorted(n for n in os.listdir(self.directory) if n.endswith(".jsonl"))[-days:]
        except OSError:
            return []
        out: list[dict] = []
        for name in names:
            try:
                with open(os.path.join(self.directory, name), encoding="utf-8") as handle:
                    for line in handle:
                        try:
                            out.append(json.loads(line))
                        except ValueError:
                            continue
            except OSError:
                continue
        return out


#: the knobs as the owner knows them, for what is said back
KNOB_NAMES = {
    "minimum_charge": "minimaal laden",
    "sell_floor": "verkopen tot",
    "trade_margin": "minimale winst verkopen",
    "price_margin": "prijsmarge inkopen",
    "day_goal": "dagdoel",
}


def _hhmm(iso) -> str:
    """"13:05" from an ISO time, in local time; "?" when there is none."""
    try:
        return dt_util.as_local(datetime.fromisoformat(str(iso))).strftime("%H:%M")
    except (TypeError, ValueError):
        return "?"


def compact(record: dict) -> dict:
    """One logbook record as a line of history: when, what, and why."""
    answer = record.get("answer") if isinstance(record.get("answer"), dict) else {}
    at = record.get("at")
    try:
        when = dt_util.as_local(datetime.fromisoformat(at)).strftime("%d-%m %H:%M") if at else None
    except ValueError:
        when = None
    out = {
        "at": at,
        "time": when,
        "job": record.get("job"),
        "action": record.get("action"),
        "advice": record.get("advice"),
        "until": record.get("until"),
        "applied": record.get("applied"),
        "reason": str(answer.get("reason") or "")[:200] or None,
        "dropped": [str(d)[:160] for d in (record.get("dropped") or [])][:4],
        "kept": record.get("kept"),
        "error": str(record.get("error"))[:160] if record.get("error") else None,
    }
    if record.get("job") == "chat":
        out["question"] = str(record.get("question") or "")[:200]
        out["reply"] = str(record.get("reply") or answer.get("answer") or "")[:300]
    if record.get("job") == "airco":
        out["chosen"] = record.get("chosen") or record.get("entities")
    return {k: v for k, v in out.items() if v not in (None, [], "")}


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

    def __init__(self, hass, entry, coordinator, *, provider: Provider | None = None,
                 logbook_dir: str | None = None) -> None:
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
        self.profile: dict = {}
        self.diary: dict = {}
        #: the last steps, newest last, for the history on the card
        self.history: collections.deque = collections.deque(maxlen=HISTORY_SIZE)
        #: per conversation, the last turns: (who, text)
        self._chats: collections.OrderedDict = collections.OrderedDict()
        self._diary_at: datetime | None = None
        self.declined = False
        self.pending: dict | None = None
        self.quiet_until: datetime | None = None
        self.last_airco_ask: datetime | None = None
        self._unsubs: list = []
        self._tasks: set = set()
        self._store = None
        self.logbook: AiLogbook | None = None
        config = getattr(hass, "config", None)
        if logbook_dir is not None:
            self.logbook = AiLogbook(hass, logbook_dir, self._log_days())
        elif config is not None and hasattr(config, "path"):
            self.logbook = AiLogbook(hass, config.path(LOGBOOK_DIR), self._log_days())

    # -- settings --------------------------------------------------------------

    def _log_days(self) -> int:
        try:
            return int(self.config.get(CONF_TRACE_DAYS, DEFAULT_TRACE_DAYS))
        except (TypeError, ValueError):
            return DEFAULT_TRACE_DAYS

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
        self.profile = dict(stored.get("profile") or {})
        self.diary = dict(stored.get("diary") or {})
        if self.logbook is not None:
            for record in await self.logbook.async_read(2):
                self.history.append(compact(record))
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
        from homeassistant.helpers.event import async_call_later

        # what the house does: a diary every minute, the patterns once a night
        # (and shortly after a start, once the recorder is up)
        self._unsubs.append(
            async_track_time_interval(self.hass, self._diary_tick, timedelta(minutes=1))
        )
        self._unsubs.append(
            async_track_time_change(self.hass, self._scheduled_profile, hour=4, minute=20, second=0)
        )
        self._unsubs.append(async_call_later(self.hass, 120, self._scheduled_profile))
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
        await self._store.async_save(self._stored())

    def _stored(self) -> dict:
        return {
            "status": self.status, "snapshot": self.snapshot, "declined": self.declined,
            "profile": self.profile, "diary": self.diary,
        }

    def _changed(self) -> None:
        self.coordinator._notify()

    def _record(self, job: str, *, reason: str | None = None, error: AssistantError | str | None = None,
                answer: dict | None = None, dropped: list[str] | None = None,
                duration: float | None = None) -> None:
        now = dt_util.utcnow().isoformat()
        self.status["last_job"] = job
        self.status["last_asked"] = now
        if duration is not None:
            self.status["last_duration_s"] = round(duration, 1)
        self.status["last_dropped"] = list(dropped or [])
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
            "last_answer": self.status.get("last_answer"),
            "last_dropped": self.status.get("last_dropped") or [],
            "last_duration_s": self.status.get("last_duration_s"),
            "last_error": self.status.get("last_error"),
            "last_error_at": self.status.get("last_error_at"),
            "download_progress": round(self.download * 100) if self.download is not None else None,
            "airco_question": self.pending.get("chosen") if self.pending else None,
            "airco_off": [item["entity_id"] for item in self.snapshot],
            "airco_declined": self.declined,
            "history": list(self.history),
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

    def adviser_prompt(self, context: dict, extra: str = "- geen", learned: str = "") -> str:
        note = str(self.config.get(CONF_AI_NOTE) or "").strip() or "niets bijzonders"
        return (
            f"Over het huis (van de eigenaar): {note}\n\n"
            + (f"{learned}\n\n" if learned else "")
            + f"Context van de accu:\n{json.dumps(context, ensure_ascii=False, default=str)}\n\n"
            f"Extra informatie:\n{extra}"
        )

    @property
    def share_patterns(self) -> bool:
        """Whether the residents' presence pattern may go along. At home with
        Ollama by default; to a cloud provider only when the owner says so."""
        default = self.config.get(CONF_AI_PROVIDER) == PROVIDER_OLLAMA
        return bool(self.config.get(CONF_AI_SHARE_PATTERNS, default))

    async def async_learned_text(self) -> str:
        """What was learned from the house and from earlier advice, in words."""
        parts = []
        if self.share_patterns and self.profile.get("presence_text"):
            parts.append(self.profile["presence_text"])
        if self.profile.get("airco_text"):
            parts.append(self.profile["airco_text"])
        records = await self.logbook.async_read(learning.MEMORY_DAYS + 1) if self.logbook else []
        memory = learning.memory_text(self.diary, records, dt_util.as_local(dt_util.utcnow()).date())
        if memory:
            parts.append(memory)
        if not parts:
            return ""
        return "Wat ik zelf over het huis geleerd heb:\n" + "\n".join(parts)

    # -- learning from the house -------------------------------------------------

    async def _diary_tick(self, _now=None) -> None:
        try:
            self._diary_step()
        except Exception:  # noqa: BLE001 - a diary is never worth a broken timer
            _LOGGER.debug("assistant: diary step failed", exc_info=True)

    def _diary_step(self) -> None:
        now = dt_util.utcnow()
        seconds = (now - self._diary_at).total_seconds() if self._diary_at else 0.0
        self._diary_at = now
        current = self.coordinator.current_price() or {}
        learning.diary_add(
            self.diary, now, min(seconds, 180.0),
            getattr(self.coordinator, "last_grid_observed", None),
            current.get("role"), current.get("price"), self.coordinator.actual_soc(),
        )
        if self._store is not None:
            self._store.async_delay_save(self._stored, 300)

    async def _scheduled_profile(self, _now=None) -> None:
        await self.async_refresh_profile()

    def _outdoor_sensor(self) -> str | None:
        chosen = self.config.get(CONF_AI_OUTDOOR_SENSOR)
        if chosen:
            return str(chosen)
        for entity_id in self.config.get(CONF_AI_EXTRA_ENTITIES) or []:
            state = self.hass.states.get(entity_id)
            if state is None or state.attributes.get("unit_of_measurement") not in ("°C", "°F"):
                continue
            name = f"{entity_id} {state.attributes.get('friendly_name', '')}".lower()
            if "outdoor" in name or "buiten" in name or "outside" in name:
                return entity_id
        return None

    async def _history(self, entity_id: str, start: datetime, end: datetime) -> list:
        from homeassistant.components.recorder import get_instance, history

        result = await get_instance(self.hass).async_add_executor_job(
            functools.partial(
                history.state_changes_during_period,
                self.hass, start, end, entity_id, False, False, None, True,
            )
        )
        return [
            (state.last_changed, state.state, dict(state.attributes))
            for state in result.get(entity_id.lower(), [])
        ]

    async def async_refresh_profile(self) -> dict:
        """Read the last four weeks from the recorder and work out the patterns."""
        end = dt_util.utcnow()
        start = end - timedelta(days=learning.PROFILE_DAYS)
        persons = self.persons or sorted(self.hass.states.async_entity_ids("person"))
        climates = self.climates or [
            e for e in self.config.get(CONF_AI_EXTRA_ENTITIES) or [] if e.startswith("climate.")
        ]
        outdoor = self._outdoor_sensor()
        profile: dict[str, Any] = {"updated": end.isoformat()}
        try:
            if persons:
                people = {p: await self._history(p, start, end) for p in persons}
                profile["presence"] = learning.presence_profile(people, start, end)
                profile["presence_text"] = learning.presence_text(profile["presence"])
            if climates and outdoor:
                profile["airco"] = learning.airco_profile(
                    {c: await self._history(c, start, end) for c in climates},
                    await self._history(outdoor, start, end),
                    start, end,
                )
                profile["airco_text"] = learning.airco_text(profile["airco"])
        except Exception as err:  # noqa: BLE001 - no recorder, or it is busy: next night
            _LOGGER.info("assistant: could not read the history: %s", err)
            profile["error"] = str(err)[:200]
        self.profile = profile
        await self._save()
        self._changed()
        return profile

    def profile_report(self) -> dict:
        """What the house profile sensor shows."""
        today = dt_util.as_local(dt_util.utcnow()).date().isoformat()
        return {
            "presence": self.profile.get("presence_text") or None,
            "presence_shared": self.share_patterns,
            "airco": self.profile.get("airco_text") or None,
            "outdoor_sensor": self._outdoor_sensor(),
            "presence_by_hour": self.profile.get("presence"),
            "airco_by_temperature": (self.profile.get("airco") or {}).get("bands"),
            "diary": {
                day: {k: v for k, v in entry.items() if not k.startswith("_")}
                for day, entry in sorted(self.diary.items())[-learning.MEMORY_DAYS:]
                if day <= today
            },
            "error": self.profile.get("error"),
        }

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
        record: dict[str, Any] = {"job": "advice"}
        started = time.monotonic()
        try:
            prompt = self.adviser_prompt(
                context, await self.async_extra_information(), await self.async_learned_text()
            )
            record["question"] = prompt
            answer = await self.provider.async_generate(
                "battery management advice", ADVISER_SYSTEM, prompt, ADVISER_FIELDS
            )
            record["answer"] = answer
            record.update(await self._act_on_advice(answer, context, time.monotonic() - started))
        except AssistantError as err:
            self._record("advice", error=err, duration=time.monotonic() - started)
            record.update({"action": "error", "error": str(err)})
        except Exception as err:  # noqa: BLE001 - one bad answer must not stop the next
            _LOGGER.exception("assistant: advice failed")
            self._record("advice", error=AssistantError("unknown", repr(err)))
            record.update({"action": "error", "error": repr(err)})
        finally:
            self.busy = False
            record["duration_s"] = round(time.monotonic() - started, 1)
            await self._log(record)
            await self._save()
            self._changed()
        return self.report()

    async def _act_on_advice(self, answer: dict, context: dict, duration: float) -> dict:
        """Check the answer, pass on what stands, and say what happened."""
        reason = str(answer.get("reason") or "").strip()[:300]
        advise = answer.get("advise")
        if isinstance(advise, str):
            advise = advise.strip().lower() in ("true", "ja", "yes", "1")
        intents = answer.get("intents") or []
        if isinstance(intents, str):
            intents = [intents]
        intents = [str(i) for i in intents if str(i) in INTENTS]
        values: dict[str, float] = {}
        for knob in ADVICE_KNOBS:
            value = answer.get(knob)
            if value is None or value == "":
                continue
            try:
                values[knob] = float(value)
            except (TypeError, ValueError):
                error = AssistantError("bad_answer", f"{knob}={value!r}")
                self._record("advice", error=error, duration=duration)
                return {"action": "refused", "error": str(error)}
        notes: list[str] = []
        standing = self.coordinator._advice_current() or {}
        if standing.get("source") == "chat":
            # the owner asked for something in the chat: that holds until it
            # ends, whatever the adviser thinks in the meantime
            note = f"je eigen aanpassing uit de chat geldt nog tot {standing.get('until', '')[11:16]}"
            self._record("advice", reason=reason or "geen advies", answer={},
                         dropped=[note], duration=duration)
            return {"action": "owner_holds", "dropped": [note]}
        if advise and values:
            own = {knob: self.coordinator.own_value(knob) for knob in ADVICE_KNOBS}
            kept, notes = vet_advice(values, intents, own, context)
            if kept:
                try:
                    hours = int(float(answer.get("hours") or 12))
                except (TypeError, ValueError):
                    hours = 12
                now = dt_util.utcnow()
                until, longer = advice_until(kept, hours, context, now)
                if longer:
                    notes.append(longer)
                try:
                    await self.coordinator.async_set_advice(
                        kept, reason=reason or "AI-advies", until=until, source="ai"
                    )
                except ValueError as err:
                    # out of bounds is refused, not clamped (3 December), and
                    # the advice standing before stays as it was
                    error = AssistantError("out_of_bounds", str(err))
                    self._record("advice", error=error, dropped=notes, duration=duration)
                    return {"action": "refused", "error": str(error), "dropped": notes}
                self._record(
                    "advice", reason=reason, answer={**kept, "until": until.isoformat()},
                    dropped=notes, duration=duration,
                )
                return {"action": "advice", "advice": kept, "until": until.isoformat(),
                        "intents": intents, "dropped": notes,
                        "applied": bool(self.coordinator.ai_advice_live)}
        # No advice from this answer. Until 20 December that cleared the one
        # standing, as "the newest word": but the model leans one way one
        # hour and the other the next, and when "meer inkopen" is rightly
        # dropped there is nothing left of the answer. On 19 December the
        # day goal went 10 -> 20 -> 10 twenty-two times, and the night of the
        # 20th bought for 20 because the advice had just been cleared. An
        # advice now stands until it ends, or until a new one replaces it.
        if advise and values and not notes:
            notes.append("alleen je eigen waarden: niets te adviseren")
        standing = self.coordinator._advice_current() or {}
        kept = None
        if standing.get("source") == "ai":
            kept = (
                f"het advies van {_hhmm(standing.get('set_at'))} blijft staan tot "
                f"{_hhmm(standing.get('until'))}"
            )
        self._record("advice", reason=reason or "geen advies", answer={},
                     dropped=notes, duration=duration)
        out = {"action": "no_advice", "cleared": False, "dropped": notes}
        if kept:
            out["kept"] = kept
        return out

    async def _log(self, record: dict) -> None:
        full = {
            "at": dt_util.utcnow().isoformat(),
            "provider": self.provider.kind if self.provider else None,
            "model": self.provider.model if self.provider else None,
            **record,
        }
        self.history.append(compact(full))
        if self.logbook is not None:
            await self.logbook.async_write(full)

    # -- the chat --------------------------------------------------------------------

    async def async_chat(self, text: str, conversation_id: str) -> str:
        """Answer the owner, and change what the owner asks for - for a while.

        11 December: "kan je ook maken dat we kunnen chatten met de ai zodat we
        kunnen navragen wat de reden is enzo en misschien aanpassingen als we
        dat willen". The model gets everything the adviser gets, the plan in
        words, the advice standing and its history; what it changes goes
        through `async_set_advice` - within the bounds, at most a day - and
        applies at once, since the owner asked for it.
        """
        if self.provider is None:
            return "Er is nog geen AI ingesteld: Configureren, AI-assistent, Verbinding."
        turns = self._chats.pop(conversation_id, [])
        self._chats[conversation_id] = turns
        while len(self._chats) > CHAT_CONVERSATIONS:
            self._chats.popitem(last=False)
        context = self.coordinator.ai_context()
        prompt = self.chat_prompt(text, context, turns, await self.async_learned_text())
        started = time.monotonic()
        record: dict[str, Any] = {"job": "chat", "question": text}
        try:
            answer = await self.provider.async_generate("battery management chat", CHAT_SYSTEM,
                                                        prompt, CHAT_FIELDS)
        except AssistantError as err:
            record.update({"action": "error", "error": str(err)})
            await self._log({**record, "duration_s": round(time.monotonic() - started, 1)})
            return f"Dat lukte niet: de AI gaf geen antwoord ({err.kind})."
        reply = str(answer.get("answer") or "").strip() or "Ik weet het niet."
        action = str(answer.get("action") or "none").strip().lower()
        record["answer"] = answer
        note = None
        if action == "set":
            note, done = await self._chat_set(answer, text)
            record.update(done)
        elif action == "clear":
            standing = self.coordinator._advice_current() or {}
            if standing:
                await self.coordinator.async_clear_advice()
                note = "Teruggezet: je eigen instellingen gelden weer."
                record.update({"action": "cleared", "was": standing.get("values")})
            else:
                record["action"] = "nothing_to_clear"
        else:
            record["action"] = "answered"
        if note:
            reply = f"{reply} ({note})"
        turns.extend([("eigenaar", text[:500]), ("assistent", reply[:500])])
        del turns[:-2 * CHAT_TURNS]
        record["reply"] = reply
        record["duration_s"] = round(time.monotonic() - started, 1)
        await self._log(record)
        await self._save()
        self._changed()
        return reply

    async def _chat_set(self, answer: dict, text: str) -> tuple[str, dict]:
        values: dict[str, float] = {}
        for knob in ADVICE_KNOBS:
            value = answer.get(knob)
            if value is None or value == "":
                continue
            try:
                values[knob] = float(value)
            except (TypeError, ValueError):
                return f"niet aangepast: {knob} {value!r} is geen getal", {"action": "refused"}
        own = {knob: self.coordinator.own_value(knob) for knob in ADVICE_KNOBS}
        values = {k: v for k, v in values.items() if abs(v - own[k]) > 1e-9}
        if not values:
            return "niets aangepast: dat zijn al je eigen waarden", {"action": "unchanged"}
        try:
            hours = max(1, min(24, int(float(answer.get("hours") or 12))))
        except (TypeError, ValueError):
            hours = 12
        until = dt_util.utcnow() + timedelta(hours=hours)
        try:
            await self.coordinator.async_set_advice(
                values, reason=f"Via de chat: {text[:150]}", until=until, source="chat"
            )
        except ValueError as err:
            return f"niet aangepast: {err}", {"action": "refused", "error": str(err)}
        knobs = ", ".join(f"{KNOB_NAMES.get(k, k)} {v:g}" for k, v in values.items())
        when = dt_util.as_local(until).strftime("%H:%M")
        return (f"Aangepast tot {when}: {knobs}. Zeg 'zet terug' om het ongedaan te maken.",
                {"action": "set", "advice": values, "until": until.isoformat()})

    def chat_prompt(self, text: str, context: dict, turns: list, learned: str) -> str:
        standing = self.coordinator._advice_current()
        if standing:
            advice = (f"{standing.get('values')} (van {standing.get('source')}, tot "
                      f"{standing.get('until')}): {standing.get('reason')}")
        else:
            advice = "geen"
        steps = "\n".join(
            f"- {h.get('time')} {h.get('job')}: {h.get('action')}"
            + (f" {h.get('advice')}" if h.get("advice") else "")
            + (f" - {h.get('reason')}" if h.get("reason") else "")
            + (f" (weggelaten: {'; '.join(h.get('dropped'))})" if h.get("dropped") else "")
            for h in list(self.history)[-8:]
        ) or "- nog niets"
        conversation = "\n".join(f"{who}: {said}" for who, said in turns) or "(begin van het gesprek)"
        return (
            f"Plan in woorden: {context.get('plan_in_words') or 'onbekend'}\n\n"
            f"Advies dat nu geldt: {advice}\n\n"
            f"Laatste stappen van de assistent:\n{steps}\n\n"
            + (f"{learned}\n\n" if learned else "")
            + f"Context van de accu:\n{json.dumps(context, ensure_ascii=False, default=str)}\n\n"
            f"Het gesprek tot nu:\n{conversation}\n\n"
            f"Vraag van de eigenaar: {text}"
        )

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
                # No answer is a Nee for this dear stretch, as a Nee is. It was
                # a no for an hour, and on 19 December the phone was asked at
                # 14:15, 15:26 and 16:37 with nobody answering any of them.
                await self._log({"job": "airco", "action": "no_answer",
                                 "chosen": self.pending["chosen"],
                                 "note": "geen antwoord: geldt als Nee voor dit dure blok"})
                self.pending = None
                self.declined = True
                await self._save()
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
        # when people usually come home says how long "until someone is back" is
        learned = []
        if self.share_patterns and self.profile.get("presence_text"):
            learned.append(self.profile["presence_text"])
        if self.profile.get("airco_text"):
            learned.append(self.profile["airco_text"])
        return (
            f"De stroom kost nu {self._price()} EUR/kWh.\n\n"
            f"Airco's die in aanmerking komen:\n" + "\n".join(lines)
            + f"\n\nDe uren hierna (prijs, rol):\n{hours or '- onbekend'}"
            + ("\n\nWat ik over het huis geleerd heb:\n" + "\n".join(learned) if learned else "")
        )

    async def async_ask_airco(self) -> dict | None:
        """Ask the model which airco may go off, and ask the phone about that."""
        candidates = self.candidates()
        if not candidates or self.provider is None:
            return None
        self.busy = True
        self.last_airco_ask = dt_util.utcnow()
        self._changed()
        prompt = self.airco_prompt(candidates, self.coordinator.ai_context())
        started = time.monotonic()
        try:
            answer = await self.provider.async_generate(
                "airco steward", AIRCO_SYSTEM, prompt, airco_fields(candidates)
            )
        except AssistantError as err:
            self._record("airco", error=err, duration=time.monotonic() - started)
            self.quiet_until = dt_util.utcnow() + timedelta(minutes=QUIET_MINUTES)
            await self._log({"job": "airco", "question": prompt, "action": "error",
                             "error": str(err), "duration_s": round(time.monotonic() - started, 1)})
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
        self._record("airco", reason=reason or "niets uitzetten", answer={"switch_off": chosen},
                     duration=time.monotonic() - started)
        await self._log({
            "job": "airco", "question": prompt, "answer": answer, "offered": candidates,
            "chosen": chosen, "action": "asked_phone" if chosen else "nothing",
            "duration_s": round(time.monotonic() - started, 1),
        })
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
            await self._log({"job": "airco", "action": "ja", "chosen": chosen})
            await self.async_switch_off(chosen)
        elif action == self.pending["decline"]:
            await self._log({"job": "airco", "action": "nee", "chosen": self.pending["chosen"]})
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
        await self._log({"job": "airco", "action": "switched_off",
                         "entities": [item["entity_id"] for item in snapshot]})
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
        await self._log({"job": "airco", "action": "restored", "why": why,
                         "entities": [item["entity_id"] for item in snapshot]})
        reason = "er is iemand thuis" if why == "thuis" else "de stroom is niet duur meer"
        await self._tell("Airco terug aan", f"De airco's staan weer zoals ze stonden: {reason}.")
        self._changed()

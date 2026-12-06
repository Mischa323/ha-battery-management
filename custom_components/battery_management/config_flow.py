"""Config flow for Battery Management."""
from __future__ import annotations

import asyncio
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector

from .const import (
    CONF_BIAS,
    CONF_CHARGE_LIMIT,
    CONF_DEADBAND,
    CONF_DEVICE,
    CONF_FAST_CHARGE_HOLD,
    CONF_FILL_BEFORE_DEAR_DAY,
    CONF_BATTERY_CYCLES,
    CONF_BATTERY_PRICE,
    CONF_FEED_IN_BASIS,
    CONF_FEED_IN_CORRECTION,
    CONF_FEED_IN_FIXED,
    CONF_SALDERING_UNTIL,
    CONF_TRADE_MARGIN,
    CONF_BATTERY_POWER_SENSOR,
    CONF_CHARGE_BELOW_SOC,
    CONF_CHEAP_HOURS,
    CONF_PRICE_MARGIN,
    CONF_EXTERNAL_TIMEOUT,
    CONF_FULL_CHARGE_MINUTES,
    CONF_PRICE_SENSOR,
    CONF_PRICE_RESOLUTION,
    CONF_PRICE_SOURCE,
    CONF_SOLAR_FORECAST_MAX,
    CONF_SHADOW_SIMULATE,
    CONF_EXPENSIVE_HOURS,
    CONF_SOLAR_FORECAST_SENSORS,
    CONF_SOLAR_FORECAST_TOMORROW_SENSORS,
    CONF_SOLAR_PRODUCED_SENSOR,
    CONF_DISCHARGE_LIMIT,
    CONF_DISCHARGE_RECOVERY,
    CONF_FLOW_SELECT,
    CONF_GRID_POWER,
    CONF_INTERVAL,
    CONF_GRID_MAX_AGE,
    CONF_KP,
    CONF_KP_RETURN,
    CONF_MIN_OUTPUT,
    CONF_MODE_CONTROL,
    CONF_MODE_SAFE,
    CONF_MODE_SELECT,
    CONF_PHASE_DETECT,
    CONF_PHASE_LIMIT_AMPS,
    CONF_PHASE_MARGIN,
    CONF_PHASE_PROBE_SECONDS,
    CONF_PHASE_REDETECT,
    CONF_PHASE_SENSORS,
    CONF_PHASE_VOLTAGE,
    CONF_SOC_SENSOR,
    CONF_TARGET_NUMBER,
    CONF_TRACE,
    CONF_NOTIFY,
    CONF_BIG_LOADS,
    CONF_NOTIFY_SERVICE,
    DEFAULT_NOTIFY,
    CONF_TRACE_DAYS,
    CONF_CHARGE_POWER_SENSOR,
    CONF_UNIT_POWER_SENSOR,
    CONF_UNIT_COUNT,
    CONF_UNIT_MAX,
    CONF_UNIT_NAME,
    CONF_UNIT_PHASE,
    CONF_UNITS,
    DEFAULT_BIAS,
    DEFAULT_DEADBAND,
    DEFAULT_DISCHARGE_RECOVERY,
    DEFAULT_FAST_CHARGE_HOLD,
    DEFAULT_FILL_BEFORE_DEAR_DAY,
    DEFAULT_BATTERY_CYCLES,
    DEFAULT_BATTERY_PRICE,
    DEFAULT_FEED_IN_BASIS,
    DEFAULT_FEED_IN_CORRECTION,
    DEFAULT_FEED_IN_FIXED,
    DEFAULT_SALDERING_UNTIL,
    DEFAULT_TRADE_MARGIN,
    DEFAULT_CHARGE_BELOW_SOC,
    DEFAULT_CHEAP_HOURS,
    DEFAULT_PRICE_MARGIN,
    DEFAULT_EXTERNAL_TIMEOUT,
    DEFAULT_FULL_CHARGE_MINUTES,
    DEFAULT_SHADOW_SIMULATE,
    DEFAULT_EXPENSIVE_HOURS,
    DEFAULT_SOLAR_FORECAST_MAX,
    DEFAULT_INTERVAL,
    DEFAULT_GRID_MAX_AGE,
    DEFAULT_KP,
    DEFAULT_MIN_OUTPUT,
    KP_RETURN_FACTOR,
    DEFAULT_PRICE_RESOLUTION,
    DEFAULT_PHASE_DETECT,
    DEFAULT_PHASE_LIMIT_AMPS,
    DEFAULT_PHASE_MARGIN,
    DEFAULT_PHASE_PROBE_SECONDS,
    DEFAULT_PHASE_REDETECT,
    DEFAULT_PHASE_VOLTAGE,
    DEFAULT_TRACE,
    DEFAULT_TRACE_DAYS,
    DEFAULT_UNIT_MAX,
    DEVICE_MODE_SELF,
    DEVICE_MODE_THIRD_PARTY,
    DOMAIN,
)
from .const import (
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
    DEFAULT_AI_MAX_TEMP,
    DEFAULT_AI_MIN_TEMP,
    DEFAULT_AI_THRESHOLD,
    DEFAULT_ANTHROPIC_MODEL,
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OPENAI_URL,
    PROVIDER_AI_TASK,
    PROVIDER_ANTHROPIC,
    PROVIDER_NONE,
    PROVIDER_OLLAMA,
    PROVIDER_OPENAI,
    PROVIDERS,
    SCHEDULE_HOURLY,
    SCHEDULES,
)
from .const import RESOLUTIONS
from .assistant import AssistantError, Field, OllamaProvider, make_provider
from .discovery import match_unit_entities
from .phases import legs_of, parse_legs
from .trading import FEED_IN_BASES
from .suppliers import SOURCE_ENTITY, SOURCE_NONE, SUPPLIERS
from .validate import validate_phases, validate_shadow, validate_unit

_SENSOR = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor"))
_SELECT = selector.EntitySelector(selector.EntitySelectorConfig(domain="select"))
_NUMBER = selector.EntitySelector(selector.EntitySelectorConfig(domain="number"))


def _amount(minimum, maximum, unit: str, step: float = 1):
    """A plain box with a unit on it.

    `vol.Range` on a bare int makes Home Assistant infer a slider with an
    enable-checkbox in front of it, which reads as an optional feature rather
    than a number you type. Say what is wanted instead of letting it guess.
    """
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=minimum,
            max=maximum,
            step=step,
            unit_of_measurement=unit,
            mode=selector.NumberSelectorMode.BOX,
        )
    )


#: what the phase field offers: measure it, one leg, or the legs a unit spans.
#: Underscores, not "+": an option is a translation key, and hassfest allows
#: only [a-z0-9-_] in those. The labels say "1 + 3".
PHASE_CHOICES = ("0", "1", "2", "3", "1_2", "1_3", "2_3", "1_2_3")


def _phase_choice(value) -> str:
    """A stored placement as the field's option - 1 and "1" alike, 0 as "0"."""
    legs = legs_of(parse_legs(value))
    return "_".join(str(leg) for leg in legs) if legs else "0"


def _unit_schema() -> vol.Schema:
    """The per-unit entity picker, shared by setup and reconfiguration."""
    return vol.Schema(
        {
            vol.Required(CONF_UNIT_NAME): str,
            vol.Required(CONF_MODE_SELECT): _SELECT,
            vol.Required(CONF_FLOW_SELECT): _SELECT,
            vol.Required(CONF_TARGET_NUMBER): _NUMBER,
            vol.Required(CONF_SOC_SENSOR): _SENSOR,
            vol.Optional(CONF_UNIT_POWER_SENSOR): _SENSOR,
            vol.Optional(CONF_CHARGE_POWER_SENSOR): _SENSOR,
            vol.Optional(CONF_CHARGE_LIMIT): _NUMBER,
            vol.Optional(CONF_DISCHARGE_LIMIT): _NUMBER,
            # 0 = work it out by probing. Anyone who has read the meter cupboard
            # can just say so, and what they say wins over any measurement.
            # Several legs for a unit that spans them: two packs joined into one
            # home in the Anker app are one unit on two legs (3 December).
            vol.Optional(CONF_UNIT_PHASE, default="0"): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(PHASE_CHOICES),
                    mode=selector.SelectSelectorMode.DROPDOWN,
                    translation_key="unit_phase",
                )
            ),
        }
    )


def _mode_options(hass, entity_id: str) -> list[str]:
    """This select's own options, or a sensible pair if it is not loaded."""
    state = hass.states.get(entity_id)
    options = state.attributes.get("options") if state else None
    if isinstance(options, (list, tuple)) and options:
        return [str(o) for o in options]
    return [DEVICE_MODE_SELF, DEVICE_MODE_THIRD_PARTY]


def _mode_schema(options: list[str], defaults: dict) -> vol.Schema:
    """Which of this unit's own options means what.

    Populated from the entity, never from a fixed list: the two units at the
    primary site do not offer the same modes - the one without its own P1 meter
    has no self-consumption to return to at all.
    """
    picker = selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=options, mode=selector.SelectSelectorMode.DROPDOWN
        )
    )
    schema: dict = {
        vol.Required(
            CONF_MODE_CONTROL,
            default=defaults.get(
                CONF_MODE_CONTROL,
                DEVICE_MODE_THIRD_PARTY
                if DEVICE_MODE_THIRD_PARTY in options
                else options[0],
            ),
        ): picker
    }
    # optional on purpose: leaving it empty means "never change the mode, just
    # command 0", which is the only safe hand-back a meterless unit has
    safe_default = defaults.get(CONF_MODE_SAFE)
    if safe_default is None and DEVICE_MODE_SELF in options:
        safe_default = DEVICE_MODE_SELF
    schema[
        vol.Optional(CONF_MODE_SAFE, description={"suggested_value": safe_default})
    ] = picker
    return vol.Schema(schema)


def _control_schema(defaults: dict) -> vol.Schema:
    """How the loop chases the meter. Nothing here knows about prices or sun.

    These are the numbers that decide how hard and how often the packs are
    corrected, and they are the ones worth leaving alone once a site is stable.
    """
    return vol.Schema(
        {
            vol.Optional(CONF_BIAS, default=defaults.get(CONF_BIAS, DEFAULT_BIAS)): int,
            vol.Optional(CONF_DEADBAND, default=defaults.get(CONF_DEADBAND, DEFAULT_DEADBAND)): int,
            vol.Optional(CONF_KP, default=defaults.get(CONF_KP, DEFAULT_KP)): vol.Coerce(float),
            vol.Optional(
                CONF_KP_RETURN,
                default=defaults.get(
                    CONF_KP_RETURN,
                    defaults.get(CONF_KP, DEFAULT_KP) * KP_RETURN_FACTOR,
                ),
            ): vol.Coerce(float),
            vol.Optional(CONF_INTERVAL, default=defaults.get(CONF_INTERVAL, DEFAULT_INTERVAL)): int,
            # the airco, a car, a heat pump: kept out of the house's profile, and
            # on the grid rather than the packs when the switch says so
            vol.Optional(
                CONF_BIG_LOADS,
                description={"suggested_value": defaults.get(CONF_BIG_LOADS)},
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", multiple=True)
            ),
            vol.Optional(CONF_MIN_OUTPUT, default=defaults.get(CONF_MIN_OUTPUT, DEFAULT_MIN_OUTPUT)): int,
        }
    )


def _battery_schema(defaults: dict) -> vol.Schema:
    """What the packs themselves can do, and what happens at the extremes.

    Split out of the control settings because these are properties of the
    hardware - measured once, then left - rather than knobs you tune while
    watching the meter.
    """
    return vol.Schema(
        {
            vol.Optional(CONF_UNIT_MAX, default=defaults.get(CONF_UNIT_MAX, DEFAULT_UNIT_MAX)): int,
            vol.Optional(
                CONF_FULL_CHARGE_MINUTES,
                default=defaults.get(
                    CONF_FULL_CHARGE_MINUTES, DEFAULT_FULL_CHARGE_MINUTES
                ),
            ): int,
            vol.Optional(
                CONF_DISCHARGE_RECOVERY,
                default=defaults.get(
                    CONF_DISCHARGE_RECOVERY, DEFAULT_DISCHARGE_RECOVERY
                ),
            ): _amount(0, 50, "%"),
            vol.Optional(
                CONF_FAST_CHARGE_HOLD,
                default=defaults.get(CONF_FAST_CHARGE_HOLD, DEFAULT_FAST_CHARGE_HOLD),
            ): bool,
        }
    )


def _logging_schema(defaults: dict) -> vol.Schema:
    """The trace file, and the two timeouts that stop a stale input being acted
    on as though it were fresh."""
    return vol.Schema(
        {
            vol.Optional(
                CONF_TRACE, default=defaults.get(CONF_TRACE, DEFAULT_TRACE)
            ): bool,
            vol.Optional(
                CONF_TRACE_DAYS,
                default=defaults.get(CONF_TRACE_DAYS, DEFAULT_TRACE_DAYS),
            ): _amount(1, 90, "dagen"),
            vol.Optional(
                CONF_NOTIFY, default=defaults.get(CONF_NOTIFY, DEFAULT_NOTIFY)
            ): bool,
            vol.Optional(
                CONF_NOTIFY_SERVICE, default=defaults.get(CONF_NOTIFY_SERVICE, "")
            ): str,
            vol.Optional(
                CONF_GRID_MAX_AGE,
                default=defaults.get(CONF_GRID_MAX_AGE, DEFAULT_GRID_MAX_AGE),
            ): int,
            vol.Optional(
                CONF_EXTERNAL_TIMEOUT,
                default=defaults.get(CONF_EXTERNAL_TIMEOUT, DEFAULT_EXTERNAL_TIMEOUT),
            ): int,
        }
    )


def _dynamic_schema(defaults: dict) -> vol.Schema:
    """Everything the Dynamic mode needs. All optional - without a price sensor
    the mode is simply not offered, and the rest of the integration is
    unaffected.

    The solar questions used to live here too, which put the two halves of one
    decision on one long screen: these fields say *when* to buy, the solar ones
    say *how much room to leave the sun*. They are their own section now.
    """
    return vol.Schema(
        {
            vol.Required(
                CONF_PRICE_SOURCE,
                default=defaults.get(CONF_PRICE_SOURCE)
                or (SOURCE_ENTITY if defaults.get(CONF_PRICE_SENSOR) else SOURCE_NONE),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[SOURCE_NONE, *SUPPLIERS, SOURCE_ENTITY],
                    translation_key="price_source",
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            vol.Required(
                CONF_PRICE_RESOLUTION,
                default=defaults.get(
                    CONF_PRICE_RESOLUTION, DEFAULT_PRICE_RESOLUTION
                ),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=RESOLUTIONS,
                    translation_key="price_resolution",
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            vol.Optional(
                CONF_CHEAP_HOURS,
                default=defaults.get(CONF_CHEAP_HOURS, DEFAULT_CHEAP_HOURS),
            ): vol.Coerce(float),
            vol.Optional(
                CONF_PRICE_MARGIN,
                default=defaults.get(CONF_PRICE_MARGIN, DEFAULT_PRICE_MARGIN),
            ): vol.Coerce(float),
            vol.Optional(
                CONF_EXPENSIVE_HOURS,
                default=defaults.get(CONF_EXPENSIVE_HOURS, DEFAULT_EXPENSIVE_HOURS),
            ): vol.Coerce(float),
            # the third of the three "how full does buying fill them" settings.
            # The other two are entities, so that they can be moved while you
            # watch what yesterday actually did; this one is a fallback for
            # before the capacity has been measured, so it belongs with the
            # rest of the buying rules rather than on a screen of its own.
            vol.Optional(
                CONF_CHARGE_BELOW_SOC,
                default=defaults.get(CONF_CHARGE_BELOW_SOC, DEFAULT_CHARGE_BELOW_SOC),
            ): int,
            vol.Optional(
                CONF_FILL_BEFORE_DEAR_DAY,
                default=defaults.get(
                    CONF_FILL_BEFORE_DEAR_DAY, DEFAULT_FILL_BEFORE_DEAR_DAY
                ),
            ): bool,
        }
    )


def _solar_schema(defaults: dict) -> vol.Schema:
    """What the sun is expected to bring, which is what the buy ceiling leaves
    room for. Empty here simply means the ceiling has nothing to go on."""
    return vol.Schema(
        {
            # several: Forecast.Solar publishes one sensor per roof plane
            vol.Optional(
                CONF_SOLAR_FORECAST_SENSORS,
                description={
                    "suggested_value": defaults.get(CONF_SOLAR_FORECAST_SENSORS)
                },
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", multiple=True)
            ),
            # tomorrow's, for refilling a sale from the sun; empty finds the
            # "_tomorrow" twins of the sensors above by itself
            vol.Optional(
                CONF_SOLAR_FORECAST_TOMORROW_SENSORS,
                description={
                    "suggested_value": defaults.get(CONF_SOLAR_FORECAST_TOMORROW_SENSORS)
                },
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", multiple=True)
            ),
            vol.Optional(
                CONF_SOLAR_PRODUCED_SENSOR,
                description={
                    "suggested_value": defaults.get(CONF_SOLAR_PRODUCED_SENSOR)
                },
            ): _SENSOR,
            vol.Optional(
                CONF_SOLAR_FORECAST_MAX,
                default=defaults.get(
                    CONF_SOLAR_FORECAST_MAX, DEFAULT_SOLAR_FORECAST_MAX
                ),
            ): vol.Coerce(float),
        }
    )


def _trading_schema(defaults: dict) -> vol.Schema:
    """What selling to the grid earns, and what it costs the packs.

    Both are the owner's to fill in: the feed-in terms are their contract's,
    the price of the packs is what they paid. Nothing here switches selling
    on - that is the "Slim handelen" select on the device page, so it can be
    tried in shadow first and turned off from a dashboard.
    """
    return vol.Schema(
        {
            vol.Required(
                CONF_FEED_IN_BASIS,
                default=defaults.get(CONF_FEED_IN_BASIS, DEFAULT_FEED_IN_BASIS),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=FEED_IN_BASES,
                    translation_key="feed_in_basis",
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            vol.Optional(
                CONF_FEED_IN_FIXED,
                default=defaults.get(CONF_FEED_IN_FIXED, DEFAULT_FEED_IN_FIXED),
            ): _amount(0, 2, "€/kWh", step=0.001),
            vol.Optional(
                CONF_FEED_IN_CORRECTION,
                default=defaults.get(
                    CONF_FEED_IN_CORRECTION, DEFAULT_FEED_IN_CORRECTION
                ),
            ): _amount(-1, 1, "€/kWh", step=0.001),
            vol.Optional(
                CONF_SALDERING_UNTIL,
                default=defaults.get(CONF_SALDERING_UNTIL, DEFAULT_SALDERING_UNTIL),
            ): selector.DateSelector(),
            vol.Optional(
                CONF_BATTERY_PRICE,
                default=defaults.get(CONF_BATTERY_PRICE, DEFAULT_BATTERY_PRICE),
            ): _amount(0, 100000, "€", step=1),
            vol.Optional(
                CONF_BATTERY_CYCLES,
                default=defaults.get(CONF_BATTERY_CYCLES, DEFAULT_BATTERY_CYCLES),
            ): _amount(100, 20000, "cycli", step=100),
            vol.Optional(
                CONF_TRADE_MARGIN,
                default=defaults.get(CONF_TRADE_MARGIN, DEFAULT_TRADE_MARGIN),
            ): _amount(0, 1, "€/kWh", step=0.01),
        }
    )


def _phases_schema(defaults: dict) -> vol.Schema:
    """Fuse protection. Empty sensor list = the whole feature is off."""
    return vol.Schema(
        {
            vol.Optional(
                CONF_PHASE_SENSORS,
                description={"suggested_value": defaults.get(CONF_PHASE_SENSORS)},
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", multiple=True)
            ),
            vol.Optional(
                CONF_PHASE_LIMIT_AMPS,
                default=defaults.get(
                    CONF_PHASE_LIMIT_AMPS, DEFAULT_PHASE_LIMIT_AMPS
                ),
            ): _amount(6, 100, "A"),
            vol.Optional(
                CONF_PHASE_VOLTAGE,
                default=defaults.get(CONF_PHASE_VOLTAGE, DEFAULT_PHASE_VOLTAGE),
            ): _amount(100, 300, "V"),
            vol.Optional(
                CONF_PHASE_MARGIN,
                default=defaults.get(CONF_PHASE_MARGIN, DEFAULT_PHASE_MARGIN),
            ): _amount(0, 50, "%"),
            vol.Optional(
                CONF_PHASE_DETECT,
                default=defaults.get(CONF_PHASE_DETECT, DEFAULT_PHASE_DETECT),
            ): bool,
            vol.Optional(
                CONF_PHASE_REDETECT,
                default=defaults.get(CONF_PHASE_REDETECT, DEFAULT_PHASE_REDETECT),
            ): bool,
            vol.Optional(
                CONF_PHASE_PROBE_SECONDS,
                default=defaults.get(
                    CONF_PHASE_PROBE_SECONDS, DEFAULT_PHASE_PROBE_SECONDS
                ),
            ): _amount(10, 120, "s", step=5),
        }
    )


def _price_entity_schema(defaults: dict) -> vol.Schema:
    """The second half of the price question, when it is somebody else's sensor."""
    return vol.Schema(
        {
            vol.Optional(
                CONF_PRICE_SENSOR,
                description={"suggested_value": defaults.get(CONF_PRICE_SENSOR)},
            ): _SENSOR,
        }
    )


def _shadow_schema(defaults: dict) -> vol.Schema:
    """Settings for running alongside another controller without touching it."""
    return vol.Schema(
        {
            vol.Optional(
                CONF_SHADOW_SIMULATE,
                default=defaults.get(CONF_SHADOW_SIMULATE, DEFAULT_SHADOW_SIMULATE),
            ): bool,
            vol.Optional(
                CONF_BATTERY_POWER_SENSOR,
                description={
                    "suggested_value": defaults.get(CONF_BATTERY_POWER_SENSOR)
                },
            ): _SENSOR,
        }
    )


# -- the assistant (6 December) ----------------------------------------------------

#: how long the settings screen waits for the test answer: a 14B model on a
#: 12 GB card takes a while to load the first time
AI_TEST_TIMEOUT_S = 150


def _ai_connection_schema(defaults: dict) -> vol.Schema:
    """Where the answers come from."""
    return vol.Schema(
        {
            vol.Required(
                CONF_AI_PROVIDER,
                default=defaults.get(CONF_AI_PROVIDER, PROVIDER_NONE),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(PROVIDERS),
                    translation_key="ai_provider",
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
        }
    )


def _ai_server_schema(provider: str, defaults: dict) -> vol.Schema:
    """The address of an Ollama or OpenAI-compatible server, and a key for one
    that wants it. The key is never shown back: empty keeps the one stored."""
    fields: dict = {
        vol.Required(
            CONF_AI_URL,
            description={"suggested_value": defaults.get(CONF_AI_URL)},
        ): selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.URL)),
    }
    if provider == PROVIDER_OPENAI:
        fields[vol.Optional(CONF_AI_API_KEY)] = selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
        )
    return vol.Schema(fields)


def _ai_key_schema(has_key: bool) -> vol.Schema:
    """Claude's API key - required the first time, kept when left empty after."""
    secret = selector.TextSelector(
        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
    )
    if has_key:
        return vol.Schema({vol.Optional(CONF_AI_API_KEY): secret})
    return vol.Schema({vol.Required(CONF_AI_API_KEY): secret})


def _ai_model_schema(models: list[str], default: str) -> vol.Schema:
    """The models the server has, and any other name typed in."""
    return vol.Schema(
        {
            vol.Required(CONF_AI_MODEL, default=default): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=models,
                    custom_value=True,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
        }
    )


def _ai_task_schema(defaults: dict) -> vol.Schema:
    """An AI Task entity Home Assistant already has."""
    return vol.Schema(
        {
            vol.Required(
                CONF_AI_TASK_ENTITY,
                description={"suggested_value": defaults.get(CONF_AI_TASK_ENTITY)},
            ): selector.EntitySelector(selector.EntitySelectorConfig(domain="ai_task")),
        }
    )


def _ai_adviser_schema(defaults: dict) -> vol.Schema:
    """The adviser: whether, how often, and what else it may read."""
    return vol.Schema(
        {
            vol.Optional(
                CONF_AI_ADVISER, default=bool(defaults.get(CONF_AI_ADVISER, False))
            ): bool,
            vol.Optional(
                CONF_AI_SCHEDULE,
                default=defaults.get(CONF_AI_SCHEDULE, SCHEDULE_HOURLY),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(SCHEDULES),
                    translation_key="ai_schedule",
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            vol.Optional(
                CONF_AI_EXTRA_ENTITIES,
                description={"suggested_value": defaults.get(CONF_AI_EXTRA_ENTITIES)},
            ): selector.EntitySelector(selector.EntitySelectorConfig(multiple=True)),
            vol.Optional(
                CONF_AI_NOTE,
                description={"suggested_value": defaults.get(CONF_AI_NOTE)},
            ): selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
            # what the airco is learned against (6 December)
            vol.Optional(
                CONF_AI_OUTDOOR_SENSOR,
                description={"suggested_value": defaults.get(CONF_AI_OUTDOOR_SENSOR)},
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="temperature")
            ),
            # who is home, and when: at home with Ollama it goes along by
            # default; to a provider in the cloud only when the owner says so
            vol.Optional(
                CONF_AI_SHARE_PATTERNS,
                default=bool(
                    defaults.get(
                        CONF_AI_SHARE_PATTERNS,
                        defaults.get(CONF_AI_PROVIDER) == PROVIDER_OLLAMA,
                    )
                ),
            ): bool,
        }
    )


def _ai_airco_schema(defaults: dict, phones: list[str]) -> vol.Schema:
    """The airco steward: which airco's, whose phones, from what price."""
    return vol.Schema(
        {
            vol.Optional(CONF_AI_AIRCO, default=bool(defaults.get(CONF_AI_AIRCO, False))): bool,
            vol.Optional(
                CONF_AI_CLIMATES,
                description={"suggested_value": defaults.get(CONF_AI_CLIMATES)},
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="climate", multiple=True)
            ),
            vol.Optional(
                CONF_AI_PERSONS,
                description={"suggested_value": defaults.get(CONF_AI_PERSONS)},
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="person", multiple=True)
            ),
            vol.Optional(
                CONF_AI_NOTIFY,
                description={"suggested_value": defaults.get(CONF_AI_NOTIFY)},
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=phones,
                    custom_value=True,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Optional(
                CONF_AI_THRESHOLD,
                default=defaults.get(CONF_AI_THRESHOLD, DEFAULT_AI_THRESHOLD),
            ): _amount(0, 2, "EUR/kWh", 0.01),
            vol.Optional(
                CONF_AI_MIN_TEMP,
                default=defaults.get(CONF_AI_MIN_TEMP, DEFAULT_AI_MIN_TEMP),
            ): _amount(5, 25, "°C", 0.5),
            vol.Optional(
                CONF_AI_MAX_TEMP,
                default=defaults.get(CONF_AI_MAX_TEMP, DEFAULT_AI_MAX_TEMP),
            ): _amount(20, 35, "°C", 0.5),
        }
    )


def _phones(hass) -> list[str]:
    """The phones of the Home Assistant app: only those can ask Ja or Nee."""
    try:
        services = hass.services.async_services_for_domain("notify")
    except AttributeError:
        services = hass.services.async_services().get("notify", {})
    return [f"notify.{name}" for name in sorted(services) if name.startswith("mobile_app_")]


def _ai_flow_error(err: AssistantError) -> str:
    """One of the errors the settings screen has words for."""
    if err.kind in ("cannot_connect", "invalid_auth", "model_missing", "not_installed"):
        return f"ai_{err.kind}"
    return "ai_test_failed"


class BatteryManagementConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the setup wizard."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._units: list[dict] = []
        self._unit_total = 2
        self._unit_index = 0
        self._suggestion: dict[str, Any] = {}
        self._pending_unit: dict[str, Any] = {}

    async def async_step_user(self, user_input: dict | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._unit_total = user_input.pop(CONF_UNIT_COUNT)
            self._data.update(user_input)
            return await self.async_step_unit_device()

        schema = vol.Schema(
            {
                vol.Required(CONF_GRID_POWER): _SENSOR,
                vol.Required(CONF_UNIT_COUNT, default=2): vol.All(int, vol.Range(min=1, max=6)),
                vol.Optional(CONF_BIAS, default=DEFAULT_BIAS): int,
                vol.Optional(CONF_DEADBAND, default=DEFAULT_DEADBAND): int,
                vol.Optional(CONF_KP, default=DEFAULT_KP): vol.Coerce(float),
                vol.Optional(CONF_INTERVAL, default=DEFAULT_INTERVAL): int,
                vol.Optional(CONF_MIN_OUTPUT, default=DEFAULT_MIN_OUTPUT): int,
                vol.Optional(CONF_UNIT_MAX, default=DEFAULT_UNIT_MAX): int,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    def _resolve_device(self, device_id: str) -> dict[str, Any]:
        """Pre-fill this unit's pickers from one Anker device's entities."""
        entity_registry = er.async_get(self.hass)
        entities = er.async_entries_for_device(
            entity_registry, device_id, include_disabled_entities=False
        )
        suggestion: dict[str, Any] = match_unit_entities(
            [entity.entity_id for entity in entities]
        )

        device = dr.async_get(self.hass).async_get(device_id)
        if device and (device.name_by_user or device.name):
            suggestion[CONF_UNIT_NAME] = device.name_by_user or device.name
        return suggestion

    async def async_step_unit_device(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Offer to resolve the six entities from a device, before the pickers."""
        if user_input is not None:
            device_id = user_input.get(CONF_DEVICE)
            self._suggestion = self._resolve_device(device_id) if device_id else {}
            return await self.async_step_unit()

        return self.async_show_form(
            step_id="unit_device",
            data_schema=vol.Schema(
                {vol.Optional(CONF_DEVICE): selector.DeviceSelector()}
            ),
            description_placeholders={
                "index": str(self._unit_index + 1),
                "total": str(self._unit_total),
            },
        )

    async def async_step_unit(self, user_input: dict | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            errors = validate_unit(
                user_input,
                [u[CONF_UNIT_NAME] for u in self._units],
                self.hass.states.get,
            )
            if not errors:
                self._pending_unit = user_input
                return await self.async_step_unit_modes()

        suggested = user_input or {
            CONF_UNIT_NAME: f"Batterij {self._unit_index + 1}",
            **self._suggestion,
        }
        return self.async_show_form(
            step_id="unit",
            data_schema=self.add_suggested_values_to_schema(_unit_schema(), suggested),
            errors=errors,
            description_placeholders={
                "index": str(self._unit_index + 1),
                "total": str(self._unit_total),
            },
        )

    async def async_step_unit_modes(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Map this unit's own mode options onto what we need them to mean."""
        unit = self._pending_unit
        options = _mode_options(self.hass, unit[CONF_MODE_SELECT])

        if user_input is not None:
            unit = {**unit, **user_input}
            self._units.append(unit)
            self._pending_unit = {}
            self._unit_index += 1
            if self._unit_index >= self._unit_total:
                self._data[CONF_UNITS] = self._units
                return self.async_create_entry(
                    title="Battery Management", data=self._data
                )
            self._suggestion = {}
            return await self.async_step_unit_device()

        return self.async_show_form(
            step_id="unit_modes",
            data_schema=_mode_schema(options, unit),
            description_placeholders={
                "name": unit.get(CONF_UNIT_NAME, ""),
                "options": ", ".join(options),
            },
        )

    @staticmethod
    @callback
    def async_get_options_flow(entry: ConfigEntry) -> OptionsFlow:
        return BatteryManagementOptionsFlow(entry)


class BatteryManagementOptionsFlow(OptionsFlow):
    """Tune the control parameters, or correct a unit's entities."""

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry
        self._units: list[dict] = [dict(u) for u in entry.data.get(CONF_UNITS, [])]
        self._unit_index = 0
        self._pending_unit: dict = {}
        self._pending_options: dict = {}
        self._ai_models: list[str] = []
        self._ai_error = ""

    def _merged(self, user_input: dict, *clears: str) -> dict:
        """One section's answers, folded into the options already stored.

        Home Assistant replaces the *whole* options dict with whatever a step
        hands back, so a step returning only its own fields silently deletes
        every other section. That is how a tuning save wiped the solar sensors
        at the primary site: nothing looked wrong, the settings were simply
        gone. Every step goes through here now, and a test walks all of them.

        `clears` names the pickers where emptying the field has to mean
        "remove it" rather than "fall back to the old value".
        """
        merged = {**self._entry.options}
        for key in clears:
            merged.pop(key, None)
        merged.update(user_input)
        return merged

    def _save(self, user_input: dict, *clears: str) -> ConfigFlowResult:
        return self.async_create_entry(title="", data=self._merged(user_input, *clears))

    async def async_step_init(self, user_input: dict | None = None) -> ConfigFlowResult:
        """One screen per question somebody actually has.

        This was three screens, one of which - "tuning" - had collected
        everything that did not obviously belong anywhere else: the gain of the
        control loop next to how long a trace file is kept. Sections are cheap
        and scrolling past fourteen unrelated fields to find one is not, so they
        are split by what the setting is *about*, in the order you would meet
        them: regulate, then the packs, then prices, then sun, then the
        protections, then the plumbing.
        """
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                option
                for option in [
                    "control",
                    "battery",
                    "dynamic",
                    "solar",
                    "trading",
                    "phases",
                    "units",
                    "remove_unit",
                    "logging",
                    "shadow",
                    "assistant",
                ]
                # taking one out only makes sense while another is left to steer
                if option != "remove_unit" or len(self._units) > 1
            ],
        )

    async def async_step_control(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self._save(user_input, CONF_BIG_LOADS)
        defaults = {**self._entry.data, **self._entry.options}
        return self.async_show_form(
            step_id="control", data_schema=_control_schema(defaults)
        )

    async def async_step_battery(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self._save(user_input)
        defaults = {**self._entry.data, **self._entry.options}
        return self.async_show_form(
            step_id="battery", data_schema=_battery_schema(defaults)
        )

    async def async_step_logging(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self._save(user_input)
        defaults = {**self._entry.data, **self._entry.options}
        return self.async_show_form(
            step_id="logging", data_schema=_logging_schema(defaults)
        )

    async def async_step_solar(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            # an emptied picker must actually clear, not fall back to the old one
            return self._save(
                user_input,
                CONF_SOLAR_FORECAST_SENSORS,
                CONF_SOLAR_FORECAST_TOMORROW_SENSORS,
                CONF_SOLAR_PRODUCED_SENSOR,
            )
        defaults = {**self._entry.data, **self._entry.options}
        return self.async_show_form(
            step_id="solar", data_schema=_solar_schema(defaults)
        )

    async def async_step_trading(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self._save(user_input)
        defaults = {**self._entry.data, **self._entry.options}
        return self.async_show_form(
            step_id="trading", data_schema=_trading_schema(defaults)
        )

    async def async_step_dynamic(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            merged = self._merged(user_input)
            # Which price source, then which supplier or which sensor. Only the
            # sensor route needs a second screen; asking anyway would be a form
            # with one disabled field on it.
            if merged.get(CONF_PRICE_SOURCE) == SOURCE_ENTITY:
                self._pending_options = merged
                return await self.async_step_price_entity()
            merged.pop(CONF_PRICE_SENSOR, None)
            return self.async_create_entry(title="", data=merged)

        defaults = {**self._entry.data, **self._entry.options}
        return self.async_show_form(
            step_id="dynamic", data_schema=_dynamic_schema(defaults)
        )

    async def async_step_price_entity(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Which sensor, when the prices come from another integration."""
        merged = self._pending_options
        if user_input is not None:
            merged.pop(CONF_PRICE_SENSOR, None)
            merged.update(user_input)
            return self.async_create_entry(title="", data=merged)

        defaults = {**self._entry.data, **self._entry.options}
        return self.async_show_form(
            step_id="price_entity", data_schema=_price_entity_schema(defaults)
        )

    async def async_step_unit_modes(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        current = self._units[self._unit_index]
        unit = {**current, **self._pending_unit}
        options = _mode_options(self.hass, unit[CONF_MODE_SELECT])

        if user_input is not None:
            merged = {**unit}
            merged.pop(CONF_MODE_SAFE, None)  # an emptied picker must clear
            merged.update(user_input)
            self._units[self._unit_index] = merged
            self._pending_unit = {}
            self._unit_index += 1
            if self._unit_index >= len(self._units):
                # the entities live in entry.data, not in the options
                self.hass.config_entries.async_update_entry(
                    self._entry, data={**self._entry.data, CONF_UNITS: self._units}
                )
                return self.async_create_entry(title="", data=dict(self._entry.options))
            return await self.async_step_units()

        return self.async_show_form(
            step_id="unit_modes",
            data_schema=_mode_schema(options, unit),
            description_placeholders={
                "name": unit.get(CONF_UNIT_NAME, ""),
                "options": ", ".join(options),
            },
        )

    async def async_step_phases(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        defaults = {**self._entry.data, **self._entry.options}
        errors: dict[str, str] = {}

        if user_input is not None:
            errors = validate_phases(user_input, defaults.get(CONF_GRID_POWER))
            if not errors:
                # emptying the sensor list must switch the protection off, not
                # silently keep guarding with yesterday's entities
                return self._save(user_input, CONF_PHASE_SENSORS)
            defaults = {**defaults, **user_input}

        return self.async_show_form(
            step_id="phases", data_schema=_phases_schema(defaults), errors=errors
        )

    async def async_step_shadow(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        defaults = {**self._entry.data, **self._entry.options}
        errors: dict[str, str] = {}

        if user_input is not None:
            errors = validate_shadow(user_input, defaults.get(CONF_GRID_POWER))
            if not errors:
                return self._save(user_input, CONF_BATTERY_POWER_SENSOR)
            defaults = {**defaults, **user_input}

        return self.async_show_form(
            step_id="shadow", data_schema=_shadow_schema(defaults), errors=errors
        )

    async def async_step_remove_unit(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Take one pack out, and keep everything else that was set and learned.

        28 November: the two packs were joined into one home in the Anker
        app, which then reports them as one device of 28 kWh, and the second
        unit was left pointing at entities that no longer answer. Removing
        the entry and setting it up again would have thrown away what it had
        measured - the round trip, the house's hours, the savings - for the
        sake of one pack too many.
        """
        names = [u.get(CONF_UNIT_NAME, "") for u in self._units]
        if len(self._units) <= 1:
            return self.async_abort(reason="last_unit")

        if user_input is not None:
            gone = user_input["unit"]
            self._units = [u for u in self._units if u.get(CONF_UNIT_NAME, "") != gone]
            # the entities live in entry.data, not in the options
            self.hass.config_entries.async_update_entry(
                self._entry, data={**self._entry.data, CONF_UNITS: self._units}
            )
            return self.async_create_entry(title="", data=dict(self._entry.options))

        return self.async_show_form(
            step_id="remove_unit",
            data_schema=vol.Schema(
                {
                    vol.Required("unit"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=names, mode=selector.SelectSelectorMode.DROPDOWN
                        )
                    )
                }
            ),
        )

    async def async_step_units(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Walk the units one by one, prefilled with what is configured now."""
        errors: dict[str, str] = {}

        if user_input is not None:
            others = [
                u[CONF_UNIT_NAME]
                for i, u in enumerate(self._units)
                if i != self._unit_index
            ]
            errors = validate_unit(user_input, others, self.hass.states.get)
            if not errors:
                # carry the mode mapping through to its own step, exactly as the
                # wizard does - it is the setting that decides what a pack does
                # when the coordinator lets go, so it must stay correctable
                self._pending_unit = user_input
                return await self.async_step_unit_modes()

        current = self._units[self._unit_index]
        shown = dict(user_input or current)
        # entries from before several legs were possible hold a bare number
        shown[CONF_UNIT_PHASE] = _phase_choice(shown.get(CONF_UNIT_PHASE))
        return self.async_show_form(
            step_id="units",
            data_schema=self.add_suggested_values_to_schema(_unit_schema(), shown),
            errors=errors,
            description_placeholders={
                "index": str(self._unit_index + 1),
                "total": str(len(self._units)),
                "name": current.get(CONF_UNIT_NAME, ""),
            },
        )

    # -- the assistant (6 December) -------------------------------------------

    async def async_step_assistant(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Where the answers come from, and what the assistant may do."""
        return self.async_show_menu(
            step_id="assistant",
            menu_options=["ai_connection", "ai_adviser", "ai_airco"],
        )

    def _ai_defaults(self) -> dict:
        return {**self._entry.data, **self._entry.options}

    async def async_step_ai_connection(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        defaults = self._ai_defaults()
        if user_input is not None:
            provider = user_input[CONF_AI_PROVIDER]
            merged = self._merged(user_input)
            if provider != defaults.get(CONF_AI_PROVIDER):
                # another provider: its address, key and model start afresh
                for key in (CONF_AI_URL, CONF_AI_API_KEY, CONF_AI_MODEL, CONF_AI_TASK_ENTITY):
                    merged.pop(key, None)
            self._pending_options = merged
            if provider == PROVIDER_NONE:
                return self.async_create_entry(title="", data=merged)
            if provider == PROVIDER_AI_TASK:
                return await self.async_step_ai_task()
            if provider == PROVIDER_ANTHROPIC:
                return await self.async_step_ai_key()
            return await self.async_step_ai_server()
        return self.async_show_form(
            step_id="ai_connection", data_schema=_ai_connection_schema(defaults)
        )

    async def _ai_fetch_models(self, candidate: dict) -> dict[str, str]:
        """Reach the server and read its models. Errors for the form, if any."""
        provider = make_provider(self.hass, candidate)
        try:
            self._ai_models = await provider.async_models()
        except AssistantError as err:
            self._ai_error = str(err)
            return {"base": _ai_flow_error(err)}
        finally:
            await provider.async_close()
        return {}

    async def async_step_ai_server(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Ollama's or an OpenAI-compatible server's address."""
        merged = self._pending_options
        provider = merged[CONF_AI_PROVIDER]
        errors: dict[str, str] = {}
        if user_input is not None:
            candidate = {**merged, **{k: v for k, v in user_input.items() if v}}
            candidate[CONF_AI_URL] = str(candidate.get(CONF_AI_URL, "")).strip().rstrip("/")
            errors = await self._ai_fetch_models(candidate)
            if not errors:
                self._pending_options = candidate
                return await self.async_step_ai_model()
        shown = dict(merged)
        if not shown.get(CONF_AI_URL):
            shown[CONF_AI_URL] = (
                "http://" if provider == PROVIDER_OLLAMA else DEFAULT_OPENAI_URL
            )
        return self.async_show_form(
            step_id="ai_server",
            data_schema=_ai_server_schema(provider, shown),
            errors=errors,
            # hassfest allows no URLs in the translations themselves
            description_placeholders={
                "error": self._ai_error,
                "ollama_example": "http://192.168.1.50:11434",
                "openai_example": DEFAULT_OPENAI_URL,
            },
        )

    async def async_step_ai_key(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Claude's API key."""
        merged = self._pending_options
        errors: dict[str, str] = {}
        if user_input is not None:
            candidate = dict(merged)
            key = str(user_input.get(CONF_AI_API_KEY) or "").strip()
            if key:
                candidate[CONF_AI_API_KEY] = key
            errors = await self._ai_fetch_models(candidate)
            if not errors:
                self._pending_options = candidate
                return await self.async_step_ai_model()
        return self.async_show_form(
            step_id="ai_key",
            data_schema=_ai_key_schema(bool(merged.get(CONF_AI_API_KEY))),
            errors=errors,
            description_placeholders={"error": self._ai_error},
        )

    async def _ai_test(self, candidate: dict) -> dict[str, str]:
        """Ask one small question, so a wrong model shows here and not at 3 a.m."""
        provider = make_provider(self.hass, candidate)
        try:
            async with asyncio.timeout(AI_TEST_TIMEOUT_S):
                answer = await provider.async_generate(
                    "connection test",
                    "Je test of een verbinding werkt.",
                    "Antwoord met ok = true.",
                    [Field("ok", "boolean", "Altijd true.")],
                )
        except AssistantError as err:
            self._ai_error = str(err)
            return {"base": _ai_flow_error(err)}
        except TimeoutError:
            self._ai_error = f"no answer within {AI_TEST_TIMEOUT_S} s"
            return {"base": "ai_test_failed"}
        finally:
            await provider.async_close()
        if "ok" not in answer:
            self._ai_error = f"unexpected answer: {answer}"
            return {"base": "ai_test_failed"}
        return {}

    async def async_step_ai_model(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Which model, from what the server has - tested before it is saved."""
        merged = self._pending_options
        provider = merged[CONF_AI_PROVIDER]
        recommended = {
            PROVIDER_OLLAMA: DEFAULT_OLLAMA_MODEL,
            PROVIDER_ANTHROPIC: DEFAULT_ANTHROPIC_MODEL,
        }.get(provider)
        models = list(self._ai_models)
        if recommended and recommended not in models:
            # Ollama downloads it by itself once saved
            models.insert(0, recommended)
        errors: dict[str, str] = {}
        if user_input is not None:
            model = str(user_input[CONF_AI_MODEL]).strip()
            merged = {**merged, CONF_AI_MODEL: model}
            missing = isinstance(make_provider(self.hass, merged), OllamaProvider) and (
                model not in self._ai_models and f"{model}:latest" not in self._ai_models
            )
            # a model that still has to be downloaded cannot answer yet
            errors = {} if missing else await self._ai_test(merged)
            if not errors:
                return self.async_create_entry(title="", data=merged)
        current = merged.get(CONF_AI_MODEL)
        if current not in models:
            current = recommended if recommended in models else (models[0] if models else "")
        return self.async_show_form(
            step_id="ai_model",
            data_schema=_ai_model_schema(models, current or ""),
            errors=errors,
            description_placeholders={"error": self._ai_error},
        )

    async def async_step_ai_task(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """An AI Task entity of another integration."""
        merged = self._pending_options
        errors: dict[str, str] = {}
        if user_input is not None:
            merged = {**merged, **user_input}
            errors = await self._ai_test(merged)
            if not errors:
                return self.async_create_entry(title="", data=merged)
        return self.async_show_form(
            step_id="ai_task",
            data_schema=_ai_task_schema(merged),
            errors=errors,
            description_placeholders={"error": self._ai_error},
        )

    async def async_step_ai_adviser(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self._save(
                user_input, CONF_AI_EXTRA_ENTITIES, CONF_AI_NOTE, CONF_AI_OUTDOOR_SENSOR
            )
        return self.async_show_form(
            step_id="ai_adviser", data_schema=_ai_adviser_schema(self._ai_defaults())
        )

    async def async_step_ai_airco(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        defaults = self._ai_defaults()
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get(CONF_AI_AIRCO) and not (
                user_input.get(CONF_AI_CLIMATES)
                and user_input.get(CONF_AI_PERSONS)
                and user_input.get(CONF_AI_NOTIFY)
            ):
                # it cannot ask anyone, or about anything, or know who is home
                errors["base"] = "ai_airco_incomplete"
            else:
                return self._save(
                    user_input, CONF_AI_CLIMATES, CONF_AI_PERSONS, CONF_AI_NOTIFY
                )
            defaults = {**defaults, **user_input}
        if not defaults.get(CONF_AI_NOTIFY) and defaults.get(CONF_NOTIFY_SERVICE):
            defaults[CONF_AI_NOTIFY] = defaults[CONF_NOTIFY_SERVICE]
        return self.async_show_form(
            step_id="ai_airco",
            data_schema=_ai_airco_schema(defaults, _phones(self.hass)),
            errors=errors,
        )

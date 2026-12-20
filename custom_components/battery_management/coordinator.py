"""Core control logic for the Battery Management.

One "brain" that drives 2+ Anker SOLIX Max AC units (in Third-Party Control)
against a household grid-power sensor so they behave as a single system:

* anti-windup integral control -> the meter is driven toward ~0 (small import bias)
* both units always move the SAME direction (both charge or both discharge)
  -> cross-charging is structurally impossible
* SoC-weighted split -> the fuller unit discharges more / the emptier charges more
* min-output flooring -> tiny shares are consolidated onto one unit (no micro-cycling)
* kill-switch + fast-charge overrides, and a safe revert to self_consumption
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import statistics
import time
from collections import deque
from dataclasses import dataclass
from typing import Any
from datetime import date, datetime, timedelta, timezone

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .phases import (
    attribute_phase,
    effective_limit_w,
    leg_text,
    legs_of,
    other_load,
    parse_legs,
    room,
    unit_ceilings,
)
from .suppliers import FETCHERS, SOURCE_ENTITY, SOURCE_NONE, merge_answers
from .trace import Trace
from .trading import (
    ROUND_TRIP,
    FeedIn,
    blended_refill,
    solar_refill_share,
    export_value,
    grid_cost,
    payback_remaining,
    sell_margin,
    simple_payback,
    wear_per_kwh,
    yearly,
)
from .prices import (
    cheap_mean,
    cheapest_slots,
    cheaper_beyond,
    dearest_slots,
    next_dear_start,
    pick_cheapest,
    dear_slots,
    pick_dearest,
    parse_forecast,
    slot_at,
    slots_between,
    slots_to_buy,
    to_hourly,
    slots_in_window,
)
from .const import (
    CONF_BIAS,
    CONF_CHARGE_LIMIT,
    CONF_DEADBAND,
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
    CONF_CHARGE_POWER_SENSOR,
    CONF_UNIT_POWER_SENSOR,
    CONF_UNIT_PHASE,
    CONF_TARGET_NUMBER,
    CONF_TRACE,
    CONF_NOTIFY,
    CONF_BIG_LOADS,
    CONF_NOTIFY_SERVICE,
    CONF_TRACE_DAYS,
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
    CONF_EXPENSIVE_HOURS,
    CONF_EXTERNAL_TIMEOUT,
    CONF_FULL_CHARGE_MINUTES,
    CONF_PRICE_SENSOR,
    CONF_PRICE_RESOLUTION,
    CONF_PRICE_SOURCE,
    CONF_SOLAR_FORECAST_MAX,
    CONF_SHADOW_SIMULATE,
    CONF_SOLAR_FORECAST_SENSOR,
    CONF_SOLAR_FORECAST_SENSORS,
    CONF_SOLAR_PRODUCED_SENSOR,
    CONF_UNIT_MAX,
    CONF_UNIT_NAME,
    CONF_UNITS,
    DEFAULT_BIAS,
    DEFAULT_DEADBAND,
    DEFAULT_DRY_RUN,
    DEFAULT_EXTERNAL_TIMEOUT,
    DEFAULT_FAST_CHARGE_HOLD,
    DEFAULT_FILL_BEFORE_DEAR_DAY,
    DEFAULT_BATTERY_CYCLES,
    DEFAULT_BATTERY_PRICE,
    DEFAULT_FEED_IN_BASIS,
    DEFAULT_FEED_IN_CORRECTION,
    DEFAULT_FEED_IN_FIXED,
    DEFAULT_SALDERING_UNTIL,
    DEFAULT_SELL_FLOOR,
    DEFAULT_TRADE_MARGIN,
    TRADE_MODES,
    TRADE_OFF,
    TRADE_ON,
    TRADE_SHADOW,
    DEFAULT_CHARGE_BELOW_SOC,
    DEFAULT_CHEAP_HOURS,
    DEFAULT_PRICE_MARGIN,
    DEFAULT_BUY_CEILING_MAX,
    DEFAULT_BUY_CEILING_MIN,
    DEFAULT_DISCHARGE_RECOVERY,
    DEFAULT_EXPENSIVE_HOURS,
    DEFAULT_FULL_CHARGE_MINUTES,
    DEFAULT_INTERVAL,
    DEFAULT_GRID_MAX_AGE,
    UNACKED_TICKS,
    DEFAULT_KP,
    DEFAULT_MIN_OUTPUT,
    DEFAULT_TRACE,
    DEFAULT_TRACE_DAYS,
    TRACE_DIR,
    KP_RETURN_FACTOR,
    DEFAULT_MODE,
    DEFAULT_PHASE_DETECT,
    DEFAULT_PHASE_LIMIT_AMPS,
    DEFAULT_PHASE_MARGIN,
    DEFAULT_PHASE_PROBE_SECONDS,
    DEFAULT_PHASE_REDETECT,
    DEFAULT_PHASE_VOLTAGE,
    DEFAULT_PRICE_RESOLUTION,
    DEFAULT_SHADOW_SIMULATE,
    DEFAULT_SOC_RESERVE,
    DEFAULT_SOLAR_FORECAST_MAX,
    PRICE_CHASE_MINUTES,
    PRICE_PUBLISH_HOUR,
    PRICE_REFRESH_MINUTES,
    RESOLUTION_HOURLY,
    PRICE_TIMEOUT,
    PRICE_WINDOW_HOURS,
    DEFAULT_UNIT_MAX,
    DOMAIN,
    FALLBACK_CHARGE_LIMIT,
    FALLBACK_DISCHARGE_LIMIT,
    FLOW_CHARGE,
    FLOW_DISCHARGE,
    MAX_PRICE_AGE,
    MAX_ENERGY_GAP_INTERVALS,
    MONEY_FIELDS,
    CONF_SOLAR_FORECAST_TOMORROW_SENSORS,
    SOLAR_REFILL_HOURS,
    SOLAR_REFILL_NOON,
    ADVICE_KNOBS,
    ADVICE_MAX_HOURS,
    PAYBACK_MIN_HOURS,
    PAYBACK_RELIABLE_DAYS,
    TRADE_STATE_NOT_DYNAMIC,
    TRADE_STATE_OFF,
    TRADE_STATE_SELLING,
    TRADE_STATE_WAITING,
    TRADE_STATE_WOULD_SELL,
    PERIOD_DAY,
    PERIOD_HISTORY,
    BASE_LOAD_BUCKET,
    BASE_LOAD_HISTORY,
    BASE_LOAD_HOURS,
    BASE_LOAD_MIN_BUCKETS,
    BASE_LOAD_STEADY_W,
    BUY_CEILING_BAND,
    EXPECTED_KEEP_HOURS,
    EXPECTED_LEAD_HOURS,
    GOAL_DONE_KWH,
    PEAK_MIN_DURATION,
    SETTLE_TICKS,
    PACK_DRAIN_MIN_KWH,
    ALERT_NO_GRID_S,
    ALERT_OFFLINE_S,
    ALERT_SHORT_KWH,
    DEFAULT_NOTIFY,
    ROUND_TRIP_BOUNDS,
    ROUND_TRIP_DAYS,
    ROUND_TRIP_MIN_DAYS,
    ROUND_TRIP_MIN_KWH,
    SINGLE_PACK_BELOW_W,
    SINGLE_PACK_SWAP_POINTS,
    SOLAR_CAPTURE_DAYS,
    SOLAR_CAPTURE_FLOOR,
    SOLAR_CAPTURE_MIN_DAYS,
    SOLAR_CAPTURE_ROOM_MARGIN,
    SOLAR_CAPTURE_MIN_KWH,
    PERIOD_MONTH,
    PERIOD_WEEK,
    PERIODS,
    MIN_OUTPUT_RELEASE,
    MAX_SETPOINT_AGE,
    MODE_CHARGE_ONLY,
    MODE_DISCHARGE_ONLY,
    MODE_DYNAMIC,
    MODE_EXTERNAL,
    MODE_PAUSE,
    MODES,
    DEVICE_MODE_SELF,
    DEVICE_MODE_THIRD_PARTY,
    POLICY_DEADBAND,
    POLICY_MIN_OUTPUT,
    POLICY_DISABLED,
    POLICY_BUY_WINDOW,
    POLICY_SAVE_FOR_PEAK,
    POLICY_BIG_LOAD,
    POLICY_MINIMUM_HOLD,
    POLICY_CHEAPER_LATER,
    POLICY_TRADE_FILL,
    POLICY_TRADE_SELL,
    POLICY_CHEAPER_TOMORROW,
    POLICY_DYNAMIC_CHARGE,
    POLICY_SOLAR_HEADROOM,
    POLICY_DYNAMIC_NO_PRICES,
    POLICY_EXTERNAL,
    POLICY_EXTERNAL_STALE,
    POLICY_FAST_CHARGE,
    POLICY_FAST_CHARGE_HOLD,
    POLICY_GRID_ZERO,
    POLICY_MODE_CHARGE_ONLY,
    POLICY_MODE_DISCHARGE_ONLY,
    POLICY_MODE_PAUSE,
    POLICY_NO_GRID_DATA,
    POLICY_GRID_STALE,
    POLICY_NO_UNITS,
    POLICY_PACKS_EMPTY,
    POLICY_PACKS_FULL,
    POLICY_RECOVERING,
    POLICY_PHASE_DETECT,
    POLICY_PHASE_LIMIT,
    POLICY_SOC_RESERVE,
    PHASE_DETECT_BLOCKED,
    PHASE_DETECT_GAVE_UP,
    PHASE_DETECT_DONE,
    PHASE_DETECT_INCONCLUSIVE,
    PHASE_DETECT_MANUAL,
    PHASE_DETECT_OFF,
    PHASE_DETECT_PARTIAL,
    PHASE_DETECT_RUNNING,
    PHASE_DETECT_UNKNOWN,
    PHASE_MAX_ATTEMPTS,
    PHASE_PROBE_MIN_WATTS,
    PHASE_PROBE_SAMPLE,
    PHASE_RETRY_SECONDS,
    PHASE_SETTLE_MAX,
    PHASE_SETTLE_SECONDS,
    PHASE_SETTLE_STEP,
    PHASE_SETTLE_TOLERANCE,
    SAVE_DELAY,
    TICK_LOG_SIZE,
    STORAGE_VERSION,
    UNAVAILABLE_STATES,
)

_LOGGER = logging.getLogger(__name__)

#: how long a slot's recorded verdict is kept. Two days covers the chart, which
#: pages back one day, plus the restart that happens in the middle of it.
PRICE_HISTORY_HOURS = 48


def _period_key(name: str, local) -> str:
    """The calendar period a local moment falls in, as a sortable string.

    Sortable matters: the history is pruned with `sorted(...)[:-N]`, so the
    format has to order the way the calendar does. ISO weeks carry their own
    year, which is not always the calendar one - the last days of December can
    belong to week 1 of the next year - so the ISO year is written, and
    `period_started_at` parses it back the same way rather than by hand.
    """
    if name == PERIOD_DAY:
        return local.strftime("%Y-%m-%d")
    if name == PERIOD_WEEK:
        iso = local.isocalendar()
        return "%04d-W%02d" % (iso[0], iso[1])
    return local.strftime("%Y-%m")



def _ranges(hours) -> str:
    """Plan hours as local time ranges: "13:00-14:30 22:15-22:30".

    For the trace, where a list of ISO quarters would be unreadable. A range
    crossing midnight carries the next day's date on its start.
    """
    out: list[list] = []
    for hour in hours:
        start = dt_util.as_local(datetime.fromisoformat(hour["start"]))
        end = dt_util.as_local(datetime.fromisoformat(hour["end"]))
        if out and out[-1][1] == start:
            out[-1][1] = end
        else:
            out.append([start, end])
    today = dt_util.as_local(dt_util.utcnow()).date()
    return " ".join(
        ("" if start.date() == today else f"{start:%d-%m} ")
        + f"{start:%H:%M}-{end:%H:%M}"
        for start, end in out
    )

def _local_time(start: str) -> str:
    """"19:00", or "02-11 19:00" when it is not today - for the trace."""
    moment = dt_util.as_local(datetime.fromisoformat(start))
    today = dt_util.as_local(dt_util.utcnow()).date()
    return (f"{moment:%d-%m} " if moment.date() != today else "") + f"{moment:%H:%M}"


def _lot_end(lot: dict) -> datetime | None:
    """When a fill lot's sale window closes, or None for no (readable) lot."""
    try:
        end = datetime.fromisoformat(lot["until"]) if lot.get("until") else None
    except (TypeError, ValueError):
        return None
    return end if end is None or end.tzinfo else end.replace(tzinfo=timezone.utc)


def _day_nl(day: str) -> str:
    return {"today": "vandaag", "tomorrow": "morgen"}.get(day, day)


def _price_windows(rows: list[dict]) -> list[dict]:
    """The cheap and dear stretches ahead, as from-to with their mean price.

    The assistant's advice has to last through the stretch it is about - an
    advice to buy that expires before the cheap hours begin does nothing.
    """
    out: list[dict] = []
    for hour in rows:
        role = hour.get("role")
        if role not in ("cheap", "dear"):
            continue
        end = hour["start"] + timedelta(hours=1)
        last = out[-1] if out else None
        if last and last["role"] == role and last["_end"] == hour["start"]:
            last["_end"] = end
            last["_prices"].append(hour["price"])
            continue
        out.append({"role": role, "day": hour["day"], "_start": hour["start"],
                    "_end": end, "_prices": [hour["price"]]})
    return [
        {
            "role": w["role"],
            "day": w["day"],
            "from": w["_start"].strftime("%H:%M"),
            "to": w["_end"].strftime("%H:%M"),
            "avg_price": round(sum(w["_prices"]) / len(w["_prices"]), 3),
            "ends": w["_end"].isoformat(),
        }
        for w in out
    ]


def _slot_key_of(start: str) -> str:
    """`_slot_key` for a slot start already written out, as the plan does."""
    return datetime.fromisoformat(start).astimezone(timezone.utc).isoformat()


def _slot_key(slot) -> str:
    """A stable identity for a price slot: its start, normalised to UTC.

    Normalised because the identity has to survive being written to disk and
    read back, and because a supplier publishing `+02:00` must not produce a
    different key than the same moment published as `Z`. Plain Python rather
    than `dt_util`, so it stays testable without Home Assistant.
    """
    return slot.start.astimezone(timezone.utc).isoformat()


@dataclass
class UnitConfig:
    """Entity references for one battery unit."""

    name: str
    mode_select: str
    flow_select: str
    target_number: str
    soc_sensor: str
    charge_limit: str | None = None
    discharge_limit: str | None = None
    #: the pack's own power reading; observation only, never control
    power_sensor: str | None = None
    #: the pack's own *charging* power, for the sun-versus-grid energy split.
    #: Also observation only - but a different observation: `power_sensor`
    #: prefers `ac_output`, which is blind while charging.
    charge_power_sensor: str | None = None
    mode_control: str = DEVICE_MODE_THIRD_PARTY
    #: False when this entry predates the mode step, so both values below are
    #: defaults rather than choices - which is exactly when they are wrong
    modes_configured: bool = False
    #: empty means "do not touch the mode, just command 0" - which is what a
    #: unit without its own meter needs, since it has no self-consumption mode
    #: to fall back to. Holding 0 W indefinitely is a safe resting state; it is
    #: holding a *non-zero* command that gotcha 1 warns about.
    mode_safe: str | None = DEVICE_MODE_SELF

    @classmethod
    def from_entry(cls, raw: dict) -> "UnitConfig":
        """Build from a config-entry dict, which is keyed by the CONF_* names.

        The stored keys deliberately differ from the field names (they are the
        keys the config flow and translations use), so map them explicitly.
        The two SoC-limit entities are optional and simply absent when the user
        leaves them blank.
        """
        return cls(
            name=raw[CONF_UNIT_NAME],
            mode_select=raw[CONF_MODE_SELECT],
            flow_select=raw[CONF_FLOW_SELECT],
            target_number=raw[CONF_TARGET_NUMBER],
            soc_sensor=raw[CONF_SOC_SENSOR],
            charge_limit=raw.get(CONF_CHARGE_LIMIT),
            discharge_limit=raw.get(CONF_DISCHARGE_LIMIT),
            power_sensor=raw.get(CONF_UNIT_POWER_SENSOR),
            charge_power_sensor=raw.get(CONF_CHARGE_POWER_SENSOR),
            modes_configured=CONF_MODE_CONTROL in raw,
            mode_control=raw.get(CONF_MODE_CONTROL) or DEVICE_MODE_THIRD_PARTY,
            # An absent hand-back means two opposite things, and getting them
            # confused disarms the safety net on exactly the unit that needs it.
            # If the wizard stored a control mode, this entry went through the
            # mode step, so absent means the user deliberately left it empty -
            # what a pack with no self-consumption mode requires. Only an entry
            # predating the step gets the old fixed default.
            mode_safe=(
                raw.get(CONF_MODE_SAFE) or None
                if CONF_MODE_CONTROL in raw
                else raw.get(CONF_MODE_SAFE, DEVICE_MODE_SELF) or None
            ),
        )


@dataclass
class UnitState:
    """Live snapshot of one unit used inside a control tick."""

    cfg: UnitConfig
    online: bool
    soc: float
    charge_limit: float
    discharge_limit: float
    unit_max: float
    # What the pack is rated for, rather than what it offers this minute: the
    # size of the packs and the power the plan counts on (see `_unit_snapshot`)
    rated: float = 0.0

    def __post_init__(self) -> None:
        if not self.rated:
            self.rated = self.unit_max


@dataclass
class UnitStatus:
    """What the coordinator last saw and last commanded per unit.

    `target` deliberately keeps the last commanded value when a unit drops
    offline: Third-Party Control has no watchdog, so the device is still
    executing that command. Zeroing it here would claim the unit had stopped.
    """

    online: bool = False
    soc: float | None = None
    target: int = 0             # + = discharging, - = charging (W)
    flow: str | None = None


def _parse_day(value, fallback: str) -> date:
    """A date from settings, or the fallback when it is missing or garbled."""
    try:
        return date.fromisoformat(str(value)) if value else date.fromisoformat(fallback)
    except ValueError:
        return date.fromisoformat(fallback)


class BatteryCoordinator:
    """Runs the periodic control loop and holds shared state."""

    def __init__(self, hass: HomeAssistant, entry) -> None:
        self.hass = hass
        self.entry = entry
        data = {**entry.data, **entry.options}
        # Advice from outside lies over five of the owner's settings (see
        # `_advised`); set first, because those settings are read through it.
        self._advice: dict | None = None
        self.ai_advice_live: bool = False

        self._grid_sensor: str = data[CONF_GRID_POWER]
        self._units: list[UnitConfig] = [
            UnitConfig.from_entry(u) for u in data[CONF_UNITS]
        ]

        self._bias: float = float(data.get(CONF_BIAS, DEFAULT_BIAS))
        self._deadband: float = float(data.get(CONF_DEADBAND, DEFAULT_DEADBAND))
        self._kp: float = float(data.get(CONF_KP, DEFAULT_KP))
        configured_return = data.get(CONF_KP_RETURN)
        self._kp_return: float = (
            float(configured_return)
            if configured_return is not None
            else self._kp * KP_RETURN_FACTOR
        )
        self._interval: int = int(data.get(CONF_INTERVAL, DEFAULT_INTERVAL))
        self._min_output: float = float(data.get(CONF_MIN_OUTPUT, DEFAULT_MIN_OUTPUT))
        self._unit_ceiling: float = float(data.get(CONF_UNIT_MAX, DEFAULT_UNIT_MAX))
        self._fast_charge_hold: bool = bool(
            data.get(CONF_FAST_CHARGE_HOLD, DEFAULT_FAST_CHARGE_HOLD)
        )
        #: Off by default: it overrides the plain "only top up below" threshold,
        #: which is a setting somebody chose, so it is opted into rather than
        #: arriving with an update.
        self._fill_before_dear_day: bool = bool(
            data.get(CONF_FILL_BEFORE_DEAR_DAY, DEFAULT_FILL_BEFORE_DEAR_DAY)
        )
        self._full_charge_minutes: float = float(
            data.get(CONF_FULL_CHARGE_MINUTES, DEFAULT_FULL_CHARGE_MINUTES)
        )
        # selling to the grid: the owner's contract and the owner's packs
        self._feed_in = FeedIn(
            basis=str(data.get(CONF_FEED_IN_BASIS) or DEFAULT_FEED_IN_BASIS),
            fixed=float(data.get(CONF_FEED_IN_FIXED, DEFAULT_FEED_IN_FIXED)),
            correction=float(
                data.get(CONF_FEED_IN_CORRECTION, DEFAULT_FEED_IN_CORRECTION)
            ),
        )
        self._saldering_until: date = _parse_day(
            data.get(CONF_SALDERING_UNTIL), DEFAULT_SALDERING_UNTIL
        )
        self._battery_price: float = float(
            data.get(CONF_BATTERY_PRICE, DEFAULT_BATTERY_PRICE)
        )
        self._battery_cycles: float = float(
            data.get(CONF_BATTERY_CYCLES, DEFAULT_BATTERY_CYCLES)
        )
        self._trade_margin: float = float(
            data.get(CONF_TRADE_MARGIN, DEFAULT_TRADE_MARGIN)
        )
        self._price_sensor: str | None = data.get(CONF_PRICE_SENSOR) or None
        self._price_resolution: str = (
            data.get(CONF_PRICE_RESOLUTION) or DEFAULT_PRICE_RESOLUTION
        )
        # entries made before suppliers could be asked directly have a sensor
        # and no source, which is exactly what SOURCE_ENTITY means
        self._price_source: str = data.get(CONF_PRICE_SOURCE) or (
            SOURCE_ENTITY if self._price_sensor else SOURCE_NONE
        )
        self._price_margin: float = float(
            data.get(CONF_PRICE_MARGIN, DEFAULT_PRICE_MARGIN)
        )
        self._cheap_hours: float = float(
            data.get(CONF_CHEAP_HOURS, DEFAULT_CHEAP_HOURS)
        )
        self._charge_below_soc: float = float(
            data.get(CONF_CHARGE_BELOW_SOC, DEFAULT_CHARGE_BELOW_SOC)
        )
        forecast = data.get(CONF_SOLAR_FORECAST_SENSORS)
        if not forecast:
            # entries made before several planes could be picked
            single = data.get(CONF_SOLAR_FORECAST_SENSOR)
            forecast = [single] if single else []
        self._solar_forecast_sensors: list[str] = list(forecast)
        self._solar_tomorrow_sensors: list[str] = list(
            data.get(CONF_SOLAR_FORECAST_TOMORROW_SENSORS) or []
        )
        self._solar_produced_sensor: str | None = (
            data.get(CONF_SOLAR_PRODUCED_SENSOR) or None
        )
        self._expensive_hours: float = float(
            data.get(CONF_EXPENSIVE_HOURS, DEFAULT_EXPENSIVE_HOURS)
        )
        self._solar_forecast_max: float = float(
            data.get(CONF_SOLAR_FORECAST_MAX, DEFAULT_SOLAR_FORECAST_MAX)
        )
        self._shadow_simulate: bool = bool(
            data.get(CONF_SHADOW_SIMULATE, DEFAULT_SHADOW_SIMULATE)
        )
        self._battery_power_sensor: str | None = (
            data.get(CONF_BATTERY_POWER_SENSOR) or None
        )
        self._discharge_recovery: float = float(
            data.get(CONF_DISCHARGE_RECOVERY, DEFAULT_DISCHARGE_RECOVERY)
        )
        self._external_timeout: float = float(
            data.get(CONF_EXTERNAL_TIMEOUT, DEFAULT_EXTERNAL_TIMEOUT)
        )
        self._grid_max_age: float = float(
            data.get(CONF_GRID_MAX_AGE, DEFAULT_GRID_MAX_AGE)
        )

        # --- per-phase fuse protection (entirely opt-in) ---------------------
        self._phase_sensors: list[str] = list(data.get(CONF_PHASE_SENSORS) or [])
        self._phase_amps: float = float(
            data.get(CONF_PHASE_LIMIT_AMPS, DEFAULT_PHASE_LIMIT_AMPS)
        )
        self._phase_volts: float = float(
            data.get(CONF_PHASE_VOLTAGE, DEFAULT_PHASE_VOLTAGE)
        )
        self._phase_margin: float = float(
            data.get(CONF_PHASE_MARGIN, DEFAULT_PHASE_MARGIN)
        )
        self._phase_detect: bool = bool(
            data.get(CONF_PHASE_DETECT, DEFAULT_PHASE_DETECT)
        )
        self._phase_redetect: bool = bool(
            data.get(CONF_PHASE_REDETECT, DEFAULT_PHASE_REDETECT)
        )
        self._probe_seconds: float = float(
            data.get(CONF_PHASE_PROBE_SECONDS, DEFAULT_PHASE_PROBE_SECONDS)
        )
        # Typed in per unit, and it wins over anything we work out ourselves:
        # somebody who has read the meter cupboard knows better than a probe.
        # One leg, or several for a unit that spans them ("1+3": two packs
        # joined into one home, 3 December).
        self._phase_manual: dict[str, int | tuple[int, ...] | None] = {
            u[CONF_UNIT_NAME]: parse_legs(u.get(CONF_UNIT_PHASE))
            for u in data[CONF_UNITS]
        }

        # runtime state
        self.enabled: bool = False
        self.fast_charge: bool = False
        self.dry_run: bool = DEFAULT_DRY_RUN
        self.suppressed_commands: int = 0
        # a flight recorder, so a download can answer "what happened at 14:32"
        self.tick_log: deque = deque(maxlen=TICK_LOG_SIZE)
        # A file, because every question so far has been about a day that had
        # already scrolled out of the ring above.
        # when each command went out, and how long the pack took to show it
        self._command_sent: dict[str, tuple[int, object]] = {}
        self._command_ack: dict[str, float] = {}
        # short and stable for the lifetime of this coordinator
        self._run_id: str = f"{int(time.time()) % 100000:05d}"
        # the big consumers (1 November): out of the house's profile, and off
        # the packs when the owner says so
        self._big_loads: list[str] = list(data.get(CONF_BIG_LOADS) or [])
        self.feed_big_loads: bool = True
        # telling the owner when something is off (1 November)
        self._notify_on = bool(data.get(CONF_NOTIFY, DEFAULT_NOTIFY))
        self._notify_service = str(data.get(CONF_NOTIFY_SERVICE) or "").strip()
        #: what has been said, so each event is said once: {key: when}
        self._alerted: dict[str, str] = {}
        #: since when a pack, or the meter, has been gone (time.time())
        self._gone_since: dict[str, float] = {}
        self._alert_slot: str | None = None
        self.last_alert: dict | None = None
        self._trace: Trace | None = None
        if data.get(CONF_TRACE, DEFAULT_TRACE):
            self._trace = Trace(
                hass.config.path(TRACE_DIR),
                int(data.get(CONF_TRACE_DAYS, DEFAULT_TRACE_DAYS)),
            )
        # the last plan handed in from outside, and when
        self.external_setpoint: float | None = None
        self.external_setpoint_at = None
        self._external_issue_active = False
        self._hand_back_issues: dict[str, bool] = {}
        # Units whose last command the device never showed back, and for how
        # long. Purely derived from the readback we already take, because the
        # writes are fire-and-forget: `blocking=False` means a service call
        # that fails raises where nobody is listening.
        self.write_stalled: dict[str, float] = {}
        self._write_issue_active = False
        # when each pack last showed back something we sent it, and the
        # recent magnitudes that count as "something we sent"
        self._last_ack_at: dict[str, object] = {}
        self._command_recent: dict[str, deque] = {}
        self.fast_charge_holding: bool = False   # charged, now being kept full
        self.setpoint: float = 0.0          # + = total discharge, - = total charge (W)
        self.status: str = "idle"           # idle | charging | discharging | fast_charge | off | degraded
        self.soc_reserve: float = float(DEFAULT_SOC_RESERVE)
        self.buy_ceiling_min: float = float(DEFAULT_BUY_CEILING_MIN)
        #: Selling to the grid. Off unless asked for, and asked for on the
        #: device page rather than in a settings form, so it can be tried in
        #: shadow and switched off from a dashboard without a reload.
        self.trade_mode: str = TRADE_OFF
        self.sell_floor: float = float(DEFAULT_SELL_FLOOR)
        self.buy_ceiling_max: float = float(DEFAULT_BUY_CEILING_MAX)
        self.mode: str = DEFAULT_MODE
        self.active_policy: str = POLICY_DISABLED
        self.last_tick = None
        # what it read, what it regulated against, and what the other
        # controller was doing - the three numbers a shadow run is checked with
        self.last_grid_observed: float | None = None
        self.last_grid_used: float | None = None
        self.last_other_power: float | None = None
        # How much energy went into the packs, and how much of it was bought.
        # Measured - the packs' own charging power, integrated over the tick -
        # and never derived from what we commanded: a command is the plan, and
        # per gotcha 2 the packs answer 10-30 s later, so integrating our own
        # orders would put an authoritative-looking number on the dashboard
        # that is not what happened. Watt-hours internally; the sensors publish
        # kWh, and rounding to kWh every tick would lose most of the small ones.
        self.charged_wh: float = 0.0
        self.charged_grid_wh: float = 0.0
        #: the same two figures for the calendar month in progress, and the
        #: closing figures of the months before it. The running totals answer
        #: "what have these packs ever done"; these answer "what did they do in
        #: March", which is the question actually asked of a battery.
        #: One accumulation, read at three lengths. The keys are local
        #: calendar periods - see `_roll_periods` for why local - and each
        #: carries the periods that have already closed, so the packs can be
        #: looked back on without a per-site helper.
        self.periods: dict[str, dict] = {
            name: {
                "key": None,
                "charged_wh": 0.0,
                "grid_wh": 0.0,
                # what the panels made, as opposed to `charged_wh` - what
                # reached a pack. The gap between the two is the house, and
                # measuring it is the whole point of `solar_capture`.
                "produced_wh": 0.0,
                # the part of it that fell while a pack had room to take it -
                # the only production a capture share can honestly be taken
                # of. None means "not measured since this period began": a
                # period already in progress when this counter arrived would
                # otherwise close on a partial day and read as a bumper one.
                "produced_room_wh": None,
                **{field: 0.0 for field in MONEY_FIELDS},
                "history": {},
            }
            for name in PERIODS
        }
        #: the money figures since counting began, for a payback time; the
        #: periods above are the same accumulation read shorter
        self.money: dict[str, float] = {field: 0.0 for field in MONEY_FIELDS}
        #: the local day the money was first counted on
        self.money_since: str | None = None
        #: ticks since the production sensor last moved, and how many of them
        #: had room. The sensor steps every few minutes, so a step is shared
        #: out over the ticks it covers rather than credited to whichever tick
        #: happened to see it.
        self._solar_ticks = 0
        self._solar_room_ticks = 0
        #: last reading of the cumulative "produced today" sensor, so
        #: production is counted as a delta rather than a level
        self._solar_produced_seen: float | None = None
        #: when the counters were last advanced, so the elapsed time is
        #: measured rather than assumed - a tick can be late
        self._charged_at: float | None = None
        #: the same for the money, which has its own reasons to skip a tick
        self._money_at: float | None = None
        #: what selling would have sent out this tick, for the shadow count
        self._trade_sell_w: float = 0.0
        #: energy shadow has "sold" since the packs last bought. Shadow never
        #: empties a pack, so without this it would go on selling the same
        #: kilowatt hours all evening and flatter itself by the peak's length.
        self._shadow_sold_kwh: float = 0.0
        #: what the house draws when the sun is not covering it, in W, as a
        #: slow average - how much the packs will give up overnight, which is
        #: room the sun has to fill before it can refill anything sold
        self._house_draw_w: float | None = None
        #: today's flows through the packs, for the measured round trip
        self._rt_day: dict | None = None
        #: {"2026-11-01": {"charged_kwh", "delivered_kwh", "stored_kwh", "round_trip"}}
        self.round_trip_history: dict[str, dict] = {}
        #: meter plus packs this tick - the house less the sun - for the trace
        self._house_now_w: float | None = None
        #: this tick's buying verdict, for the trace (`_dynamic_verdict`)
        self._buy_verdict: dict | None = None
        self._last_buy_why: str | None = None
        #: why the purchase under way was started, for its later ticks
        self._buying_why: str | None = None
        #: the buy and sell slots of the last plan worked out, for the trace
        self._plan_slots: dict | None = None
        #: what was commanded into the packs today, for "buy at least" when
        #: no charging sensor measures it
        self._goal_day: dict = {}
        #: "dagdoel": kWh into the packs each day, in the day's cheapest slots
        self.day_goal_kwh: float = 0.0
        #: the slot being bought on for the day goal alone
        self._goal_only_slot: str | None = None
        #: the slot being bought on for "buy at least" alone, which stops at it
        self._floor_only_slot: str | None = None
        #: the same, learned per local hour of the day {0..23: W} - what the
        #: house draws at dinner time is not what it draws at noon
        self.draw_profile: dict[int, float] = {}
        #: the same for Saturdays and Sundays, which are other days (1 November)
        self.draw_profile_weekend: dict[int, float] = {}
        self._house_draw_at: float | None = None
        #: the standby load of the last night measured: {night, w, at,
        #: average_w}, or None before the first. Per night in the history.
        self.base_load: dict | None = None
        self.base_load_history: dict[str, int] = {}
        #: the night being measured, persisted so a restart at 03:00 does not
        #: cost the night
        self._night: dict | None = None
        self._base_load_at: float | None = None
        #: one pack at low load: the owner's switch, whether it is carrying
        #: alone right now, and which pack is
        self.single_pack: bool = False
        self._single_engaged: bool = True
        self._single_leader: str | None = None
        #: per night, what the packs delivered against what their charge fell
        self.pack_drain_history: dict[str, dict] = {}
        #: `trade_fill_ceiling`, kept for the length of one tick or one plan.
        #: It is asked five times a tick and costs as much as the rest of the
        #: tick together; nothing it reads moves inside one.
        self._fill_memo_on: bool = False
        self._fill_memo: tuple | None = None
        #: what the fill bought for the coming sale: {until, kwh, eur, sold}.
        #: A sale weighs these kWh against what they cost (`fill_lot`).
        self._fill_lot: dict = {}
        #: per slot, the charge the forecast expected for it EXPECTED_LEAD_HOURS
        #: before - kept to set beside what the packs then held
        self.expected_log: dict[str, float] = {}
        #: the Expected charge sensor's entity id, once it is added, so the
        #: card can open it as Home Assistant opens any entity
        self.expected_entity_id: str | None = None
        #: whether the packs are currently above the min-output floor. Starts
        #: idle, so a restart never opens with a command too small to hold.
        self._above_min_output: bool = False
        self.unit_status: dict[str, UnitStatus] = {
            u.name: UnitStatus() for u in self._units
        }
        # packs that hit their floor and have not climbed back far enough yet
        self.recovering: dict[str, bool] = {u.name: False for u in self._units}
        # the most each pack has been seen to offer, W (see `_unit_snapshot`)
        self._rated_w: dict[str, float] = {}
        #: what each price slot was decided to be *while it was the current
        #: one*, keyed by its start. The ranking looks forward, so an hour that
        #: has gone cannot be re-ranked honestly - but it did have a verdict at
        #: the time, and that is a fact worth keeping rather than recomputing.
        #: `{"role": "cheap"|"dear"|"normal", "bought": bool}`.
        self.price_history: dict[str, dict] = {}
        #: the slot we are part-way through buying in. Once a purchase has
        #: started the rest of that hour is bought too: the need shrinks as the
        #: packs fill, so without this the hour we picked can stop qualifying
        #: half-way through and the packs flap off mid-charge.
        self._buying_slot: str | None = None
        #: the slot in which a purchase reached its line. Not restarted there:
        #: a pack resting on the line reads either side of it, and each dip
        #: would otherwise be a fresh purchase at full power.
        self._topped_up_slot: str | None = None
        #: the same two latches for selling: the slot a sale started in, and
        #: the one in which it reached its line and is not restarted
        self._selling_slot: str | None = None
        self._sold_out_slot: str | None = None
        #: ticks still to wait at nought after a purchase or sale (SETTLE_TICKS)
        self._settle_ticks: int = 0
        #: this tick's selling, real and shadow, for the trace and the counters
        self.trade_selling: bool = False
        self.trade_would_sell: bool = False
        #: the numbers behind the last decision, None while not trading
        self.last_trade_verdict: dict | None = None
        # which leg each unit sits on (1-based), and how we came to believe it
        self.unit_phase: dict[str, int | None] = {u.name: None for u in self._units}
        self.phase_detection: str = PHASE_DETECT_UNKNOWN
        self.phase_detected_at: float | None = None
        self.phase_probe_detail: dict[str, dict] = {}
        # how often each unit has been asked, and when last - without this a
        # pack that never answers is re-probed every tick, forever
        self.phase_attempts: dict[str, int] = {u.name: 0 for u in self._units}
        self._phase_last_try: dict[str, float] = {}
        self._detecting: bool = False
        self._detect_task = None
        # a unit that dropped out may have come back on different wiring, so its
        # placement is retired the moment it goes offline
        self._was_online: dict[str, bool] = {u.name: False for u in self._units}
        self._unsub = None
        self._unsub_prices = None
        self._unsub_chase = None
        # what a supplier last told us, in the shape parse_forecast reads
        self._supplier_prices: dict = {}
        self.prices_fetched_at: float | None = None
        self.prices_error: str | None = None
        # entities subscribe to this to refresh
        self._listeners: list = []
        #: the AI assistant (6 December), set by the integration once it runs
        self.assistant = None
        #: who changed which setting (13 December) - see `changes.py`
        self.change_log = None
        #: slot key -> (house kWh, short kWh) from the last plan, for its context
        self._forecast_slots: dict = {}
        # survives restarts and option changes (both of which reload the entry)
        self._store: Store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")

    @property
    def unit_max(self) -> float:
        """The per-pack ceiling the fast-charge estimate assumes."""
        return self._unit_ceiling

    # -- advice from outside (3 December) -----------------------------------
    #
    # A local language model, run from Home Assistant, may turn five knobs on
    # a dear day: what a purchase must clear, what a sale must earn, how far
    # selling may go, the minimum kept for the peak, and the day goal. It does
    # so through `async_set_advice`, within `ADVICE_KNOBS`, until a time no
    # more than a day away. The owner's own values are left alone - the
    # advice lies over them - and while "AI-advies toepassen" is off it lies
    # over nothing: it is shown and traced, and that is all (shadow). Every
    # decision is still the algorithm's; only its inputs move.

    #: knob -> the attribute that holds the owner's own value
    _ADVICE_OWN = {
        "price_margin": "_own_price_margin",
        "trade_margin": "_own_trade_margin",
        "sell_floor": "_own_sell_floor",
        "minimum_charge": "_own_buy_ceiling_min",
        "day_goal": "_own_day_goal_kwh",
    }

    @staticmethod
    def _advice_until(advice: dict | None) -> datetime | None:
        try:
            until = datetime.fromisoformat(str((advice or {}).get("until")))
        except ValueError:
            return None
        return until if until.tzinfo is not None else None

    def _advice_current(self) -> dict | None:
        """The advice that holds right now, or None."""
        until = self._advice_until(self._advice)
        if until is None or dt_util.utcnow() >= until:
            return None
        return self._advice

    def _applies(self, advice: dict | None) -> bool:
        """Whether an advice is acted on: when "AI-advies toepassen" is on - or
        when the owner asked for it in the chat (11 December), which is the
        owner's own word, not a suggestion to try out in shadow first."""
        return bool(advice) and (self.ai_advice_live or advice.get("source") == "chat")

    def _advised(self, knob: str, own: float) -> float:
        """The owner's value, or the advice lying over it while it applies."""
        if not self._applies(self._advice):
            return own
        advice = self._advice_current()
        value = (advice or {}).get("values", {}).get(knob)
        return own if value is None else float(value)

    @property
    def _price_margin(self) -> float:
        return self._advised("price_margin", self._own_price_margin)

    @_price_margin.setter
    def _price_margin(self, value: float) -> None:
        self._own_price_margin = float(value)

    @property
    def _trade_margin(self) -> float:
        return self._advised("trade_margin", self._own_trade_margin)

    @_trade_margin.setter
    def _trade_margin(self, value: float) -> None:
        self._own_trade_margin = float(value)

    @property
    def sell_floor(self) -> float:
        return self._advised("sell_floor", self._own_sell_floor)

    @sell_floor.setter
    def sell_floor(self, value: float) -> None:
        self._own_sell_floor = float(value)

    @property
    def buy_ceiling_min(self) -> float:
        return self._advised("minimum_charge", self._own_buy_ceiling_min)

    @buy_ceiling_min.setter
    def buy_ceiling_min(self, value: float) -> None:
        self._own_buy_ceiling_min = float(value)

    @property
    def day_goal_kwh(self) -> float:
        return self._advised("day_goal", self._own_day_goal_kwh)

    @day_goal_kwh.setter
    def day_goal_kwh(self, value: float) -> None:
        self._own_day_goal_kwh = float(value)

    def own_value(self, knob: str) -> float:
        """What the owner set this knob to, whatever an advice says."""
        return float(getattr(self, self._ADVICE_OWN[knob]))

    def effective_value(self, knob: str) -> float:
        """What the algorithm works with now."""
        return self._advised(knob, self.own_value(knob))

    def _expire_advice(self) -> bool:
        """Let an advice go once its time is up. True when one went."""
        if self._advice is None or self._advice_current() is not None:
            return False
        _LOGGER.info("advice from %s expired", self._advice.get("source"))
        self._advice = None
        return True

    async def async_set_advice(
        self,
        values: dict,
        *,
        reason: str,
        until: datetime | None = None,
        source: str = "ai",
        context=None,
    ) -> dict:
        """Lay an advice over the owner's settings, within bounds, until it expires.

        Replaces any advice before it - the newest word is the advice. Unknown
        knobs and values outside `ADVICE_KNOBS` are refused, not clamped: a
        model that asks for a sell floor of 5 % has misunderstood something,
        and quietly making it 20 % would hide that.
        """
        clean: dict[str, float] = {}
        for knob, value in (values or {}).items():
            if value is None:
                continue
            if knob not in ADVICE_KNOBS:
                raise ValueError(f"unknown knob {knob!r}")
            low, high = ADVICE_KNOBS[knob]
            number = float(value)
            if not low <= number <= high:
                raise ValueError(f"{knob} {number} is outside {low}-{high}")
            clean[knob] = number
        if not clean:
            raise ValueError("an advice needs at least one knob")
        now = dt_util.utcnow()
        if until is None:
            until = dt_util.start_of_local_day(dt_util.as_local(now) + timedelta(days=1))
        if until.tzinfo is None:
            raise ValueError("until needs a time zone")
        if until <= now:
            raise ValueError("until is already past")
        until = min(until, now + timedelta(hours=ADVICE_MAX_HOURS))
        self._advice = {
            "values": clean,
            "until": until.isoformat(),
            "reason": str(reason or "")[:300],
            "source": str(source or "ai")[:40],
            "set_at": now.isoformat(),
        }
        _LOGGER.info(
            "advice from %s (%s) until %s: %s - %s",
            self._advice["source"],
            "live" if self._applies(self._advice) else "shadow",
            self._advice["until"],
            clean,
            self._advice["reason"],
        )
        await self._store.async_save(self._state_to_save())
        await self._log_advice(self._advice, context)
        self._notify()
        if self.enabled:
            await self._async_tick(dt_util.utcnow())
        return self.advice_report()

    async def async_clear_advice(self, context=None) -> None:
        """Drop the advice; the owner's own settings hold again."""
        had = self._advice_current() is not None
        self._advice = None
        await self._store.async_save(self._state_to_save())
        if had:
            await self._log_advice(None, context)
        self._notify()
        if self.enabled:
            await self._async_tick(dt_util.utcnow())

    async def _log_advice(self, advice: dict | None, context) -> None:
        """Into the change log - which must never stand in the advice's way."""
        if self.change_log is None:
            return
        try:
            await self.change_log.async_advice(
                advice, live=bool(advice) and self._applies(advice), context=context
            )
        except Exception:  # noqa: BLE001
            _LOGGER.debug("could not log the advice change", exc_info=True)

    async def async_set_ai_advice_live(self, on: bool) -> None:
        """Apply advice, or only show it (shadow)."""
        self.ai_advice_live = bool(on)
        await self._store.async_save(self._state_to_save())
        self._notify()
        if self.enabled:
            await self._async_tick(dt_util.utcnow())

    def advice_report(self) -> dict:
        """The advice as it stands, beside the owner's values and the bounds."""
        advice = self._advice_current()
        if advice is None:
            state = "none"
        else:
            state = "live" if self._applies(advice) else "shadow"
        return {
            "state": state,
            "apply": self.ai_advice_live,
            "values": dict(advice["values"]) if advice else {},
            "reason": advice.get("reason") if advice else None,
            "source": advice.get("source") if advice else None,
            "until": advice.get("until") if advice else None,
            "set_at": advice.get("set_at") if advice else None,
            "own": {knob: round(self.own_value(knob), 4) for knob in ADVICE_KNOBS},
            "effective": {knob: round(self.effective_value(knob), 4) for knob in ADVICE_KNOBS},
            "bounds": {knob: list(bounds) for knob, bounds in ADVICE_KNOBS.items()},
        }

    def advice_text(self) -> str | None:
        """One line for the trace: "live sell_floor=60 trade_margin=0.03"."""
        advice = self._advice_current()
        if advice is None:
            return None
        knobs = " ".join(f"{k}={v:g}" for k, v in advice["values"].items())
        how = "live" if self._applies(advice) else "shadow"
        if advice.get("source") == "chat":
            how += " chat"
        return f"{how} {knobs}"

    def ai_context(self) -> dict:
        """What a language model needs to give advice, worked out already.

        A small model is good at reading and poor at arithmetic, so it gets
        conclusions rather than raw rows: the hours ahead with their price,
        what the plan does in them, what the house is expected to use and what
        the packs cannot give; the cheap and dear stretches; whether buying to
        store pays at all; the knobs with their bounds, and the advice standing.

        6 December: the first real advice read 15.8 kWh short "before 13:00"
        as a reason to buy more, though those hours were normal, not dear -
        and buying at 0.39 to save 0.41 loses money through the round trip.
        So the shortfall now comes split by price role, and the economics of
        buying come as a sentence.
        """
        now = dt_util.utcnow()
        plan = self.plan()
        local_now = dt_util.as_local(now)
        per_slot = self._forecast_slots or {}
        hours: dict[str, dict] = {}
        for row in plan.get("hours") or []:
            if row.get("past"):
                continue
            start = dt_util.as_local(datetime.fromisoformat(row["start"]))
            if start - local_now > timedelta(hours=36):
                continue
            key = start.strftime("%Y-%m-%d %H:00")
            hour = hours.setdefault(key, {
                "day": "today" if start.date() == local_now.date() else "tomorrow",
                "hour": start.strftime("%H:00"),
                "prices": [], "roles": [],
                "buy": False, "sell": False, "hold": False,
                "house": 0.0, "short": 0.0, "known": False,
                "start": start.replace(minute=0, second=0, microsecond=0),
            })
            hour["prices"].append(float(row["price"]))
            hour["roles"].append(row.get("role") or "normal")
            for flag in ("buy", "sell", "hold"):
                hour[flag] = hour[flag] or bool(row.get(flag))
            draw, short = per_slot.get(_slot_key_of(row["start"]), (None, None))
            if draw is not None:
                hour["house"] += draw
                hour["short"] += short
                hour["known"] = True
        rows = []
        for hour in hours.values():
            prices = hour.pop("prices")
            roles = hour.pop("roles")
            known = hour.pop("known")
            hour["price"] = round(sum(prices) / len(prices), 3)
            hour["role"] = max(set(roles), key=roles.count)
            # what the house is expected to use, and what of it the packs
            # cannot give (the grid then supplies it at this hour's price)
            hour["house_kwh"] = round(hour.pop("house"), 2) if known else None
            hour["short_kwh"] = round(hour.pop("short"), 2) if known else None
            hour.pop("house", None)
            hour.pop("short", None)
            rows.append(hour)
        rows.sort(key=lambda h: h["start"])
        forecast = plan.get("forecast") or {}
        current = self.current_price() or {}
        by_role: dict[str, float] = {"dear": 0.0, "normal": 0.0, "cheap": 0.0}
        for hour in rows:
            by_role[hour["role"]] = by_role.get(hour["role"], 0.0) + (hour["short_kwh"] or 0.0)
        context = {
            "now": local_now.strftime("%Y-%m-%d %H:%M"),
            "price_now": current.get("price"),
            "price_role_now": current.get("role"),
            "soc_pct": self.actual_soc(),
            # the owner's SoC reserve: never discharged below, in the peak too
            "soc_reserve_pct": self.soc_reserve,
            "capacity_kwh": self.usable_capacity_kwh(),
            "mode": self.mode,
            "trade_mode": self.trade_mode,
            "dry_run": self.dry_run,
            "solar_remaining_kwh": self.solar_remaining(),
            "empty_at": (
                dt_util.as_local(datetime.fromisoformat(forecast["empty_at"])).strftime("%H:%M")
                if forecast.get("empty_at") else None
            ),
            "short_kwh": forecast.get("short_kwh"),
            "short_kwh_by_role": {role: round(kwh, 2) for role, kwh in by_role.items()},
            # what the packs will do, hour by hour, in words
            "plan_in_words": self.plan_words().get("text"),
            "windows": _price_windows(rows),
            "buying": self._buying_conclusion(rows),
            "house": self._house_summary(),
            "day_goal_done_kwh": round(self.goal_done_kwh(), 2),
            "hours": [
                {k: v for k, v in hour.items() if k != "start"} for hour in rows
            ],
            "knobs": self.advice_report(),
            # who changed which setting lately - the owner, an automation, the AI
            "recent_changes": self.change_log.in_words() if self.change_log else [],
        }
        return context

    def plan_words(self) -> dict:
        """What the packs will do, hour by hour, in words (11 December).

        "kon hij nou ook zeggen wanneer hij wel en niet ontlaad". The plan
        knows: an hour it buys in, it charges from the grid; an hour it sells
        in, it sells; an hour held for the peak, it stands still and the grid
        supplies the house; an hour the forecast runs the packs dry, the grid
        does too; every other hour, the packs supply the house. Grouped into
        stretches, for a sensor, the AI card and the assistant.
        """
        # the sensor asks twice per update (state, attributes): once is enough
        stamp = int(dt_util.utcnow().timestamp() // 10)
        memo = getattr(self, "_plan_words_memo", None)
        if memo and memo[0] == stamp:
            return memo[1]
        result = self._plan_words()
        self._plan_words_memo = (stamp, result)
        return result

    def _plan_words(self) -> dict:
        now = dt_util.utcnow()
        plan = self.plan()
        per_slot = self._forecast_slots or {}
        local_now = dt_util.as_local(now)
        peak = ((plan.get("forecast") or {}).get("peak") or {}).get("start")
        peak_at = dt_util.as_local(datetime.fromisoformat(peak)).strftime("%H:%M") if peak else None
        hours: dict[datetime, dict] = {}
        for row in plan.get("hours") or []:
            if row.get("past"):
                continue
            start = dt_util.as_local(datetime.fromisoformat(row["start"]))
            if start - local_now >= timedelta(hours=24):
                continue
            key = start.replace(minute=0, second=0, microsecond=0)
            hour = hours.setdefault(key, {"buy": False, "sell": False, "hold": False,
                                          "short": 0.0, "known": False, "prices": []})
            for flag in ("buy", "sell", "hold"):
                hour[flag] = hour[flag] or bool(row.get(flag))
            hour["prices"].append(float(row["price"]))
            draw, short = per_slot.get(_slot_key_of(row["start"]), (None, None))
            if draw is not None:
                hour["short"] += short
                hour["known"] = True

        # 12 December: with the SoC reserve at about 60 % the packs stood
        # still through the evening peak at 24 %, and the plan said "accu
        # leeg" - true for the plan, but it hid the setting that did it
        reserve = self._binding_reserve()
        empty = (
            f"accu op de SoC-reserve van {reserve:.0f} %: het net levert het huis"
            if reserve is not None else "accu leeg: het net levert het huis"
        )

        def what(hour: dict) -> str:
            if hour["buy"]:
                return "laadt van het net"
            if hour["sell"]:
                return "verkoopt aan het net"
            if hour["hold"]:
                return (f"houdt vast voor de piek van {peak_at}" if peak_at
                        else "houdt vast voor de piek") + " (het net levert het huis)"
            if hour["known"] and hour["short"] > 0.05:
                return empty
            return "levert aan het huis"

        blocks: list[dict] = []
        for key in sorted(hours):
            hour = hours[key]
            doing = what(hour)
            end = key + timedelta(hours=1)
            if blocks and blocks[-1]["what"] == doing and blocks[-1]["_end"] == key:
                blocks[-1]["_end"] = end
                blocks[-1]["_prices"].extend(hour["prices"])
                continue
            blocks.append({"what": doing, "_start": key, "_end": end, "_prices": list(hour["prices"])})
        out = []
        for block in blocks:
            day = "today" if block["_start"].date() == local_now.date() else "tomorrow"
            out.append({
                "day": day,
                "from": block["_start"].strftime("%H:%M"),
                "to": block["_end"].strftime("%H:%M"),
                "what": block["what"],
                "price": round(sum(block["_prices"]) / len(block["_prices"]), 3),
            })
        text = "; ".join(
            f"{'morgen ' if b['day'] == 'tomorrow' else ''}{b['from']}-{b['to']} {b['what']}"
            for b in out
        )
        return {"now": out[0]["what"] if out else None, "blocks": out, "text": text}

    def _buying_conclusion(self, rows: list[dict]) -> dict:
        """Does buying more to store pay in the hours ahead? Worked out, in words.

        A kWh bought comes back as `round_trip` of a kWh and wears the packs
        on the way, so it is worth something only in an hour that costs at
        least price / round trip + wear - and only where the packs would
        otherwise fall short: an hour they already cover gains nothing from
        more in them.

        6 December, 21:20: "een tekort van 15.62 kWh in normale uren", and the
        day goal up - which passed, because the evening peak was dear enough.
        But the packs covered the peak; the shortfall was all in hours at
        0.41, and a kWh bought at 0.39 costs 0.53 by the time it comes back
        out. So the verdict is taken over the hours that are short, not the
        dearest hour there is.
        """
        round_trip = self.round_trip()
        wear = self.battery_wear() or 0.0
        out: dict[str, Any] = {
            "round_trip": round(round_trip, 3),
            "wear_eur_kwh": round(wear, 4),
            "pays": None,
            "says": "Te weinig prijzen bekend om te zeggen of inkopen loont.",
        }
        if not rows or round_trip <= 0:
            return out
        cheapest = min(rows, key=lambda h: h["price"])
        later = [h for h in rows if h["start"] > cheapest["start"]]
        if not later:
            return out
        dearest = max(later, key=lambda h: h["price"])
        break_even = cheapest["price"] / round_trip + wear
        short = [h for h in later if (h.get("short_kwh") or 0.0) > 0.05]
        worth = [h for h in short if h["price"] >= break_even]
        known = any(h.get("short_kwh") is not None for h in later)
        head = (
            f"Inkopen in het goedkoopste uur ({_day_nl(cheapest['day'])} {cheapest['hour']}, "
            f"EUR {cheapest['price']:.2f}) loont alleen voor uren die minstens EUR "
            f"{break_even:.2f} kosten: van elke kWh komt maar {round_trip * 100:.0f} % terug "
            f"en de accu slijt. "
        )
        if not known:
            # no forecast of the packs: the prices alone, as before
            pays = dearest["price"] >= break_even
            tail = (
                f"Het duurste uur daarna kost EUR {dearest['price']:.2f} "
                f"({_day_nl(dearest['day'])} {dearest['hour']}), dus extra inkopen "
                + ("kan lonen." if pays else "loont NIET.")
            )
        elif worth:
            pays = True
            kwh = sum(h["short_kwh"] for h in worth)
            tail = (
                f"In {len(worth)} uur dat duurder is dan dat schiet de accu {kwh:.1f} kWh "
                f"tekort (vanaf {_day_nl(worth[0]['day'])} {worth[0]['hour']}), dus extra "
                f"inkopen om dat te dekken loont."
            )
        elif short:
            pays = False
            top = max(h["price"] for h in short)
            # 12 December: "de dure uren haalt hij al" was said with 8.3 kWh
            # short in the dear evening hours - it meant hours dear enough to
            # pay, and the model read it as "no shortfall in the peak", eight
            # hours running. Name a shortfall in the peak for what it is, and
            # say why buying for it still does not pay.
            dear = [h for h in short if h.get("role") == "dear"]
            if dear:
                kwh = sum(h["short_kwh"] for h in dear)
                tail = (
                    f"De accu schiet wel {kwh:.1f} kWh tekort in de dure uren (vanaf "
                    f"{_day_nl(dear[0]['day'])} {dear[0]['hour']}), maar geen enkel uur "
                    f"waarin hij tekortschiet kost meer dan EUR {top:.2f}: het net levert "
                    f"die uren goedkoper dan stroom die je nu inkoopt en opslaat. Extra "
                    f"inkopen loont dus NIET."
                )
            else:
                tail = (
                    f"De accu schiet alleen tekort in uren die minder kosten (hoogstens EUR "
                    f"{top:.2f}); in de dure uren schiet hij niet tekort. Extra inkopen "
                    f"loont dus NIET."
                )
        else:
            pays = False
            tail = "De accu schiet nergens tekort, dus extra inkopen loont NIET."
        out.update({
            "cheapest": {"day": cheapest["day"], "hour": cheapest["hour"], "price": cheapest["price"]},
            "break_even_eur_kwh": round(break_even, 3),
            "dearest_after": {"day": dearest["day"], "hour": dearest["hour"], "price": dearest["price"]},
            "short_worth_buying_kwh": round(sum(h["short_kwh"] for h in worth), 2) if known else None,
            "pays": pays,
            "says": head + tail,
        })
        return out

    def _house_summary(self) -> dict:
        """What the house was learned to draw: standby, and per hour of the day."""
        def profile(source: dict) -> list | None:
            if not source:
                return None
            return [round(source[h]) if h in source else None for h in range(24)]

        return {
            "standby_w": (self.base_load or {}).get("w"),
            "weekday_w_by_hour": profile(self.draw_profile),
            "weekend_w_by_hour": profile(self.draw_profile_weekend),
        }

    @property
    def units(self) -> list[UnitConfig]:
        """The configured units, in wizard order (the per-unit entities' order)."""
        return list(self._units)

    # -- lifecycle -----------------------------------------------------------
    async def async_start(self) -> None:
        await self._async_restore()
        if self.dry_run:
            _LOGGER.warning(
                "Battery Management started in DRY RUN: deciding, not commanding"
            )
        # Idempotent, because two timers on one coordinator means two ticks
        # racing to command the same packs - and the loser's commands are the
        # ones the packs keep, per gotcha 1. Nothing calls this twice today;
        # the first real trace showed an unexplained extra tick 3 s out of
        # cadence, and this is the cheapest of the ways that could happen.
        if self._unsub is not None:
            self._unsub()
        self._unsub = async_track_time_interval(
            self.hass, self._async_tick, self._interval_timedelta()
        )
        if self._price_source in FETCHERS:
            await self.async_refresh_prices()
            self._unsub_prices = async_track_time_interval(
                self.hass,
                self.async_refresh_prices,
                timedelta(minutes=PRICE_REFRESH_MINUTES),
            )
            self._unsub_chase = async_track_time_interval(
                self.hass,
                self.async_chase_tomorrow,
                timedelta(minutes=PRICE_CHASE_MINUTES),
            )

    # -- persisted state -----------------------------------------------------
    def _state_to_save(self) -> dict:
        return {
            "enabled": self.enabled,
            "setpoint": self.setpoint,
            "soc_reserve": self.soc_reserve,
            # the owner's own values - an advice lying over them is saved apart
            "buy_ceiling_min": self._own_buy_ceiling_min,
            "buy_ceiling_max": self.buy_ceiling_max,
            "trade_mode": self.trade_mode,
            "sell_floor": self._own_sell_floor,
            "dry_run": self.dry_run,
            "mode": self.mode,
            "recovering": dict(self.recovering),
            "rated_w": dict(self._rated_w),
            # without this every restart re-arms three more probes, and
            # with re-measure-on-restart that is guaranteed to happen
            "phase_attempts": dict(self.phase_attempts),
            "unit_phase": dict(self.unit_phase),
            "phase_detected_at": self.phase_detected_at,
            # cumulative totals, so unlike the setpoint they are restored
            # whatever their age - an old figure is the whole point of a total
            "charged_wh": self.charged_wh,
            "charged_grid_wh": self.charged_grid_wh,
            # the periods in progress and the ones that closed. Without the
            # keys a restart would look like a fresh period and quietly zero it.
            "periods": {
                name: {
                    "key": state["key"],
                    "charged_wh": state["charged_wh"],
                    "produced_wh": state["produced_wh"],
                    "produced_room_wh": state["produced_room_wh"],
                    "grid_wh": state["grid_wh"],
                    **{field: state[field] for field in MONEY_FIELDS},
                    "history": dict(state["history"]),
                }
                for name, state in self.periods.items()
            },
            "money": dict(self.money),
            "money_since": self.money_since,
            # a record of hours that have gone, so a restart at noon does not
            # grey out the morning the chart is being consulted about
            "price_history": dict(self.price_history),
            "base_load": self.base_load,
            "base_load_history": dict(self.base_load_history),
            "night": self._night,
            "single_pack": self.single_pack,
            "pack_drain_history": dict(self.pack_drain_history),
            "draw_profile": {str(h): round(w, 1) for h, w in self.draw_profile.items()},
            "feed_big_loads": self.feed_big_loads,
            "draw_profile_weekend": {
                str(h): round(w, 1) for h, w in self.draw_profile_weekend.items()
            },
            "rt_day": self._rt_day,
            "round_trip_history": dict(self.round_trip_history),
            "goal_day": dict(self._goal_day),
            "day_goal_kwh": self._own_day_goal_kwh,
            "fill_lot": dict(self._fill_lot),
            "advice": dict(self._advice) if self._advice else None,
            "ai_advice_live": self.ai_advice_live,
            "expected_log": dict(self.expected_log),
            "saved_at": time.time(),
        }

    @callback
    def _save_state(self) -> None:
        """Debounced: the setpoint moves every tick, disk should not."""
        self._store.async_delay_save(self._state_to_save, SAVE_DELAY)

    async def _async_restore(self) -> None:
        """Pick up where we left off after a restart or an options reload.

        Deliberately does NOT restore `fast_charge`: that is a manual emergency
        action, and silently resuming a full-power grid charge after an outage
        could be an expensive surprise. The on/off state is restored, because
        the alternative - a site that quietly stops coordinating until someone
        notices - is worse, and because a crashed HA leaves the packs holding
        their last command (there is no watchdog), so taking control back is
        the safer outcome.
        """
        try:
            stored = await self._store.async_load()
        except Exception:  # noqa: BLE001  -- never block setup on the store
            _LOGGER.exception("Could not read stored coordinator state")
            return
        if stored and stored.get("dry_run") is not None:
            self.dry_run = bool(stored["dry_run"])
        if stored and stored.get("mode") in self.available_modes:
            self.mode = stored["mode"]
        for key in ("buy_ceiling_min", "buy_ceiling_max", "sell_floor"):
            if stored and stored.get(key) is not None:
                setattr(self, key, float(stored[key]))
        # restored like the other sliders, whether or not the coordinator was
        # switched on: it is a choice the owner made, not runtime state
        if stored and stored.get("trade_mode") in TRADE_MODES:
            self.trade_mode = stored["trade_mode"]
        for name, count in (stored or {}).get("phase_attempts", {}).items():
            if name in self.phase_attempts:
                self.phase_attempts[name] = int(count)
        for name, value in (stored or {}).get("rated_w", {}).items():
            try:
                self._rated_w[name] = float(value)
            except (TypeError, ValueError):
                pass
        for name, value in (stored or {}).get("recovering", {}).items():
            # a restart at 6 % would otherwise resume dumping immediately,
            # which is the whole thing this exists to prevent
            if name in self.recovering:
                self.recovering[name] = bool(value)
        self._restore_phases(stored)
        for key, entry in (stored or {}).get("price_history", {}).items():
            # what was decided is decided: restored whatever its age and
            # whether or not the coordinator was switched on. Pruned on the
            # first tick, so a long outage cannot leave a stale week behind.
            if isinstance(entry, dict):
                self.price_history[key] = {
                    "buy": bool(entry.get("buy")),
                    "bought": bool(entry.get("bought")),
                    # sold to the grid in this slot - or would have, in shadow
                    "sold": bool(entry.get("sold")),
                }
        for key in ("charged_wh", "charged_grid_wh"):
            # a meter reading, not runtime state: restored regardless of age
            # and regardless of whether the coordinator was even switched on.
            # A total that resets on restart is not a total.
            if stored and stored.get(key) is not None:
                setattr(self, key, float(stored[key]))
        self._restore_periods(stored)
        self._restore_base_load(stored)
        for field, value in ((stored or {}).get("money") or {}).items():
            if field in self.money and value is not None:
                self.money[field] = float(value)
        if stored and stored.get("money_since"):
            self.money_since = str(stored["money_since"])
        if stored and stored.get("soc_reserve") is not None:
            # a user setting, not runtime state: restore it even when the
            # coordinator was switched off, and regardless of age
            self.soc_reserve = float(stored["soc_reserve"])
        if not stored or not stored.get("enabled"):
            return

        self.enabled = True
        age = time.time() - float(stored.get("saved_at") or 0)
        if 0 <= age <= MAX_SETPOINT_AGE:
            self.setpoint = float(stored.get("setpoint") or 0.0)
            _LOGGER.debug(
                "restored: enabled, setpoint %.0f W (%.0f s old)", self.setpoint, age
            )
        else:
            self.setpoint = 0.0
            _LOGGER.debug(
                "restored: enabled, setpoint reset to 0 (stored value %.0f s old)", age
            )

        self.status = "idle"
        await self._take_control()
        self._notify()

    def _restore_phases(self, stored: dict | None) -> None:
        """Bring back which pack sits on which leg, unless we were told not to.

        The owner asked for a fresh probe after every restart, and that is the
        default: an integration that has been down cannot vouch for what an
        electrician did while it was. Turning it off keeps the stored placement,
        which is what a stable site wants once the wiring is known - a probe
        parks the packs for a minute every time Home Assistant is restarted, and
        during development that is every few minutes.
        """
        self._apply_manual_phases()
        if self._phase_redetect and self._phase_detect:
            self._refresh_phase_detection_state()
            return
        for name, phase in (stored or {}).get("unit_phase", {}).items():
            # only a measured leg is restored, and a probe finds one leg
            if (
                name in self.unit_phase
                and isinstance(phase, int)
                and phase
                and self._phase_manual.get(name) is None
            ):
                self.unit_phase[name] = phase
        self.phase_detected_at = (stored or {}).get("phase_detected_at")
        self._refresh_phase_detection_state()

    async def async_stop(self, revert: bool = True) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None
        if self._unsub_prices:
            self._unsub_prices()
            self._unsub_prices = None
        if self._unsub_chase:
            self._unsub_chase()
            self._unsub_chase = None
        # A probe left running would command a pack *after* the safe revert had
        # already let go of it, and per gotcha 1 that pack then holds power
        # indefinitely. Cancel first, revert second.
        if self._detect_task is not None:
            self._detect_task.cancel()
            self._detect_task = None
            self._detecting = False
        # Written out, not left to the debounce. The tick saves with a 30 s
        # delay so the disk is not driven by a 15 s loop, which means a reload
        # can throw away everything since the last save - and the setpoint is
        # the integrator state, so losing it restarts the loop from 0 and
        # slams the packs shut mid-charge. Seen in the first real trace: a
        # reload mid-afternoon put the setpoint back to 0 from -430 W.
        #
        # Before the revert, so the state recorded is the one that was running.
        try:
            await self._store.async_save(self._state_to_save())
        except Exception as err:  # noqa: BLE001 - never block a safe shutdown
            _LOGGER.warning("could not save state while stopping: %s", err)
        if revert:
            await self._revert_all_to_self()
        # the last minute of a run is the interesting one when something went
        # wrong on the way down, and it is exactly what sits unflushed
        if self._trace is not None:
            await self.hass.async_add_executor_job(self._trace.flush)

    def _interval_timedelta(self):
        return timedelta(seconds=max(5, self._interval))

    @callback
    def async_add_listener(self, cb) -> None:
        self._listeners.append(cb)

    @callback
    def _notify(self) -> None:
        for cb in self._listeners:
            cb()

    # -- switch handlers -----------------------------------------------------
    async def async_set_enabled(self, value: bool) -> None:
        self.enabled = value
        if value:
            self.setpoint = 0.0
            await self._take_control()
        else:
            self.fast_charge = False
            self.setpoint = 0.0
            await self._revert_all_to_self()
        self.status = "off" if not value else "idle"
        # a deliberate flip is written straight through, not debounced, so a
        # restart seconds later still honours it
        await self._store.async_save(self._state_to_save())
        self._notify()
        # kick an immediate tick when turning on
        if value:
            await self._async_tick(dt_util.utcnow())

    async def async_set_setpoint(self, value: float) -> None:
        """Force the integrator state (the `set_setpoint` service).

        No clamping here: the next tick bounds it by what the packs can actually
        deliver, exactly as it bounds its own integration.
        """
        self.setpoint = float(value)
        # also the intake for MODE_EXTERNAL: remember who said what, and when
        self.external_setpoint = float(value)
        self.external_setpoint_at = dt_util.utcnow()
        await self._store.async_save(self._state_to_save())
        self._notify()
        if self.enabled or self.fast_charge:
            await self._async_tick(dt_util.utcnow())

    async def async_set_fast_charge(self, value: bool) -> None:
        self.fast_charge = value
        self.fast_charge_holding = False
        if value:
            await self._take_control()
            await self._async_tick(dt_util.utcnow())
        else:
            self.setpoint = 0.0
            if not self.enabled:
                await self._revert_all_to_self()
        self._notify()

    # -- helpers -------------------------------------------------------------
    def _read_float(self, entity_id: str | None, default: float | None = None):
        if not entity_id:
            return default
        st = self.hass.states.get(entity_id)
        if st is None or st.state in UNAVAILABLE_STATES:
            return default
        try:
            return float(st.state)
        except (ValueError, TypeError):
            return default

    def _unit_snapshot(self, cfg: UnitConfig) -> UnitState:
        soc = self._read_float(cfg.soc_sensor)
        online = soc is not None
        clim = self._read_float(cfg.charge_limit, FALLBACK_CHARGE_LIMIT)
        dlim = self._read_float(cfg.discharge_limit, FALLBACK_DISCHARGE_LIMIT)
        # per-unit hard ceiling: min(entity max attribute, configured ceiling)
        umax = self._unit_ceiling
        st = self.hass.states.get(cfg.target_number)
        if st is not None and (attr_max := st.attributes.get("max")) is not None:
            try:
                umax = min(float(attr_max), self._unit_ceiling)
            except (ValueError, TypeError):
                pass
        # The maximum a pack offers is for the way it is going, and it tapers
        # near full: on 26 November, at 98-99 % and set to charge, 2.5-3.2 kW;
        # set to discharge, 3.5. Multiplied by the time to full that made the
        # packs 20-23 kWh one tick and 28 the next. The plan kept the whole
        # morning for a peak it thought too big for them, while the house
        # bought at EUR 0.53, and at 10:15 it flipped between selling and
        # keeping every 15 seconds. The control still takes what the pack
        # offers now; its size and the plan's power take the most it has
        # been seen to offer.
        rated = max(self._rated_w.get(cfg.name, 0.0), umax)
        self._rated_w[cfg.name] = rated
        return UnitState(
            cfg, online, soc or 0.0, clim, dlim, umax, min(rated, self._unit_ceiling)
        )

    async def _svc_select(self, entity_id: str, option: str) -> None:
        if self.dry_run:
            self.suppressed_commands += 1
            return
        await self.hass.services.async_call(
            "select", "select_option",
            {"entity_id": entity_id, "option": option}, blocking=False,
        )

    async def _svc_number(self, entity_id: str, value: float) -> None:
        if self.dry_run:
            self.suppressed_commands += 1
            return
        await self.hass.services.async_call(
            "number", "set_value",
            {"entity_id": entity_id, "value": int(round(value))}, blocking=False,
        )

    def _discharge_floor(self, unit: UnitState) -> float:
        """How empty this unit may get: its own limit, raised by the reserve.

        Expressing the reserve this way rather than as a separate clamp means
        the SoC weighting tapers towards it - a pack near the reserve is already
        taking a smaller share - instead of running full tilt and then stopping
        dead the moment it crosses the line.
        """
        return max(unit.discharge_limit, self.soc_reserve)

    def _update_recovery(self, online: dict) -> None:
        """Latch a pack that has been emptied until it has charged back up.

        The floor is one threshold, so without this it is both where
        discharging stops and where it starts again: the sun lifts a pack off
        5 % and it is discharged straight back to 5 %. Observed at the primary
        site, and the bottom of the pack is the worst place to cycle.

        Deliberately a latch rather than a raised floor. A pack coming down
        from full still discharges all the way to its own limit - raising the
        floor to 10 % would just cost those points. Only the way back *out*
        waits.
        """
        if self._discharge_recovery <= 0:
            for name in self.recovering:
                self.recovering[name] = False
            return
        for name, unit in online.items():
            floor = self._discharge_floor(unit)
            if unit.soc <= floor:
                if not self.recovering[name]:
                    _LOGGER.debug(
                        "%s reached its floor (%.0f %%); holding until %.0f %%",
                        name,
                        floor,
                        floor + self._discharge_recovery,
                    )
                self.recovering[name] = True
            elif unit.soc >= floor + self._discharge_recovery:
                if self.recovering[name]:
                    _LOGGER.debug("%s has recovered to %.0f %%", name, unit.soc)
                self.recovering[name] = False

    def _may_discharge(self, name: str, unit: UnitState) -> bool:
        """Is this pack allowed out, given its floor and its recovery?"""
        return unit.soc > self._discharge_floor(unit) and not self.recovering[name]

    def _release_level(self, unit: UnitState) -> float:
        """The SoC a pack held after emptying discharges again from."""
        return self._discharge_floor(unit) + max(self._discharge_recovery, 0.0)

    def _binding_reserve(self) -> float | None:
        """The SoC reserve, when it is what stops a pack - not its own limit.

        Said by name wherever the packs stand still for it (13 December):
        "reserve bereikt" alone did not say that the reserve stood at 60 %,
        nor that it holds the charge back in the peak as well.
        """
        if self.soc_reserve <= 0:
            return None
        limits = [
            unit.discharge_limit
            for unit in (self._unit_snapshot(cfg) for cfg in self._units)
            if unit.online
        ]
        if limits and self.soc_reserve > min(limits):
            return self.soc_reserve
        return None

    def _gain(self, error: float) -> float:
        """How hard to act on this error - which depends on which way it points.

        Going further out and coming back are not the same risk. Winding the
        command up too eagerly is what oscillates (gotcha 3), because every
        step is a bet on a pack that answers 10-30 s later. Winding it *down*
        cannot run away: the far end of "less" is a pack sitting at 0 W.

        And it is worth doing quickly, because export has exactly one cause -
        a pack still discharging into a load that has already gone away. On the
        primary site's own hour, one pack, coming back at 0.5 instead of 0.25
        cut export from 296 to 227 Wh; the theoretical floor for any loop that
        cannot see the future is 210 Wh.
        """
        if (self.setpoint > 0 and error < 0) or (self.setpoint < 0 and error > 0):
            return self._kp_return
        return self._kp

    def _classify(
        self, error: float, sp: float, online: dict, maxdis: float, maxchg: float
    ) -> str:
        """Which rule is limiting us this tick, for the active-policy sensor."""
        # With nothing reachable both capacities are 0, so every test below
        # answers "full" or "empty" - which reads as a statement about the
        # packs when it is really one about the connection. The trace caught
        # this saying `packs_full` while both units were offline. This sensor
        # exists to make a flat graph legible, so it has to be honest in
        # precisely the case you most want to look at.
        if not online:
            return POLICY_NO_UNITS
        wants_discharge = error >= self._deadband
        wants_charge = error <= -self._deadband

        if self.mode == MODE_PAUSE:
            return POLICY_MODE_PAUSE
        # the mode is the user's own choice, so name it before a capacity limit
        if wants_discharge and self.mode == MODE_CHARGE_ONLY:
            return POLICY_MODE_CHARGE_ONLY
        if wants_charge and self.mode == MODE_DISCHARGE_ONLY:
            return POLICY_MODE_DISCHARGE_ONLY
        if wants_discharge and maxdis <= 0:
            # three different silences, and they deserve different answers:
            # holding some back, waiting to recover, or genuinely empty
            if any(
                self.recovering[n] and s.soc > self._discharge_floor(s)
                for n, s in online.items()
            ):
                return POLICY_RECOVERING
            # would the packs have had anything to give without the reserve?
            free = any(s.soc > s.discharge_limit for s in online.values())
            return POLICY_SOC_RESERVE if free else POLICY_PACKS_EMPTY
        if wants_charge and maxchg <= 0:
            return POLICY_PACKS_FULL
        if not wants_discharge and not wants_charge and sp == 0:
            return POLICY_DEADBAND
        return POLICY_GRID_ZERO

    # -- dynamic tariff ------------------------------------------------------
    @property
    def available_modes(self) -> list[str]:
        """Dynamic is only offered once prices can actually be had."""
        return [*MODES, MODE_DYNAMIC] if self.prices_configured else list(MODES)

    @property
    def price_source(self) -> str:
        return self._price_source

    @property
    def prices_configured(self) -> bool:
        """Is there anywhere for prices to come from at all?"""
        if self._price_source in FETCHERS:
            return True
        return self._price_source == SOURCE_ENTITY and bool(self._price_sensor)

    def _session(self):
        """Home Assistant's shared HTTP session. A seam, like `_sleep`: the
        tests hand in their own rather than standing up a real hass."""
        return async_get_clientsession(self.hass)

    async def async_refresh_prices(self, _now=None) -> None:
        """Ask the supplier what today and tomorrow cost.

        Failure is not an error state to recover from: an unreachable supplier
        means no forecast, which disables cheap-hour charging and leaves
        grid-zero regulating exactly as it does without a dynamic contract.
        The previous answer is kept - prices do not change retroactively, and
        its slots expire on their own because the ranking window starts at now.
        """
        fetcher = FETCHERS.get(self._price_source)
        if fetcher is None:
            return
        build, parse = fetcher
        payloads: list = []
        failure: str | None = None
        # one call per day, and a day that fails fails alone. Tomorrow simply
        # does not exist until the afternoon, so a refresh that gets today and
        # nothing else is the ordinary morning case rather than a fault.
        for url, body in build(dt_util.now().date()):
            try:
                session = self._session()
                async with session.post(
                    url, json=body, timeout=PRICE_TIMEOUT
                ) as response:
                    response.raise_for_status()
                    payloads.append(await response.json())
            except Exception as err:  # noqa: BLE001 - a supplier is not our problem
                failure = failure or f"{type(err).__name__}: {err}"
                _LOGGER.debug(
                    "one price request to %s failed: %s", self._price_source, err
                )

        parsed = parse(payloads)
        if not parsed:
            # reached them and understood nothing: say so rather than keeping
            # yesterday's answer around looking healthy. A transport failure is
            # reported as itself - "no prices in the response" would be a lie
            # about a supplier we never got an answer from at all.
            self.prices_error = failure or "no prices in the response"
            _LOGGER.warning(
                "Could not fetch usable prices from %s: %s",
                self._price_source,
                self.prices_error,
            )
        else:
            # over what was known, not instead of it: an answer can hold one
            # day without the other (see `merge_answers`)
            self._supplier_prices = merge_answers(
                self._supplier_prices,
                parsed,
                dt_util.start_of_local_day(dt_util.as_local(dt_util.utcnow())),
            )
            self.prices_fetched_at = time.time()
            self.prices_error = None
            _LOGGER.debug(
                "fetched %d price slots from %s",
                len(parsed.get("prices", [])),
                self._price_source,
            )
        self._notify()

    def tomorrow_published(self) -> bool:
        """Does the forecast reach into tomorrow yet?"""
        tomorrow = dt_util.as_local(dt_util.utcnow()).date() + timedelta(days=1)
        return any(
            dt_util.as_local(slot.start).date() >= tomorrow
            for slot in (self._price_forecast() or [])
        )

    async def async_chase_tomorrow(self, _now=None) -> None:
        """From the publishing hour on, ask until tomorrow's prices are in.

        Reported on 13 November: the supplier has them around 13:00 and Home
        Assistant "meestal pas na 13:30 of later" - the hourly refresh, whose
        minute is whenever the integration happened to start. Until they
        arrive the plan stands on what is left of today. Nothing is asked
        before the hour, nor once tomorrow is there.
        """
        if self._price_source not in FETCHERS:
            return
        if dt_util.as_local(dt_util.utcnow()).hour < PRICE_PUBLISH_HOUR:
            return
        if self.tomorrow_published():
            return
        await self.async_refresh_prices()

    def _price_attributes(self) -> dict | None:
        """Whatever currently passes for a published price list."""
        if self._price_source in FETCHERS:
            if not self._supplier_prices or self.prices_fetched_at is None:
                return None
            if time.time() - self.prices_fetched_at > MAX_PRICE_AGE:
                return None
            return self._supplier_prices
        if self._price_source != SOURCE_ENTITY or not self._price_sensor:
            return None
        state = self.hass.states.get(self._price_sensor)
        if state is None or state.state in UNAVAILABLE_STATES:
            return None
        return dict(state.attributes)

    def _price_forecast(self):
        """Upcoming price slots, or None when there are none to be had."""
        attributes = self._price_attributes()
        if attributes is None:
            return None
        slots = parse_forecast(attributes, dt_util.utcnow())
        if slots and self._price_resolution == RESOLUTION_HOURLY:
            # applied here, not at the chart, so the picture and the decisions
            # cannot end up disagreeing about what "cheap" meant
            slots = to_hourly(slots)
        return slots or None

    def solar_remaining(self) -> float | None:
        """kWh of sun still to come today, or None when unknown.

        Several sensors are summed: Forecast.Solar publishes one per roof plane.
        Prefer its "remaining today" entities - a whole-day total is right at
        02:00 and wrong at 17:00, when most of it has already been produced, and
        17:00 is exactly when topping up for the evening matters. Where only a
        day total exists, subtract what has already been produced instead.
        """
        if not self._solar_forecast_sensors:
            return None
        total = 0.0
        seen = False
        for entity_id in self._solar_forecast_sensors:
            value = self._read_float(entity_id)
            if value is not None:
                total += value
                seen = True
        if not seen:
            return None
        if self._solar_produced_sensor:
            produced = self._read_float(self._solar_produced_sensor)
            if produced is not None:
                total -= produced
        return max(total, 0.0)

    def minutes_to_full_at_current_rate(self) -> int | None:
        """The same question, at the rate actually being commanded.

        `minutes_to_full` assumes full power because it exists to schedule a
        fast charge. Next to a pack trickling in from the sun that reads as a
        promise it is not making, so answer the other question too: how long at
        what we are doing now. None when nothing is charging - "never" would be
        the honest answer and a sensor cannot say it.
        """
        if self._full_charge_minutes <= 0:
            return None
        longest: float | None = None
        for cfg in self._units:
            unit = self._unit_snapshot(cfg)
            status = self.unit_status[cfg.name]
            if not unit.online or status.target >= 0:
                continue
            watts = -status.target
            missing = max(unit.charge_limit - unit.soc, 0.0)
            at_full = missing / 100.0 * self._full_charge_minutes
            longest = max(longest or 0.0, at_full * unit.rated / watts)
        return int(round(longest)) if longest is not None else None

    def charge_ceiling(self) -> float | None:
        """How full buying will make the packs today, after every adjustment.

        Read out of `_buy_ceiling` rather than recomputed, so it cannot skip a
        step the buying takes - it once skipped the next-day step, and the card
        showed a ceiling the packs were not actually stopping at.

        But *today's* ceiling, not the one holding before the coming peak.
        While a cheaper window after the peak is holding the purchase back the
        packs stop at the floor until then, and publishing that as the ceiling
        told the owner on 23 September that nothing would be bought today - an
        hour before the same card, peak passed, listed noon. The hold is a
        matter of *when*; `held_ceiling` says it, with its own time.

        None where there is no solar ceiling at all - then the sensor is
        unavailable rather than reporting the bare SoC threshold, which is a
        different thing and would read as a forecast that exists.
        """
        if self._solar_headroom_ceiling() is None:
            return None
        ceiling, _ = self._buy_ceiling(hold_for_later=False)
        return ceiling

    def held_ceiling(self) -> dict | None:
        """The hold, while there is one: how full until when, and why.

        None when nothing is being held back. Otherwise the ceiling that stands
        until the coming peak, the moment that is, and today's ceiling after
        it - the three numbers "not now, later" needs to be read correctly.
        """
        held, reason = self._buy_ceiling()
        if reason != POLICY_CHEAPER_LATER:
            return None
        peak = self._buy_before()
        if peak is None:
            return None
        then, _ = self._buy_ceiling(hold_for_later=False)
        return {"held_to": round(held, 1), "until": peak, "then_to": round(then, 1)}

    def current_price(self) -> dict | None:
        """What this hour costs, and what the next one does.

        The Plan sensor says how many hours are cheap; it does not say what you
        are paying right now, which is the first thing anyone looks for.
        """
        slots = self._price_forecast()
        if not slots:
            return None
        now = dt_util.utcnow()
        current = slot_at(slots, now)
        if current is None:
            return None
        later = [s for s in slots if s.start >= current.end]
        nxt = min(later, key=lambda s: s.start) if later else None
        return {
            "price": round(current.price, 4),
            "role": self._price_role(current, now),
            "buy": self._price_buys(current, now),
            "until": current.end.isoformat(),
            "next_price": round(nxt.price, 4) if nxt else None,
        }

    def current_market_price(self) -> float | None:
        """The exchange component of this hour, without tax or markup.

        Import is billed all-in; export is not, so the two need different
        numbers. What a supplier actually pays back is their own arrangement -
        this is the exchange price it is calculated from, and nothing more is
        claimed for it. Only available on the direct route; a third-party
        sensor publishes whichever single number it publishes.
        """
        return self._current_component("market_prices")

    def current_untaxed_price(self) -> float | None:
        """This hour's price less the energy tax - Frank's "dynamische deel".

        The energy tax is the same every hour and billed apart, so a supplier's
        own app can leave it out of the hourly figures while this integration's
        all-in price includes it. The same kilowatt hours then cost twice as
        much in one place as in the other, and neither is wrong. This is the
        number to point the Energy dashboard at when it should agree with the
        app. Only on the direct route, like the exchange price.
        """
        return self._current_component("untaxed_prices")

    def current_gas_price(self) -> float | None:
        """This gas day's all-in price per m3, for the Energy dashboard.

        Nothing here steers on gas; it is fetched because the contract is
        dynamic and the dashboard otherwise has nothing to price it with. Set
        per gas day, so the same number all day. Only on the direct route.
        """
        return self._current_component("gas_prices")

    def current_gas_untaxed_price(self) -> float | None:
        """The gas price less the energy tax - the app's "dynamische deel"."""
        return self._current_component("gas_untaxed_prices")

    def _current_component(self, key: str) -> float | None:
        """This slot's value from one of the side lists a supplier publishes."""
        attributes = self._price_attributes() or {}
        rows = attributes.get(key)
        if not rows:
            return None
        slots = parse_forecast({"prices": rows}, dt_util.utcnow())
        if slots and self._price_resolution == RESOLUTION_HOURLY:
            # folded like the all-in price, for the same reason: leaving this
            # one per quarter while that one reads per hour would put two
            # numbers about different spans of time side by side, on a
            # dashboard where both look equally authoritative
            slots = to_hourly(slots)
        current = slot_at(slots, dt_util.utcnow()) if slots else None
        return None if current is None else round(current.price, 4)

    def _day_bands(self, slots) -> tuple[set, set]:
        """Which slots are the cheapest and dearest few *of their own day*.

        Grouped by local calendar day and ranked inside each, so every day the
        chart can show carries exactly `cheap_hours` green bars and
        `expensive_hours` red ones - today and tomorrow alike.

        This is the *chart's* ranking and not the coordinator's. Buying still
        decides over a rolling 24 h window, which is right for deciding and
        wrong for drawing: the window slides, so the band creeps rightwards
        through the day and hours keep the green they were given earlier.
        Reported from the primary site on 2026-08-20 as six green bars where
        four were configured.

        Ranking a whole day is only allowed because green stopped being a
        decision. It is a statement about prices - "the four cheapest hours of
        today" - and prices for a day that has started are entirely known. The
        decisions are the blue ring, and those are still recorded as they are
        taken and never recomputed.
        """
        by_day: dict = {}
        for slot in slots or []:
            by_day.setdefault(dt_util.as_local(slot.start).date(), []).append(slot)
        cheap: set = set()
        dear: set = set()
        for day in by_day.values():
            cheap |= {
                _slot_key(s)
                # A price fact, as the legend promises - "the cheapest hours of
                # today" - with only the bare margin, so a flat day stays
                # grey. Not the buying's full sum: with the round trip, the
                # wear and the house's draw counted, a day of 0.32-0.49 painted
                # two quarters green out of twenty (19 October) while the ring
                # beside them was buying on others. Whether an hour is bought
                # on is the ring's to say.
                for s in pick_cheapest(day, self._cheap_hours, self._price_margin)
            }
            dear |= {_slot_key(s) for s in pick_dearest(day, self._expensive_hours)}
        return cheap, dear

    def _price_role(self, slot, now) -> str:
        """Which band this slot falls in - a price fact, not the plan.

        "Cheap" means one of the `cheap_hours` cheapest hours of that slot's own
        calendar day, margin applied. It has meant two other things before now:
        the narrowed buy set (one lone green bar, and no way to see the stretch
        it came out of) and the rolling-window band (green that crept across the
        chart all day). Both were attempts to make one channel carry the band
        and the plan at once. There are two channels now - `_price_buys` is the
        plan - so this one can simply be about prices.
        """
        cheap, dear = self._day_bands(self._price_forecast() or [])
        key = _slot_key(slot)
        if key in cheap:
            return "cheap"
        if key in dear:
            return "dear"
        return "normal"

    def _price_buys(self, slot, now) -> bool:
        """Whether this is one of the cheap hours the charging actually needs.

        The narrower of the two: `cheapest_slots` says which hours are cheap
        enough, this says which of them the packs have room for. Still an
        intention and not a promise - the pack has to be low enough when the
        hour arrives, and the sun may have made it moot - so the card marks it
        and does not claim it.
        """
        forecast = self._price_forecast() or []
        if _slot_key(slot) in self.trade_fill_slots():
            return True
        if slot in self._floor_slots(forecast, now) or slot in self._goal_slots(forecast, now):
            return True
        return slot in slots_to_buy(
            forecast, now, self._cheap_hours, PRICE_WINDOW_HOURS,
            self._price_margin, self.hours_of_charge_needed(),
            until=self._buy_before(), cost=self._buy_cost(), **self._buy_energy(),
        )

    def remember_price_verdict(self, bought: bool = False) -> None:
        """Record what this hour was *decided* to be, while it still is this hour.

        Only the decisions. The band used to be recorded here too, because it
        was ranked over a rolling window and so could not be recovered once the
        hour had gone. It is ranked over the calendar day now, which is known
        in full, so the chart recomputes the colour and this is left with the
        two things that genuinely cannot be recomputed:

        * `buy` - whether this hour was earmarked for the grid. The need shrinks
          as the packs fill, so re-planning a past hour would quietly un-mark
          exactly the hours the charging was aimed at.
        * `bought` - the stronger fact of the two, and the only one that is not
          an intention: the grid was actually paid during this hour.
        """
        slots = self._price_forecast()
        now = dt_util.utcnow()
        current = slot_at(slots, now) if slots else None
        if current is None:
            return
        entry = self.price_history.setdefault(
            _slot_key(current), {"buy": False, "bought": False, "sold": False}
        )
        entry["buy"] = self._price_buys(current, now)
        entry["bought"] = entry["bought"] or bought
        cutoff = (now - timedelta(hours=PRICE_HISTORY_HOURS)).astimezone(
            timezone.utc
        ).isoformat()
        for key in [k for k in self.price_history if k < cutoff]:
            del self.price_history[key]

    def _remember_sold(self) -> None:
        """Mark the current slot as one it sold in - or would have, in shadow.

        A fact about the slot like `bought`, kept for the same reason: the plan
        card lists what became of today, and a forecast re-run over a past
        hour says what *would* pay now, not what happened.
        """
        slots = self._price_forecast()
        current = slot_at(slots, dt_util.utcnow()) if slots else None
        if current is None:
            return
        entry = self.price_history.setdefault(
            _slot_key(current), {"buy": False, "bought": False, "sold": False}
        )
        entry["sold"] = True

    def expected_charge(self) -> dict:
        """How much is still meant to come off the meter, and how much off the roof.

        Asked for by the owner: "hoeveel wil hij laden via de zon en hoeveel via
        het net". Both fall out of the buy ceiling, which is where the split is
        actually decided - `100 % - remaining sun / capacity` is precisely the
        statement "fill this much from the grid and leave that much for the
        sun", so this reads the intention back out rather than inventing one.

        * **grid** is the room below the ceiling: what buying would still put in.
        * **solar** is the room left *above* it, capped by the sun actually
          forecast - reserving 6 kWh of space means nothing if only 2 kWh are
          coming.

        Per unit and against each pack's own charge limit, not against a mean:
        one pack full and one empty is not the same as two half-full ones, and
        it is exactly the case where a mean would flatter the answer.

        `known` is False when the ceiling cannot be computed - no measured
        empty-to-full time, or no solar forecast - and then the figures are
        None rather than a guess. A "we will buy 4 kWh" built on an unmeasured
        capacity is worse than admitting the split is not knowable, and `reason`
        says which input is missing so it can be fixed.
        """
        minutes = self._full_charge_minutes
        if minutes <= 0:
            return {"known": False, "reason": "no_capacity"}

        # Asked before the ceiling, and the order is the point: the capacity is
        # summed over *online* units, so nothing reachable makes the ceiling
        # unavailable too - and "no solar forecast" would then be the answer to
        # a question about the Modbus connection. Same lesson as POLICY_NO_UNITS.
        snapshots = [
            snap for cfg in self._units if (snap := self._unit_snapshot(cfg)).online
        ]
        if not snapshots:
            return {"known": False, "reason": "no_units"}

        ceiling = self.charge_ceiling()
        if ceiling is None:
            return {"known": False, "reason": "no_forecast"}

        grid_kwh = 0.0
        room_kwh = 0.0
        for unit in snapshots:
            # what this pack holds, from the time it takes to fill it
            capacity = unit.rated * minutes / 60.0 / 1000.0
            # buying stops at the ceiling, and never above the pack's own limit
            target = min(ceiling, unit.charge_limit)
            grid_kwh += max(target - unit.soc, 0.0) / 100.0 * capacity
            # the space deliberately kept free above it, for the sun
            room_kwh += (
                max(unit.charge_limit - max(unit.soc, target), 0.0) / 100.0 * capacity
            )
        # The expected arrival, not the bare forecast: the ceiling above it was
        # set from that number, so reading the split off the other one would
        # have the card promise sun the ceiling had already written off.
        remaining = self.solar_remaining()
        expected = self.solar_expected()
        solar_kwh = room_kwh if expected is None else min(expected, room_kwh)
        share, days = self.solar_capture()
        return {
            "known": True,
            "grid_kwh": round(grid_kwh, 2),
            "solar_kwh": round(solar_kwh, 2),
            # what the sun is short of the room being held for it, so "why is
            # the solar figure lower than the space" has an answer on the card
            "room_for_solar_kwh": round(room_kwh, 2),
            # both halves of the sun: what the panels will make, and what is
            # expected to get past the house. A card showing only the second
            # would look like the forecast was wrong.
            "solar_remaining_kwh": None if remaining is None else round(remaining, 2),
            "solar_expected_kwh": None if expected is None else round(expected, 2),
            "solar_capture_share": None if share is None else round(share, 3),
            "solar_capture_days": days,
            "ceiling": round(ceiling, 1),
        }

    def plan(self) -> dict:
        with self._fill_memo_scope():
            plan = self._plan()
        ahead = [h for h in plan.get("hours") or () if not h.get("past")]
        self._plan_slots = {
            "buy": _ranges(h for h in ahead if h.get("buy")),
            "later": _ranges(h for h in ahead if h.get("expected")),
            "sell": _ranges(h for h in ahead if h.get("sell")),
            "hold": _ranges(h for h in ahead if h.get("hold")),
            "empty_at": (plan.get("forecast") or {}).get("empty_at"),
        }
        return plan

    def _plan(self) -> dict:
        """What it expects and intends today, for the dashboard.

        Deliberately a plain summary of the inputs and the resulting hours -
        not a forecast of what it will command. The setpoint depends on the
        house minute by minute, and pretending otherwise would be a graph that
        looks authoritative and is wrong.
        """
        now = dt_util.utcnow()
        slots = self._price_forecast()

        def describe(chosen):
            return [
                {
                    "start": slot.start.isoformat(),
                    "end": slot.end.isoformat(),
                    "price": round(slot.price, 4),
                }
                for slot in chosen
            ]

        # `buying` is the plan - the few cheap hours the packs still have room
        # for, ranked over the rolling window the coordinator decides on.
        buying = self._buy_slots(slots, now) if slots else []

        # And what the hold is waiting *for*. `buying` stops at the coming peak,
        # so while a purchase is held for the cheaper far side it is empty -
        # and an empty plan read as "nothing to buy today", which on 23
        # September was the morning half of a card that said "buying at noon"
        # once the peak had passed. Same ranking, same margin, asked about the
        # far side with today's ceiling: an expectation, marked as one, because
        # the need is re-measured when those hours arrive.
        held = self.held_ceiling() if slots else None
        later = slots_to_buy(
            slots, now, self._cheap_hours, PRICE_WINDOW_HOURS, self._price_margin,
            self.hours_of_charge_needed(ceiling=held["then_to"]),
            since=held["until"], cost=self._buy_cost(), **self._buy_energy(),
        ) if held else []

        # The band is ranked per calendar day instead, so it holds still. See
        # `_day_bands`: the rolling window slides, which made green creep across
        # the chart until there were more green bars than `cheap_hours`.
        cheap_at, dear_at = self._day_bands(slots or [])

        # The *sets* colour every day the chart can page to; the *lists* below
        # are today's only. They answer "how does today look" - the Plan
        # sensor's state, and the plan card's "was anything cheap at all" - and
        # counting tomorrow's band into that would double the figure the moment
        # a supplier publishes the next day at 13:00.
        today = dt_util.as_local(now).date()

        def on_today(key_set):
            return [
                s
                for s in sorted(slots or [], key=lambda s: s.start)
                if _slot_key(s) in key_set and dt_util.as_local(s.start).date() == today
            ]

        cheapest = on_today(cheap_at)
        dearest = on_today(dear_at)

        # The whole day, not just what is left of it. A chart that starts at
        # "now" shows nothing of today by the evening, which is the opposite of
        # what somebody asking for today's prices wants.
        #
        # A past hour keeps its colour because the colour is a price and prices
        # do not change once a day has started - so it is recomputed, not
        # remembered. Its *decisions* are the opposite and are read back from
        # the record: see `buys` below.
        buy_at = {_slot_key(slot) for slot in buying}
        expected_at = {_slot_key(slot) for slot in later}
        # never in an hour earmarked for buying - the tick gives buying the
        # hour, so the plan must not promise a sale in it either
        sell_at = self.planned_sell_slots(slots, buy_at) if slots else {}
        day_start = dt_util.as_local(now).replace(
            hour=0, minute=0, second=0, microsecond=0
        )

        def role_of(slot, key):
            if key in cheap_at:
                return "cheap"
            if key in dear_at:
                return "dear"
            return "normal"

        def buys(slot, key):
            # A past hour gets back what it was marked at the time, never a
            # re-plan: the need shrinks as the packs fill, so recomputing would
            # quietly un-mark hours the charging was actually aimed at. An hour
            # recorded before this field existed has no answer and says no.
            if slot.end <= now:
                return bool(self.price_history.get(key, {}).get("buy"))
            return key in buy_at

        hours = [
            {
                "start": slot.start.isoformat(),
                "end": slot.end.isoformat(),
                "price": round(slot.price, 4),
                "past": slot.end <= now,
                "role": role_of(slot, _slot_key(slot)),
                "buy": buys(slot, _slot_key(slot)),
                # after the peak, while held: expected, not yet earmarked
                "expected": slot.end > now and _slot_key(slot) in expected_at,
                "bought": bool(
                    self.price_history.get(_slot_key(slot), {}).get("bought")
                ),
                # slim handelen: expected to sell (ahead), and did (behind)
                "sell": slot.end > now and _slot_key(slot) in sell_at,
                "sell_margin": sell_at.get(_slot_key(slot)),
                "sold": bool(
                    self.price_history.get(_slot_key(slot), {}).get("sold")
                ),
            }
            for slot in sorted(slots or [], key=lambda s: s.start)
            if slot.end > day_start
        ]

        forecast = self._forecast_block(slots, now) if slots else None
        held_at = set((forecast or {}).pop("_holds", ()))
        # not published - the plan sensor is big enough - but kept for the
        # assistant's context, which asks for the plan first
        self._forecast_slots = (forecast or {}).pop("_slots", {})
        for hour in hours:
            hour["hold"] = not hour["past"] and _slot_key_of(hour["start"]) in held_at

        return {
            "has_prices": slots is not None,
            "hours": hours,
            # how full the packs are expected to be, and what is kept for the peak
            "forecast": forecast,
            "cheap_hours": describe(cheapest),
            "buy_hours": describe(buying),
            "waiting": None if held is None else {
                "held_to": held["held_to"],
                "until": held["until"].isoformat(),
                "then_to": held["then_to"],
                "hours": describe(later),
            },
            "dear_hours": describe(dearest),
            "trade": {
                "mode": self.trade_mode,
                "sell_floor": self.sell_floor,
                "min_margin_eur_kwh": self._trade_margin,
                "above_floor_kwh": self.energy_above_sell_line(),
                # how full it buys for tonight's sale, when that pays
                "fill_to": self.trade_fill_ceiling(),
                "fill_for": (
                    self._buy_before().isoformat()
                    if self.trade_fill_ceiling() is not None and self._buy_before() else None
                ),
                "sell_hours": describe(
                    s for s in sorted(slots or [], key=lambda s: s.start)
                    if _slot_key(s) in sell_at
                ),
            },
            "solar_remaining_kwh": self.solar_remaining(),
            "usable_capacity_kwh": self.usable_capacity_kwh(),
            "charge_ceiling": self.charge_ceiling(),
            "expected": self._expected_with_plan(buying + later, now),
            # "minimaal laden" is binding: how full, and in which slots
            "floor": {
                "to": self.buy_ceiling_min,
                "hours": describe(self._floor_slots(slots, now)) if slots else [],
            } if self.buy_ceiling_min > 0 else None,
            # the day goal: how much, how much is in, and in which slots
            "goal": {
                "kwh": round(self.day_goal_kwh, 2),
                "done_kwh": round(self.goal_done_kwh(), 2),
                "remaining_kwh": round(self.goal_remaining_kwh(), 2),
                "hours": describe(self._goal_slots(slots, now)) if slots else [],
            } if self.day_goal_kwh > 0 else None,
            # what a quarter has to beat the dear hours by to be bought on,
            # after the round trip and the wear when those are counted
            "price_margin": self._price_margin,
            "buy_cost": (
                {
                    "round_trip": round(self.round_trip(), 3),
                    "measured_days": len(self.round_trip_history),
                    "wear_eur_kwh": round(self.battery_wear(), 4),
                }
                if self._buy_cost() is not None else None
            ),
            "buy_ceiling_min": self.buy_ceiling_min,
            "buy_ceiling_max": self.buy_ceiling_max,
            "day_goal_kwh": self.day_goal_kwh,
            "soc_reserve": self.soc_reserve,
            "mode": self.mode,
        }

    def _expected_with_plan(self, planned_slots, now) -> dict:
        """The split, plus how much of the grid half the plan will really buy.

        `grid_kwh` is the room below the ceiling - what buying *may* put in.
        On a flat day only the hours that beat the dear ones by the margin are
        bought on, and the rest is not worth the round trip. Reported on 9
        October: the card said 19.7 kWh from the grid, with one quarter
        planned. `grid_planned_kwh` is what the planned hours can deliver at
        the packs' full power, never more than the room.
        """
        expected = self.expected_charge()
        if not expected.get("known"):
            return expected
        power_kw = sum(
            snap.rated
            for cfg in self._units
            if (snap := self._unit_snapshot(cfg)).online
        ) / 1000.0
        hours = sum(
            (slot.end - max(slot.start, now)).total_seconds() / 3600.0
            for slot in planned_slots
            if slot.end > now
        )
        expected["grid_planned_kwh"] = round(min(expected["grid_kwh"], power_kw * hours), 2)
        return expected

    def solar_breakdown(self) -> dict:
        """Every number behind the remaining-sun figure, for checking it.

        "0.0 kWh remaining" is correct at midnight and alarming at noon, and
        from the figure alone there is no telling which sensor is at fault - a
        forecast that is not reading, or a production sensor that is too high.
        So show the parts.
        """
        per_sensor = {
            entity_id: self._read_float(entity_id)
            for entity_id in self._solar_forecast_sensors
        }
        values = [v for v in per_sensor.values() if v is not None]
        produced = (
            self._read_float(self._solar_produced_sensor)
            if self._solar_produced_sensor
            else None
        )
        return {
            "forecast_per_sensor": per_sensor,
            "forecast_total_kwh": round(sum(values), 2) if values else None,
            "produced_today_sensor": self._solar_produced_sensor,
            "produced_today_kwh": produced,
            "remaining_kwh": self.solar_remaining(),
        }

    def usable_capacity_kwh(self) -> float | None:
        """Roughly what the packs hold, from the measured empty-to-full time.

        No pack reports its capacity, but charging at `unit_max` for the
        measured duration is exactly that energy - so the number the owner has
        to measure anyway gives this for free.
        """
        if self._full_charge_minutes <= 0:
            return None
        total = 0.0
        for cfg in self._units:
            unit = self._unit_snapshot(cfg)
            if unit.online:
                total += unit.rated * self._full_charge_minutes / 60.0 / 1000.0
        return total or None

    def _tomorrow_sensors(self) -> list[str]:
        """Tomorrow's forecast sensors: as configured, or the "today" ones with
        "tomorrow" in their place where such an entity exists."""
        if self._solar_tomorrow_sensors:
            return self._solar_tomorrow_sensors
        found = []
        for entity_id in self._solar_forecast_sensors:
            if "today" not in entity_id:
                continue
            twin = entity_id.replace("today", "tomorrow")
            if self.hass.states.get(twin) is not None:
                found.append(twin)
        return found

    def solar_tomorrow(self) -> float | None:
        """kWh the panels are forecast to make tomorrow, or None when unknown."""
        values = [
            value
            for value in (self._read_float(e) for e in self._tomorrow_sensors())
            if value is not None
        ]
        return sum(values) if values else None

    def solar_expected(self) -> float | None:
        """How much of the sun still to come is expected to reach the packs.

        `solar_remaining` is what the panels will make. This is the part the
        house is not going to take on the way past, which is a different
        number and the one every decision here actually wants.

        They are kept apart rather than one replacing the other: the forecast
        figure is the one a reader recognises from their solar integration, and
        a card showing a number that disagrees with it without saying why is
        how this went wrong in the first place.
        """
        remaining = self.solar_remaining()
        if remaining is None:
            return None
        share, _days = self.solar_capture()
        return remaining if share is None else remaining * share

    def _solar_headroom_ceiling(self) -> float | None:
        """How full it is worth buying to, given the sun still coming.

        Do not buy what arrives free: filling to 100 % at 02:00 leaves nowhere
        to put the day's production, while at 17:00 there is nothing left to
        wait for and topping up is exactly right.
        """
        # Only the share history says will actually arrive. Since that share
        # never exceeds 1, this ceiling is never lower than the one the bare
        # forecast would give: the measurement can talk the packs into buying
        # more, never into buying less, so it cannot invent a new way to be
        # caught empty.
        expected = self.solar_expected()
        capacity = self.usable_capacity_kwh()
        if expected is None or capacity is None or capacity <= 0:
            return None
        return max(0.0, min(100.0, 100.0 - expected / capacity * 100.0))

    def _sun_is_enough(self) -> bool:
        """Fallback for when the capacity is not known yet: a plain threshold."""
        if not self._solar_forecast_sensors or self._solar_forecast_max <= 0:
            return False
        remaining = self.solar_remaining()
        if remaining is None:
            return False  # no forecast is not a reason to skip a cheap hour
        return remaining >= self._solar_forecast_max

    def _buy_before(self):
        """The moment the buying must be done by: the next expensive stretch.

        Energy bought now serves what comes after it is bought and before it is
        spent, so only the hours on this side of the peak are alternatives to
        each other. Ranked across it, tomorrow morning wins on price and the
        packs go into tonight on whatever they happen to hold - which is how
        they came to be at 32 % with the peak ahead and a negative market price
        going by unused.
        """
        return next_dear_start(
            self._price_forecast() or [], dt_util.utcnow(), self._expensive_hours,
            PRICE_WINDOW_HOURS,
        )

    def next_day_step(self) -> float | None:
        """How much cheaper tomorrow is than the rest of today, per kWh.

        Positive: a cheaper day is coming. Negative: today is the cheap one.
        None when either side is too thin a slice to judge.

        Measured across local midnight, not across the coming peak. Everything
        beyond a peak is dearer than the cheap hour before it on every ordinary
        day, so that comparison fires constantly and means nothing.
        """
        # Both ends off one clock. Reading the date from `now()` while the
        # ranking runs on `utcnow()` is two sources that only agree by luck -
        # they came apart the moment a test froze one of them, and a frozen
        # clock is the mildest way for that to surface.
        now = dt_util.utcnow()
        midnight = dt_util.start_of_local_day(
            dt_util.as_local(now) + timedelta(days=1)
        )
        return cheaper_beyond(
            self._price_forecast() or [], now, midnight,
            self._cheap_hours, PRICE_WINDOW_HOURS,
        )

    def after_peak_step(self, hours: float | None = None) -> float | None:
        """How much cheaper the far side of the coming peak is, per kWh.

        The question `next_day_step` cannot answer. That one asks whether
        *tomorrow* is a cheaper day; this one asks whether there is a cheaper
        window still to come **today**, on the other side of the expensive
        stretch the buying is currently racing to beat.

        The two are opposites in effect and that is the point. `_buy_before`
        confines the ranking to the hours before the peak, so that the packs
        meet the peak charged rather than spending the night ranked against a
        cheap tomorrow morning. But confining the *horizon* also confines the
        *comparison*: whatever is cheapest of what is left before the peak wins
        by default, however dear it has become in absolute terms. On the
        morning of 2026-09-22 that bought 6.1 kWh at an average of EUR 0.337
        with the packs already at 77 %, while the afternoon on the far side of
        the peak was a third cheaper and the packs held far more than enough to
        reach it.

        So the horizon still stops at the peak - the deadline is real - but how
        much is bought before it is now allowed to depend on what comes after.

        None when either side is too thin a slice to judge, and None when no
        expensive stretch is coming at all: with nothing to race, there is
        nothing to hold back from.
        """
        peak = self._buy_before()
        if peak is None:
            return None
        return cheaper_beyond(
            self._price_forecast() or [], dt_util.utcnow(), peak,
            hours or self._cheap_hours, PRICE_WINDOW_HOURS,
            # The hours left before the peak are not a sample of anything -
            # they are the whole remaining opportunity, and there are fewest of
            # them exactly when this question is sharpest. Requiring
            # `cheap_hours` of them, as the day-boundary comparison rightly
            # does, made this silent through every purchase it was written to
            # stop: on 22 September the peak was four hours out and
            # `cheap_hours` is five. The far side still has to be a window
            # worth waiting for.
            near_hours=0,
        )

    def _buy_ceiling(
        self, hold_for_later: bool = True
    ) -> tuple[float, str | None]:
        """How full it is worth buying to, and what put it there.

        `hold_for_later=False` answers a different question: how full buying
        will make them *today*, rather than how full it may make them *before
        the coming peak*. The two differ only while a cheaper window on the far
        side of the peak is holding the purchase back, and the difference is
        timing, not amount - the packs are still to be filled, just later and
        cheaper. The draw and the earmark want the first; anything that tells a
        person what today holds wants the second. Mixing them up is how the
        card said "nothing to buy" on the morning of 23 September and then,
        once the peak had passed, "buying at noon".

        The reason is returned rather than a "the sun did it" flag, because
        that flag was doing two jobs: naming the policy, and standing for "a
        solar ceiling exists at all". Clearing it for a *price* reason
        therefore switched on `_sun_is_enough`, a fallback meant only for
        having no solar ceiling in the first place - a quiet, wrong answer for
        anyone who had set the plain threshold. `None` now means exactly one
        thing: nothing but the bare SoC threshold is holding this.

        Prefer the solar-aware ceiling: it answers "how much can I still get
        free" instead of guessing with a fixed threshold, and falls back to the
        plain SoC threshold while the capacity is unmeasured. Only name the sun
        when the sun is actually why - with no forecast the threshold is doing
        the work, and blaming the sun would send someone hunting through
        Forecast.Solar for nothing.
        """
        ceiling = self._solar_headroom_ceiling()
        reason = POLICY_SOLAR_HEADROOM if ceiling is not None else None
        if ceiling is None:
            ceiling = self._charge_below_soc

        # How full, given what the far side of the peak costs. Not *whether* -
        # that is settled by the hours before the peak, whatever tomorrow does.
        # Downwards: only against a floor the owner has stated. A cheaper day
        # coming is a reason to take just what tonight needs and top up then;
        # it is not a reason to buy nothing, and "buy at least to" ships at 0 -
        # reading that as a level to stop at is how the packs came to be flat
        # at breakfast. No floor, no lowering.
        step = self.next_day_step()
        if (
            step is not None
            and step >= self._price_margin
            and self.buy_ceiling_min > 0
        ):
            # `min` is not the cap - `_bound_ceiling` below raises anything
            # under the floor back to it either way, so the final number is the
            # floor whichever branch this takes. What it decides is the
            # *reason*: a floor sitting above the sun's ceiling has taken
            # nothing off, and naming a cheaper tomorrow there would send
            # someone looking at prices for a ceiling the roof is holding down.
            lowered = min(ceiling, self._tonight_level())
            if lowered < ceiling:
                reason = POLICY_CHEAPER_TOMORROW
            ceiling = lowered
        elif (
            step is not None
            and step <= -self._price_margin
            and self._fill_before_dear_day
            # `reason is None` is the whole safety of this: it means the bare
            # SoC threshold is what is holding the ceiling down, not the sun.
            # Room the roof is expected to fill is free energy, and buying it
            # because tomorrow looks dear does not make tomorrow cheaper - it
            # exports the afternoon instead of storing it. Where the sun has a
            # ceiling it keeps it, and this does nothing at all.
            and reason is None
        ):
            ceiling = max(ceiling, self.buy_ceiling_max)
            # deliberately not renamed: `reason` is read for *refusals*, and
            # raising the ceiling never causes one. Leaving it None also keeps
            # `_sun_is_enough` consulted, which is the only sun check left on
            # this path and must not be skipped just because tomorrow is dear.

        # Last, and on purpose: a cheaper window still to come *today* outranks
        # everything above it. Filling before the peak is worth doing when the
        # packs would otherwise meet it empty; it is not worth doing merely
        # because the deadline exists, and the branches above cannot tell the
        # difference because they never look past the peak. This one does.
        #
        # Reported 2026-09-22: 6.1 kWh bought overnight at EUR 0.337 with the
        # packs at 77 %, hours before an afternoon a third cheaper. The floor
        # is what keeps this from meaning "buy nothing" - it is the owner's own
        # "buy at least to", which is exactly the charge they want in hand
        # before a peak, and `_bound_ceiling` raises anything under it back up.
        compare = self._hours_to_compare(self._bound_ceiling(ceiling)) if hold_for_later else None
        later = self.after_peak_step(compare) if hold_for_later else None
        # any cheaper window will do when the packs can see the peak through
        # on their own; the margin is only for when they cannot
        bridging = hold_for_later and self._can_bridge()
        threshold = 0.0 if bridging else self._price_margin
        if later is not None and (later > threshold if bridging else later >= threshold):
            # The floor is for the *end of the day*, in the owner's words - "die
            # ondergrens moet voor het eind van de dag zijn, niet in de ochtend"
            # - after it had been topping the packs up before the morning peak.
            # So when the cheaper window lies on the same day as the peak, there
            # is nothing to buy now, floor or no floor: that window is still in
            # time to reach it, and at a better price. Returned unbounded on
            # purpose - `_bound_ceiling` would raise it straight back to the
            # floor, which is the very purchase this exists to defer.
            same_day = self.later_same_day_step(compare)
            if same_day is not None and (
                same_day > threshold if bridging else same_day >= threshold
            ):
                if self._bound_ceiling(ceiling) > 0:
                    reason = POLICY_CHEAPER_LATER
                return self._with_trade_fill(0.0, reason)
            # The cheaper window is only past midnight. Then the end of the
            # day comes first, and the floor is what the packs meet it with -
            # the bridge, and no more. Only against a floor the owner stated:
            # with none, this would read as "buy nothing before the evening
            # peak", which is the fault #7 was opened for, and two tests in
            # `test_plan.py` go red the moment this guard is dropped.
            if self.buy_ceiling_min > 0:
                held = min(ceiling, self._tonight_level())
                if held < ceiling:
                    reason = POLICY_CHEAPER_LATER
                ceiling = held
        return self._with_trade_fill(self._bound_ceiling(ceiling), reason)

    def _tonight_level(self) -> float:
        """How full to buy when a cheaper day is coming: what tonight needs.

        Was the minimum alone. On 2 November, with the minimum at 25 % and
        tomorrow a cent cheaper, the packs were bought to 25 % in the day's
        cheapest hours and the forecast had them dry at 21:00 - "het zijn nu
        de goedkope uren, dan zou hij toch moeten inkopen zodat hij voor
        vanavond klaar staat". Now: what the coming peak draws, through one
        leg of the loss, on top of the packs' floor - and never less than the
        minimum. The cheaper day still gets the rest.
        """
        level = self.buy_ceiling_min
        slots = self._price_forecast()
        capacity = self.usable_capacity_kwh()
        if not slots or not capacity:
            return level
        now = dt_util.utcnow()
        peak = self._peak_run(slots, now)
        if not peak:
            return level
        need = sum(
            (self._draw_in(s) or 0.0) / 1000.0
            * (s.end - max(s.start, now)).total_seconds() / 3600.0
            for s in peak
        )
        units = [self._unit_snapshot(cfg) for cfg in self._units]
        floors = [self._discharge_floor(u) for u in units if u.online]
        floor = sum(floors) / len(floors) if floors else 0.0
        wanted = floor + need / math.sqrt(self.round_trip()) / capacity * 100.0
        return max(level, min(wanted, 100.0))

    def _with_trade_fill(self, ceiling: float, reason: str | None) -> tuple[float, str | None]:
        """Raise the ceiling to what tonight's sale makes worth buying, if more.

        Last, and over every hold above it: those weigh energy for the house
        against a cheaper day or a cheaper window, and a kilowatt hour bought
        to be sold tonight is answered by tonight's price, not tomorrow's.
        """
        fill = self.trade_fill_ceiling()
        if fill is not None and fill > ceiling:
            return fill, POLICY_TRADE_FILL
        return ceiling, reason

    @contextlib.contextmanager
    def _fill_memo_scope(self):
        """Remember the fill for the duration of a tick or a plan, no longer."""
        if self._fill_memo_on:
            yield
            return
        self._fill_memo_on, self._fill_memo = True, None
        try:
            yield
        finally:
            self._fill_memo_on, self._fill_memo = False, None

    def trade_fill_ceiling(self) -> float | None:
        return self._trade_fill()[0]

    def trade_fill_slots(self) -> frozenset:
        """The cheap slots the fill pairs with the evening's sale.

        Its own: they are weighed against what the evening pays, not against
        the dear hours the house would use the energy in, so the house's
        buying rule must not be asked about them a second time - it measures
        a different thing, and on 18 October's prices it would refuse them.
        """
        return self._trade_fill()[1]

    def _trade_fill(self) -> tuple:
        if self._fill_memo_on and self._fill_memo is not None:
            return self._fill_memo
        ceiling, keys = self._trade_fill_ceiling()
        value = (ceiling, frozenset(keys))
        if self._fill_memo_on:
            self._fill_memo = value
        return value

    def fill_lot(self, slots=None) -> dict | None:
        """The kWh bought - or still to buy - for the coming sale, and their price.

        10 November: the fill bought 12 kWh at EUR 0.40 in the night to sell
        in the morning peak at 0.58-0.60 - a purchase it made because the pair
        cleared the margin. When the morning came the sale weighed each kWh
        against the refill after it, 0.47, and sold nothing. A kWh bought for
        a sale needs no refill after it: the purchase was the refill. So until
        it is sold, or the sale window it was bought for closes at noon, a sale
        weighs those kWh against what they cost - the test that bought them.

        Two parts: what was bought (`_fill_lot`), never more than is still
        above the sell line, and what the fill still means to buy in the slots
        ahead, so the plan shows the sale the purchase is for. {kwh, price,
        until}, or None.
        """
        now = dt_util.utcnow()
        kwh = eur = 0.0
        until = None
        lot = self._fill_lot
        end = _lot_end(lot)
        if end is not None and now < end and lot.get("kwh", 0.0) > 0:
            left = lot["kwh"] - lot.get("sold", 0.0)
            above = self.energy_above_sell_line()
            if above is not None:
                left = min(left, above)
            if left > GOAL_DONE_KWH:
                kwh, eur, until = left, left * lot["eur"] / lot["kwh"], end
        ceiling, keys = self._trade_fill()
        if ceiling is not None and keys and self._full_charge_minutes > 0:
            slots = slots if slots is not None else (self._price_forecast() or [])
            ahead = [s for s in slots if _slot_key(s) in keys and s.end > now]
            units = [self._unit_snapshot(cfg) for cfg in self._units]
            room = sum(
                max(ceiling - u.soc, 0.0) / 100.0 * u.rated * self._full_charge_minutes / 60000.0
                for u in units if u.online and u.soc is not None
            )
            if ahead and room > GOAL_DONE_KWH:
                kwh += room
                eur += room * sum(s.price for s in ahead) / len(ahead)
                window = self._sell_window_end(now)
                until = window if until is None else max(until, window)
        if kwh <= GOAL_DONE_KWH or until is None:
            return None
        return {"kwh": round(kwh, 2), "price": eur / kwh, "until": until}

    def _fill_lot_price(self) -> float | None:
        lot = self.fill_lot()
        return round(lot["price"], 4) if lot else None

    def _track_fill_lot(self, commanded_w: float, elapsed: float) -> None:
        """Count what a purchase for the sale put in, and at what price.

        Runs at the top of the tick, for the interval the previous tick's
        command ran under - so the reason it bought is still the last one.
        """
        if (
            self._last_buy_why != "trade_fill"
            or self.active_policy != POLICY_DYNAMIC_CHARGE
            or commanded_w <= 0
        ):
            return
        current = self.current_price()
        if current is None:
            return
        now = dt_util.utcnow()
        lot = self._fill_lot
        end = _lot_end(lot)
        if end is None or now >= end:
            lot = self._fill_lot = {
                "until": self._sell_window_end(now).isoformat(),
                "kwh": 0.0, "eur": 0.0, "sold": 0.0,
            }
        kwh = commanded_w * elapsed / 3_600_000.0
        lot["kwh"] += kwh
        lot["eur"] += kwh * current["price"]

    def _fill_peak(self) -> str:
        """Which peak a purchase for the sale is for, in words."""
        peak = self._buy_before()
        return f"in de piek van {dt_util.as_local(peak):%H:%M}" if peak else "in de piek"

    def _trade_fill_ceiling(self) -> tuple[float | None, set]:
        """How full to buy so tonight's sale pays for the purchase, or None.

        Asked for on 8 October: the packs had bought to 70 % - "cheaper
        tomorrow" stops at the floor - with the sell line at 70 % too, so the
        evening's sale had nothing to sell. Filling further pays when a
        kilowatt hour bought in a cheap quarter before the peak earns more in
        the evening than it cost, after the round trip and the wear, by the
        owner's own minimum margin - the same test a sale is held to, with
        today's purchase in place of tomorrow's refill.

        Paired a kilowatt hour at a time: the cheap quarters still to come
        before the peak (the chart's green ones), cheapest first, against the
        best-paying quarters of the evening (to the next midday, like
        selling), each side at the packs' full power, after the evening's best
        quarters have gone to what is above the sell line already. It stops at the first pair that does not clear the
        margin, at the owner's "buy at most", and at the room the sun is
        expected to fill - sun is free, and buying into its room exports it.

        Only with trading on: shadow sells nothing, so a purchase for its
        pretend sale would be real money for nothing.
        """
        if (
            self.trade_mode != TRADE_ON
            or self.mode != MODE_DYNAMIC
            or self._battery_price <= 0
            or self._full_charge_minutes <= 0
        ):
            return None, set()
        wear = self.battery_wear()
        slots = self._price_forecast()
        peak = self._buy_before()
        if wear is None or not slots or peak is None:
            return None, set()
        units = [self._unit_snapshot(cfg) for cfg in self._units]
        units = [u for u in units if u.online and u.soc is not None and u.rated > 0]
        if not units:
            return None, set()
        hours = self._full_charge_minutes / 60.0
        capacity = sum(u.rated * hours / 1000.0 for u in units)
        power_kw = sum(u.rated for u in units) / 1000.0
        target = self.buy_ceiling_max
        solar = self._solar_headroom_ceiling()
        if solar is not None:
            target = min(target, solar)
        room = sum(
            max(min(target, u.charge_limit) - u.soc, 0.0) / 100.0 * u.rated * hours / 1000.0
            for u in units
        )
        if room <= 0:
            return None, set()

        now = dt_util.utcnow()
        until = self._sell_window_end(now)
        ctx = {
            "market": self._component_by_slot("market_prices"),
            "untaxed": self._component_by_slot("untaxed_prices"),
        }
        # each side as kWh at the packs' full power over the slot's length,
        # so an hourly feed is weighed the same as a quarter-hourly one
        sales = []
        for slot in slots:
            if slot.start < peak or slot.start >= until:
                continue
            value = self._export_value_at(slot, ctx)
            if value is not None:
                sales.append((value, power_kw * (slot.end - slot.start).total_seconds() / 3600.0))
        # Only in the cheapest hours of their day. The margin alone would buy
        # at 18:00 for 0.40 to sell at 21:00 for 0.60 - arithmetic that holds,
        # and not what anyone means by charging for the evening. The plain
        # ranking, not the chart's green: the pairing below already weighs
        # each kWh against the evening, the round trip and the wear, and the
        # green band's own margin measured against the same day's dear hours
        # would rule out a fill the evening pays for.
        by_day: dict = {}
        for slot in slots:
            by_day.setdefault(dt_util.as_local(slot.start).date(), []).append(slot)
        cheap = {
            _slot_key(s) for day in by_day.values() for s in pick_cheapest(day, self._cheap_hours)
        }
        buys = sorted(
            (
                slot.price,
                power_kw * (slot.end - max(slot.start, now)).total_seconds() / 3600.0,
                _slot_key(slot),
            )
            for slot in slots
            if slot.end > now and slot.start < peak and _slot_key(slot) in cheap
        )
        if not sales or not buys:
            return None, set()
        sales.sort(key=lambda sale: -sale[0])
        # the best of the evening goes to what is above the line already
        above = self.energy_above_sell_line() or 0.0
        sale_kwh = []
        for value, kwh in sales:
            take = min(kwh, max(above, 0.0))
            above -= take
            if kwh - take > 0:
                sale_kwh.append([value, kwh - take])
        buy_kwh = [[price, kwh, key] for price, kwh, key in buys if kwh > 0]
        used: set = set()

        filled = 0.0
        while sale_kwh and buy_kwh and filled < room - 1e-9:
            value, sell_left = sale_kwh[0]
            price, buy_left, key = buy_kwh[0]
            if sell_margin(value, price, wear, self.round_trip()) < self._trade_margin:
                break
            step = min(sell_left, buy_left, room - filled)
            filled += step
            used.add(key)
            sale_kwh[0][1] -= step
            buy_kwh[0][1] -= step
            if sale_kwh[0][1] <= 1e-9:
                sale_kwh.pop(0)
            if buy_kwh[0][1] <= 1e-9:
                buy_kwh.pop(0)
        if filled <= 0:
            return None, set()
        mean_soc = sum(u.soc * u.rated for u in units) / sum(u.rated for u in units)
        return round(min(target, mean_soc + filled / capacity * 100.0), 1), used

    def later_same_day_step(self, hours: float | None = None) -> float | None:
        """How much cheaper the rest of the peak's own day is than before it.

        `after_peak_step` looks at everything past the peak inside the window,
        which reaches into tomorrow. This stops at the end of the day the peak
        falls on - the day, not the moment, so that from 22:00 tomorrow
        morning's peak is judged against tomorrow afternoon, not against a
        midnight that has nothing to do with it.

        Positive enough means the floor can wait: it is for the end of the day,
        and a cheaper chance to reach it still comes before the day is out.
        """
        peak = self._buy_before()
        if peak is None:
            return None
        end = dt_util.start_of_local_day(dt_util.as_local(peak) + timedelta(days=1))
        that_day = [slot for slot in (self._price_forecast() or []) if slot.start < end]
        return cheaper_beyond(
            that_day, dt_util.utcnow(), peak,
            hours or self._cheap_hours, PRICE_WINDOW_HOURS, near_hours=0,
        )

    def _hours_to_compare(self, ceiling: float) -> float:
        """How much buying the hold compares either side of the peak on.

        What is actually to be bought, not `cheap_hours`. The night of 29 to 30
        September needed three quarters before the morning peak; the cheapest
        three before it cost EUR 0.241 and after it EUR 0.173 - seven cents -
        but the cheapest five *hours* either side averaged 0.249 against
        0.229, two cents, under the margin. So it bought three lone quarters
        at 7 kW in the night, each one earmarked because a five-hour mean had
        diluted a one-hour dip into nothing. Capped at `cheap_hours`, which is
        what a full day's buying is ranked on anyway.
        """
        if self._full_charge_minutes <= 0:
            return self._cheap_hours
        # The raw room, not `_room_to_buy`: that one is gated by the band, so
        # a pack one point inside it read as "nothing needed" and threw the
        # comparison back to five hours, while one point lower it compared a
        # single quarter. On 1 October that flipped the verdict between "buy"
        # and "wait" every time the house drew a percent - two bursts at 7 kW
        # at EUR 0.34 with the packs at 85 %. The raw room moves smoothly.
        needed = 0.0
        for cfg in self._units:
            unit = self._unit_snapshot(cfg)
            if not unit.online or unit.soc is None:
                continue
            room = max(min(ceiling, unit.charge_limit) - unit.soc, 0.0)
            needed = max(needed, room / 100.0 * self._full_charge_minutes / 60.0)
        # at least one slot's worth: nothing to buy still compares something,
        # and the same thing as a sliver to buy does
        return min(self._cheap_hours, max(needed, 0.25))

    def _can_bridge(self) -> bool:
        """Can the packs carry the house through the coming peak unaided?

        The margin on the hold is there so the packs do not meet a peak
        emptier for a penny's saving. With charge enough to see the house
        through it, meeting it "emptier" costs nothing at all, and any cheaper
        window after it is worth waiting for. On 1 October the packs at 85 %
        topped up at EUR 0.34 before a morning peak they would have crossed
        with three quarters to spare.

        Judged on the measured house draw over the time to the peak plus the
        peak itself, with half again on top; unknown draw, no bridge assumed.
        """
        peak = self._buy_before()
        if peak is None or self._house_draw_w is None or self._full_charge_minutes <= 0:
            return False
        hours = max((peak - dt_util.utcnow()).total_seconds() / 3600.0, 0.0)
        hours += max(self._expensive_hours, 0.0)
        wanted = self._house_draw_w / 1000.0 * hours * 1.5
        available = 0.0
        for cfg in self._units:
            unit = self._unit_snapshot(cfg)
            if not unit.online or unit.soc is None:
                continue
            pack_kwh = unit.rated * self._full_charge_minutes / 60.0 / 1000.0
            available += max(unit.soc - self._discharge_floor(unit), 0.0) / 100.0 * pack_kwh
        return available >= wanted

    def _room_to_buy(
        self, soc: float, limit: float, ceiling: float, started: bool = False
    ) -> float:
        """Percentage points of this pack still worth buying into.

        Zero once it is within `BUY_CEILING_BAND` of the ceiling, which is the
        whole reason this exists rather than a bare subtraction: the packs
        report whole percentage points, so a bank resting on a ceiling of 90.9
        reads 90 and 91 on alternate ticks. Without a band each 90 started a
        purchase at full power and each 91 stopped it, and because going out is
        immediate while coming back is integrated, one misread tick cost some
        45 seconds of importing at 7 kW.

        `started` is the other half, and without it the band only moved the
        flapping two points down. A band on its own is one line: more room
        than the band starts a purchase, and the first reading inside the band
        stops it - so a purchase started at 47 below a floor of 50 stopped at
        48, the house drew it back to 47, and it started again. Three times
        on the night of 24 September, each a burst at 7 kW. So the band gates
        *starting* only; a purchase under way runs to the line itself.

        One helper for both callers. `hours_of_charge_needed` decides which
        hours get earmarked and `_dynamic_should_charge` decides whether to
        draw right now; if they measured the room differently, an hour would be
        earmarked that the tick then refuses - which is precisely the flapping
        this is here to stop.
        """
        room = min(ceiling, limit) - soc
        if started:
            return max(room, 0.0)
        return room if room > BUY_CEILING_BAND else 0.0

    def hours_of_charge_needed(
        self, online: dict | None = None, ceiling: float | None = None
    ) -> float | None:
        """How long on the grid the packs still need to reach the buy ceiling.

        The same arithmetic as `minutes_to_full`, but against the ceiling we
        would actually buy up to rather than each pack's own charge limit -
        buying is what this number is for, and buying stops at the ceiling. The
        packs charge in parallel, so it is the slowest one, not the sum.

        None when the empty-to-full time has not been measured: without it the
        need is not knowable, and a guessed duration would silently decide
        which hours get bought.
        """
        if self._full_charge_minutes <= 0:
            return None
        if online is None:
            online = {
                u.name: snap
                for u in self._units
                if (snap := self._unit_snapshot(u)).online
            }
        if ceiling is None:
            ceiling, _ = self._buy_ceiling()
        longest = 0.0
        for snap in online.values():
            missing = self._room_to_buy(snap.soc, snap.charge_limit, ceiling)
            longest = max(longest, missing / 100.0 * self._full_charge_minutes)
        return longest / 60.0

    def _in_a_buying_hour(self, online: dict) -> bool:
        """Is the hour we are in one we mean to spend on the grid?

        Deliberately separate from `_dynamic_should_charge`, because the two
        questions are different. This one asks whether the *hour* is earmarked;
        that one asks whether to draw power this very tick, and it says no once
        the packs reach the ceiling or the sun turns out to be enough.

        The gap between them is what the owner reported on 2026-08-20: inside a
        cheap hour the packs hit the ceiling, buying stopped, grid-zero resumed
        and the packs discharged into the house - so the same hour both bought
        and sold, paying the round trip for nothing. So the earmark also bounds
        discharge, and the two must come from one definition or they will drift.

        It is self-limiting, which is what keeps it from becoming the discharge
        hold that was removed the same day: the need shrinks as the packs fill,
        so an hour drops out of `slots_to_buy` once there is nothing left to buy
        and normal grid-zero resumes. The latch holds only the hour a purchase
        actually started in.
        """
        return self._buying_hour_reason(online) is not None

    def _buying_hour_reason(self, online: dict) -> str | None:
        """Why the hour we are in is one to buy in, or None when it is not.

        `latched` (a purchase under way finishes its slot), `trade_fill`,
        `floor` ("minimaal laden"), `goal` (the day goal) or `margin` - the
        first that applies, in that order. The
        trace carries it, so "why did it buy then" is in the file.
        """
        slots = self._price_forecast()
        if slots is None:
            return None
        now = dt_util.utcnow()
        current = slot_at(slots, now)
        if current is None:
            return None
        # a purchase already under way finishes its hour, whatever the
        # shrinking need now says about that hour
        if self._buying_slot == _slot_key(current):
            return "latched"
        if _slot_key(current) in self.trade_fill_slots():
            return "trade_fill"
        if current in self._floor_slots(slots, now):
            return "floor"
        if current in self._goal_slots(slots, now):
            return "goal"
        if self._margin_buys(slots, now, current, online):
            return "margin"
        return None

    def _margin_buys(self, slots, now, current, online=None) -> bool:
        """Is `current` one the margin picks - the buying that pays?"""
        return current in slots_to_buy(
            slots, now, self._cheap_hours, PRICE_WINDOW_HOURS, self._price_margin,
            self.hours_of_charge_needed(online), until=self._buy_before(),
            cost=self._buy_cost(), **self._buy_energy(),
        )

    def _dynamic_should_charge(self, online: dict) -> tuple[bool, str | None]:
        """Buy from the grid right now? Returns (yes/no, policy when it matters).

        Three conditions, all of which must hold: this slot is one of the ones
        we mean to spend, the packs are empty enough to be worth filling, and
        not so much sun is expected that we would be paying for what is coming
        free.

        "One we mean to spend" used to be "one of the cheapest four ahead", and
        that bought on whichever of the four came round first - which is the
        dearest of them by construction. `slots_to_buy` narrows the set to the
        cheapest few the packs actually need.
        """
        verdict = self._dynamic_verdict(online)
        self._buy_verdict = verdict
        return verdict["buy"], verdict["policy"]

    def _dynamic_verdict(self, online: dict) -> dict:
        """`_dynamic_should_charge`, with why: what the trace writes down.

        `why` is one of `no_prices`, `not_a_buy_slot`, `minimum` (buying up to
        "minimaal laden"), `day_goal` (buying for the day goal), `pays`,
        `trade_fill`, `latched` (finishing a purchase begun in this slot),
        `goal_done` (the goal's slot, its amount in and the margin not
        wanting it), `sun_enough`,
        `no_ceiling` (the ceiling is 0 - see `ceiling_why`), `topped_up`
        (done for this slot) or `at_ceiling` (no room below the ceiling).
        """
        def verdict(buy, policy, why, ceiling=None, ceiling_why=None, slot=None):
            return {
                "buy": buy, "policy": policy, "why": why, "slot": slot,
                "ceiling": ceiling, "ceiling_why": ceiling_why,
            }

        slots = self._price_forecast()
        if slots is None:
            return verdict(False, POLICY_DYNAMIC_NO_PRICES, "no_prices")
        hour = self._buying_hour_reason(online)
        if hour is None:
            return verdict(False, None, "not_a_buy_slot")
        now = dt_util.utcnow()
        current = slot_at(slots, now)

        ceiling, reason = self._buy_ceiling()
        # Two of the owner's own, both binding (21 October): "minimaal laden",
        # a level the packs are brought up to in the cheapest slots before the
        # coming peak, and the day goal, an amount bought in the day's
        # cheapest slots. Neither asks the margin. Their slots shrink as the
        # packs fill or the amount goes in, so a slot bought on for one of
        # them alone is remembered - or the latch that finishes a purchase
        # would carry it on to the full ceiling.
        key = _slot_key(current) if current is not None else None
        floor_only = key is not None and self._floor_only_slot == key
        on_floor = key is not None and (floor_only or current in self._floor_slots(slots, now))
        in_goal = key is not None and (
            self._goal_only_slot == key or current in self._goal_slots(slots, now)
        )
        why = "trade_fill" if hour == "trade_fill" else "pays"
        if hour == "latched":
            # finishing a purchase: still for whatever it was started for
            why = self._buying_why or "latched"
        if on_floor or in_goal:
            paying = key in self.trade_fill_slots() or self._margin_buys(
                slots, now, current, online
            )
            if paying and why in ("minimum", "day_goal"):
                why = "pays"    # their slot, and one that pays anyway
            if in_goal and self.goal_remaining_kwh() >= GOAL_DONE_KWH:
                # the day's amount is not in yet: at full power, up to "buy at
                # most", until it is
                ceiling = max(ceiling, self._bound_ceiling(100.0))
                if not paying:
                    self._goal_only_slot = key
                    why = "day_goal"
            elif on_floor and (floor_only or not paying):
                # to the minimum, and no further - above it the margin decides,
                # and it did not pick this slot
                ceiling = self._bound_ceiling(self._minimum_target() or self.buy_ceiling_min)
                self._floor_only_slot = key
                why = "minimum"
            elif on_floor:
                ceiling = max(
                    ceiling,
                    self._bound_ceiling(self._minimum_target() or self.buy_ceiling_min),
                )
            elif not paying:
                # the goal is in: it has had its slot, and the margin did not want it
                if self._buying_slot == key:
                    self._buying_slot = None
                self._topped_up_slot = key
                return verdict(False, reason, "goal_done", ceiling, reason, hour)
        on_floor = on_floor or in_goal
        # the plain-threshold fallback, and only there: with a ceiling of its
        # own there is nothing for a bare "is there a lot of sun" to add
        if reason is None and not on_floor and self._sun_is_enough():
            return verdict(False, None, "sun_enough", ceiling, reason, hour)
        if ceiling <= 0:
            # more sun coming than the packs could hold, or a cheaper window
            # later: buying nothing is right - and a purchase begun earlier in
            # this slot no longer owns it. Kept, the latch held the packs at
            # nought for the rest of the slot while the house imported at
            # EUR 0.35 (1 October, 14 minutes at 86 %).
            if current is not None and self._buying_slot == _slot_key(current):
                self._buying_slot = None
            return verdict(False, reason, "no_ceiling", ceiling, reason, hour)
        # Start with more room than the band, then run to the line, then stop
        # for the rest of the slot. The two ends differ on purpose: one line
        # for both is a line a pack resting on it crosses every few ticks.
        key = _slot_key(current)
        if self._topped_up_slot == key:
            return verdict(False, reason, "topped_up", ceiling, reason, hour)
        started = self._buying_slot == key
        if not any(
            self._room_to_buy(s.soc, s.charge_limit, ceiling, started=started) > 0
            for s in online.values()
        ):
            if started:
                self._topped_up_slot = key
            return verdict(False, reason, "at_ceiling", ceiling, reason, hour)
        self._buying_slot = key
        self._buying_why = why
        return verdict(True, POLICY_DYNAMIC_CHARGE, why, ceiling, reason, hour)

    # -- selling to the grid -------------------------------------------------

    def saldering_active(self) -> bool:
        """Is the netting scheme still in force today?"""
        return dt_util.as_local(dt_util.utcnow()).date() < self._saldering_until

    def export_value_now(self, saldering: bool | None = None) -> float | None:
        """What a kilowatt hour fed back earns in this slot, in EUR.

        The energy tax is read per slot as the all-in price less the untaxed
        one - both from the supplier - rather than as a fixed figure, because
        it is exactly what is added back under saldering. None off the direct
        route: a third-party sensor publishes one number and nothing is known
        about its parts.
        """
        current = self.current_price()
        untaxed = self._current_component("untaxed_prices")
        tax = (
            current["price"] - untaxed
            if current is not None and untaxed is not None
            else None
        )
        if saldering is None:
            saldering = self.saldering_active()
        return export_value(
            self._feed_in, self._current_component("market_prices"), tax, saldering
        )

    def _draw_in(self, slot) -> float | None:
        """What the house draws in `slot`, in W: its hour of the day if learned.

        The evening is not the morning. One figure for both - the last hour's
        average - bought a single quarter at noon on 19 October for a peak at
        dinner time that needed four. Never below last night's standby load:
        whatever the hour, the house draws at least that.
        """
        local = dt_util.as_local(slot.start)
        hour = local.hour
        # Saturday and Sunday by their own hours, once those are learned
        weekend = self.draw_profile_weekend.get(hour) if local.weekday() >= 5 else None
        draw = weekend if weekend is not None else self.draw_profile.get(hour, self._house_draw_w)
        if draw is None:
            return None
        floor = (self.base_load or {}).get("w")
        return max(draw, floor) if floor else draw

    def _buy_energy(self) -> dict:
        """What the margin needs to weigh energy: the house per slot, the packs.

        Empty - the old single reference - without a purchase price for the
        packs (no wear to count) or before anything of the house is measured.
        """
        if self._buy_cost() is None or (self._house_draw_w is None and not self.draw_profile):
            return {}
        power = sum(
            snap.rated
            for cfg in self._units
            if (snap := self._unit_snapshot(cfg)).online
        )
        if power <= 0:
            return {}

        def use(slot) -> float:
            draw = self._draw_in(slot) or 0.0
            return draw / 1000.0 * (slot.end - slot.start).total_seconds() / 3600.0

        return {"use": use, "charge_kw": power / 1000.0, "stored": self._deliverable_kwh()}

    def _deliverable_kwh(self) -> float:
        """What the packs can still give the house from what they hold, in kWh:
        above each pack's floor, through the way out."""
        if self._full_charge_minutes <= 0:
            return 0.0
        held = 0.0
        for cfg in self._units:
            unit = self._unit_snapshot(cfg)
            if not unit.online or unit.soc is None:
                continue
            capacity = unit.rated * self._full_charge_minutes / 60000.0
            held += max(unit.soc - self._discharge_floor(unit), 0.0) / 100.0 * capacity
        return held * math.sqrt(self.round_trip())

    def _buy_cost(self):
        """What a kWh bought at a price costs once it is back out of the packs.

        The round trip and the wear on top of the purchase - the same sum a
        sale is held to - so the price margin is what is left over rather
        than a bare price gap. None without a purchase price for the packs:
        then there is no wear to count, and the margin keeps its old meaning.
        """
        if self._battery_price <= 0:
            return None
        wear = self.battery_wear()
        if wear is None:
            return None
        trip = self.round_trip()
        return lambda price: price / trip + wear

    def _pack_energy(self) -> float | None:
        """What the packs hold now, in kWh - None unless every pack is read."""
        if self._full_charge_minutes <= 0:
            return None
        total = 0.0
        for cfg in self._units:
            unit = self._unit_snapshot(cfg)
            if not unit.online or unit.soc is None:
                return None
            total += unit.soc / 100.0 * unit.rated * self._full_charge_minutes / 60000.0
        return total

    def _track_round_trip(self, day: str, elapsed: float) -> None:
        """Count a day's flows through the packs, and close yesterday's.

        In: what was commanded into them - a pack at its charge limit takes
        nothing, so that is not counted. Out: what their AC outputs report.
        The day's change of charge settles the difference, through one leg of
        the default loss (`_close_round_trip`). Measured this way it is the
        house's own round trip - its loads, the packs' upkeep, the low-load
        hours the night measurement found at ~80 % - not a datasheet's.
        """
        run = self._rt_day
        if run is not None and run.get("day") != day:
            self._close_round_trip(run)
            run = None
        if run is None:
            self._rt_day = run = {
                "day": day, "start_kwh": self._pack_energy(),
                "charged_wh": 0.0, "delivered_wh": 0.0, "valid": True,
            }
        if not run["valid"]:
            return
        for cfg in self._units:
            unit = self._unit_snapshot(cfg)
            status = self.unit_status[cfg.name]
            if not unit.online:
                continue
            if status.target < 0 and unit.soc < unit.charge_limit - 0.5:
                run["charged_wh"] += -status.target * elapsed / 3600.0
            power = self._unit_power(cfg.name)
            if power is None:
                # without the packs' own output the day says nothing
                run["valid"] = False
                return
            run["delivered_wh"] += max(power, 0.0) * elapsed / 3600.0

    def _close_round_trip(self, run: dict) -> None:
        end = self._pack_energy()
        start = run.get("start_kwh")
        charged = run["charged_wh"] / 1000.0
        if not run["valid"] or start is None or end is None or charged < ROUND_TRIP_MIN_KWH:
            return
        delivered = run["delivered_wh"] / 1000.0
        stored = end - start
        # what was left in the packs is worth what it will deliver: one leg
        value = (delivered + stored * math.sqrt(ROUND_TRIP)) / charged
        low, high = ROUND_TRIP_BOUNDS
        if not low <= value <= high:
            return
        self.round_trip_history[run["day"]] = {
            "charged_kwh": round(charged, 2),
            "delivered_kwh": round(delivered, 2),
            "stored_kwh": round(stored, 2),
            "round_trip": round(value, 3),
        }
        for old in sorted(self.round_trip_history)[:-BASE_LOAD_HISTORY]:
            del self.round_trip_history[old]

    def round_trip(self) -> float:
        """What a kWh through the packs comes back as: measured, or 0.88.

        The median of the last `ROUND_TRIP_DAYS` measured days, once there
        are `ROUND_TRIP_MIN_DAYS`. Asked for on 1 November: the 12 % was a
        datasheet figure, and the nights had measured 78-98 % one way
        depending on the load.
        """
        days = [r["round_trip"] for _, r in sorted(self.round_trip_history.items())][-ROUND_TRIP_DAYS:]
        if len(days) < ROUND_TRIP_MIN_DAYS:
            return ROUND_TRIP
        return statistics.median(days)

    def battery_wear(self) -> float | None:
        """EUR per kWh through the packs, from what the owner paid for them."""
        return wear_per_kwh(
            self._battery_price, self._battery_cycles, self.usable_capacity_kwh()
        )

    def refill_price(self) -> float | None:
        """What buying a sold kilowatt hour back is expected to cost.

        The mean of the cheapest `cheap_hours` still ahead, which is exactly
        how the buying ranks them - a sale is only worth what the purchase that
        replaces it costs, and that purchase will be made there.
        """
        slots = self._price_forecast()
        if not slots:
            return None
        now = dt_util.utcnow()
        ahead = [s for s in slots_in_window(slots, now, PRICE_WINDOW_HOURS) if s.start > now]
        return cheap_mean(ahead, self._cheap_hours)

    def _refill_context(self, slots) -> dict:
        """What every refill in one pass shares: the sun, the room, the night.

        Built once per decision or plan rather than per slot - the plan asks
        about every quarter of two days, and these read entity states.
        """
        share, _days = self.solar_capture()
        units = [
            self._unit_snapshot(cfg) for cfg in self._units
        ]
        units = [u for u in units if u.online and u.soc is not None]
        per_pack = (
            [u.rated * self._full_charge_minutes / 60.0 / 1000.0 for u in units]
            if self._full_charge_minutes > 0 else []
        )
        room = sum(
            cap * max(u.charge_limit - u.soc, 0.0) / 100.0
            for u, cap in zip(units, per_pack)
        )
        # the most the packs can give the house overnight after a sale: from
        # the sell line down to their floor
        night_room = sum(
            cap * max(self._sell_line(u) - self._discharge_floor(u), 0.0) / 100.0
            for u, cap in zip(units, per_pack)
        )
        remaining = self.solar_remaining()
        tomorrow = self.solar_tomorrow()
        return {
            "share": share,
            "sun_today": None if share is None or remaining is None else remaining * share,
            "sun_tomorrow": None if share is None or tomorrow is None else tomorrow * share,
            "room": room if per_pack else None,
            "night_room": night_room,
            "sold": self.energy_above_sell_line(),
            "draw_w": self._house_draw_w,
            "market": self._component_by_slot("market_prices"),
            "untaxed": self._component_by_slot("untaxed_prices"),
            "slots": slots,
            "values": {},
            "lot": self.fill_lot(slots),
        }

    def _export_value_at(self, slot, ctx) -> float | None:
        """What a kWh fed back in `slot` earns, with saldering as on its day."""
        key = _slot_key(slot)
        tax = slot.price - ctx["untaxed"][key] if key in ctx["untaxed"] else None
        saldering = dt_util.as_local(slot.start).date() < self._saldering_until
        return export_value(self._feed_in, ctx["market"].get(key), tax, saldering)

    def _solar_refill(self, slot, ctx) -> dict | None:
        """How much of a sale in `slot` the sun puts back, and at what price.

        The price is what that sun would otherwise have earned going to the
        grid, over the hours it charges; the share is what it brings beyond
        the room the packs have anyway by sunrise (see `solar_refill_share`).
        None when any of it is unknown - an unmeasured capture share, no
        forecast, no market prices for that day - and then the grid's price
        stands alone, which is how it was before the sun was counted.
        """
        local = dt_util.as_local(slot.start)
        today = dt_util.as_local(dt_util.utcnow()).date()
        day = local.date() if local.hour < SOLAR_REFILL_NOON else local.date() + timedelta(days=1)
        if day == today:
            sun = ctx["sun_today"]
        elif day == today + timedelta(days=1):
            sun = ctx["sun_tomorrow"]
        else:
            return None
        if sun is None or ctx["room"] is None or ctx["draw_w"] is None:
            return None
        if day not in ctx["values"]:
            start, end = SOLAR_REFILL_HOURS
            values = [
                v
                for s in ctx["slots"]
                if dt_util.as_local(s.start).date() == day
                and start <= dt_util.as_local(s.start).hour < end
                for v in [self._export_value_at(s, ctx)]
                if v is not None
            ]
            ctx["values"][day] = sum(values) / len(values) if values else None
        value = ctx["values"][day]
        if value is None:
            return None
        sunrise = dt_util.as_local(slot.end).replace(
            year=day.year, month=day.month, day=day.day,
            hour=SOLAR_REFILL_HOURS[0], minute=0, second=0, microsecond=0,
        )
        hours = max((sunrise - dt_util.as_local(slot.end)).total_seconds() / 3600.0, 0.0)
        night = min(ctx["draw_w"] / 1000.0 * hours, ctx["night_room"])
        # a pack with nothing above its line sells nothing; ask about the
        # first kilowatt hour instead, which is the margin the decision needs
        sold = ctx["sold"] if ctx["sold"] else 0.1
        share = solar_refill_share(sun, ctx["room"] + night, sold)
        return {"share": round(share, 3), "value": value, "sun_kwh": round(sun, 2),
                "room_kwh": round(ctx["room"] + night, 2)}

    def _grid_refill(self, slot, slots) -> float | None:
        """The cheapest `cheap_hours` after `slot` - a kWh cannot be sold and
        bought back in the same slot."""
        ahead = [
            s for s in slots_in_window(slots, slot.start, PRICE_WINDOW_HOURS)
            if s.start > slot.start
        ]
        return cheap_mean(ahead, self._cheap_hours)

    def _refill_for(self, slot, ctx) -> dict:
        grid = self._grid_refill(slot, ctx["slots"])
        solar = self._solar_refill(slot, ctx)
        share = solar["share"] if solar else 0.0
        refill = blended_refill(grid, solar["value"] if solar else None, share)
        # a kWh the fill bought for this sale was refilled before it was sold
        lot = ctx.get("lot")
        if lot and slot.start < lot["until"]:
            refill = lot["price"] if refill is None else min(refill, lot["price"])
        return {"refill": refill, "grid": grid, "solar": solar}

    def trade_verdict(self) -> dict:
        """Every number behind "sell now or not", for the trace and the card.

        `margin` is None whenever any input is unknown, and `why` says which.
        """
        slots = self._price_forecast()
        current = slot_at(slots, dt_util.utcnow()) if slots else None
        refill = (
            self._refill_for(current, self._refill_context(slots))
            if current is not None
            else {"refill": None, "grid": None, "solar": None}
        )
        verdict = {
            "value": self.export_value_now(),
            "refill": refill["refill"],
            "refill_grid": refill["grid"],
            "solar": refill["solar"],
            "wear": self.battery_wear(),
            "lot": self._fill_lot_price(),
            "margin": None,
            "saldering": self.saldering_active(),
            "why": None,
        }
        # the owner's purchase price is the switch: until it is filled in, the
        # cost of a cycle is unknown and nothing is ever sold
        if self._battery_price <= 0:
            verdict["why"] = "no_battery_price"
            return verdict
        for key, why in (
            ("wear", "no_capacity"),
            ("value", "no_export_value"),
            ("refill", "no_refill_price"),
        ):
            if verdict[key] is None:
                verdict["why"] = why
                return verdict
        verdict["margin"] = sell_margin(
            verdict["value"], verdict["refill"], verdict["wear"], self.round_trip()
        )
        if verdict["margin"] < self._trade_margin:
            verdict["why"] = "margin_too_small"
        return verdict

    def _component_by_slot(self, key: str) -> dict[str, float]:
        """A side list the supplier publishes, per slot key, folded like the
        all-in price so the two line up."""
        rows = (self._price_attributes() or {}).get(key)
        if not rows:
            return {}
        slots = parse_forecast({"prices": rows}, dt_util.utcnow())
        if slots and self._price_resolution == RESOLUTION_HOURLY:
            slots = to_hourly(slots)
        return {_slot_key(slot): slot.price for slot in slots or []}

    def sell_forecast(self, slots=None) -> dict[str, float]:
        """Which slots still to come would pay to sell in, with their margin.

        The live decision asked of every slot ahead: the same export value
        (that slot's market price and tax, and saldering as it will be on that
        day), the same refill (the cheapest hours after *that* slot), the same
        wear and threshold. So a slot marked here is one the tick will sell in
        when it arrives - if the packs are then above the sell line, which is
        the one thing no price list can say.

        Empty unless selling could happen at all: trading on or in shadow,
        Dynamic, and a purchase price to weigh the wear with.
        """
        if (
            self.trade_mode == TRADE_OFF
            or self.mode != MODE_DYNAMIC
            or self._battery_price <= 0
        ):
            return {}
        wear = self.battery_wear()
        slots = slots if slots is not None else self._price_forecast()
        if wear is None or not slots:
            return {}
        ctx = self._refill_context(slots)
        now = dt_util.utcnow()
        margins: dict[str, float] = {}
        for slot in slots:
            if slot.end <= now:
                continue
            key = _slot_key(slot)
            value = self._export_value_at(slot, ctx)
            if value is None:
                continue
            refill = self._refill_for(slot, ctx)["refill"]
            if refill is None:
                continue
            margin = sell_margin(value, refill, wear, self.round_trip())
            if margin >= self._trade_margin:
                margins[key] = round(margin, 4)
        return margins

    def goal_done_kwh(self) -> float:
        """What has gone into the packs today, toward the day goal.

        Measured by the charging sensors where they are configured - the sun
        included - and by what was commanded into the packs where they are not.
        """
        if any(cfg.charge_power_sensor for cfg in self._units):
            return self.period_charged_kwh("day")
        today = dt_util.as_local(dt_util.utcnow()).date().isoformat()
        return self._goal_day["wh"] / 1000.0 if self._goal_day.get("day") == today else 0.0

    def goal_remaining_kwh(self) -> float:
        """How much of today's goal is still to go in, in kWh.

        Never more than there is room for below "buy at most" - and what did
        not fit while the goal's slots went by does not come back: the packs
        drawn down in the evening open room, but the slots it would be bought
        in are no longer among the day's cheapest (see `_goal_slots`).
        """
        if self.day_goal_kwh <= 0 or self._full_charge_minutes <= 0:
            return 0.0
        room = 0.0
        for cfg in self._units:
            unit = self._unit_snapshot(cfg)
            if not unit.online or unit.soc is None:
                continue
            top = min(unit.charge_limit, self.buy_ceiling_max)
            room += max(top - unit.soc, 0.0) / 100.0 * unit.rated * self._full_charge_minutes / 60000.0
        return max(min(self.day_goal_kwh - self.goal_done_kwh(), room), 0.0)

    def _charge_kw(self) -> float:
        """What the packs that are online take at full power, in kW."""
        return sum(
            snap.rated for cfg in self._units if (snap := self._unit_snapshot(cfg)).online
        ) / 1000.0

    def _goal_slots(self, slots, now) -> list:
        """The slots still ahead in which the day goal is bought.

        Asked for on 21 October, after #31 bought at 21:45 for an amount the
        packs had had no room for at noon - at EUR 0.343, with tomorrow's
        afternoon cheaper: "het dagdoel kijkt slim". So a slot qualifies on
        two counts, both at the packs' full power:

        * it is among the day's cheapest, ranked over the whole local day,
          past slots included, for the whole goal. What did not go in while
          those went by - the packs were full - is not chased into dearer
          ones that evening;
        * it is among the cheapest of the next 24 hours for what is still to
          go in. Once tomorrow's prices are out, a cheaper afternoon tomorrow
          beats this evening, and today's remainder is let go.
        """
        remaining = self.goal_remaining_kwh()
        power = self._charge_kw()
        if remaining < GOAL_DONE_KWH or not slots or power <= 0:
            return []
        start = dt_util.start_of_local_day(dt_util.as_local(now))
        end = dt_util.start_of_local_day(dt_util.as_local(now) + timedelta(days=1))
        today = slots_between(slots, start, end)
        ahead = [s for s in slots if s.end > now and s.start < now + timedelta(hours=24)]

        def cover(kwh: float, among: list) -> list:
            # whole slots, rounded up: 10 kWh at 7 kW is two hours, not one
            if not among:
                return []
            span = min((s.end - s.start).total_seconds() for s in among) / 3600.0
            return pick_cheapest(among, math.ceil(kwh / power / span - 1e-9) * span)

        day = {_slot_key(s) for s in cover(self.day_goal_kwh, today)}
        soon = {_slot_key(s) for s in cover(remaining, ahead)}
        return [s for s in today if s.end > now and _slot_key(s) in day and _slot_key(s) in soon]

    def _tomorrow_goal_slots(self, slots, now) -> list:
        """The slots tomorrow's day goal will buy in - for the plan (20 December).

        The day goal is bought whatever the margin says, in the day's cheapest
        slots, so once tomorrow's prices are in it is known where that will
        be. The plan did not count it until midnight. On 19 December it so
        kept the packs at 50 % through the evening peak at EUR 0.32 for the
        next day's at 0.39 - and that night the goal bought them up to 93 %
        all the same, so full that on the 20th they ran in the normal hours
        at noon to make room, and stood still again in the evening peak, for
        the 21st. Counted here, tomorrow's peak sees the night's purchase in
        front of it, as it will be. An expectation for the plan only: the
        tick buys in it once tomorrow has begun, through `_goal_slots`.

        Only with tomorrow's whole day of prices: ranked over part of it, the
        cheapest would be a guess.
        """
        goal = self.day_goal_kwh
        power = self._charge_kw()
        if goal < GOAL_DONE_KWH or not slots or power <= 0 or self._full_charge_minutes <= 0:
            return []
        local = dt_util.as_local(now)
        start = dt_util.start_of_local_day(local + timedelta(days=1))
        end = dt_util.start_of_local_day(local + timedelta(days=2))
        tomorrow = slots_between(slots, start, end)
        if not tomorrow:
            return []
        covered = sum((s.end - s.start).total_seconds() for s in tomorrow)
        if covered < (end - start).total_seconds() - 1800:
            return []
        span = min((s.end - s.start).total_seconds() for s in tomorrow) / 3600.0
        return pick_cheapest(tomorrow, math.ceil(goal / power / span - 1e-9) * span)

    def _floor_slots(self, slots, now) -> list:
        """The cheapest slots before the coming peak that reach "minimaal laden".

        Binding, asked for on 19 October and kept a level on 21 October: the
        owner would rather have the packs at their minimum, a few cents a kWh
        notwithstanding, than have the margin decide that topping up does not
        pay. So up to it no margin is asked - only the cheapest slots, as many
        as it takes - and above it the margin decides as before.

        Before the coming peak, not before the end of the day (1 November).
        Aimed at midnight, it bought 12.3 kWh at EUR 0.416 on the evening of
        30 October and 8 at 0.429 the next - after the peak, for the house to
        draw back out overnight at night prices - while on 1 November the
        packs met the EUR 0.49 peak empty. Once the peak has passed, the next
        one is tomorrow's, and the cheapest slots before it are tomorrow's.
        """
        if self.buy_ceiling_min <= 0 or not slots or self._full_charge_minutes <= 0:
            return []
        target = self._minimum_target()
        if target is None:
            return []
        needed = self.hours_of_charge_needed(ceiling=target)
        if not needed:
            return []
        end = self._next_peak_start(slots, now)
        if end is None:
            return []
        # Never in a slot at peak level. 12 November, 07:24: under the minimum
        # inside the morning peak, with the next one at 10:00 and one cheaper
        # quarter between them, it bought the rest in the peak it was in - at
        # EUR 0.418, to give it back to the house the same hour. The minimum
        # is there to go out in a peak; what the slots outside one cannot
        # reach is left unbought.
        line = self._peak_level(slots, now)
        if line is not None:
            slots = [s for s in slots if s.price < line]
        picked = slots_to_buy(
            slots, now, max(self._cheap_hours, needed), PRICE_WINDOW_HOURS, 0.0,
            needed, until=end,
        )
        # Packs waiting to recover from empty give nothing back below their
        # release level, so a purchase that cannot get them there before the
        # peak only locks the money in. 11 December, 21:45: emptied at 21:12,
        # the minimum bought the one quarter before a 22:00 "peak" - 1.7 kWh
        # at EUR 0.371 - which lifted them to 11 %, and the latch held all of
        # it until morning.
        release = self._recovering_release()
        if picked and release is not None:
            reach = self.hours_of_charge_needed(ceiling=release) or 0.0
            have = sum(
                (min(s.end, end) - max(s.start, now)).total_seconds() / 3600.0
                for s in picked
            )
            if have + 1e-6 < reach:
                return []
        return picked

    def _recovering_release(self) -> float | None:
        """The highest release level among packs waiting to recover, if any."""
        levels = [
            self._release_level(unit)
            for cfg in self._units
            if self.recovering.get(cfg.name)
            and (unit := self._unit_snapshot(cfg)).online
        ]
        return max(levels) if levels else None

    def _minimum_target(self) -> float | None:
        """The level "minimaal laden" buys to - None when that gives the peak nothing.

        The minimum is charge for the peak. Two ways a purchase towards it
        can give the peak nothing (12 December):

        - the floor already holds it. With the SoC reserve raised to about
          60 %, the minimum still bought 1.7 kWh "tot het minimum van 25 %" -
          all of it under the reserve, where nothing comes out in any hour.
        - packs that emptied discharge again only from their release level.
          Bought to a minimum under it, the charge stays locked through the
          peak; so the purchase goes to the release level, which is the
          least that lets any of it out.
        """
        level = self.buy_ceiling_min
        if level <= 0:
            return None
        online = [
            unit for unit in (self._unit_snapshot(cfg) for cfg in self._units) if unit.online
        ]
        if online and all(level <= self._discharge_floor(unit) for unit in online):
            return None
        release = self._recovering_release()
        if release is not None:
            level = max(level, release)
        return min(level, 100.0)

    def _dear(self, slots, now) -> list:
        """The dear slots of the window ahead - see `dear_slots`."""
        if self._expensive_hours <= 0 or not slots:
            return []
        return dear_slots(
            slots_in_window(slots, now, PRICE_WINDOW_HOURS), self._expensive_hours,
            PRICE_WINDOW_HOURS,
        )

    def _peak_level(self, slots, now) -> float | None:
        """The price from which a slot is peak, or None when nothing is dear."""
        dear = self._dear(slots, now)
        return self._dear_line(dear) if dear else None

    def _dear_line(self, dear) -> float:
        """From what price a slot counts as part of a peak.

        The dearest hours are a count, and inside a peak the price moves
        quarter by quarter: on 1 November 19:30 at 0.4873 fell just outside
        them while 19:45 at 0.4892 was in, so the peak seemed to start at
        19:45 and the minimum bought the one quarter before it, at peak price.
        Anything within the price margin of the cheapest dear slot is peak.
        """
        return min(s.price for s in dear) - self._price_margin

    def _in_peak(self, slots, now) -> bool:
        """Is the slot we are in at peak level (see `_dear_line`)?"""
        current = slot_at(slots, now)
        if current is None or self._expensive_hours <= 0:
            return False
        dear = self._dear(slots, now)
        return bool(dear) and current.price >= self._dear_line(dear)

    def _minimum_holds(self, online: dict) -> bool:
        """At or under "minimaal laden" before the peak: keep it, do not spend it.

        2 November: at 25 % before the morning peak, the house drew the packs
        under it, the minimum bought them back, the house drew them under it
        again - 8.2 kWh bought between 03:45 and 07:45 at up to EUR 0.47,
        2.1 kWh of it straight through the packs to the house at a loss.
        Before the peak the minimum is kept instead: the house takes those
        quarters from the grid, which is cheaper than through the packs. In
        the peak it goes out, which is what it is for.
        """
        if self.buy_ceiling_min <= 0 or self._full_charge_minutes <= 0:
            return False
        slots = self._price_forecast()
        if not slots:
            return False
        now = dt_util.utcnow()
        peak = self._next_peak_start(slots, now)
        if self._in_peak(slots, now) or peak is None:
            return False
        held = [(s.soc, s.rated) for s in online.values() if s.soc is not None]
        if not held:
            return False
        # packs at their floor have nothing to keep: "leeg" says it better
        # than "houdt het minimum vast" at 5 % (12 November, 21:23). Nor do
        # packs still waiting to recover from empty: from 22:00 on 11 December
        # it said "houdt het minimum van 25 % vast" for six hours at 10-11 %,
        # when what held them was "na leeg".
        if not any(
            self._may_discharge(name, s) for name, s in online.items() if s.soc is not None
        ):
            return False
        level = sum(soc * size for soc, size in held) / sum(size for _, size in held)
        if level > self.buy_ceiling_min:
            return False
        # and not when it comes back cheaper before that peak (see there)
        current = slot_at(slots, now)
        return current is None or not self._cheaper_refill_before(current, peak, slots)

    def _cheaper_refill_before(self, slot, until, slots) -> bool:
        """Can a kWh given out in `slot` be bought back for less before `until`?

        Keeping the charge pays when there is nothing better to do with it
        until the peak. When a slot still to come before that peak puts the
        kWh back for less than this one costs the house - the round trip, the
        wear and the price margin counted - giving it out now and buying it
        back then is the better trade. On 12 November at 18:00 the minimum
        was kept at EUR 0.414 with the night ahead at 0.295, which is 0.40
        back out of the packs; on 9 November it was kept from 21:00 at
        0.47-0.55 before a night at 0.40. The minimum is bought back in the
        cheapest slots before the peak whatever the margin says; above it,
        such a slot clears the margin against the peak by the same sum.
        """
        cost = self._buy_cost() or (lambda price: price / self.round_trip())
        return any(
            slot.start < other.start < until
            and cost(other.price) + self._price_margin <= slot.price
            for other in slots
        )

    def _next_peak_start(self, slots, now):
        """When the next dear stretch begins - not the one we are in.

        `_buy_before` is enough for the margin, which never buys a dear slot
        anyway. The minimum asks no margin, so inside the peak "before the next
        dear slot" would be the slot it is in, at the peak's price. The
        stretch under way - every slot from now on at peak level, see
        `_dear_line` - is skipped; None when no other is in sight.
        """
        if self._expensive_hours <= 0:
            return None
        window = slots_in_window(slots, now, PRICE_WINDOW_HOURS)
        dear = self._dear(slots, now)
        if not dear:
            return None
        keys = {_slot_key(s) for s in dear}
        line = self._dear_line(dear)
        current = slot_at(slots, now)
        edge = current.end if current is not None and current.price >= line else None
        for slot in sorted(window, key=lambda s: s.start):
            if slot.start <= now:
                continue
            if edge is not None and slot.start == edge and slot.price >= line:
                edge = slot.end     # still the stretch we are in
                continue
            edge = None
            if _slot_key(slot) in keys and self._peak_lasts(slots, slot, line):
                return slot.start
        return None

    def _peak_lasts(self, slots, slot, line) -> bool:
        """Does the stretch at peak level from `slot` last an hour or more?

        17 November: with a cheap day ahead, this afternoon and evening at EUR
        0.35-0.39 were the dear part of the 24 hours ahead. The long stretch of
        them ended at 20:30; 20:45 fell a tenth of a cent under the line and
        21:00 alone rose over it again. The minimum, bought "before the next
        peak", took that lone quarter for one, and planned 20:45 at 0.347 - a
        neutral hour, with 0.27-0.34 from 21:30 and a night at 0.21 before the
        next real peak. A quarter or two at peak level is not a peak to buy
        for; the next stretch that lasts is. A stretch that runs past the last
        published price is taken to last.
        """
        ordered = sorted(slots, key=lambda s: s.start)
        index = next((i for i, s in enumerate(ordered) if s.start == slot.start), None)
        if index is None:
            return True
        start, end = ordered[index].start, ordered[index].end
        for nxt in ordered[index + 1:]:
            if nxt.start != end or nxt.price < line:
                return end - start >= PEAK_MIN_DURATION
            end = nxt.end
        return True

    def _forecast_block(self, slots, now) -> dict | None:
        """The forecast as the plan publishes it: the line, the low point, the
        peak it is for, and the slots kept for that peak."""
        holds = self.peak_holds(slots, now)
        forecast = self.soc_forecast(slots, now, holds)
        if forecast is None:
            return None
        rows = forecast["slots"]
        self._remember_expected(rows, now)
        peak = self._peak_run(slots, now)
        empty = next((r for r in rows if r["short"] > GOAL_DONE_KWH), None)
        low = min(rows, key=lambda r: r["soc"]) if rows else None
        # A row's charge is where the walk stands when its slot ends, so
        # that is the moment it is `at`. Drawn and compared at the slot's
        # start it ran a quarter early - six points of charge during a
        # purchase or a sale at full power (found on 13 November).
        step = (rows[0]["slot"].end - rows[0]["slot"].start) if rows else timedelta(minutes=15)
        ends = {_slot_key(s): s.end for s in slots}
        return {
            "soc": [
                {
                    "start": r["slot"].start.isoformat(),
                    "at": r["slot"].end.isoformat(),
                    "soc": r["soc"],
                }
                for r in rows
            ],
            "empty_at": empty["slot"].start.isoformat() if empty else None,
            "short_kwh": round(sum(r["short"] for r in rows), 2),
            "lowest": {
                "start": low["slot"].start.isoformat(),
                "at": low["slot"].end.isoformat(),
                "soc": low["soc"],
            } if low else None,
            "peak": {
                "start": peak[0].start.isoformat(),
                "end": peak[-1].end.isoformat(),
                "price": round(sum(s.price for s in peak) / len(peak), 4),
            } if peak else None,
            "hold_hours": [
                {"start": s.start.isoformat(), "end": s.end.isoformat(), "price": round(s.price, 4)}
                for s in sorted(slots, key=lambda s: s.start) if _slot_key(s) in holds
            ],
            # the packs' own SoC sensors and sizes, so a card can draw what
            # already happened beside what is expected (3 November)
            "soc_entities": [
                {
                    "entity": cfg.soc_sensor,
                    "kwh": round(snap.rated * self._full_charge_minutes / 60000.0, 2),
                }
                for cfg in self._units
                if (snap := self._unit_snapshot(cfg)).online and cfg.soc_sensor
            ],
            # what was expected for the hours gone by, EXPECTED_LEAD_HOURS
            # before each, and the charge now beside what was expected for it
            "expected": [
                {
                    "start": key,
                    "at": (ends.get(key) or datetime.fromisoformat(key) + step).isoformat(),
                    "soc": soc,
                }
                for key, soc in sorted(self.expected_log.items())
                if key <= _slot_key(slot_at(slots, now) or rows[0]["slot"])
            ],
            "expected_lead_hours": EXPECTED_LEAD_HOURS,
            "expected_now": self.expected_now(slots, now),
            "actual_soc": self.actual_soc(),
            "expected_entity": self.expected_entity_id,
            "_holds": holds,
            # per slot, for the assistant's context: what the house draws and
            # what the packs cannot give (6 December)
            "_slots": {
                _slot_key(r["slot"]): (r.get("draw", 0.0), r["short"]) for r in rows
            },
        }

    def _remember_expected(self, rows, now) -> None:
        """Take down each slot's expected charge once, when it comes in range.

        The first time a slot is within EXPECTED_LEAD_HOURS its forecast is
        kept, and never overwritten: what was expected three hours before,
        not what is expected a minute before - which would always be right.
        Kept for EXPECTED_KEEP_HOURS.
        """
        horizon = now + timedelta(hours=EXPECTED_LEAD_HOURS)
        for row in rows:
            if row["slot"].start > horizon:
                break
            self.expected_log.setdefault(_slot_key(row["slot"]), row["soc"])
        oldest = (now - timedelta(hours=EXPECTED_KEEP_HOURS)).astimezone(timezone.utc).isoformat()
        for key in [k for k in self.expected_log if k < oldest]:
            del self.expected_log[key]

    def expected_now(self, slots=None, now=None) -> float | None:
        """The charge expected for this moment, EXPECTED_LEAD_HOURS before.

        What is taken down per slot is the charge at its end; now lies
        between the end of the slot before and the end of this one, so it is
        read off between those two. Without the one before - the first slot
        after an install - this slot's own stands in.
        """
        slots = slots if slots is not None else self._price_forecast()
        now = now or dt_util.utcnow()
        current = slot_at(slots, now) if slots else None
        if current is None:
            return None
        at_end = self.expected_log.get(_slot_key(current))
        if at_end is None:
            return None
        before = slot_at(slots, current.start - timedelta(seconds=1))
        at_start = self.expected_log.get(_slot_key(before)) if before is not None else None
        if at_start is None:
            return at_end
        length = (current.end - current.start).total_seconds()
        part = min(max((now - current.start).total_seconds() / length, 0.0), 1.0) if length else 1.0
        return round(at_start + (at_end - at_start) * part, 1)

    def actual_soc(self) -> float | None:
        """The packs' charge now, weighted by their size."""
        held = [
            (snap.soc, snap.rated) for cfg in self._units
            if (snap := self._unit_snapshot(cfg)).online and snap.soc is not None
            and snap.rated > 0
        ]
        if not held:
            return None
        return round(sum(s * w for s, w in held) / sum(w for _, w in held), 1)

    def _peak_run(self, slots, now) -> list:
        """The slots of the coming peak: the dear stretch `_next_peak_start` finds."""
        start = self._next_peak_start(slots, now)
        if start is None:
            return []
        line = self._dear_line(self._dear(slots, now))
        run, edge = [], start
        for slot in sorted(slots, key=lambda s: s.start):
            if slot.start < start:
                continue
            if slot.start != edge or slot.price < line:
                break
            run.append(slot)
            edge = slot.end
        return run

    def soc_forecast(self, slots, now, holds=frozenset(), *, plan=None) -> dict | None:
        """How full the packs are expected to be, slot by slot, for 24 hours.

        A walk forward from the charge they hold now: the house's draw for
        each hour of the day (`_draw_in`, which is already the house less the
        sun it usually has) comes out of the packs, the plan's buying slots
        put the packs' full power in, its selling slots take it out, and a
        slot in `holds` gives the house nothing - the grid covers it. Losses
        are half the round trip each way. What the packs cannot give once
        they are at their floor is `short`: the house buys it at that slot's
        price.

        Deliberately the plan's own picture and not a promise: the sun beyond
        the usual is left out, so on a bright day the packs end fuller than
        this says. None while the packs' size is unknown.
        """
        if not slots or self._full_charge_minutes <= 0:
            return None
        units = [self._unit_snapshot(cfg) for cfg in self._units]
        units = [u for u in units if u.online]
        if not units:
            return None
        caps = [u.rated * self._full_charge_minutes / 60000.0 for u in units]
        total = sum(caps)
        floor = sum(c * self._discharge_floor(u) / 100.0 for u, c in zip(units, caps))
        energy = sum(
            c * max(u.soc - self._discharge_floor(u), 0.0) / 100.0 for u, c in zip(units, caps)
        )
        top = sum(
            c * max(min(u.charge_limit, self.buy_ceiling_max) - self._discharge_floor(u), 0.0) / 100.0
            for u, c in zip(units, caps)
        )
        power = self._charge_kw()
        leg = math.sqrt(self.round_trip())
        buys, sells = plan or self._planned_flows(slots, now)
        out = []
        for slot in sorted(slots, key=lambda s: s.start):
            if slot.end <= now or slot.start >= now + timedelta(hours=24):
                continue
            hours = (slot.end - max(slot.start, now)).total_seconds() / 3600.0
            key = _slot_key(slot)
            draw = (self._draw_in(slot) or 0.0) / 1000.0 * hours
            given = short = 0.0
            if key in buys:
                energy = min(max(top, energy), energy + power * hours * leg)
            elif key in sells:
                energy = max(energy - power * hours / leg, 0.0)
            elif key in holds:
                pass
            else:
                given = min(draw, energy * leg)
                short = draw - given
                energy -= given / leg
            out.append({
                "slot": slot,
                "soc": round((floor + energy) / total * 100.0, 1),
                "given": given,
                "short": short,
                "draw": draw,
            })
        return {"slots": out, "capacity": total}

    def _planned_flows(self, slots, now) -> tuple[set, set]:
        """The plan's buying and selling slots, as keys, for the forecast."""
        buys = {_slot_key(s) for s in self._buy_slots(slots, now)}
        buys |= {_slot_key(s) for s in self._after_peak_buys(slots, now)}
        sells = set(self.planned_sell_slots(slots, buys)) if self.trade_mode == TRADE_ON else set()
        return buys, sells

    def _after_peak_buys(self, slots, now) -> list:
        """In a peak: the cheap slots the night after it will buy, for the forecast.

        The plan's buying stops at the next dear slot, which inside a peak is
        the next quarter of it, and the ceiling there is "cheaper later" - so
        in the peak the plan buys nothing, rightly, and the forecast walked
        on as if nothing would be bought before the next peak either. On 8
        November it so saw the packs empty in the next morning's peak and kept
        charge back in the evening at EUR 0.50, which the night then bought
        anyway at 0.39. Here the night is ranked as it will be once the peak
        is over: the same cheap slots and margin, up to the next peak, to as
        full as buying may go (the sun's room and "buy at most"). An
        expectation for the forecast only; the tick buys nothing in the peak.
        """
        if not slots or not self._in_peak(slots, now):
            return []
        until = self._next_peak_start(slots, now)
        if until is None:
            return []
        ceiling = self.buy_ceiling_max
        solar = self._solar_headroom_ceiling()
        if solar is not None:
            ceiling = min(ceiling, solar)
        need = self.hours_of_charge_needed(ceiling=max(ceiling, self.buy_ceiling_min))
        line = self._dear_line(self._dear(slots, now))
        return [
            s for s in slots_to_buy(
                slots, now, self._cheap_hours, PRICE_WINDOW_HOURS, self._price_margin,
                need, until=until, cost=self._buy_cost(), **self._buy_energy(),
            )
            if s.price < line
        ]

    def peak_holds(self, slots, now) -> frozenset:
        """Slots before the coming peak in which the packs give the house nothing.

        Asked for on 1 November: the packs carried the house through the
        afternoon at EUR 0.40 and met the EUR 0.49 peak empty. When the
        forecast runs the packs dry inside the coming peak, the cheapest
        slots before it - each at least the price margin below the peak's
        average, so keeping the charge pays - are left to the grid until what
        they keep covers what the peak would go short of. The charge is not
        lost: it goes out in the peak instead. Surplus sun still goes in.
        """
        if self.mode != MODE_DYNAMIC or not slots:
            return frozenset()
        peak = self._peak_run(slots, now)
        if not peak:
            return frozenset()
        flows = self._planned_flows(slots, now)
        forecast = self.soc_forecast(slots, now, plan=flows)
        if forecast is None:
            return frozenset()
        keys = {_slot_key(s) for s in peak}
        short = sum(r["short"] for r in forecast["slots"] if _slot_key(r["slot"]) in keys)
        if short < GOAL_DONE_KWH:
            return frozenset()
        price = sum(s.price for s in peak) / len(peak)
        start = peak[0].start
        # A slot at peak level is the peak, not a slot to keep the charge in
        # for a later one: on 12 November at 07:00, EUR 0.401, it said
        # "bewaart voor de piek van 10:00" - a quarter at 0.415 - with the
        # morning peak starting at 07:15.
        level = self._peak_level(slots, now)
        candidates = sorted(
            (
                r["slot"] for r in forecast["slots"]
                if r["slot"].start < start and r["slot"].price <= price - self._price_margin
                and (level is None or r["slot"].price < level)
                # nor one whose kWh comes back cheaper before the peak
                and not self._cheaper_refill_before(r["slot"], start, slots)
                # a slot it buys in gives the house nothing from the packs anyway
                and _slot_key(r["slot"]) not in flows[0]
            ),
            key=lambda s: (s.price, s.start),
        )
        # One at a time, cheapest first, the forecast walked again each time:
        # what a slot keeps flows on through the slots after it, and a dearer
        # one still before the peak would spend it there instead.
        holds: set = set()
        for slot in candidates:
            if short < GOAL_DONE_KWH:
                break
            # even one the packs would be empty in by then: kept earlier, the
            # charge would otherwise be spent there on its way to the peak
            holds.add(_slot_key(slot))
            forecast = self.soc_forecast(slots, now, frozenset(holds), plan=flows)
            short = sum(r["short"] for r in forecast["slots"] if _slot_key(r["slot"]) in keys)
        return frozenset(holds)

    def _buy_slots(self, slots, now) -> list:
        """The cheap hours the packs still have room for - the plan's buying."""
        chosen = slots_to_buy(
            slots, now, self._cheap_hours, PRICE_WINDOW_HOURS, self._price_margin,
            self.hours_of_charge_needed(), until=self._buy_before(),
            cost=self._buy_cost(), **self._buy_energy(),
        )
        extra = set(self.trade_fill_slots()) | {
            _slot_key(slot)
            for slot in (
                self._floor_slots(slots, now)
                + self._goal_slots(slots, now)
                + self._tomorrow_goal_slots(slots, now)
            )
        }
        if extra:
            keys = {_slot_key(slot) for slot in chosen}
            chosen = sorted(
                chosen + [s for s in slots if _slot_key(s) in extra and _slot_key(s) not in keys
                          and s.end > now],
                key=lambda slot: slot.start,
            )
        return chosen

    def _sell_window_end(self, now):
        """Selling looks ahead to the next midday the sun refills by, no further.

        What is not sold by then is not held for a better evening: the house
        draws it overnight and the sun or the cheap hours refill after, so a
        dearer peak tomorrow night is not something tonight's charge can reach.

        Today's midday only counts when the sun will put something back after
        it. On 26 November, with 0.2 kWh of it to reach the packs, the window
        closed at 12:00: what the night had bought for the sale went out at
        10:15 at EUR 0.52, the evening peak at 0.59 was out of sight, and so
        was everything the house would draw after noon. Asked for the same
        morning: on a day without sun the morning's charge is still there in
        the evening, so the window runs on to the next midday.
        """
        local = dt_util.as_local(now)
        noon = local.replace(hour=SOLAR_REFILL_NOON, minute=0, second=0, microsecond=0)
        if local >= noon or not self._sun_refills_today():
            noon += timedelta(days=1)
        return noon

    def _sun_refills_today(self) -> bool:
        """Will the sun put back an hour's selling at full power today?

        Unknown - no forecast - counts as yes, which is how it was before.
        """
        expected = self.solar_expected()
        if expected is None:
            return True
        return expected >= self._charge_kw()

    def _sale_underway(self, slots) -> bool:
        """Is a sale running, in this slot or on from the one before it?

        A quarter boundary is not a start, so a sale carried over keeps going
        to the line instead of being held to the starting band again.
        """
        current = slot_at(slots, dt_util.utcnow()) if slots else None
        if current is None:
            return False
        previous = slot_at(slots, current.start - timedelta(seconds=1))
        return self._selling_slot in (
            _slot_key(current), _slot_key(previous) if previous is not None else None
        )

    def _hours_to_sell(self, slots=None) -> float | None:
        """How long a sale at full power runs before it stops.

        At full power every pack gives its own maximum, whatever its charge,
        and the sale stops as soon as the first one reaches its line - so it
        is the pack with the least time left that decides, not the total
        above the line. Two packs at 92 % and 72 % over a 70 % line sell for
        as long as the 72 % one lasts. In shadow the packs are taken as shadow
        would have left them.
        """
        if self._full_charge_minutes <= 0:
            return None
        capacity = self.usable_capacity_kwh()
        drawn = (
            self._shadow_sold_kwh / capacity * 100.0
            if self.trade_mode == TRADE_SHADOW and capacity
            else 0.0
        )
        hours = None
        for cfg in self._units:
            unit = self._unit_snapshot(cfg)
            if not unit.online or unit.soc is None or unit.rated <= 0:
                continue
            pack_kwh = unit.rated * self._full_charge_minutes / 60.0 / 1000.0
            points = unit.soc - drawn - self._sell_line(unit)
            # The tick only starts a sale with more than the band above the
            # line; listing one it will not start is how the plan came to show
            # a sale on 8 October with the packs at 72 % over a 70 % line.
            if points <= BUY_CEILING_BAND and not (slots and self._sale_underway(slots)):
                return 0.0
            room = max(points, 0.0) / 100.0 * pack_kwh
            left = room / (unit.rated / 1000.0)
            hours = left if hours is None else min(hours, left)
        return hours

    def planned_sell_slots(self, slots, exclude=frozenset()) -> dict[str, float]:
        """The slots it will actually sell in, with their margin.

        Asked for by the owner on 28 September, after the plan listed the
        whole evening and the packs were empty after three quarters: "zorg
        ervoor dat hij alleen de tijden aangeeft wanneer hij gaat verkopen, net
        als het opladen". So it is chosen the way buying chooses its hours:
        of the slots that pay (`sell_forecast`) up to the next midday, the
        best ones first, as many as it takes until the first pack reaches its
        sell line at full power (see `_hours_to_sell`). The tick sells only in these - so the evening's
        best quarters get the energy rather than the first that clears the
        threshold - and the plan shows only these.

        Re-chosen every tick from the packs as they are: a pack that falls
        behind, or a sale that stops early, simply moves what is left.
        """
        margins = {
            key: margin
            for key, margin in self.sell_forecast(slots).items()
            if key not in exclude
        }
        if not margins:
            return {}
        now = dt_util.utcnow()
        until = self._sell_window_end(now)
        candidates = [
            s for s in slots
            if _slot_key(s) in margins and s.end > now and s.start < until
        ]
        needed = self._hours_to_sell(slots)
        if needed is None:
            return {_slot_key(s): margins[_slot_key(s)] for s in candidates}
        power = self._charge_kw()
        claims = self._house_claims(slots, now, until, exclude)
        if not claims or power <= 0:
            chosen: dict[str, float] = {}
            covered = 0.0
            for slot in sorted(candidates, key=lambda s: (-margins[_slot_key(s)], s.start)):
                if covered >= needed - 1e-9:
                    break
                key = _slot_key(slot)
                chosen[key] = margins[key]
                covered += (slot.end - max(slot.start, now)).total_seconds() / 3600.0
            return chosen
        # 10 November: "is het dan niet handiger dat hij het vasthoudt zodat we
        # hem langzaam door de avond leeg trekken?" A kWh sold earns its export
        # value; kept, it spares the house that hour's whole price. So the
        # sale and the house's own evening are ranked together, best first:
        # the house's hours draw on what sits under the sell line first, and
        # only what they need beyond it is taken from the sale.
        ctx = {
            "market": self._component_by_slot("market_prices"),
            "untaxed": self._component_by_slot("untaxed_prices"),
        }
        offers = []
        for slot in candidates:
            value = self._export_value_at(slot, ctx)
            hours = (slot.end - max(slot.start, now)).total_seconds() / 3600.0
            if value is not None:
                offers.append((value, 0, slot.start, hours * power, slot))
        offers += [(value, 1, start, kwh, None) for value, start, kwh in claims]
        above = needed * power
        below = self._energy_under_sell_line()
        chosen = {}
        taken: dict = {}    # what the house's own claim on a slot took, by start
        owed = 0.0          # of those, what came from above the line
        for value, house, start, kwh, slot in sorted(offers, key=lambda o: (-o[0], o[1], o[2])):
            if above <= 1e-6:
                break
            if house:
                from_below = min(kwh, below)
                below -= from_below
                above -= kwh - from_below
                owed += kwh - from_below
                taken[start] = (from_below, kwh - from_below)
                continue
            key = _slot_key(slot)
            chosen[key] = margins[key]
            # A sale at full power covers the house in its own slot first and
            # sends out the rest: the house's claim on that slot is inside
            # the sale's kWh, not beside them (found on 13 November). What
            # that frees under the line goes to the hours that had to reach
            # above it.
            back_below, back_above = taken.pop(slot.start, (0.0, 0.0))
            below += back_below
            above += back_above - kwh
            owed -= back_above
            moved = min(below, owed)
            below -= moved
            above += moved
            owed -= moved
        return chosen

    def _house_claims(self, slots, now, until, exclude) -> list:
        """The house's own draw until the packs are next refilled, at its price.

        (price, start, kWh) per slot from now: the usual draw for that hour
        of the day, which is already the house less its usual sun. Up to the
        first slot the plan buys in, or the end of the sale window - after a
        refill the evening's charge is not what covers the house.
        """
        refill = min(
            (s.start for s in slots if _slot_key(s) in exclude and s.start >= now),
            default=until,
        )
        out = []
        for slot in slots:
            if slot.end <= now or slot.start >= min(refill, until):
                continue
            draw = self._draw_in(slot)
            if not draw:
                continue
            hours = (slot.end - max(slot.start, now)).total_seconds() / 3600.0
            out.append((slot.price, slot.start, draw / 1000.0 * hours))
        return out

    def _energy_under_sell_line(self) -> float:
        """kWh between the sell line and the packs' floor: the house's anyway."""
        if self._full_charge_minutes <= 0:
            return 0.0
        total = 0.0
        for cfg in self._units:
            unit = self._unit_snapshot(cfg)
            if not unit.online or unit.soc is None:
                continue
            capacity = unit.rated * self._full_charge_minutes / 60000.0
            top = min(unit.soc, self._sell_line(unit))
            total += max(top - self._discharge_floor(unit), 0.0) / 100.0 * capacity
        return total

    def energy_above_sell_line(self) -> float | None:
        """kWh the packs hold above where selling stops, right now."""
        if self._full_charge_minutes <= 0:
            return None
        total = 0.0
        seen = False
        for cfg in self._units:
            unit = self._unit_snapshot(cfg)
            if not unit.online or unit.soc is None:
                continue
            seen = True
            capacity = unit.rated * self._full_charge_minutes / 60.0 / 1000.0
            total += max(unit.soc - self._sell_line(unit), 0.0) / 100.0 * capacity
        return round(total, 2) if seen else None

    def _sell_line(self, unit: UnitState) -> float:
        """How far selling may take this pack: the higher of its own floor
        (limit and reserve) and the owner's sell floor."""
        return max(self._discharge_floor(unit), self.sell_floor)

    def _trade_should_sell(self, online: dict) -> bool:
        """Sell to the grid this tick? Decided the same in shadow as when on.

        Every pack must be above its sell line: selling stops as soon as one
        reaches it rather than draining the fuller one further, which is the
        careful reading of a floor. Started with more room than the band and
        run to the line itself, then not restarted in that slot - the same
        hysteresis as buying, for the same reason: a pack resting on a line
        reads either side of it.
        """
        self.last_trade_verdict = None
        if self.trade_mode == TRADE_OFF or self.mode != MODE_DYNAMIC or not online:
            return False
        slots = self._price_forecast()
        current = slot_at(slots, dt_util.utcnow()) if slots else None
        if current is None:
            return False
        verdict = self.last_trade_verdict = self.trade_verdict()
        if verdict["why"] is not None:
            return False
        key = _slot_key(current)
        if self._sold_out_slot == key:
            return False
        # a sale running on from the slot before carries on to the line: the
        # band is for starting, and a quarter boundary is not a start
        started = self._sale_underway(slots)
        # shadow judges the packs as they would be had it really sold
        drawn = 0.0
        capacity = self.usable_capacity_kwh()
        if self.trade_mode == TRADE_SHADOW and capacity:
            drawn = self._shadow_sold_kwh / capacity * 100.0
        room = min(s.soc - drawn - self._sell_line(s) for s in online.values())
        if room <= (0.0 if started else BUY_CEILING_BAND):
            if started:
                self._sold_out_slot = key
            verdict["why"] = "at_sell_floor"
            return False
        # only in the slots chosen for it - the best of the evening, as many
        # as the packs can fill - and never in one earmarked for buying
        buying = {_slot_key(s) for s in self._buy_slots(slots, dt_util.utcnow())}
        if key not in self.planned_sell_slots(slots, buying):
            # it pays, but a better quarter still to come gets the energy
            verdict["why"] = "later"
            return False
        self._selling_slot = key
        return True

    def minutes_to_full(self) -> int | None:
        """How long a fast charge would take from right now, in minutes.

        None when the empty-to-full time has not been measured yet, or when no
        unit is reachable. Guessing a duration would be worse than admitting we
        cannot say: the whole point is to arrive full at a particular moment.

        The packs charge in parallel, so the answer is the slowest one, not the
        sum. Snapshots fresh rather than reusing the last tick, so the estimate
        is available while the coordinator is switched off too.
        """
        if self._full_charge_minutes <= 0:
            return None

        longest: float | None = None
        for cfg in self._units:
            unit = self._unit_snapshot(cfg)
            if not unit.online:
                continue
            missing = max(unit.charge_limit - unit.soc, 0.0)
            longest = max(longest or 0.0, missing / 100.0 * self._full_charge_minutes)
        if longest is None:
            return None
        return int(round(longest))

    async def async_set_dry_run(self, value: bool) -> None:
        """Switch between watching and acting.

        Going live is the dangerous direction, so it is logged at warning level:
        a month-old shadow install that quietly starts commanding packs is
        exactly the surprise this whole mode exists to avoid.

        Going back the other way is not free either. "Stop commanding" leaves
        the packs holding whatever they were last told, indefinitely - there is
        no watchdog on the device (gotcha 1). So hand them back first, exactly
        as the kill-switch does, and only then stop writing. Someone reaching
        for this switch to make it stop expects it to stop.

        Only on a deliberate flip: at startup dry run is simply the state, and
        writing a revert on the way up would be commanding packs this mode
        exists never to touch.
        """
        if value and not self.dry_run:
            await self._revert_all_to_self()
        self.dry_run = value
        if value:
            _LOGGER.warning(
                "Battery Management is in DRY RUN: it will decide but command "
                "nothing (the packs have been handed back first)"
            )
        else:
            _LOGGER.warning(
                "Battery Management is now LIVE and will command the packs "
                "(%d commands were suppressed while in dry run)",
                self.suppressed_commands,
            )
        await self._store.async_save(self._state_to_save())
        self._notify()
        if self.enabled:
            await self._async_tick(dt_util.utcnow())

    async def async_set_mode(self, mode: str) -> None:
        """Switch strategy. Grid-zero still runs underneath every mode."""
        if mode not in self.available_modes:
            raise ValueError(f"unknown mode: {mode}")
        self.mode = mode
        # do not wait for a tick to say what is missing, and do not leave the
        # warning up once the mode has moved on
        self._sync_external_issue(
            mode == MODE_EXTERNAL and self._external_target()[0] is None
        )
        await self._store.async_save(self._state_to_save())
        self._notify()
        if self.enabled:
            await self._async_tick(dt_util.utcnow())

    async def async_set_buy_ceiling(self, *, low=None, high=None) -> None:
        """Bound the computed buy-up-to ceiling by hand.

        The calculation leans on the solar forecast, and a site whose forecast
        reads half the real production would otherwise buy far too much. Both
        ends are adjustable live rather than through a reload, because this is
        the number you tune while watching what actually happened.
        """
        if low is not None:
            self.buy_ceiling_min = max(0.0, min(100.0, float(low)))
        if high is not None:
            self.buy_ceiling_max = max(0.0, min(100.0, float(high)))
        await self._store.async_save(self._state_to_save())
        self._notify()
        if self.enabled:
            await self._async_tick(dt_util.utcnow())

    async def async_set_trade_mode(self, option: str) -> None:
        """Off, shadow or on. Takes effect on the next tick."""
        if option not in TRADE_MODES:
            raise ValueError(f"unknown trade mode {option!r}")
        self.trade_mode = option
        self._selling_slot = self._sold_out_slot = None
        await self._store.async_save(self._state_to_save())
        self._notify()
        if self.enabled:
            await self._async_tick(dt_util.utcnow())

    async def async_set_day_goal(self, value: float) -> None:
        """How much to put into the packs each day, in kWh. 0 is off."""
        self.day_goal_kwh = max(0.0, float(value))
        await self._store.async_save(self._state_to_save())
        self._notify()
        if self.enabled:
            await self._async_tick(dt_util.utcnow())

    async def async_set_sell_floor(self, value: float) -> None:
        """How far selling may empty the packs, in percent."""
        self.sell_floor = max(0.0, min(100.0, float(value)))
        await self._store.async_save(self._state_to_save())
        self._notify()
        if self.enabled:
            await self._async_tick(dt_util.utcnow())

    def _bound_ceiling(self, ceiling: float) -> float:
        """Apply the user's floor and ceiling; the floor never wins outright."""
        low = min(self.buy_ceiling_min, self.buy_ceiling_max)
        return max(low, min(ceiling, self.buy_ceiling_max))

    async def async_set_soc_reserve(self, value: float) -> None:
        """Set the reserve floor (%). Applies in every mode."""
        self.soc_reserve = max(0.0, min(100.0, float(value)))
        await self._store.async_save(self._state_to_save())
        self._notify()
        if self.enabled:
            await self._async_tick(dt_util.utcnow())

    # -- shadow simulation ---------------------------------------------------
    def _other_controller_power(self) -> float | None:
        """What the packs are doing right now, signed (+ = discharging).

        Prefers a measured sensor when one is configured. Otherwise reads back
        the target and flow entities we would have written to - whoever is in
        charge writes there, so their command is visible without any extra
        configuration. It is a command rather than a measurement, so it is only
        as accurate as the packs are obedient; a measured sensor is better where
        one exists.
        """
        if self._battery_power_sensor:
            return self._read_float(self._battery_power_sensor)

        total = 0.0
        seen = False
        for cfg in self._units:
            watts = self._read_float(cfg.target_number)
            if watts is None:
                continue
            state = self.hass.states.get(cfg.flow_select)
            flow = state.state if state is not None else None
            if flow not in (FLOW_CHARGE, FLOW_DISCHARGE):
                continue
            total += watts if flow == FLOW_DISCHARGE else -watts
            seen = True
        return total if seen else None

    def _shadow_grid(self, real_grid: float) -> tuple[float, float | None]:
        """The meter as it would read if *we* were in charge.

        Returns (grid to regulate against, the other controller's power). Falls
        back to the real meter when the other controller cannot be observed -
        a wrong simulation would be worse than an honest one that admits the
        loop is open.
        """
        other = self._other_controller_power()
        if other is None:
            return real_grid, None
        net_demand = real_grid + other
        return net_demand - self.setpoint, other

    def _mode_options(self, entity_id: str) -> list[str] | None:
        state = self.hass.states.get(entity_id)
        options = state.attributes.get("options") if state is not None else None
        if isinstance(options, (list, tuple)) and options:
            return [str(o) for o in options]
        return None

    @callback
    def _check_hand_back(self) -> None:
        """Warn when a unit is told to return to a mode it cannot accept.

        Found the hard way: one pack has no P1 meter of its own, so its firmware
        offers no self-consumption at all. Setting that as its hand-back means
        the safe revert is silently refused - and per gotcha 1 the pack then
        keeps its last instruction forever. Dry run never surfaces it, because
        nothing is ever written.
        """
        for cfg in self._units:
            issue_id = f"{self.entry.entry_id}_hand_back_{cfg.name}"
            options = self._mode_options(cfg.mode_select)
            broken = bool(cfg.mode_safe and options and cfg.mode_safe not in options)
            # `.get(name)` and not `.get(name, False)`: with the default, a
            # freshly started coordinator compares False to False on the first
            # pass and takes the shortcut, so `async_delete_issue` is never
            # reached. An issue raised in an earlier run then outlives the fix
            # forever - the primary site carried a dismissed warning for a week
            # after its hand-back had been corrected. None means "not looked at
            # yet in this run", which is never equal to either outcome, so the
            # first pass always reconciles.
            if broken == self._hand_back_issues.get(cfg.name):
                continue
            self._hand_back_issues[cfg.name] = broken
            if broken:
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    issue_id,
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="hand_back_impossible",
                    translation_placeholders={
                        "unit": cfg.name,
                        "mode": cfg.mode_safe,
                        "options": ", ".join(options or []),
                    },
                )
            else:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    def _check_writes(self, online: dict) -> None:
        """Notice a pack that has stopped taking orders.

        The writes are fire-and-forget: `_svc_select` and `_svc_number` call
        with `blocking=False`, so a service call that fails raises inside a
        task nobody awaits and the tick never hears about it. Combine that
        with gotcha 1 - the packs have no watchdog - and a silently refused
        command leaves the device running its previous instruction for as long
        as it takes somebody to notice, while the setpoint, the status and the
        per-unit sensor all look perfectly healthy.

        The readback is the only witness there is, and it was already being
        measured for the trace without anyone acting on it.

        Measured as "how long since this pack last showed us anything we sent",
        deliberately, and not as the age of the currently outstanding command.
        The obvious version times the pending write - and misses the failure
        completely, because the setpoint moves every tick, so each new value
        restarts the clock. A pack ignoring every single order would have
        looked healthy forever.
        """
        issue_id = f"{self.entry.entry_id}_writes_not_acknowledged"
        # Dry run writes nothing, so nothing can ever be acknowledged and every
        # unit would look stuck. Suppressed commands are counted elsewhere;
        # that is the shadow run's own proof of life.
        if self.dry_run:
            self.write_stalled = {}
        else:
            now = dt_util.utcnow()
            for cfg in self._units:
                if cfg.name not in online:
                    continue
                readback = self._read_float(cfg.target_number)
                if readback is None:
                    continue
                recent = self._command_recent.get(cfg.name) or ()
                if any(abs(abs(readback) - value) <= 1 for value in recent):
                    self._last_ack_at[cfg.name] = now
            limit = self._interval * UNACKED_TICKS
            self.write_stalled = {
                name: round(waited, 1)
                for name in online
                if (seen := self._last_ack_at.get(name)) is not None
                and (waited := (now - seen).total_seconds()) > limit
            }
        if self.write_stalled:
            # not an exception: the loop keeps regulating the packs that do
            # answer, which is better than stopping because one of them sulks
            self.status = "degraded"
        if bool(self.write_stalled) == self._write_issue_active:
            return
        self._write_issue_active = bool(self.write_stalled)
        if self.write_stalled:
            _LOGGER.warning(
                "no acknowledgement from %s after %.0f s; the pack is still "
                "running whatever it last accepted",
                ", ".join(sorted(self.write_stalled)),
                min(self.write_stalled.values()),
            )
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="write_not_acknowledged",
                translation_placeholders={
                    "units": ", ".join(sorted(self.write_stalled)),
                    "seconds": str(int(min(self.write_stalled.values()))),
                },
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    @callback
    def _sync_external_issue(self, waiting: bool) -> None:
        """Tell the user *what to install*, not just that nothing is arriving.

        "External plan went quiet" is accurate and useless on its own: the mode
        needs an optimiser feeding `set_setpoint`, and nobody guesses that from
        a sensor state. A repair issue puts it where Home Assistant already
        collects things that need attention, and clears itself the moment a
        plan arrives.
        """
        if waiting == self._external_issue_active:
            return  # only on a transition: no registry churn four times a minute
        self._external_issue_active = waiting

        issue_id = f"{self.entry.entry_id}_external_no_plan"
        if waiting:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="external_no_plan",
                translation_placeholders={
                    "timeout": str(int(self._external_timeout)),
                },
                learn_more_url=(
                    "https://github.com/Mischa323/ha-battery-management"
                    "#external-plan-emhass"
                ),
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    def external_plan_age(self) -> float | None:
        """Seconds since the last external setpoint, or None if never."""
        if self.external_setpoint_at is None:
            return None
        return (dt_util.utcnow() - self.external_setpoint_at).total_seconds()

    def _external_target(self) -> tuple[float | None, str]:
        """The external plan's setpoint, if it is still fresh enough to trust.

        A plan that stops arriving must hand control back rather than freeze the
        packs on its last instruction. The packs have no watchdog of their own,
        so this is it.
        """
        age = self.external_plan_age()
        if self.external_setpoint is None or age is None:
            return None, POLICY_EXTERNAL_STALE
        if age > self._external_timeout * 60:
            return None, POLICY_EXTERNAL_STALE
        return self.external_setpoint, POLICY_EXTERNAL

    def diagnostics(self) -> dict:
        """Everything needed to explain this coordinator's behaviour."""
        return {
            "settings": {
                "grid_sensor": self._grid_sensor,
                "bias_w": self._bias,
                "deadband_w": self._deadband,
                "kp": self._kp,
                "kp_return": self._kp_return,
                "interval_s": self._interval,
                "min_output_w": self._min_output,
                "unit_max_w": self._unit_ceiling,
                "fast_charge_hold": self._fast_charge_hold,
                "full_charge_minutes": self._full_charge_minutes,
                "price_source": self._price_source,
                "price_sensor": self._price_sensor,
                "price_resolution": self._price_resolution,
                "cheap_hours": self._cheap_hours,
                "price_margin": self._price_margin,
                "charge_below_soc": self._charge_below_soc,
                "solar_forecast_sensors": self._solar_forecast_sensors,
                "solar_produced_sensor": self._solar_produced_sensor,
                "solar_forecast_max": self._solar_forecast_max,
                "expensive_hours": self._expensive_hours,
                "fill_before_dear_day": self._fill_before_dear_day,
                "discharge_recovery": self._discharge_recovery,
                "phase_sensors": self._phase_sensors,
                "phase_limit_amps": self._phase_amps,
                "phase_voltage": self._phase_volts,
                "phase_margin_percent": self._phase_margin,
                "phase_detect": self._phase_detect,
                "phase_redetect_on_restart": self._phase_redetect,
                "phase_probe_seconds": self._probe_seconds,
                "phase_manual": self._phase_manual,
            },
            "state": {
                # dry run first: every other number means something different
                # depending on whether any of it actually reached the packs
                "dry_run": self.dry_run,
                "suppressed_commands": self.suppressed_commands,
                "enabled": self.enabled,
                "mode": self.mode,
                "available_modes": self.available_modes,
                "fast_charge": self.fast_charge,
                "fast_charge_holding": self.fast_charge_holding,
                "setpoint_w": round(self.setpoint),
                "status": self.status,
                "active_policy": self.active_policy,
                "soc_reserve": self.soc_reserve,
                "minutes_to_full": self.minutes_to_full(),
                "minutes_to_full_at_current_rate": (
                    self.minutes_to_full_at_current_rate()
                ),
                "solar_remaining_kwh": self.solar_remaining(),
                "solar_breakdown": self.solar_breakdown(),
                "usable_capacity_kwh": self.usable_capacity_kwh(),
                "base_load_w": (self.base_load or {}).get("w"),
                "single_pack": self.single_pack,
                "single_pack_carrying": self._single_leader,
                "solar_headroom_ceiling_soc": self._solar_headroom_ceiling(),
                # what share of the sun history says reaches the packs, and how
                # many measured days that rests on. None means the ceiling is
                # still reserving room for the whole forecast.
                "solar_capture_share": self.solar_capture()[0],
                "solar_capture_days": self.solar_capture()[1],
                "buy_ceiling_min": self.buy_ceiling_min,
                "buy_ceiling_max": self.buy_ceiling_max,
                "day_goal_kwh": self.day_goal_kwh,
                "day_goal_done_kwh": round(self.goal_done_kwh(), 2),
                "external_setpoint_w": self.external_setpoint,
                "external_plan_age_s": self.external_plan_age(),
                "external_timeout_min": self._external_timeout,
                "prices_fetched_at": self.prices_fetched_at,
                "prices_error": self.prices_error,
                "gas_price_slots": len(
                    (self._price_attributes() or {}).get("gas_prices", [])
                ),
                "gas_error": (self._price_attributes() or {}).get("gas_error"),
                "price_slots": len((self._price_attributes() or {}).get("prices", [])),
                "current_price": self.current_price(),
                # how many hours of grid charging the packs still want, which
                # is what decides how many of the cheap hours get spent
                "hours_of_charge_needed": self.hours_of_charge_needed(),
                "buying_slot": self._buying_slot,
                "price_history": dict(self.price_history),
                "last_tick": self.last_tick.isoformat() if self.last_tick else None,
                # how fresh the number the loop actually regulates on was, and
                # the limit it is held to; both here so a support download can
                # answer "was the meter alive" without the trace
                "grid_age_s": self._grid_age(),
                "grid_max_age_s": self._grid_max_age,
                # units whose last command the device never showed back
                "write_stalled": self.write_stalled,
                "charged_kwh": round(self.charged_wh / 1000.0, 3),
                "charged_from_grid_kwh": round(self.charged_grid_wh / 1000.0, 3),
                "periods": {
                    name: {
                        "key": self.periods[name]["key"],
                        "charged_kwh": self.period_charged_kwh(name),
                        "from_grid_kwh": self.period_charged_kwh(name, grid=True),
                        "history": self.period_history(name),
                    }
                    for name in PERIODS
                },
                "counts_charge_energy": self.counts_charge_energy,
                # selling and savings: the settings, the last verdict and the
                # money, so "why did it (not) sell" is answerable from a download
                "trading": {
                    "mode": self.trade_mode,
                    "sell_floor": self.sell_floor,
                    "feed_in": {
                        "basis": self._feed_in.basis,
                        "fixed": self._feed_in.fixed,
                        "correction": self._feed_in.correction,
                    },
                    "saldering_until": self._saldering_until.isoformat(),
                    "saldering": self.saldering_active(),
                    "battery_price": self._battery_price,
                    "battery_cycles": self._battery_cycles,
                    "trade_margin": self._trade_margin,
                    "wear_eur_kwh": self.battery_wear(),
                    "last_verdict": self.last_trade_verdict,
                    "selling": self.trade_selling,
                    "would_sell": self.trade_would_sell,
                    "shadow_sold_kwh": round(self._shadow_sold_kwh, 3),
                    "house_draw_profile_w": {
                        str(h): round(w) for h, w in sorted(self.draw_profile.items())
                    },
                    "house_draw_profile_weekend_w": {
                        str(h): round(w) for h, w in sorted(self.draw_profile_weekend.items())
                    },
                    # what a kWh through the packs comes back as, and the days
                    # it was measured on
                    "round_trip": round(self.round_trip(), 3),
                    "round_trip_history": dict(sorted(self.round_trip_history.items())),
                    "round_trip_today": self._rt_day,
                    # the last thing the owner was told, and what is not repeated
                    "last_alert": self.last_alert,
                    "alerted": dict(self._alerted),
                    "house_draw_w": (
                        None if self._house_draw_w is None else round(self._house_draw_w)
                    ),
                    "solar_tomorrow_sensors": self._tomorrow_sensors(),
                    "solar_tomorrow_kwh": self.solar_tomorrow(),
                },
                "money": self.money_total_attributes(),
                # the fuse protection, including the evidence behind each
                # placement - a probe that guessed wrong is only findable here
                "phase_protection": self.phase_report() if self.phase_protection else None,
                "fuse_headroom_amps": self.fuse_headroom_amps(),
            },
            "units": [
                {
                    "name": cfg.name,
                    "entities": {
                        "mode_select": cfg.mode_select,
                        "flow_select": cfg.flow_select,
                        "target_number": cfg.target_number,
                        "soc_sensor": cfg.soc_sensor,
                        "charge_limit": cfg.charge_limit,
                        "discharge_limit": cfg.discharge_limit,
                        "power_sensor": cfg.power_sensor,
                    },
                    "modes": {
                        "control": cfg.mode_control,
                        # None means: command 0 and leave the mode alone
                        "safe": cfg.mode_safe,
                        # a defaulted value looks identical to a chosen one,
                        # which is how a wrong hand-back stayed invisible in an
                        # entry that predates the mode step
                        "explicitly_set": cfg.modes_configured,
                        "select_offers": self._mode_options(cfg.mode_select),
                    },
                    "recovering": self.recovering[cfg.name],
                    "phase": self._phase_shown(self.unit_phase.get(cfg.name)),
                    "phase_source": self.phase_source(cfg.name),
                    "status": {
                        "online": self.unit_status[cfg.name].online,
                        "soc": self.unit_status[cfg.name].soc,
                        "target_w": self.unit_status[cfg.name].target,
                        "flow": self.unit_status[cfg.name].flow,
                    },
                }
                for cfg in self._units
            ],
            "recent_ticks": list(self.tick_log),
            # a trace nobody notices has stopped is worse than none, so
            # the counters travel with the download that would be used to
            # ask for it
            "trace": self._trace.summary() if self._trace else None,
        }

    def _log_tick(
        self,
        grid,
        error,
        sp,
        flow,
        alloc,
        online,
        observed_grid=None,
        other_power=None,
        bounds=None,
    ) -> None:
        """One row per tick, to the diagnostics ring *and* to the trace file.

        Recorded in dry run too - that is the entire point of dry run.

        The rule for what goes in: every number the loop read, every bound it
        applied, and the reason it settled on the setpoint it did. Anything
        left out is a question that will need a code change to answer, and the
        questions have all been about days that already scrolled away.
        """
        bounds = bounds or {}
        legs = self.phase_power() or {}
        cfg_by_name_all = {u.name: u for u in self._units}
        price = self.current_price()
        verdict, self._buy_verdict = self._buy_verdict, None
        self._last_buy_why = (verdict or {}).get("why")
        row = {
            "at": dt_util.utcnow().isoformat(),
            # what it is doing, in a sentence - the first thing to read on a
            # row, before the numbers that explain it
            "doing": self._doing(
                sum(alloc.values()) * (-1 if flow == FLOW_CHARGE else 1), verdict
            ),
            "grid_w": round(grid),
            # how old the number we just regulated on actually was
            "grid_age_s": self._state_age(self._grid_sensor),
            "grid_changed_s": self._state_age(self._grid_sensor, "last_changed"),
            # the one that separates "the meter died holding 100 W" from "the
            # house really is drawing a steady 100 W" - the other two were
            # identical in all 5917 rows of the first real trace, so neither
            # of them can tell you that
            "grid_reported_s": self._state_age(self._grid_sensor, "last_reported"),
            # which run wrote this row. Two coordinators commanding the
            # same packs would otherwise be invisible in the file, and a
            # reload that leaves the old one running is exactly the sort
            # of thing that shows up as an unexplained extra tick.
            "run": self._run_id,
            # what the meter really said, and what the other controller was
            # doing - both needed to check the reconstruction afterwards
            "observed_grid_w": (
                round(observed_grid) if observed_grid is not None else None
            ),
            "other_controller_w": (
                round(other_power) if other_power is not None else None
            ),
            "error_w": round(error),
            "setpoint_w": round(sp),
            # what this hour costs and whether it was ranked cheap/dear/normal -
            # recorded so a trace answers "what price did it buy at" on its own,
            # instead of the price chart having to be cross-checked by hand
            # against the tick times after the fact.
            "price_eur_kwh": (price or {}).get("price"),
            "price_role": (price or {}).get("role"),
            # the exchange price of the same slot, which is what export is
            # settled against. Next to the all-in price above it answers the
            # other half of the question: what a kWh sent back was worth while
            # a kWh bought cost `price_eur_kwh`. Only the direct supplier route
            # publishes it; a third-party sensor gives one number and this
            # column stays empty.
            "market_price_eur_kwh": self.current_market_price(),
            # selling: what was decided, and on what numbers. Written in shadow
            # too - that column is the whole point of shadow.
            "trade_mode": self.trade_mode,
            "trade_selling": self.trade_selling,
            "trade_would_sell": self.trade_would_sell,
            "export_value_eur_kwh": (self.last_trade_verdict or {}).get("value"),
            "refill_eur_kwh": (self.last_trade_verdict or {}).get("refill"),
            # how much of that refill is the sun's, 0 to 1 - empty while the
            # sun cannot be counted (see `_solar_refill`)
            "refill_solar_share": ((self.last_trade_verdict or {}).get("solar") or {}).get("share"),
            "sell_margin_eur_kwh": (
                None
                if (self.last_trade_verdict or {}).get("margin") is None
                else round(self.last_trade_verdict["margin"], 4)
            ),
            "trade_why": (self.last_trade_verdict or {}).get("why"),
            **self._buy_columns(verdict, price),
            # cumulative kWh produced today, if a solar sensor is configured -
            # the diff between two rows is the only reading that can settle
            # "was that solar" without guessing from grid_w alone.
            "solar_produced_today_kwh": (
                self._read_float(self._solar_produced_sensor)
                if self._solar_produced_sensor
                else None
            ),
            "mode": self.mode,
            "policy": self.active_policy,
            "status": self.status,
            "flow": flow,
            "dry_run": self.dry_run,
            "phases_w": {str(leg): round(w) for leg, w in legs.items()},
            # The schema, because a column can change *meaning* without
            # changing its name, and then nothing rotates and nobody notices.
            # v1 wrote target_w unsigned with the direction in `flow`, which
            # read as "these packs never charged" to anyone summing it.
            "schema": 2,
            "units": {
                name: {
                    # signed like every other power figure here and like the
                    # Setpoint sensor: + discharging, - charging
                    "target_w": (
                        alloc.get(name, 0)
                        if flow != FLOW_CHARGE
                        else -alloc.get(name, 0)
                    ),
                    "target_magnitude_w": alloc.get(name, 0),
                    "soc": online[name].soc,
                    # what the pack itself says it is doing. Never used for
                    # control (gotcha 2), but it is the only way to see how far
                    # behind our command the hardware actually runs.
                    "actual_w": self._unit_power(name),
                    # last_reported, not the default last_updated: gotcha 8
                    # showed last_updated only moves when the value does, so a
                    # pack holding a steady output or SoC reads as "stale" when
                    # it is simply not changing. last_reported is bumped on
                    # every poll, changed or not, so it actually answers
                    # "is this pack still talking to us".
                    "actual_age_s": self._state_age(
                        getattr(cfg_by_name_all.get(name), "power_sensor", None),
                        "last_reported",
                    ),
                    "soc_age_s": self._state_age(
                        getattr(cfg_by_name_all.get(name), "soc_sensor", None),
                        "last_reported",
                    ),
                    # what the device holds, and how long it took to hold it
                    "readback_w": self._read_float(
                        getattr(cfg_by_name_all.get(name), "target_number", None)
                    ),
                    "ack_s": (
                        self._check_ack(cfg_by_name_all[name])
                        if name in cfg_by_name_all
                        else None
                    ),
                    "phase": self._phase_shown(self.unit_phase.get(name)),
                    "recovering": self.recovering.get(name),
                }
                for name in online
            },
            "offline": [u.name for u in self._units if u.name not in online],
            # watts round to whole numbers; the gain does not - it is 0.25 or
            # 0.5, and rounding it as if it were a wattage logged both as "0"
            # for a whole day, which is worse than not logging it
            **{
                k: (
                    round(v, 3)
                    if k == "gain" and isinstance(v, float)
                    else round(v) if isinstance(v, float) else v
                )
                for k, v in bounds.items()
                if k != "unit_cap_w"
            },
        }
        self.tick_log.append(row)
        self._trace_tick(row, bounds.get("unit_cap_w") or {})

    def _state_age(self, entity_id: str | None, attr: str = "last_updated"):
        """Seconds since this entity last published, or last actually moved.

        How stale the inputs are is half of "what is going wrong" and it was
        not recorded at all. The P1 meter should be a second or two old; the
        packs publish in bursts 10-30 s apart (gotcha 2). A tick that regulated
        on a 40 s old meter reading explains itself once this is in the row.

        Both stamps, because one alone cannot be read. Home Assistant does not
        always rewrite a state that has not changed, so a large `last_updated`
        age means either "nothing arrived" or "the value held steady" - and
        those are opposite conclusions about the meter. The first real day of
        this showed a state of charge apparently 46 minutes stale, which was
        simply a pack sitting on 38 %.

        That idea did not survive contact with the data. Across 5917 real ticks
        `last_updated` and `last_changed` were identical in *every single row*,
        because this meter only ever publishes when the value moves - so the
        two-stamp comparison answers nothing and anyone trusting it is reading
        noise. `last_reported` is the stamp that does answer it: Home Assistant
        bumps it on every write, changed or not. That is what the staleness
        guard measures against, and it is recorded here too so the distinction
        is finally visible in the trace rather than assumed.
        """
        state = self.hass.states.get(entity_id) if entity_id else None
        stamp = getattr(state, attr, None) if state else None
        if stamp is None:
            return None
        try:
            return round((dt_util.utcnow() - stamp).total_seconds(), 1)
        except TypeError:
            return None

    @property
    def counts_charge_energy(self) -> bool:
        """Whether anything is actually being counted.

        No pack with a charging-power sensor means no measurement, and the two
        energy sensors say "unavailable" rather than nought. Zero is a claim
        about the packs; this is a fact about the configuration, and a graph
        flat on the floor should not be able to mean either one.
        """
        return any(u.charge_power_sensor for u in self._units)

    def _restore_periods(self, stored) -> None:
        """Bring the running periods back, keys and all.

        The keys are restored **before the first tick**, so `_roll_periods` has
        something to compare against. Without them that tick finds no period,
        treats the current one as brand new and silently starts it again - on a
        site that reboots weekly the monthly figure would never cover more than
        a few days.

        An entry written before the split into three carries a flat month at
        the top level. It is read as the month here, so an install that has
        been counting does not lose what it had.
        """
        saved = (stored or {}).get("periods") or {}
        if not saved and stored and stored.get("month_key"):
            saved = {
                PERIOD_MONTH: {
                    "key": stored.get("month_key"),
                    "charged_wh": stored.get("month_charged_wh") or 0.0,
                    "grid_wh": stored.get("month_charged_grid_wh") or 0.0,
                    "history": stored.get("month_history") or {},
                }
            }
        for name, state in self.periods.items():
            entry = saved.get(name)
            if not isinstance(entry, dict):
                continue
            if entry.get("key"):
                state["key"] = str(entry["key"])
            for field in (
                "charged_wh", "grid_wh", "produced_wh", "produced_room_wh", *MONEY_FIELDS
            ):
                if entry.get(field) is not None:
                    state[field] = float(entry[field])
            for key, figures in (entry.get("history") or {}).items():
                if isinstance(figures, dict):
                    state["history"][key] = {
                        "charged_kwh": float(figures.get("charged_kwh") or 0.0),
                        "grid_kwh": float(figures.get("grid_kwh") or 0.0),
                        # absent on every day recorded before production was
                        # measured; those days simply do not count towards the
                        # share rather than counting as a day of no sun
                        "produced_kwh": float(figures.get("produced_kwh") or 0.0),
                        # None on every day closed before room was measured:
                        # those days cannot say what a pack with room takes
                        "produced_room_kwh": (
                            None if figures.get("produced_room_kwh") is None
                            else float(figures["produced_room_kwh"])
                        ),
                        # absent on days closed before the money was counted,
                        # which then read as nought hours counted, not as
                        # nought saved
                        **{
                            field: float(figures.get(field) or 0.0)
                            for field in MONEY_FIELDS
                        },
                    }

    def _roll_periods(self) -> None:
        """Close whichever periods have ended and start the next ones at nought.

        Checked against the clock every tick rather than scheduled. A boundary
        crossed while Home Assistant was down is then still honoured on the
        first tick back, which a timer firing at midnight cannot promise - and a
        figure that quietly keeps running because nobody was awake for the
        changeover is worse than no figure at all. A week of downtime closes the
        day, the week and the month in one go, each with what it had.

        **Local periods.** "The start of the day" is midnight where the house
        is, not in UTC, and for half of Europe those are different days. This
        repo has been caught by exactly that once already: the price chart
        sliced ISO strings instead of parsing them and labelled midnight 22:00.

        The tick straddling a boundary is credited whole to the new period.
        Splitting fifteen seconds of energy across two months would be
        arithmetic nobody will ever read, and the error is bounded by one tick.
        """
        local = dt_util.now()
        for name, state in self.periods.items():
            key = _period_key(name, local)
            if key == state["key"]:
                continue
            if state["key"] is not None:
                # what the period closed on, kept as kWh because that is what
                # it will be read as - nothing downstream needs watt-hour
                # resolution on a figure that no longer moves
                state["history"][state["key"]] = {
                    "charged_kwh": round(state["charged_wh"] / 1000.0, 3),
                    "grid_kwh": round(state["grid_wh"] / 1000.0, 3),
                    "produced_kwh": round(state["produced_wh"] / 1000.0, 3),
                    "produced_room_kwh": (
                        None if state["produced_room_wh"] is None
                        else round(state["produced_room_wh"] / 1000.0, 3)
                    ),
                    **{field: round(state[field], 4) for field in MONEY_FIELDS},
                }
                for old in sorted(state["history"])[: -PERIOD_HISTORY[name]]:
                    del state["history"][old]
            state["key"] = key
            state["charged_wh"] = 0.0
            state["grid_wh"] = 0.0
            state["produced_wh"] = 0.0
            state["produced_room_wh"] = 0.0
            for field in MONEY_FIELDS:
                state[field] = 0.0

    def period_started_at(self, name: str):
        """When the period in progress began, as local midnight.

        Home Assistant needs this to record a resetting total correctly: it is
        what tells the statistics engine that a drop to nought is a new period
        and not a meter that has been replaced.
        """
        key = self.periods[name]["key"]
        if not key:
            return None
        if name == PERIOD_DAY:
            start = date.fromisoformat(key)
        elif name == PERIOD_WEEK:
            # ISO weeks, so the year in the key is the ISO year and can differ
            # from the calendar one across New Year - which is exactly why it
            # is parsed back the same way it was written rather than by hand
            iso_year, iso_week = key.split("-W")
            start = date.fromisocalendar(int(iso_year), int(iso_week), 1)
        else:
            year, month = (int(part) for part in key.split("-"))
            start = date(year, month, 1)
        return dt_util.start_of_local_day(start)

    def period_charged_kwh(self, name: str, grid: bool = False) -> float:
        """What went into the packs this period, or the bought half of it."""
        state = self.periods[name]
        return round(state["grid_wh" if grid else "charged_wh"] / 1000.0, 3)

    def period_history(self, name: str) -> dict:
        """The periods that have closed, oldest first, with all three figures.

        The sun share is published rather than left to be subtracted, because
        the subtraction is the one thing a reader gets backwards.
        """
        return {
            key: {
                # the money rides on its own sensors; this dict is the energy
                **{k: v for k, v in figures.items() if k not in MONEY_FIELDS},
                "solar_kwh": round(
                    max(figures["charged_kwh"] - figures["grid_kwh"], 0.0), 3
                ),
            }
            for key, figures in sorted(self.periods[name]["history"].items())
        }

    def period_solar_kwh(self, name: str) -> float:
        """The sun's share of this period: the remainder, never a second count.

        Two independent counters would drift apart within a day, and then the
        split would be a split of something that is not the whole.
        """
        return round(
            max(
                self.period_charged_kwh(name) - self.period_charged_kwh(name, grid=True),
                0.0,
            ),
            3,
        )

    def period_attributes(self, name: str) -> dict:
        """What the period's total sensor publishes alongside its state.

        Built here rather than in `sensor.py` so the *shape* can be pinned by
        the stubbed test run. The entity platforms need a real Home Assistant,
        which cannot be installed on the maintainer's machine, so anything
        living only in `sensor.py` is checked in CI and nowhere else - and a
        renamed key then passes locally and fails on push. That is exactly how
        `month` survived being renamed to `period`/`key`.
        """
        return {
            "period": name,
            "key": self.periods[name]["key"],
            "history": self.period_history(name),
        }

    # The month keeps named accessors because the diagnostics, the tests and
    # the older sensors all speak of it directly. They are views on `periods`,
    # not a second copy - two copies of a running total drift within a day.
    @property
    def month_key(self):
        return self.periods[PERIOD_MONTH]["key"]

    @month_key.setter
    def month_key(self, value):
        self.periods[PERIOD_MONTH]["key"] = value

    @property
    def month_charged_wh(self) -> float:
        return self.periods[PERIOD_MONTH]["charged_wh"]

    @month_charged_wh.setter
    def month_charged_wh(self, value: float) -> None:
        self.periods[PERIOD_MONTH]["charged_wh"] = value

    @property
    def month_charged_grid_wh(self) -> float:
        return self.periods[PERIOD_MONTH]["grid_wh"]

    @month_charged_grid_wh.setter
    def month_charged_grid_wh(self, value: float) -> None:
        self.periods[PERIOD_MONTH]["grid_wh"] = value

    @property
    def month_history(self) -> dict:
        return self.periods[PERIOD_MONTH]["history"]

    @month_history.setter
    def month_history(self, value: dict) -> None:
        self.periods[PERIOD_MONTH]["history"] = value

    @property
    def month_started_at(self):
        return self.period_started_at(PERIOD_MONTH)

    def _accumulate_charge(self, grid: float | None) -> None:
        """Advance the two energy counters by one tick.

        How much went into the packs, and how much of it came off the meter
        rather than off the roof. The split is marginal attribution, and it is
        exact rather than a convention: while the packs draw Y W and the meter
        reads X W of import, the house without them would have been at X - Y,
        so min(X, Y) was bought and the rest came out of the surplus. Export
        means all of it was sun.

        Runs whether or not we are steering. The question is how the packs got
        charged, not who ordered it - during a shadow run the site's own
        automations are driving and the energy is just as real.

        Three ways to count nothing rather than count wrongly:

        * A pack whose sensor cannot be read contributes 0. That under-reports
          a pack that dropped off Modbus, which is the safe direction; holding
          its last value forward would invent kilowatt-hours it may never have
          stored.
        * No readable meter means no attribution is possible. The total is not
          advanced either - crediting it all to the sun because the meter is
          unreadable is exactly the flattering guess to avoid.
        * A gap far longer than a tick is not a late tick, it is an outage.
          Multiplying the power read *now* by two hours of downtime would
          manufacture energy, so past MAX_ENERGY_GAP_INTERVALS we admit we do
          not know and count nothing.
        """
        # Before the early returns below, not after: a month must turn over on
        # its own boundary even across a tick that counts nothing - an outage,
        # an unreadable meter, or simply no charging power sensor configured.
        self._roll_periods()
        self._accumulate_solar()

        now = time.time()
        previous, self._charged_at = self._charged_at, now
        if previous is None or grid is None:
            return
        elapsed = now - previous
        if elapsed <= 0 or elapsed > self._interval * MAX_ENERGY_GAP_INTERVALS:
            return

        # What was commanded into the packs, for "buy at least" when no
        # charging sensor is configured - the counters above count nothing
        # rather than guess, but the floor needs *some* figure, or with none
        # it would buy to the top every day.
        commanded = sum(
            max(-self.unit_status[cfg.name].target, 0)
            for cfg in self._units
            if self.unit_status[cfg.name].online
        )
        day = dt_util.as_local(dt_util.utcnow()).date().isoformat()
        if self._goal_day.get("day") != day:
            self._goal_day = {"day": day, "wh": 0.0}
        self._goal_day["wh"] += commanded * elapsed / 3600.0
        self._track_fill_lot(commanded, elapsed)
        self._track_round_trip(day, elapsed)

        charging = 0.0
        seen = False
        for cfg in self._units:
            if not cfg.charge_power_sensor:
                continue
            value = self._read_float(cfg.charge_power_sensor)
            if value is None:
                continue
            seen = True
            # the sensor reports charging as a positive number; anything
            # negative is a discharge leaking through and is not charge
            charging += max(value, 0.0)
        if not seen:
            return

        hours = elapsed / 3600.0
        total = charging * hours
        bought = min(charging, max(grid, 0.0)) * hours
        self.charged_wh += total
        self.charged_grid_wh += bought
        for state in self.periods.values():
            state["charged_wh"] += total
            state["grid_wh"] += bought

    def _accumulate_money(self, grid: float | None) -> None:
        """What the packs saved this tick, and what selling earned.

        Saved is a counterfactual on the meter: the same house without packs
        would have drawn `grid + packs` (packs signed + discharging), and the
        difference in what the two cost is the saving. Import is valued at the
        all-in price, export at what the contract pays for it - twice, once
        with the energy tax back under saldering and once without, so a
        payback time can be read on either footing whatever today's is.

        The pack power is the measured one where a sensor exists and the
        command read back from the packs otherwise - whoever gave it, so a
        shadow run is counted on the packs' real work too. Like the charge
        counters it counts nothing rather than guess: no meter, no price, no
        export value, no pack power, or a gap that was an outage.

        The elapsed interval ran under the *previous* tick's command, so that
        is the one the selling figures are credited to - which is why this
        runs at the top of the tick, before a new decision is made.
        """
        # taken and cleared in one go: the decision further down this tick sets
        # them again if it is reached, and a tick that returns early - switched
        # off, fast charge, no meter - must not leave last tick's sale standing
        selling, would_sell, sell_w = (
            self.trade_selling, self.trade_would_sell, self._trade_sell_w
        )
        self.trade_selling = self.trade_would_sell = False
        self._trade_sell_w = 0.0

        now = time.time()
        previous, self._money_at = self._money_at, now
        self._track_house_draw(grid, now)
        self._track_base_load(grid, now)
        if previous is None or grid is None:
            return
        elapsed = now - previous
        if elapsed <= 0 or elapsed > self._interval * MAX_ENERGY_GAP_INTERVALS:
            return
        current = self.current_price()
        packs = self._other_controller_power()
        if current is None or packs is None:
            return
        values = {
            "saved_eur": self.export_value_now(saldering=True),
            "saved_after_eur": self.export_value_now(saldering=False),
        }
        if None in values.values():
            return
        hours = elapsed / 3600.0
        price = current["price"]
        without = grid + packs
        figures = {
            field: grid_cost(without, price, value, hours) - grid_cost(grid, price, value, hours)
            for field, value in values.items()
        }
        figures["saved_actual_eur"] = figures[
            "saved_eur" if self.saldering_active() else "saved_after_eur"
        ]
        figures["counted_h"] = hours
        # the Anker app's way: every kWh out of the packs at the price of the
        # moment, the cost of charging them left out (10 November)
        given = max(packs, 0.0) * hours / 1000.0
        figures["discharged_kwh"] = given
        figures["gross_eur"] = given * price
        margin = (self.last_trade_verdict or {}).get("margin")
        live = self.enabled and not self.dry_run
        if margin is not None and selling and live:
            # the export, not the pack output: whatever covered the house
            # would have covered it under grid-zero too
            kwh = max(-grid, 0.0) * hours / 1000.0
            figures["traded_kwh"] = kwh
            figures["traded_eur"] = kwh * margin
            if self._fill_lot:
                self._fill_lot["sold"] = self._fill_lot.get("sold", 0.0) + kwh
        elif margin is not None and (would_sell or selling):
            # what full output would have sent out past the house's own draw
            kwh = max(sell_w - max(without, 0.0), 0.0) * hours / 1000.0
            figures["shadow_kwh"] = kwh
            figures["shadow_eur"] = kwh * margin
            self._shadow_sold_kwh += kwh
        if self.money_since is None:
            self.money_since = dt_util.now().date().isoformat()
        for field, amount in figures.items():
            self.money[field] += amount
            for state in self.periods.values():
                state[field] += amount

    def _track_house_draw(self, grid: float | None, now: float) -> None:
        """Follow what the house draws when the sun is not covering it.

        Meter plus packs is the house less the sun; only positive readings
        count, so a sunny afternoon does not drag it towards nought. An hour's
        time constant: slow enough that a kettle does not move it, quick
        enough that the evening's figure is the evening's.
        """
        previous, self._house_draw_at = self._house_draw_at, now
        packs = self._other_controller_power() if grid is not None else None
        self._house_now_w = None
        if packs is None:
            return
        house = grid + packs
        self._house_now_w = house
        # what the house itself draws: the airco or the car is not the house,
        # and an evening of either would teach every evening to expect it
        house -= self.big_load_w()
        if house <= 0:
            return
        if self._house_draw_w is None or previous is None:
            self._house_draw_w = house
            return
        weight = min(max(now - previous, 0.0) / 3600.0, 1.0)
        self._house_draw_w += weight * (house - self._house_draw_w)
        # And per hour of the day, slowly: each hour is seen for an hour a
        # day, so three hours of observation is three days of memory.
        local = dt_util.as_local(dt_util.utcnow())
        profile = self.draw_profile_weekend if local.weekday() >= 5 else self.draw_profile
        known = profile.get(local.hour)
        if known is None:
            profile[local.hour] = house
        else:
            slow = min(max(now - previous, 0.0) / (3 * 3600.0), 1.0)
            profile[local.hour] = known + slow * (house - known)

    def _track_base_load(self, grid: float | None, now: float) -> None:
        """Measure tonight's standby load, and report it once the night is over.

        Meter plus packs, like the house draw, in five-minute averages; the
        lowest steady one is the night's figure. Closed on the first tick past
        the window, whatever happened in between - a restart across 05:00
        still reports the night it had measured.
        """
        previous, self._base_load_at = self._base_load_at, now
        local = dt_util.as_local(dt_util.utcnow())
        start, end = BASE_LOAD_HOURS
        if not start <= local.hour < end:
            self._close_night()
            return
        night = local.date().isoformat()
        if self._night is not None and self._night.get("night") != night:
            self._close_night()
        if self._night is None:
            self._night = {
                "night": night, "seconds": 0.0, "wh": 0.0, "buckets": 0,
                "lowest_w": None, "lowest_at": None,
                "bucket_s": 0.0, "bucket_wh": 0.0, "bucket_from": None,
                "packs_low": None, "packs_high": None,
            }
        if previous is None:
            return
        elapsed = now - previous
        if elapsed <= 0 or elapsed > self._interval * MAX_ENERGY_GAP_INTERVALS:
            return
        self._track_pack_drain(self._night, elapsed)
        packs = self._other_controller_power() if grid is not None else None
        if packs is None:
            return
        # the standby measurement is of the house, not of an airco left on
        house = grid + packs - self.big_load_w()
        tonight = self._night
        tonight["seconds"] += elapsed
        tonight["wh"] += house * elapsed / 3600.0
        if tonight["bucket_from"] is None:
            # the reading covers the interval just gone, so it starts there
            began = local - timedelta(seconds=elapsed)
            tonight["bucket_from"] = began.strftime("%H:%M")
            tonight["packs_low"] = tonight["packs_high"] = packs
        tonight["bucket_s"] += elapsed
        tonight["bucket_wh"] += house * elapsed / 3600.0
        tonight["packs_low"] = min(tonight["packs_low"], packs)
        tonight["packs_high"] = max(tonight["packs_high"], packs)
        if tonight["bucket_s"] < BASE_LOAD_BUCKET:
            return
        average = tonight["bucket_wh"] * 3600.0 / tonight["bucket_s"]
        steady = tonight["packs_high"] - tonight["packs_low"] <= BASE_LOAD_STEADY_W
        # a negative house is a meter and a pack sensor disagreeing, not a
        # house giving power back at 03:00
        if steady and average >= 0:
            tonight["buckets"] += 1
            if tonight["lowest_w"] is None or average < tonight["lowest_w"]:
                tonight["lowest_w"] = average
                tonight["lowest_at"] = tonight["bucket_from"]
        tonight.update(bucket_s=0.0, bucket_wh=0.0, bucket_from=None)

    def _track_pack_drain(self, tonight: dict, elapsed: float) -> None:
        """What the packs delivered tonight, and how far their charge fell.

        The two differ by what the packs lose on the way - conversion and
        their own upkeep - and that is the number "one pack at low load" is
        meant to improve, so each night is kept with whether it was on. A
        night with any charging in it measures nothing: the SoC is then
        moving both ways.
        """
        drain = tonight.setdefault(
            "drain",
            {"valid": True, "delivered_wh": 0.0, "start": {}, "end": {}, "kwh": {}, "modes": []},
        )
        if not drain["valid"] or self._full_charge_minutes <= 0:
            return
        readings = {}
        for cfg in self._units:
            unit = self._unit_snapshot(cfg)
            power = self._unit_power(cfg.name)
            if not unit.online or unit.soc is None or power is None:
                # a reading missing for a tick is skipped, not held against
                # the night: the cloud drops a value now and then
                return
            if self.unit_status[cfg.name].target < 0:
                drain["valid"] = False
                return
            readings[cfg.name] = (unit, power)
        for name, (unit, power) in readings.items():
            drain["start"].setdefault(name, unit.soc)
            drain["end"][name] = unit.soc
            drain["kwh"][name] = unit.rated * self._full_charge_minutes / 60000.0
            drain["delivered_wh"] += max(power, 0.0) * elapsed / 3600.0
        mode = "one_pack" if self.single_pack else "both"
        if mode not in drain["modes"]:
            drain["modes"].append(mode)

    def _close_pack_drain(self, tonight: dict) -> None:
        drain = tonight.get("drain")
        if not drain or not drain["valid"] or not drain["start"]:
            return
        drained = sum(
            max(drain["start"][name] - drain["end"][name], 0.0) / 100.0 * drain["kwh"][name]
            for name in drain["start"]
        )
        if drained < PACK_DRAIN_MIN_KWH:
            return
        delivered = drain["delivered_wh"] / 1000.0
        modes = drain["modes"]
        self.pack_drain_history[tonight["night"]] = {
            "delivered_kwh": round(delivered, 2),
            "drained_kwh": round(drained, 2),
            "efficiency": round(delivered / drained, 3),
            "mode": modes[0] if len(modes) == 1 else "mixed",
        }
        for night in sorted(self.pack_drain_history)[:-BASE_LOAD_HISTORY]:
            del self.pack_drain_history[night]

    def _close_night(self) -> None:
        tonight, self._night = self._night, None
        if tonight is not None:
            self._close_pack_drain(tonight)
        if (
            tonight is None
            or tonight["lowest_w"] is None
            or tonight["buckets"] < BASE_LOAD_MIN_BUCKETS
        ):
            return
        self.base_load = {
            "night": tonight["night"],
            "w": round(tonight["lowest_w"]),
            "at": tonight["lowest_at"],
            "average_w": round(tonight["wh"] * 3600.0 / tonight["seconds"]),
        }
        self.base_load_history[tonight["night"]] = self.base_load["w"]
        for night in sorted(self.base_load_history)[:-BASE_LOAD_HISTORY]:
            del self.base_load_history[night]

    def _restore_base_load(self, stored) -> None:
        """Measurements, so restored whatever their age, like the totals."""
        stored = stored or {}
        if isinstance(stored.get("base_load"), dict):
            self.base_load = dict(stored["base_load"])
        for night, watts in (stored.get("base_load_history") or {}).items():
            if watts is not None:
                self.base_load_history[str(night)] = int(watts)
        if isinstance(stored.get("night"), dict) and "night" in stored["night"]:
            self._night = dict(stored["night"])
        # a choice, like the trade mode: restored whether or not it is on
        if stored.get("single_pack") is not None:
            self.single_pack = bool(stored["single_pack"])
        if stored.get("feed_big_loads") is not None:
            self.feed_big_loads = bool(stored["feed_big_loads"])
        # "floor_day" is what #31 called it, when the goal was the floor
        counted = stored.get("goal_day") or stored.get("floor_day")
        if isinstance(counted, dict) and "day" in counted:
            self._goal_day = {
                "day": str(counted["day"]),
                "wh": float(counted.get("wh") or 0.0),
            }
        if stored.get("day_goal_kwh") is not None:
            self.day_goal_kwh = max(0.0, float(stored["day_goal_kwh"]))
        self.ai_advice_live = bool(stored.get("ai_advice_live", False))
        advice = stored.get("advice")
        if isinstance(advice, dict) and isinstance(advice.get("values"), dict):
            self._advice = advice
            self._expire_advice()
        for key, soc in (stored.get("expected_log") or {}).items():
            if soc is not None:
                self.expected_log[str(key)] = float(soc)
        lot = stored.get("fill_lot")
        if isinstance(lot, dict) and lot.get("until"):
            self._fill_lot = {
                "until": str(lot["until"]),
                "kwh": float(lot.get("kwh") or 0.0),
                "eur": float(lot.get("eur") or 0.0),
                "sold": float(lot.get("sold") or 0.0),
            }
        for key, profile in (
            ("draw_profile", self.draw_profile),
            ("draw_profile_weekend", self.draw_profile_weekend),
        ):
            for hour, watts in (stored.get(key) or {}).items():
                # a measurement, like the nights: restored whatever its age
                if watts is not None and str(hour).isdigit() and 0 <= int(hour) < 24:
                    profile[int(hour)] = float(watts)
        if isinstance(stored.get("rt_day"), dict) and "day" in stored["rt_day"]:
            self._rt_day = dict(stored["rt_day"])
        for day, record in (stored.get("round_trip_history") or {}).items():
            if isinstance(record, dict) and record.get("round_trip") is not None:
                self.round_trip_history[str(day)] = dict(record)
        for night, record in (stored.get("pack_drain_history") or {}).items():
            if isinstance(record, dict) and record.get("efficiency") is not None:
                self.pack_drain_history[str(night)] = dict(record)

    def single_pack_attributes(self) -> dict:
        """The switch's case for itself: pack efficiency with and without it."""
        nights = [self.pack_drain_history[n] for n in sorted(self.pack_drain_history)]

        def average(mode: str) -> float | None:
            values = [n["efficiency"] for n in nights if n["mode"] == mode]
            return round(sum(values) / len(values) * 100.0, 1) if values else None

        return {
            "below_w": SINGLE_PACK_BELOW_W,
            "carrying": self._single_leader if self.single_pack and self._single_engaged else None,
            "efficiency_one_pack_pct": average("one_pack"),
            "nights_one_pack": sum(1 for n in nights if n["mode"] == "one_pack"),
            "efficiency_both_pct": average("both"),
            "nights_both": sum(1 for n in nights if n["mode"] == "both"),
            "history": dict(sorted(self.pack_drain_history.items())),
        }

    def big_load_w(self) -> float:
        """What the big consumers draw now, in W - 0 for any that cannot be read.

        A sensor in kW is taken as such: a car charger's integration often
        publishes 7.4, and 7.4 W of airco would be a curious thing to plan for.
        """
        total = 0.0
        for entity_id in self._big_loads:
            value = self._read_float(entity_id)
            if value is None or value <= 0:
                continue
            state = self.hass.states.get(entity_id)
            unit = str((getattr(state, "attributes", None) or {}).get("unit_of_measurement") or "")
            total += value * 1000.0 if unit.lower() == "kw" else value
        return total

    async def async_set_feed_big_loads(self, value: bool) -> None:
        """Whether the packs cover the big consumers, or the grid does."""
        self.feed_big_loads = bool(value)
        self._save_state()
        self._notify()

    async def async_set_single_pack(self, value: bool) -> None:
        self.single_pack = bool(value)
        self._single_leader = None
        self._single_engaged = True
        self._save_state()
        self._notify()

    def _one_pack_at_low_load(self, demand: float, weights: dict, umax: dict) -> dict:
        """Hand a low discharge to the fullest pack alone, when the owner asks.

        Returns the weights `_distribute` is to split on: unchanged, or with
        every pack but one at nought. Unchanged whenever one pack cannot do
        it - a single pack eligible, a demand over the line, or the chosen
        pack's own ceiling (the fuse, most often) below the demand.
        """
        if not self.single_pack:
            return weights
        eligible = [n for n, w in weights.items() if w > 0]
        if len(eligible) < 2:
            return weights
        if demand > SINGLE_PACK_BELOW_W:
            self._single_engaged = False
        elif demand < SINGLE_PACK_BELOW_W * MIN_OUTPUT_RELEASE:
            self._single_engaged = True
        if not self._single_engaged:
            return weights
        fullest = max(eligible, key=lambda n: (weights[n], str(n)))
        leader = self._single_leader
        if leader not in eligible or weights[fullest] - weights[leader] >= SINGLE_PACK_SWAP_POINTS:
            leader = fullest
        if umax.get(leader, 0) < demand:
            return weights
        self._single_leader = leader
        return {n: (w if n == leader else 0.0) for n, w in weights.items()}

    def base_load_attributes(self) -> dict:
        """Last night's standby load, the nights before it, and tonight so far."""
        last = self.base_load or {}
        history = dict(sorted(self.base_load_history.items()))
        week = list(history.values())[-7:]
        tonight = self._night or {}
        start, end = BASE_LOAD_HOURS
        return {
            "night": last.get("night"),
            "lowest_at": last.get("at"),
            "night_average_w": last.get("average_w"),
            "average_7_nights_w": round(sum(week) / len(week)) if week else None,
            # what that much standing load comes to over a year
            "per_year_kwh": round(last["w"] * 8.76) if last.get("w") is not None else None,
            "window": f"{start:02d}:00-{end:02d}:00",
            "tonight_lowest_w": (
                None if tonight.get("lowest_w") is None else round(tonight["lowest_w"])
            ),
            "history": history,
        }

    def money_attributes(self, name: str) -> dict:
        """One period's money, beside the total since counting began.

        Built here rather than in `sensor.py` so its shape is pinned by the
        stubbed run - see `period_attributes`.
        """
        state = self.periods[name]
        return {
            "period": name,
            "key": state["key"],
            **{field: round(state[field], 4) for field in MONEY_FIELDS},
            "total": {field: round(value, 4) for field, value in self.money.items()},
            "since": self.money_since,
            "saldering": self.saldering_active(),
            "history": {
                key: {field: figures.get(field, 0.0) for field in MONEY_FIELDS}
                for key, figures in sorted(state["history"].items())
            },
        }

    def period_saved_eur(self, name: str) -> float:
        """The saving on the footing that applies today."""
        field = "saved_eur" if self.saldering_active() else "saved_after_eur"
        return round(self.periods[name][field], 2)

    def saved_total_eur(self) -> float:
        """Everything saved since counting began, on today's footing."""
        field = "saved_eur" if self.saldering_active() else "saved_after_eur"
        return round(self.money[field], 2)

    def payback(self) -> dict:
        """How long the packs take to pay for themselves, three ways.

        `years_without_saldering` is the owner's question - "in how many years
        with a dynamic contract, once feeding back no longer nets" - as the
        purchase price over the yearly saving on that footing. The same with
        saldering beside it, and `years_to_go`: from today, with what has been
        saved already taken off, saldering at its rate until it ends and the
        rate without it after. All three extrapolate the hours counted to a
        year, so a summer-only measurement flatters them; `reliable` says
        whether a month has been counted yet.
        """
        counted = self.money["counted_h"]
        per_year_with = yearly(self.money["saved_eur"], counted)
        per_year_after = yearly(self.money["saved_after_eur"], counted)
        today = dt_util.as_local(dt_util.utcnow()).date()
        saldering_left = (self._saldering_until - today).days / 365.25
        known = self._battery_price > 0 and counted >= PAYBACK_MIN_HOURS

        def rounded(value):
            return None if value is None else round(value, 1)

        return {
            "known": known,
            "years_without_saldering": rounded(
                simple_payback(self._battery_price, per_year_after)
            ) if known else None,
            "years_with_saldering": rounded(
                simple_payback(self._battery_price, per_year_with)
            ) if known else None,
            "years_to_go": rounded(
                payback_remaining(
                    self._battery_price,
                    self.money["saved_actual_eur"],
                    per_year_with,
                    per_year_after,
                    saldering_left,
                )
            ) if known else None,
            "yearly_saving_with_saldering_eur": (
                None if per_year_with is None else round(per_year_with, 2)
            ),
            "yearly_saving_without_saldering_eur": (
                None if per_year_after is None else round(per_year_after, 2)
            ),
            "saved_so_far_eur": round(self.money["saved_actual_eur"], 2),
            "battery_price_eur": self._battery_price,
            "counted_days": round(counted / 24.0, 1),
            "reliable": counted / 24.0 >= PAYBACK_RELIABLE_DAYS,
            "since": self.money_since,
            "saldering_until": self._saldering_until.isoformat(),
        }

    def trade_state(self) -> str:
        """One word for what selling is doing, for the card and for history."""
        # switched off, nothing is decided at all - "waiting" would be a lie
        if self.trade_mode == TRADE_OFF or not self.enabled:
            return TRADE_STATE_OFF
        if self.mode != MODE_DYNAMIC:
            return TRADE_STATE_NOT_DYNAMIC
        if self.trade_selling:
            return TRADE_STATE_SELLING
        if self.trade_would_sell:
            return TRADE_STATE_WOULD_SELL
        return TRADE_STATE_WAITING

    def trade_attributes(self) -> dict:
        """The numbers behind `trade_state`, rounded for reading."""
        verdict = self.last_trade_verdict or {}

        def cents(key):
            value = verdict.get(key)
            return None if value is None else round(value, 4)

        solar = verdict.get("solar") or {}
        return {
            "trade_mode": self.trade_mode,
            "export_value_eur_kwh": cents("value"),
            "refill_eur_kwh": cents("refill"),
            "refill_grid_eur_kwh": cents("refill_grid"),
            "refill_solar_eur_kwh": (
                None if solar.get("value") is None else round(solar["value"], 4)
            ),
            "refill_solar_share": solar.get("share"),
            "wear_eur_kwh": cents("wear"),
            "margin_eur_kwh": cents("margin"),
            "round_trip": round(self.round_trip(), 3),
            "min_margin_eur_kwh": self._trade_margin,
            "why": verdict.get("why"),
            "saldering": self.saldering_active(),
            "saldering_until": self._saldering_until.isoformat(),
            "sell_floor": self.sell_floor,
        }

    def money_total_attributes(self) -> dict:
        return {
            **{field: round(value, 4) for field, value in self.money.items()},
            "since": self.money_since,
            "saldering": self.saldering_active(),
            "saldering_until": self._saldering_until.isoformat(),
        }

    def _accumulate_solar(self) -> None:
        """Count what the panels made, beside what reached the packs.

        A delta of the cumulative "produced today" sensor rather than the
        reading itself. That is what lets this survive a sensor whose day does
        not start when the period does: one site's inverter rolls its total
        over at 01:00 local, an hour out of step with the day it is credited
        to, and as a delta the reset is simply a drop - and a drop is not
        production, so it is skipped rather than counted as negative sun.
        """
        if not self._solar_produced_sensor:
            return
        # Every tick, before anything can return: a step of the sensor covers
        # all the ticks since the last one, and it is shared out over them.
        room = self._packs_have_room()
        if room is not None:
            self._solar_ticks += 1
            self._solar_room_ticks += int(room)
        reading = self._read_float(self._solar_produced_sensor)
        if reading is None:
            return
        previous, self._solar_produced_seen = self._solar_produced_seen, reading
        if previous is None:
            return
        gained = reading - previous
        if gained < 0:
            # the daily rollover: the ticks before it belong to no step
            self._solar_ticks = self._solar_room_ticks = 0
            return
        if gained == 0:
            return
        with_room = (
            self._solar_room_ticks / self._solar_ticks if self._solar_ticks else 0.0
        )
        self._solar_ticks = self._solar_room_ticks = 0
        for state in self.periods.values():
            state["produced_wh"] += gained * 1000.0
            if state["produced_room_wh"] is not None:
                state["produced_room_wh"] += gained * 1000.0 * with_room

    def _packs_have_room(self) -> bool | None:
        """Could the sun get into a pack right now?

        Any online pack below its own charge limit, less a margin, counts: the
        surplus goes to whichever has room. Against the pack's limit and not
        the buy ceiling, because the ceiling bounds buying only - charging from
        the roof is never capped by it.

        None when nothing can be read, and then the tick counts towards
        neither side rather than guessing.
        """
        snaps = [
            snap for cfg in self._units if (snap := self._unit_snapshot(cfg)).online
        ]
        if not snaps:
            return None
        return any(
            snap.soc < snap.charge_limit - SOLAR_CAPTURE_ROOM_MARGIN for snap in snaps
        )

    def solar_capture(self) -> tuple[float | None, int]:
        """What share of the sun's output actually landed in the packs, lately.

        The buy ceiling reserves room for the sun still to come. Reserving room
        for all of it assumes every kilowatt hour the panels make reaches a
        pack - but the house is first in the queue, and at most sites it takes
        the larger share. One owner's packs saw 1.7 kWh of a 7.4 kWh afternoon
        while the ceiling held buying back as though all 7.4 were coming; the
        packs were flat by morning, in the middle of a cheap night it had
        declined to use.

        So the reservation is scaled by what recent days actually delivered.
        Returns `(share, days behind it)`, or `(None, 0)` while there is too
        little history - and then the ceiling behaves exactly as it did before
        any of this existed.

        The median rather than the mean: a fortnight contains the odd day away
        from home or with a car on the charger, and one of those must not move
        a number the packs are steered by. Days with no sun worth speaking of
        are skipped as noise. So are days that recorded no charging at all -
        the charge-power sensors are optional, and a day without them means
        "not measured here", not "the sun delivered nothing".
        """
        shares: list[float] = []
        recent = sorted(self.periods[PERIOD_DAY]["history"].items())
        for _key, figures in recent[-SOLAR_CAPTURE_DAYS:]:
            # Only the sun that fell while a pack had room. Measured against
            # everything the panels made, a day on which the grid had already
            # filled the packs by noon read as "the sun delivers little" - and
            # a low share raises the ceiling, which buys the packs full again.
            # On 21 September that turned 61 % into 32 %: 7.6 of 17.2 kWh
            # arrived after the packs were full, and 5.5 kWh went back out.
            # A day closed before this was measured has no answer and is
            # skipped - it cannot say what a pack with room would have taken.
            produced = figures.get("produced_room_kwh")
            if produced is None:
                continue
            charged = float(figures.get("charged_kwh") or 0.0)
            grid = float(figures.get("grid_kwh") or 0.0)
            if produced < SOLAR_CAPTURE_MIN_KWH or charged <= 0:
                continue
            shares.append(max(0.0, min(1.0, (charged - grid) / produced)))
        if len(shares) < SOLAR_CAPTURE_MIN_DAYS:
            return None, 0
        return max(SOLAR_CAPTURE_FLOOR, statistics.median(shares)), len(shares)

    def _grid_age(self) -> float | None:
        """How long since the meter last reported anything at all.

        `last_reported` first, because that is the one that separates a dead
        integration from a steady house. Older cores do not have it, and there
        the fallback is `last_updated` - which on a meter that publishes only
        on change can read old while the meter is perfectly alive. That is why
        an unknown age never trips the guard: failing open costs a little
        regulation quality, failing closed would stop the packs on a quiet
        night for no reason at all.
        """
        age = self._state_age(self._grid_sensor, "last_reported")
        if age is None:
            age = self._state_age(self._grid_sensor)
        return age

    def _note_command(self, name: str, value: int) -> None:
        """Remember when a new command went out, so the ack can be timed."""
        # First time we ever command this pack, start its health clock. Without
        # it a unit that has never once answered has nothing to measure from
        # and would look fine forever.
        self._last_ack_at.setdefault(name, dt_util.utcnow())
        # A short history, because the device is always a step behind: the
        # readback shows the *previous* tick's value while this tick's is
        # already outstanding. Matching only the newest would call a
        # perfectly obedient pack deaf on every tick the setpoint moved.
        self._command_recent.setdefault(
            name, deque(maxlen=UNACKED_TICKS + 1)
        ).append(abs(int(value)))
        pending = self._command_sent.get(name)
        if pending is not None and pending[0] == value:
            return                      # same value; the clock keeps running
        self._command_sent[name] = (value, dt_util.utcnow())
        self._command_ack.pop(name, None)

    def _check_ack(self, cfg: UnitConfig) -> float | None:
        """How long the pack took to show the value we last sent it.

        The target entity reflects what the *device* holds, so the gap between
        our service call and that number changing is the command round-trip -
        the other half of the lag, and the half nobody had measured. A pack
        that never acknowledges leaves this empty, which is itself the finding.
        """
        pending = self._command_sent.get(cfg.name)
        if pending is None:
            return self._command_ack.get(cfg.name)
        wanted, sent_at = pending
        readback = self._read_float(cfg.target_number)
        if readback is None:
            return self._command_ack.get(cfg.name)
        if abs(abs(readback) - abs(wanted)) <= 1:
            took = round((dt_util.utcnow() - sent_at).total_seconds(), 1)
            self._command_ack[cfg.name] = took
            self._command_sent.pop(cfg.name, None)
            return took
        return None                     # still outstanding

    def _unit_power(self, name: str) -> float | None:
        """What this pack reports it is doing, signed like the setpoint.

        Optional and purely observational. The packs publish this 10-30 s late
        and in bursts, which is precisely why it must never steer anything -
        and precisely why it belongs in the trace next to what we commanded.
        """
        cfg = next((u for u in self._units if u.name == name), None)
        if cfg is None or not cfg.power_sensor:
            return None
        value = self._read_float(cfg.power_sensor)
        if value is None:
            return None
        # the packs publish magnitude; the flow select says which way
        if value > 0 and self.unit_status[name].flow == FLOW_CHARGE:
            value = -value
        return round(value)

    def _buy_columns(self, verdict: dict | None, price: dict | None) -> dict:
        """Buying, for the trace: what was decided and on what numbers.

        Every question about buying so far - "why only a quarter", "why not
        today", "why 50 % again tonight" - needed the plan, the floor and the
        house's draw at that moment, and the trace had none of them. Now it
        has: the verdict and its reason, the ceiling and what set it, what a
        kWh bought now costs out of the packs, the day's "buy at least", and
        the plan's buy and sell hours as they stood.
        """
        verdict = verdict or {}
        cost = self._buy_cost()
        now_price = (price or {}).get("price")
        goal = self.day_goal_kwh if self.day_goal_kwh > 0 else None
        plan = self._plan_slots or {}
        ceiling = verdict.get("ceiling")
        return {
            "house_w": None if self._house_now_w is None else round(self._house_now_w),
            "house_draw_w": None if self._house_draw_w is None else round(self._house_draw_w),
            "big_load_w": round(self.big_load_w()) if self._big_loads else None,
            "buy_now": verdict.get("buy"),
            "buy_why": verdict.get("why"),
            "buy_slot": verdict.get("slot"),
            "buy_ceiling_pct": None if ceiling is None else round(ceiling, 1),
            "buy_ceiling_why": verdict.get("ceiling_why"),
            "buy_cost_eur_kwh": (
                round(cost(now_price), 4) if cost is not None and now_price is not None else None
            ),
            "price_margin_eur_kwh": self._price_margin,
            "minimum_pct": self.buy_ceiling_min or None,
            "goal_kwh": goal,
            "goal_done_kwh": None if goal is None else round(self.goal_done_kwh(), 2),
            "goal_left_kwh": None if goal is None else round(self.goal_remaining_kwh(), 2),
            "plan_buy": plan.get("buy"),
            "plan_buy_later": plan.get("later"),
            "plan_sell": plan.get("sell"),
            # kept for the coming peak, and when the forecast runs dry
            "plan_hold": plan.get("hold"),
            # advice from outside, and whether it is applied (see `_advised`)
            "advice": self.advice_text(),
            "forecast_empty_at": _local_time(plan["empty_at"]) if plan.get("empty_at") else None,
        }

    def _saving_for(self) -> str:
        """"bewaart voor de piek van morgen 16:00, gem. EUR 0.49", for the sentence.

        22 November, 19:00, in the dearest quarter of the day at EUR 0.417:
        "bewaart voor de piek van 15:45". It was tomorrow's, at about 0.49,
        which the sentence did not say - read as today's, long gone, it looked
        like holding for nothing, and ten minutes later the mode was set to
        grid-zero. The day and what the peak costs make the choice legible.
        """
        slots = self._price_forecast()
        now = dt_util.utcnow()
        peak = self._peak_run(slots, now) if slots else []
        if not peak:
            return "bewaart voor de piek"
        start = dt_util.as_local(peak[0].start)
        today = dt_util.as_local(now).date()
        if start.date() == today:
            day = ""
        elif start.date() == today + timedelta(days=1):
            day = "morgen "
        else:
            day = f"{start:%d-%m} "
        price = sum(s.price for s in peak) / len(peak)
        return f"bewaart voor de piek van {day}{start:%H:%M}, gem. €{price:.2f}"

    def _recovering_words(self) -> str:
        """"na leeg", with the level it waits for - the number is the news."""
        levels = [
            self._release_level(unit)
            for cfg in self._units
            if self.recovering.get(cfg.name)
            and (unit := self._unit_snapshot(cfg)).online
        ]
        if not levels:
            return "na leeg: ontlaadt pas weer na terugladen"
        return f"na leeg: ontlaadt pas weer vanaf {max(levels):.0f} %"

    def _doing(self, commanded: float, verdict: dict | None) -> str:
        """One line, in the owner's language, of what this tick did and why.

        From what the packs were told, not the setpoint: a setpoint too small
        to hold is no command at all. What held it back follows in brackets,
        so "na leeg" does not hide that the sun is going in.
        """
        why = (verdict or {}).get("why")
        policy = self.active_policy
        watts = abs(round(commanded))
        alone = {
            POLICY_DISABLED: "uitgeschakeld",
            POLICY_NO_GRID_DATA: "geen meterstand: doet niets",
            POLICY_GRID_STALE: "meterstand te oud: doet niets",
            POLICY_NO_UNITS: "geen accu bereikbaar",
            POLICY_PHASE_DETECT: "meet welke accu op welke fase zit",
            POLICY_MODE_PAUSE: "pauze",
        }.get(policy)
        if alone:
            said = alone
        elif policy == POLICY_DYNAMIC_CHARGE:
            if why == "day_goal":
                said = (
                    f"koopt {watts} W voor het dagdoel (nog "
                    f"{self.goal_remaining_kwh():.1f} kWh), ook al loont het niet"
                )
            elif why == "minimum":
                target = self._minimum_target() or self.buy_ceiling_min
                said = (
                    f"koopt {watts} W tot het minimum van "
                    f"{self.buy_ceiling_min:.0f} %, ook al loont het niet"
                )
                if target > self.buy_ceiling_min + 0.5:
                    said = (
                        f"koopt {watts} W tot {target:.0f} %: het minimum is "
                        f"{self.buy_ceiling_min:.0f} %, maar na leeg ontlaadt hij pas "
                        f"vanaf {target:.0f} %; ook al loont het niet"
                    )
            else:
                said = {
                    "pays": f"koopt {watts} W: goedkoop kwartier, loont",
                    "trade_fill": f"koopt {watts} W bij om {self._fill_peak()} te verkopen",
                    "latched": f"koopt {watts} W: maakt dit kwartier af",
                }.get(why, f"koopt {watts} W")
        elif policy == POLICY_TRADE_SELL:
            said = f"verkoopt {watts} W aan het net"
        elif policy in (POLICY_FAST_CHARGE, POLICY_FAST_CHARGE_HOLD):
            said = f"snelladen {watts} W" if watts else "snelladen klaar: houdt vol"
        else:
            if commanded > 0:
                said = f"levert {watts} W aan het huis"
            elif commanded < 0:
                said = f"laadt {watts} W zon-overschot op"
            else:
                said = "staat stil"
            held = {
                POLICY_BUY_WINDOW: {
                    "at_ceiling": "koopkwartier, op het koopplafond: ontlaadt niet",
                    "topped_up": "koopkwartier, al bijgeladen: ontlaadt niet",
                    "sun_enough": "koopkwartier, de zon vult genoeg: ontlaadt niet",
                    "no_ceiling": "koopkwartier, nu niet kopen: ontlaadt niet",
                    "goal_done": "koopkwartier, dagdoel al binnen: ontlaadt niet",
                }.get(why, "koopkwartier: ontlaadt niet"),
                POLICY_SAVE_FOR_PEAK: self._saving_for(),
                POLICY_MINIMUM_HOLD: f"houdt het minimum van {self.buy_ceiling_min:.0f} % vast voor de piek",
                POLICY_BIG_LOAD: f"grote verbruiker ({round(self.big_load_w())} W) via het net",
                POLICY_SOC_RESERVE: f"SoC-reserve van {self.soc_reserve:.0f} % bereikt",
                POLICY_PACKS_EMPTY: "accu's leeg",
                POLICY_RECOVERING: self._recovering_words(),
                POLICY_PACKS_FULL: "accu's vol",
                POLICY_MODE_CHARGE_ONLY: "stand: alleen laden",
                POLICY_MODE_DISCHARGE_ONLY: "stand: alleen ontladen",
                POLICY_DYNAMIC_NO_PRICES: "geen prijzen",
                POLICY_SOLAR_HEADROOM: "koopt niet: de zon vult ze nog",
                POLICY_CHEAPER_LATER: "koopt niet: later vandaag goedkoper",
                POLICY_CHEAPER_TOMORROW: "koopt niet: morgen goedkoper",
                POLICY_PHASE_LIMIT: "begrensd door de hoofdzekering",
                POLICY_MIN_OUTPUT: "te weinig om op te sturen",
                POLICY_EXTERNAL: "volgt een extern plan",
                POLICY_EXTERNAL_STALE: "extern plan stil: regelt zelf",
            }.get(policy)
            if held:
                said += f" ({held})"
        return ("proefdraai: " if self.dry_run else "") + said

    def _trace_tick(self, row: dict, caps: dict) -> None:
        """Flatten one tick into CSV columns and hand it to the writer.

        Flat on purpose: a spreadsheet or `pandas.read_csv` should be able to
        plot any column without anyone unpacking JSON first.
        """
        if self._trace is None:
            return
        flat = {k: v for k, v in row.items() if k not in ("units", "phases_w", "offline")}
        flat["offline"] = "|".join(row.get("offline") or ())
        for leg, watts in (row.get("phases_w") or {}).items():
            flat[f"phase{leg}_w"] = watts
        for name, unit in (row.get("units") or {}).items():
            key = name.lower().replace(" ", "_")
            flat[f"{key}_target_w"] = unit.get("target_w")
            flat[f"{key}_target_magnitude_w"] = unit.get("target_magnitude_w")
            flat[f"{key}_actual_w"] = unit.get("actual_w")
            flat[f"{key}_readback_w"] = unit.get("readback_w")
            flat[f"{key}_ack_s"] = unit.get("ack_s")
            flat[f"{key}_actual_age_s"] = unit.get("actual_age_s")
            flat[f"{key}_soc_age_s"] = unit.get("soc_age_s")
            flat[f"{key}_soc"] = unit.get("soc")
            flat[f"{key}_phase"] = unit.get("phase")
            flat[f"{key}_cap_w"] = round(caps.get(name)) if name in caps else None
            flat[f"{key}_recovering"] = unit.get("recovering")
        if self._trace.add(flat):
            self.hass.async_add_executor_job(self._trace.flush)

    def _refresh_observations(self, snaps: dict | None = None) -> None:
        """Update what we can see, without touching what we last commanded.

        Reachability is an observation and must stay current even when the
        coordinator is switched off. The last commanded target is deliberately
        left alone: the pack is still executing it (gotcha 1).
        """
        if snaps is None:
            snaps = {u.name: self._unit_snapshot(u) for u in self._units}
        for name, snap in snaps.items():
            self.unit_status[name].online = snap.online
            self.unit_status[name].soc = snap.soc if snap.online else None
            # the owner's rule: a pack that dropped out gets re-placed when it
            # returns, because it is no longer provably the pack we measured
            if self._was_online[name] and not snap.online:
                self._forget_phase(name)
            self._was_online[name] = snap.online
        self._apply_manual_phases()
        self._refresh_phase_detection_state()

    def _record(self, name: str, flow: str, watts: int) -> None:
        """Remember what we just commanded, signed like the Setpoint sensor."""
        status = self.unit_status[name]
        status.flow = flow
        status.target = watts if flow == FLOW_DISCHARGE else -watts

    # -- per-phase fuse protection -------------------------------------------
    @property
    def phase_protection(self) -> bool:
        """Configured at all? Without per-phase sensors none of this exists."""
        return bool(self._phase_sensors)

    @property
    def phase_limit_w(self) -> float:
        """What one leg may carry, after the margin."""
        return effective_limit_w(self._phase_amps, self._phase_volts, self._phase_margin)

    def phase_power(self) -> dict[int, float]:
        """Read every leg. A leg we cannot read is simply left out.

        Leaving it out is not the same as calling it zero: `unit_ceilings`
        treats an unknown placement as possibly-on-the-worst-leg, and a leg that
        has gone unreadable drops out of that comparison rather than pretending
        to be empty.
        """
        readings: dict[int, float] = {}
        for index, entity_id in enumerate(self._phase_sensors, start=1):
            value = self._read_float(entity_id)
            if value is not None:
                readings[index] = value
        return readings

    def _our_load_per_phase(self) -> dict[int, float]:
        """Our own last commanded watts, gathered per leg (+ discharge)."""
        totals: dict[int, float] = {}
        for name, status in self.unit_status.items():
            legs = legs_of(self.unit_phase.get(name))
            # a unit on several legs puts an equal part on each
            for phase in legs:
                totals[phase] = totals.get(phase, 0.0) + status.target / len(legs)
        return totals

    def phase_report(self) -> dict:
        """Everything the fuse protection currently believes, for the sensors."""
        limit = self.phase_limit_w
        measured = self.phase_power()
        other = other_load(measured, self._our_load_per_phase())
        discharge_room, charge_room = room(other, limit)
        volts = self._phase_volts or 1.0
        return {
            "limit_w": round(limit),
            "limit_amps": self._phase_amps,
            "margin_percent": self._phase_margin,
            "phases": {
                phase: {
                    "measured_w": round(watts),
                    "without_us_w": round(other[phase]),
                    # what the fuse is carrying right now, packs included -
                    # this is the one the headline headroom is measured from
                    "amps": round(abs(watts) / volts, 1),
                    # and the same leg with our own command taken back out,
                    # which is what the ceilings are computed against
                    "amps_without_us": round(abs(other[phase]) / volts, 1),
                    "headroom_amps": round((limit - abs(watts)) / volts, 1),
                    "discharge_room_w": round(discharge_room[phase]),
                    "charge_room_w": round(charge_room[phase]),
                    "units": [
                        n for n, p in self.unit_phase.items() if phase in legs_of(p)
                    ],
                }
                for phase, watts in measured.items()
            },
            # which leg the headline number is about; without it the sensor
            # says how close things are without saying to what
            "tightest_phase": (
                min(measured, key=lambda p: limit - abs(measured[p]))
                if measured
                else None
            ),
            "usable_amps": round(self._phase_amps * (1 - self._phase_margin / 100), 1),
            "detection": self.phase_detection,
            "unit_phase": {n: self._phase_shown(p) for n, p in self.unit_phase.items()},
            "detected_at": self.phase_detected_at,
            "probes": self.phase_probe_detail,
            "attempts": dict(self.phase_attempts),
            "gave_up": self._phase_gave_up(),
        }

    def fuse_headroom_amps(self) -> float | None:
        """The tightest leg's remaining amps - one number worth watching."""
        if not self.phase_protection:
            return None
        measured = self.phase_power()
        if not measured:
            return None
        volts = self._phase_volts or 1.0
        limit = self.phase_limit_w
        # what is left before the fuse, in whichever direction the leg is going
        return round(min((limit - abs(w)) / volts for w in measured.values()), 1)

    def _phase_ceilings(
        self, names: list[str], unit_max: dict[str, float], charging: bool
    ) -> dict[str, float]:
        """Per-unit watt ceiling from the fuse, for one direction."""
        measured = self.phase_power()
        if not measured:
            # Configured but unreadable. Falling back to "no limit" would quietly
            # disarm the protection exactly when the meter is misbehaving, so
            # hold the packs instead - the bound is the whole point.
            return {name: 0.0 for name in names}
        other = other_load(measured, self._our_load_per_phase())
        discharge_room, charge_room = room(other, self.phase_limit_w)
        return unit_ceilings(
            names,
            self.unit_phase,
            charge_room if charging else discharge_room,
            unit_max,
        )

    def _unit_caps(self, states: dict, *, charging: bool) -> dict[str, float]:
        """Deliverable watts per unit: its own rating, and the fuse on its leg."""
        caps = {n: s.unit_max for n, s in states.items()}
        if not self.phase_protection or not caps:
            return caps
        ceilings = self._phase_ceilings(list(caps), caps, charging)
        return {n: min(caps[n], ceilings.get(n, caps[n])) for n in caps}

    @staticmethod
    def _phase_shown(placement):
        """A leg as its number, several as "1+3" - what traces and sensors show."""
        return placement if not isinstance(placement, tuple) else leg_text(placement)

    def phase_source(self, name: str) -> str:
        """How this unit's leg came to be believed - typed in, or measured."""
        if self._phase_manual.get(name) is not None:
            return "manual"
        return "measured" if self.unit_phase.get(name) is not None else "unknown"

    def _phase_unplaced(self) -> list[UnitConfig]:
        """Units whose leg is neither known nor typed in."""
        return [
            u
            for u in self._units
            if self.unit_phase.get(u.name) is None
            and self._phase_manual.get(u.name) is None
        ]

    def _phase_needing_detection(self) -> list[UnitConfig]:
        """Unplaced units it is worth asking again, right now.

        A probe that came back unreadable used to be retried on the very next
        tick. At the primary site one pack answered `too_small` every time, so
        the packs spent the whole day being measured and the control loop never
        got a turn. Now a failure costs a wait, and after a few tries it stops
        asking: an unplaced pack is held to the tightest leg, which is safe,
        whereas a coordinator that never coordinates is not.
        """
        now = time.time()
        ready = []
        for unit in self._phase_unplaced():
            if self.phase_attempts.get(unit.name, 0) >= PHASE_MAX_ATTEMPTS:
                continue
            last = self._phase_last_try.get(unit.name)
            if last is not None and now - last < PHASE_RETRY_SECONDS:
                continue
            ready.append(unit)
        return ready

    def _phase_gave_up(self) -> list[str]:
        """Units it has stopped asking about until told otherwise."""
        return [
            u.name
            for u in self._phase_unplaced()
            if self.phase_attempts.get(u.name, 0) >= PHASE_MAX_ATTEMPTS
        ]

    def _apply_manual_phases(self) -> None:
        """A typed-in leg always wins; it is the one source that cannot be wrong."""
        for name, phase in self._phase_manual.items():
            if phase is not None:
                self.unit_phase[name] = phase

    def _single_phase_shortcut(self) -> bool:
        """One sensor means one leg, and everything is on it. Nothing to probe."""
        if len(self._phase_sensors) != 1:
            return False
        for name in self.unit_phase:
            self.unit_phase[name] = 1
        return True

    def _refresh_phase_detection_state(self) -> None:
        placed = [n for n, p in self.unit_phase.items() if p is not None]
        if not self.phase_protection:
            self.phase_detection = PHASE_DETECT_OFF
        elif len(placed) == len(self.unit_phase):
            self.phase_detection = (
                PHASE_DETECT_MANUAL
                if all(self._phase_manual.get(n) is not None for n in placed)
                else PHASE_DETECT_DONE
            )
        elif not self._phase_detect:
            self.phase_detection = PHASE_DETECT_OFF
        elif self.dry_run:
            # a shadow run writes nothing, and this needs to write to see
            self.phase_detection = PHASE_DETECT_BLOCKED
        elif self._phase_gave_up():
            self.phase_detection = PHASE_DETECT_GAVE_UP
        elif placed:
            self.phase_detection = PHASE_DETECT_PARTIAL
        elif self.phase_detection not in (
            PHASE_DETECT_INCONCLUSIVE,
            PHASE_DETECT_RUNNING,
        ):
            self.phase_detection = PHASE_DETECT_UNKNOWN

    def _forget_phase(self, name: str) -> None:
        """Retire a placement. Called when a unit drops out, per the owner's rule.

        A pack that disappeared and came back is not provably the same pack on
        the same leg - it could have been moved, or replaced. Re-probing costs a
        minute; guarding the wrong leg costs a fuse.
        """
        if self._phase_manual.get(name) is not None:
            return
        if self.unit_phase.get(name) is not None:
            _LOGGER.info("%s went offline; its phase placement is retired", name)
        self.unit_phase[name] = None

    @callback
    def async_request_phase_detection(self) -> None:
        """Ask for a probe. Idempotent - the tick starts it when it is safe to.

        Typed-in placements are left alone: they are re-applied every tick, so
        clearing them here would only make the button appear to do something.
        Someone who wants those re-measured sets the field back to 0.
        """
        for name in self.unit_phase:
            if self._phase_manual.get(name) is None:
                self.unit_phase[name] = None
        # clearing the counters is what makes this a retry rather than a no-op
        # once it has given up
        self.phase_attempts = {name: 0 for name in self.phase_attempts}
        self._phase_last_try = {}
        self._save_state()
        self.phase_detection = PHASE_DETECT_UNKNOWN
        self.phase_probe_detail = {}
        self._notify()

    def _maybe_start_detection(self) -> None:
        """Start a probe if one is wanted, allowed, and not already running."""
        if self._detecting or not self.phase_protection or not self._phase_detect:
            return
        if self.dry_run or not self.enabled or self.fast_charge:
            return
        if self._single_phase_shortcut() or not self._phase_needing_detection():
            return
        # claim the packs *now*, not when the task happens to start: between
        # those two moments this tick would otherwise regulate them, and the
        # next tick would launch a second probe on top of the first
        self._detecting = True
        self.phase_detection = PHASE_DETECT_RUNNING
        self.active_policy = POLICY_PHASE_DETECT
        self.status = "detecting"
        self._detect_task = self.hass.async_create_task(self._async_detect_phases())

    async def _async_detect_phases(self) -> None:
        """Work out which pack is on which leg by moving one and watching.

        Crude on purpose. Nothing in the Modbus data says how the installer ran
        the cables, and asking the owner to read a meter cupboard is how a
        safety feature ends up switched off at the sites nobody lives at.

        The probe is itself bounded by the fuse: the legs are unknown, so the
        power is capped by whichever leg has least room. That is also why it can
        decline - on a busy evening there is no room to push into, and waiting
        is the right answer.
        """
        self._notify()
        try:
            for cfg in self._phase_needing_detection():
                await self._probe_unit(cfg)
        except Exception:  # noqa: BLE001 - a failed probe must not kill the loop
            _LOGGER.exception("Phase detection failed")
        finally:
            # whatever happened, leave nothing running: the packs have no
            # watchdog, so a half-finished probe must not be left holding power
            for cfg in self._units:
                await self._svc_number(cfg.target_number, 0)
                self._record(cfg.name, FLOW_CHARGE, 0)
            self._detecting = False
            self._refresh_phase_detection_state()
            # the loop is about to take over again; leaving "detecting" on the
            # Status sensor describes an activity that has finished, and the
            # next tick may be a whole interval away
            if self.status == "detecting":
                self.status = "idle"
            if self.active_policy == POLICY_PHASE_DETECT:
                self.active_policy = POLICY_GRID_ZERO
            if self.phase_detection in (PHASE_DETECT_DONE, PHASE_DETECT_MANUAL):
                self.phase_detected_at = time.time()
            self._save_state()
            self._notify()

    async def _sleep(self, seconds: float) -> None:
        """Waiting for real hardware to respond. A seam, so tests need not."""
        await asyncio.sleep(seconds)

    @staticmethod
    def _steadiest(series: list[dict]) -> dict[int, float] | None:
        """The two adjacent samples that agree best, averaged.

        The pack ramps and the house wanders, so the last sample is not
        necessarily the truest one - it is merely the latest. Picking the
        quietest neighbouring pair prefers a moment when nothing was moving,
        which is the same standard the baseline is held to.
        """
        readings = [
            {int(k): float(v) for k, v in s.items() if k != "t"} for s in series
        ]
        readings = [r for r in readings if r]
        if not readings:
            return None
        if len(readings) == 1:
            return readings[0]
        best, spread = None, None
        for first, second in zip(readings, readings[1:]):
            legs = set(first) & set(second)
            if not legs:
                continue
            moved = max(abs(first[leg] - second[leg]) for leg in legs)
            if spread is None or moved < spread:
                best, spread = {leg: (first[leg] + second[leg]) / 2 for leg in legs}, moved
        return best or readings[-1]

    def _trace_probe(self, name: str, detail: dict) -> None:
        """Put the probe in the trace file too, so it outlives a restart."""
        if self._trace is None:
            return
        row = {
            "at": detail.get("at"),
            "event": "phase_probe",
            "unit": name,
            "policy": detail.get("reason"),
            "setpoint_w": detail.get("probe_w"),
            "sp_reason": f"winner={detail.get('winner')}",
            "error_w": detail.get("runner_up_w"),
        }
        for leg, delta in (detail.get("deltas") or {}).items():
            row[f"phase{leg}_w"] = delta
        if self._trace.add(row):
            self.hass.async_add_executor_job(self._trace.flush)

    async def _await_rest(self) -> dict[int, float]:
        """Hold until the legs stop moving, then read them.

        Counting to thirty was a guess, and at the primary site it was wrong:
        the baseline was taken while the pack was still delivering its previous
        3500 W, so the probe measured a 144 W difference, failed, and tried
        again - which is exactly what stopped the pack ever coming to rest.

        The minimum wait still applies, because nothing the packs report is
        trustworthy for the first 10-30 s (gotcha 2). Past that, two readings
        that agree mean the house is holding still; if it never does - somebody
        is cooking - the cap gives up and reads anyway rather than postponing
        the measurement for ever.
        """
        await self._sleep(PHASE_SETTLE_SECONDS)
        previous = self.phase_power()
        waited = PHASE_SETTLE_SECONDS
        while waited < PHASE_SETTLE_MAX:
            await self._sleep(PHASE_SETTLE_STEP)
            waited += PHASE_SETTLE_STEP
            current = self.phase_power()
            if not current or not previous:
                return current
            if all(
                abs(current[leg] - previous.get(leg, current[leg]))
                <= PHASE_SETTLE_TOLERANCE
                for leg in current
            ):
                return current
            _LOGGER.debug("phase probe: legs still moving after %.0f s", waited)
            previous = current
        _LOGGER.debug("phase probe: never went quiet; measuring anyway")
        return self.phase_power()

    async def _probe_unit(self, cfg: UnitConfig) -> None:
        state = self._unit_snapshot(cfg)
        if not state.online:
            return
        # counted here, not on success: it is the asking that costs the packs
        # their minute, and an unanswerable question asked forever is the bug
        self.phase_attempts[cfg.name] = self.phase_attempts.get(cfg.name, 0) + 1
        self._phase_last_try[cfg.name] = time.time()

        # charge if there is room to take power in, otherwise push it out; a
        # charge is preferred because it is a load like any other and cannot
        # collide with an export limit
        headroom_soc = state.charge_limit - state.soc
        floor = self._discharge_floor(state)
        if headroom_soc > 5:
            charging, flow = True, FLOW_CHARGE
        elif state.soc - floor > 5:
            charging, flow = False, FLOW_DISCHARGE
        else:
            _LOGGER.debug("%s: no room to probe with, skipping", cfg.name)
            self.phase_probe_detail[cfg.name] = {"reason": "no_soc_room"}
            return

        # everything at rest first, so the baseline is the house alone
        for other in self._units:
            await self._svc_number(other.target_number, 0)
            self._record(other.name, flow, 0)

        baseline = await self._await_rest()
        if not baseline:
            self.phase_probe_detail[cfg.name] = {"reason": "no_phase_readings"}
            return

        # every pack is at rest, so the baseline *is* the house on its own
        discharge_room, charge_room = room(baseline, self.phase_limit_w)
        # we do not know the leg yet, so the tightest one sets the probe
        available = min((charge_room if charging else discharge_room).values())
        probe_w = min(state.unit_max, available)
        if probe_w < PHASE_PROBE_MIN_WATTS:
            _LOGGER.info(
                "%s: only %.0f W of fuse room, too little to probe with; will retry",
                cfg.name,
                probe_w,
            )
            self.phase_probe_detail[cfg.name] = {
                "reason": "no_fuse_room",
                "available_w": round(available),
            }
            return

        await self._svc_select(cfg.flow_select, flow)
        await self._svc_number(cfg.target_number, int(probe_w))
        self._record(cfg.name, flow, int(probe_w))
        # Watched rather than sampled once. The baseline already waits for the
        # legs to go quiet; taking a single reading at the end was the other
        # half of that and it was never done - so a kettle switching on during
        # those 20 s was indistinguishable from the pack, and the answer could
        # come out on the wrong leg with nothing in the record to show why.
        series: list[dict] = []
        try:
            waited = 0.0
            while waited < self._probe_seconds:
                await self._sleep(min(PHASE_PROBE_SAMPLE, self._probe_seconds - waited))
                waited += PHASE_PROBE_SAMPLE
                sample = self.phase_power()
                if sample:
                    series.append(
                        {"t": round(waited), **{str(k): round(v) for k, v in sample.items()}}
                    )
            during = self._steadiest(series) or self.phase_power()
        finally:
            await self._svc_number(cfg.target_number, 0)
            self._record(cfg.name, flow, 0)

        phase, detail = attribute_phase(baseline, during, probe_w, charging)
        # the whole measurement, not just its conclusion: a refusal that says
        # "too_small" and nothing else cannot be told apart from a pack that
        # never obeyed, and that ambiguity cost a day of probing already
        detail["baseline"] = {str(k): round(v) for k, v in baseline.items()}
        detail["series"] = series
        detail["settled_on"] = {str(k): round(v) for k, v in (during or {}).items()}
        detail["at"] = dt_util.utcnow().isoformat()
        self.phase_probe_detail[cfg.name] = detail
        self._trace_probe(cfg.name, detail)
        if phase is None:
            attempts = self.phase_attempts.get(cfg.name, 0)
            _LOGGER.warning(
                "%s: could not tell which phase it is on (%s, attempt %d of %d); %s",
                cfg.name,
                detail.get("reason"),
                attempts,
                PHASE_MAX_ATTEMPTS,
                detail.get("deltas"),
            )
            if attempts >= PHASE_MAX_ATTEMPTS:
                _LOGGER.warning(
                    "%s: giving up on measuring its phase. Type it in on the "
                    "unit's page, or press Detect phases to try again. Until "
                    "then it is held to whichever leg has least room.",
                    cfg.name,
                )
            self.phase_detection = PHASE_DETECT_INCONCLUSIVE
            return
        _LOGGER.info("%s is on phase L%d (%s)", cfg.name, phase, detail.get("deltas"))
        self.unit_phase[cfg.name] = phase
        self.phase_attempts[cfg.name] = 0

    async def _take_control(self) -> None:
        """Put every unit into whatever option means 'driven from outside'."""
        for u in self._units:
            await self._svc_select(u.mode_select, u.mode_control)

    async def _revert_all_to_self(self) -> None:
        """Let go of every unit, as far as each one can be let go of.

        Zero first, always: a unit whose mode cannot be changed - no meter of
        its own, so no self-consumption mode to return to - is left holding a
        command of 0 W, which is a safe resting state. Skipping the zero and
        only switching modes would be the dangerous order.
        """
        for u in self._units:
            await self._svc_number(u.target_number, 0)
            if u.mode_safe:
                await self._svc_select(u.mode_select, u.mode_safe)
            status = self.unit_status[u.name]
            status.target = 0
            status.flow = None

    # -- distribution --------------------------------------------------------
    @staticmethod
    def _split(mag: float, weights: dict, umax: dict, pool: list) -> dict:
        """Proportional split, re-offering whatever a ceiling refuses.

        A unit that hits its ceiling stops taking a share and what it could not
        take goes back to the others. Without that, a lopsided weighting quietly
        under-delivers - `sp = 5000` with weights 3:1 gave 3500 + 1250, and the
        missing 250 W is a steady-state error the integrator cannot correct,
        because it is already sitting on its own bound.

        This never overshoots: what is handed out is only ever what was left of
        `mag`, and the tick has already clamped `mag` to the sum of the
        ceilings. It matters much more now than it did, because the fuse
        protection produces ceilings of a few hundred watts, not 3500.
        """
        shares: dict = {}
        pool = list(pool)
        remaining = mag
        while pool:
            total = sum(weights[u] for u in pool)
            if total <= 0:
                break
            capped = [
                u for u in pool if remaining * weights[u] / total >= umax[u]
            ]
            if not capped:
                for u in pool:
                    shares[u] = remaining * weights[u] / total
                return shares
            for u in capped:
                shares[u] = umax[u]
                remaining -= umax[u]
                pool.remove(u)
            remaining = max(remaining, 0.0)
        for u in pool:
            shares[u] = 0.0
        return shares

    @staticmethod
    def _distribute(mag: float, weights: dict, umax: dict, min_output: float) -> dict:
        """Split `mag` W across units by weight, clamped to max, with min-output flooring.

        Shares below `min_output` are not viable - a pack that small just idles -
        so the lowest-weight unit is dropped and `mag` re-split over the rest,
        repeatedly, until every remaining share clears the floor or one unit is
        left holding all of it.

        Dropping the *lowest* weight is what makes this stable. The earlier
        version handed the leftover to "the other unit", so as the setpoint
        ramped through the sub-minimum band the whole load ping-ponged between
        packs every tick - the micro-cycling this floor exists to prevent. Now
        units join in weight order and never swap: the fullest pack (discharge)
        or the emptiest (charge) is always the last one standing.
        """
        active = [u for u in weights if weights[u] > 0]
        if mag <= 0 or not active:
            return {u: 0 for u in weights}

        while True:
            shares = BatteryCoordinator._split(mag, weights, umax, active)
            if len(active) == 1:
                break
            below = [u for u in active if shares[u] < min_output]
            if not below:
                break
            # tie-break on the key so the outcome never depends on dict order
            active.remove(min(below, key=lambda u: (weights[u], str(u))))

        return {u: int(round(shares.get(u, 0.0))) for u in weights}

    # -- the control tick ----------------------------------------------------
    async def _async_tick(self, _now) -> None:
        # an advice past its time goes first - also on a tick that stops early
        # for a stale meter, which would otherwise keep it on show
        if self._expire_advice():
            self._save_state()
            self._notify()
        with self._fill_memo_scope():
            await self._tick(_now)
            try:
                await self._check_alerts()
            except Exception:  # noqa: BLE001 - a message must never break a tick
                _LOGGER.exception("could not check what to tell the owner")

    # -- telling the owner ---------------------------------------------------

    async def _check_alerts(self) -> None:
        """Say once when something is off that the owner would want to know.

        Asked for on 1 November, from the list of what other systems do: a
        pack unreachable for ten minutes, the meter unreadable for five, a
        purchase at peak price, and the packs expected to run dry in the
        coming peak even with what is kept for it. Each once per occurrence -
        per episode, per slot, per peak - never every tick.
        """
        if not self._notify_on or not self.enabled:
            return
        now = time.time()
        for cfg in self._units:
            key = f"pack_offline:{cfg.name}"
            if self.unit_status[cfg.name].online:
                self._gone_since.pop(key, None)
                self._alerted.pop(key, None)
                continue
            since = self._gone_since.setdefault(key, now)
            if now - since >= ALERT_OFFLINE_S:
                await self._alert(
                    key, f"{cfg.name} is niet bereikbaar",
                    f"{cfg.name} reageert al {round((now - since) / 60)} minuten niet. "
                    "Hij wordt niet aangestuurd tot hij terug is; de andere accu neemt het over.",
                )
        key = "no_grid"
        if self.active_policy in (POLICY_NO_GRID_DATA, POLICY_GRID_STALE):
            since = self._gone_since.setdefault(key, now)
            if now - since >= ALERT_NO_GRID_S:
                await self._alert(
                    key, "Geen meterstand",
                    f"De meter is al {round((now - since) / 60)} minuten niet te lezen. "
                    "Zolang dat zo is, stuurt hij de accu's niet aan.",
                )
        else:
            self._gone_since.pop(key, None)
            self._alerted.pop(key, None)
        if self.mode != MODE_DYNAMIC:
            return
        slots = self._price_forecast()
        moment = dt_util.utcnow()
        current = slot_at(slots, moment) if slots else None
        if current is None:
            return
        if self.active_policy == POLICY_DYNAMIC_CHARGE:
            dear = self._dear(slots, moment)
            if dear and current.price >= self._dear_line(dear):
                why = {
                    "minimum": "om het minimum te halen",
                    "day_goal": "voor het dagdoel",
                    "trade_fill": f"om {self._fill_peak()} te verkopen",
                }.get(self._last_buy_why, "")
                await self._alert(
                    f"dear_buy:{_slot_key(current)}", "Koopt tegen piekprijs",
                    f"Hij koopt nu tegen €{current.price:.3f} per kWh{' ' + why if why else ''}, "
                    "op het niveau van de piek. Kijk in de trace naar buy_why als dat niet klopt.",
                )
        # the forecast once a slot, not every tick
        if self._alert_slot == _slot_key(current):
            return
        self._alert_slot = _slot_key(current)
        peak = self._peak_run(slots, moment)
        if not peak:
            return
        forecast = self.soc_forecast(slots, moment, self.peak_holds(slots, moment))
        if forecast is None:
            return
        keys = {_slot_key(s) for s in peak}
        rows = [r for r in forecast["slots"] if _slot_key(r["slot"]) in keys]
        short = sum(r["short"] for r in rows)
        if short < ALERT_SHORT_KWH:
            return
        empty = next((r for r in rows if r["short"] > 0), rows[0])
        price = sum(s.price for s in peak) / len(peak)
        await self._alert(
            f"short_in_peak:{_slot_key(peak[0])}", "Accu's leeg in de piek",
            f"Volgens de verwachting zijn de accu's om {dt_util.as_local(empty['slot'].start):%H:%M} "
            f"leeg, in de piek van {dt_util.as_local(peak[0].start):%H:%M} (gem. €{price:.2f}). "
            f"Dan komt nog ongeveer {short:.1f} kWh van het net. Ook met wat hij ervoor bewaart, "
            "is er niet meer te halen.",
        )

    async def _alert(self, key: str, title: str, message: str) -> None:
        """Send one message, once: Home Assistant's own list, and the phone."""
        if key in self._alerted:
            return
        self._alerted[key] = dt_util.utcnow().isoformat()
        # what is no longer current is forgotten, so the record stays small
        for old in sorted(self._alerted, key=self._alerted.get)[:-50]:
            del self._alerted[old]
        self.last_alert = {"key": key, "title": title, "message": message,
                           "at": self._alerted[key]}
        _LOGGER.info("%s: %s", title, message)
        await self.hass.services.async_call(
            "persistent_notification", "create",
            {"title": f"Battery Management: {title}", "message": message,
             "notification_id": f"{DOMAIN}_{key.split(':')[0]}"},
            blocking=False,
        )
        domain, _, service = self._notify_service.partition(".")
        if domain and service:
            await self.hass.services.async_call(
                domain, service, {"title": title, "message": message}, blocking=False,
            )

    async def _tick(self, _now) -> None:
        if self._detecting:
            # a probe owns the packs for its minute; regulating underneath it
            # would be measuring our own interference
            return
        # before anything else, and outside the enabled check: what this hour
        # was judged to be is a fact about the hour, not about whether we were
        # steering during it, and the chart gets read either way
        self.remember_price_verdict()
        if not self.enabled and not self.fast_charge:
            self.active_policy = POLICY_DISABLED
            # keep looking even while idle: "disconnected" has to mean the pack
            # cannot be reached, not merely that nobody asked, and the meter
            # reading is worth checking before anything is switched on
            self._refresh_observations()
            self._check_hand_back()
            self.last_grid_observed = self._read_float(self._grid_sensor)
            # the packs still charge while the kill-switch is off - native
            # self-consumption is doing it - and that energy is just as real
            self._accumulate_charge(self.last_grid_observed)
            self._accumulate_money(self.last_grid_observed)
            self._notify()
            return
        try:
            snaps = {u.name: self._unit_snapshot(u) for u in self._units}
            cfg_by_name = {u.name: u for u in self._units}

            self._refresh_observations(snaps)
            self._check_hand_back()
            self._maybe_start_detection()
            if self._detecting:
                self._notify()
                return

            # ---- FAST CHARGE override --------------------------------------
            if self.fast_charge:
                self.status = "fast_charge"
                self.active_policy = POLICY_FAST_CHARGE
                all_full = True
                # "as fast as possible" still means "within the main fuse" -
                # this is the one place that commands full rating outright, so
                # it is the most likely single thing to drop a leg
                wanting = {
                    n: s
                    for n, s in snaps.items()
                    if s.online and s.soc < s.charge_limit - 1
                }
                caps = self._unit_caps(wanting, charging=True)
                if caps and min(caps.values()) < max(
                    s.unit_max for s in wanting.values()
                ):
                    self.active_policy = POLICY_PHASE_LIMIT
                for name, s in snaps.items():
                    cfg = cfg_by_name[name]
                    if not s.online:
                        continue
                    if s.soc < s.charge_limit - 1:
                        all_full = False
                        watts = int(caps.get(name, s.unit_max))
                        await self._svc_select(cfg.flow_select, FLOW_CHARGE)
                        await self._svc_number(cfg.target_number, watts)
                        self._record(name, FLOW_CHARGE, watts)
                    else:
                        await self._svc_number(cfg.target_number, 0)
                        self._record(name, FLOW_CHARGE, 0)
                _LOGGER.debug(
                    "fast charge | %s",
                    ", ".join(
                        f"{n}={self.unit_status[n].target} W" for n in snaps
                    ),
                )
                if all_full and self._fast_charge_hold:
                    # Stay on and keep them there. Switching off here would hand
                    # control back to the mode, which discharges the packs again
                    # - exactly what you did not want when you pressed this
                    # before a storm. Releasing is the user's call.
                    if not self.fast_charge_holding:
                        _LOGGER.debug("fast charge: full, holding until released")
                    self.fast_charge_holding = True
                    self.status = "hold"
                    self.active_policy = POLICY_FAST_CHARGE_HOLD
                elif all_full:
                    _LOGGER.debug("fast charge: all units full, switching off")
                    await self.async_set_fast_charge(False)
                else:
                    self.fast_charge_holding = False
                self.last_tick = dt_util.utcnow()
                self._notify()
                return

            # ---- NORMAL grid-zero control ----------------------------------
            grid = self._read_float(self._grid_sensor)
            self._accumulate_charge(grid)
            self._accumulate_money(grid)
            if grid is None:
                _LOGGER.debug(
                    "grid sensor %s unreadable; holding setpoint at %.0f W",
                    self._grid_sensor,
                    self.setpoint,
                )
                self.status = "degraded"
                self.active_policy = POLICY_NO_GRID_DATA
                self.last_grid_observed = None
                self._notify()
                return

            # A meter that stopped reporting is not the same failure as one
            # that cannot be read, and it is the more dangerous of the two: the
            # value stays perfectly readable, so nothing looked wrong while the
            # integrator kept adding kp*error to a number that had stopped
            # moving. Treated exactly like an unreadable meter - hold the
            # setpoint, write nothing, say why. Holding rather than zeroing is
            # deliberate: the packs are already doing something sensible for
            # the last good reading, and slamming them shut on every hiccup
            # would be its own disturbance.
            grid_age = self._grid_age()
            if (
                self._grid_max_age
                and grid_age is not None
                and grid_age > self._grid_max_age
            ):
                _LOGGER.warning(
                    "grid sensor %s last reported %.0f s ago (limit %.0f s); "
                    "holding setpoint at %.0f W",
                    self._grid_sensor,
                    grid_age,
                    self._grid_max_age,
                    self.setpoint,
                )
                self.status = "degraded"
                self.active_policy = POLICY_GRID_STALE
                self.last_grid_observed = grid
                self._notify()
                return

            # in dry run the meter reflects whoever *is* in charge, so close
            # the loop on reconstructed data instead of pretending it is ours
            observed_grid, other_power = grid, None
            if self.dry_run and self._shadow_simulate:
                grid, other_power = self._shadow_grid(grid)
            self.last_grid_observed = observed_grid
            self.last_grid_used = grid
            self.last_other_power = other_power

            error = grid - self._bias
            online = {n: s for n, s in snaps.items() if s.online}

            self._update_recovery(online)
            can_discharge = {
                n: s for n, s in online.items() if self._may_discharge(n, s)
            }
            can_charge = {n: s for n, s in online.items() if s.soc < s.charge_limit}

            # What the packs could deliver if only their own state of charge
            # and rating mattered...
            free_dis = sum(s.unit_max for s in can_discharge.values())
            free_chg = sum(s.unit_max for s in can_charge.values())
            # ...and what the main fuse leaves of that, leg by leg. This is a
            # bound like every other one here, so the anti-windup clamp covers
            # it too: the integrator cannot wind up against a fuse either.
            dis_cap = self._unit_caps(can_discharge, charging=False)
            chg_cap = self._unit_caps(can_charge, charging=True)
            maxdis = sum(dis_cap.values())
            maxchg = sum(chg_cap.values())

            # The mode is a bound on the setpoint, not a separate behaviour:
            # grid-zero keeps regulating inside it. Reusing the existing clamp
            # means the anti-windup guard covers mode limits too - the
            # integrator can never build up against a bound it cannot cross.
            upper, lower = maxdis, -maxchg
            if self.mode == MODE_CHARGE_ONLY:
                upper = 0.0
            elif self.mode == MODE_DISCHARGE_ONLY:
                lower = 0.0
            elif self.mode == MODE_PAUSE:
                upper = lower = 0.0

            # A big consumer on the grid, when the owner says so (1 November):
            # the packs give the house what it draws without it, no more. A
            # car charging at 11 kW would otherwise empty them in an hour at
            # whatever the hour costs.
            big_load_policy = None
            big = self.big_load_w() if not self.feed_big_loads else 0.0
            packs_now = None
            if big > 0:
                packs_now = self._other_controller_power()
                if packs_now is None:
                    # no reading: what they were told, which they mostly do
                    packs_now = sum(
                        self.unit_status[name].target for name in online
                    )
            if packs_now is not None:
                cap = max(grid + packs_now - big, 0.0)
                if cap < upper:
                    upper = cap
                    big_load_policy = POLICY_BIG_LOAD

            # Buying from the grid is the one thing that cannot be expressed as
            # a bound: there is no surplus to regulate against, so this forces a
            # value. Everything else stays a bound on grid-zero.
            dynamic_charge, dynamic_policy = (False, None)
            buy_window_policy = None
            if self.mode == MODE_DYNAMIC:
                dynamic_charge, dynamic_policy = self._dynamic_should_charge(online)
                if dynamic_charge:
                    # the stronger of the two facts the chart keeps: not "this
                    # hour looked cheap" but "the grid was paid during it"
                    self.remember_price_verdict(bought=True)
                elif self._in_a_buying_hour(online):
                    # Not buying this tick - the packs reached the ceiling, or
                    # the sun turned out to be enough - but this is still an
                    # hour we came to buy in, so do not turn round and sell.
                    # Reported from the primary site: inside one cheap hour the
                    # packs charged, filled, then discharged into the house,
                    # paying the round trip for nothing.
                    #
                    # A bound and not a forced value, so grid-zero keeps
                    # regulating underneath it and surplus still goes in.
                    upper = min(upper, 0.0)
                    buy_window_policy = POLICY_BUY_WINDOW
                else:
                    # Keeping the charge for the coming peak (1 November): a
                    # bound like the buying hour's, so surplus still goes in
                    # and the house takes the grid at this slot's lower price.
                    forecast = self._price_forecast()
                    current = slot_at(forecast, dt_util.utcnow()) if forecast else None
                    if current is not None and _slot_key(current) in self.peak_holds(
                        forecast, dt_util.utcnow()
                    ):
                        upper = min(upper, 0.0)
                        buy_window_policy = POLICY_SAVE_FOR_PEAK
                    elif self._minimum_holds(online):
                        upper = min(upper, 0.0)
                        buy_window_policy = POLICY_MINIMUM_HOLD

            # Selling is the mirror image of buying: a forced value, not a
            # bound, because there is no deficit to regulate against. Never in
            # an hour earmarked for buying, and decided in shadow exactly as
            # when on - only the command is withheld.
            trade_sell = (
                not dynamic_charge
                and buy_window_policy is None
                and self._trade_should_sell(online)
            )
            if dynamic_charge:
                # bought back: shadow's packs are as full as the real ones again
                self._shadow_sold_kwh = 0.0
            self.trade_selling = trade_sell and self.trade_mode == TRADE_ON
            self.trade_would_sell = trade_sell and self.trade_mode == TRADE_SHADOW
            self._trade_sell_w = float(upper) if trade_sell else 0.0
            if trade_sell:
                self._remember_sold()
            trade_policy = POLICY_TRADE_SELL if self.trade_selling else None

            external_sp, external_policy = (None, None)
            if self.mode == MODE_EXTERNAL:
                external_sp, external_policy = self._external_target()
            self._sync_external_issue(
                self.mode == MODE_EXTERNAL and external_sp is None
            )

            # everything from here is recorded, so the trace can answer "why
            # that number" without anyone having to re-derive it afterwards
            sp_before, gain_used, sp_reason = self.setpoint, None, "integrate"
            if dynamic_charge:
                sp, sp_reason = -maxchg, "dynamic_buy"
                self._settle_ticks = SETTLE_TICKS
            elif self.trade_selling:
                # everything the packs and the fuse allow; the clamp still holds
                sp, sp_reason = upper, "trade_sell"
                self._settle_ticks = SETTLE_TICKS
            elif external_sp is not None:
                # the plan proposes; the clamp below still disposes
                sp, sp_reason = external_sp, "external_plan"
            elif self._settle_ticks > 0:
                # the meter still reads the packs' own full power (SETTLE_TICKS)
                self._settle_ticks -= 1
                sp, sp_reason = 0.0, "settle"
            elif abs(error) < self._deadband:
                sp, sp_reason = self.setpoint, "deadband"
            else:
                gain_used = self._gain(error)
                sp = self.setpoint + gain_used * error
            sp_wanted = sp
            sp = max(min(sp, upper), lower)
            if sp != sp_wanted:
                sp_reason = "clamped_upper" if sp_wanted > upper else "clamped_lower"
            self.setpoint = sp

            umax = {n: s.unit_max for n, s in online.items()}
            umax.update(dis_cap if sp > 0 else chg_cap)

            # "the fuse is what is stopping me" outranks the generic reasons,
            # because it is the one a flat graph would otherwise never explain
            phase_policy = None
            if sp > 0 and maxdis < free_dis - 1 and sp >= maxdis - 1:
                phase_policy = POLICY_PHASE_LIMIT
            elif sp < 0 and maxchg < free_chg - 1 and -sp >= maxchg - 1:
                phase_policy = POLICY_PHASE_LIMIT

            self.active_policy = (
                dynamic_policy
                or trade_policy
                or buy_window_policy
                or big_load_policy
                or external_policy
                or phase_policy
                or self._classify(error, sp, online, maxdis, maxchg)
            )

            # A floor under the *total*, not only under each pack's share.
            #
            # `_distribute` consolidates small shares onto one unit, but once
            # one unit is left it hands over whatever is asked - so a setpoint
            # of 63 W was commanded in full, below what a Max AC can actually
            # hold. The pack's own integration says so out loud: "input power
            # of 63 W is below the optimal operating range, control accuracy
            # may deviate". Reported from the primary site with the floor set
            # to 100 W, which is what showed this guarded the share and never
            # the sum.
            #
            # Hysteresis, because a single threshold is how you get chatter:
            # a setpoint resting near the floor would switch the packs on and
            # off every tick, which is the micro-cycling the floor exists to
            # prevent. Engages at `min_output`, releases at three quarters of
            # it. Between the two the packs keep doing what they were doing.
            #
            # The setpoint itself is untouched - it is the integrator state,
            # and clamping it here would wind it down and make the floor
            # impossible to climb back over. Only the command is withheld, so
            # a persistent small import keeps integrating until it clears the
            # floor honestly.
            floor = self._min_output
            if abs(sp) >= floor:
                self._above_min_output = True
            elif abs(sp) < floor * MIN_OUTPUT_RELEASE:
                self._above_min_output = False

            # What to ask for, which is not the same as what the loop wants.
            #
            # A pack is either off or working properly; there is no useful
            # in-between, and its own firmware says so ("input power of 63 W is
            # below the optimal operating range, control accuracy may
            # deviate"). Inside the hysteresis band the setpoint sits under the
            # floor while the packs stay engaged, and handing that straight on
            # is exactly how one pack ends up commanded 88 W. So the demand is
            # raised to the floor instead.
            #
            # That overshoots by a few tens of watts. The deadband absorbs it -
            # it is smaller than the deadband by construction on any sane
            # configuration - and a few tens of watts through a pack that is
            # regulating properly beats the same watts through one that is not.
            demand = sp
            if floor > 0 and abs(sp) < floor:
                demand = floor if sp > 0 else -floor

            if floor > 0 and not self._above_min_output and not self.fast_charge:
                flow = FLOW_CHARGE
                alloc = {n: 0 for n in online}
                self.status = "idle"
                # only when nothing better was already established. "Deadband"
                # or "packs full" explain the small setpoint; the floor is
                # then a consequence of the reason, not the reason itself.
                if self.active_policy == POLICY_GRID_ZERO:
                    self.active_policy = POLICY_MIN_OUTPUT
            elif sp > 0:  # discharge
                flow = FLOW_DISCHARGE
                weights = {
                    n: max(s.soc - self._discharge_floor(s), 0.0)
                    for n, s in online.items()
                    if self._may_discharge(n, s)
                }
                weights = self._one_pack_at_low_load(demand, weights, umax)
                alloc = self._distribute(demand, weights, umax, self._min_output)
                self.status = "discharging"
            elif sp < 0:  # charge
                flow = FLOW_CHARGE
                weights = {
                    n: max(s.charge_limit - s.soc, 0.0)
                    for n, s in online.items() if s.soc < s.charge_limit
                }
                alloc = self._distribute(-demand, weights, umax, self._min_output)
                self.status = "charging"
            else:
                flow = FLOW_CHARGE
                alloc = {n: 0 for n in online}
                self.status = "idle"

            # Last word on the floor, because a ceiling can undo it.
            #
            # `_distribute` drops a pack whose share falls under the floor and
            # re-splits, so the usual case is already handled. What it cannot
            # fix is the last pack standing being clamped by a ceiling of its
            # own - the fuse limit most often, a nearly-full pack otherwise.
            # Then one pack is left holding, say, 60 W, and 60 W is not a
            # smaller version of the job: it is a number the pack's firmware
            # rejects as below its operating range. Off is the honest answer.
            if floor > 0 and not self.fast_charge:
                alloc = {n: (v if abs(v) >= floor else 0) for n, v in alloc.items()}

            for name, s in online.items():
                cfg = cfg_by_name[name]
                await self._svc_select(cfg.flow_select, flow)
                await self._svc_number(cfg.target_number, alloc.get(name, 0))
                self._record(name, flow, alloc.get(name, 0))
                # started before the readback is looked at, so the round-trip
                # is timed from the command rather than from noticing it
                self._note_command(name, alloc.get(name, 0))

            _LOGGER.debug(
                "grid=%.0f W bias=%.0f -> error=%.0f W | setpoint=%.0f W (%s) | %s | %s",
                grid,
                self._bias,
                error,
                sp,
                self.status,
                flow,
                ", ".join(f"{n}={alloc.get(n, 0)} W" for n in online),
            )

            self.last_tick = dt_util.utcnow()
            self._log_tick(
                grid,
                error,
                sp,
                flow,
                alloc,
                online,
                observed_grid,
                other_power,
                bounds={
                    "sp_before_w": sp_before,
                    "sp_wanted_w": sp_wanted,
                    "sp_reason": sp_reason,
                    "gain": gain_used,
                    "upper_w": upper,
                    "lower_w": lower,
                    "free_discharge_w": free_dis,
                    "free_charge_w": free_chg,
                    "fuse_discharge_w": maxdis,
                    "fuse_charge_w": maxchg,
                    "unit_cap_w": dis_cap if sp > 0 else chg_cap,
                },
            )
            # after _log_tick, because that is what runs _check_ack and clears
            # the commands the packs did take
            self._check_writes(online)
            self._save_state()
            self._notify()
        except Exception:  # noqa: BLE001  -- never let the loop die silently
            _LOGGER.exception("Battery Management control tick failed")
            self.status = "degraded"
            self._notify()

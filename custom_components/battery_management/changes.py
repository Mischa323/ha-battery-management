"""Who changed which setting, and when (13 December).

"maak ook een log aan wie dit heeft aangepast als dat mogelijk is". On
12 December the SoC reserve went from 0 to about 60 %, in two steps, and the
packs stood still through the evening peak at 24 %. Nothing here could say who
had done it.

Every change to one of the integration's own settings - its numbers, switches
and selects - is written down with who made it, read from the change's
context the way Home Assistant's own logbook does:

- a person: the context carries their user id (the dashboard, the app, Assist);
- an automation or a script: its run context, remembered from the
  `automation_triggered` and `script_started` events it fired;
- the AI: an advice laid over the settings, from the adviser or the chat;
- the options: what changed under Configureren (Home Assistant does not say
  who, there);
- the integration itself: whatever is left.

One file a day in `config/battery_management_changes/`, the last changes on a
sensor for the AI card, and in the assistant's context, so the chat can answer
"wie heeft de reserve aangepast?".
"""
from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable
from datetime import datetime
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import callback
from homeassistant.util import dt as dt_util

from .assistant import KNOB_NAMES, AiLogbook

if TYPE_CHECKING:
    from homeassistant.core import Context, Event, HomeAssistant

_LOGGER = logging.getLogger(__name__)

# Home Assistant's own names for these, spelled out: they have not changed in
# years, and it keeps this module importable where only a sliver of Home
# Assistant is (the stubbed test run)
EVENT_STATE_CHANGED = "state_changed"
EVENT_ENTITY_REGISTRY_UPDATED = "entity_registry_updated"
STATE_UNAVAILABLE = "unavailable"
STATE_UNKNOWN = "unknown"

#: the domains a setting of ours lives in
WATCHED_DOMAINS = ("number", "switch", "select")
#: where the files go, under the config directory
CHANGES_DIRECTORY = "battery_management_changes"
#: how many day files are kept (only days with a change have one)
KEEP_DAYS = 400
#: how many changes the sensor and the card show
HISTORY_SIZE = 50
#: how many automation and script runs are remembered, to name a change by
ORIGINS = 200

EVENT_AUTOMATION_TRIGGERED = "automation_triggered"
EVENT_SCRIPT_STARTED = "script_started"

#: what "who" says for the AI's own sources
AI_SOURCES = {"ai": "AI-adviseur", "chat": "AI-chat"}

_NO_VALUE = (None, STATE_UNAVAILABLE, STATE_UNKNOWN)

#: options never written down by value: an API key does not belong in a log
SECRET_WORDS = ("key", "token", "password", "secret")


def describe(record: dict) -> str:
    """One line: "13-12 18:02 Mischa: SoC-reserve 60 → 0 %"."""
    try:
        when = dt_util.as_local(datetime.fromisoformat(record["at"])).strftime("%d-%m %H:%M")
    except (KeyError, TypeError, ValueError):
        when = "?"
    unit = f" {record['unit']}" if record.get("unit") else ""
    change = (
        f"{record.get('from')} → {record.get('to')}{unit}"
        if record.get("from") is not None
        else f"{record.get('to')}{unit}"
    )
    return f"{when} {record.get('who') or '?'}: {record.get('what') or '?'} {change}".strip()


class ChangeLog:
    """Watches the integration's settings and writes down who changed them."""

    def __init__(
        self,
        hass: "HomeAssistant",
        entry,
        directory: str | None = None,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.book = AiLogbook(
            hass, directory or hass.config.path(CHANGES_DIRECTORY), KEEP_DAYS
        )
        self.recent: deque[dict] = deque(maxlen=HISTORY_SIZE)
        self._on_change = on_change
        self._origins: OrderedDict[str, str] = OrderedDict()
        self._watched: set[str] = set()
        self._options = dict(getattr(entry, "options", {}) or {})
        self._unsubs: list[Callable[[], None]] = []

    # -- lifecycle ------------------------------------------------------------

    async def async_start(self) -> None:
        """Refill the recent changes from disk, then start listening."""
        try:
            for record in (await self.book.async_read(31))[-HISTORY_SIZE:]:
                self.recent.append(record)
        except Exception:  # noqa: BLE001 - a log must never stop the integration
            _LOGGER.debug("changes: could not read the earlier changes", exc_info=True)
        self._refresh_watched()
        bus = self.hass.bus
        self._unsubs = [
            bus.async_listen(EVENT_AUTOMATION_TRIGGERED, self._remember_origin),
            bus.async_listen(EVENT_SCRIPT_STARTED, self._remember_origin),
            bus.async_listen(
                EVENT_STATE_CHANGED, self._on_state_changed, event_filter=self._is_ours
            ),
            bus.async_listen(EVENT_ENTITY_REGISTRY_UPDATED, self._on_registry_updated),
        ]

    @callback
    def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs = []

    # -- what is watched --------------------------------------------------------

    @callback
    def _refresh_watched(self) -> None:
        from homeassistant.helpers import entity_registry as er

        registry = er.async_get(self.hass)
        self._watched = {
            entry.entity_id
            for entry in er.async_entries_for_config_entry(registry, self.entry.entry_id)
            if entry.domain in WATCHED_DOMAINS
        }

    @callback
    def _on_registry_updated(self, event: "Event") -> None:
        self._refresh_watched()

    @callback
    def _is_ours(self, event_data) -> bool:
        return event_data.get("entity_id") in self._watched

    # -- who --------------------------------------------------------------------

    @callback
    def _remember_origin(self, event: "Event") -> None:
        """An automation or script ran: remember its context, to name what it does."""
        kind = "automatisering" if event.event_type == EVENT_AUTOMATION_TRIGGERED else "script"
        name = event.data.get("name") or event.data.get("entity_id") or "?"
        self._origins[event.context.id] = f"{kind} '{name}'"
        while len(self._origins) > ORIGINS:
            self._origins.popitem(last=False)

    async def async_who(self, context: "Context | None") -> tuple[str, str]:
        """(who, by) for a context - by is user, automation, script or system."""
        if context is None:
            return "Battery Management zelf", "system"
        origin = self._origins.get(context.id) or (
            self._origins.get(context.parent_id) if context.parent_id else None
        )
        if context.user_id:
            name = await self._user_name(context.user_id)
            if origin:
                return f"{name} via {origin}", "user"
            return name, "user"
        if origin:
            return origin, origin.split(" ", 1)[0].replace("automatisering", "automation")
        return "Battery Management zelf", "system"

    async def _user_name(self, user_id: str) -> str:
        try:
            user = await self.hass.auth.async_get_user(user_id)
        except Exception:  # noqa: BLE001
            user = None
        if user is None:
            return "een gebruiker"
        if getattr(user, "system_generated", False):
            return f"systeem ({user.name})" if user.name else "systeem"
        return user.name or "een gebruiker"

    # -- recording ----------------------------------------------------------------

    async def _on_state_changed(self, event: "Event") -> None:
        old, new = event.data.get("old_state"), event.data.get("new_state")
        if old is None or new is None:
            return
        if old.state in _NO_VALUE or new.state in _NO_VALUE or old.state == new.state:
            return  # a start, a reload, or only the attributes moved
        who, by = await self.async_who(event.context)
        await self.async_record(
            what=new.attributes.get("friendly_name") or new.entity_id,
            before=_plain(old.state),
            after=_plain(new.state),
            unit=new.attributes.get("unit_of_measurement"),
            who=who,
            by=by,
            entity_id=new.entity_id,
        )

    async def async_record(
        self,
        *,
        what: str,
        after: Any,
        before: Any = None,
        who: str,
        by: str,
        unit: str | None = None,
        entity_id: str | None = None,
        note: str | None = None,
    ) -> dict:
        record = {
            "at": dt_util.utcnow().isoformat(),
            "what": what,
            "from": before,
            "to": after,
            "unit": unit,
            "who": who,
            "by": by,
        }
        if entity_id:
            record["entity_id"] = entity_id
        if note:
            record["note"] = note
        self.recent.append(record)
        _LOGGER.info("change: %s", describe(record))
        await self.book.async_write(record)
        if self._on_change is not None:
            self._on_change()
        return record

    async def async_advice(
        self, advice: dict | None, *, live: bool, context: "Context | None" = None
    ) -> None:
        """An advice laid over the settings, or taken off them."""
        if context is not None and (context.user_id or context.id in self._origins):
            who, by = await self.async_who(context)
        elif advice is not None:
            source = str(advice.get("source") or "ai")
            who, by = AI_SOURCES.get(source, source), "ai"
        else:
            who, by = "Battery Management zelf", "system"
        if advice is None:
            await self.async_record(what="AI-advies", after="ingetrokken", who=who, by=by)
            return
        values = ", ".join(
            f"{KNOB_NAMES.get(knob, knob)} {value:g}" for knob, value in advice["values"].items()
        )
        until = advice.get("until")
        try:
            until = dt_util.as_local(datetime.fromisoformat(until)).strftime("%d-%m %H:%M")
        except (TypeError, ValueError):
            pass
        await self.async_record(
            what="AI-advies" + (" (toegepast)" if live else " (schaduw, niet toegepast)"),
            after=f"{values} tot {until}",
            who=who,
            by=by,
            note=advice.get("reason"),
        )

    async def async_options(self, options: dict) -> None:
        """What changed under Configureren, before the reload that follows."""
        new = dict(options or {})
        keys = sorted(set(self._options) | set(new), key=str)
        for key in keys:
            if self._options.get(key) == new.get(key):
                continue
            secret = any(word in str(key).lower() for word in SECRET_WORDS)
            await self.async_record(
                what=f"optie {key}",
                before=None if secret else _plain(self._options.get(key)),
                after="(gewijzigd)" if secret else _plain(new.get(key)),
                who="via Configureren",
                by="options",
            )
        self._options = new

    # -- reading ------------------------------------------------------------------

    def report(self, count: int = HISTORY_SIZE) -> dict:
        changes = list(self.recent)[-count:]
        return {
            "changes": [
                {**{k: v for k, v in record.items() if k != "note"}, "said": describe(record)}
                for record in changes
            ],
        }

    def last(self) -> str | None:
        return describe(self.recent[-1])[:255] if self.recent else None

    def in_words(self, count: int = 8) -> list[str]:
        return [describe(record) for record in list(self.recent)[-count:]]


def _plain(value: Any) -> Any:
    """A state as a number where it is one, so "60.0" reads as 60."""
    if isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return value
        return int(number) if number.is_integer() else number
    return value

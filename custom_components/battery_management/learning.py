"""What the assistant learns from the house itself (6 December).

"kan je hem dat ook laten leren door de data met wat in het huis gebeurd". A
language model does not learn from data the way a person does; what it can do
is read a summary of it. So this works out, from what Home Assistant already
records, what the house does - and hands that to the model in plain Dutch with
every question:

- when somebody is home, per hour, weekdays and weekends apart, from the
  residents' history;
- how long the airco runs against the outdoor temperature, from their history;
- a diary of the days gone by - what came from the grid in the dear hours, how
  full the packs were when those began - beside what was advised then, so the
  model can see whether its advice was needed.

Everything here is a pure function over lists of `(time, state, attributes)`;
fetching from the recorder lives in the assistant, so these are tested without
a database.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from homeassistant.util import dt as dt_util

#: how far back the patterns are read
PROFILE_DAYS = 28
#: how long the diary is kept, and how much of it the model is shown
DIARY_DAYS = 14
MEMORY_DAYS = 7

#: an hour counts as "mostly" one way at these fractions
MOSTLY = 0.7
RARELY = 0.3

#: when an evening is, for the airco (local hours, end exclusive)
EVENING = (17, 23)

#: outdoor temperature bands, in °C
BANDS = ((None, 0), (0, 5), (5, 10), (10, 15), (15, None))

Change = tuple  # (datetime, state: str, attributes: dict)


# -- intervals ---------------------------------------------------------------------


def intervals_where(changes: list[Change], test, start: datetime, end: datetime) -> list[tuple]:
    """The stretches in [start, end) during which `test(state, attributes)` held."""
    out: list[tuple] = []
    ordered = sorted(changes, key=lambda c: c[0])
    for i, (moment, state, attrs) in enumerate(ordered):
        until = ordered[i + 1][0] if i + 1 < len(ordered) else end
        begin, finish = max(moment, start), min(until, end)
        if finish > begin and test(state, attrs or {}):
            out.append((begin, finish))
    return out


def union(stretches: list[tuple]) -> list[tuple]:
    out: list[list] = []
    for begin, finish in sorted(stretches):
        if out and begin <= out[-1][1]:
            out[-1][1] = max(out[-1][1], finish)
        else:
            out.append([begin, finish])
    return [tuple(s) for s in out]


def _overlap(stretches: list[tuple], begin: datetime, finish: datetime) -> float:
    """Seconds of `stretches` inside [begin, finish)."""
    total = 0.0
    for a, b in stretches:
        if b <= begin or a >= finish:
            continue
        total += (min(b, finish) - max(a, begin)).total_seconds()
    return total


def _local_hours(start: datetime, end: datetime):
    """Every whole local hour in [start, end), as (local start, utc start, utc end)."""
    local = dt_util.as_local(start).replace(minute=0, second=0, microsecond=0)
    if dt_util.as_utc(local) < start:
        local += timedelta(hours=1)
    while True:
        begin = dt_util.as_utc(local)
        finish = begin + timedelta(hours=1)
        if finish > end:
            return
        yield local, begin, finish
        local = dt_util.as_local(finish)


# -- who is home ------------------------------------------------------------------------


def presence_profile(people: dict[str, list[Change]], start: datetime, end: datetime) -> dict:
    """Per hour of the day, the share of the time somebody was home.

    Weekdays and weekends apart. "Home" is a person's state `home`; somebody
    whose phone was not tracked counts as away, the way the airco steward
    counts them too.
    """
    # from the first thing known, not the start of the window: hours before
    # any history would otherwise count as nobody home
    known = [c[0] for changes in people.values() for c in changes]
    if not known:
        return {"weekday": [None] * 24, "weekend": [None] * 24, "days": 0, "people": sorted(people)}
    start = max(start, min(known))
    home = union([
        stretch
        for changes in people.values()
        for stretch in intervals_where(changes, lambda s, a: s == "home", start, end)
    ])
    seconds = {"weekday": [0.0] * 24, "weekend": [0.0] * 24}
    counted = {"weekday": [0] * 24, "weekend": [0] * 24}
    days: set[date] = set()
    for local, begin, finish in _local_hours(start, end):
        kind = "weekend" if local.weekday() >= 5 else "weekday"
        seconds[kind][local.hour] += _overlap(home, begin, finish)
        counted[kind][local.hour] += 1
        days.add(local.date())
    return {
        kind: [
            round(seconds[kind][h] / (counted[kind][h] * 3600.0), 2) if counted[kind][h] else None
            for h in range(24)
        ]
        for kind in ("weekday", "weekend")
    } | {"days": len(days), "people": sorted(people)}


def _class(fraction: float | None) -> str:
    if fraction is None:
        return "onbekend"
    if fraction >= MOSTLY:
        return "meestal iemand thuis"
    if fraction <= RARELY:
        return "meestal niemand thuis"
    return "wisselend"


def _ranges(values: list) -> list[tuple[int, int, str]]:
    out: list[list] = []
    for hour, value in enumerate(values):
        label = _class(value)
        if out and out[-1][2] == label:
            out[-1][1] = hour + 1
        else:
            out.append([hour, hour + 1, label])
    return [tuple(r) for r in out]


def presence_text(profile: dict) -> str:
    """'Doordeweeks: 00-08 meestal iemand thuis, 08-17 meestal niemand thuis, ...'"""
    if not profile or not profile.get("days"):
        return ""
    parts = []
    for kind, label in (("weekday", "Doordeweeks"), ("weekend", "In het weekend")):
        ranges = _ranges(profile.get(kind) or [None] * 24)
        if all(r[2] == "onbekend" for r in ranges):
            continue
        parts.append(
            f"{label}: " + ", ".join(f"{a:02d}-{b:02d} u {what}" for a, b, what in ranges)
        )
    if not parts:
        return ""
    return (
        f"Wanneer er iemand thuis is (uit {profile['days']} dagen geschiedenis): "
        + ". ".join(parts) + "."
    )


# -- the airco against the outdoor temperature -------------------------------------------


def running(state: str, attrs: dict) -> bool:
    """An airco is running when it is on, and - where it says - not idle."""
    if state in ("off", "unavailable", "unknown", ""):
        return False
    action = attrs.get("hvac_action")
    return action not in ("idle", "off") if action is not None else True


def daily_means(changes: list[Change], start: datetime, end: datetime) -> dict[date, float]:
    """The time-weighted mean of a numeric sensor, per local day."""
    sums: dict[date, float] = {}
    weights: dict[date, float] = {}
    ordered = sorted(changes, key=lambda c: c[0])
    for i, (moment, state, _attrs) in enumerate(ordered):
        try:
            value = float(state)
        except (TypeError, ValueError):
            continue
        until = ordered[i + 1][0] if i + 1 < len(ordered) else end
        begin, finish = max(moment, start), min(until, end)
        while finish > begin:
            local = dt_util.as_local(begin)
            midnight = dt_util.as_utc(
                (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            )
            piece = min(finish, midnight)
            seconds = (piece - begin).total_seconds()
            sums[local.date()] = sums.get(local.date(), 0.0) + value * seconds
            weights[local.date()] = weights.get(local.date(), 0.0) + seconds
            begin = piece
    return {day: round(sums[day] / weights[day], 1) for day in sums if weights[day] > 3600}


def airco_profile(
    climates: dict[str, list[Change]],
    outdoor: list[Change],
    start: datetime,
    end: datetime,
) -> dict:
    """Hours a day the airco's ran, and how many of them in the evening, per
    band of outdoor temperature."""
    runs = union([
        stretch
        for changes in climates.values()
        for stretch in intervals_where(changes, running, start, end)
    ])
    temperatures = daily_means(outdoor, start, end)
    per_day: dict[date, dict] = {}
    for local, begin, finish in _local_hours(start, end):
        day = per_day.setdefault(local.date(), {"hours": 0.0, "evening": 0.0})
        seconds = _overlap(runs, begin, finish)
        day["hours"] += seconds / 3600.0
        if EVENING[0] <= local.hour < EVENING[1]:
            day["evening"] += seconds / 3600.0
    bands = []
    for low, high in BANDS:
        days = [
            per_day[d] for d, t in temperatures.items()
            if d in per_day and (low is None or t >= low) and (high is None or t < high)
        ]
        if not days:
            continue
        bands.append({
            "from": low, "to": high, "days": len(days),
            "hours": round(sum(d["hours"] for d in days) / len(days), 1),
            "evening_hours": round(sum(d["evening"] for d in days) / len(days), 1),
        })
    return {"bands": bands, "days": len(temperatures), "climates": sorted(climates)}


def _band_name(band: dict) -> str:
    if band["from"] is None:
        return f"onder {band['to']} °C"
    if band["to"] is None:
        return f"vanaf {band['from']} °C"
    return f"{band['from']}-{band['to']} °C"


def airco_text(profile: dict) -> str:
    if not profile or not profile.get("bands"):
        return ""
    return (
        f"Hoe lang de airco aan staat tegen de buitentemperatuur (gemiddeld per dag, "
        f"uit {profile['days']} dagen; 's avonds is {EVENING[0]}-{EVENING[1]} u): "
        + "; ".join(
            f"{_band_name(b)}: {b['hours']:g} uur, waarvan {b['evening_hours']:g} 's avonds "
            f"({b['days']} dagen)"
            for b in profile["bands"]
        )
        + "."
    )


# -- the diary --------------------------------------------------------------------------


def diary_add(
    diary: dict, now: datetime, seconds: float, grid_w: float | None,
    role: str | None, price: float | None, soc: float | None,
) -> None:
    """Add one moment to the day it belongs to.

    What came from the grid and went to it, by price role; how full the packs
    were when the dear hours began and how low they got in them.
    """
    day = diary.setdefault(dt_util.as_local(now).date().isoformat(), {
        "import_kwh": {"cheap": 0.0, "normal": 0.0, "dear": 0.0},
        "export_kwh": 0.0,
        "dear_cost_eur": 0.0,
        "soc_at_dear": None,
        "lowest_in_dear": None,
        "_was_dear": False,
    })
    role = role if role in ("cheap", "normal", "dear") else "normal"
    if grid_w is not None and seconds > 0:
        kwh = grid_w * seconds / 3_600_000.0
        if kwh >= 0:
            day["import_kwh"][role] = round(day["import_kwh"][role] + kwh, 4)
            if role == "dear" and price is not None:
                day["dear_cost_eur"] = round(day["dear_cost_eur"] + kwh * price, 4)
        else:
            day["export_kwh"] = round(day["export_kwh"] - kwh, 4)
    if role == "dear" and soc is not None:
        if not day["_was_dear"] and day["soc_at_dear"] is None:
            day["soc_at_dear"] = round(soc)
        low = day["lowest_in_dear"]
        day["lowest_in_dear"] = round(soc) if low is None else min(low, round(soc))
    day["_was_dear"] = role == "dear"
    for old in sorted(diary)[:-DIARY_DAYS]:
        del diary[old]


def _advice_line(record: dict) -> str | None:
    when = dt_util.as_local(datetime.fromisoformat(record["at"])).strftime("%H:%M")
    if record.get("action") == "advice":
        knobs = ", ".join(f"{k} {v:g}" for k, v in (record.get("advice") or {}).items())
        how = "toegepast" if record.get("applied") else "schaduw, niet toegepast"
        return f"om {when} adviseerde je {knobs} ({how})"
    if record.get("action") == "no_advice" and record.get("dropped"):
        return f"om {when} werd je advies weggelaten ({'; '.join(record['dropped'])})"
    return None


def memory_text(diary: dict, records: list[dict], today: date) -> str:
    """The days gone by, each with what happened and what was advised then."""
    by_day: dict[str, list[str]] = {}
    for record in records:
        if record.get("job") != "advice" or not record.get("at"):
            continue
        try:
            day = dt_util.as_local(datetime.fromisoformat(record["at"])).date().isoformat()
        except ValueError:
            continue
        line = _advice_line(record)
        if line:
            by_day.setdefault(day, []).append(line)
    lines = []
    days = sorted(d for d in set(diary) | set(by_day) if d < today.isoformat())[-MEMORY_DAYS:]
    for day in days:
        entry = diary.get(day) or {}
        label = f"{day[8:10]}-{day[5:7]}"
        facts = []
        imported = entry.get("import_kwh") or {}
        if entry:
            facts.append(f"in de dure uren {imported.get('dear', 0):.1f} kWh uit het net")
            if entry.get("soc_at_dear") is not None:
                facts.append(
                    f"accu bij begin dure uren {entry['soc_at_dear']} %, "
                    f"laagste {entry.get('lowest_in_dear')} %"
                )
        advice = by_day.get(day) or ["geen advies"]
        lines.append(f"- {label}: " + "; ".join(facts + advice[-3:]) + ".")
    if not lines:
        return ""
    return "Geheugen, de laatste dagen (wat er gebeurde, en wat je toen adviseerde):\n" + "\n".join(lines)

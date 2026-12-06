"""What the assistant learns from the house (6 December).

"kan je hem dat ook laten leren door de data met wat in het huis gebeurd". The
patterns are worked out by pure functions over what the recorder holds, so
four weeks of a household are written out here by hand and the summaries the
model would read are checked word for word.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from custom_components.battery_management import learning

#: a Monday, so the first five days are weekdays
START = datetime(2026, 11, 2, 0, 0, tzinfo=timezone.utc)
END = START + timedelta(days=28)


def household() -> dict[str, list]:
    """Two residents: out 08:30-17:00 on weekdays, home all weekend."""
    people = {}
    for person in ("person.mischa", "person.danielle"):
        changes = [(START - timedelta(hours=1), "home", {})]
        for d in range(28):
            day = START + timedelta(days=d)
            if day.weekday() < 5:
                changes.append((day.replace(hour=8, minute=30), "not_home", {}))
                changes.append((day.replace(hour=17), "home", {}))
        people[person] = changes
    return people


def test_intervals_and_their_union():
    changes = [(START, "home", {}), (START + timedelta(hours=8), "not_home", {}),
               (START + timedelta(hours=17), "home", {})]
    home = learning.intervals_where(changes, lambda s, a: s == "home", START,
                                    START + timedelta(hours=24))

    assert home == [(START, START + timedelta(hours=8)),
                    (START + timedelta(hours=17), START + timedelta(hours=24))]
    assert learning.union(home + [(START + timedelta(hours=7), START + timedelta(hours=9))]) == [
        (START, START + timedelta(hours=9)),
        (START + timedelta(hours=17), START + timedelta(hours=24)),
    ]


def test_who_is_home_per_hour_weekdays_and_weekends_apart():
    profile = learning.presence_profile(household(), START, END)

    assert profile["days"] == 28
    assert profile["weekday"][3] == 1.0
    assert profile["weekday"][8] == 0.5                 # out at half past eight
    assert profile["weekday"][12] == 0.0
    assert profile["weekday"][20] == 1.0
    assert profile["weekend"][12] == 1.0


def test_it_is_told_in_words():
    text = learning.presence_text(learning.presence_profile(household(), START, END))

    assert text.startswith("Wanneer er iemand thuis is (uit 28 dagen geschiedenis): ")
    assert "Doordeweeks: 00-08 u meestal iemand thuis, 08-09 u wisselend, " \
           "09-17 u meestal niemand thuis, 17-24 u meestal iemand thuis" in text
    assert "In het weekend: 00-24 u meestal iemand thuis" in text


def test_an_airco_runs_when_on_and_not_idle():
    assert learning.running("heat", {"hvac_action": "heating"})
    assert not learning.running("heat", {"hvac_action": "idle"})
    assert learning.running("cool", {})
    assert not learning.running("off", {})
    assert not learning.running("unavailable", {})


def test_the_airco_against_the_outdoor_temperature():
    """Cold days: the living room heats 17-23. Mild days: off."""
    climate, outdoor = [(START - timedelta(hours=1), "off", {})], []
    for d in range(28):
        day = START + timedelta(days=d)
        cold = d % 2 == 0
        outdoor.append((day, "2.0" if cold else "12.0", {}))
        if cold:
            climate.append((day.replace(hour=17), "heat", {"hvac_action": "heating"}))
            climate.append((day.replace(hour=23), "off", {}))

    profile = learning.airco_profile({"climate.woonkamer": climate}, outdoor, START, END)

    assert profile["days"] == 28
    cold, mild = profile["bands"]
    assert (cold["from"], cold["to"], cold["days"], cold["hours"], cold["evening_hours"]) == (0, 5, 14, 6.0, 6.0)
    assert (mild["from"], mild["to"], mild["hours"]) == (10, 15, 0.0)
    text = learning.airco_text(profile)
    assert "0-5 °C: 6 uur, waarvan 6 's avonds (14 dagen)" in text
    assert "10-15 °C: 0 uur, waarvan 0 's avonds (14 dagen)" in text


def test_a_daily_mean_is_weighted_by_time():
    changes = [(START, "0", {}), (START + timedelta(hours=18), "8", {})]

    means = learning.daily_means(changes, START, START + timedelta(days=1))

    assert means == {START.date(): 2.0}                  # 18 h at 0, 6 h at 8


def test_the_diary_keeps_what_came_from_the_grid_and_when():
    diary: dict = {}
    t = START.replace(hour=12)
    learning.diary_add(diary, t, 60, 1200, "normal", 0.41, 85)
    learning.diary_add(diary, t.replace(hour=17), 3600, 500, "dear", 0.52, 80)
    learning.diary_add(diary, t.replace(hour=18), 3600, 300, "dear", 0.52, 61)
    learning.diary_add(diary, t.replace(hour=19), 60, -600, "normal", 0.41, 60)

    day = diary[START.date().isoformat()]
    assert day["import_kwh"] == {"cheap": 0.0, "normal": 0.02, "dear": 0.8}
    assert day["dear_cost_eur"] == 0.416
    assert day["soc_at_dear"] == 80 and day["lowest_in_dear"] == 61
    assert day["export_kwh"] == 0.01


def test_the_memory_puts_each_day_beside_what_was_advised():
    diary: dict = {}
    learning.diary_add(diary, START.replace(hour=17), 3600, 1800, "dear", 0.52, 82)
    learning.diary_add(diary, START.replace(hour=18), 60, 0, "dear", 0.52, 21)
    records = [
        {"at": START.replace(hour=13, minute=5).isoformat(), "job": "advice",
         "action": "advice", "advice": {"minimum_charge": 60.0}, "applied": False},
        {"at": START.replace(hour=20, minute=44).isoformat(), "job": "advice",
         "action": "no_advice", "dropped": ["day_goal 25 weggelaten: meer inkopen loont niet"]},
        {"at": START.replace(hour=21).isoformat(), "job": "airco", "action": "nee"},
    ]

    text = learning.memory_text(diary, records, START.date() + timedelta(days=1))

    assert text.splitlines()[0].startswith("Geheugen, de laatste dagen")
    assert text.splitlines()[1] == (
        "- 02-11: in de dure uren 1.8 kWh uit het net; accu bij begin dure uren 82 %, "
        "laagste 21 %; om 13:05 adviseerde je minimum_charge 60 (schaduw, niet toegepast); "
        "om 20:44 werd je advies weggelaten (day_goal 25 weggelaten: meer inkopen loont niet)."
    )


def test_today_is_not_yet_memory_and_old_days_go():
    diary: dict = {}
    for d in range(20):
        learning.diary_add(diary, START + timedelta(days=d, hours=17), 60, 100, "dear", 0.5, 50)

    assert len(diary) == learning.DIARY_DAYS
    text = learning.memory_text(diary, [], (START + timedelta(days=19)).date())
    assert len(text.splitlines()) == 1 + learning.MEMORY_DAYS
    assert "21-11" not in text                           # today is not memory yet


def test_nothing_learned_says_nothing():
    assert learning.presence_text({}) == ""
    assert learning.airco_text({"bands": []}) == ""
    assert learning.memory_text({}, [], date(2026, 12, 6)) == ""


def test_hours_before_any_history_do_not_count_as_away():
    """A recorder that only goes back three days says three days, not 28 -
    and the weeks before are not 'nobody home'."""
    recent = START + timedelta(days=25)
    people = {"person.mischa": [(recent, "home", {})]}

    profile = learning.presence_profile(people, START, END)

    assert profile["days"] == 3
    assert profile["weekday"][3] == 1.0 or profile["weekend"][3] == 1.0
    assert learning.presence_profile({}, START, END)["days"] == 0

"""Chatting with the assistant (11 December).

"kan je ook maken dat we kunnen chatten met de ai zodat we kunnen navragen wat
de reden is enzo en misschien aanpassingen als we dat willen", and "kon hij
nou ook zeggen wanneer hij wel en niet ontlaad". The model gets the plan in
words, the advice standing and the assistant's last steps; asked to change
something it may, for at most a day and within the bounds - applied at once,
because the owner asked - and "zet terug" takes it back. The adviser leaves
the owner's word alone until it ends.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

from custom_components.battery_management.assistant import (
    CHAT_FIELDS,
    CHAT_SYSTEM,
    Assistant,
    AssistantError,
    Provider,
    compact,
)
from custom_components.battery_management.const import CONF_AI_ADVISER, CONF_AI_PROVIDER

from .test_trade_sell import trading  # noqa: F401


class Says(Provider):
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


def said(answer: str, action: str = "none", **knobs) -> dict:
    return {"answer": answer, "action": action, "hours": knobs.pop("hours", None),
            "minimum_charge": None, "sell_floor": None, "trade_margin": None,
            "price_margin": None, "day_goal": None, **knobs}


def helper(system, provider, tmp_path) -> Assistant:
    entry = SimpleNamespace(entry_id="x", data={},
                            options={CONF_AI_PROVIDER: "ollama", CONF_AI_ADVISER: True})
    return Assistant(system.hass, entry, system.coordinator, provider=provider,
                     logbook_dir=str(tmp_path))


def records(tmp_path) -> list[dict]:
    return [json.loads(line) for f in tmp_path.iterdir() for line in f.read_text().splitlines()]


async def test_a_question_gets_an_answer_from_what_it_knows(trading, tmp_path):
    system = trading()
    provider = Says(said("Vanavond levert de accu aan het huis tot 23:00."))
    bot = helper(system, provider, tmp_path)

    reply = await bot.async_chat("Wanneer ontlaad je vanavond?", "c1")

    assert reply == "Vanavond levert de accu aan het huis tot 23:00."
    (asked,) = provider.asked
    assert asked["system"] == CHAT_SYSTEM and asked["fields"] == CHAT_FIELDS
    assert asked["prompt"].startswith("Plan in woorden: ")
    assert "Vraag van de eigenaar: Wanneer ontlaad je vanavond?" in asked["prompt"]
    assert system.coordinator.advice_report()["state"] == "none"     # nothing changed
    (record,) = records(tmp_path)
    assert record["job"] == "chat" and record["action"] == "answered"
    assert bot.report()["history"][-1]["question"] == "Wanneer ontlaad je vanavond?"


async def test_the_conversation_is_remembered(trading, tmp_path):
    system = trading()
    provider = Says(said("Omdat de piek om 18:00 duur is."), said("Ja, morgen ook."))
    bot = helper(system, provider, tmp_path)

    await bot.async_chat("Waarom hou je de accu vast?", "c1")
    await bot.async_chat("En morgen?", "c1")

    second = provider.asked[1]["prompt"]
    assert "eigenaar: Waarom hou je de accu vast?" in second
    assert "assistent: Omdat de piek om 18:00 duur is." in second
    # another conversation starts afresh
    provider.answers.append(said("Hoi"))
    await bot.async_chat("Hallo", "c2")
    assert "(begin van het gesprek)" in provider.asked[2]["prompt"]


async def test_asked_to_change_something_it_does_and_it_applies_at_once(trading, tmp_path):
    system = trading()
    co = system.coordinator
    co.buy_ceiling_min = 25
    assert co.ai_advice_live is False                       # shadow for the adviser
    bot = helper(system, Says(said("Goed, ik zet minimaal laden op 40 %.", "set",
                                   minimum_charge=40, hours=6)), tmp_path)

    reply = await bot.async_chat("Zet minimaal laden tot vanavond op 40%", "c1")

    report = co.advice_report()
    assert report["state"] == "live" and report["source"] == "chat"
    assert co.buy_ceiling_min == 40                          # applied, though shadow is on
    assert co.own_value("minimum_charge") == 25              # the owner's own value stays
    assert "Aangepast tot" in reply and "minimaal laden 40" in reply
    assert records(tmp_path)[0]["action"] == "set"
    assert co.advice_text().startswith("live chat ")


async def test_out_of_bounds_is_not_changed(trading, tmp_path):
    system = trading()
    bot = helper(system, Says(said("Ik zet het op 95 %.", "set", minimum_charge=95)), tmp_path)

    reply = await bot.async_chat("Zet minimaal laden op 95%", "c1")

    assert "niet aangepast" in reply
    assert system.coordinator.advice_report()["state"] == "none"


async def test_zet_terug_takes_it_back(trading, tmp_path):
    system = trading()
    co = system.coordinator
    co.day_goal_kwh = 20
    bot = helper(system, Says(said("Dagdoel 30.", "set", day_goal=30),
                              said("Ik zet het terug.", "clear")), tmp_path)

    await bot.async_chat("Laad vandaag 30 kWh", "c1")
    assert co.day_goal_kwh == 30
    reply = await bot.async_chat("Zet terug", "c1")

    assert co.day_goal_kwh == 20
    assert "Teruggezet" in reply


async def test_the_adviser_leaves_the_owners_word_alone(trading, tmp_path):
    system = trading()
    co = system.coordinator
    adviser_answer = {"advise": True, "intents": ["minder_verkopen"], "reason": "piek",
                      "hours": 6, "minimum_charge": None, "sell_floor": 80,
                      "trade_margin": None, "price_margin": None, "day_goal": None}
    bot = helper(system, Says(said("Dagdoel 30.", "set", day_goal=30), adviser_answer), tmp_path)

    await bot.async_chat("Laad vandaag 30 kWh", "c1")
    await bot.async_advise()

    assert co.advice_report()["values"] == {"day_goal": 30.0}
    assert co.advice_report()["source"] == "chat"
    assert "je eigen aanpassing uit de chat geldt nog" in bot.report()["last_dropped"][0]


async def test_nothing_set_when_it_only_repeats_the_owners_values(trading, tmp_path):
    system = trading()
    co = system.coordinator
    co.sell_floor = 50
    bot = helper(system, Says(said("Staat al op 50.", "set", sell_floor=50)), tmp_path)

    reply = await bot.async_chat("Zet verkopen tot 50%", "c1")

    assert "al je eigen waarden" in reply
    assert co.advice_report()["state"] == "none"


async def test_without_a_provider_or_with_an_error_it_says_so(trading, tmp_path):
    system = trading()
    entry = SimpleNamespace(entry_id="x", data={}, options={})
    assert "nog geen AI ingesteld" in await Assistant(
        system.hass, entry, system.coordinator, logbook_dir=str(tmp_path)
    ).async_chat("Hallo", "c1")

    bot = helper(system, Says(AssistantError("cannot_connect", "weg")), tmp_path)
    reply = await bot.async_chat("Hallo", "c1")

    assert reply == "Dat lukte niet: de AI gaf geen antwoord (cannot_connect)."
    assert records(tmp_path)[-1]["action"] == "error"


def test_a_history_line_says_when_what_and_why():
    line = compact({
        "at": "2026-12-10T12:05:00+00:00", "job": "advice", "action": "advice",
        "answer": {"reason": "Inkopen loont niet."}, "advice": {"day_goal": 15.0},
        "until": "2026-12-10T23:00:00+00:00", "applied": False,
        "dropped": ["minimum_charge 30 weggelaten: dat is meer_inkopen"],
        "question": "x" * 5000,
    })

    assert line["job"] == "advice" and line["action"] == "advice"
    assert line["advice"] == {"day_goal": 15.0}
    assert line["reason"] == "Inkopen loont niet."
    assert line["dropped"] == ["minimum_charge 30 weggelaten: dat is meer_inkopen"]
    assert "question" not in line                 # the whole question stays in the logbook
    assert line["time"].endswith(":05")


async def test_the_plan_in_words_says_when_it_discharges(trading, tmp_path):
    system = trading()
    co = system.coordinator
    co.draw_profile = {h: 1200.0 for h in range(24)}
    co.draw_profile_weekend = dict(co.draw_profile)

    words = co.plan_words()

    assert words["now"] in {b["what"] for b in words["blocks"]}
    kinds = {b["what"].split(" ")[0] for b in words["blocks"]}
    assert kinds <= {"laadt", "verkoopt", "houdt", "accu", "levert"}
    first = words["blocks"][0]
    assert words["text"].startswith(f"{first['from']}-{first['to']} {first['what']}")
    assert co.ai_context()["plan_in_words"] == words["text"]

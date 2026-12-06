"""Structure of the translation files.

hassfest rejects an unexpected key outright, which costs a CI round trip to
find out. These checks cost half a second — a `desc` where `description` was
meant has already happened once.
"""
from __future__ import annotations

import ast
import json
import pathlib
import re

import pytest

COMPONENT = pathlib.Path(__file__).resolve().parents[1] / (
    "custom_components/battery_management"
)
FILES = [
    COMPONENT / "strings.json",
    COMPONENT / "translations/en.json",
    COMPONENT / "translations/nl.json",
]

#: what Home Assistant allows inside a config/options flow step
STEP_KEYS = {
    "title",
    "description",
    "data",
    "data_description",
    "menu_options",
    "submit",
    "section",
}


def load(path: pathlib.Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_steps_use_only_keys_home_assistant_accepts(path):
    data = load(path)
    for section in ("config", "options"):
        for name, step in data.get(section, {}).get("step", {}).items():
            unexpected = set(step) - STEP_KEYS
            assert not unexpected, f"{section}.{name}: {unexpected}"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_every_step_has_a_title(path):
    data = load(path)
    for section in ("config", "options"):
        for name, step in data.get(section, {}).get("step", {}).items():
            assert step.get("title"), f"{section}.{name}"


def test_the_languages_describe_the_same_thing():
    """A step or field that exists in one language and not the other shows up
    as a raw key in the interface."""
    english = load(FILES[1])
    dutch = load(FILES[2])

    for section in ("config", "options"):
        en_steps = english.get(section, {}).get("step", {})
        nl_steps = dutch.get(section, {}).get("step", {})
        assert set(en_steps) == set(nl_steps), section
        for name in en_steps:
            assert set(en_steps[name].get("data", {})) == set(
                nl_steps[name].get("data", {})
            ), f"{section}.{name}.data"


def test_english_and_dutch_offer_the_same_entity_states():
    english = load(FILES[1])["entity"]
    dutch = load(FILES[2])["entity"]

    assert set(english) == set(dutch)
    for domain, entities in english.items():
        for key, entity in entities.items():
            assert set(entity.get("state", {})) == set(
                dutch[domain][key].get("state", {})
            ), f"{domain}.{key}"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_every_field_is_explained(path):
    """A setting nobody can explain in a year is a setting nobody dares touch.

    Home Assistant renders `data_description` under each field, so this is the
    place the explanation belongs - not a wiki that drifts.
    """
    data = load(path)
    for section in ("config", "options"):
        for name, step in data.get(section, {}).get("step", {}).items():
            fields = set(step.get("data", {}))
            explained = set(step.get("data_description", {}))
            assert fields <= explained, f"{section}.{name}: {fields - explained}"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_no_explanation_without_a_field(path):
    """A leftover explanation means a field was renamed and this was missed."""
    data = load(path)
    for section in ("config", "options"):
        for name, step in data.get(section, {}).get("step", {}).items():
            orphans = set(step.get("data_description", {})) - set(step.get("data", {}))
            assert not orphans, f"{section}.{name}: {orphans}"


def test_the_two_languages_explain_the_same_fields():
    english = load(FILES[1])
    dutch = load(FILES[2])
    for section in ("config", "options"):
        for name, step in english.get(section, {}).get("step", {}).items():
            assert set(step.get("data_description", {})) == set(
                dutch[section]["step"][name].get("data_description", {})
            ), f"{section}.{name}"


def menu_options() -> set[str]:
    """The options menu as the flow actually declares it.

    Read out of the source rather than imported: this file runs against the
    stubbed Home Assistant too, where the config flow cannot be imported at all.
    """
    source = (COMPONENT / "config_flow.py").read_text(encoding="utf-8")
    listing = re.search(r"menu_options=\[(.*?)\]", source, re.S)
    assert listing, "could not find the options menu"
    return set(re.findall(r'"([^"]+)"', listing.group(1)))


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_every_menu_entry_has_a_label(path):
    """An untranslated menu entry renders as its raw key, which looks broken."""
    labels = load(path)["options"]["step"]["init"].get("menu_options", {})
    steps = load(path)["options"]["step"]

    assert menu_options() == set(labels)
    for name in labels:
        assert name in steps, f"menu points at a step that does not exist: {name}"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_every_policy_and_detection_state_is_named(path):
    """These are enum sensors: an untranslated state shows the bare slug on a
    dashboard, which is where somebody is trying to work out what the packs are
    doing."""
    from custom_components.battery_management.const import (
        PHASE_DETECT_STATES,
        POLICIES,
    )

    sensors = load(path)["entity"]["sensor"]
    assert set(POLICIES) <= set(sensors["active_policy"]["state"])
    assert set(PHASE_DETECT_STATES) <= set(sensors["phase_detection"]["state"])


def translation_keys(domain: str) -> set[str]:
    source = (COMPONENT / f"{domain}.py").read_text(encoding="utf-8")
    return set(re.findall(r'_attr_translation_key = "([^"]+)"', source))


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_translated_entities_are_reached_by_a_translation_key(path):
    """A translation nothing points at is a translation nobody ever sees.

    Home Assistant finds an entity's name and its states by its
    `translation_key`. An entity that does not set one is simply not looked up,
    and the file below can say whatever it likes: the dashboard keeps showing
    the English `_attr_name`, or the bare state slug. Both halves of the price
    ceiling were named in Dutch here for months and neither name ever appeared.
    """
    for domain, entities in load(path)["entity"].items():
        keys = translation_keys(domain)
        for key in entities:
            assert key in keys, f"{domain}.{key} is translated but nothing uses it"


def test_no_entity_names_itself_past_its_translation():
    """`_attr_name` wins over the translation, so setting both is setting none.

    This is the exact shape of that months-long bug: the key was there, the
    Dutch name was there, and one line of `_attr_name` above it meant Home
    Assistant never asked.
    """
    for path in sorted(COMPONENT.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            assigned = {
                target.id
                for statement in node.body
                if isinstance(statement, ast.Assign)
                for target in statement.targets
                if isinstance(target, ast.Name)
            }
            assert not {"_attr_name", "_attr_translation_key"} <= assigned, (
                f"{path.name}:{node.name} names itself past its translation"
            )


#: which options screen each schema fills in. Written out rather than derived,
#: so that moving a field between screens has to be a deliberate edit here too.
SCHEMAS = {
    "_control_schema": "control",
    "_battery_schema": "battery",
    "_logging_schema": "logging",
    "_dynamic_schema": "dynamic",
    "_solar_schema": "solar",
    "_trading_schema": "trading",
    "_phases_schema": "phases",
    "_price_entity_schema": "price_entity",
    "_shadow_schema": "shadow",
    "_ai_connection_schema": "ai_connection",
    "_ai_server_schema": "ai_server",
    "_ai_key_schema": "ai_key",
    "_ai_model_schema": "ai_model",
    "_ai_task_schema": "ai_task",
    "_ai_adviser_schema": "ai_adviser",
    "_ai_airco_schema": "ai_airco",
}


def schema_fields() -> dict[str, set[str]]:
    """Step -> the option keys its schema actually asks for.

    Read out of the source and resolved through `const`, so a field renamed on
    one side and not the other is a failure rather than a blank label.
    """
    from custom_components.battery_management import const

    tree = ast.parse((COMPONENT / "config_flow.py").read_text(encoding="utf-8"))
    functions = {
        node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
    }

    fields: dict[str, set[str]] = {}
    for name, step in SCHEMAS.items():
        assert name in functions, f"no {name} to fill in the {step} screen"
        fields[step] = {
            getattr(const, node.args[0].id)
            for node in ast.walk(functions[name])
            if isinstance(node, ast.Call)
            and getattr(node.func, "attr", "") in ("Optional", "Required")
            and node.args
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id.startswith("CONF_")
        }
    return fields


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_every_field_on_a_screen_is_named_and_explained(path):
    """A field with no label renders as its raw key, an explanation with no
    field renders as nothing at all. Splitting one long screen into several is
    exactly where a field goes missing from both."""
    steps = load(path)["options"]["step"]

    for step, fields in schema_fields().items():
        assert fields == set(steps[step]["data"]), step
        assert fields == set(steps[step]["data_description"]), step


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_selector_options_are_valid_translation_keys(path):
    """hassfest allows only [a-z0-9-_] in a key, not starting or ending with
    - or _. "1+3" cost a CI round trip on 3 December."""
    key = re.compile(r"^[a-z0-9]([a-z0-9_-]*[a-z0-9])?$")
    for name, selector in load(path).get("selector", {}).items():
        for option in selector.get("options", {}):
            assert key.match(option), f"selector.{name}.options.{option}"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_no_urls_in_the_strings(path):
    """hassfest refuses a URL in a translation: it has to come in through a
    description placeholder. A Ollama example address cost a CI round trip on
    6 December."""
    url = re.compile(r"\bhttps?://\S+")

    def walk(node, where):
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, f"{where}.{key}")
        elif isinstance(node, str):
            assert not url.search(node), f"{where}: {node}"

    walk(load(path), path.name)

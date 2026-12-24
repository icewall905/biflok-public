"""Blueprint data tests: the five watch kinds, daily digest and blank."""

from __future__ import annotations

import json

import pytest

from biflok import recurrence
from biflok.hive.bees import BEE_TEMPLATES
from biflok.hive.blueprints import (
    BLANK,
    BOARD_TURN,
    BOARD_TURN_DELIVERY,
    BOARD_TURN_INSTRUCTION,
    BOARD_TURN_RRULE,
    BLUEPRINTS,
    DAILY_DIGEST,
    DAILY_RULE,
    DIGEST_RULE,
    DIGEST_TOOLS,
    HOMELAB_INCIDENTS,
    MAIL_RULE,
    MAIL_TOOLS,
    NEW_MAIL,
    PACKAGE_TRACKING,
    PACKAGE_UPDATE,
    PAGE_CHANGE,
    PAGE_WORDS,
    PARCEL_RULE,
    PARCEL_WORDS,
    PRICE_BELOW,
    PRICE_DROP,
    PRICE_WORDS,
    PROBE_TOOLS,
    RELEASE_WATCH,
    MAIL_WORDS,
    RULES,
    SEARCH_FOR_NEW,
    WEB_PAGE_CHANGE,
    WEB_TOOLS,
    Blueprint,
    UnknownBlueprintError,
    blueprint_for_instruction,
    get_blueprint,
    list_blueprints,
    pick_blueprint,
)
from biflok.hive.probes.describe import FIELD_KINDS
from biflok.hive.seeds import AGENT_SEEDS
from biflok.hive.schema import (
    AutomationDef,
    HiveContext,
    ProbeSpec,
    TriggerSpec,
    contains_secret,
    secret_path,
)
from biflok.watch_templates import (
    DAILY_RULE as TEMPLATE_DAILY_RULE,
    MAIL_RULE as TEMPLATE_MAIL_RULE,
    MAIL_TOOLS as TEMPLATE_MAIL_TOOLS,
    NEW_MAIL as TEMPLATE_NEW_MAIL,
    PAGE_WORDS as TEMPLATE_PAGE_WORDS,
    PACKAGE_TRACKING as TEMPLATE_PACKAGE_TRACKING,
    PARCEL_RULE as TEMPLATE_PARCEL_RULE,
    PRICE_DROP as TEMPLATE_PRICE_DROP,
    SEARCH_FOR_NEW as TEMPLATE_SEARCH_FOR_NEW,
    WEB_PAGE_CHANGE as TEMPLATE_WEB_PAGE_CHANGE,
    WEB_TOOLS as TEMPLATE_WEB_TOOLS,
    WatchTemplate,
    default_condition,
    default_rule,
    default_tools,
    list_templates,
    pick,
)

EXPECTED_WATCH_ORDER = [
    WEB_PAGE_CHANGE,
    SEARCH_FOR_NEW,
    PACKAGE_TRACKING,
    PRICE_DROP,
    NEW_MAIL,
]
ALL_BLUEPRINTS = [
    *EXPECTED_WATCH_ORDER, DAILY_DIGEST, BLANK,
    RELEASE_WATCH, PACKAGE_UPDATE, PAGE_CHANGE, PRICE_BELOW, HOMELAB_INCIDENTS,
    BOARD_TURN,
]
NEW_PROBE_BLUEPRINTS = [
    RELEASE_WATCH, PACKAGE_UPDATE, PAGE_CHANGE, PRICE_BELOW, HOMELAB_INCIDENTS,
]

EXPECTED_TEMPLATES = {
    WEB_PAGE_CHANGE: {
        "title": "A page that changes",
        "instruction": ("Read {url} and tell me what changed there since the last run. "
                        "Quote only what changed."),
        "tools": WEB_TOOLS,
        "repeat": DAILY_RULE,
        "condition": "change",
        "extraction": '{"title": "the page title", "changed": "the lines that are different"}',
    },
    SEARCH_FOR_NEW: {
        "title": "Search for something new",
        "instruction": ("Search for new {topic} and tell me what appeared since the last run. "
                        "Name where you found it."),
        "tools": WEB_TOOLS,
        "repeat": DAILY_RULE,
        "condition": "change",
        "extraction": ('{"found": "the newest match", "source": "where it was found", '
                       '"date": "when it was published"}'),
    },
    PACKAGE_TRACKING: {
        "title": "A parcel on its way",
        "instruction": ("Read {url} and tell me where the parcel {number} is. Report its newest "
                        "status and the day it arrives."),
        "tools": WEB_TOOLS,
        "repeat": PARCEL_RULE,
        "condition": "change",
        "extraction": ('{"status": "the status the carrier shows", "last_event": "the newest event", '
                       '"eta": "the day it arrives"}'),
    },
    PRICE_DROP: {
        "title": "A price to watch",
        "instruction": ("Read the price of {item} at {url} and tell me what it costs now. "
                        "Report the price alone."),
        "tools": WEB_TOOLS,
        "repeat": DAILY_RULE,
        "condition": "change",
        "extraction": ('{"price": "the price as a number", '
                       '"currency": "the three-letter currency code"}'),
    },
    NEW_MAIL: {
        "title": "New mail from someone",
        "instruction": ("Search my mail for new messages from {who} about {topic} and read the "
                        "ones that match. Report only the messages that came in since {since}."),
        "tools": MAIL_TOOLS,
        "repeat": MAIL_RULE,
        "condition": "change",
        "extraction": ('{"last_uid": "the uid of the newest matching message", '
                       '"from": "who sent it", "subject": "what it is about"}'),
    },
}


def _context_for(blueprints: list[Blueprint]) -> dict:
    tools = {tool for blueprint in blueprints for tool in blueprint.tools}
    known = tools | {"notify.decide"}
    bee_ids = {blueprint.bee_id for blueprint in blueprints} | {"homelab"}
    return {
        "known_tools": known,
        "person_tools": {"alice": known},
        "bee_lookup": {
            bee_id: {"enabled": True, "tool_grants": sorted(known)} for bee_id in bee_ids
        },
        "person_exists": {"alice"},
    }


def test_blueprints_contain_the_twelve_expected_kinds_in_order():
    assert list(BLUEPRINTS) == ALL_BLUEPRINTS
    assert [entry["id"] for entry in list_blueprints()] == ALL_BLUEPRINTS
    assert len(BLUEPRINTS) == 13
    for blueprint_id, blueprint in BLUEPRINTS.items():
        assert blueprint.id == blueprint_id
        assert blueprint.title
        assert blueprint.description
        assert blueprint.instruction
        if blueprint_id != BOARD_TURN:
            assert blueprint.tools
        assert blueprint.rrule.startswith("FREQ=")
        assert blueprint.timezone == "UTC"
        assert blueprint.condition in {"change", "match", "always"}
        assert blueprint.bee_id
        assert len(blueprint.description.splitlines()) == 1


def test_each_blueprint_validates_through_trigger_and_automation_schema():
    bee_ids = {template["id"] for template in BEE_TEMPLATES} | {
        entry["id"] for entry in AGENT_SEEDS
    }
    context = _context_for(list(BLUEPRINTS.values()))
    for blueprint in BLUEPRINTS.values():
        assert blueprint.bee_id in bee_ids, blueprint.id
        assert all(isinstance(tool, str) and tool for tool in blueprint.tools)
        trigger = TriggerSpec.model_validate({
            "type": "schedule",
            "rrule": blueprint.rrule,
            "timezone": blueprint.timezone,
        })
        assert trigger.type == "schedule"
        definition = AutomationDef.model_validate({
            "slug": f"blueprint-{blueprint.id.replace('_', '-')}",
            "person_key": "alice",
            "title": blueprint.title,
            "kind": blueprint.kind,
            "bee_id": blueprint.bee_id,
            "instruction": blueprint.instruction,
            "tools": list(blueprint.tools),
            "trigger": trigger.model_dump(),
            "condition": blueprint.condition,
        }, context=HiveContext(**context))
        assert definition.kind == blueprint.kind
        assert definition.bee_id == blueprint.bee_id


def test_list_blueprints_is_json_serializable_and_has_the_read_fields():
    listed = list_blueprints()
    encoded = json.dumps(listed)
    assert json.loads(encoded) == listed
    for entry in listed:
        for key in (
            "id", "title", "description", "kind", "instruction", "tools", "default_tools",
            "rrule", "timezone", "condition", "bee", "bee_id", "family", "keywords",
            "extraction", "probe",
        ):
            assert key in entry, (entry["id"], key)
        assert isinstance(entry["tools"], list)
        assert isinstance(entry["keywords"], list)
        assert entry["bee"] == entry["bee_id"]
        assert entry["default_tools"] == entry["tools"]
        assert entry["timezone"] == "UTC"


def test_watch_blueprints_preserve_the_existing_template_values():
    assert list_templates() == [
        WatchTemplate(
            key=blueprint_id,
            title=expected["title"],
            instruction=expected["instruction"],
            tools=expected["tools"],
            repeat=expected["repeat"],
            condition=expected["condition"],
            extraction=expected["extraction"],
        )
        for blueprint_id, expected in EXPECTED_TEMPLATES.items()
    ]
    for blueprint_id, expected in EXPECTED_TEMPLATES.items():
        blueprint = get_blueprint(blueprint_id)
        assert blueprint.kind == "watch"
        assert blueprint.title == expected["title"]
        assert blueprint.instruction == expected["instruction"]
        assert blueprint.tools == expected["tools"]
        assert blueprint.rrule == expected["repeat"]
        assert blueprint.condition == expected["condition"]
        assert blueprint.extraction == expected["extraction"]
        assert blueprint.timezone == "UTC"
        assert blueprint.family == blueprint_id
    assert TEMPLATE_MAIL_TOOLS == MAIL_TOOLS
    assert TEMPLATE_WEB_TOOLS == WEB_TOOLS
    assert TEMPLATE_DAILY_RULE == DAILY_RULE
    assert TEMPLATE_MAIL_RULE == MAIL_RULE
    assert TEMPLATE_PARCEL_RULE == PARCEL_RULE
    assert TEMPLATE_WEB_PAGE_CHANGE == WEB_PAGE_CHANGE
    assert TEMPLATE_SEARCH_FOR_NEW == SEARCH_FOR_NEW
    assert TEMPLATE_PACKAGE_TRACKING == PACKAGE_TRACKING
    assert TEMPLATE_PRICE_DROP == PRICE_DROP
    assert TEMPLATE_NEW_MAIL == NEW_MAIL
    assert TEMPLATE_PAGE_WORDS == PAGE_WORDS


def test_watch_pick_values_and_rules_are_unchanged():
    cases = (
        ("Check the status page every day", WEB_PAGE_CHANGE),
        ("Tell me when the ticket page changes", WEB_PAGE_CHANGE),
        ("Search the web for a new Qwen4 release", SEARCH_FOR_NEW),
        ("Tell me when Qwen4 27B is released", SEARCH_FOR_NEW),
        ("Keep an eye on the tracking for this parcel", PACKAGE_TRACKING),
        ("Tell me when the parcel from Bring is here", PACKAGE_TRACKING),
        ("Tell me when the price of that kettle drops", PRICE_DROP),
        ("Tell me when the kettle costs less", PRICE_DROP),
        ("Tell me when a new email arrives from the bank", NEW_MAIL),
        ("Watch my inbox for invoices", NEW_MAIL),
        ("Tell me about newsletters from the school", NEW_MAIL),
        ("Check the mailbox manufacturer's news", SEARCH_FOR_NEW),
        ("Watch the price on that page", WEB_PAGE_CHANGE),
        ("Watch the price of this parcel", PRICE_DROP),
        ("Watch this parcel arrive", PACKAGE_TRACKING),
    )
    for instruction, key in cases:
        template = pick(instruction)
        blueprint = pick_blueprint(instruction)
        assert template is not None
        assert blueprint is not None
        assert template.key == key
        assert blueprint.id == key
        assert blueprint_for_instruction(instruction) == blueprint
        assert get_blueprint(key) == blueprint
    for instruction in ("", "   ", None):
        assert pick(instruction) is None
        assert pick_blueprint(instruction) is None
        assert blueprint_for_instruction(instruction) is None
    assert RULES == (
        (PAGE_WORDS, WEB_PAGE_CHANGE),
        (PRICE_WORDS, PRICE_DROP),
        (PARCEL_WORDS, PACKAGE_TRACKING),
        (MAIL_WORDS, NEW_MAIL),
    )
    assert default_tools(None) == WEB_TOOLS
    assert default_rule(None) == DAILY_RULE
    assert default_condition(None) == "change"
    assert recurrence.describe(MAIL_RULE) == "every 15 minutes"
    assert recurrence.describe(PARCEL_RULE) == "every 2 hours"


def test_daily_digest_blueprint_fields():
    entry = get_blueprint(DAILY_DIGEST).to_dict()
    assert entry["id"] == "daily_digest"
    assert entry["title"] == "Daily digest"
    assert entry["kind"] == "digest"
    assert entry["bee"] == entry["bee_id"] == "sentinel"
    assert entry["tools"] == list(DIGEST_TOOLS)
    assert entry["tools"] == ["hive.automation.list", "hive.automation.history"]
    assert entry["rrule"] == DIGEST_RULE == "FREQ=DAILY;BYHOUR=5;BYMINUTE=0"
    assert entry["timezone"] == "UTC"
    assert entry["condition"] == "always"
    assert entry["family"] is None
    assert entry["keywords"] == []
    assert "changed in the Hive" in entry["instruction"]
    assert all(tool.startswith("hive.automation.") for tool in entry["tools"])
    assert all("write" not in tool for tool in entry["tools"])


def test_blank_blueprint_fields():
    entry = get_blueprint(BLANK).to_dict()
    assert entry["id"] == "blank"
    assert entry["title"] == "Blank"
    assert entry["kind"] == "custom"
    assert entry["bee"] == entry["bee_id"] == "worker"
    assert entry["instruction"] == "Describe what you want this automation to do."
    assert entry["condition"] == "change"
    assert entry["rrule"] == DAILY_RULE == "FREQ=DAILY;BYHOUR=9;BYMINUTE=0"
    assert entry["timezone"] == "UTC"
    assert entry["tools"] == list(WEB_TOOLS)
    assert entry["family"] is None
    assert entry["keywords"] == []


EXPECTED_PROBE_BLUEPRINTS = {
    RELEASE_WATCH: {
        "title": "Tell me when something is released",
        "instruction": ("A new release of {repo} appeared. Say what's new in one or two lines "
                        "and decide whether I need to hear it today."),
        "bee_id": "sentinel",
        "probe_kind": "github_release",
        "fields": ["repo"],
    },
    PACKAGE_UPDATE: {
        "title": "Package updates",
        "instruction": ("{package} has a new version. Mention breaking changes if the notes "
                        "say so."),
        "bee_id": "sentinel",
        "probe_kind": "pypi",
        "fields": ["kind", "package"],
    },
    PAGE_CHANGE: {
        "title": "Alert when a page changes",
        "instruction": "The watched part of {url} changed. Say what changed.",
        "bee_id": "sentinel",
        "probe_kind": "http",
        "fields": ["url", "selector"],
    },
    PRICE_BELOW: {
        "title": "Price below a number",
        "instruction": ("The price is now {value}. Ping me now only if it is below "
                        "{threshold}; otherwise log it."),
        "bee_id": "sentinel",
        "probe_kind": "http",
        "fields": ["url", "mode", "selector", "json_path", "threshold"],
    },
    HOMELAB_INCIDENTS: {
        "title": "New homelab incidents",
        "instruction": ("New or changed incidents. Ping now for critical ones; digest the "
                        "rest."),
        "bee_id": "homelab",
        "probe_kind": "syndex",
        "fields": ["filter"],
    },
}


def test_probe_blueprint_fields_and_templates():
    assert set(EXPECTED_PROBE_BLUEPRINTS) == set(NEW_PROBE_BLUEPRINTS)
    for blueprint_id in NEW_PROBE_BLUEPRINTS:
        expected = EXPECTED_PROBE_BLUEPRINTS[blueprint_id]
        entry = get_blueprint(blueprint_id).to_dict()
        assert entry["id"] == blueprint_id
        assert entry["title"] == expected["title"]
        assert entry["instruction"] == expected["instruction"]
        assert entry["bee"] == entry["bee_id"] == expected["bee_id"]
        assert entry["tools"] == entry["default_tools"] == list(PROBE_TOOLS) == ["notify.decide"]
        assert entry["condition"] == "always"
        assert entry["kind"] == "routine"
        assert entry["family"] == blueprint_id
        assert entry["rrule"] == DAILY_RULE
        assert entry["timezone"] == "UTC"
        template = entry["probe"]
        assert isinstance(template, dict)
        assert template["kind"] == expected["probe_kind"]
        fields = template["fields"]
        assert isinstance(fields, list)
        assert [item["name"] for item in fields] == expected["fields"]
        for descriptor in fields:
            assert set(descriptor) >= {"name", "label", "kind"}
            assert descriptor["label"]
            assert descriptor["kind"] in FIELD_KINDS
            if descriptor["kind"] == "select":
                assert descriptor["options"]
                assert all(isinstance(option, str) for option in descriptor["options"])
    for blueprint_id in [*EXPECTED_WATCH_ORDER, DAILY_DIGEST, BLANK]:
        assert get_blueprint(blueprint_id).to_dict()["probe"] is None
        assert get_blueprint(blueprint_id).probe is None


def test_probe_templates_describe_the_expected_gaps():
    release = get_blueprint(RELEASE_WATCH).probe
    assert release == {
        "kind": "github_release",
        "fields": [{"name": "repo", "label": "Repository", "kind": "text"}],
    }
    package = get_blueprint(PACKAGE_UPDATE).probe
    assert package["kind"] == "pypi"
    assert package["fields"][0]["name"] == "kind"
    assert package["fields"][0]["kind"] == "select"
    assert package["fields"][0]["options"] == ["pypi", "npm", "docker_tag"]
    assert package["fields"][1]["name"] == "package"
    assert package["fields"][1]["kind"] == "text"

    page = get_blueprint(PAGE_CHANGE).probe
    assert page["kind"] == "http"
    assert page["mode"] == "selector"
    assert [item["name"] for item in page["fields"]] == ["url", "selector"]
    assert [item["kind"] for item in page["fields"]] == ["url", "text"]

    price = get_blueprint(PRICE_BELOW).probe
    assert price["kind"] == "http"
    by_name = {item["name"]: item for item in price["fields"]}
    assert set(by_name) == {"url", "mode", "selector", "json_path", "threshold"}
    assert by_name["url"]["kind"] == "url"
    assert by_name["mode"]["kind"] == "select"
    assert by_name["mode"]["options"] == ["selector", "json_path"]
    assert by_name["selector"]["kind"] == "text"
    assert by_name["json_path"]["kind"] == "text"
    assert by_name["threshold"]["kind"] == "number"

    homelab = get_blueprint(HOMELAB_INCIDENTS).probe
    assert homelab["kind"] == "syndex"
    assert homelab["query"] == "incidents"
    assert homelab["fields"] == [
        {"name": "filter", "label": "Filter (optional)", "kind": "text"},
    ]


def test_probe_templates_can_build_valid_probe_specs():
    cases = {
        RELEASE_WATCH: {"repo": "home-assistant/core"},
        PACKAGE_UPDATE: {"package": "fixture-pkg"},
        PAGE_CHANGE: {
            "url": "https://93.184.216.34/page",
            "selector": "#title",
        },
        PRICE_BELOW: {
            "url": "https://93.184.216.34/price",
            "mode": "json_path",
            "json_path": "price",
        },
        HOMELAB_INCIDENTS: {"filter": "jellyfin"},
    }
    for blueprint_id, extra in cases.items():
        template = get_blueprint(blueprint_id).probe
        assert template is not None
        base = {key: value for key, value in template.items() if key not in {"kind", "fields"}}
        spec = ProbeSpec.model_validate({"kind": template["kind"], **base, **extra})
        assert spec.kind == template["kind"]


def test_board_turn_blueprint_fields():
    entry = get_blueprint(BOARD_TURN).to_dict()
    assert entry["id"] == "board_turn"
    assert entry["title"] == "Board turn"
    assert entry["kind"] == "board_turn"
    assert entry["bee"] == entry["bee_id"] == "coordinator"
    assert entry["instruction"] == BOARD_TURN_INSTRUCTION
    assert "board.forums" in entry["instruction"]
    assert "Never repeat what you already posted" in entry["instruction"]
    assert entry["tools"] == entry["default_tools"] == []
    assert entry["rrule"] == BOARD_TURN_RRULE == "FREQ=DAILY;BYHOUR=12;BYMINUTE=0"
    assert entry["timezone"] == "UTC"
    assert entry["condition"] == "always"
    assert entry["delivery"] == BOARD_TURN_DELIVERY == {
        "mode": "silent", "channels": None, "quiet_hours": True,
    }
    assert entry["family"] is None
    assert entry["probe"] is None
    assert "generated per agent" in entry["description"].lower()
    # Other blueprints keep their default delivery (notification).
    assert get_blueprint(BLANK).to_dict()["delivery"] is None


def test_unknown_blueprint_raises_an_error():
    with pytest.raises(UnknownBlueprintError) as caught:
        get_blueprint("missing_blueprint")
    assert "missing_blueprint" in str(caught.value)
    assert isinstance(caught.value, KeyError)
    assert isinstance(caught.value, ValueError)


def test_blueprints_hold_no_secrets():
    for entry in list_blueprints():
        assert secret_path(entry) is None
        assert not contains_secret(json.dumps(entry))
    for blueprint in BLUEPRINTS.values():
        assert secret_path(blueprint.to_dict()) is None

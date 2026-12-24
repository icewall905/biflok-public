"""Pure schema tests for the Hive's bees, automations, triggers, budgets and patches.

Every fixture here is synthetic: fake person keys, fake tool ids and fake channel tokens.
No database, network, Home Assistant, Matrix or notification adapter is touched.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from biflok.hive.schema import (
    AutomationDef,
    AutomationPatch,
    BeeDef,
    BeePatch,
    Budget,
    DeliverySpec,
    HiveContext,
    ScheduleTrigger,
    TriggerSpec,
    WebhookTrigger,
    apply_automation_patch,
    apply_bee_patch,
    apply_patch,
    contains_secret,
    is_reserved_trigger,
)

KNOWN_TOOLS = {
    "web_search", "web.fetch", "ha.state", "mail.search", "mail.read", "hive.write",
    "watches.create",
}


def hive_context(**overrides):
    context = {
        "known_tools": set(KNOWN_TOOLS),
        "person_tools": {
            "alice": {"web_search", "web.fetch", "ha.*", "mail.*", "watches.create"},
            "bob": {"web_search"},
        },
        "bee_lookup": {
            "worker": {
                "enabled": True,
                "tool_grants": [
                    "web_search", "web.fetch", "ha.*", "mail.*", "watches.create",
                ],
            },
            "scout": {"enabled": True, "tool_grants": ["web_search", "web.fetch"]},
            "sleepy": {"enabled": False, "tool_grants": ["web_search"]},
            "hive-worker": {"enabled": True, "tool_grants": ["hive.write"]},
        },
        "delivery_channels": {
            "alice": {"console", "phone", "matrix", "!room:example", "office"},
            "bob": {"console"},
        },
        "person_exists": {"alice", "bob"},
    }
    context.update(overrides)
    return context


def bee_data(**overrides):
    data = {
        "id": "scout",
        "name": "Scout",
        "role": "scout",
        "description": "Searches the web for new things.",
    }
    data.update(overrides)
    return data


def automation_data(**overrides):
    data = {
        "slug": "daily-auto-search",
        "person_key": "alice",
        "title": "Daily auto-search",
        "instruction": "Search for a new car under 150 000 kr.",
        "trigger": {"type": "manual"},
    }
    data.update(overrides)
    return data


def rejects(model, data, *, context=None, match=None):
    with pytest.raises(ValidationError) as caught:
        model.model_validate(data, context=context)
    if match is not None:
        assert match in str(caught.value)
    return caught.value


# --- Budget -----------------------------------------------------------------


def test_budget_defaults_match_the_standing_task_limits():
    budget = Budget()
    assert budget.model_dump() == {
        "max_seconds": 60, "max_output_tokens": 4096, "max_tool_calls": 6,
    }


def test_budget_accepts_partial_fields_and_fills_the_rest():
    budget = Budget.model_validate({"max_tool_calls": 0})
    assert (budget.max_seconds, budget.max_output_tokens, budget.max_tool_calls) == (60, 4096, 0)


def test_budget_caps_each_field():
    for field in ("max_seconds", "max_output_tokens", "max_tool_calls"):
        with pytest.raises(ValidationError):
            Budget.model_validate({field: 10**9})
    for field in ("max_seconds", "max_output_tokens"):
        with pytest.raises(ValidationError):
            Budget.model_validate({field: 1})
    with pytest.raises(ValidationError):
        Budget.model_validate({"max_tool_calls": -1})


def test_budget_accepts_the_exact_maxima():
    budget = Budget(max_seconds=300, max_output_tokens=32768, max_tool_calls=32)
    assert (budget.max_seconds, budget.max_output_tokens, budget.max_tool_calls) == (300, 32768, 32)


def test_budget_rejects_non_integer_values_and_extra_fields():
    for bad in ({"max_seconds": "60"}, {"max_seconds": 60.0}, {"max_seconds": True}):
        with pytest.raises(ValidationError):
            Budget.model_validate(bad)
    with pytest.raises(ValidationError):
        Budget.model_validate({"unknown": 1})


# --- BeeDef -----------------------------------------------------------------


def test_bee_defaults():
    bee = BeeDef.model_validate(bee_data())
    assert bee.model_dump() == {
        "id": "scout", "name": "Scout", "role": "scout", "kind": "custom", "mascot": "bee",
        "accent": "honey",
        "description": "Searches the web for new things.", "skills": [], "prompt": "",
        "model_role": "primary", "tool_grants": [],
        "budget": {"max_seconds": 60, "max_output_tokens": 4096, "max_tool_calls": 6},
        "colony_role": None, "owner_person": None, "enabled": True, "seeded_from": None,
        "tool_pack": None, "avatar": None, "tagline": None,
        "rev": 1,
    }


def test_bee_full_definition_with_context():
    data = bee_data(
        id="meal-planner", name="Meal Planner", role="planner", mascot="planner",
        accent="teal", description="Plans the week's meals.", skills=["planning", "recipes"],
        prompt="You plan meals.", model_role="fallback", tool_grants=["web_search", "ha.*"],
        budget={"max_seconds": 120, "max_output_tokens": 2048, "max_tool_calls": 3},
        colony_role="scout", owner_person="alice", enabled=False, seeded_from="brand-planner",
        rev=4,
    )
    bee = BeeDef.model_validate(data, context=hive_context())
    assert (bee.id, bee.role, bee.colony_role, bee.owner_person, bee.rev) == (
        "meal-planner", "planner", "scout", "alice", 4,
    )
    assert bee.enabled is False


def test_bee_id_rejects_bad_slugs():
    for bad in ("A", "Scout", "1scout", "scout_1", "scout!", "a", "x" * 41):
        rejects(BeeDef, bee_data(id=bad))
    assert BeeDef.model_validate(bee_data(id="a" + "b" * 39)).id == "a" + "b" * 39


def test_bee_rejects_unknown_role():
    rejected = rejects(BeeDef, bee_data(role="queen"))
    assert "role" in str(rejected)


def test_bee_rejects_bad_mascot_and_accent():
    rejects(BeeDef, bee_data(mascot="butterfly"))
    rejects(BeeDef, bee_data(accent="purple"))


def test_bee_rejects_empty_name_and_overlong_description():
    rejects(BeeDef, bee_data(name="   "))
    rejects(BeeDef, bee_data(name="x" * 121))
    rejects(BeeDef, bee_data(description="x" * 501))


def test_bee_skills_limit_and_uniqueness():
    bee = BeeDef.model_validate(bee_data(skills=["one", "two", "three"]))
    assert bee.skills == ["one", "two", "three"]
    rejects(BeeDef, bee_data(skills=["one", "two", "three", "four"]))
    rejects(BeeDef, bee_data(skills=["one", "one"]))
    rejects(BeeDef, bee_data(skills=[""]))


def test_bee_prompt_boundary_is_12000_chars():
    assert len(BeeDef.model_validate(bee_data(prompt="x" * 12000)).prompt) == 12000
    rejects(BeeDef, bee_data(prompt="x" * 12001))


def test_bee_rejects_secret_in_prompt_without_echoing_it():
    secret = "sk-" + "a" * 24
    caught = rejects(BeeDef, bee_data(prompt=f"Use this key {secret} please"), match="secret")
    assert secret not in str(caught)


def test_bee_rejects_secret_in_description():
    token = "eyJhbGciOiJIUzI1NiJ9.abcdefghijklmnop.abcdefghijklmnop"
    rejects(BeeDef, bee_data(description=f"Bearer {token}"), match="secret")


def test_bee_tool_grants_accept_exact_ids_and_prefixes():
    bee = BeeDef.model_validate(
        bee_data(tool_grants=["web_search", "ha.*", "mail.read"]),
        context=hive_context(),
    )
    assert bee.tool_grants == ["web_search", "ha.*", "mail.read"]


def test_bee_tool_grants_reject_unknown_tool_with_context():
    rejects(
        BeeDef,
        bee_data(tool_grants=["no_such_tool"]),
        context=hive_context(),
        match="Unknown tool",
    )
    rejects(
        BeeDef,
        bee_data(tool_grants=["nope.*"]),
        context=hive_context(),
        match="Unknown tool pattern",
    )


def test_bee_tool_grants_reject_bad_patterns():
    for bad in ("*", "ha.*.*", "HA.*", "web search", ""):
        rejects(BeeDef, bee_data(tool_grants=[bad]))


def test_bee_tool_grants_may_not_exceed_the_owner():
    rejects(
        BeeDef,
        bee_data(owner_person="alice", tool_grants=["hive.write"]),
        context=hive_context(),
        match="not permitted for 'alice'",
    )
    accepted = BeeDef.model_validate(
        bee_data(owner_person="alice", tool_grants=["web_search", "ha.*"]),
        context=hive_context(),
    )
    assert accepted.owner_person == "alice"


def test_bee_household_owner_skips_person_grant_check():
    bee = BeeDef.model_validate(
        bee_data(owner_person=None, tool_grants=["hive.write"]),
        context=hive_context(),
    )
    assert bee.owner_person is None


def test_bee_owner_must_exist_in_context():
    rejects(
        BeeDef,
        bee_data(owner_person="carol"),
        context=hive_context(),
        match="Unknown person",
    )


def test_bee_budget_and_rev_validation():
    bee = BeeDef.model_validate(bee_data(budget={"max_seconds": 300}))
    assert bee.budget.max_seconds == 300
    rejects(BeeDef, bee_data(budget={"max_seconds": 301}))
    rejects(BeeDef, bee_data(budget={"max_output_tokens": 127}))
    rejects(BeeDef, bee_data(budget={"max_tool_calls": 33}))
    rejects(BeeDef, bee_data(rev=0))
    rejects(BeeDef, bee_data(rev=-1))


# --- AutomationDef ----------------------------------------------------------


def test_automation_defaults():
    automation = AutomationDef.model_validate(automation_data())
    assert automation.model_dump() == {
        "slug": "daily-auto-search", "person_key": "alice", "title": "Daily auto-search",
        "kind": "custom", "bee_id": "worker",
        "instruction": "Search for a new car under 150 000 kr.",
        "tools": [], "trigger": {"type": "manual"}, "condition": "change",
        "match_hint": None,
        "delivery": {"mode": "notify", "channels": None, "quiet_hours": True},
        "budget": None, "probe": None, "status": "active", "expires_at": None,
        "max_runs": None, "rev": 1,
    }


def test_automation_full_definition_with_context():
    data = automation_data(
        slug="sunday-deals", title="Sunday deals digest", kind="digest", bee_id="scout",
        instruction="Summarise the week's deals.", tools=["web_search", "web.fetch"],
        trigger={
            "type": "schedule", "rrule": "FREQ=WEEKLY;BYDAY=SU;BYHOUR=9",
            "timezone": "Europe/Copenhagen", "until": "2030-01-01T08:00:00Z",
        },
        condition="match", match_hint="a price below 150 000 kr",
        delivery={"mode": "notify", "channels": ["matrix", "console"], "quiet_hours": False},
        budget={"max_seconds": 90, "max_output_tokens": 2000, "max_tool_calls": 4},
        status="paused", expires_at="2030-01-01T08:00:00Z", max_runs=20, rev=3,
    )
    automation = AutomationDef.model_validate(data, context=hive_context())
    assert (automation.kind, automation.bee_id, automation.condition, automation.status) == (
        "digest", "scout", "match", "paused",
    )
    assert automation.delivery.channels == ["matrix", "console"]
    assert automation.budget is not None and automation.budget.max_seconds == 90
    assert automation.rev == 3


def test_automation_slug_rejects_bad_slugs():
    for bad in ("Daily", "daily_auto", "1daily", "d", "x" * 65):
        rejects(AutomationDef, automation_data(slug=bad))
    assert AutomationDef.model_validate(automation_data(slug="a" * 64)).slug == "a" * 64


def test_automation_person_must_not_be_household():
    rejects(AutomationDef, automation_data(person_key="household"), match="person")


def test_automation_instruction_boundary_is_8000_chars():
    assert len(
        AutomationDef.model_validate(automation_data(instruction="x" * 8000)).instruction
    ) == 8000
    rejects(AutomationDef, automation_data(instruction="x" * 8001))


def test_automation_instruction_must_not_be_blank():
    rejects(AutomationDef, automation_data(instruction="   \n "))


def test_automation_rejects_secret_in_instruction_without_echoing_it():
    secret = "ghp_" + "b" * 24
    caught = rejects(
        AutomationDef,
        automation_data(instruction=f"Use the token {secret} to search"),
        match="secret",
    )
    assert secret not in str(caught)


def test_automation_rejects_secret_in_title_and_match_hint():
    rejects(AutomationDef, automation_data(title="Key sk-" + "c" * 24), match="secret")
    rejects(
        AutomationDef,
        automation_data(condition="match", match_hint="password: hunter2secret"),
        match="secret",
    )


def test_automation_rejects_unknown_tool():
    rejects(
        AutomationDef,
        automation_data(tools=["no_such_tool"]),
        context=hive_context(),
        match="Unknown tool",
    )


def test_automation_tool_may_not_exceed_person_permissions():
    context = hive_context(
        bee_lookup={
            "worker": {"enabled": True, "tool_grants": ["hive.write", "web_search"]},
        }
    )
    rejects(
        AutomationDef,
        automation_data(tools=["hive.write"]),
        context=context,
        match="not permitted for 'alice'",
    )


def test_automation_tool_may_not_exceed_bee_grants():
    rejects(
        AutomationDef,
        automation_data(bee_id="scout", tools=["ha.state"]),
        context=hive_context(),
        match="not granted to bee 'scout'",
    )


def test_automation_bee_must_exist_and_be_enabled():
    rejects(
        AutomationDef,
        automation_data(bee_id="ghost"),
        context=hive_context(),
        match="Unknown bee",
    )
    rejects(
        AutomationDef,
        automation_data(bee_id="sleepy"),
        context=hive_context(),
        match="disabled",
    )


def test_automation_person_must_exist():
    rejects(
        AutomationDef,
        automation_data(person_key="carol"),
        context=hive_context(),
        match="Unknown person",
    )


def test_automation_delivery_channel_must_exist_for_person():
    rejects(
        AutomationDef,
        automation_data(delivery={"mode": "notify", "channels": ["telegram"]}),
        context=hive_context(),
        match="does not exist for 'alice'",
    )


def test_automation_delivery_accepts_valid_channels_and_null_default():
    context = hive_context()
    with_default = AutomationDef.model_validate(automation_data(), context=context)
    assert with_default.delivery.channels is None
    with_channels = AutomationDef.model_validate(
        automation_data(delivery={"mode": "notify", "channels": ["matrix", "console"]}),
        context=context,
    )
    assert with_channels.delivery.channels == ["matrix", "console"]
    speaking = AutomationDef.model_validate(
        automation_data(delivery={"mode": "speak", "channels": ["office"]}),
        context=context,
    )
    assert speaking.delivery.mode == "speak"


def test_automation_budget_is_optional_and_capped():
    context = hive_context()
    assert AutomationDef.model_validate(automation_data(budget=None), context=context).budget is None
    fitted = AutomationDef.model_validate(
        automation_data(budget={"max_seconds": 300, "max_output_tokens": 32768, "max_tool_calls": 32}),
        context=context,
    )
    assert fitted.budget is not None and fitted.budget.max_tool_calls == 32
    rejects(
        AutomationDef,
        automation_data(budget={"max_seconds": 301}),
        context=context,
    )


def test_automation_rejects_invalid_kind_status_condition_and_tools():
    for field, value in (
        ("kind", "magic"),
        ("status", "running"),
        ("condition", "sometimes"),
    ):
        rejects(AutomationDef, automation_data(**{field: value}))
    rejects(AutomationDef, automation_data(tools=["ha.*"]))
    rejects(AutomationDef, automation_data(tools=["web_search", "web_search"]))


def test_automation_max_runs_and_expires_validation():
    context = hive_context()
    accepts = AutomationDef.model_validate(
        automation_data(max_runs=1, expires_at="2030-01-01T09:00:00+01:00"),
        context=context,
    )
    assert accepts.max_runs == 1
    rejects(AutomationDef, automation_data(max_runs=0), context=context)
    rejects(AutomationDef, automation_data(expires_at="2030-01-01T09:00:00"), context=context)


# --- TriggerSpec ------------------------------------------------------------


def test_schedule_trigger_defaults_timezone_and_until():
    trigger = TriggerSpec.model_validate({
        "type": "schedule", "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
    })
    assert trigger.type == "schedule"
    assert trigger.is_reserved is False
    assert trigger.root.timezone == "UTC"
    assert trigger.root.until is None
    assert not is_reserved_trigger(trigger)


def test_schedule_trigger_canonicalises_timezone_name():
    trigger = TriggerSpec.model_validate({
        "type": "schedule", "rrule": "FREQ=DAILY", "timezone": "europe/copenhagen",
    })
    assert trigger.root.timezone == "Europe/Copenhagen"


def test_schedule_trigger_until_must_be_timezone_aware():
    TriggerSpec.model_validate({
        "type": "schedule", "rrule": "FREQ=DAILY", "until": "2030-01-01T09:00:00Z",
    })
    rejects(TriggerSpec, {
        "type": "schedule", "rrule": "FREQ=DAILY", "until": "2030-01-01T09:00:00",
    })


def test_schedule_trigger_rejects_malformed_rrules():
    for rule in (
        "not a rule",
        "BYHOUR=9",
        "FREQ=NOPE",
        "FREQ=DAILY;INTERVAL=abc",
        "FREQ=DAILY;INTERVAL=0",
        "FREQ=DAILY;COUNT=0",
        "FREQ=DAILY;BYDAY=XX",
    ):
        rejects(TriggerSpec, {"type": "schedule", "rrule": rule})


def test_schedule_trigger_rejects_unknown_timezone():
    rejects(TriggerSpec, {
        "type": "schedule", "rrule": "FREQ=DAILY", "timezone": "Mars/Olympus",
    })


def test_schedule_trigger_honours_five_minute_floor():
    rejects(TriggerSpec, {
        "type": "schedule", "rrule": "FREQ=MINUTELY;INTERVAL=4",
    }, context={"max_runs_per_day": 500})
    accepted = TriggerSpec.model_validate({
        "type": "schedule", "rrule": "FREQ=MINUTELY;INTERVAL=5",
    }, context={"max_runs_per_day": 500})
    assert accepted.type == "schedule"
    rejects(TriggerSpec, {
        "type": "schedule", "rrule": "FREQ=HOURLY;BYMINUTE=0,1,2,3,4,5",
    }, context={"max_runs_per_day": 500})


def test_schedule_trigger_default_daily_cap_is_96_runs():
    accepted = TriggerSpec.model_validate({
        "type": "schedule", "rrule": "FREQ=MINUTELY;INTERVAL=15",
    })
    assert accepted.type == "schedule"
    rejects(TriggerSpec, {
        "type": "schedule", "rrule": "FREQ=MINUTELY;INTERVAL=14",
    }, match="at most 96 times per day")
    rejects(TriggerSpec, {
        "type": "schedule", "rrule": "FREQ=HOURLY;BYMINUTE=0,10,20,30,40,50",
    }, match="at most 96 times per day")


def test_schedule_trigger_rejects_secondly_and_subminute_bysecond():
    rejects(TriggerSpec, {"type": "schedule", "rrule": "FREQ=SECONDLY"})
    rejects(TriggerSpec, {
        "type": "schedule", "rrule": "FREQ=MINUTELY;INTERVAL=15;BYSECOND=0,30",
    })
    TriggerSpec.model_validate({
        "type": "schedule", "rrule": "FREQ=MINUTELY;INTERVAL=15;BYSECOND=0",
    })


def test_manual_trigger_accepts_only_its_type():
    trigger = TriggerSpec.model_validate({"type": "manual"})
    assert trigger.type == "manual" and trigger.is_reserved is False
    rejects(TriggerSpec, {"type": "manual", "rrule": "FREQ=DAILY"})


def test_webhook_trigger_requires_a_settings_key_reference():
    trigger = TriggerSpec.model_validate({
        "type": "webhook", "secret_ref": "automation.webhook.daily",
    })
    assert trigger.type == "webhook"
    assert trigger.root.secret_ref == "automation.webhook.daily"
    rejects(TriggerSpec, {"type": "webhook"})
    rejects(TriggerSpec, {"type": "webhook", "secret_ref": "bad key with spaces"})
    rejects(TriggerSpec, {"type": "webhook", "secret_ref": ""})


def test_webhook_trigger_rejects_an_inline_secret_field():
    rejects(TriggerSpec, {
        "type": "webhook", "secret_ref": "automation.webhook.daily",
        "secret": "not-allowed",
    })


def test_webhook_secret_ref_rejects_secret_looking_value():
    rejects(TriggerSpec, {
        "type": "webhook", "secret_ref": "sk-" + "d" * 24,
    }, match="secret")


def test_trigger_discriminator_rejects_unknown_type():
    rejects(TriggerSpec, {"type": "cron", "rrule": "FREQ=DAILY"})
    rejects(TriggerSpec, {})


@pytest.mark.parametrize("kind", ["mail", "after"])
def test_reserved_trigger_types_are_accepted_but_flagged(kind):
    trigger = TriggerSpec.model_validate({"type": kind})
    assert trigger.type == kind
    assert trigger.is_reserved is True
    assert is_reserved_trigger(trigger) is True
    assert is_reserved_trigger({"type": kind}) is True
    assert is_reserved_trigger(kind) is True


def test_reserved_trigger_accepts_its_body_and_scans_for_secrets():
    trigger = TriggerSpec.model_validate({
        "type": "after", "automation_id": 7,
    })
    assert trigger.model_dump() == {"type": "after", "automation_id": 7}
    rejects(TriggerSpec, {
        "type": "mail",
        "query": "Bearer " + "e" * 30,
    }, match="secret")


def test_reserved_helper_is_false_for_ordinary_triggers():
    assert is_reserved_trigger({"type": "schedule", "rrule": "FREQ=DAILY"}) is False
    assert is_reserved_trigger(ScheduleTrigger(rrule="FREQ=DAILY")) is False
    assert is_reserved_trigger(WebhookTrigger(secret_ref="automation.webhook.daily")) is False


# --- DeliverySpec -----------------------------------------------------------


def test_delivery_supports_all_four_modes():
    assert DeliverySpec().model_dump() == {
        "mode": "notify", "channels": None, "quiet_hours": True,
    }
    assert DeliverySpec(mode="silent").channels is None
    assert DeliverySpec(mode="inbox").mode == "inbox"
    assert DeliverySpec(mode="speak", channels=["office"]).channels == ["office"]


def test_delivery_rejects_an_unknown_mode():
    rejects(DeliverySpec, {"mode": "shout"})


def test_delivery_speak_requires_an_area_channel():
    rejects(DeliverySpec, {"mode": "speak"})
    rejects(DeliverySpec, {"mode": "speak", "channels": []})


def test_delivery_channels_are_unique_and_bounded():
    rejects(DeliverySpec, {"mode": "notify", "channels": ["console", "console"]})
    rejects(DeliverySpec, {
        "mode": "notify", "channels": [f"channel-{index}" for index in range(33)],
    })


def test_delivery_quiet_hours_accepts_false():
    delivery = DeliverySpec(mode="notify", quiet_hours=False)
    assert delivery.quiet_hours is False


def test_delivery_standalone_validates_channels_against_context():
    context = {"person_key": "alice", "delivery_channels": {"alice": {"console"}}}
    valid = DeliverySpec.model_validate(
        {"mode": "notify", "channels": ["console"]}, context=context,
    )
    assert valid.channels == ["console"]
    rejects(
        DeliverySpec,
        {"mode": "notify", "channels": ["telegram"]},
        context=context,
        match="does not exist for 'alice'",
    )


# --- Patch helpers ----------------------------------------------------------


def test_automation_patch_changes_only_the_provided_fields():
    context = hive_context()
    base = AutomationDef.model_validate(
        automation_data(
            tools=["web_search"], match_hint=None, max_runs=10,
            budget={"max_seconds": 90},
        ),
        context=context,
    )
    patch = AutomationPatch.model_validate(
        {"instruction": "Also search bilbasen.dk.", "condition": "always"},
        context=context,
    )
    updated = patch.apply(base, context=context)
    assert updated.instruction == "Also search bilbasen.dk."
    assert updated.condition == "always"
    assert updated.title == base.title
    assert updated.tools == ["web_search"]
    assert updated.trigger.model_dump() == base.trigger.model_dump()
    assert updated.budget == base.budget
    assert updated.rev == base.rev


def test_automation_patch_rejects_a_bad_rrule():
    rejects(AutomationPatch, {
        "trigger": {"type": "schedule", "rrule": "FREQ=MINUTELY;INTERVAL=2"},
    }, match="at most every 5 minutes")


def test_automation_patch_rejects_a_secret_without_echoing_it():
    secret = "sk-" + "f" * 24
    caught = rejects(
        AutomationPatch,
        {"instruction": f"Use {secret} while searching"},
        match="secret",
    )
    assert secret not in str(caught)


def test_automation_patch_rejects_an_unknown_tool():
    rejects(
        AutomationPatch,
        {"tools": ["no_such_tool"]},
        context=hive_context(),
        match="Unknown tool",
    )


def test_automation_patch_rejects_explicit_null_for_required_fields():
    for field in ("title", "kind", "bee_id", "instruction", "tools", "trigger", "condition",
                  "delivery", "status"):
        with pytest.raises(ValidationError):
            AutomationPatch.model_validate({field: None})


def test_automation_patch_can_clear_nullable_fields():
    context = hive_context()
    base = AutomationDef.model_validate(
        automation_data(
            condition="match", match_hint="a price below 150k", max_runs=5,
            budget={"max_seconds": 90}, expires_at="2030-01-01T09:00:00Z",
        ),
        context=context,
    )
    patch = AutomationPatch.model_validate(
        {"match_hint": None, "max_runs": None, "budget": None, "expires_at": None},
        context=context,
    )
    updated = apply_automation_patch(base, patch, context=context)
    assert updated.match_hint is None
    assert updated.max_runs is None
    assert updated.budget is None
    assert updated.expires_at is None


def test_automation_patch_rejects_extra_fields_and_rev():
    rejects(AutomationPatch, {"rev": 2})
    rejects(AutomationPatch, {"unknown": 1})


def test_automation_patch_apply_validates_the_merged_definition():
    context = hive_context()
    base = AutomationDef.model_validate(automation_data(), context=context)
    with pytest.raises(ValidationError):
        apply_automation_patch(base, {"bee_id": "sleepy"}, context=context)
    with pytest.raises(ValidationError):
        apply_automation_patch(
            base, {"delivery": {"mode": "notify", "channels": ["telegram"]}}, context=context,
        )
    with pytest.raises(ValidationError):
        apply_automation_patch(base, {"tools": ["hive.write"]}, context=context)


def test_bee_patch_changes_only_the_provided_fields():
    context = hive_context()
    base = BeeDef.model_validate(bee_data(skills=["search"]), context=context)
    patch = BeePatch.model_validate(
        {"prompt": "You search carefully.", "skills": ["research", "search"]},
        context=context,
    )
    updated = patch.apply(base, context=context)
    assert updated.prompt == "You search carefully."
    assert updated.skills == ["research", "search"]
    assert updated.id == base.id and updated.name == base.name
    assert updated.tool_grants == base.tool_grants and updated.rev == base.rev


def test_bee_patch_rejects_secret_and_invalid_skill_lists():
    rejects(BeePatch, {"prompt": "sk-" + "g" * 24}, match="secret")
    rejects(BeePatch, {"skills": ["one", "two", "three", "four"]})
    rejects(BeePatch, {"skills": ["one", "one"]})


def test_bee_patch_can_clear_owner_person_and_nullable_fields():
    context = hive_context()
    base = BeeDef.model_validate(
        bee_data(owner_person="alice", colony_role="scout", seeded_from="brand-scout"),
        context=context,
    )
    updated = apply_bee_patch(
        base, {"owner_person": None, "colony_role": None, "seeded_from": None}, context=context,
    )
    assert updated.owner_person is None
    assert updated.colony_role is None
    assert updated.seeded_from is None


def test_bee_patch_rejects_unknown_grant_and_required_nulls():
    rejects(
        BeePatch,
        {"tool_grants": ["no_such_tool"]},
        context=hive_context(),
        match="Unknown tool",
    )
    for field in ("name", "role", "mascot", "accent", "description", "skills", "prompt",
                  "model_role", "tool_grants", "budget", "enabled"):
        with pytest.raises(ValidationError):
            BeePatch.model_validate({field: None})


def test_apply_patch_dispatches_and_rejects_the_wrong_patch_kind():
    context = hive_context()
    bee = BeeDef.model_validate(bee_data(), context=context)
    automation = AutomationDef.model_validate(automation_data(), context=context)
    assert apply_patch(bee, {"prompt": "New"}, context=context).prompt == "New"
    assert apply_patch(
        automation, {"title": "Renamed"}, context=context,
    ).title == "Renamed"
    with pytest.raises(TypeError):
        apply_patch(bee, AutomationPatch(), context=context)
    with pytest.raises(TypeError):
        apply_patch(automation, BeePatch(), context=context)


def test_context_can_be_a_hive_context_dataclass():
    context = HiveContext(
        known_tools={"web_search"},
        person_tools={"alice": {"web_search"}},
        bee_lookup={"worker": {"enabled": True, "tool_grants": ["web_search"]}},
        delivery_channels={"alice": {"console"}},
        person_exists={"alice"},
    )
    automation = AutomationDef.model_validate(
        automation_data(tools=["web_search"]), context=context,
    )
    assert automation.tools == ["web_search"]
    with pytest.raises(ValidationError):
        AutomationDef.model_validate(automation_data(tools=["web.fetch"]), context=context)


def test_secret_scanner_covers_common_credential_shapes_and_leaves_prose_alone():
    for text in (
        "__HA_TOKEN_ab12cd34__",
        "eyJhbGciOiJIUzI1NiJ9.abcdefghijklmnop.abcdefghijklmnop",
        "-----BEGIN RSA PRIVATE KEY-----",
        "sk-" + "h" * 24,
        "ghp_" + "i" * 24,
        "xoxb-1234567890-abcdef",
        "AKIAABCDEFGHIJKLMNOP",
        "Bearer " + "j" * 30,
        "password: correct-horse",
        "api_key = abcdef123456",
    ):
        assert contains_secret(text) is True, text
    for text in (
        "Search for a new car under 150 000 kr.",
        "Use the password reset flow.",
        "Bear with me while I look.",
        "sk-short",
        "token: abc",
    ):
        assert contains_secret(text) is False, text


def test_automation_definitions_are_pure_and_do_not_require_context():
    automation = AutomationDef.model_validate(automation_data())
    assert automation.bee_id == "worker"
    assert automation.delivery.mode == "notify"

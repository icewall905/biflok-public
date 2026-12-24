"""HB-32: the Health bee's clicked page actions (08 §8.4)."""

from biflok.hive import bee_console


def test_health_page_actions_are_the_clicked_health_writes():
    assert bee_console.PAGE_ACTIONS["health"] == ("health.weight_log", "health.manual_entry")
    available = {name: object() for name in (
        "health.profile_get", "health.weight_log", "health.manual_entry")}
    granted, actions = bee_console.allowed_ids(["health.profile_get"], "health", available)  # type: ignore[arg-type]
    assert granted == {"health.profile_get"}
    assert actions == {"health.weight_log", "health.manual_entry"}
    granted, actions = bee_console.allowed_ids(["health.*"], "health", available)  # type: ignore[arg-type]
    assert granted == {"health.profile_get", "health.weight_log", "health.manual_entry"}
    assert actions == set()

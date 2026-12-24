"""UP-32: a bee's ``model_role`` names the endpoint that answers.

Every endpoint here is a stubbed ``httpx.MockTransport``; nothing leaves the process.
"""

import asyncio
import logging

import httpx
from pydantic import ValidationError

from biflok import llm, model_settings
from biflok.config import Backend, Settings
from biflok.settings_store import SecretBox


def deployment() -> Settings:
    return Settings(
        api_key="fixture",
        primary=Backend(url="http://primary.test/v1", model="primary-model"),
        fallback=Backend(url="http://fallback.test/v1", model="fallback-model"),
    )


def test_the_role_map_defaults_to_primary_and_fallback():
    saved = model_settings.ModelSettings()
    assert saved.role_endpoints == {"primary": "primary", "fallback": "fallback"}
    assert model_settings.DEFAULT_ROLE_ENDPOINTS == {"primary": "primary", "fallback": "fallback"}


def test_saved_settings_without_a_role_map_upgrade_to_the_defaults():
    # What an older Biflok left in the settings row: no ``role_endpoints`` member at all.
    legacy = {"fallback_mode": "deployment", "attempt_timeout": 12, "tools_enabled": True}
    saved = model_settings.ModelSettings.model_validate(legacy)
    assert saved.role_endpoints == model_settings.DEFAULT_ROLE_ENDPOINTS
    resolved = model_settings.resolve(deployment(), saved, SecretBox(None))
    assert resolved.attempt_timeout == 12 and resolved.tools_enabled
    assert model_settings.endpoint_for_role("primary", resolved, saved) == (resolved.primary, "primary")
    assert model_settings.endpoint_for_role("fallback", resolved, saved) == (resolved.fallback, "fallback")


def test_a_role_map_may_not_point_at_a_third_endpoint():
    try:
        model_settings.ModelSettings(role_endpoints={"mood": "tertiary"})
    except ValidationError:
        return
    raise AssertionError("a role outside the two endpoint slots should not be accepted")


def test_a_fallback_role_resolves_to_the_fallback_endpoint():
    resolved = deployment().model_copy(deep=True)
    assert model_settings.endpoint_for_role("fallback", resolved) == (resolved.fallback, "fallback")
    assert model_settings.endpoint_for_role("  fallback  ", resolved) == (resolved.fallback, "fallback")


def test_a_deployment_without_a_fallback_runs_a_fallback_role_on_the_primary(caplog):
    only_primary = Settings(api_key="fixture", primary=Backend(url="http://primary.test/v1", model="one"))
    with caplog.at_level(logging.WARNING, logger=model_settings.__name__):
        assert model_settings.endpoint_for_role("fallback", only_primary) == (only_primary.primary, "primary")
    assert "fallback" in caplog.text


def test_an_unknown_role_resolves_to_the_primary_with_a_warning(caplog):
    resolved = deployment()
    with caplog.at_level(logging.WARNING, logger=model_settings.__name__):
        backend, endpoint = model_settings.endpoint_for_role("mood", resolved)
    assert (backend, endpoint) == (resolved.primary, "primary")
    assert "'mood'" in caplog.text


def test_a_custom_role_maps_to_the_endpoint_it_names():
    saved = model_settings.ModelSettings(role_endpoints={
        "primary": "primary", "fallback": "fallback", "mood": "fallback",
    })
    resolved = deployment()
    assert model_settings.endpoint_for_role("mood", resolved, saved) == (resolved.fallback, "fallback")


def test_a_bee_with_the_fallback_role_runs_on_the_fallback_endpoint():
    """The acceptance case: the stubbed backend that answers is the fallback's."""
    saved = model_settings.ModelSettings()
    resolved = model_settings.resolve(deployment(), saved, SecretBox(None))
    backend, endpoint = model_settings.endpoint_for_role("fallback", resolved, saved)
    assert endpoint == "fallback"

    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(200, json={"choices": [{"message": {"content": "hello"}}]})

    async def scenario() -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await llm.answer(
                client, resolved.model_copy(update={"primary": backend, "fallback": None}),
                [{"role": "user", "content": "hi"}], lambda role, started, outcome: None,
            )

    assert asyncio.run(scenario()) == "hello"
    assert seen == ["fallback.test"]


def test_an_unknown_role_bee_runs_on_the_primary_endpoint():
    resolved = deployment()
    backend, endpoint = model_settings.endpoint_for_role("mood", resolved)
    assert endpoint == "primary"

    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(200, json={"choices": [{"message": {"content": "hello"}}]})

    async def scenario() -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await llm.answer(
                client, resolved.model_copy(update={"primary": backend, "fallback": None}),
                [{"role": "user", "content": "hi"}], lambda role, started, outcome: None,
            )

    assert asyncio.run(scenario()) == "hello"
    assert seen == ["primary.test"]


def test_activate_publishes_the_role_map_for_a_runner():
    class State:
        pass

    state = State()
    saved = model_settings.ModelSettings(role_endpoints={
        "primary": "primary", "fallback": "fallback", "mood": "fallback",
    })

    async def scenario() -> None:
        model_settings.activate(state, deployment(), saved)

    asyncio.run(scenario())
    assert state.model_role_endpoints == {"primary": "primary", "fallback": "fallback", "mood": "fallback"}


def test_the_console_view_reports_the_role_map_and_its_defaults():
    from types import SimpleNamespace

    saved = model_settings.ModelSettings()
    public = model_settings.public(SimpleNamespace(settings=deployment(), deployment_settings=deployment(),
                                                   model_overrides=saved))
    assert public["role_endpoints"] == {"primary": "primary", "fallback": "fallback"}
    assert public["deployment_role_endpoints"] == {"primary": "primary", "fallback": "fallback"}


# --- DB-04: the vision roles (03 §3.3) -------------------------------------------------
#
# ``vision`` and ``vision_fast`` are known roles without being endpoints: an unmapped
# ``vision`` answers on ``primary`` and an unmapped ``vision_fast`` answers on ``vision``,
# which is what lets a household put a cheap model on the observer's notes.


def test_the_known_roles_include_the_vision_pair_and_nothing_moved() -> None:
    assert model_settings.KNOWN_ROLES == {"primary", "fallback", "vision", "vision_fast"}
    # The default map still holds only the two endpoints, so no saved row changes shape.
    assert model_settings.DEFAULT_ROLE_ENDPOINTS == {"primary": "primary", "fallback": "fallback"}
    assert model_settings.role_chain("primary") == ("primary",)
    assert model_settings.role_chain("fallback") == ("fallback",)
    assert model_settings.role_chain("vision") == ("vision", "primary")
    assert model_settings.role_chain("vision_fast") == ("vision_fast", "vision", "primary")
    assert model_settings.role_chain("mood") == ("mood",)


def test_an_unmapped_vision_role_falls_back_to_the_primary_endpoint(caplog) -> None:
    resolved = deployment()
    with caplog.at_level(logging.WARNING, logger=model_settings.__name__):
        assert model_settings.endpoint_for_role("vision", resolved) == (resolved.primary, "primary")
    # ``vision`` is a known role, so the fallback is the designed answer, not a typo.
    assert caplog.text == ""


def test_an_unmapped_vision_fast_role_falls_back_to_the_primary_endpoint(caplog) -> None:
    saved = model_settings.ModelSettings()
    resolved = model_settings.resolve(deployment(), saved, SecretBox(None))
    with caplog.at_level(logging.WARNING, logger=model_settings.__name__):
        assert model_settings.endpoint_for_role("vision_fast", resolved, saved) == (
            resolved.primary, "primary")
    assert caplog.text == ""


def test_a_mapped_vision_role_answers_on_the_endpoint_it_names() -> None:
    saved = model_settings.ModelSettings(role_endpoints={
        "primary": "primary", "fallback": "fallback", "vision": "fallback",
    })
    resolved = deployment()
    assert model_settings.endpoint_for_role("vision", resolved, saved) == (resolved.fallback, "fallback")
    # ``vision`` now names the fallback endpoint, so the cheap role rides on it too.
    assert model_settings.endpoint_for_role("vision_fast", resolved, saved) == (
        resolved.fallback, "fallback")


def test_vision_fast_falls_back_to_the_vision_role_before_the_primary() -> None:
    resolved = deployment()
    for vision_endpoint, expected in (("fallback", resolved.fallback), ("primary", resolved.primary)):
        saved = model_settings.ModelSettings(role_endpoints={"vision": vision_endpoint})
        backend, endpoint = model_settings.endpoint_for_role("vision_fast", resolved, saved)
        assert backend is expected
        assert endpoint == vision_endpoint


def test_a_mapped_vision_fast_role_wins_over_the_chain() -> None:
    saved = model_settings.ModelSettings(role_endpoints={"vision": "fallback", "vision_fast": "primary"})
    resolved = deployment()
    assert model_settings.endpoint_for_role("vision", resolved, saved) == (resolved.fallback, "fallback")
    assert model_settings.endpoint_for_role("vision_fast", resolved, saved) == (resolved.primary, "primary")


def test_a_vision_role_on_an_unconfigured_fallback_uses_the_primary(caplog) -> None:
    only_primary = Settings(api_key="fixture", primary=Backend(url="http://primary.test/v1", model="one"))
    saved = model_settings.ModelSettings(role_endpoints={"vision": "fallback"})
    with caplog.at_level(logging.WARNING, logger=model_settings.__name__):
        assert model_settings.endpoint_for_role("vision", only_primary, saved) == (
            only_primary.primary, "primary")
    assert "vision" in caplog.text


def test_saved_settings_from_before_the_vision_roles_still_resolve() -> None:
    """What an older Biflok left in the row: no role map, and nothing about vision."""
    legacy = {
        "fallback_mode": "deployment",
        "attempt_timeout": 18,
        "tools_enabled": False,
        "tool_selection": "keywords",
    }
    saved = model_settings.ModelSettings.model_validate(legacy)
    assert saved.model_dump(exclude={"role_endpoints", "primary", "fallback"}) == legacy
    assert saved.role_endpoints == model_settings.DEFAULT_ROLE_ENDPOINTS
    resolved = model_settings.resolve(deployment(), saved, SecretBox(None))
    assert model_settings.endpoint_for_role("primary", resolved, saved) == (resolved.primary, "primary")
    assert model_settings.endpoint_for_role("fallback", resolved, saved) == (resolved.fallback, "fallback")
    for role in ("vision", "vision_fast"):
        assert model_settings.endpoint_for_role(role, resolved, saved) == (resolved.primary, "primary")

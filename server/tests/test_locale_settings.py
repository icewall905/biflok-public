import asyncio

import pytest
from pydantic import ValidationError

from biflok import locale_settings
from biflok.locale_settings import LocaleSettings, guidance, public_value


def test_defaults_are_danish_conventions():
    locale = LocaleSettings()
    assert (locale.region, locale.timezone, locale.clock, locale.units, locale.temperature, locale.week_start) == (
        "en-DK", "Europe/Copenhagen", "24h", "metric", "celsius", "monday")


def test_unknown_zone_and_bad_region_are_refused():
    with pytest.raises(ValidationError):
        LocaleSettings(timezone="Mars/Olympus")
    with pytest.raises(ValidationError):
        LocaleSettings(region="english")
    with pytest.raises(ValidationError):
        LocaleSettings(clock="36h")


def test_public_value_falls_back_to_defaults_for_a_bad_row():
    value = public_value({"value": {"timezone": "Nowhere/Gone"}, "updated_at": None, "updated_by": "x"})
    assert value["timezone"] == "Europe/Copenhagen"
    assert public_value(None)["region"] == "en-DK"


def test_guidance_names_clock_units_and_degrees():
    line = guidance(LocaleSettings())
    assert "24-hour" in line and "metric" in line and "Celsius" in line and "Monday" in line
    us = guidance(LocaleSettings(clock="12h", units="imperial", temperature="fahrenheit"))
    assert "12-hour" in us and "imperial" in us and "Fahrenheit" in us
    assert "metric" in guidance(LocaleSettings(units="imperial"), "metric")


def test_no_engine_reads_defaults():
    assert asyncio.run(locale_settings.get(None)) == LocaleSettings()

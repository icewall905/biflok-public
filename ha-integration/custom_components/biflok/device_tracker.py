"""Locations that Biflok people share with Home Assistant, one GPS tracker each."""

from datetime import timedelta
import logging
from math import isfinite
from typing import Any

from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator, UpdateFailed
from homeassistant.util import slugify

from . import BiflokEntry
from .client import BiflokError, BiflokNotFoundError

LOGGER = logging.getLogger(__name__)
UPDATE_INTERVAL = timedelta(seconds=60)

type People = dict[str, dict[str, Any]]


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        return None
    return float(value)


def parse_people(data: dict) -> People:
    """Keep the well-formed rows of a `GET /v1/locations` response, keyed by person."""
    rows = data.get("people")
    if data.get("version") != 1 or not isinstance(rows, list):
        raise UpdateFailed("Invalid Biflok location response")
    people: People = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("key"), str) or not slugify(row["key"]):
            continue
        lat, lon = _number(row.get("lat")), _number(row.get("lon"))
        if lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 180:
            continue
        battery = _number(row.get("battery_pct"))
        accuracy = _number(row.get("accuracy_m"))
        name = row.get("name")
        people[row["key"]] = {
            "name": name if isinstance(name, str) and name.strip() else row["key"],
            "lat": lat,
            "lon": lon,
            "accuracy_m": max(0, round(accuracy)) if accuracy is not None else 0,
            "altitude_m": _number(row.get("altitude_m")),
            "speed_mps": _number(row.get("speed_mps")),
            "battery_pct": max(0, min(100, round(battery))) if battery is not None else None,
            "recorded_at": row.get("recorded_at") if isinstance(row.get("recorded_at"), str) else None,
        }
    return people


async def async_setup_entry(
    hass: HomeAssistant, entry: BiflokEntry, async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async def locations() -> People:
        try:
            data = await entry.runtime_data.client.request("GET", "v1/locations", timeout=10)
        except BiflokNotFoundError:
            # An older Biflok without location sharing: no trackers, nothing to log.
            return {}
        except BiflokError as error:
            # No reauth flow exists, so a rejected key is reported like any other failure.
            raise UpdateFailed(str(error)) from None
        return parse_people(data)

    coordinator = DataUpdateCoordinator[People](
        hass, LOGGER, config_entry=entry, name=f"{entry.title} locations",
        update_interval=UPDATE_INTERVAL, update_method=locations,
    )
    known: set[str] = set()

    @callback
    def add_new_people() -> None:
        new = [key for key in (coordinator.data or {}) if key not in known]
        if new:
            known.update(new)
            async_add_entities(BiflokLocation(entry, coordinator, key) for key in new)

    # A failed first poll must not block the conversation agent, so no first_refresh here.
    await coordinator.async_refresh()
    add_new_people()
    entry.async_on_unload(coordinator.async_add_listener(add_new_people))


class BiflokLocation(CoordinatorEntity[DataUpdateCoordinator[People]], TrackerEntity):
    _attr_source_type = SourceType.GPS

    def __init__(self, entry: BiflokEntry, coordinator: DataUpdateCoordinator[People], key: str) -> None:
        super().__init__(coordinator)
        self.key = key
        self._attr_unique_id = f"{entry.entry_id}_location_{key}"
        self.entity_id = f"device_tracker.biflok_{slugify(key)}"
        self._attr_name = coordinator.data[key]["name"]

    @property
    def person(self) -> dict[str, Any] | None:
        return (self.coordinator.data or {}).get(self.key)

    @property
    def available(self) -> bool:
        return super().available and self.person is not None

    @property
    def latitude(self) -> float | None:
        return person["lat"] if (person := self.person) else None

    @property
    def longitude(self) -> float | None:
        return person["lon"] if (person := self.person) else None

    @property
    def location_accuracy(self) -> float:
        return person["accuracy_m"] if (person := self.person) else 0

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if (person := self.person) is None:
            return None
        attributes = {
            "recorded_at": person["recorded_at"],
            "altitude": person["altitude_m"],
            "speed": person["speed_mps"],
        }
        # Set here rather than by overriding TrackerEntity.battery_level, which
        # Home Assistant deprecates (warning now, removal in 2027.7).
        if person["battery_pct"] is not None:
            attributes["battery_level"] = person["battery_pct"]
        return attributes

    @callback
    def _handle_coordinator_update(self) -> None:
        if (person := self.person) is not None:
            self._attr_name = person["name"]
        super()._handle_coordinator_update()

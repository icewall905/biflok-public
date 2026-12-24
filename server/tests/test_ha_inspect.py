"""ha.find over Home Assistant's door and window family (turn 2060)."""

from biflok.tools.ha_inspect import FindArguments, found

# Turn 2060, "Are any windows open?": the window contacts are binary_sensors of class
# "opening", so ha.find {"device_class": "window"} came back empty and the turn ran out.
ROWS = [
    {"entity": "binary_sensor.kids_room_window", "name": "Kids room window", "state": "on",
     "device_class": "opening"},
    {"entity": "binary_sensor.bedroom_window", "name": "Bedroom window", "state": "off",
     "device_class": "window"},
    {"entity": "binary_sensor.front_door", "name": "Front door", "state": "off", "device_class": "door"},
    {"entity": "binary_sensor.back_door_contact", "name": "Back door", "state": "off",
     "device_class": "opening"},
    {"entity": "binary_sensor.garage", "name": "Garage", "state": "off", "device_class": "garage_door"},
    {"entity": "sensor.office_temperature", "name": "Office temperature", "state": "21",
     "device_class": "temperature"},
]
AREAS = {"binary_sensor.kids_room_window": "Kids room", "binary_sensor.front_door": "Hallway"}


def entities(rows=ROWS, **values) -> list[str]:
    return [row["entity"] for row in found(rows, FindArguments(**values), AREAS)["entities"]]


def test_a_window_class_finds_opening_sensors_named_for_a_window():
    assert entities(device_class="window") == ["binary_sensor.kids_room_window", "binary_sensor.bedroom_window"]


def test_a_door_class_finds_doors_named_openings_and_the_garage_door():
    assert entities(device_class="door") == [
        "binary_sensor.front_door", "binary_sensor.back_door_contact", "binary_sensor.garage"]


def test_the_opening_class_finds_the_whole_family():
    assert set(entities(device_class="opening")) == {
        "binary_sensor.kids_room_window", "binary_sensor.bedroom_window", "binary_sensor.front_door",
        "binary_sensor.back_door_contact", "binary_sensor.garage"}


def test_an_area_still_narrows_the_family():
    assert entities(device_class="window", area="kids room") == ["binary_sensor.kids_room_window"]


def test_a_window_ask_with_no_window_named_falls_back_to_every_opening_and_says_so():
    rows = [row for row in ROWS if "window" not in row["entity"]]
    result = found(rows, FindArguments(device_class="window"), AREAS)
    assert result["widened"] == "opening"
    assert {row["entity"] for row in result["entities"]} == {
        "binary_sensor.front_door", "binary_sensor.back_door_contact", "binary_sensor.garage"}


def test_other_classes_are_still_matched_exactly():
    assert entities(device_class="temperature") == ["sensor.office_temperature"]
    assert "widened" not in found(ROWS, FindArguments(device_class="motion"), AREAS)
    assert entities(device_class="motion") == []


def test_turn_2581_a_lock_named_after_its_make_is_found_for_the_front_door():
    rows = [*ROWS, {"entity": "lock.lock_pro_e477", "name": "Lock Pro E477", "state": "locked"}]
    result = found(rows, FindArguments(domain="lock", query="front door"), AREAS)
    assert [row["entity"] for row in result["entities"]] == ["lock.lock_pro_e477"]
    assert result["widened"] == "lock"
    assert "widened" not in found(rows, FindArguments(domain="lock", query="lock pro"), AREAS)

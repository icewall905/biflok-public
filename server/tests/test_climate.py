"""Room readings come from the house's own sensors, placed by Home Assistant area."""

import unittest

from biflok import climate

ROWS = [
    {"entity_id": "sensor.hue_motion_sensor_1_temperature", "state": "unavailable",
     "attributes": {"device_class": "temperature", "friendly_name": "Office.motion Temperature"}},
    {"entity_id": "climate.office", "state": "heat", "attributes": {"current_temperature": 18}},
    {"entity_id": "number.office_ceiling_start_up_colour_temperature", "state": "366", "attributes": {}},
    {"entity_id": "sensor.living_room_temperature", "state": "22.84", "attributes": {"device_class": "temperature"}},
    {"entity_id": "sensor.living_room_co2_temperature", "state": "23.1", "attributes": {"device_class": "temperature"}},
    {"entity_id": "sensor.living_room_humidity", "state": "41", "attributes": {"device_class": "humidity"}},
    {"entity_id": "sensor.bedroom_temperature", "state": "15.7", "attributes": {"device_class": "temperature"}},
    {"entity_id": "sensor.balcony_temperature", "state": "3.2", "attributes": {"device_class": "temperature"}},
    {"entity_id": "sensor.attic_temperature", "state": "unavailable", "attributes": {"device_class": "temperature"}},
]
AREAS = {"sensor.hue_motion_sensor_1_temperature": "Office", "climate.office": "Office",
         "number.office_ceiling_start_up_colour_temperature": "Office",
         "sensor.living_room_temperature": "Living Room", "sensor.living_room_co2_temperature": "Living Room",
         "sensor.living_room_humidity": "Living Room", "sensor.bedroom_temperature": "Bedroom",
         "sensor.balcony_temperature": "Balcony", "sensor.attic_temperature": "Attic"}


def answer(text):
    kind, room = climate.question(text)
    return climate.reply_for(kind, room, climate.readings(ROWS, AREAS, kind))


class ClimateTests(unittest.TestCase):
    def test_turn_427_names_the_dead_sensor_and_reads_the_thermostat(self):
        self.assertEqual(answer("how warm is it in the office?"),
                         "The office sensor is offline; the thermostat reads 18 degrees.")

    def test_a_room_with_two_sensors_gives_one_value(self):
        self.assertEqual(answer("What's the temperature in the living room"), "The living room is 23 degrees.")

    def test_humidity(self):
        self.assertEqual(answer("How humid is it in the living room"), "Humidity in the living room is 41 percent.")

    def test_the_whole_home_leaves_out_the_outside(self):
        self.assertEqual(answer("What's the temperature like at home?"),
                         "Temperatures: bedroom 15.7, living room 23, office 18 degrees.")

    def test_a_room_with_only_a_dead_sensor_says_so(self):
        self.assertEqual(answer("how cold is it in the attic"),
                         "Attic's temperature sensor is offline, so I can't read it right now.")

    def test_an_unknown_room_goes_to_the_model(self):
        self.assertIsNone(answer("what is the temperature in Copenhagen"))

    def test_questions_it_does_not_take(self):
        for text in ("how warm is it?", "what is the temperature tomorrow in Copenhagen",
                     "set the temperature in the office to 21", "is it warm enough for the kids"):
            with self.subTest(text=text):
                self.assertIsNone(climate.question(text))


class FindTests(unittest.TestCase):
    """ha.find narrows by area and device class instead of guessing from names (turn 427)."""

    ROWS = [{"entity": row["entity_id"], "name": row["attributes"].get("friendly_name"), "state": row["state"],
             "device_class": row["attributes"].get("device_class")} for row in ROWS]

    def find(self, **values):
        from biflok.tools.ha_inspect import FindArguments, found
        return [row["entity"] for row in found(self.ROWS, FindArguments(**values), AREAS)["entities"]]

    def test_an_area_and_a_device_class_find_the_room_sensor_not_a_lamp_setting(self):
        self.assertEqual(self.find(area="office", device_class="temperature"),
                         ["sensor.hue_motion_sensor_1_temperature"])
        self.assertNotIn("number.office_ceiling_start_up_colour_temperature",
                         self.find(area="office", device_class="temperature"))

    def test_unavailable_entities_sort_last(self):
        self.assertEqual(self.find(device_class="temperature")[-2:],
                         ["sensor.hue_motion_sensor_1_temperature", "sensor.attic_temperature"])

    def test_a_query_matches_the_area_too(self):
        self.assertIn("climate.office", self.find(query="office"))
        self.assertEqual(self.find(domain="climate"), ["climate.office"])

    def test_an_empty_find_is_refused(self):
        from pydantic import ValidationError
        from biflok.tools.ha_inspect import FindArguments
        with self.assertRaises(ValidationError):
            FindArguments()

    def test_more_than_the_limit_says_how_many_are_left(self):
        from biflok.tools.ha_inspect import FIND_LIMIT, FindArguments, found
        rows = [{"entity": f"sensor.t{index}", "state": "1", "device_class": "temperature"} for index in range(20)]
        result = found(rows, FindArguments(device_class="temperature"), {})
        self.assertEqual((len(result["entities"]), result["more"]), (FIND_LIMIT, 20 - FIND_LIMIT))

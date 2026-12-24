"""The `desktop` notification channel: routing names it, and the API pushes queued notices."""

import asyncio
import unittest
from types import SimpleNamespace

from biflok import notify
from biflok.desktop import notices, protocol


class RoutingTests(unittest.TestCase):
    def test_a_desktop_default_channel_picks_the_persons_desktop_rows(self):
        rows = [
            {"kind": "desktop", "target": "computer", "quiet_hours": None, "presence_entity": None},
            {"kind": "ha_notify", "target": "mobile_app_x", "quiet_hours": None,
             "presence_entity": None},
        ]
        chosen = notify.chosen_routes("desktop", rows, "12:00")
        self.assertEqual([(route.kind, route.target) for route in chosen],
                         [("desktop", "computer")])

    def test_the_console_names_the_desktop_route(self):
        self.assertIn("Desktop Bee", notify.plan_label("desktop", "computer", None))


class FakeResult:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return self

    def all(self):
        return self.rows


class FakeConnection:
    def __init__(self, rows):
        self.rows = rows
        self.updates = []

    async def execute(self, statement, params=None):
        if "SELECT" in str(statement):
            return FakeResult(self.rows)
        self.updates.append(params)
        return FakeResult([])


class FakeBegin:
    def __init__(self, connection):
        self.connection = connection

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, *exc):
        return False


class FakeEngine:
    def __init__(self, rows):
        self.connection = FakeConnection(rows)

    def begin(self):
        return FakeBegin(self.connection)


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_queued_notice_goes_to_every_open_session_of_its_person(self):
        engine = FakeEngine([{"id": 7, "person_key": "hugo", "title": "Reminder",
                              "body": "Stand up"}])
        sent = []

        async def send(message):
            sent.append(message)

        live = SimpleNamespace(session=SimpleNamespace(send=send))
        count = await notices.deliver_pending(engine, {"hugo": [live, live]})

        self.assertEqual(count, 1)
        self.assertEqual(len(sent), 2)
        self.assertIsInstance(sent[0], protocol.Notice)
        self.assertEqual((sent[0].id, sent[0].title, sent[0].text), ("7", "Reminder", "Stand up"))
        self.assertEqual(engine.connection.updates, [{"id": 7}])

    async def test_a_notice_no_socket_took_stays_queued(self):
        engine = FakeEngine([{"id": 8, "person_key": "hugo", "title": "", "body": "x"}])

        async def broken(message):
            raise ConnectionError

        live = SimpleNamespace(session=SimpleNamespace(send=broken))
        self.assertEqual(await notices.deliver_pending(engine, {"hugo": [live]}), 0)
        self.assertEqual(engine.connection.updates, [])

    async def test_nobody_connected_means_no_query(self):
        self.assertEqual(await notices.deliver_pending(FakeEngine([]), {}), 0)


if __name__ == "__main__":
    asyncio.run(unittest.main())

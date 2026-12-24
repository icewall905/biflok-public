"""Tracking numbers read out of emails, and the parcels a person is waiting for.

C7 of the personal-assistant plan. Ten fixture emails stand in for the shipping messages a
mailbox carries — two PostNord forms, two GLS forms, and one each from DAO, Bring, UPS, DHL,
FedEx and USPS — and the extraction is asked to find the parcel in each one. The false
numbers a real email carries are tested beside them: an order number, an invoice number and a
phone number are never reported, an ambiguous length is only read when the email names its
carrier, a number written twice is reported once, and no call returns more than five. Every
match carries the carrier's own tracking page.

The store tests run against the disposable database: a parcel is created, read, changed and
forgotten, is only ever its own person's, cannot be added twice, and goes when its person
does. The migration test proves 0020 upgrades, downgrades and upgrades again.

C8 is tested above the store: a fake mailbox answers the two reads a tracking search makes,
and the three parcel tools run through the executor against the real stores, so a shipping
email becomes one parcel and one two-hourly watch with the public search and page tools, a
second request for the same parcel leaves one row and one watch, the subject is read before a
body is fetched, a person with no mailbox or a mailbox that refuses is answered in words, and
a parcel is listed and forgotten. A last test proves the group joins the pipeline for an
adult and a child, is never offered to a household nobody, and keeps the parcel words.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import os
import subprocess
from types import SimpleNamespace
import unittest
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import mail, packages, pipeline
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.conversation import Turn
from biflok.db import database_url
from biflok.identity import Principal
from biflok.package_store import NewPackage, PackageChange, PackageConflict, PackageStore
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router
from biflok.schedules import ScheduleStore
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.packages import ASK_AN_ADULT, KEYWORDS, package_tools
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry
from biflok.tools.scheduling import TITLE_CHARS
from biflok.watches import WatchStore

from migration_head import migration_head
from disposable import scratch_database

HEAD = migration_head()
BEFORE = "0019_person_accounts"
PACKAGE_COLUMNS = {
    "id", "person_key", "carrier", "number", "label", "status", "last_event", "eta",
    "delivered_at", "source", "created_at", "updated_at",
}
requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database",
)

# Ten shipping emails, one per carrier and form, with the order number a shop puts beside the
# tracking number so that reading the wrong one would be noticed.
EMAILS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "postnord_rr",
        "Din pakke fra PostNord er på vej",
        "Hej Emil,\n\nDin ordre 44556677 er pakket og afsendt med PostNord.\n"
        "Du kan følge pakken med sporingsnummer RR123456789DK.\n\nMvh\nKøbmanden\n",
        "PostNord", "RR123456789DK",
    ),
    (
        "postnord_eighteen",
        "PostNord: din forsendelse er afsendt",
        "Hej,\n\nVi har afsendt din forsendelse med PostNord.\n"
        "Sporingsnummer: 000000000000000123\n\nOrdrenummer 99887766.\n",
        "PostNord", "000000000000000123",
    ),
    (
        "gls_eight",
        "GLS har hentet din pakke",
        "Hej Emil,\n\nGLS har hentet din pakke hos os i dag.\n"
        "Dit GLS sporingsnummer er 12345678.\n\nOrdre 123457.\n",
        "GLS", "12345678",
    ),
    (
        "gls_eleven",
        "Din GLS pakke er klar til afhentning",
        "Hej,\n\nDin pakke ligger klar i GLS Pakkeshop.\n"
        "Sporingsnummer 12345678901. Medbring dit ordrenummer 1234567890123.\n",
        "GLS", "12345678901",
    ),
    (
        "dao",
        "DAO leverer din pakke i morgen",
        "Hej Emil,\n\nDAO er på vej med din pakke.\n"
        "Spor den på DAO123456789012 og vær hjemme mellem 8 og 16.\n",
        "DAO", "DAO123456789012",
    ),
    (
        "bring",
        "Bring leverer din pakke",
        "Hej,\n\nBring leverer din pakke i morgen.\n"
        "Sporingsnummer: 370412345678. Telefon til Bring: +45 70101234\n",
        "Bring", "370412345678",
    ),
    (
        "ups",
        "Your UPS package is out for delivery",
        "Hello,\n\nYour UPS package with tracking number 1Z999AA10123456784\n"
        "is out for delivery today. Order reference 1234567890.\n",
        "UPS", "1Z999AA10123456784",
    ),
    (
        "dhl",
        "DHL Express: din sending er på vej",
        "Hej,\n\nDHL Express har hentet din sending JJD0099999999.\n"
        "Spor den på dhl.com. Faktura 1234567890123.\n",
        "DHL", "JJD0099999999",
    ),
    (
        "fedex",
        "FedEx shipment notification",
        "Hello,\n\nFedEx has picked up your shipment, tracking number 123456789012.\n"
        "Your invoice number is 12345678.\n",
        "FedEx", "123456789012",
    ),
    (
        "usps",
        "USPS: your item is in transit",
        "Hello,\n\nUSPS item 9400111899223197428490 is in transit.\n"
        "Questions? Call us on +1 800 275 8777.\n",
        "USPS", "9400111899223197428490",
    ),
)
DOMAINS = {
    "PostNord": "www.postnord.dk", "GLS": "gls-group.com", "DAO": "www.dao.as",
    "Bring": "tracking.bring.dk", "UPS": "www.ups.com", "DHL": "www.dhl.com",
    "FedEx": "www.fedex.com", "USPS": "tools.usps.com",
}


class ExtractionTests(unittest.TestCase):
    def test_each_email_carries_exactly_the_one_number_its_carrier_owns(self):
        for name, subject, body, carrier, number in EMAILS:
            with self.subTest(email=name):
                found = packages.find_tracking(f"{subject}\n\n{body}")
                self.assertEqual([(match.carrier, match.number) for match in found], [(carrier, number)])
                self.assertIn(number, found[0].url)
                self.assertTrue(found[0].url.startswith(f"https://{DOMAINS[carrier]}"), found[0].url)

    def test_every_carrier_of_the_plan_is_read_from_one_of_the_emails(self):
        read = {packages.find_tracking(body)[0].carrier for _, _, body, _, _ in EMAILS}
        self.assertEqual(read, set(packages.CARRIERS))

    def test_an_order_invoice_or_phone_number_is_never_a_parcel(self):
        for text in (
            "Din ordre 98765432 er sendt.",
            "Ordrenummer 123456789012345 er modtaget.",
            "Faktura 1234567890123 er betalt.",
            "Kontakt os på 12345678 hvis du har spørgsmål.",
            "Kontakt os på +45 12345678.",
            "Din pakke er på vej, ring på +45 87654321.",
            "Vi ses klokken 09:30 den 2026-12-09.",
        ):
            with self.subTest(text=text):
                self.assertEqual(packages.find_tracking(text), [])

    def test_a_length_two_carriers_share_is_read_only_when_the_email_names_one(self):
        number = "1234567890"
        self.assertEqual(packages.find_tracking(f"Pakken {number} er på vej."), [])
        for hint, carrier in (("DHL", "DHL"), ("Bring", "Bring")):
            with self.subTest(hint=hint):
                found = packages.find_tracking(f"{hint}: pakken {number} er på vej.")
                self.assertEqual([(match.carrier, match.number) for match in found], [(carrier, number)])
        twelve = "123456789012"
        self.assertEqual([match.carrier for match in packages.find_tracking(f"FedEx {twelve}")], ["FedEx"])
        self.assertEqual([match.carrier for match in packages.find_tracking(f"Bring {twelve}")], ["Bring"])
        twenty = "12345678901234567890"
        self.assertEqual([match.carrier for match in packages.find_tracking(f"USPS {twenty}")], ["USPS"])
        self.assertEqual([match.carrier for match in packages.find_tracking(f"FedEx {twenty}")], ["FedEx"])
        self.assertEqual(packages.find_tracking(f"Pakken {twenty} er på vej."), [])

    def test_eight_and_eleven_digits_are_gls_only_with_gls_named(self):
        for number in ("12345678", "12345678901"):
            self.assertEqual(packages.find_tracking(f"Pakken {number} er på vej."), [])
            found = packages.find_tracking(f"GLS pakken {number} er på vej.")
            self.assertEqual([match.carrier for match in found], ["GLS"])
        self.assertEqual(packages.find_tracking("Pakken 123456789 er på vej."), [])
        self.assertEqual(packages.find_tracking("Pakken 12345678901234 er på vej."), [])

    def test_a_number_written_twice_is_reported_once_and_in_the_order_it_appears(self):
        text = ("Spor RR123456789DK. Igen: RR123456789DK. "
                "Og UPS 1Z999AA10123456784, som også står som 1z999aa10123456784.")
        found = packages.find_tracking(text)
        self.assertEqual([(match.carrier, match.number) for match in found],
                         [("PostNord", "RR123456789DK"), ("UPS", "1Z999AA10123456784")])

    def test_no_call_returns_more_than_five_matches(self):
        text = ("PostNord RR111111111DK, GLS 12345678, UPS 1Z999AA10123456784, "
                "DHL JJD0099999999, DAO123456789012, USPS 9400111899223197428490")
        found = packages.find_tracking(text)
        self.assertEqual(len(found), packages.MAX_MATCHES)
        self.assertEqual([match.carrier for match in found],
                         ["PostNord", "GLS", "UPS", "DHL", "DAO"])
        self.assertEqual(len(packages.find_tracking(text, limit=2)), 2)
        self.assertEqual(len(packages.find_tracking(text, limit=99)), packages.MAX_MATCHES)

    def test_each_match_carries_the_carriers_own_tracking_page(self):
        for carrier in packages.CARRIERS:
            url = packages.tracking_url(carrier, "ab 12-34")
            self.assertTrue(url.startswith("https://"), carrier)
            self.assertTrue(url.endswith("=AB1234") or url.endswith("/AB1234"), url)
        self.assertEqual(packages.tracking_url("Pigeon Post", "1"), "")
        found = packages.find_tracking("UPS 1z 999 aa1 012 345 6784")
        self.assertEqual([(match.carrier, match.number, match.url) for match in found], [(
            "UPS", "1Z999AA10123456784",
            "https://www.ups.com/track?loc=en_US&tracknum=1Z999AA10123456784",
        )])

    def test_a_carrier_name_is_read_however_it_is_written(self):
        for written, carrier in (("postnord", "PostNord"), ("Post Nord", "PostNord"),
                                 ("GLS", "GLS"), ("dao", "DAO"), ("Bring", "Bring"),
                                 ("ups", "UPS"), ("DHL Express", "DHL"), ("Fed Ex", "FedEx"),
                                 ("US Postal Service", "USPS")):
            self.assertEqual(packages.canonical_carrier(written), carrier)
        self.assertIsNone(packages.canonical_carrier("Pigeon Post"))
        self.assertIsNone(packages.canonical_carrier(None))

    def test_a_number_named_by_hand_takes_the_carrier_the_person_named(self):
        named = packages.match_number("1234567890", "DHL")
        self.assertEqual((named.carrier, named.number), ("DHL", "1234567890"))
        self.assertEqual(packages.match_number("rr 123456789 dk").carrier, "PostNord")
        # A shape no pattern knows is still a parcel when the person says which carrier has it.
        odd = packages.match_number("987654321", "PostNord")
        self.assertEqual((odd.carrier, odd.number), ("PostNord", "987654321"))
        self.assertIsNone(packages.match_number("987654321"))
        self.assertIsNone(packages.match_number("123", "PostNord"))
        self.assertIsNone(packages.match_number(""))

    def test_the_optional_fallback_is_only_asked_when_no_pattern_matches(self):
        asked = []

        def fallback(text: str):
            asked.append(text)
            return [{"carrier": "Pigeon Post", "number": "abc123456"}, ("gls", "1234567890"),
                    {"carrier": "GLS", "number": "12"}, "nonsense"]

        found = packages.find_tracking("Min pakke er på vej", llm=fallback)
        self.assertEqual([(match.carrier, match.number) for match in found], [("GLS", "1234567890")])
        self.assertEqual(asked, ["Min pakke er på vej"])

        packages.find_tracking("PostNord RR123456789DK", llm=fallback)
        self.assertEqual(len(asked), 1)

        def refusing(text: str):
            raise RuntimeError("no model today")

        self.assertEqual(packages.find_tracking("Min pakke er på vej", llm=refusing), [])
        self.assertEqual(packages.find_tracking(None), [])
        self.assertEqual(packages.find_tracking(""), [])


@requires_database
class PackageStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.owner = f"package-fixture-{uuid4().hex[:8]}"
        self.other = f"package-fixture-{uuid4().hex[:8]}"
        self.engine = create_async_engine(database_url())
        self.store = PackageStore(self.engine)
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_fixture)
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'package-fixture-%'"))
            for key in (self.owner, self.other):
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone)
                    VALUES (:key, 'Package fixture', 'adult', 'Europe/Copenhagen')
                """), {"key": key})

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'package-fixture-%'"))

    def draft(self, **overrides):
        return NewPackage(**{
            "person_key": self.owner, "carrier": "PostNord", "number": "RR123456789DK",
            "source": "voice", **overrides,
        })

    async def test_a_parcel_is_created_read_changed_marked_and_forgotten(self):
        parcel = await self.store.create(self.draft(label="The running shoes"))
        self.assertEqual(
            (parcel.person_key, parcel.carrier, parcel.number, parcel.label, parcel.source),
            (self.owner, "PostNord", "RR123456789DK", "The running shoes", "voice"),
        )
        self.assertEqual((parcel.status, parcel.last_event), ("unknown", None))
        self.assertEqual((parcel.eta, parcel.delivered_at), (None, None))
        self.assertEqual((await self.store.get(parcel.id)).id, parcel.id)
        self.assertEqual([row.id for row in await self.store.list(self.owner)], [parcel.id])
        self.assertEqual((await self.store.find(self.owner, "PostNord", "RR123456789DK")).id, parcel.id)
        self.assertIsNone(await self.store.find(self.owner, "GLS", "RR123456789DK"))

        changed = await self.store.update(parcel.id, PackageChange(status="in_transit"))
        self.assertEqual((changed.status, changed.label), ("in_transit", "The running shoes"))
        self.assertEqual((await self.store.update(parcel.id, PackageChange())).status, "in_transit")

        marked = await self.store.mark_event(
            parcel.id, status="out_for_delivery", last_event="It is on the van",
            eta="2026-12-09T14:00:00+00:00",
        )
        self.assertEqual((marked.status, marked.last_event), ("out_for_delivery", "It is on the van"))
        self.assertEqual(marked.eta, datetime(2026, 12, 9, 14, 0, tzinfo=timezone.utc))
        # An event that says nothing about the expected time keeps the one already known.
        kept = await self.store.mark_event(parcel.id, status="delivered", last_event="Left at the door",
                                           delivered_at="2026-12-09T15:30:00+00:00")
        self.assertEqual(kept.eta, marked.eta)
        self.assertEqual(kept.delivered_at, datetime(2026, 12, 9, 15, 30, tzinfo=timezone.utc))
        with self.assertRaises(ValueError):
            await self.store.mark_event(parcel.id, status="delivered", eta="not a moment")

        self.assertTrue(await self.store.delete(parcel.id))
        self.assertIsNone(await self.store.get(parcel.id))
        self.assertFalse(await self.store.delete(parcel.id))

    async def test_tracking_history_is_private_distinct_and_pageable(self):
        parcel = await self.store.create(self.draft())
        self.assertEqual(await self.store.history(parcel.id, person_key=self.owner), [])
        self.assertIsNone(await self.store.history(parcel.id, person_key=self.other))
        await self.store.mark_event(parcel.id, status="in transit", last_event="At the depot")
        await self.store.update(parcel.id, PackageChange(label="A different label"))
        await self.store.mark_event(parcel.id, status="in transit", last_event="At the depot")
        await self.store.mark_event(parcel.id, status="delivered", last_event="At the door",
                                    delivered_at="2026-12-09T15:30:00+00:00")
        await self.store.mark_event(parcel.id, status="delivered", last_event="At the door",
                                    delivered_at="2026-12-09T16:30:00+00:00")
        events = await self.store.history(parcel.id, person_key=self.owner)
        self.assertEqual([event.status for event in events], ["delivered", "in transit"])
        self.assertEqual(events[0].delivered_at, datetime(2026, 12, 9, 15, 30, tzinfo=timezone.utc))
        first = await self.store.history(parcel.id, person_key=self.owner, limit=1)
        second = await self.store.history(parcel.id, person_key=self.owner, before=first[0].id)
        self.assertEqual(first + second, events)
        self.assertTrue(await self.store.delete(parcel.id, person_key=self.owner))
        async with self.engine.connect() as connection:
            self.assertEqual(await connection.scalar(text(
                "SELECT count(*) FROM package_events WHERE package_id = :id"), {"id": parcel.id}), 0)

    async def test_a_parcel_belongs_to_one_person_and_is_tracked_once(self):
        parcel = await self.store.create(self.draft())
        with self.assertRaises(PackageConflict):
            await self.store.create(self.draft(source="mail", label="Again"))
        self.assertEqual(len(await self.store.list(self.owner)), 1)
        self.assertEqual([row.id for row in await self.store.list(self.owner)], [parcel.id])
        # The same number may be tracked by somebody else, and neither can reach the other's.
        theirs = await self.store.create(self.draft(person_key=self.other))
        self.assertNotEqual(parcel.id, theirs.id)
        self.assertIsNone(await self.store.get(parcel.id, person_key=self.other))
        self.assertIsNone(await self.store.update(parcel.id, PackageChange(label="Theirs"),
                                                 person_key=self.other))
        self.assertIsNone(await self.store.mark_event(parcel.id, status="delivered",
                                                     person_key=self.other))
        self.assertFalse(await self.store.delete(parcel.id, person_key=self.other))
        self.assertIsNone(await self.store.by_number("RR123456789DK", person_key="nobody"))
        self.assertEqual((await self.store.by_number("RR123456789DK", person_key=self.other)).id,
                         theirs.id)

    async def test_the_list_is_newest_first_and_narrows_by_status(self):
        first = await self.store.create(self.draft(number="RR111111111DK", carrier="PostNord"))
        second = await self.store.create(self.draft(number="1Z999AA10123456784", carrier="UPS"))
        await self.store.mark_event(first.id, status="delivered", last_event="Left at the door")
        self.assertEqual([row.id for row in await self.store.list(self.owner)], [second.id, first.id])
        self.assertEqual([row.id for row in await self.store.list(self.owner, statuses=["delivered"])],
                         [first.id])
        self.assertEqual(await self.store.list(self.owner, statuses=["in_transit"]), [])
        self.assertEqual(len(await self.store.list(self.owner, limit=1)), 1)

    async def test_a_parcel_goes_when_its_person_does(self):
        await self.store.create(self.draft())
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": self.owner})
        async with self.engine.connect() as connection:
            self.assertEqual(await connection.scalar(text(
                "SELECT count(*) FROM packages WHERE person_key = :key"), {"key": self.owner}), 0)

    async def test_a_household_is_not_a_person_who_can_own_a_parcel(self):
        with self.assertRaises(ValueError):
            await self.store.create(self.draft(person_key="household"))


def message(uid: int, subject: str, sender: str = "Købmanden <shop@example.dk>") -> dict:
    """One message header row, as mail.search answers with it."""
    return {
        "uid": uid,
        "date": "Wed, 09 Dec 2026 08:15:00 +0100",
        "from": sender,
        "subject": subject,
        "unread": True,
    }


class FakeMailbox:
    """The two reads a tracking search makes, answered from fixture messages."""

    def __init__(self, messages: list[dict], bodies: dict[int, str] | None = None,
                 refuse: str | None = None) -> None:
        self.messages = messages
        self.bodies = dict(bodies or {})
        self.refuse = refuse
        self.searches: list[dict] = []
        self.reads: list[int] = []

    async def search(self, *, sender: str | None = None, subject: str | None = None,
                     since=None, unread: bool = False, limit: int = mail.DEFAULT_LIMIT) -> list[dict]:
        self.searches.append({"sender": sender, "subject": subject, "since": since,
                              "unread": unread, "limit": limit})
        if self.refuse is not None:
            raise LookupError(self.refuse)
        return [dict(row) for row in self.messages[:limit]]

    async def read(self, uid: int) -> dict:
        self.reads.append(uid)
        return {"uid": uid, "date": "", "from": "", "subject": "",
                "text": self.bodies.get(uid, ""), "truncated": False}


@requires_database
class PackageToolTests(unittest.IsolatedAsyncioTestCase):
    """packages.track, packages.list and packages.remove over the real stores and a fake box."""

    async def asyncSetUp(self):
        self.owner = f"parcel-fixture-{uuid4().hex[:8]}"
        self.other = f"parcel-fixture-{uuid4().hex[:8]}"
        self.engine = create_async_engine(database_url())
        self.parcels = PackageStore(self.engine)
        self.schedules = ScheduleStore(self.engine)
        self.watches = WatchStore(self.engine)
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_fixture)
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'parcel-fixture-%'"))
            for key in (self.owner, self.other):
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone)
                    VALUES (:key, 'Parcel fixture', 'adult', 'Europe/Copenhagen')
                """), {"key": key})

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'parcel-fixture-%'"))

    async def invoke(self, tool: str, arguments: dict, *, mailbox: FakeMailbox | None = None,
                     bound: bool = True, role: str = "adult"):
        """Run one parcel tool through the executor, as a turn of this person's would.

        ``bound`` is whether the group was given a mailbox opener at all: an adult is always
        given one, which answers ``None`` for an account they never connected, and a child's
        group is given none, the way the pipeline binds it.
        """
        async def opening() -> FakeMailbox | None:
            return mailbox

        async def loader() -> SimpleNamespace:
            return SimpleNamespace(timezone="Europe/Copenhagen", language="da", preferences={})

        registry = Registry(package_tools(
            self.parcels, self.schedules, self.watches, owner=self.owner,
            mailbox=opening if bound else None, settings=loader,
        ))
        executor = Executor(registry, MemoryLedger(), Approvals(b"parcel-fixture-key"))
        context = Context(uuid4(), Actor(self.owner, role), allow_writes=True)
        return await executor.invoke(tool, arguments, context, Budget())

    async def count(self, table: str) -> int:
        async with self.engine.connect() as connection:
            if table == "watches":
                return await connection.scalar(text("""
                    SELECT count(*) FROM automations a
                    WHERE a.kind = 'watch' AND a.person_key = :key
                      AND NOT EXISTS (
                          SELECT 1 FROM definition_revisions dr
                          WHERE dr.kind = 'automation' AND dr.ref = a.id::text AND dr.op = 'delete'
                            AND dr.rev = (SELECT max(r2.rev) FROM definition_revisions r2
                                          WHERE r2.kind = 'automation' AND r2.ref = a.id::text)
                      )
                """), {"key": self.owner})
            return await connection.scalar(text(
                f"SELECT count(*) FROM {table} WHERE person_key = :key"), {"key": self.owner})

    async def test_a_shipping_email_becomes_one_parcel_and_one_two_hourly_watch(self):
        mailbox = FakeMailbox(
            [message(41, "Din pakke er på vej")],
            {41: "Hej Emil,\n\nDin pakke er sendt med PostNord. Spor den med RR123456789DK.\n"},
        )
        decision = await self.invoke("packages.track", {"from_mail": True}, mailbox=mailbox)
        self.assertEqual(decision.status, "applied")
        data = decision.data
        url = "https://www.postnord.dk/track-and-trace/?shipmentId=RR123456789DK"
        self.assertEqual((data["package"]["carrier"], data["package"]["number"],
                          data["package"]["source"]), ("PostNord", "RR123456789DK", "mail"))
        self.assertEqual(data["package"]["url"], url)
        self.assertEqual(data["rrule"], "FREQ=HOURLY;INTERVAL=2")
        self.assertEqual(data["repeats"], "every 2 hours")
        self.assertEqual(data["tools"], ["web_search", "web.fetch"])
        self.assertEqual(data["instruction"],
                         f"Track PostNord RR123456789DK at {url} "
                         "and tell me when its status changes")
        self.assertIn("every 2 hours", data["echo"])

        self.assertEqual(mailbox.searches, [{
            "sender": None, "subject": None,
            "since": (datetime.now(timezone.utc) - timedelta(days=30)).date(),
            "unread": False, "limit": 5,
        }])
        self.assertEqual(mailbox.reads, [41])

        parcels = await self.parcels.list(self.owner)
        self.assertEqual([(parcel.id, parcel.carrier, parcel.number, parcel.source) for parcel in parcels],
                         [(data["package_id"], "PostNord", "RR123456789DK", "mail")])
        watch = await self.watches.get(data["watch_id"], person_key=self.owner)
        self.assertEqual((watch.person_key, watch.tools, watch.condition, watch.status,
                          watch.instruction, watch.title),
                         (self.owner, ["web_search", "web.fetch"], "change", "active",
                          data["instruction"], data["instruction"][:TITLE_CHARS]))
        schedule = await self.schedules.get(watch.schedule_id, person_key=self.owner)
        self.assertEqual((schedule.kind, schedule.rrule, schedule.created_by, schedule.enabled),
                         ("automation", "FREQ=HOURLY;INTERVAL=2", "voice", True))
        # The first firing is two hours after the watch was made, taken from the whole minute
        # the watch was created in, so never the moment itself and never more than two hours.
        self.assertEqual(schedule.next_run_at, schedule.dtstart)
        ahead = schedule.next_run_at - schedule.created_at
        self.assertLessEqual(ahead, timedelta(hours=2))
        self.assertGreater(ahead, timedelta(hours=2) - timedelta(minutes=1))
        self.assertEqual((await self.count("packages"), await self.count("watches"),
                          await self.count("schedules")), (1, 1, 1))

    async def test_a_number_said_out_loud_is_tracked_without_the_mailbox(self):
        decision = await self.invoke("packages.track", {
            "number": "1Z999AA10123456784", "label": "The running shoes",
        })
        self.assertEqual(decision.status, "applied")
        self.assertEqual((decision.data["package"]["carrier"], decision.data["package"]["number"]),
                         ("UPS", "1Z999AA10123456784"))
        self.assertEqual((decision.data["package"]["source"], decision.data["package"]["label"]),
                         ("voice", "The running shoes"))
        self.assertEqual(decision.data["package"]["url"],
                         "https://www.ups.com/track?loc=en_US&tracknum=1Z999AA10123456784")
        self.assertEqual((await self.count("packages"), await self.count("watches")), (1, 1))
        listed = await self.invoke("packages.list", {})
        self.assertEqual(listed.status, "read")
        self.assertEqual([(row["id"], row["carrier"], row["label"], row["status"]) for row in
                          listed.data["packages"]],
                         [(decision.data["package_id"], "UPS", "The running shoes", "unknown")])

    async def test_tracking_the_same_parcel_twice_leaves_one_row_and_one_watch(self):
        first = await self.invoke("packages.track", {"number": "RR123456789DK"})
        second = await self.invoke("packages.track", {"number": "rr 123456789 dk"})
        self.assertEqual(second.status, "applied")
        self.assertEqual(second.data["outcome"], "already_tracked")
        self.assertEqual(second.data["package_id"], first.data["package_id"])
        self.assertEqual(second.data["watch_id"], first.data["watch_id"])
        self.assertEqual(len(await self.parcels.list(self.owner)), 1)
        self.assertEqual((await self.count("packages"), await self.count("watches"),
                          await self.count("schedules")), (1, 1, 1))

    async def test_a_watch_that_was_cancelled_is_made_again_for_a_parcel_already_kept(self):
        first = await self.invoke("packages.track", {"number": "RR123456789DK"})
        watch = await self.watches.get(first.data["watch_id"], person_key=self.owner)
        await self.watches.set_status(watch.id, "done", person_key=self.owner)
        again = await self.invoke("packages.track", {"number": "RR123456789DK"})
        self.assertEqual(again.data["outcome"], "already_tracked")
        self.assertEqual(again.data["package_id"], first.data["package_id"])
        self.assertNotEqual(again.data["watch_id"], first.data["watch_id"])
        self.assertEqual((await self.count("packages"), await self.count("watches")), (1, 2))

    async def test_the_subject_is_read_before_a_body_is_fetched(self):
        mailbox = FakeMailbox([message(41, "Din pakke RR123456789DK er på vej")])
        decision = await self.invoke("packages.track", {"from_mail": True}, mailbox=mailbox)
        self.assertEqual(decision.data["package"]["number"], "RR123456789DK")
        self.assertEqual(mailbox.reads, [])

    async def test_five_messages_are_read_and_a_sixth_is_never_asked_for(self):
        mailbox = FakeMailbox(
            [message(uid, f"Nyhedsbrev {uid}") for uid in range(1, 7)],
            {uid: "Ingen sporingsnummer her." for uid in range(1, 7)},
        )
        decision = await self.invoke("packages.track", {"from_mail": True}, mailbox=mailbox)
        self.assertEqual(decision.data["outcome"], "no_tracking_found")
        self.assertEqual(decision.data["days"], 30)
        self.assertEqual(mailbox.reads, [1, 2, 3, 4, 5])
        self.assertEqual(await self.count("packages"), 0)

    async def test_a_mailbox_that_is_missing_or_refuses_is_answered_in_words(self):
        missing = await self.invoke("packages.track", {"from_mail": True})
        self.assertEqual(missing.data, {"outcome": "mail_unavailable", "message": mail.MISSING})
        refusing = await self.invoke("packages.track", {"from_mail": True},
                                     mailbox=FakeMailbox([], refuse=mail.REJECTED))
        self.assertEqual(refusing.data, {"outcome": "mail_unavailable", "message": mail.REJECTED})
        self.assertIsNot(refusing.verified, True)
        # A group with no mailbox at all is a child's, who is pointed at an adult.
        child = await self.invoke("packages.track", {"from_mail": True}, bound=False,
                                  role="child")
        self.assertEqual(child.data, {"outcome": "mail_unavailable", "message": ASK_AN_ADULT})
        self.assertEqual(await self.count("packages"), 0)

    async def test_a_number_no_carrier_owns_is_refused_and_keeps_nothing(self):
        decision = await self.invoke("packages.track", {"number": "123456789"})
        self.assertEqual(decision.data["outcome"], "unrecognised_number")
        self.assertEqual(decision.data["number"], "123456789")
        self.assertIn("PostNord", decision.data["carriers"])
        self.assertIsNot(decision.verified, True)
        self.assertEqual(await self.count("packages"), 0)
        named = await self.invoke("packages.track", {"number": "123456789", "carrier": "PostNord"})
        self.assertEqual(named.data["package"]["carrier"], "PostNord")

    async def test_the_list_narrows_by_status_and_the_remove_forgets_the_parcel_and_watch(self):
        kept = await self.invoke("packages.track", {"number": "RR123456789DK"})
        shoes = await self.invoke("packages.track", {"number": "1Z999AA10123456784"})
        await self.parcels.mark_event(kept.data["package_id"], status="delivered",
                                      last_event="Left at the door")
        listed = await self.invoke("packages.list", {})
        self.assertEqual([row["id"] for row in listed.data["packages"]],
                         [shoes.data["package_id"], kept.data["package_id"]])
        delivered = await self.invoke("packages.list", {"status": "delivered"})
        self.assertEqual([row["id"] for row in delivered.data["packages"]],
                         [kept.data["package_id"]])
        self.assertEqual(delivered.data["packages"][0]["last_event"], "Left at the door")

        removed = await self.invoke("packages.remove", {"number": "rr 123456789 dk"})
        self.assertEqual(removed.status, "applied")
        self.assertEqual((removed.data["outcome"], removed.data["package_id"]),
                         ("removed", kept.data["package_id"]))
        self.assertEqual(removed.data["watch_id"], kept.data["watch_id"])
        self.assertEqual((await self.count("packages"), await self.count("watches"),
                          await self.count("schedules")), (1, 1, 1))

        by_id = await self.invoke("packages.remove", {"id": shoes.data["package_id"]})
        self.assertEqual(by_id.data["outcome"], "removed")
        self.assertEqual(await self.count("packages"), 0)
        gone = await self.invoke("packages.remove", {"id": 2**63 - 1})
        self.assertEqual(gone.data["outcome"], "not_found")
        unnamed = await self.invoke("packages.remove", {})
        self.assertEqual((unnamed.status, unnamed.reason), ("denied", "invalid_arguments"))

    async def test_only_their_own_parcel_is_ever_read_or_removed(self):
        theirs = await self.parcels.create(NewPackage(
            person_key=self.other, carrier="PostNord", number="RR999999999DK", source="console",
        ))
        listed = await self.invoke("packages.list", {})
        self.assertEqual(listed.data["packages"], [])
        removed = await self.invoke("packages.remove", {"id": theirs.id})
        self.assertEqual(removed.data["outcome"], "not_found")
        self.assertIsNotNone(await self.parcels.get(theirs.id))
        await self.parcels.delete(theirs.id)


class PackageGroupTests(unittest.IsolatedAsyncioTestCase):
    """What the group carries, and what the pipeline offers a speaker."""

    def test_the_group_is_adult_and_child_writes_with_a_context_target(self):
        carried = {tool.id: (tool.access, tool.roles, tool.target_source, tool.keywords)
                   for tool in Registry(package_tools(
                       None, None, None, owner="resident")).tools.values()}
        self.assertEqual(carried, {
            "packages.track": ("write", frozenset({"adult", "child"}), "context", KEYWORDS),
            "packages.list": ("read", frozenset({"adult", "child"}), "context", KEYWORDS),
            "packages.remove": ("write", frozenset({"adult", "child"}), "context", KEYWORDS),
        })
        self.assertEqual(KEYWORDS, ("package", "packages", "parcel", "parcels", "tracking",
                                    "track", "delivery", "deliveries", "shipment", "shipments",
                                    "shipped", "courier", "track and trace", "postnord", "dhl",
                                    "gls", "fedex", "order", "orders", "shipping", "dispatch",
                                    "arriving", "expected delivery"))

    def state(self) -> SimpleNamespace:
        return SimpleNamespace(
            router=Router(Catalog()), db=None, bridge=BridgeCache(), configured_tools=[],
            client=None, approvals=Approvals(b"fixture-key"), secret_box=None,
            settings=Settings(api_key="fixture",
                              primary=Backend(url="http://model.test/v1", model="fixture")),
        )

    def speaker(self, trust: str = "verified", kind: str | None = "adult",
                key: str | None = "resident", text: str = "keep an eye on my parcel") -> Turn:
        turn = Turn(text=text, user_id="ha-user-1")
        turn._principal = Principal(key, trust, "ha_user" if key else "none", kind=kind)
        return turn

    def test_an_adult_and_a_child_are_offered_the_parcel_tools(self):
        for kind, key in (("adult", "resident"), ("child", "kid")):
            registry = pipeline.turn_registry(self.state(), self.speaker(kind=kind, key=key))
            self.assertTrue({"packages.track", "packages.list", "packages.remove"}
                            <= registry.tools.keys(), kind)

    def test_a_household_nobody_is_offered_none(self):
        registry = pipeline.turn_registry(self.state(), self.speaker(trust="household", key=None))
        self.assertNotIn("packages.track", registry.tools)

    def test_the_parcel_words_keep_the_group_for_a_spoken_request(self):
        registry = pipeline.turn_registry(self.state(), self.speaker())
        for phrase in ("track my package", "where is my parcel", "any deliveries today",
                       "keep tracking that shipment"):
            kept = {tool.id for tool in pipeline.matching_tools(registry.tools.values(), phrase)}
            self.assertTrue(kept & {"packages.track", "packages.list"}, phrase)
        kept = {tool.id for tool in pipeline.matching_tools(registry.tools.values(),
                                                            "turn off the kitchen light")}
        self.assertNotIn("packages.track", kept)

    def test_a_parcel_turn_gets_the_time_a_mail_scan_needs(self):
        runtime = pipeline.runtime_for(self.state(), self.speaker(),
                                       request_text="where is my parcel")
        # The house reads come with every turn that has no bridge, parcel words or not.
        self.assertEqual(set(runtime.registry.tools),
                         {"packages.track", "packages.list", "packages.remove",
                          "ha.state", "ha.find", "ha.history"})
        self.assertEqual(runtime.executor.deadline, 12)


def alembic_call(*arguments: str) -> str:
    result = subprocess.run(
        ["alembic", *arguments], cwd=os.getcwd(), capture_output=True, text=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def schema() -> dict:
    async def read():
        engine = create_async_engine(database_url())
        try:
            async with engine.connect() as connection:
                head = await connection.scalar(text("SELECT version_num FROM alembic_version"))
                tables = {row[0] for row in await connection.execute(text(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))}
                columns = {row[0] for row in await connection.execute(text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'packages'"))}
                indexes = {row[0] for row in await connection.execute(text(
                    "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' "
                    "AND tablename = 'packages'"))}
                uniques = {row[0] for row in await connection.execute(text(
                    "SELECT constraint_name FROM information_schema.table_constraints "
                    "WHERE table_schema = 'public' AND table_name = 'packages' "
                    "AND constraint_type = 'UNIQUE'"))}
            return {"head": head, "tables": tables, "columns": columns, "indexes": indexes,
                    "uniques": uniques}
        finally:
            await engine.dispose()
    return asyncio.run(read())


@requires_database
class PackageMigrationTests(unittest.TestCase):
    def test_the_packages_migration_upgrades_downgrades_and_upgrades_again(self):
        self.enterContext(scratch_database())
        upgraded = schema()
        self.assertEqual(upgraded["head"], HEAD)
        self.assertEqual(upgraded["columns"], PACKAGE_COLUMNS)
        self.assertIn("packages_person_idx", upgraded["indexes"])
        self.assertIn("packages_person_key_carrier_number_key", upgraded["uniques"])

        alembic_call("downgrade", BEFORE)
        downgraded = schema()
        self.assertEqual(downgraded["head"], BEFORE)
        self.assertNotIn("packages", downgraded["tables"])

        alembic_call("upgrade", "head")
        restored = schema()
        self.assertEqual(restored["head"], HEAD)
        self.assertEqual(restored["columns"], PACKAGE_COLUMNS)
        self.assertIn("packages_person_idx", restored["indexes"])

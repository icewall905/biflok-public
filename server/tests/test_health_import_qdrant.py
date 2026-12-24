"""HB-14 Qdrant importer: scroll pagination, chunk_text extraction, dry-run and apply.

Qdrant is an ``httpx.MockTransport``; no real network is used. DB tests skip unless
``POSTGRES_DB`` is ``biflok_tool_test`` and delete the rows they create afterwards.
"""

from __future__ import annotations

import json
import os
import unittest
from typing import Any
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from biflok.health import knowledge, store
from biflok.tools import health_import_qdrant as importer

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database",
)
VECTOR = [1.0] + [0.0] * 383

def qdrant(pages: list[tuple[list[dict[str, Any]], Any]],
           seen: list[dict[str, Any]] | None = None):
    by_offset = {None: pages[0]}
    for (_, next_offset), following in zip(pages, pages[1:]):
        by_offset[next_offset] = following

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if seen is not None:
            seen.append({"path": request.url.path, "headers": dict(request.headers), "body": body})
        assert request.method == "POST"
        assert body["with_payload"] is True and body["with_vector"] is False
        points, next_offset = by_offset[body.get("offset")]
        return httpx.Response(200, json={"result": {"points": points,
                                                    "next_page_offset": next_offset}})
    return httpx.MockTransport(handler)

class Encoder:
    def __init__(self, fail: bool = False) -> None:
        self.texts, self.fail = [], fail

    def embed(self, texts):
        if self.fail:
            raise RuntimeError("encoder down")
        self.texts.extend(texts)
        return [VECTOR for _ in texts]

class ImportUnit(unittest.IsolatedAsyncioTestCase):
    async def test_default_dry_run_scrolls_pages_and_writes_nothing(self):
        assert importer.parse_args(["--collection", "x"]).apply is False
        assert importer.parse_args(["--collection", "x", "--apply"]).apply is True
        assert importer.parse_args(["--collection", "x", "--dry-run"]).apply is False
        for argv in (["--collection", "x", "--apply", "--dry-run"],
                     ["--collection", "x", "--page-size", "0"], []):
            with self.assertRaises(SystemExit):
                importer.parse_args(argv)
        requests: list[dict[str, Any]] = []
        transport = qdrant([
            ([{"id": 1, "payload": {"chunk_text": "First olive passage", "file": "secret.pdf",
                                    "title": "Meta", "extra": {"skip": True}}},
              {"id": 2, "payload": {"chunk_text": "  second  passage  "}},
              {"id": 3, "payload": {"other": "ignored"}},
              {"id": 4, "payload": {"chunk_text": 123}},
              {"id": 5, "payload": "not-a-mapping"}], "next-page"),
            ([{"id": 6, "payload": {"chunk_text": "third\r\nline"}}], None),
        ], requests)
        result = await importer.import_collection(
            None, collection="mediterranean", url="https://qdrant.example",
            api_key="test-key", transport=transport)
        assert (result.dry_run, result.points, result.chunks, result.documents) == (True, 6, 3, 1)
        assert result.document_ids == () and len(requests) == 2
        assert requests[0]["path"] == "/collections/mediterranean/points/scroll"
        assert requests[0]["headers"].get("api-key") == "test-key"
        assert "offset" not in requests[0]["body"]
        assert requests[1]["body"]["offset"] == "next-page"

    async def test_long_chunks_titles_and_grouping_stay_within_limits(self):
        title = importer.clean_title("bad\x00\n" + "x" * 300)
        assert len(title) == 200 and "\n" not in title and "\x00" not in title
        assert len(suffixed := importer.document_title("y" * 200, 2, 2)) <= 200 and suffixed.endswith(" (2)")
        chunks = importer.point_chunks({"payload": {"chunk_text": "word " * 600}})
        assert len(chunks) > 1 and all(1 <= len(c) <= importer.MAX_CHUNK_CHARS for c in chunks)
        many = ["z" * 2000 for _ in range(201)]
        groups = importer.group_chunks(many)
        assert len(groups) == 2 and [c for g in groups for c in g] == many
        assert all(len("\n\n".join(g)) <= knowledge.MAX_TEXT_CHARS for g in groups)

    async def test_points_with_a_source_file_become_one_ordered_document_per_file(self):
        def point(name, index, body):
            return {"payload": {"source_file": name, "chunk_index": index, "chunk_text": body}}
        points = [point("books/The Mind-Gut Connection.epub", 1, "gut two"),
                  point("Blue Zones (1).epub", 0, "same"), point("Blue Zones.epub", 0, "same"),
                  {"payload": {"chunk_text": "loose"}},
                  point("books/The Mind-Gut Connection.epub", 0, "gut one")]
        assert importer.plan_documents("mediterranean", points) == [
            ("Blue Zones (1)", ["same"]), ("The Mind-Gut Connection", ["gut one", "gut two"]),
            ("mediterranean", ["loose"])]
        result = await importer.import_collection(
            None, collection="mediterranean", url="https://qdrant.example",
            transport=qdrant([(points, None)]))
        assert (result.points, result.chunks, result.documents) == (5, 4, 3)
        assert result.titles == ("Blue Zones (1)", "The Mind-Gut Connection", "mediterranean")

    async def test_scroll_errors_are_fixed_and_never_leak_secrets(self):
        cases = [
            (lambda r: httpx.Response(500, json={"error": "test-key secret payload"}),
             "Qdrant answered HTTP 500"),
            (lambda r: httpx.Response(200, json={"result": {"points": "bad"}}),
             "Qdrant returned an unexpected response"),
            (lambda r: httpx.Response(200, json={"result": {
                "points": [{"payload": {"chunk_text": "loop"}}], "next_page_offset": "same"}}),
             "Qdrant pagination did not advance"),
        ]
        for handler, expected in cases:
            with self.assertRaises(importer.QdrantImportError) as error:
                await importer.import_collection(
                    None, collection="mediterranean", url="https://qdrant.example",
                    transport=httpx.MockTransport(handler))
            assert str(error.exception) == expected

        def broken(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("secret-key payload", request=request)

        with self.assertRaises(importer.QdrantImportError) as unreachable:
            await importer.import_collection(
                None, collection="mediterranean", url="https://qdrant.example",
                transport=httpx.MockTransport(broken))
        assert str(unreachable.exception) == "Qdrant could not be reached"

@requires_database
class ImportDatabase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.tag = uuid4().hex[:8]
        self.collection = f"mediterranean-{self.tag}"
        self.person = f"hb14-imp-{self.tag}"
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind) VALUES (:k, 'Import', 'adult')"),
                {"k": self.person})
        self.addAsyncCleanup(self.cleanup)

    async def cleanup(self):
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "DELETE FROM health_documents WHERE person_key IS NULL AND title LIKE :pat"),
                {"pat": f"%{self.tag}%"})
            await connection.execute(text("DELETE FROM people WHERE key = :k"), {"k": self.person})

    async def test_apply_creates_indexed_household_document_and_search_finds_it(self):
        seen: list[dict[str, Any]] = []
        transport = qdrant([
            ([{"id": 10, "payload": {"chunk_text": "Olive oil and legumes.", "source": "meta"}},
              {"id": 11, "payload": {"chunk_text": "Fish twice a week."}}], 11),
            ([{"id": 12, "payload": {"chunk_text": "Whole grains daily."}}], None),
        ], seen)
        encoder = Encoder()
        result = await importer.import_collection(
            self.engine, collection=self.collection, url="https://qdrant.example",
            encoder=encoder, transport=transport, dry_run=False)
        assert (result.dry_run, result.points, result.chunks, result.documents) == (False, 3, 3, 1)
        document = next(d for d in await store.list_documents(self.engine, None)
                        if d.id == result.document_ids[0])
        assert document.person_key is None and document.title == self.collection
        assert (document.mime, document.visibility, document.source) == (
            "text/plain", "household", "qdrant_import")
        assert (document.status, document.error, document.chunk_count) == ("indexed", None, 3)
        assert document.text == "Olive oil and legumes.\n\nFish twice a week.\n\nWhole grains daily."
        chunks = await store.list_chunks(self.engine, document.id)
        assert [c.text for c in chunks] == encoder.texts == [
            "Olive oil and legumes.", "Fish twice a week.", "Whole grains daily."]
        async with self.engine.connect() as connection:
            embedded = await connection.scalar(text(
                "SELECT count(*) FROM health_knowledge_chunks WHERE document_id = :d "
                "AND embedding IS NOT NULL"), {"d": document.id})
        assert embedded == 3
        hits = await knowledge.search(self.engine, self.person, "olive",
                                      viewer_key=self.person, encoder=Encoder())
        matching = [hit for hit in hits if hit.document_id == document.id]
        assert matching and "Olive oil" in matching[0].snippet
        assert len(seen) == 2 and seen[1]["body"]["offset"] == 11

    async def test_keywords_only_import_is_found_without_a_model(self):
        with self.assertRaises(importer.QdrantImportError):
            await importer.import_collection(
                self.engine, collection=self.collection, url="https://qdrant.example",
                transport=qdrant([([], None)]), dry_run=False)
        transport = qdrant([([{"id": 1, "payload": {"chunk_text": "Stress slows the digestive tract."}},
                              {"id": 2, "payload": {"chunk_text": "Bake the fish."}}], None)])
        result = await importer.import_collection(
            self.engine, collection=self.collection, url="https://qdrant.example",
            transport=transport, dry_run=False, keywords_only=True)
        hits = [hit for hit in await knowledge.search(
            self.engine, self.person, "how does the stress affect digestion?", viewer_key=self.person, k=20)
            if hit.document_id in result.document_ids]
        assert [hit.snippet for hit in hits] == ["Stress slows the digestive tract."]

    async def test_encoder_failure_writes_no_document(self):
        transport = qdrant([([{"id": 1, "payload": {"chunk_text": "olive"}}], None)])
        with self.assertRaises(importer.QdrantImportError) as error:
            await importer.import_collection(
                self.engine, collection=self.collection, url="https://qdrant.example",
                encoder=Encoder(fail=True), transport=transport, dry_run=False)
        assert str(error.exception) == "The embedding model could not embed the import"
        async with self.engine.connect() as connection:
            count = await connection.scalar(text(
                "SELECT count(*) FROM health_documents WHERE person_key IS NULL "
                "AND title LIKE :pat"), {"pat": f"%{self.tag}%"})
        assert count == 0

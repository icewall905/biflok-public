"""HB-14 knowledge search: hybrid ranking, tsv-only fallback, visibility and bounds.

DB tests skip unless ``POSTGRES_DB`` is ``biflok_tool_test``; unique people and their
documents are removed afterwards. The encoder is a fake returning a fixed query vector.
"""

from __future__ import annotations

import os
import unittest
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from biflok.health import knowledge, store

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database",
)
SEMANTIC = [1.0] + [0.0] * 383
ORTHOGONAL = [0.0, 1.0] + [0.0] * 382

class Encoder:
    def __init__(self, vector=SEMANTIC) -> None:
        self.vector, self.texts = vector, []

    def embed(self, texts):
        self.texts.extend(texts)
        return [self.vector for _ in texts]

@requires_database
class SearchCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        tag = uuid4().hex[:8]
        self.alice, self.bob, self.carol = (f"hb14-{p}-{tag}" for p in "abc")
        async with self.engine.begin() as connection:
            for key in (self.alice, self.bob, self.carol):
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind) VALUES (:k, 'Search', 'adult')"),
                    {"k": key})
            await connection.execute(text(
                "INSERT INTO health_profiles (person_key, partner_person_key) "
                "VALUES (:person, :partner)"), {"person": self.bob, "partner": self.alice})
        self.docs: list[int] = []
        self.addAsyncCleanup(self.cleanup)

    async def cleanup(self):
        async with self.engine.begin() as connection:
            if self.docs:
                await connection.execute(text(
                    "DELETE FROM health_documents WHERE id = ANY(CAST(:ids AS bigint[]))"),
                    {"ids": self.docs})
            await connection.execute(text(
                "DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"),
                {"keys": [self.alice, self.bob, self.carol]})

    async def add_doc(self, person, title, visibility, chunks, vectors=None, *, indexed=True):
        body = "\n\n".join(chunks)
        document = await store.create_document(
            self.engine, person, title=title, mime="text/plain", visibility=visibility,
            text_content=body, bytes_=len(body.encode()))
        self.docs.append(document.id)
        await store.replace_chunks(self.engine, document.id, chunks, vectors)
        if indexed:
            await store.set_document_status(self.engine, document.id, "indexed",
                                            chunk_count=len(chunks))
        return document

    async def test_hybrid_ranking_combines_cosine_and_ts_rank(self):
        await self.add_doc(self.alice, "Hybrid", "private",
                           ["olive oil keyword", "semantic only passage", "olive oil olive oil"],
                           [ORTHOGONAL, SEMANTIC, ORTHOGONAL])
        hits = await knowledge.search(self.engine, self.alice, "olive", encoder=Encoder())
        snippets = [hit.snippet for hit in hits]
        assert snippets[0] == "semantic only passage"  # semantic match, no keyword
        assert "olive oil keyword" in snippets and "olive oil olive oil" in snippets
        assert abs(hits[0].score - 0.7) < 1e-6
        assert all(0 < hit.score < 0.7 for hit in hits[1:])
        assert [hit.score for hit in hits] == sorted((hit.score for hit in hits), reverse=True)

    async def test_without_an_encoder_search_ranks_by_tsv_only(self):
        await self.add_doc(self.alice, "Words", "private",
                           ["olive oil keyword", "semantic only passage", "olive oil olive oil"],
                           [ORTHOGONAL, SEMANTIC, ORTHOGONAL])
        hits = await knowledge.search(self.engine, self.alice, "olive", encoder=None)
        assert {hit.snippet for hit in hits} == {"olive oil keyword", "olive oil olive oil"}
        assert all(hit.score > 0 for hit in hits)
        assert [hit.score for hit in hits] == sorted((hit.score for hit in hits), reverse=True)
        assert await knowledge.search(self.engine, self.alice, "unmatched") == []

    async def test_visibility_excludes_partner_private_hidden_deleted_and_pending(self):
        await self.add_doc(self.alice, "A private olive", "private", ["A private olive"])
        await self.add_doc(self.bob, "B private olive", "private", ["B private olive"])
        await self.add_doc(self.bob, "B shared olive", "partner", ["B shared olive"])
        await self.add_doc(None, "Household olive", "household", ["Household olive"])
        await self.add_doc(None, "Hidden olive", "private", ["Hidden olive"])
        await self.add_doc(self.alice, "Pending olive", "private", ["Pending olive"], indexed=False)
        gone = await self.add_doc(self.bob, "Deleted olive", "partner", ["Deleted olive"])
        await store.delete_document(self.engine, self.bob, gone.id)

        def titles(hits):
            return {hit.title for hit in hits}

        assert titles(await knowledge.search(
            self.engine, self.alice, "olive", viewer_key=self.alice)) == {
            "A private olive", "B shared olive", "Household olive"}
        assert titles(await knowledge.search(
            self.engine, self.bob, "olive", viewer_key=self.bob)) == {
            "B private olive", "B shared olive", "Household olive"}
        assert titles(await knowledge.search(
            self.engine, self.carol, "olive", viewer_key=self.carol)) == {"Household olive"}
        with self.assertRaises(store.NotFound):
            await knowledge.search(self.engine, self.bob, "olive", viewer_key=self.carol)
        acting = await knowledge.search(self.engine, self.bob, "olive", viewer_key=self.alice)
        assert titles(acting) == {"B shared olive", "Household olive"}
        with self.assertRaises(store.NotFound):
            await store.search_chunks(self.engine, self.carol, viewer_key=self.bob, query="x")
        doc = await self.add_doc(self.alice, "Replace", "private", ["oldwords passage"])
        await store.replace_chunks(self.engine, doc.id, ["newwords passage"])
        assert await knowledge.search(self.engine, self.alice, "oldwords", viewer_key=self.alice) == []
        assert len(await knowledge.search(self.engine, self.alice, "newwords", viewer_key=self.alice)) == 1

    async def test_k_snippets_and_parameterized_query(self):
        await self.add_doc(self.alice, "Many", "private",
                           [f"olive passage number {index}" for index in range(25)])
        assert len(await knowledge.search(self.engine, self.alice, "olive")) == 5
        assert [len(await knowledge.search(self.engine, self.alice, "olive", k=v))
                for v in (20, 100, 0)] == [20, 20, 1]
        await self.add_doc(self.alice, "Long", "private", ["longword " + "word " * 300])
        hit = (await knowledge.search(self.engine, self.alice, "longword"))[0]
        assert len(hit.snippet) <= knowledge.SNIPPET_CHARS and hit.snippet.endswith("…")
        await self.add_doc(self.alice, "Safe", "private", ["fibre passage"])
        await knowledge.search(self.engine, self.alice, "fibre'; DROP TABLE health_documents; --")
        assert [h.title for h in await knowledge.search(self.engine, self.alice, "fibre")] == ["Safe"]

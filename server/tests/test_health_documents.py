"""Health documents (HB-13): extraction, chunking, embedding and status transitions.

The 3-page PDF is generated here (no binary fixture). The encoder is a fake; no model
endpoint is used. DB tests skip unless POSTGRES_DB is ``biflok_tool_test``; each uses a
unique person key deleted afterwards (documents and chunks cascade).
"""

from __future__ import annotations

import os
import unittest
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from biflok.health import knowledge, store
from biflok.health.models import MAX_DOCUMENT_BYTES

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database",
)


def make_pdf(pages: list[list[str]]) -> bytes:
    """A minimal valid PDF, one text line per entry, Helvetica, one page per list."""
    count = len(pages)
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               ("<< /Type /Pages /Kids [%s] /Count %d >>" % (
                   " ".join(f"{4 + 2 * i} 0 R" for i in range(count)), count)).encode(),
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, lines in enumerate(pages):
        body = "BT /F1 10 Tf 12 TL 40 780 Td " + " ".join(f"({line}) Tj T*" for line in lines) + " ET"
        stream = body.encode("latin-1")
        objects.append((f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                        f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>").encode())
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


PAGES = [[f"Page {name} line {n} about olive oil, legumes, fish and whole grains every week."
          for n in range(14)] for name in ("one", "two", "three")]


class Encoder:
    """The fake memory encoder: 384 values per text, remembering what it embedded."""

    def __init__(self, fail: bool = False) -> None:
        self.texts: list[str] = []
        self.fail = fail

    def embed(self, texts):
        if self.fail:
            raise RuntimeError("encoder down")
        self.texts.extend(texts)
        return [[0.01 * (len(self.texts) % 50)] * 384 for _ in texts]


class ExtractAndChunk(unittest.TestCase):
    def test_three_page_pdf_extracts_in_page_order(self):
        content = knowledge.extract_text(make_pdf(PAGES), "application/pdf")
        firsts = [content.index(f"Page {name} line 0") for name in ("one", "two", "three")]
        assert firsts == sorted(firsts) and firsts[0] == 0
        assert content.count("\n\n") >= 2  # pages are separate paragraphs

    def test_chunks_are_paragraph_aware_sized_and_overlapping(self):
        paragraphs = [f"Paragraph {i}. " + "word " * 60 for i in range(12)]
        chunks = knowledge.chunk_text("\n\n".join(paragraphs))
        assert len(chunks) > 3
        assert all(1 <= len(c) <= knowledge.CHUNK_CHARS + knowledge.CHUNK_OVERLAP + 2 for c in chunks)
        # Whole paragraphs stay together; each later chunk opens with the previous one's tail.
        assert chunks[0].startswith("Paragraph 0.") and "Paragraph 1." in chunks[0]
        for previous, chunk in zip(chunks, chunks[1:]):
            head = chunk.split("\n\n")[0]
            assert previous.endswith(head) and 0 < len(head) <= knowledge.CHUNK_OVERLAP
        ordered = [next(i for i in range(12) if f"Paragraph {i}." in c.split("\n\n", 1)[-1])
                   for c in chunks]
        assert ordered == sorted(ordered)

    def test_long_paragraph_is_cut_at_spaces(self):
        chunks = knowledge.chunk_text("alpha " * 600)
        assert len(chunks) >= 4
        assert all(len(c) <= 2000 and "alph " not in c + " " for c in chunks)
        assert knowledge.chunk_text("  \n\n ") == []

    def test_extraction_errors_are_fixed_messages(self):
        with self.assertRaises(knowledge.ExtractionError) as broken:
            knowledge.extract_text(b"%PDF-1.4 secret garbage", "application/pdf")
        assert str(broken.exception) == knowledge.ERROR_UNREADABLE_PDF
        with self.assertRaises(knowledge.ExtractionError) as binary:
            knowledge.extract_text(b"\xff\xfe\xfa", "text/plain")
        assert str(binary.exception) == knowledge.ERROR_NOT_UTF8
        with self.assertRaises(knowledge.ExtractionError) as long:
            knowledge.extract_text(b"x" * (knowledge.MAX_TEXT_CHARS + 1), "text/markdown")
        assert str(long.exception) == knowledge.ERROR_TOO_LONG
        assert knowledge.extract_text(b"\xef\xbb\xbf# Hi\r\nthere\x00", "text/markdown") == "# Hi\nthere"


class SizeLimit(unittest.IsolatedAsyncioTestCase):
    async def test_upload_over_5_mb_is_refused_before_any_write(self):
        engine = object()  # any store call would fail on it
        with self.assertRaises(knowledge.DocumentTooLarge):
            await knowledge.ingest_upload(engine, "nobody", title="Big", mime="text/plain",  # type: ignore[arg-type]
                                          data=b"a" * (MAX_DOCUMENT_BYTES + 1))


@requires_database
class DocumentCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"hb13-{uuid4().hex[:8]}"
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind) VALUES (:k, 'Documents', 'adult')"),
                {"k": self.person})
        self.addAsyncCleanup(self.cleanup)

    async def cleanup(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM people WHERE key = :k"), {"k": self.person})

    async def document(self, document_id):
        return next(d for d in await store.list_documents(self.engine, self.person)
                    if d.id == document_id)

    async def test_pdf_upload_indexes_into_ordered_embedded_chunks(self):
        doc = await knowledge.ingest_upload(self.engine, self.person, title="Guide",
                                            mime="application/pdf", data=make_pdf(PAGES))
        assert doc.status == "pending" and doc.text.startswith("Page one line 0")
        encoder = Encoder()
        assert await knowledge.index_document(self.engine, encoder, doc) == "indexed"
        chunks = await store.list_chunks(self.engine, doc.id)
        assert [c.ord for c in chunks] == list(range(len(chunks))) and len(chunks) >= 4
        assert [c.text for c in chunks] == encoder.texts == knowledge.chunk_text(doc.text)
        joined = " ".join(c.text for c in chunks)
        assert joined.index("Page one") < joined.index("Page two") < joined.index("Page three")
        stored = await self.document(doc.id)
        assert (stored.status, stored.error, stored.chunk_count) == ("indexed", None, len(chunks))
        async with self.engine.connect() as connection:
            embedded = await connection.scalar(text(
                "SELECT count(*) FROM health_knowledge_chunks WHERE document_id = :d "
                "AND embedding IS NOT NULL AND tsv @@ to_tsquery('simple', 'legumes')"), {"d": doc.id})
        assert embedded == len(chunks)

    async def test_unreadable_pdf_is_stored_failed_with_a_fixed_error(self):
        doc = await knowledge.ingest_upload(self.engine, self.person, title="Broken",
                                            mime="application/pdf", data=b"%PDF-1.4 private notes")
        stored = await self.document(doc.id)
        assert (doc.status, stored.status) == ("failed", "failed")
        assert stored.error == doc.error == knowledge.ERROR_UNREADABLE_PDF
        assert stored.text == "" and stored.bytes == len(b"%PDF-1.4 private notes")

    async def test_indexing_failure_sets_failed_without_document_text(self):
        doc = await knowledge.ingest_upload(self.engine, self.person, title="Notes",
                                            mime="text/markdown", data=b"# Blood test\n\nprivate value 42")
        with self.assertLogs("biflok.health.knowledge", "WARNING") as logs:
            assert await knowledge.index_document(self.engine, Encoder(fail=True), doc) == "failed"
        stored = await self.document(doc.id)
        assert (stored.status, stored.error) == ("failed", knowledge.ERROR_INDEXING)
        assert "private" not in " ".join(logs.output) and "encoder down" not in " ".join(logs.output)
        assert await store.list_chunks(self.engine, doc.id) == []

    async def test_oversize_upload_creates_no_row(self):
        with self.assertRaises(knowledge.DocumentTooLarge):
            await knowledge.ingest_upload(self.engine, self.person, title="Big", mime="text/plain",
                                          data=b"a" * (MAX_DOCUMENT_BYTES + 1))
        assert await store.list_documents(self.engine, self.person) == []

"""Health documents: extract, chunk, embed and index them (HB-13 ingest; HB-14 adds search).

The console upload (HB-23) calls :func:`ingest_upload`, which checks the 5 MB limit, extracts
the text (plain, Markdown, or PDF through ``pypdf``) and stores a ``pending`` row; the worker
calls :func:`index_document`, which chunks the text (≈ 800 chars, 100 overlap, paragraph
aware), embeds the chunks with the memory encoder and moves the row to ``indexed`` or
``failed``. Every table access goes through :mod:`biflok.health.store`.

Document text is untrusted (07 §7.3): it never enters a format string, SQL string, URL or
log line, and ``error`` holds one of this module's fixed messages, never exception text.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from .. import memory_embedding
from . import store
from .models import (
    MAX_DOCUMENT_BYTES, DocumentMime, DocumentSource, DocumentStatus, DocumentVisibility,
    HealthDocument,
)

logger = logging.getLogger(__name__)

MAX_TEXT_CHARS = 400_000  # health_documents.text CHECK (03 §3.2)
CHUNK_CHARS = 800
CHUNK_OVERLAP = 100
EMBED_BATCH = 64
DEFAULT_SEARCH_K = 5
SNIPPET_CHARS = 600

ERROR_UNREADABLE_PDF = "The PDF could not be read"
ERROR_ENCRYPTED_PDF = "The PDF is password protected"
ERROR_NOT_UTF8 = "The file is not UTF-8 text"
ERROR_NO_TEXT = "The document has no text (scanned PDFs are not supported)"
ERROR_TOO_LONG = "The document text is longer than 400 000 characters"
ERROR_INDEXING = "Indexing failed"

_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n")


class DocumentTooLarge(ValueError):
    """The upload is over :data:`MAX_DOCUMENT_BYTES`; the API answers 413."""


class ExtractionError(Exception):
    """Text could not be taken from the upload; ``str()`` is a fixed, safe message."""


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ExtractionError(ERROR_ENCRYPTED_PDF)
        pages = [page.extract_text() or "" for page in reader.pages]
    except ExtractionError:
        raise
    except Exception as exc:  # pypdf raises many types on malformed input
        raise ExtractionError(ERROR_UNREADABLE_PDF) from exc
    return "\n\n".join(page.strip() for page in pages if page.strip())


def extract_text(data: bytes, mime: DocumentMime) -> str:
    """The upload's text, NULs removed and line ends normalised; raises :class:`ExtractionError`."""
    if mime == "application/pdf":
        content = _pdf_text(data)
    else:
        try:
            content = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ExtractionError(ERROR_NOT_UTF8) from exc
    content = content.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not content:
        raise ExtractionError(ERROR_NO_TEXT)
    if len(content) > MAX_TEXT_CHARS:
        raise ExtractionError(ERROR_TOO_LONG)
    return content


def _pieces(content: str) -> Iterator[str]:
    """Paragraphs, with any paragraph over :data:`CHUNK_CHARS` cut at a space."""
    for paragraph in _PARAGRAPH_BREAK.split(content):
        paragraph = paragraph.strip()
        while len(paragraph) > CHUNK_CHARS:
            cut = paragraph.rfind(" ", CHUNK_CHARS // 2, CHUNK_CHARS)
            if cut <= 0:
                cut = CHUNK_CHARS
            yield paragraph[:cut].strip()
            paragraph = paragraph[cut:].strip()
        if paragraph:
            yield paragraph


def _overlap(chunk: str) -> str:
    """The last :data:`CHUNK_OVERLAP` characters, starting at a word where possible."""
    tail = chunk[-CHUNK_OVERLAP:]
    space = tail.find(" ")
    return tail[space + 1:] if 0 <= space < len(tail) - 1 and len(chunk) > CHUNK_OVERLAP else tail


def chunk_text(content: str) -> list[str]:
    """Paragraph-aware chunks of about :data:`CHUNK_CHARS` chars, each starting with the
    previous chunk's last :data:`CHUNK_OVERLAP` chars; every chunk is 1-2000 chars."""
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for piece in _pieces(content):
        if current and size + 2 + len(piece) > CHUNK_CHARS:
            chunks.append("\n\n".join(current))
            current = [_overlap(chunks[-1])]
            size = len(current[0])
        current.append(piece)
        size += len(piece) + (2 if len(current) > 1 else 0)
    if current:
        chunks.append("\n\n".join(current))
    return chunks


async def ingest_upload(
    engine: AsyncEngine, person_key: str | None, *, title: str, mime: DocumentMime, data: bytes,
    visibility: DocumentVisibility = "private", source: DocumentSource = "upload",
) -> HealthDocument:
    """Store an upload as a ``pending`` document, or ``failed`` with a fixed error when its
    text cannot be extracted; raises :class:`DocumentTooLarge` over the 5 MB limit."""
    if len(data) > MAX_DOCUMENT_BYTES:
        raise DocumentTooLarge("The document is larger than 5 MB")
    try:
        content = await asyncio.to_thread(extract_text, data, mime)
    except ExtractionError as exc:
        document = await store.create_document(
            engine, person_key, title=title, mime=mime, visibility=visibility,
            bytes_=len(data), source=source)
        await store.set_document_status(engine, document.id, "failed", error=str(exc))
        return document.model_copy(update={"status": "failed", "error": str(exc)})
    return await store.create_document(
        engine, person_key, title=title, mime=mime, visibility=visibility,
        text_content=content, bytes_=len(data), source=source)


async def index_document(
    engine: AsyncEngine, model: Any, document: HealthDocument,
) -> DocumentStatus:
    """Chunk and embed ``document`` (pending → indexed, or failed with a fixed error)."""
    error = ERROR_INDEXING
    try:
        chunks = chunk_text(document.text)
        if not chunks:
            error = ERROR_NO_TEXT
            raise ExtractionError(error)
        vectors: list[Any] = []
        for start in range(0, len(chunks), EMBED_BATCH):
            vectors.extend(await memory_embedding.embed(model, chunks[start:start + EMBED_BATCH]))
        await store.replace_chunks(engine, document.id, chunks, vectors)
        await store.set_document_status(engine, document.id, "indexed", error=None,
                                        chunk_count=len(chunks))
    except Exception as exc:
        logger.warning("Health document %s indexing failed (%s)", document.id, type(exc).__name__)
        try:
            await store.set_document_status(engine, document.id, "failed", error=error)
        except Exception as status_exc:
            logger.warning("Health document %s failure status not recorded (%s)",
                           document.id, type(status_exc).__name__)
        return "failed"
    return "indexed"


@dataclass(frozen=True)
class SearchHit:
    """One knowledge search result for a tool or caller (04 §4.6)."""

    title: str
    snippet: str
    document_id: int
    score: float


def snippet(text: str, limit: int = SNIPPET_CHARS) -> str:
    """Collapsed whitespace text of at most ``limit`` characters, word-trimmed."""
    clean = " ".join(text.split())
    if len(clean) <= limit:
        return clean
    cut = clean[:limit - 1].rstrip()
    space = cut.rfind(" ")
    if space >= limit // 2:
        cut = cut[:space].rstrip()
    return cut + "…"


async def search(
    engine: AsyncEngine, person_key: str, query: str, *, k: int = DEFAULT_SEARCH_K,
    viewer_key: str | None = None, encoder: Any | None = None,
) -> list[SearchHit]:
    """Top ``k`` visible chunks for ``query`` (04 §4.6, 07 §7.2).

    With an ``encoder`` the query is embedded and chunks rank by the hybrid score
    (cosine 0.7 + ``ts_rank`` 0.3); without one, or when the encoder fails, chunks
    sharing a word with the query rank by ``ts_rank``. ``k`` is clamped to 1..20.
    """
    clean = query.strip()
    if not clean:
        return []
    limit = max(1, min(int(k), store.MAX_SEARCH_K))
    vector: Any | None = None
    if encoder is not None:
        try:
            vector = await memory_embedding.query(encoder, clean)
        except Exception as exc:
            logger.warning("Health knowledge search embedding failed (%s)", type(exc).__name__)
            vector = None
    matches = await store.search_chunks(
        engine, person_key, viewer_key=viewer_key, query=clean, k=limit,
        query_vector=vector)
    return [SearchHit(title=match.title, snippet=snippet(match.text),
                      document_id=match.document_id, score=round(match.score, 6))
            for match in matches]

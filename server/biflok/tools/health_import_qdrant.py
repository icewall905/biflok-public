"""Import a Qdrant collection into the household knowledge corpus (HB-14).

Usage: ``python -m biflok.tools.health_import_qdrant --collection med`` (dry run) or
``--apply --url http://127.0.0.1:6333 --cache /path/cache`` to write household documents
(``source='qdrant_import'``) from each point's ``chunk_text``, re-embedded locally.
Points that name a ``source_file`` become one document per file, in ``chunk_index`` order and
titled after the file; a file whose text repeats an earlier one is left out.
Dry run is the default. The API key is never printed; other payload metadata is ignored.
"""

from __future__ import annotations

import argparse, asyncio, json, os, re, sys
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from .. import memory_embedding
from ..health import knowledge, store

MAX_CHUNK_CHARS = 2000
DEFAULT_PAGE_SIZE = 256
DEFAULT_URL = "http://127.0.0.1:6333"
class QdrantImportError(Exception):
    """A fixed, safe failure message (no payload text, URL or key)."""
@dataclass(frozen=True)
class ImportResult:
    dry_run: bool
    points: int
    chunks: int
    documents: int
    document_ids: tuple[int, ...] = ()
    titles: tuple[str, ...] = ()
def clean_title(value: str) -> str:
    text = "".join(ch if ch.isprintable() else " " for ch in value)
    return " ".join(text.split())[:200] or "Qdrant import"
def document_title(base: str, index: int, count: int) -> str:
    if count <= 1: return base
    suffix = f" ({index})"
    return base[:200 - len(suffix)].rstrip() + suffix
def point_chunks(point: Mapping[str, Any]) -> list[str]:
    payload = point.get("payload")
    raw = payload.get("chunk_text") if isinstance(payload, dict) else None
    if not isinstance(raw, str): return []
    text = raw.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text: return []
    chunks = [text] if len(text) <= MAX_CHUNK_CHARS else knowledge.chunk_text(text)
    if any(not 1 <= len(chunk) <= MAX_CHUNK_CHARS for chunk in chunks): raise QdrantImportError("Qdrant returned a chunk with an unusable size")
    return chunks
def group_chunks(chunks: Sequence[str]) -> list[list[str]]:
    groups: list[list[str]] = []
    current: list[str] = []
    size = 0
    for chunk in chunks:
        added = len(chunk) + (2 if current else 0)
        if current and size + added > knowledge.MAX_TEXT_CHARS:
            groups.append(current); current, size, added = [], 0, len(chunk)
        current.append(chunk)
        size += added
    return [*groups, current] if current else groups
def point_source(point: Mapping[str, Any]) -> tuple[str, int]:
    """The file a point was cut from ("" when it names none) and its place in that file."""
    payload = point.get("payload")
    if not isinstance(payload, dict): return "", 0
    name, index = payload.get("source_file"), payload.get("chunk_index")
    if not isinstance(name, str) or not name.strip(): return "", 0
    return name.strip(), index if isinstance(index, int) and not isinstance(index, bool) else 0
def file_title(name: str) -> str:
    return clean_title(re.sub(r"\.(?:epub|pdf|md|txt|html?|docx)$", "", re.split(r"[\\/]", name)[-1],
                              flags=re.IGNORECASE))
def plan_documents(collection: str, points: Sequence[Mapping[str, Any]]) -> list[tuple[str, list[str]]]:
    """(title, chunks) per document: one per source file, then the points without a file."""
    files: dict[str, list[tuple[int, list[str]]]] = {}
    for point in points:
        chunks = point_chunks(point)
        name, index = point_source(point)
        if chunks: files.setdefault(name, []).append((index, chunks))
    planned: list[tuple[str, list[str]]] = []; seen: set[tuple[str, ...]] = set()
    for name in sorted(files, key=lambda value: (value == "", value)):
        ordered = sorted(files[name], key=lambda item: item[0]) if name else files[name]
        chunks = [chunk for _, part in ordered for chunk in part]
        if name and tuple(chunks) in seen: continue
        seen.add(tuple(chunks))
        base, groups = file_title(name) if name else clean_title(collection), group_chunks(chunks)
        planned.extend((document_title(base, index, len(groups)), group)
                       for index, group in enumerate(groups, start=1))
    return planned
async def scroll_points(
    client: httpx.AsyncClient, collection: str, *, limit: int = DEFAULT_PAGE_SIZE,
) -> AsyncIterator[dict[str, Any]]:
    path = f"/collections/{quote(collection, safe='')}/points/scroll"
    offset: Any = None
    seen: set[str] = set()
    while True:
        body: dict[str, Any] = {"limit": max(1, min(int(limit), 1000)),
                                "with_payload": True, "with_vector": False}
        if offset is not None: body["offset"] = offset
        try:
            response = await client.post(path, json=body)
        except (httpx.HTTPError, ValueError):
            raise QdrantImportError("Qdrant could not be reached") from None
        if not 200 <= response.status_code < 300:
            raise QdrantImportError(f"Qdrant answered HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError:
            raise QdrantImportError("Qdrant returned an unexpected response") from None
        result = payload.get("result") if isinstance(payload, dict) else None
        points = result.get("points") if isinstance(result, dict) else None
        if not isinstance(points, list):
            raise QdrantImportError("Qdrant returned an unexpected response")
        for point in points:
            if isinstance(point, dict): yield point
        next_offset = result.get("next_page_offset")
        if next_offset is None: return
        key = json.dumps(next_offset, sort_keys=True, default=str)
        if key in seen: raise QdrantImportError("Qdrant pagination did not advance")
        seen.add(key); offset = next_offset
async def embed_chunks(encoder: Any, chunks: Sequence[str]) -> list[Any]:
    vectors: list[Any] = []
    try:
        for start in range(0, len(chunks), knowledge.EMBED_BATCH):
            batch = list(chunks[start:start + knowledge.EMBED_BATCH])
            vectors.extend(await memory_embedding.embed(encoder, batch))
    except Exception:
        raise QdrantImportError("The embedding model could not embed the import") from None
    if len(vectors) != len(chunks): raise QdrantImportError("The embedding model returned the wrong number of vectors")
    return vectors
async def import_collection(
    engine: AsyncEngine | None, *, collection: str, url: str,
    encoder: Any | None = None, api_key: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None, dry_run: bool = True,
    page_size: int = DEFAULT_PAGE_SIZE, keywords_only: bool = False,
) -> ImportResult:
    name = collection.strip()
    if not name: raise QdrantImportError("A Qdrant collection name is required")
    if not url.strip(): raise QdrantImportError("A Qdrant URL is required")
    headers = {"api-key": api_key} if api_key else None
    found: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(
            base_url=url.strip().rstrip("/"), headers=headers, transport=transport,
            timeout=30.0, trust_env=False,
        ) as client:
            async for point in scroll_points(client, name, limit=page_size):
                found.append(point)
    except (httpx.HTTPError, ValueError):
        raise QdrantImportError("Qdrant could not be reached") from None
    points, planned = len(found), plan_documents(name, found)
    chunks = [chunk for _, group in planned for chunk in group]
    titles = tuple(title for title, _ in planned)
    if dry_run: return ImportResult(True, points, len(chunks), len(planned), titles=titles)
    if engine is None: raise QdrantImportError("Applying an import needs a database")
    if encoder is None and not keywords_only: raise QdrantImportError("Applying an import needs an embedding encoder")
    vectors = None if encoder is None else await embed_chunks(encoder, chunks)
    created, offset = [], 0
    for title, group in planned:
        group_vectors = None if vectors is None else vectors[offset:offset + len(group)]
        offset += len(group)
        text = "\n\n".join(group)
        document = await store.create_document(
            engine, None, title=title, mime="text/plain",
            visibility="household", text_content=text,
            bytes_=len(text.encode("utf-8")), source="qdrant_import")
        try:
            await store.replace_chunks(engine, document.id, group, group_vectors)
            await store.set_document_status(
                engine, document.id, "indexed", error=None, chunk_count=len(group))
        except Exception:
            try:
                await store.set_document_status(
                    engine, document.id, "failed", error=knowledge.ERROR_INDEXING)
            except Exception: pass
            raise QdrantImportError("The imported document could not be indexed") from None
        created.append(document.id)
    return ImportResult(False, points, len(chunks), len(planned), tuple(created), titles)
def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Import a Qdrant collection into the household health corpus (dry-run default).")
    for flag, default in (("--collection", os.environ.get("QDRANT_COLLECTION")),
                          ("--url", os.environ.get("QDRANT_URL", DEFAULT_URL)),
                          ("--api-key", os.environ.get("QDRANT_API_KEY")),
                          ("--cache", os.environ.get("BIFLOK_MEMORY_EMBED_CACHE"))):
        parser.add_argument(flag, default=default)
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE)
    parser.add_argument("--keywords-only", action="store_true",
                        help="store no embeddings, for a server without the embedding model")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", dest="apply", action="store_false")
    mode.add_argument("--apply", dest="apply", action="store_true")
    parser.set_defaults(apply=False)
    args = parser.parse_args(argv)
    if not args.collection or not str(args.collection).strip():
        parser.error("--collection is required")
    if not 1 <= int(args.page_size) <= 1000:
        parser.error("--page-size must be between 1 and 1000")
    return args
async def run_import(args: argparse.Namespace) -> ImportResult:
    from sqlalchemy.ext.asyncio import create_async_engine

    from ..db import database_url

    engine: AsyncEngine | None = None; encoder: Any | None = None
    try:
        if args.apply:
            if not args.cache and not args.keywords_only:
                raise QdrantImportError(
                    "--apply needs --cache or BIFLOK_MEMORY_EMBED_CACHE for the local embedding "
                    "model, or --keywords-only")
            engine = create_async_engine(database_url(), hide_parameters=True)
            if not args.keywords_only:
                encoder = await asyncio.to_thread(memory_embedding.load, args.cache)
        return await import_collection(
            engine, collection=str(args.collection), url=str(args.url), encoder=encoder,
            api_key=args.api_key, dry_run=not args.apply, page_size=int(args.page_size),
            keywords_only=args.keywords_only)
    finally:
        if engine is not None:
            await engine.dispose()
def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        result = asyncio.run(run_import(args))
    except QdrantImportError as error:
        print(f"Qdrant import failed: {error}", file=sys.stderr); return 1
    except Exception as error:
        print(f"Qdrant import failed ({type(error).__name__})", file=sys.stderr); return 1
    print(json.dumps({"dry_run": result.dry_run, "points": result.points,
                      "chunks": result.chunks, "documents": result.documents,
                      "document_ids": list(result.document_ids),
                      "titles": list(result.titles)}, ensure_ascii=False))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())

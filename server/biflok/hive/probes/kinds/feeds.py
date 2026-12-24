"""The ``rss`` probe kind: newest 20 ids and titles from an RSS 2.0 or Atom feed."""

from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
import xml.etree.ElementTree as ET

import httpx

from ...schema import ProbeSpec
from ..base import Change, Observation, ProbeContext
from ..rate import RateLimit
from .common import safe_get, truncated

MAX_ITEMS = 20


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].casefold()


def _text(element: ET.Element | None) -> str:
    if element is None:
        return ""
    return " ".join("".join(element.itertext()).split())


def _child(element: ET.Element, *names: str) -> ET.Element | None:
    wanted = {name.casefold() for name in names}
    for child in list(element):
        if _local(child.tag) in wanted:
            return child
    return None


def _children(element: ET.Element, *names: str) -> list[ET.Element]:
    wanted = {name.casefold() for name in names}
    return [child for child in list(element) if _local(child.tag) in wanted]


def _parse_date(value: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _atom_link(entry: ET.Element) -> str:
    links = _children(entry, "link")
    chosen = None
    for link in links:
        relation = (link.get("rel") or "alternate").casefold()
        if relation == "alternate":
            chosen = link
            break
    if chosen is None and links:
        chosen = links[0]
    if chosen is None:
        return ""
    return (chosen.get("href") or _text(chosen)).strip()


def parse_feed(text: str) -> list[dict[str, Any]]:
    """Parse RSS 2.0 or Atom XML into newest-first items (max 20) with id and title."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError as error:
        raise LookupError(f"The feed is not valid XML: {error}") from None
    root_name = _local(root.tag)
    if root_name == "rss":
        channel = _child(root, "channel")
        if channel is None:
            raise LookupError("The RSS document has no channel.")
        entries = _children(channel, "item")
        atom = False
    elif root_name == "feed":
        entries = _children(root, "entry")
        atom = True
    else:
        raise LookupError("The document is neither RSS 2.0 nor Atom.")

    collected: list[tuple[int, datetime | None, dict[str, str]]] = []
    for position, entry in enumerate(entries):
        title = _text(_child(entry, "title"))
        if atom:
            link = _atom_link(entry)
            identifier = _text(_child(entry, "id"))
            published = _text(_child(entry, "published", "updated"))
        else:
            link = _text(_child(entry, "link"))
            identifier = _text(_child(entry, "guid"))
            published = _text(_child(entry, "pubDate", "published", "updated"))
        item_id = identifier or link or title or f"item-{position}"
        collected.append((
            position,
            _parse_date(published),
            {"id": item_id, "title": title or item_id},
        ))
    collected.sort(key=lambda row: (
        0 if row[1] is not None else 1,
        -row[1].timestamp() if row[1] is not None else 0.0,
        row[0],
    ))
    return [item for _, _, item in collected[:MAX_ITEMS]]


class RssKind:
    name = "rss"
    spec = ProbeSpec
    rate = RateLimit(calls=12, per_seconds=3600, scope="host")

    async def fetch(self, spec: ProbeSpec, http: httpx.AsyncClient, ctx: ProbeContext) -> Observation:
        assert spec.url is not None
        fetched = await safe_get(http, spec.url, ctx=ctx)
        items = parse_feed(fetched.text)
        ids = [item["id"] for item in items]
        value = {"ids": ids, "items": items}
        if items:
            display = f"{len(items)} items; latest: {truncated(items[0]['title'], 120)}"
        else:
            display = "0 items"
        return Observation(value=value, display=display)

    def compare(
        self, before: dict[str, Any] | None, after: dict[str, Any], spec: ProbeSpec,
    ) -> Change | None:
        if before is None:
            titles = [str(item.get("title", "")) for item in after.get("items", [])][:3]
            return Change(
                before=None, after=after,
                summary="New feed items: " + "; ".join(titles) if titles else "Feed items appeared",
            )
        before_ids = [str(item) for item in before.get("ids", [])]
        after_items = [
            item for item in after.get("items", []) if isinstance(item, dict)
        ]
        after_ids = [str(item) for item in after.get("ids", [])]
        known = set(before_ids)
        new_items = [item for item in after_items if str(item.get("id")) not in known]
        if not new_items:
            return None
        titles = [str(item.get("title") or item.get("id") or "") for item in new_items]
        shown_titles = [truncated(title, 60) for title in titles[:3]]
        suffix = f" (+{len(titles) - 3} more)" if len(titles) > 3 else ""
        summary = f"{len(titles)} new item(s): " + "; ".join(shown_titles) + suffix
        return Change(before=dict(before), after=after, summary=summary)


KIND = RssKind()

__all__ = ["KIND", "RssKind", "parse_feed"]

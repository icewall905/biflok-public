"""Fetch current headlines through the existing SearXNG provider."""

from __future__ import annotations

from typing import Annotated, TYPE_CHECKING

import httpx
from pydantic import Field, StringConstraints

from .registry import Tool, ToolArguments, ToolOutput
from .web_search import SearchArguments, web_search

if TYPE_CHECKING:
    from .scheduling import LoadProfile

Topic = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=75)]


class HeadlinesArguments(ToolArguments):
    topics: list[Topic] = Field(default_factory=list, max_length=3)


def headlines(client: httpx.AsyncClient, base_url: str, settings: LoadProfile | None = None) -> Tool:
    search = web_search(client, base_url)

    async def latest(arguments: HeadlinesArguments) -> ToolOutput:
        topics = arguments.topics
        if not topics and settings is not None:
            person = await settings()
            if person is not None:
                preferred = person.preferences.get("news_topics") or []
                topics = [topic for topic in preferred if isinstance(topic, str) and topic.strip()][:3]
        query = " OR ".join(topics)[:240] or "top headlines"
        result = await search.handler(SearchArguments(query=query, news=True, time_range="day", limit=8))
        return ToolOutput({"topics": topics, "headlines": result.data["results"]})

    return Tool(
        "news.headlines", "Find recent public news headlines for topics or the person's saved topics.",
        HeadlinesArguments, latest, "read",
        keywords=("news", "headlines", "headline", "top stories", "breaking news", "current events",
                  "what's happening", "in the world", "world news", "news today", "latest news",
                  "bulletin"),
    )

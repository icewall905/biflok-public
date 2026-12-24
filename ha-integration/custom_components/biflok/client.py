"""Biflok API client, using Home Assistant's shared HTTP session."""

from collections.abc import AsyncGenerator
from dataclasses import dataclass
import json

from aiohttp import ClientError, ClientSession, ClientTimeout
from yarl import URL


class BiflokError(Exception):
    """A connection or protocol failure safe to display without secrets."""


class BiflokAuthError(BiflokError):
    """The configured API key was rejected."""


class BiflokNotFoundError(BiflokError):
    """The server does not offer this route, for example an older Biflok."""


def backend_url(raw: str) -> URL:
    url = URL(raw.strip())
    if url.scheme not in ("http", "https") or not url.host or url.user is not None or url.query_string or url.fragment:
        raise ValueError("Invalid Biflok base URL")
    return url.with_path(url.path.rstrip("/"))


@dataclass(frozen=True)
class BiflokClient:
    session: ClientSession
    url: URL
    key: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key}"}

    async def request(self, method: str, path: str, payload: dict | None = None, *, timeout: float = 25) -> dict:
        try:
            async with self.session.request(
                method, self.url.joinpath(*path.split("/")), json=payload, headers=self.headers,
                timeout=ClientTimeout(total=timeout, connect=min(timeout, 5), sock_connect=min(timeout, 3)),
                allow_redirects=False,
            ) as response:
                if response.status in (401, 403):
                    raise BiflokAuthError("Biflok rejected the API key")
                if response.status == 404:
                    raise BiflokNotFoundError("Biflok is unavailable")
                if response.status != 200:
                    raise BiflokError("Biflok is unavailable")
                data = await response.json()
        except (ClientError, TimeoutError, ValueError):
            raise BiflokError("Biflok is unavailable") from None
        if not isinstance(data, dict):
            raise BiflokError("Invalid Biflok response")
        return data

    async def assistants(self) -> dict[str, str]:
        data = await self.request("GET", "v1/info", timeout=5)
        if data.get("version") != 1 or data.get("streaming") is not True:
            raise BiflokError("This Biflok version does not support streaming")
        rows = data.get("assistants")
        if not isinstance(rows, list) or not rows or any(
            not isinstance(row, dict) or not isinstance(row.get("id"), str) or not isinstance(row.get("name"), str)
            for row in rows
        ):
            raise BiflokError("Invalid assistant list")
        return {row["id"]: row["name"] for row in rows}

    async def events(self, payload: dict) -> AsyncGenerator[tuple[str, dict], None]:
        try:
            async with self.session.post(
                self.url.joinpath("v1", "converse"), json=payload,
                headers={**self.headers, "Accept": "text/event-stream"},
                timeout=ClientTimeout(total=25, connect=5, sock_connect=3), allow_redirects=False,
            ) as response:
                if response.status in (401, 403):
                    raise BiflokAuthError("Biflok rejected the API key")
                if response.status != 200 or response.content_type != "text/event-stream":
                    raise BiflokError("Biflok stream is unavailable")
                kind = ""
                data_parts: list[bytes] = []
                data_size = 0
                async for raw in response.content:
                    line = raw.rstrip(b"\r\n")
                    if line.startswith(b"event:"):
                        kind = line[6:].strip().decode()
                    elif line.startswith(b"data:"):
                        data_parts.append(line[5:].lstrip(b" "))
                        data_size += len(line)
                        if data_size > 65536:
                            raise BiflokError("Invalid Biflok stream")
                    elif not line and data_parts:
                        data = json.loads(b"\n".join(data_parts))
                        if not isinstance(data, dict):
                            raise BiflokError("Invalid Biflok stream")
                        yield kind, data
                        if kind in ("done", "error"):
                            return
                        kind = ""
                        data_parts.clear()
                        data_size = 0
        except (ClientError, TimeoutError, ValueError):
            raise BiflokError("Biflok stream was interrupted") from None
        raise BiflokError("Biflok stream ended before completion")

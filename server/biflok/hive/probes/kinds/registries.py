"""Registry probe kinds: GitHub releases, PyPI, npm and Docker Hub tags."""

from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any
from urllib.parse import quote

import httpx

from ...schema import DEFAULT_DOCKER_TAG_PATTERN, ProbeSpec
from ..base import Change, Observation, ProbeContext
from ..rate import RateLimit
from .common import fetch_json, shown, truncated


def _compare_release(
    before: dict[str, Any] | None, after: dict[str, Any],
) -> Change | None:
    if before == after:
        return None
    if before is None:
        return Change(before=None, after=after, summary=f"Latest release: {after.get('tag', '')}")
    old_tag, new_tag = before.get("tag"), after.get("tag")
    if old_tag != new_tag:
        summary = f"{old_tag} → {new_tag}"
        old_name, new_name = before.get("name"), after.get("name")
        if old_name != new_name:
            summary += f" ({shown(old_name, 40)} → {shown(new_name, 40)})"
        return Change(before=dict(before), after=after, summary=summary)
    old_name, new_name = before.get("name"), after.get("name")
    if old_name != new_name:
        return Change(
            before=dict(before), after=after,
            summary=f"Release name: {shown(old_name, 60)} → {shown(new_name, 60)}",
        )
    return Change(
        before=dict(before), after=after,
        summary=(
            f"Release {new_tag} published: "
            f"{shown(before.get('published_at'))} → {shown(after.get('published_at'))}"
        ),
    )


def _release_time(release: dict[str, Any]) -> float:
    published = release.get("published_at")
    if not isinstance(published, str) or not published.strip():
        return float("-inf")
    try:
        parsed = datetime.fromisoformat(published.strip().replace("Z", "+00:00"))
    except ValueError:
        return float("-inf")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


class GitHubReleaseKind:
    name = "github_release"
    spec = ProbeSpec
    rate = RateLimit(calls=50, per_seconds=3600, scope="global")

    async def fetch(self, spec: ProbeSpec, http: httpx.AsyncClient, ctx: ProbeContext) -> Observation:
        assert spec.repo is not None
        url = f"https://api.github.com/repos/{spec.repo}/releases?per_page=20"
        data = await fetch_json(
            http, url, ctx=ctx,
            headers={"Accept": "application/vnd.github+json"},
        )
        if not isinstance(data, list):
            raise LookupError("GitHub answered with something other than a release list.")
        releases = [
            release for release in data
            if isinstance(release, dict)
            and not release.get("draft")
            and (spec.include_prereleases or not release.get("prerelease"))
        ]
        if not releases:
            raise LookupError(f"No matching releases were found for {spec.repo}.")
        releases.sort(key=_release_time, reverse=True)
        release = releases[0]
        tag = str(release.get("tag_name") or "").strip()
        if not tag:
            raise LookupError("The latest GitHub release has no tag.")
        name = str(release.get("name") or "").strip()
        published = str(release.get("published_at") or "").strip()
        value = {"tag": tag, "name": name, "published_at": published}
        display = f"{tag} ({truncated(name, 80)})" if name else tag
        return Observation(value=value, display=display)

    def compare(
        self, before: dict[str, Any] | None, after: dict[str, Any], spec: ProbeSpec,
    ) -> Change | None:
        return _compare_release(before, after)


class PyPiKind:
    name = "pypi"
    spec = ProbeSpec
    rate = RateLimit(calls=60, per_seconds=3600, scope="global")

    async def fetch(self, spec: ProbeSpec, http: httpx.AsyncClient, ctx: ProbeContext) -> Observation:
        assert spec.package is not None
        url = f"https://pypi.org/pypi/{quote(spec.package, safe='')}/json"
        data = await fetch_json(http, url, ctx=ctx, headers={"Accept": "application/json"})
        info = data.get("info") if isinstance(data, dict) else None
        version = info.get("version") if isinstance(info, dict) else None
        if not isinstance(version, str) or not version.strip():
            raise LookupError("PyPI did not report a latest version.")
        version = version.strip()
        return Observation(
            value={"version": version},
            display=f"{spec.package} {version}",
        )

    def compare(
        self, before: dict[str, Any] | None, after: dict[str, Any], spec: ProbeSpec,
    ) -> Change | None:
        previous = before.get("version") if before is not None else None
        current = after.get("version")
        if before is not None and previous == current:
            return None
        return Change(
            before=dict(before) if before is not None else None,
            after=after,
            summary=f"{previous} → {current}",
        )


class NpmKind:
    name = "npm"
    spec = ProbeSpec
    rate = RateLimit(calls=60, per_seconds=3600, scope="global")

    async def fetch(self, spec: ProbeSpec, http: httpx.AsyncClient, ctx: ProbeContext) -> Observation:
        assert spec.package is not None
        encoded = quote(spec.package, safe="@")
        url = f"https://registry.npmjs.org/{encoded}"
        data = await fetch_json(http, url, ctx=ctx, headers={"Accept": "application/json"})
        dist_tags = data.get("dist-tags") if isinstance(data, dict) else None
        latest = dist_tags.get("latest") if isinstance(dist_tags, dict) else None
        if not isinstance(latest, str) or not latest.strip():
            raise LookupError("npm did not report a latest version.")
        latest = latest.strip()
        return Observation(
            value={"latest": latest},
            display=f"{spec.package} {latest}",
        )

    def compare(
        self, before: dict[str, Any] | None, after: dict[str, Any], spec: ProbeSpec,
    ) -> Change | None:
        previous = before.get("latest") if before is not None else None
        current = after.get("latest")
        if before is not None and previous == current:
            return None
        return Change(
            before=dict(before) if before is not None else None,
            after=after,
            summary=f"{previous} → {current}",
        )


def _digest_of(entry: dict[str, Any]) -> str:
    digest = entry.get("digest")
    if isinstance(digest, str) and digest.strip():
        return digest.strip()
    images = entry.get("images")
    if isinstance(images, list):
        for image in images:
            if isinstance(image, dict):
                candidate = image.get("digest")
                if isinstance(candidate, str) and candidate.strip():
                    return candidate.strip()
    return ""


def _tag_key(match: re.Match[str], tag: str, order: int) -> tuple[Any, ...]:
    groups = [group for group in match.groups() if group is not None]
    numbers: list[int] = []
    for group in groups:
        if group.isdigit():
            numbers.append(int(group))
        else:
            numbers = []
            break
    if numbers:
        return (1, tuple(numbers), tag, -order)
    return (0, (), tag, -order)


class DockerTagKind:
    name = "docker_tag"
    spec = ProbeSpec
    rate = RateLimit(calls=30, per_seconds=3600, scope="global")

    async def fetch(self, spec: ProbeSpec, http: httpx.AsyncClient, ctx: ProbeContext) -> Observation:
        assert spec.image is not None
        pattern_text = spec.tag_pattern or DEFAULT_DOCKER_TAG_PATTERN
        try:
            pattern = re.compile(pattern_text)
        except re.error as error:
            raise LookupError(f"Invalid tag_pattern: {error}") from None
        url = (
            f"https://hub.docker.com/v2/repositories/{spec.image}/tags"
            "?page_size=100&ordering=last_updated"
        )
        data = await fetch_json(http, url, ctx=ctx, headers={"Accept": "application/json"})
        entries = data.get("results") if isinstance(data, dict) else data
        if not isinstance(entries, list):
            raise LookupError("Docker Hub answered with something other than a tag list.")
        matches: list[tuple[tuple[Any, ...], str, str]] = []
        for order, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            tag = entry.get("tag") or entry.get("name")
            if not isinstance(tag, str) or not tag:
                continue
            matched = pattern.search(tag)
            if matched is None:
                continue
            matches.append((_tag_key(matched, tag, order), tag, _digest_of(entry)))
        if not matches:
            raise LookupError(f"No Docker Hub tags matched {pattern_text!r} for {spec.image}.")
        _, tag, digest = max(matches, key=lambda item: item[0])
        value = {"tag": tag, "digest": digest}
        display = f"{tag} ({digest[:12]})" if digest else tag
        return Observation(value=value, display=display)

    def compare(
        self, before: dict[str, Any] | None, after: dict[str, Any], spec: ProbeSpec,
    ) -> Change | None:
        if before == after:
            return None
        if before is None:
            return Change(before=None, after=after, summary=f"Tag: {after.get('tag', '')}")
        old_tag, new_tag = before.get("tag"), after.get("tag")
        old_digest, new_digest = str(before.get("digest") or ""), str(after.get("digest") or "")
        if old_tag != new_tag:
            return Change(before=dict(before), after=after, summary=f"{old_tag} → {new_tag}")
        return Change(
            before=dict(before), after=after,
            summary=(
                f"{new_tag} digest changed: "
                f"{old_digest[:12] or 'none'} → {new_digest[:12] or 'none'}"
            ),
        )


KIND_GITHUB_RELEASE = GitHubReleaseKind()

__all__ = [
    "DockerTagKind",
    "GitHubReleaseKind",
    "KIND_DOCKER_TAG",
    "KIND_GITHUB_RELEASE",
    "KIND_NPM",
    "KIND_PYPI",
    "NpmKind",
    "PyPiKind",
]

KIND_PYPI = PyPiKind()
KIND_NPM = NpmKind()
KIND_DOCKER_TAG = DockerTagKind()

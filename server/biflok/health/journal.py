"""Journal, accomplishments and the about text: models, validation, orchestration (HG-02).
SQL lives in :mod:`biflok.health.store`; secret-looking strings are refused before storage
(07 §7.4). A linked partner reads ``partner``-visible journal entries only and never writes;
anyone else gets ``NotFound``. Accomplishments and about are owner-only. ``health_about`` has one
row per person with a ``rev`` counter; every write appends a ``health_about_revisions`` row
(0078, HG-04) that Activity shows as a unified diff and :func:`revert_about` copies back.
"""
from __future__ import annotations
import difflib
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy.ext.asyncio import AsyncEngine
JournalVisibility = Literal["private", "partner"]
AboutAuthor = Literal["hale", "user"]
Item = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
EntryText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
AccomplishmentText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
AboutText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=3000)]
Items = Annotated[list[Item], Field(max_length=100)]
class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")
class JournalCreate(_Model):
    entry_on: date
    entry: EntryText
    positives: Items = Field(default_factory=list)
    negatives: Items = Field(default_factory=list)
    symptoms: Items = Field(default_factory=list)
    mood: int | None = Field(default=None, ge=1, le=5)
    energy: int | None = Field(default=None, ge=1, le=5)
    visibility: JournalVisibility = "private"
class JournalUpdate(_Model):
    entry_on: date | None = None
    entry: EntryText | None = None
    positives: Items | None = None
    negatives: Items | None = None
    symptoms: Items | None = None
    mood: int | None = Field(default=None, ge=1, le=5)
    energy: int | None = Field(default=None, ge=1, le=5)
    visibility: JournalVisibility | None = None
    @model_validator(mode="after")
    def _not_null(self) -> "JournalUpdate":
        for name in ("entry_on", "entry", "positives", "negatives", "symptoms", "visibility"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self
class JournalEntry(_Model):
    id: int = Field(ge=1)
    person_key: str
    entry_on: date
    entry: str = Field(min_length=1, max_length=4000)
    positives: list[str] = Field(default_factory=list)
    negatives: list[str] = Field(default_factory=list)
    symptoms: list[str] = Field(default_factory=list)
    mood: int | None = Field(default=None, ge=1, le=5)
    energy: int | None = Field(default=None, ge=1, le=5)
    visibility: JournalVisibility = "private"
    created_at: AwareDatetime | None = None
class AccomplishmentCreate(_Model):
    text: AccomplishmentText
    achieved_on: date
class Accomplishment(_Model):
    id: int = Field(ge=1)
    person_key: str
    text: str = Field(min_length=1, max_length=300)
    achieved_on: date
    created_at: AwareDatetime | None = None
class AboutUpdate(_Model):
    text: AboutText = ""
    updated_by: AboutAuthor = "user"
    expected_rev: int | None = Field(default=None, ge=0)
    reason: str | None = Field(default=None, max_length=500)
class About(_Model):
    person_key: str
    text: str = Field(default="", max_length=3000)
    rev: int = Field(default=0, ge=0)
    updated_by: AboutAuthor | None = None
    updated_at: AwareDatetime | None = None
class AboutRevision(_Model):
    id: int = Field(ge=1)
    person_key: str
    rev: int = Field(ge=1)
    text: str = Field(default="", max_length=3000)
    updated_by: AboutAuthor
    reason: str | None = None
    reverted_from: int | None = None
    created_at: AwareDatetime | None = None
    previous_text: str | None = None
    def diff(self) -> str:
        """Unified diff from the previous revision (empty before the first)."""
        return about_diff(self.previous_text or "", self.text, self.rev)
def about_diff(before: str, after: str, rev: int) -> str:
    lines = difflib.unified_diff(before.splitlines(), after.splitlines(),
                                 f"about rev {rev - 1}", f"about rev {rev}", lineterm="")
    return "\n".join(lines)
@dataclass(frozen=True)
class SummaryInput:
    entries: list[JournalEntry]
    accomplishments: list[Accomplishment]
def _refuse(payload: object, label: str, message: str) -> None:
    from ..hive.schema import reject_secrets
    try:
        reject_secrets(payload, label=label)
    except ValueError:
        raise ValueError(message) from None
def _check_entry(data: JournalCreate | JournalUpdate) -> None:
    given = data.model_dump(exclude_unset=True)
    fields = {k: given[k] for k in ("entry", "positives", "negatives", "symptoms") if k in given}
    if fields:
        _refuse(fields, "journal", "A journal entry cannot contain a secret-looking string; remove it.")
async def create_entry(engine: AsyncEngine, person_key: str, data: JournalCreate, *,
                       viewer_key: str | None = None) -> JournalEntry:
    _check_entry(data)
    from . import store
    return await store.create_journal(engine, person_key, data, viewer_key=viewer_key)
async def list_entries(engine: AsyncEngine, person_key: str, *, viewer_key: str | None = None,
                       date_from: date | None = None, date_to: date | None = None,
                       limit: int = 100, before: tuple[date, int] | None = None) -> list[JournalEntry]:
    from . import store
    return await store.list_journal(engine, person_key, viewer_key=viewer_key,
                                   date_from=date_from, date_to=date_to, limit=limit, before=before)
async def delete_entry(engine: AsyncEngine, person_key: str, entry_id: int, *,
                       viewer_key: str | None = None) -> bool:
    from . import store
    return await store.delete_journal(engine, person_key, entry_id, viewer_key=viewer_key)
async def update_entry(engine: AsyncEngine, person_key: str, entry_id: int, data: JournalUpdate,
                       *, viewer_key: str | None = None) -> JournalEntry | None:
    _check_entry(data)
    from . import store
    return await store.update_journal(engine, person_key, entry_id, data, viewer_key=viewer_key)
async def add_accomplishment(engine: AsyncEngine, person_key: str, data: AccomplishmentCreate, *,
                             viewer_key: str | None = None) -> Accomplishment:
    _refuse({"text": data.text}, "accomplishment",
            "An accomplishment cannot contain a secret-looking string; remove it.")
    from . import store
    return await store.create_accomplishment(engine, person_key, data, viewer_key=viewer_key)
async def list_accomplishments(engine: AsyncEngine, person_key: str, *, viewer_key: str | None = None,
                               date_from: date | None = None, date_to: date | None = None,
                               limit: int = 100) -> list[Accomplishment]:
    from . import store
    return await store.list_accomplishments(engine, person_key, viewer_key=viewer_key,
                                            date_from=date_from, date_to=date_to, limit=limit)
async def get_about(engine: AsyncEngine, person_key: str, *, viewer_key: str | None = None) -> About:
    from . import store
    return await store.get_about(engine, person_key, viewer_key=viewer_key)
async def set_about(engine: AsyncEngine, person_key: str, data: AboutUpdate, *,
                    viewer_key: str | None = None) -> About:
    _refuse({"text": data.text}, "about", "The about text cannot contain a secret-looking string; remove it.")
    from . import store
    return await store.set_about(engine, person_key, data, viewer_key=viewer_key)
async def list_about_revisions(engine: AsyncEngine, person_key: str, *,
                               viewer_key: str | None = None, limit: int = 50) -> list[AboutRevision]:
    from . import store
    return await store.list_about_revisions(engine, person_key, viewer_key=viewer_key, limit=limit)
async def revert_about(engine: AsyncEngine, person_key: str, rev: int, *,
                       viewer_key: str | None = None, expected_rev: int | None = None,
                       actor: str | None = None) -> About:
    from . import store
    return await store.revert_about(engine, person_key, rev, viewer_key=viewer_key,
                                    expected_rev=expected_rev, actor=actor)
async def summary_input(engine: AsyncEngine, person_key: str, date_from: date, date_to: date, *,
                        viewer_key: str | None = None, limit: int = 100) -> SummaryInput:
    entries = await list_entries(engine, person_key, viewer_key=viewer_key,
                                 date_from=date_from, date_to=date_to, limit=limit)
    accomplishments = await list_accomplishments(
        engine, person_key, viewer_key=viewer_key, date_from=date_from, date_to=date_to, limit=limit)
    return SummaryInput(entries=entries, accomplishments=accomplishments)

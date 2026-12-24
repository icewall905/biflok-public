"""The migration head, read from the migration scripts, so a new revision needs no edit here."""

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

SERVER = Path(__file__).resolve().parents[1]


def migration_head() -> str:
    """The single head; Alembic raises when the history has more than one."""
    head = ScriptDirectory.from_config(Config(str(SERVER / "alembic.ini"))).get_current_head()
    assert head is not None, "there are no migrations"
    return head

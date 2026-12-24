"""News desk: the sources a news bee follows, the stories found in them, and each person's votes.

``news_sources`` is what a bee reads: an RSS/Atom ``feed`` address or a ``topic`` searched in the
news. ``news_items`` keeps each story once per bee (by address); a story outlives a removed source
only when somebody voted on it. ``news_votes`` holds one like (1) or dislike (-1) per person and
story. Everything goes away with its bee, and a person's votes with the person.
"""

from alembic import op

revision = "0080_news_desk"
down_revision = "0079_job_reach_escalation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(r"""
        CREATE TABLE IF NOT EXISTS news_sources (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            bee_id text NOT NULL REFERENCES bees(id) ON DELETE CASCADE,
            kind text NOT NULL CHECK (kind IN ('feed', 'topic')),
            name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 120),
            value text NOT NULL CHECK (char_length(value) BETWEEN 2 AND 500),
            enabled boolean NOT NULL DEFAULT true,
            added_by text REFERENCES people(key) ON DELETE SET NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            checked_at timestamptz,
            problem text,
            UNIQUE (bee_id, kind, value)
        )
    """)
    op.execute(r"""
        CREATE TABLE IF NOT EXISTS news_items (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            bee_id text NOT NULL REFERENCES bees(id) ON DELETE CASCADE,
            source_id bigint REFERENCES news_sources(id) ON DELETE SET NULL,
            url text NOT NULL CHECK (char_length(url) BETWEEN 8 AND 1000),
            title text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 300),
            summary text NOT NULL DEFAULT '',
            outlet text NOT NULL,
            image_url text,
            published_at timestamptz NOT NULL,
            found_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (bee_id, url)
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS news_items_newest_idx ON news_items (bee_id, published_at DESC, id DESC)")
    op.execute(r"""
        CREATE TABLE IF NOT EXISTS news_votes (
            item_id bigint NOT NULL REFERENCES news_items(id) ON DELETE CASCADE,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            vote smallint NOT NULL CHECK (vote IN (-1, 1)),
            voted_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (item_id, person_key)
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS news_votes_person_idx ON news_votes (person_key, voted_at DESC)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS news_votes")
    op.execute("DROP TABLE IF EXISTS news_items")
    op.execute("DROP TABLE IF EXISTS news_sources")

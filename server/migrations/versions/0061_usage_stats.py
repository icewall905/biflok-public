"""Usage statistics: one row per model call and hourly counts per HTTP endpoint.

``llm_calls`` records who asked (a turn, a bee, a team, a colony mission, ...), which
endpoint and model answered, the prompt and completion tokens the server reported (or an
estimate for streamed replies, marked ``estimated``), how long it took and whether it worked.
``api_calls`` keeps one row per hour, method, route template and status with the call count
and the summed and slowest latency, so the console can chart endpoint traffic cheaply.
Both are pruned on the trace retention window.

Downgrade drops both tables.
"""

from alembic import op

revision = "0061_usage_stats"
down_revision = "0060_board_forums"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE llm_calls (
            id bigserial PRIMARY KEY,
            at timestamptz NOT NULL DEFAULT now(),
            agent_kind text NOT NULL,
            agent text NOT NULL DEFAULT '',
            detail text NOT NULL DEFAULT '',
            run_id bigint,
            endpoint text NOT NULL DEFAULT '',
            model text NOT NULL DEFAULT '',
            mode text NOT NULL,
            prompt_tokens integer NOT NULL DEFAULT 0,
            completion_tokens integer NOT NULL DEFAULT 0,
            estimated boolean NOT NULL DEFAULT false,
            ms integer NOT NULL DEFAULT 0,
            ok boolean NOT NULL,
            error text
        )
    """)
    op.execute("CREATE INDEX llm_calls_at_idx ON llm_calls (at)")
    op.execute("CREATE INDEX llm_calls_agent_idx ON llm_calls (agent_kind, agent, at)")
    op.execute("""
        CREATE TABLE api_calls (
            hour timestamptz NOT NULL,
            method text NOT NULL,
            route text NOT NULL,
            status smallint NOT NULL,
            calls integer NOT NULL DEFAULT 0,
            total_ms bigint NOT NULL DEFAULT 0,
            max_ms integer NOT NULL DEFAULT 0,
            PRIMARY KEY (hour, method, route, status)
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS api_calls")
    op.execute("DROP TABLE IF EXISTS llm_calls")

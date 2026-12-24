"""Count requests to the LLM provider, for its free limits.

A free tier limits the requests of the whole project in a minute and in a day. The
worker writes a row before each request. The API sets the most requests of a run aside
before it starts, and only the rows count once the run has ended.

Revision: 0006
Previous: 0005
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE public.budget_ledger ADD COLUMN reserved_requests integer "
        "NOT NULL DEFAULT 0 CHECK (reserved_requests >= 0)"
    )
    # `at` is the request's turn, which can be a minute ahead.
    op.execute(
        """
        CREATE TABLE public.llm_requests (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            run_id text NOT NULL REFERENCES public.runs ON DELETE CASCADE,
            at timestamptz NOT NULL,
            input_tokens integer NOT NULL CHECK (input_tokens >= 0)
        )
        """
    )
    op.execute("CREATE INDEX llm_requests_at ON public.llm_requests (at)")
    op.execute("CREATE INDEX llm_requests_run ON public.llm_requests (run_id)")
    for grant in (
        "INSERT (reserved_requests) ON public.budget_ledger TO nightshift_api",
        "SELECT ON public.llm_requests TO nightshift_api",
        "SELECT (reserved_requests) ON public.budget_ledger TO nightshift_worker",
        "SELECT, INSERT (run_id, at, input_tokens) "
        "ON public.llm_requests TO nightshift_worker",
    ):
        op.execute(f"GRANT {grant}")


def downgrade() -> None:
    op.execute("DROP TABLE public.llm_requests")
    op.execute("ALTER TABLE public.budget_ledger DROP COLUMN reserved_requests")

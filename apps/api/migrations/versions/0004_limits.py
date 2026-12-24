"""Add what limits public runs: visitors, tokens, repeated requests and money.

Revision: 0004
Previous: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # One row for each started run. The visitor is a keyed hash (SEC-32).
    op.execute(
        """
        CREATE TABLE public.rate_limits (
            run_id text PRIMARY KEY REFERENCES public.runs ON DELETE CASCADE,
            visitor_hash text NOT NULL CHECK (visitor_hash ~ '^[0-9a-f]{64}$'),
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX rate_limits_visitor ON public.rate_limits (visitor_hash)")
    # Half of the daily key. The other half is the edge key, which isn't in the
    # database. Once a salt is deleted, nobody can compute that day's hashes again.
    op.execute(
        """
        CREATE TABLE public.visitor_salts (
            day date PRIMARY KEY,
            salt bytea NOT NULL CHECK (octet_length(salt) = 32)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE public.idempotency_keys (
            key uuid PRIMARY KEY,
            run_id text NOT NULL REFERENCES public.runs ON DELETE CASCADE,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    # Turnstile notices a second use only after some seconds, so we remember it.
    op.execute(
        """
        CREATE TABLE public.turnstile_tokens (
            sha256 text PRIMARY KEY CHECK (sha256 ~ '^[0-9a-f]{64}$'),
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    # Money in billionths of a dollar. Until a run is settled, all of its reservation
    # counts as spent (LLM-04).
    op.execute(
        """
        CREATE TABLE public.budget_ledger (
            run_id text PRIMARY KEY REFERENCES public.runs ON DELETE CASCADE,
            day date NOT NULL,
            reserved_nano bigint NOT NULL CHECK (reserved_nano > 0),
            spent_nano bigint CHECK (spent_nano >= 0)
        )
        """
    )
    op.execute("CREATE INDEX budget_ledger_day ON public.budget_ledger (day)")
    # The API can call this, but has no right to delete anything itself.
    op.execute(
        """
        CREATE FUNCTION public.delete_expired() RETURNS void
        LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
            DELETE FROM public.runs
                WHERE is_public AND finished_at IS NOT NULL
                AND created_at < now() - interval '30 days';
            DELETE FROM public.rate_limits
                WHERE created_at < now() - interval '7 days';
            DELETE FROM public.visitor_salts
                WHERE day < (now() AT TIME ZONE 'UTC')::date - 1;
            DELETE FROM public.idempotency_keys
                WHERE created_at < now() - interval '1 day';
            DELETE FROM public.turnstile_tokens
                WHERE created_at < now() - interval '1 day';
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION public.delete_expired() FROM PUBLIC")
    for grant in (
        "SELECT, INSERT ON public.rate_limits TO nightshift_api",
        "SELECT, INSERT ON public.visitor_salts TO nightshift_api",
        "SELECT, INSERT ON public.idempotency_keys TO nightshift_api",
        "SELECT, INSERT ON public.turnstile_tokens TO nightshift_api",
        "SELECT, INSERT (run_id, day, reserved_nano), UPDATE (spent_nano) "
        "ON public.budget_ledger TO nightshift_api",
        "EXECUTE ON FUNCTION public.delete_expired() TO nightshift_api",
        "SELECT (run_id), UPDATE (spent_nano) "
        "ON public.budget_ledger TO nightshift_worker",
    ):
        op.execute(f"GRANT {grant}")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.delete_expired()")
    for table in (
        "budget_ledger", "turnstile_tokens", "idempotency_keys", "visitor_salts",
        "rate_limits",
    ):  # fmt: skip
        op.execute(f"DROP TABLE public.{table}")

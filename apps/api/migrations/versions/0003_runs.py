"""Add runs, their journal, their public events and their diagnoses.

Revision: 0003
Previous: 0002
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

FINISHED = "('completed', 'failed', 'budget_exhausted', 'provider_error', 'cancelled')"


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE public.runs (
            id text PRIMARY KEY CHECK (id ~ '^run_[0-9a-f]{{32}}$'),
            incident_id text NOT NULL REFERENCES public.incidents,
            is_public boolean NOT NULL DEFAULT true,
            state text NOT NULL DEFAULT 'queued',
            reason text CHECK (reason ~ '^[a-z_]{{1,40}}$'),
            model text CHECK (char_length(model) <= 100),
            created_at timestamptz NOT NULL DEFAULT now(),
            started_at timestamptz,
            finished_at timestamptz,
            lease_token uuid,
            lease_until timestamptz,
            attempts integer NOT NULL DEFAULT 0,
            CONSTRAINT runs_end_has_a_time
                CHECK ((finished_at IS NOT NULL) = (state IN {FINISHED}))
        )
        """
    )
    op.execute("CREATE INDEX runs_by_time ON public.runs (created_at)")
    op.execute(
        "CREATE INDEX runs_unfinished ON public.runs (created_at) "
        "WHERE finished_at IS NULL"
    )
    # The same table as nightshift_runs/states.py. Two services change this column, so
    # neither has to trust the other.
    op.execute(
        """
        CREATE FUNCTION public.check_run_state() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        DECLARE
            allowed boolean;
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.state <> 'queued' THEN
                    RAISE check_violation USING MESSAGE = 'a run starts as queued';
                END IF;
                RETURN NEW;
            END IF;
            IF NEW.state = OLD.state THEN
                IF OLD.finished_at IS NOT NULL THEN
                    RAISE check_violation USING MESSAGE = 'a finished run is final';
                END IF;
                RETURN NEW;
            END IF;
            allowed := CASE OLD.state
                WHEN 'queued' THEN
                    NEW.state IN ('running', 'failed', 'cancelled')
                WHEN 'running' THEN
                    NEW.state IN ('verifying', 'failed', 'budget_exhausted',
                                  'provider_error', 'cancelled')
                WHEN 'verifying' THEN
                    NEW.state IN ('completed', 'failed', 'budget_exhausted',
                                  'provider_error', 'cancelled')
                ELSE false
            END;
            IF NOT allowed THEN
                RAISE check_violation USING MESSAGE = 'this state can''t follow';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER runs_state BEFORE INSERT OR UPDATE ON public.runs
        FOR EACH ROW EXECUTE FUNCTION public.check_run_state()
        """
    )
    # Text and not jsonb: jsonb changes numbers and the order of keys, and the model's
    # blocks have to go back to the provider exactly as they came.
    op.execute(
        """
        CREATE TABLE public.run_steps (
            run_id text NOT NULL REFERENCES public.runs ON DELETE CASCADE,
            number integer NOT NULL CHECK (number >= 0),
            step text NOT NULL CHECK (octet_length(step) <= 2097152),
            PRIMARY KEY (run_id, number)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE public.run_events (
            run_id text NOT NULL REFERENCES public.runs ON DELETE CASCADE,
            number integer NOT NULL CHECK (number >= 1),
            at timestamptz NOT NULL DEFAULT now(),
            event text NOT NULL CHECK (octet_length(event) <= 32768),
            PRIMARY KEY (run_id, number)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE public.diagnoses (
            run_id text PRIMARY KEY REFERENCES public.runs ON DELETE CASCADE,
            result text NOT NULL CHECK (octet_length(result) <= 65536)
        )
        """
    )
    # A view runs with the rights of its owner. The API may read this and not the
    # table behind it, so it can't return an answer too early, even by mistake.
    op.execute(
        """
        CREATE VIEW public.finished_answers AS
        SELECT runs.id AS run_id, incident_answers.answer
        FROM public.runs
        JOIN public.incident_answers USING (incident_id)
        WHERE runs.finished_at IS NOT NULL
        """
    )
    for grant in (
        "SELECT, INSERT (id, incident_id), UPDATE (state, reason, finished_at) "
        "ON public.runs TO nightshift_api",
        "SELECT ON public.run_events TO nightshift_api",
        "SELECT ON public.diagnoses TO nightshift_api",
        "SELECT ON public.finished_answers TO nightshift_api",
        "SELECT, UPDATE (state, reason, model, started_at, finished_at, lease_token, "
        "lease_until, attempts) ON public.runs TO nightshift_worker",
        "SELECT, INSERT ON public.run_steps TO nightshift_worker",
        "SELECT, INSERT ON public.run_events TO nightshift_worker",
        "SELECT, INSERT ON public.diagnoses TO nightshift_worker",
    ):
        op.execute(f"GRANT {grant}")


def downgrade() -> None:
    op.execute("DROP VIEW public.finished_answers")
    for table in ("diagnoses", "run_events", "run_steps", "runs"):
        op.execute(f"DROP TABLE public.{table}")
    op.execute("DROP FUNCTION public.check_run_state()")

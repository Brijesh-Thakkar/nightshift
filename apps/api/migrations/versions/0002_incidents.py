"""Add the incidents that visitors can choose, and their answers.

Revision: 0002
Previous: 0001

The answers are in a table of their own that no service may read. Migration 0003 adds
the only way to one: a view that shows it once a run has ended.
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("GRANT USAGE ON SCHEMA public TO nightshift_worker")
    op.execute(
        """
        CREATE TABLE public.incidents (
            id text PRIMARY KEY CHECK (id ~ '^inc_[a-z0-9]{4,32}$'),
            position smallint NOT NULL UNIQUE,
            difficulty text NOT NULL CHECK (difficulty IN ('easy', 'medium', 'hard')),
            alert text NOT NULL CHECK (octet_length(alert) <= 4096),
            manifest_sha256 text NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$')
        )
        """
    )
    op.execute(
        """
        CREATE TABLE public.incident_answers (
            incident_id text PRIMARY KEY
                REFERENCES public.incidents ON DELETE CASCADE,
            answer text NOT NULL CHECK (octet_length(answer) <= 16384)
        )
        """
    )
    op.execute("GRANT SELECT ON public.incidents TO nightshift_api, nightshift_worker")


def downgrade() -> None:
    op.execute("DROP TABLE public.incident_answers")
    op.execute("DROP TABLE public.incidents")
    op.execute("REVOKE USAGE ON SCHEMA public FROM nightshift_worker")

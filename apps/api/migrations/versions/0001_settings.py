"""Close the public schema and add the settings table.

Revision: 0001
Previous: none
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
    op.execute("GRANT USAGE ON SCHEMA public TO nightshift_api")
    op.execute(
        """
        CREATE TABLE public.settings (
            key text PRIMARY KEY
                CONSTRAINT settings_key_length
                CHECK (char_length(key) BETWEEN 1 AND 100),
            value jsonb NOT NULL,
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("GRANT SELECT ON public.settings TO nightshift_api")
    op.execute("GRANT SELECT ON public.alembic_version TO nightshift_api")


def downgrade() -> None:
    op.execute("REVOKE SELECT ON public.alembic_version FROM nightshift_api")
    op.execute("DROP TABLE public.settings")
    op.execute("REVOKE USAGE ON SCHEMA public FROM nightshift_api")
    # Postgres 15 and later grant PUBLIC only USAGE on this schema by default.
    op.execute("GRANT USAGE ON SCHEMA public TO PUBLIC")

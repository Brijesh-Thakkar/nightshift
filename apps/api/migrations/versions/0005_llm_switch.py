"""Show both services whether calls to a model are allowed (SEC-31).

Revision: 0005
Previous: 0004

The worker has no rights on `settings`, so it gets a view with this one value. Calls
are off until somebody turns them on: a missing or damaged setting means off.
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE VIEW public.llm_switch AS
        SELECT EXISTS (
            SELECT FROM public.settings
            WHERE key = 'llm_enabled' AND value = 'true'::jsonb
        ) AS enabled
        """
    )
    op.execute("GRANT SELECT ON public.llm_switch TO nightshift_api, nightshift_worker")


def downgrade() -> None:
    op.execute("DROP VIEW public.llm_switch")

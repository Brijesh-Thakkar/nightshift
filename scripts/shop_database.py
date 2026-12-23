"""Prepare the shop's database on the local Postgres."""

from local_postgres import LocalPostgres

from nightshift_shop.migrate import MIGRATIONS, migrate
from nightshift_shop.seed import seed


def create_shop_database(
    server: LocalPostgres, name: str, *, migrated: bool = True
) -> None:
    server.create_database(name)
    server.run_sql_file(MIGRATIONS / "roles.sql", name)
    if migrated:
        migrate(server.url("shop_owner", name))
        seed(server.url("shop_owner", name))

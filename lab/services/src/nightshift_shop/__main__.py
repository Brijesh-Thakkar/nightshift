"""Starts one service, or prepares the database: `python -m nightshift_shop <name>`."""

import argparse
import sys
from collections.abc import Callable
from importlib import import_module
from typing import Any

import psycopg
from pydantic import Field, SecretStr, ValidationError

from nightshift_shop.logs import ShopLog, capture_library_logs
from nightshift_shop.migrate import MigrationError, migrate
from nightshift_shop.seed import seed
from nightshift_shop.server import serve
from nightshift_shop.settings import ServiceSettings

# Each service, with the name of its settings class.
SERVICES = {
    "gateway": "GatewaySettings",
    "catalog": "CatalogSettings",
    "cart": "CartSettings",
    "checkout": "CheckoutSettings",
    "inventory": "InventorySettings",
    "payment": "PaymentSettings",
    "notifier": "NotifierSettings",
    "payment-provider": "ProviderSettings",
}
SETUP: dict[str, Callable[[str], object]] = {"migrate": migrate, "seed": seed}


class SetupSettings(ServiceSettings):
    owner_database_url: SecretStr = Field(min_length=1)


def load[S: ServiceSettings](kind: type[S], name: str) -> S:
    """Read the settings. A problem is reported by its name, never by its value."""
    try:
        return kind()
    except ValidationError as error:
        names = {str(item["loc"][0]) for item in error.errors() if item["loc"]}
        ShopLog(name, "unknown").error(
            "settings_invalid",
            "The settings are missing or not valid.",
            reason=", ".join(sorted(names)),
        )
        sys.exit(1)


def run_setup(name: str) -> None:
    settings = load(SetupSettings, name)
    log = ShopLog(name, settings.version)
    capture_library_logs(log)
    try:
        SETUP[name](settings.owner_database_url.get_secret_value())
    except (psycopg.Error, MigrationError) as error:
        log.error(
            "setup_failed",
            "The database could not be prepared.",
            error_type=type(error).__name__,
        )
        sys.exit(1)
    log.info("setup_done", "The database is prepared.")


def run_service(name: str) -> None:
    # Only this one service is loaded, which keeps the process small.
    module: Any = import_module(f"nightshift_shop.services.{name.replace('-', '_')}")
    settings: ServiceSettings = load(getattr(module, SERVICES[name]), name)
    capture_library_logs(ShopLog(name, settings.version))
    serve(module.create_app(settings), settings)


def main() -> None:
    parser = argparse.ArgumentParser(prog="nightshift_shop")
    parser.add_argument("name", choices=[*SERVICES, *SETUP])
    name: str = parser.parse_args().name
    if name in SETUP:
        run_setup(name)
    else:
        run_service(name)


if __name__ == "__main__":
    main()

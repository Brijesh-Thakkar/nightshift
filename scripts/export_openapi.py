"""Write apps/api/openapi.json from the code. No server or database is needed."""

import json

from local_postgres import ROOT
from pydantic import SecretStr

from nightshift_api.app import create_app
from nightshift_api.settings import Environment, Settings

OPENAPI_PATH = ROOT / "apps" / "api" / "openapi.json"


def render() -> str:
    settings = Settings(
        environment=Environment.TEST,
        database_url=SecretStr("postgresql://unused@/unused?host=/unused"),
        edge_hmac_key=SecretStr("00" * 32),
    )
    return json.dumps(create_app(settings).openapi(), indent=2) + "\n"


if __name__ == "__main__":
    OPENAPI_PATH.write_text(render(), encoding="utf-8")

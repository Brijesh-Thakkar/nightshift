"""Run the API as the container does: `python -m nightshift_api`."""

import os
import re

import uvicorn

from nightshift_api.app import create_app
from nightshift_runs.logs import configure_logging


def read_port() -> int:
    """Read PORT, which Cloud Run sets."""
    value = os.environ.get("PORT", "8080")
    if not re.fullmatch(r"[0-9]{1,5}", value) or not 1 <= int(value) <= 65535:
        raise SystemExit("PORT must be a number from 1 to 65535")
    return int(value)


def main() -> None:
    configure_logging()
    uvicorn.run(
        create_app(),
        host="0.0.0.0",  # noqa: S104  (inside a container, behind the platform)
        port=read_port(),
        # These three can also come from the environment, so they are set here.
        workers=1,
        proxy_headers=False,
        forwarded_allow_ips="",
        server_header=False,
        access_log=False,
        log_config=None,
        # Cloud Run stops the process 10 seconds after it asks.
        timeout_graceful_shutdown=8,
    )


if __name__ == "__main__":
    main()

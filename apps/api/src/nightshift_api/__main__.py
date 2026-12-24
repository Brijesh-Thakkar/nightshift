"""Run the API as the container does: `python -m nightshift_api`."""

import uvicorn

from nightshift_api.app import create_app
from nightshift_runs.logs import configure_logging
from nightshift_runs.port import read_port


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

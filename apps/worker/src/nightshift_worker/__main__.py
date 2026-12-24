"""Run the worker as the container does: `python -m nightshift_worker`."""

import uvicorn

from nightshift_runs.logs import configure_logging
from nightshift_runs.port import read_port
from nightshift_worker.app import create_app
from nightshift_worker.settings import load_settings


def main() -> None:
    configure_logging()
    uvicorn.run(
        create_app(load_settings()),
        host="0.0.0.0",  # noqa: S104  (inside a container, behind the platform)
        port=read_port(),
        workers=1,
        proxy_headers=False,
        forwarded_allow_ips="",
        server_header=False,
        access_log=False,
        log_config=None,
        # Cloud Run stops the process 10 seconds after it asks. The journal has
        # everything up to the last step, so there is nothing to wait for.
        timeout_graceful_shutdown=2,
    )


if __name__ == "__main__":
    main()

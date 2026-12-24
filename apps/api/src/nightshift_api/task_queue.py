"""Hand a run to the worker, through Cloud Tasks.

Over REST and not with Google's client library: this is one request, and the library
would add gRPC to the image.
https://docs.cloud.google.com/tasks/docs/reference/rest/v2/projects.locations.queues.tasks/create
"""

import base64
import json
from typing import Protocol

import httpx2

API = "https://cloudtasks.googleapis.com/v2"
# Every process on Cloud Run can ask this address for its own account's token.
METADATA = "http://metadata.google.internal/computeMetadata/v1/instance"
TIMEOUT_S = 4.0
# How long Cloud Tasks waits for the worker, a little longer than Cloud Run lets one
# request take (infra/worker.tf).
DEADLINE = "630s"


class QueueUnavailable(Exception):
    """The task may not be in the queue. The message is for the log only."""


class TaskQueue(Protocol):
    async def add(self, run_id: str) -> None:
        """Queue this run. A second time does nothing. Raises QueueUnavailable."""
        ...


class CloudTasks:
    def __init__(
        self,
        queue: str,
        worker_url: str,
        account: str,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._queue = queue
        self._worker_url = worker_url
        self._account = account
        self._transport = transport

    async def add(self, run_id: str) -> None:
        try:
            async with httpx2.AsyncClient(
                timeout=TIMEOUT_S,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                answer = await client.post(
                    f"{API}/{self._queue}/tasks",
                    headers={"Authorization": f"Bearer {await _token(client)}"},
                    json={"task": self._task(run_id)},
                )
        except httpx2.HTTPError as error:
            raise QueueUnavailable(type(error).__name__) from None
        # 409: a task with this name exists, so the run is already in the queue.
        if answer.status_code not in (200, 409):
            raise QueueUnavailable(f"HTTP {answer.status_code}")

    def _task(self, run_id: str) -> dict[str, object]:
        body = json.dumps({"run_id": run_id}).encode()
        return {
            "name": f"{self._queue}/tasks/{run_id}",
            "dispatchDeadline": DEADLINE,
            "httpRequest": {
                "url": f"{self._worker_url}/internal/tasks/run",
                "httpMethod": "POST",
                "headers": {"Content-Type": "application/json"},
                "body": base64.b64encode(body).decode(),
                "oidcToken": {
                    "serviceAccountEmail": self._account,
                    "audience": self._worker_url,
                },
            },
        }


async def _token(client: httpx2.AsyncClient) -> str:
    answer = await client.get(
        f"{METADATA}/service-accounts/default/token",
        headers={"Metadata-Flavor": "Google"},
    )
    if answer.status_code != 200:
        raise QueueUnavailable(f"no token, HTTP {answer.status_code}")
    try:
        token = answer.json()["access_token"]
    except ValueError, KeyError, TypeError:
        raise QueueUnavailable("no token") from None
    if not isinstance(token, str):
        raise QueueUnavailable("no token")
    return token

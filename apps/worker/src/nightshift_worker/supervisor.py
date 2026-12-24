"""Start an investigation, and stop it when it may not go on.

The investigation runs in a child process. This side only watches: it renews the lease
and reads the off switch every few seconds, and kills the child if the switch is off,
the lease is lost, or it can't find out.
"""

import logging
import multiprocessing
import threading
import time
from enum import StrEnum

from nightshift_runs.limits import BLIND_S, HEARTBEAT_S
from nightshift_runs.logs import current_run_id
from nightshift_runs.states import Reason, RunState
from nightshift_worker.database import Database, DatabaseDown
from nightshift_worker.investigation import Exit, Job, MakeGateway, main
from nightshift_worker.lease import (
    Lease,
    LeaseLost,
    NotTaken,
    beat,
    end_without_result,
    has_ended,
    let_go,
    take,
)
from nightshift_worker.settings import Settings

logger = logging.getLogger("nightshift_worker")

MAX_ATTEMPTS = 3  # The queue has the same number (infra/queue.tf).
# Cloud Run gives a request 10 minutes. The agent's own limit is 5 minutes of work.
MAX_SECONDS = 540.0
LOOK_S = 0.25
GOODBYE_S = 3.0  # For the last log lines of an investigation that has ended.


class Outcome(StrEnum):
    DONE = "done"  # The task can be forgotten.
    TRY_AGAIN = "try_again"


class _Watch:
    """Renews the lease on a thread of its own, so a stuck network can't hide."""

    def __init__(self, settings: Settings, lease: Lease) -> None:
        self._database = Database(settings.database_url, timeout_ms=2000, tries=1)
        self._lease = lease
        self._stopping = threading.Event()
        self.last_seen = time.monotonic()
        self.lost = False
        self.switched_off = False
        self._thread = threading.Thread(target=self._work, daemon=True)
        self._thread.start()

    def _work(self) -> None:
        while not self._stopping.wait(HEARTBEAT_S):
            asked = time.monotonic()
            try:
                self.switched_off = not beat(self._database, self._lease)
            except LeaseLost:
                self.lost = True
            except DatabaseDown:
                continue
            self.last_seen = asked
        self._database.close()

    def stop(self) -> None:
        self._stopping.set()


def run_task(settings: Settings, make_gateway: MakeGateway, run_id: str) -> Outcome:
    """Work on a run until it ends. Safe to call twice, and at the same time."""
    token = current_run_id.set(run_id)
    database = Database(settings.database_url, tries=2)
    try:
        taken = take(database, run_id)
        if isinstance(taken, NotTaken):
            logger.info("nothing to do", extra={"reason": taken.value})
            # A second delivery isn't finished while the first one works: if that one
            # dies, this one has to go on.
            return Outcome.DONE if taken is NotTaken.FINISHED else Outcome.TRY_AGAIN
        return _work_on(settings, make_gateway, database, taken)
    except LeaseLost:
        return Outcome.TRY_AGAIN
    except DatabaseDown:
        logger.warning("database unavailable")
        return Outcome.TRY_AGAIN
    finally:
        database.close()
        current_run_id.reset(token)


def _work_on(
    settings: Settings, make_gateway: MakeGateway, database: Database, lease: Lease
) -> Outcome:
    logger.info("run taken", extra={"attempt": lease.attempt})
    if not lease.allowed:
        return _switched_off(database, lease)
    if lease.attempt > MAX_ATTEMPTS:
        end_without_result(database, lease, RunState.FAILED, Reason.INTERNAL)
        return Outcome.DONE
    child = multiprocessing.get_context("spawn").Process(
        target=main, args=(Job(settings, lease, make_gateway),), daemon=True
    )
    started = time.monotonic()
    watch = _Watch(settings, lease)
    try:
        child.start()
        problem = None
        while child.is_alive() and problem is None:
            child.join(LOOK_S)
            now = time.monotonic()
            if watch.switched_off:
                problem = "switched_off"
            elif watch.lost:
                if has_ended(database, lease.run_id):
                    # It has just saved its end, and is about to exit.
                    child.join(GOODBYE_S)
                    return Outcome.DONE
                problem = "lease_lost"
            elif now - watch.last_seen > BLIND_S:
                problem = "blind"
            elif now - started > MAX_SECONDS:
                problem = "too_slow"
    finally:
        watch.stop()
        if child.pid is not None:
            child.kill()  # Does nothing if it has ended.
            child.join()
    if problem is not None:
        logger.warning("investigation stopped", extra={"reason": problem})
    if problem == "switched_off":
        return _switched_off(database, lease)
    if problem is None and child.exitcode == Exit.ENDED:
        return Outcome.DONE
    if problem is None and child.exitcode not in list(Exit):
        logger.error("investigation crashed")
    if lease.attempt >= MAX_ATTEMPTS and problem != "lease_lost":
        end_without_result(database, lease, RunState.FAILED, Reason.INTERNAL)
        return Outcome.DONE
    let_go(database, lease)
    return Outcome.TRY_AGAIN


def _switched_off(database: Database, lease: Lease) -> Outcome:
    end_without_result(database, lease, RunState.CANCELLED, Reason.SWITCHED_OFF)
    return Outcome.DONE

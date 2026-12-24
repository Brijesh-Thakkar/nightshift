"""Run or resume one investigation, in a process of its own.

A process can be killed at any moment, also during a call to a model. That is what
makes the off switch quick (SEC-31), and the journal makes it safe (AGT-10).
"""

import json
import logging
import multiprocessing
import os
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path

from opentelemetry import trace

from nightshift_agent.budget import Limits
from nightshift_agent.gateway.connect import connect
from nightshift_agent.gateway.gateway import Gateway
from nightshift_agent.loop import investigate
from nightshift_agent.method import NIGHTSHIFT
from nightshift_agent.steps import RunResult, Stop
from nightshift_agent.store import StoreError
from nightshift_runs import tracing
from nightshift_runs.logs import configure_logging, current_run_id
from nightshift_runs.states import Reason, RunState
from nightshift_telemetry.toolbox import Toolbox, open_replay
from nightshift_worker.bundles import (
    BundleDamaged,
    BundleUnavailable,
    checked_bundle,
)
from nightshift_worker.database import Connection, Database, DatabaseDown
from nightshift_worker.lease import Lease, LeaseLost, end, end_without_result
from nightshift_worker.pace import DatabasePace
from nightshift_worker.publish import Publisher
from nightshift_worker.settings import Settings
from nightshift_worker.spans import StepSpans
from nightshift_worker.store import PostgresStore

logger = logging.getLogger("nightshift_worker")

type MakeGateway = Callable[[], Gateway]


class Exit(IntEnum):
    """What the process says when it ends. Any other number is a crash."""

    ENDED = 0  # The run has its final state.
    LOST = 10
    TRY_AGAIN = 11
    ORPHANED = 12


@dataclass(frozen=True)
class Job:
    settings: Settings
    lease: Lease
    make_gateway: MakeGateway


ENDS = {
    Stop.ANSWERED: (RunState.COMPLETED, None),
    Stop.REFUSAL: (RunState.FAILED, Reason.MODEL_REFUSED),
    Stop.PROVIDER_ERROR: (RunState.PROVIDER_ERROR, None),
    Stop.BUDGET_EXHAUSTED: (RunState.BUDGET_EXHAUSTED, None),
}


def gateway_from_environment() -> Gateway:
    return connect(os.environ)


def main(job: Job) -> None:
    """The entry point of the process."""
    threading.Thread(target=_die_with_parent, daemon=True).start()
    configure_logging()
    current_run_id.set(job.lease.run_id)
    sys.exit(run(job))


def _die_with_parent() -> None:
    """Without its parent, nobody would watch the off switch."""
    parent = multiprocessing.parent_process()
    if parent is not None:
        parent.join()
        os._exit(Exit.ORPHANED)


def run(job: Job) -> Exit:
    database = Database(job.settings.database_url)
    try:
        return _run(job, database)
    except LeaseLost:
        return Exit.LOST
    except (DatabaseDown, BundleUnavailable) as error:
        logger.warning("will try again", extra={"error_type": type(error).__name__})
        return Exit.TRY_AGAIN
    finally:
        database.close()


def _run(job: Job, database: Database) -> Exit:
    lease, limits = job.lease, Limits()
    try:
        gateway = job.make_gateway()
        with (
            checked_bundle(
                job.settings.bundles(),
                job.settings.pins(),
                lease.incident_id,
                lease.manifest_sha256,
            ) as folder,
            opened(folder) as toolbox,
        ):
            tracer = tracing.make_tracer("nightshift-worker")
            parent = tracing.run_context(lease.run_id)
            with tracer.start_as_current_span(
                "invoke_agent nightshift", parent, record_exception=False
            ) as span:
                span.set_attributes(
                    {
                        tracing.OPERATION: "invoke_agent",
                        tracing.AGENT: NIGHTSHIFT.name,
                        tracing.MODEL: gateway.model,
                        tracing.ATTEMPT: lease.attempt,
                        tracing.INCIDENT: lease.incident_id,
                    }
                )
                store = PostgresStore(
                    database,
                    lease,
                    Publisher(gateway.model, limits),
                    model=gateway.model,
                    saved=StepSpans(tracer, trace.set_span_in_context(span)),
                )
                pace = DatabasePace(
                    database,
                    lease,
                    requests=job.settings.llm_requests_per_minute,
                    tokens=job.settings.llm_tokens_per_minute,
                )
                result = investigate(
                    NIGHTSHIFT, gateway, toolbox, store, lease.run_id,
                    limits=limits, pace=pace,
                )  # fmt: skip
                state, reason = ENDS[result.stop]
                span.set_attributes(
                    {tracing.STATE: state.value, tracing.COST: result.spent.cost_nano}
                )
    except BundleDamaged as error:
        logger.error("bundle refused", extra={"error_type": type(error).__name__})
        reason = Reason.INCIDENT_UNUSABLE
        end_without_result(database, lease, RunState.FAILED, reason)
        return Exit.ENDED
    except StoreError as error:
        # Another version started it, or its journal is damaged. It can't go on.
        logger.error("journal refused", extra={"error_type": type(error).__name__})
        end_without_result(database, lease, RunState.FAILED, Reason.INTERNAL)
        return Exit.ENDED
    end(database, lease, state, reason, record=lambda c: _save(c, lease, result))
    logger.info("run ended", extra={"state": state.value, "attempt": lease.attempt})
    return Exit.ENDED


@contextmanager
def opened(folder: Path) -> Iterator[Toolbox]:
    """Open the tools. Every file has the right hash, so a failure here is for good."""
    with ExitStack() as stack:
        try:
            toolbox = stack.enter_context(open_replay(folder))
        except Exception as error:
            # The type is enough. A text could quote the bundle.
            raise BundleDamaged(type(error).__name__) from None
        yield toolbox


def _save(connection: Connection, lease: Lease, result: RunResult) -> None:
    connection.execute(
        "INSERT INTO diagnoses VALUES (%s, %s)", (lease.run_id, result_json(result))
    )
    connection.execute(
        "UPDATE budget_ledger SET spent_nano = %s WHERE run_id = %s",
        (result.spent.cost_nano, lease.run_id),
    )


def result_json(result: RunResult) -> str:
    """The public part of a result. The API reads it with a schema of its own."""
    whole = result.model_dump(mode="json", by_alias=True)
    return json.dumps(
        {
            "diagnosis": whole["diagnosis"],
            "verification": whole["verification"],
            "reasons": [reason[:1000] for reason in result.reasons[:30]],
            "second_read": whole["second_read"],
            "spent": whole["spent"],
        }
    )

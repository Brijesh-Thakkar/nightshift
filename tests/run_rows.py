"""Rows for the tests of runs. Every value is made up."""

import json
from uuid import uuid4

import psycopg
from local_postgres import LocalPostgres

INCIDENT = "inc_0001"
ALERT = {
    "schema_version": "1.0",
    "incident_id": INCIDENT,
    "objective": "checkout_success",
    "service": "gateway",
    "fired_at": "2026-12-21T10:07:00Z",
    "observed": 91.5,
    "target": 99.0,
    "summary": "Checkout success is below its objective.",
}
# The marker makes a leaked answer easy to find in any text.
MARKER = "secret-label-marker"
ANSWER = {
    "kind": "single",
    "faults": [
        {
            "component_id": "inventory",
            "fault_type": "config",
            "description": f"A made-up answer, {MARKER}",
            "onset": "2026-12-21T10:05:00Z",
        }
    ],
    "paths": [["inventory", "checkout", "gateway"]],
    "accepted_actions": [],
}


def connect(
    postgres: LocalPostgres, role: str, database: str
) -> psycopg.Connection[tuple[object, ...]]:
    return psycopg.connect(
        postgres.url(f"nightshift_{role}", database), autocommit=True
    )


def add_incident(
    postgres: LocalPostgres,
    database: str,
    incident_id: str = INCIDENT,
    *,
    position: int = 1,
    manifest_sha256: str = "ab" * 32,
) -> None:
    with connect(postgres, "migrator", database) as connection:
        connection.execute(
            "INSERT INTO incidents VALUES (%s, %s, 'easy', %s, %s) "
            "ON CONFLICT (id) DO UPDATE SET alert = excluded.alert, "
            "manifest_sha256 = excluded.manifest_sha256",
            (
                incident_id,
                position,
                json.dumps({**ALERT, "incident_id": incident_id}),
                manifest_sha256,
            ),
        )
        connection.execute(
            "INSERT INTO incident_answers VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (incident_id, json.dumps(ANSWER)),
        )


def add_run(postgres: LocalPostgres, database: str) -> str:
    run_id = f"run_{uuid4().hex}"
    with connect(postgres, "api", database) as connection:
        connection.execute(
            "INSERT INTO runs (id, incident_id) VALUES (%s, %s)", (run_id, INCIDENT)
        )
    return run_id


def set_switch(postgres: LocalPostgres, database: str, *, on: bool) -> None:
    with connect(postgres, "migrator", database) as connection:
        connection.execute(
            "INSERT INTO settings (key, value) VALUES ('llm_enabled', %s) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (json.dumps(on),),
        )


def clear_runs(postgres: LocalPostgres, database: str) -> None:
    with connect(postgres, "migrator", database) as connection:
        connection.execute("DELETE FROM runs")
        connection.execute("DELETE FROM turnstile_tokens")
        connection.execute("DELETE FROM visitor_salts")

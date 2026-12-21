# 0003: API and database foundation

**Status:** accepted, 22 December 2026

## Context

The control plane needs an API and a Postgres database before sign-in, runs or the agent can be built. SEC-04 asks for a declared policy on every route. SEC-11 and SEC-16 ask for strict schemas and safe errors. SEC-18 asks for separate database roles, and SEC-19 for verified TLS. OPS-02 asks for structured logs.

This record covers the base for those requirements. All of them are only partly met.

## Decision

- **Declared policies:** every route names exactly one policy. The app checks all routes when it is built and again at startup, and refuses to run if one has no policy or can't be read. Only `platform` and `public` let a request through. The others always answer 403 until their checks exist.
- **Separate roles:** `nightshift_migrator` owns the schema. `nightshift_api` can only read. `nightshift_worker` and `nightshift_eval` can connect and nothing more. `apps/api/db/roles.sql` holds no passwords.
- **Migrations:** Alembic runs hand-written SQL as the migrator. It takes its URL only from `NIGHTSHIFT_MIGRATION_DATABASE_URL`, and the API never gets that URL.
- **Connections:** production settings require `sslmode=verify-full` and `sslrootcert=system`. Prepared statements are off and the 2-second query limit is set per transaction, so both are safe behind a transaction pooler.
- **Errors and logs:** every error has the same three fields: code, message and request ID. Logs are JSON with a fixed list of fields. They leave out exception messages, query strings, headers and requested paths.
- **Real Postgres in tests:** tests and `make dev-api` start a throwaway Postgres 18 from the `pixeltable-pgserver` package, on a Unix socket with no network port. It is a development dependency and must never be used in production.
- **OpenAPI:** `apps/api/openapi.json` is generated and committed, and a test fails when it is stale. The running API serves no schema or docs page.

## Alternatives rejected

- **SQLite or a mocked database in tests:** faster, but neither has Postgres roles and grants, which are the main thing to prove here.
- **Postgres in Docker:** closer to production, but tests would need access to the Docker socket, which gives control of the whole machine.
- **A policy on the router instead of each route:** less typing, but a new route would get a policy without anyone choosing it.
- **One database role:** simpler, but a flaw in the API could then change the schema.
- **Generated migrations:** convenient, but grants and revokes must be written by hand anyway.
- **FastAPI's built-in telemetry:** ready to use, but it records exception messages and stack traces. It is switched off.

## Known limits

- There is no sign-in, edge signature, rate limit or audit log yet.
- The TLS rule is tested on the URL only. No test connects to a server over TLS.
- `apps/api/src/nightshift_api/policy.py` uses private FastAPI names to find every route. A FastAPI update can break it. The tests are there to catch that.
- FastAPI reads the request body before it checks the policy. This matters once a route accepts a body, which also needs a size limit.
- A library that builds a secret into the first line of a log message can still leak it.
- Local Postgres accepts any role without a password. The folder's permissions are what protect it.
- If Python is killed with SIGKILL, the local Postgres keeps running and its folder stays in `.cache/pg`.
- The bundled Postgres is version 18.6. Production may run another version, and a pooler has not been tested.

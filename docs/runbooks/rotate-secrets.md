# Rotate secrets

SEC-09 asks for this runbook and for a rehearsal. **It has not been rehearsed yet.** Do that soon after going live.

Rotate when a value may have leaked, when somebody loses access, or for a rehearsal. If a value has leaked, start now. Don't wait for a quiet moment.

Run the commands in Cloud Shell, in the repository. If it is a new session, do step 2 and the `tofu init` of [go-live.md](go-live.md) again. If `infra/terraform.tfvars` is gone, create it with the current values.

## What there is

| Secret | Kept in | Who can read it |
|---|---|---|
| `api-database-url` | Secret Manager | `api-runtime` |
| `edge-hmac-key` | Secret Manager, and `EDGE_HMAC_KEY` in the Worker | `api-runtime`, and the Worker |
| `worker-database-url` | Secret Manager | `worker-runtime` |
| `llm-api-key` | Secret Manager | `worker-runtime` |
| `TURNSTILE_SECRET_KEY` | Cloudflare only | The Worker |
| The Neon owner's password | Neon only | You |

Nothing else is stored. The migrator gets a new password for each migration, and GitHub signs in with a token that lasts minutes.

## Use a new version

A new secret version does nothing until a revision uses it. OpenTofu creates that revision, but leaves the traffic where it is. The rotations below need these commands. For a secret of the worker, write `worker` in place of `api`:

```sh
.tools/bin/tofu -chdir=infra apply
revision=$(gcloud run services describe api --region=us-east1 \
  --format='value(status.latestReadyRevisionName)')
echo "$revision"
gcloud run services update-traffic api --region=us-east1 --to-revisions="$revision=100"
```

The plan must show one change to the service, and no deletion or replacement. The revision must be a new one. If it isn't, the new revision didn't start, so read its logs before moving traffic.

## The database passwords of the API and the worker

Both change together. The old ones stop working as soon as the new ones are set. Neither service can open new connections until you finish, so expect a few minutes without a database. A running investigation fails.

1. Run `make prod-db`. It prints two new versions.
2. Set `database_url_version` and `worker_database_url_version` to them in `infra/terraform.tfvars`.
3. Do the steps in "Use a new version" for both services. Don't run the deploy workflow instead. Its schema check can't pass while the API has no database.
4. Open the site. It must show a working database.
5. Destroy the old version:

```sh
gcloud secrets versions destroy OLD_VERSION --secret=api-database-url
gcloud secrets versions destroy OLD_VERSION --secret=worker-database-url
```

## The signing key

There is no interruption, because the API accepts two keys for a while.

1. Run `make prod-edge-key`. It prints the new version.
2. In `infra/terraform.tfvars`, set `edge_hmac_previous_key_version` to the old version and `edge_hmac_key_version` to the new one.
3. Do the steps in "Use a new version". The site must still work.
4. Copy the new value from Secret Manager into the Worker's secret `EDGE_HMAC_KEY` in Cloudflare, and deploy that change. The site must still work.
5. Wait at least 60 seconds. Then remove the line `edge_hmac_previous_key_version`, and do the steps in "Use a new version" again.
6. Destroy the old version:

```sh
gcloud secrets versions destroy OLD_VERSION --secret=edge-hmac-key
```

If the key has leaked, don't pause between these steps. Whoever has it can sign requests until step 5 is done.

## The key of the LLM provider

1. If it has leaked, run `make prod-llm-off` first.
2. Create a new key in AI Studio, in the same project, and delete the old one there.
3. Run `make prod-llm-key`, and set `llm_api_key_version` to the version that it prints.
4. Do the steps in "Use a new version" for `worker`. Then run `make prod-llm-on`.
5. Destroy the old version of `llm-api-key`.

## The Turnstile secret

In Cloudflare, open the widget and choose **Rotate secret key**. The old one works for two more hours. Put the new one into the Worker's secret `TURNSTILE_SECRET_KEY`, and deploy that change.

## The Neon owner's password

Reset it in Neon. Nothing here stores it, so nothing else changes. The next `make prod-migrate` asks for the new connection string.

## Afterwards

- Destroying a version can't be undone. Older revisions that use it can't start any more, so you can't roll back to them.
- Write down the date, the reason and what went wrong.

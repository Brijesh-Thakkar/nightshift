# Rotate secrets

SEC-09 asks for this runbook and for a rehearsal. **It has not been rehearsed yet.** Do that soon after going live.

Rotate when a value may have leaked, when somebody loses access, or for a rehearsal. If a value has leaked, start now. Don't wait for a quiet moment.

Run the commands in Cloud Shell, in the repository. If it is a new session, do step 2 and the `tofu init` of [go-live.md](go-live.md) again. If `infra/terraform.tfvars` is gone, create it with the current values.

## What there is

| Secret | Kept in | Who can read it |
|---|---|---|
| `api-database-url` | Secret Manager | `api-runtime` |
| `edge-hmac-key` | Secret Manager, and `EDGE_HMAC_KEY` in the Worker | `api-runtime`, and the Worker |
| The Neon owner's password | Neon only | You |

Nothing else is stored. The migrator gets a new password for each migration, and GitHub signs in with a token that lasts minutes.

## Use a new version

A new secret version does nothing until a revision uses it. OpenTofu creates that revision, but leaves the traffic where it is. Both rotations below need these commands:

```sh
.tools/bin/tofu -chdir=infra apply
revision=$(gcloud run services describe api --region=us-east1 \
  --format='value(status.latestReadyRevisionName)')
echo "$revision"
gcloud run services update-traffic api --region=us-east1 --to-revisions="$revision=100"
```

The plan must show one change to the service, and no deletion or replacement. The revision must be a new one. If it isn't, the new revision didn't start, so read its logs before moving traffic.

## The API's database password

The old password stops working as soon as the new one is set. The API can't open new connections until you finish, so expect a few minutes without a database.

1. Run `make prod-db`. It prints the new version.
2. Set `database_url_version` to it in `infra/terraform.tfvars`.
3. Do the steps in "Use a new version". Don't run the deploy workflow instead. Its schema check can't pass while the API has no database.
4. Open the site. It must show a working database.
5. Destroy the old version:

```sh
gcloud secrets versions destroy OLD_VERSION --secret=api-database-url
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

## The Neon owner's password

Reset it in Neon. Nothing here stores it, so nothing else changes. The next `make prod-migrate` asks for the new connection string.

## Afterwards

- Destroying a version can't be undone. Older revisions that use it can't start any more, so you can't roll back to them.
- Write down the date, the reason and what went wrong.

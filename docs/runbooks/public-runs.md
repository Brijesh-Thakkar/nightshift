# Run the public demo

This adds live runs to a site that is already online ([go-live.md](go-live.md)). Nothing here has been done on real accounts yet. If a step shows something else than described, stop and find out why.

Everything stays in free allowances. **Only Google Cloud asks for a card.**

## Switch off all calls to a model

In Cloud Shell, in the repository:

```sh
make prod-llm-off
```

Paste the connection string of Neon's owner when it asks. From the moment it prints `Live runs are off`, no new run can start, and a running one makes no further call after 10 seconds. The site stays online and offers recorded runs. `make prod-llm-on` allows live runs again.

Keep that connection string in your password manager, or you can't be quick. If Neon or Cloud Shell is down, delete the key in AI Studio instead. That works at once too.

## Before you merge this part

Merging starts a build at Cloudflare and a deploy at Google. Without these steps both stop, and the old version stays online.

### 1. Turnstile

1. In Cloudflare, open **Turnstile** and add a widget for the site's host name, in **Managed** mode.
2. Add its secret key to the Worker `nightshift`, under **Settings → Variables and Secrets**, as `TURNSTILE_SECRET_KEY` with the type **Secret**.
3. Keep the site key. It is public, and the page needs it later.

### 2. The database

In Cloud Shell, get this branch's code, then run `make prod-db`. It migrates the database, and gives the API and the worker new passwords. It needs the secret `worker-database-url`, so first run:

```sh
.tools/bin/tofu -chdir=infra apply
```

The plan must show additions, and one change to the service `api`: two new settings. It must not delete or replace anything. After `make prod-db`, set `database_url_version` in `infra/terraform.tfvars`, and follow "Use a new version" in [rotate-secrets.md](rotate-secrets.md) for the API. Until then the site has no database.

## After the merge

### 3. The key for Gemini

1. In [AI Studio](https://aistudio.google.com), create a key in a **new project without billing**. With billing, Google charges for each call.
2. On its page about limits, look up requests per minute, input tokens per minute and requests per day for `gemini-3.5-flash-lite`. If one is lower than 10, 200,000 or 450, set `llm_requests_per_minute`, `llm_tokens_per_minute` or `llm_requests_per_day` in `infra/terraform.tfvars` a little below it.
3. Run `make prod-llm-key` and paste the key.

### 4. The worker

Add these to `infra/terraform.tfvars`, with the numbers that the commands printed:

```hcl
worker_enabled              = true
worker_database_url_version = 1
llm_api_key_version         = 1
```

```sh
.tools/bin/tofu -chdir=infra apply
```

Add the GitHub repository variable `WORKER_ENABLED` with the value `true`. Run the **deploy** workflow and approve it.

You should see: `run deploy worker` before `run deploy api`, then `Done.` with two revisions. Now compare the address that Google shows for the worker with `NIGHTSHIFT_API_WORKER_URL` in the settings of `api`. If they differ, both must still work, because Google keeps two addresses for each service.

### 5. The incidents

There are none yet. When the lab has recorded some:

1. Choose up to 12 **development** incidents, and list them in `apps/api/db/showcase.json` with a difficulty of `easy`, `medium` or `hard`:

```json
{ "incidents": [{ "id": "inc_0001", "difficulty": "easy" }] }
```

2. Run `make release-files RELEASE=bundles-1`. It copies the files to `dist/bundles-1` and pins their hashes. It uploads nothing.
3. Look through the folder. Everybody will be able to download it. It must hold no label.
4. On GitHub, make a release with the new tag `bundles-1` and add every file of the folder. The repository must be public. Never change a release afterwards: use the next number.
5. Commit `showcase.json` and `bundles.json` in a pull request, merge it, and let it deploy.
6. Run `make prod-incidents` in Cloud Shell. It needs the folder `bundles/` with the labels, which git ignores, so upload it to Cloud Shell first and delete it there afterwards.

### 6. Switch on

```sh
make prod-llm-on
```

Start one run on the site and watch it to the end. Then check these, because no test can:

- The worker's log has `task refused` only for calls that you made yourself.
- The run's trace is in the logs of both services, under one trace ID.
- AI Studio shows no 429 errors.
- `https://worker-PROJECT_NUMBER.us-east1.run.app/health` can't be reached from your computer.
- `make prod-llm-off` ends a second run within 10 seconds.

## Save a run for the home page

```sh
make export-run SITE=https://SITE_URL RUN_ID=run_...
```

It reads the public site, writes `apps/web/public/recorded/`, and marks every file as recorded. Read the run before you commit it.

## If you ever pay for a model

Set `llm_free_tier = false` in OpenTofu and `LLM_FREE_TIER` to `"no"` in `apps/edge/wrangler.jsonc`, raise the three limits, and check the daily budget in `packages/runs/src/nightshift_runs/limits.py`. Only then may visitors from the EEA, Switzerland and the United Kingdom start live runs.

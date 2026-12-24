# Go live for the first time

This puts the page, the API and the database online. A person does it by hand, once. After that, `deploy.yml` deploys the API and Cloudflare deploys the page. [public-runs.md](public-runs.md) then adds live runs.

None of this has been run against a real account yet. If a step shows something else than described here, stop and find out why before going on.

**Never** paste a connection string or key into a chat, an issue, a file or a command line.

Replace these placeholders:

| Placeholder | Where to find it |
|---|---|
| `PROJECT_ID` | You choose it in step 1 |
| `PROJECT_NUMBER` | Step 2 prints it |
| `OWNER/REPO` | The GitHub repository |
| `REPOSITORY_ID` | Step 2 prints it |
| `SERVICE_URL` | Step 6 prints it. It ends in `.run.app` |
| `SITE_URL` | Step 9 shows it. It ends in `.workers.dev` |

## 1. Google Cloud project

1. In the Google Cloud console, create a project and link a billing account.
2. In **Billing → Budgets & alerts**, add a $1 budget alert for the project. It only sends emails. The spend cap comes at the end of step 3.
3. Open **Cloud Shell**.

You should see: the project name at the top of the console, and a terminal.

## 2. The code in Cloud Shell

The GitHub repository must be public before this step. Cloud Shell clones it without signing in to GitHub.

```sh
git clone https://github.com/OWNER/REPO.git nightshift && cd nightshift
make bootstrap && make setup
gcloud config set project PROJECT_ID
gcloud projects describe PROJECT_ID --format='value(projectNumber)'
curl -s https://api.github.com/repos/OWNER/REPO | grep -m1 '"id"'
```

You should see: the two make commands finish without an error, then the project number, then the repository ID. The installed tools take about 1.3 GB.

### If Cloud Shell restarts

Cloud Shell stops after an hour without use. Your files stay, but the project may not be set any more, and shell variables are gone. Before you go on with any later step, run:

```sh
cd ~/nightshift
gcloud config set project PROJECT_ID
gcloud config get-value project
```

If you keep values such as `PROJECT_ID` in shell variables, set those again too.

You should see: `PROJECT_ID` as the last line.

## 3. Infrastructure, without the service

```sh
infra/bootstrap.sh PROJECT_ID
.tools/bin/tofu -chdir=infra init -backend-config=bucket=PROJECT_ID-tofu-state
```

Create `infra/terraform.tfvars`. Git ignores it, and it holds no secret:

```hcl
project_id           = "PROJECT_ID"
project_number       = PROJECT_NUMBER
github_repository_id = REPOSITORY_ID
```

```sh
.tools/bin/tofu -chdir=infra apply
```

Read the plan, then type `yes`. If it fails because an API was only just enabled, wait a minute and run it again.

You should see: only additions in the plan, then four outputs. `service_url` is empty for now. Keep `sign_in_provider` for step 8.

Cloud Run is enabled now, so set its spend cap before the service exists. In **Billing → Budgets & alerts**, create a budget with **Spend cap enforcement** for this project and the service Cloud Run, with a target of $5 a month. PRD section 13.3 explains its limits.

You should see: the $1 alert and the $5 spend cap in the list of budgets.

## 4. Database

1. In Neon, create a project with Postgres 18 in **AWS us-east-1**.
2. Choose **Connect**, turn **Connection pooling** off, and copy the connection string of the owner.
3. In Cloud Shell, run this and paste the string when it asks. Nothing appears while you paste.

```sh
make prod-db
```

Check that the host is the one in Neon and has no `-pooler` in it, then type `yes`.

You should see: that the roles are ready, that the database is migrated and `nightshift_migrator` can't sign in, and `Set database_url_version = 1`. It also prints `Set worker_database_url_version = 1`. Keep that number for [public-runs.md](public-runs.md).

## 5. Signing key

```sh
make prod-edge-key
```

You should see: `Set edge_hmac_key_version = 1`.

## 6. The service

Add the two numbers to `infra/terraform.tfvars`:

```hcl
service_enabled       = true
database_url_version  = 1
edge_hmac_key_version = 1
```

```sh
.tools/bin/tofu -chdir=infra apply
```

You should see: three additions and no change or deletion, then a `service_url`. It serves Google's example page until step 8.

## 7. The API's address

This is already done. Google documents a [fixed address](https://docs.cloud.google.com/run/docs/triggering/https-request) for each service, so `API_ORIGIN` in `apps/edge/wrangler.jsonc` was set before the service existed. Only check it:

```sh
grep API_ORIGIN apps/edge/wrangler.jsonc
curl -sI https://api-PROJECT_NUMBER.us-east1.run.app | head -n1
```

You should see: the same address in the file as in the second command, then `HTTP/2 200` from Google's example page. `SERVICE_URL` may look different, because a service can have two addresses. If the address in the file doesn't answer, stop and correct it through a pull request.

## 8. GitHub, and the first deploy

1. In **Settings → Environments**, create `production`. Add yourself as a **required reviewer**, turn off **Allow administrators to bypass**, and under **Deployment branches and tags** allow only the branch `main`. Leave **Prevent self-review** off if you are the only reviewer.
2. Nothing to do in the rules for `main`: `image` is already a required check.
3. In **Settings → Secrets and variables → Actions → Variables**, add these **repository** variables. Variables of the environment don't work here, because `DEPLOY_ENABLED` is read before the approval.

| Variable | Value |
|---|---|
| `GCP_PROJECT_ID` | `PROJECT_ID` |
| `GCP_SIGN_IN_PROVIDER` | The output `sign_in_provider` |
| `DEPLOY_ENABLED` | `true` |

4. In **Actions → deploy**, choose **Run workflow** on `main`, then approve it.

You should see: the job wait for your approval, then a warning that `PUBLIC_URL` isn't set, then `Done.` with the new revision. Check it:

```sh
curl SERVICE_URL/health          # {"status":"ok"}
curl SERVICE_URL/api/v1/status   # refused, because the edge didn't sign it
```

If `gcloud run deploy` is refused for a missing permission, stop. Don't give the deployer a role for the whole project. The narrow role is a choice in ADR 0005 that is still untested.

## 9. Cloudflare

The Worker already exists and is called `nightshift`. Don't rename it: `name` in `apps/edge/wrangler.jsonc` must be the same. Add its secret before you connect it to GitHub, so that the secret is there for the first build.

1. In **Workers & Pages**, open the Worker `nightshift`.
2. In Google's **Secret Manager**, open `edge-hmac-key`, version 1, and copy the value.
3. In the Worker's **Settings → Variables and Secrets**, add `EDGE_HMAC_KEY` with the type **Secret**, and paste it. Then copy something else, to clear the clipboard.
   Add `TURNSTILE_SECRET_KEY` in the same way. Step 1 of [public-runs.md](public-runs.md) says where it comes from. A build fails without it.
4. In **Settings → Builds**, connect the GitHub repository:

| Setting | Value |
|---|---|
| Production branch | `main` |
| Builds for other branches (previews) | Off |
| Root directory | Leave it as the repository root |
| Build command | `npm run build:cloudflare` |
| Deploy command | `npx wrangler deploy --config apps/edge/wrangler.jsonc` |

5. Start a build.

You should see: Node 24.19.0 and npm 11.17.0 in the build log, then a deployed version. The page at `SITE_URL` shows the commit from step 8 and a working database.

If the page says that the API can't be reached, open the Worker's logs and read `reason`:

| Reason | Meaning |
|---|---|
| `bad_settings` | `API_ORIGIN`, `TURNSTILE_ORIGIN` or a secret is missing or malformed |
| `signature_refused` | The two keys differ |
| `not_json` | The service still serves Google's example page |

## 10. Turn on the public checks

Add the repository variable `PUBLIC_URL` with the value `SITE_URL`, without a slash at the end. Run the **deploy** workflow again and approve it.

You should see: no warning, then `Checking the public site`, then `Done.`

## Afterwards

- A new migration needs `make prod-migrate` **before** its deploy. The deploy stops and says so.
- To change a key or password, see [rotate-secrets.md](rotate-secrets.md).
- To undo a deploy, see [rollback.md](rollback.md).
- To stop all API deploys, set `DEPLOY_ENABLED` to `false`.

# Roll back

## Live runs only

If the problem is a run, its cost or what the agent says, run `make prod-llm-off`. That takes seconds and leaves the rest of the site working. See [public-runs.md](public-runs.md).

## The API and the worker

They are deployed together, and the workflow undoes both together. The commands below are for `api`. For the worker, write `worker` in their place.

The deploy workflow rolls back by itself if a check fails after traffic has moved. The job then fails, and its log says `Returning to the previous revision`. If it says `ROLLBACK FAILED`, run the command it prints.

To roll back by hand, in Cloud Shell:

1. Stop new deploys: set the GitHub variable `DEPLOY_ENABLED` to `false`.
2. Find the revision that worked:

```sh
gcloud run revisions list --service=api --region=us-east1 --limit=10
```

3. Give it all the traffic:

```sh
gcloud run services update-traffic api --region=us-east1 --to-revisions=REVISION=100
```

4. Open the site. It must show the older commit and a working database.
5. Revert the bad commit through a pull request. Otherwise the next deploy brings it back.
6. Set `DEPLOY_ENABLED` to `true`, and deploy.

An older revision may fail to start for two reasons:

- **Its image is gone.** The registry keeps the two newest images of each service. Revert the commit and deploy that instead.
- **Its secret version was destroyed.** Go forward instead, with the current secrets.

If GitHub loses the runner in the middle of a deploy, nothing rolls back. `gcloud run services describe api --region=us-east1` shows which revision has the traffic.

## The page

Cloudflare deploys the page and the Worker, separately from the API. In the Worker's **Deployments**, choose the last version that worked and roll back to it. Then revert the commit, or the next build brings it back.

An older version of the Worker may bring back the signing key it was deployed with. If the key has changed since then, check that the site works, and set `EDGE_HMAC_KEY` again if it doesn't.

## The database

Don't roll back a migration. Every migration must work with the version before it (PRD section 13.6), so the older API runs on the newer schema. If data is damaged, stop and use Neon's restore to a point in time. That loses everything written after that point.

## A deploy refuses to start

| Message | What to do |
|---|---|
| The live schema revision differs | Run `make prod-migrate`, then run the job again |
| The live schema revision can't be read | The site is broken. Repair it first with the steps above |

If a rollback can't repair the site and only a new version can, delete the variable `PUBLIC_URL` for one deploy. This also turns off the check of the public site **and the rollback that depends on it**, so first make sure that the database is migrated, and check the site yourself. Then set the variable again.

After you roll back past a migration, the schema is newer than the reverted code. The deploy then refuses until the code has that migration again, so revert the code and keep the migration file.

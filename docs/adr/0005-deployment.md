# 0005: Deployment

**Status:** accepted, 22 December 2026

## Context

Phase 0 ends with a public page that shows a working API and database, and with a deploy that uses no stored cloud key. SEC-07, SEC-08, SEC-18, SEC-19, SEC-21 and SEC-26 say how. PRD sections 13.1 to 13.3 and 13.6 give the hosts, the limits and the order.

This record covers code that is written and tested with fake programs. **Nothing has been deployed yet.** The steps are in [go-live.md](../runbooks/go-live.md).

## Decision

- **Sign-in without a key:** GitHub's short-lived token is exchanged for a Google one. Google checks four things together: the repository's numeric ID, the branch `main`, the environment `production` and the file `deploy.yml`. Names can be taken over after a rename, so the repository's name isn't used.
- **Two accounts:** `api-runtime` can read the two secrets and nothing else. `deployer` can push images and change the `api` service, but can't read a secret. It could still deploy an image that reads them, which is why every deploy needs an approval.
- **Secrets never touch OpenTofu:** it creates the empty containers. A script sends each value to Secret Manager through stdin. The code refers to a version by number, never to `latest`, so a new value is used only when somebody chooses it.
- **OpenTofu owns the service, the workflow owns the image and the traffic.** Otherwise each would undo the other's work.
- **No traffic until it works:** a new version starts without traffic. It must be healthy and refuse an unsigned request before it gets any. Then the public site must show the new commit and a working database, or the old version gets the traffic back.
- **By digest:** what was scanned is what runs, even if somebody moves a tag.
- **The logic is in a script,** not in the workflow file, so every failure and the rollback are tested.
- **No third-party action for the deploy:** the runner already has `gcloud`, and an action would hold the sign-in.
- **`/health` on Cloud Run:** Google reserves some paths that end in `z` and advises against all of them. `/healthz` stays for local use and the image check.

## Migrations need a person

PRD section 13.6 lists "migrate" as a step of the deploy. This differs on purpose. A workflow that migrates needs a credential that can change every table, and that credential would have to be stored where the workflow can read it.

Instead, a person runs `make prod-migrate` with the Neon owner's connection string. The script gives the migrator a random password, migrates, and takes the password and the sign-in away again, also after a failure. The deploy compares the live schema with the newest migration and stops if they differ.

The cost is one manual step for each migration. Every migration must work with the version of the API that is still running.

## Cloudflare deploys outside the approval

Cloudflare builds the page and the Worker from `main` by itself. The GitHub approval doesn't cover that, so **a merge to `main` is the approval for the page.** The rules for `main` are what protects it.

The alternative is a deploy from GitHub Actions, which needs a long-lived Cloudflare token stored in GitHub. Non-negotiable 5 forbids that for cloud keys, and Cloudflare has no sign-in with GitHub's token that we could confirm. The Worker can't reach the database, but it holds the signing key.

The page and the API therefore change at different times. The page checks each answer strictly, so for a few minutes after a change to the API's format it can say that the API can't be reached.

## Alternatives rejected

- **A service account key in GitHub:** simple, but it never expires. SEC-08 forbids it.
- **Google's action for the sign-in:** well made, but another program that handles the token.
- **OpenTofu in CI:** its account would need to change permissions, which is close to owning the project. A person runs it in Cloud Shell.
- **Migrating when the API starts:** the API would need the migrator's rights all the time.
- **Reusing the image that CI built:** faster, but it would need shared storage that pull requests can write to. The deploy builds, checks and scans the image again instead.

## Known limits

- **The image has not been built yet.** The development sandbox has no Docker, so CI builds and checks it for the first time when this branch is pushed.
- **SEC-28 is open:** there is no SBOM, signature or provenance yet. That comes after the first deploy.
- `deployer` has `run.developer` on one service only. Google's documents don't say clearly that this is enough for `gcloud run deploy`. If it isn't, add one narrow permission, not a role for the project.
- The API accepts calls from anywhere and refuses the unsigned ones. They can still wake it and use up free quota. One instance at most limits the cost.
- If the site is broken, the schema can't be read and the deploy stops. Roll back first. The runbook has the exception.
- A runner that is lost in the middle of a deploy can't roll back.
- If the network or the machine fails while a migration runs, the migrator may stay able to sign in. Its password was only in memory, so nobody has it. The script says what to run, and the next run also closes it.
- Neon's owner has to be a member of the migrator role to create its database, so the owner can read all tables. It could give itself that right anyway.
- Changing the API's database password interrupts the database for a few minutes.
- `PUBLIC` can still connect to Neon's own default database, which holds nothing of ours.

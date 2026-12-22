# 0004: Edge Worker and signed requests

**Status:** accepted, 22 December 2026

## Context

SEC-05 asks that the API accept only requests signed by the edge. SEC-13 to SEC-17 ask for strict browser headers, validated data and limited outbound calls. SEC-27 asks for pinned dependencies with a waiting period. UI-03 asks for an accessible page.

This record covers a site that runs locally. Nothing is deployed, and all of these requirements are only partly met.

## Decision

- **One origin:** a Cloudflare Worker serves the built page and forwards API calls. The browser talks to one site only, so there are no CORS rules.
- **Short allowlist:** the Worker forwards only `GET /api/v1/status`, exactly as written. Every other API path gets a 404 without reaching the API.
- **Nothing is copied:** the Worker adds only the two signature headers to its request, and none of the visitor's headers. It builds a new response instead of passing the API's headers on.
- **Signature:** HMAC-SHA256 over the time, method, raw target and body hash. The format is in [edge-signature.md](../edge-signature.md). Python and TypeScript are tested against the same examples.
- **Checked before anything else:** the API verifies the signature before routing, so an unsigned request can't learn which paths exist. Only `/healthz` is exempt.
- **Two keys on the API:** the current one and an optional previous one, so the key can be changed without downtime.
- **Strict page headers:** the CSP starts from `default-src 'none'` and allows only files from the site itself. A test fails if the build adds an inline script or style.
- **Types and runtime checks:** the page's types come from `apps/api/openapi.json`, and it also checks each real response before showing it.
- **Node from the Python lock file:** Node comes from the `nodejs-wheel-binaries` package, so `make setup` installs it with a checked hash. npm runs no install scripts and refuses versions less than 7 days old.
- **Local key:** `make dev` makes a random key for each run and passes it to the Worker in its environment. It is never written to a file.

## Replayed requests

A captured `GET` can be sent again until its timestamp is 60 seconds old. The API doesn't remember signatures it has seen.

This is acceptable for reads because:

- a replay changes nothing, and returns only what the same request would return anyway;
- the method, target and body are signed, so a captured request can't be turned into another one;
- capturing one requires reading traffic between the Worker and the API, which must use HTTPS once deployed.

It is not acceptable for a route that changes something. Such a route needs a single-use value, such as an idempotency key, before it is added.

## Alternatives rejected

- **A shared secret in a header:** simpler, but anyone who sees one request could then make any request.
- **Remembering every signature for 60 seconds:** stops replays, but needs shared storage on every request to protect reads that need no protection.
- **Mutual TLS or Cloudflare Tunnel:** strong, but both need an account or a certificate, and this step has neither.
- **The browser calls the API directly:** one part fewer, but the API would be open to everyone and need CORS.
- **Signing the decoded path:** `/a%2Fb` and `/a/b` would then share a signature.
- **Node from nodejs.org or a global install:** needs another download host, or changes the machine outside this repository.

## Known limits

- The Worker has only run locally, never on Cloudflare.
- There is no Turnstile, rate limit or sign-in yet.
- The list of allowed outbound calls exists only in the Worker's code. No network rule enforces it.
- The 60-second window needs both clocks to be roughly right.
- If the keys don't match, visitors see a 502 and the page says the API can't be reached. The logs give the reason.
- Six packages inside `package-lock.json` are bundled in another package and have no hash of their own. The outer package's hash covers them.
- HSTS has no effect over plain HTTP, so it does nothing locally.

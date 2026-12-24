# apps/edge

- **Purpose:** Cloudflare Worker that serves the site, checks Turnstile, and signs API requests.
- **May depend on:** the built output of `apps/web` and the HTTP interface of `apps/api`.
- **Must never contain or import:** secrets in source, the LLM key, or approval decisions.

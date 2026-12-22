# infra

- **Purpose:** OpenTofu definitions for Google Cloud. Cloudflare builds the Worker itself, with the settings in `docs/runbooks/go-live.md`.
- **May depend on:** official providers pinned in the lock file, and state kept in a private, versioned bucket.
- **Must never contain:** state or plan files, secrets, or long-lived cloud keys.

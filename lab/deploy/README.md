# lab/deploy

- **Purpose:** Kubernetes manifests for the temporary lab cluster.
- **May depend on:** images built from `lab/services`, and separate low-privilege accounts for agent and executor.
- **Must never contain:** secrets, images not pinned by digest, or names that reveal an incident's cause.

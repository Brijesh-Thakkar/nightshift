# CLAUDE.md

`docs/PRD.md` is the source of truth and is read-only. Refer to its requirement IDs, such as SEC-07.

## Scope

- Work only inside this repository folder. Never read, create, edit, move or delete anything outside it, including home-directory dotfiles and global git config.
- Don't change `.claude/settings.json` or `docs/PRD.md`.
- If something is blocked by the sandbox or permissions, don't work around it. Stop and tell the user what was blocked.
- Install nothing. Don't run `git push` or `gh`, and don't add a remote.
- Unix socket filtering is off in the sandbox. Never connect to the Docker socket or any other local control socket unless a prompt explicitly allows it.

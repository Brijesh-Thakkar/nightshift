# Security policy

NightShift is an early project. Nothing is deployed, there are no releases and there are no users yet. Only the latest commit on `main` is supported.

## Report a vulnerability

Report it privately: open this repository's **Security** tab on GitHub and choose **Report a vulnerability**. Please don't open a public issue or pull request for it.

Include what is affected, the steps to reproduce it and what an attacker could gain. Don't include real secrets or anyone's personal data.

One person maintains this project, so there is no guaranteed response time and no bug bounty.

## In scope

- Code, scripts and configuration in this repository
- GitHub workflows, the dependency lock file and the pinned tools
- A secret committed to this repository
- A way around a rule in `docs/PRD.md` that the code already claims to enforce

## Out of scope

- Features that `docs/PRD.md` plans but that don't exist yet
- Vulnerabilities in third-party services or packages, unless this project uses them unsafely
- Attacks on GitHub or any other service, denial of service, and social engineering

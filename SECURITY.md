# Security policy

## Supported versions

We support the `main` branch and the most recent tagged release. Older releases
do not receive backported fixes; please upgrade to receive security updates.

| Version        | Supported |
|----------------|-----------|
| `main`         | Yes       |
| Latest release | Yes       |
| Older releases | No        |

## Reporting a vulnerability

Please report vulnerabilities through GitHub's private security advisory channel:

> https://github.com/prebid/salesagent/security/advisories/new

Do not file public issues for suspected vulnerabilities. Public PRs that fix
non-trivial security issues should also be coordinated through the advisory
channel before opening.

A useful report includes:

- A description of the issue and which component is affected (admin UI, MCP
  server, A2A server, GAM adapter, multi-tenant boundary, etc.)
- Reproduction steps or a proof-of-concept
- Impact assessment (data exposure, privilege escalation, denial of service)
- Suggested mitigations if you have them

## Triage SLA

- **Acknowledgement:** within 5 business days of submission.
- **Initial triage:** within 10 business days (severity assessment, scope
  confirmation, owner assigned).
- **Fix timeline:** case-by-case based on severity and scope. Critical issues
  affecting tenant isolation or authentication are prioritized over lower-impact
  findings.

## Scope

See the [threat model](THREAT_MODEL.md#scope) for covered components,
[exclusions](THREAT_MODEL.md#out-of-scope) and [severity guidance](THREAT_MODEL.md#severity-guidance).

## CI and hook modification policy

Files that influence what runs on contributor and maintainer machines, or what
gates the merge process, are CODEOWNERS-protected. Changes to any of the
following must be reviewed by `@chrishuie` and discussed for supply-chain
implications before merge:

- `.pre-commit-config.yaml`
- `.github/workflows/`
- `pyproject.toml`, `uv.lock`
- `Dockerfile`, `docker-compose*.yml`
- `.python-version`

External hook references and GitHub Actions are SHA-pinned. PRs that switch a
SHA to a tag, or downgrade SHA pinning to a less-strict form, will be rejected.

## Disclosure timeline

The default coordinated disclosure window is 90 days from the date of the
acknowledgement. We are willing to negotiate this case-by-case based on fix
complexity and the reporter's needs. We do not require a CVE to be assigned
before publishing a fix.

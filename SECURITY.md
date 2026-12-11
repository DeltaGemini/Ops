# Security policy

Ops manages other software on your machines, so security reports are
welcome and taken seriously.

## Known vulnerabilities in dependencies

The `Vulnerabilities` workflow checks Ops's Go, Python and npm dependencies
(OSV-Scanner and govulncheck) and its container images on every pull request
and once a week. It fails on any finding with a fixed version available.
Findings in the base images that their distribution hasn't fixed yet are
listed in the run's summary; each release picks up their fixes once
published, because the hub image applies Debian's security updates when it
is built.

## Reporting a vulnerability

Please report vulnerabilities **privately** through GitHub: open the
repository's **Security** tab and choose **Report a vulnerability**. Don't
open a public issue, pull request or discussion for a vulnerability.

Include what you can of:

- the affected component (hub, agent, executor, worker, web UI) and version;
- how to reproduce it, and what an attacker needs (network position,
  credentials, a malicious container or image, …);
- the impact as you see it.

Never include real secrets, tokens or personal data in a report. Use
dummy values.

You should get an answer within a week. Fixes are released as a new version
with a note in the release; credit is given if you want it.

## Supported versions

Ops is in early development. Only the latest release gets security fixes.

## Scope

In scope: the code in this repository and the images and binaries its
releases publish. Out of scope: third-party software Ops talks to (Docker,
OpenMediaVault, Glances, Trivy, ntfy, Tailscale), unless Ops uses it in an
unsafe way.

The design aims to limit damage if one part is compromised; see
[`PERMISSIONS.md`](PERMISSIONS.md) for what each component may do. Reports
showing that a component can do more than `PERMISSIONS.md` says are in
scope too.

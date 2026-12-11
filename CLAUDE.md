# Working rules for Ops

Ops is a self-hosted homelab dashboard, update manager and security audit.
This repository is **intended to be published**. Treat every commit as public
from day one: git history is permanent, so publishing the repo later publishes
every past commit too.

## 1. Nothing personal, ever

- No real hostnames, node names, IP addresses, MAC addresses, Tailscale names,
  usernames, email addresses or paths from anyone's machines. That includes
  code, comments, docs, tests, fixtures, screenshots and commit messages.
- Use generic roles: *primary hub*, *standby hub*, *worker*, *node*, *agent*,
  *executor*. In examples use `node-a`, `node-b`, `example.internal`,
  addresses from `192.0.2.0/24`, `198.51.100.0/24` or `203.0.113.0/24`
  (RFC 5737), and `CHANGE_ME` for secrets.
- Personal deployment details (real hosts, compose YAML, filled-in config,
  personal themes) live in a separate private deployment repository, never here.
- The `private-terms` hook blocks terms from a local list kept outside this
  repo (`.git/info/private-terms`). It is a safety net, not a licence to be
  careless. Never add that list, or any of its terms, to this repo.

## 2. No secrets, ever

- No keys, tokens, passwords, certificates, signing keys, widget API keys or
  `.env` files. Config arrives through environment variables; secrets through
  mounted files (`*_FILE` variables).
- Only `*.example` files with obvious dummy values are committed.
- gitleaks runs in pre-commit and CI. Never weaken `.gitleaks.toml` to get a
  commit through.
- If a secret is ever committed, treat it as leaked: **rotate it first**, then
  rewrite history.
- Never print secrets or device tokens in logs, errors or test output.

## 3. Licences and other people's rights

- Ops is licensed `AGPL-3.0-or-later`. Every source file starts with an SPDX
  header in its language's comment syntax, for example
  `# SPDX-License-Identifier: AGPL-3.0-or-later`.
- Write original code from public API documentation.
- Do not copy code from other projects unless its licence is compatible with
  AGPL-3.0, and credit it where it is used and in `THIRD_PARTY_NOTICES.md`.
- Every new dependency must pass `licence-policy.toml`. CI regenerates the
  SBOM and fails on unknown or incompatible licences, or on a stale
  `THIRD_PARTY_NOTICES.md`. Prefer few, well-maintained dependencies.
- Bundled fonts, icons and logos need a licence that allows redistribution;
  record source and licence in `THIRD_PARTY_NOTICES.md`. Service logos only
  identify their service.
- No franchise trademarks or copyrighted material from any film or TV series:
  no franchise names, official logos, sounds or fonts in themes or anywhere
  else. The built-in sci-fi theme is original work using open-licensed fonts.
- The theme name "Jefferies" is accepted. It is a common surname used as a
  plain word, not a trademark, logo or copied artwork; the owner reviewed it
  and decided to keep it. Don't rename it or flag it again.

## 4. Permissions are documented

`PERMISSIONS.md` lists everything each component can do: Docker API endpoints,
mounts, host commands, the executor's allowlist and audit log, hub ports and
storage, encrypted data, and every outbound destination. **Any PR that changes
what a component can access updates `PERMISSIONS.md` in the same PR.**
Ops never sends telemetry or phones home.

## 5. Architecture rules that must not be broken

- **Compose files belong to the deploy backend.** Never write, edit or
  generate compose files on disk. Redeploys go through the backend adapter
  (OpenMediaVault's RPC, or the plain Docker Compose command line).
- **Hubs never hold the Docker socket or root.** Reading and changing are separate.
- **Agents are read-only:** Docker access only through a socket proxy limited
  to GET. Agents, workers and executors open no listening ports; they connect
  out to the hub. The only listeners are the hubs' web UI and agent endpoints.
- **Executor:** only allowlisted named commands (`preview` and
  `host_report`, which are read-only, `wake`, which sends one Wake-on-LAN
  packet to a private broadcast address, then `pull_image`,
  `redeploy_stack`, `rollback`, `self_update` (only for Ops's own agent and
  hub: pull, recreate, local health check and local rollback by the
  executor itself), `start_container`, `stop_container`,
  `restart_container`, which stay refused unless the owner turns on
  container control in the executor's config, and `shutdown` and
  `reboot` of the node itself, which stay refused unless the owner turns
  on power control in the executor's config), each with a valid hub signature (Ed25519),
  nonce, timestamp and a term number at least as high as the highest seen.
  No shell passthrough, no arbitrary Docker API calls. Every command and result
  goes to a local audit log no hub can modify.
- **Only one hub sends changes at a time.** A standby never promotes itself
  and never hands back automatically; takeover is a manual, confirmed action
  that increments the term.
- **An unreachable node is a normal state**, shown as offline with greyed-out
  cached data, never as errors on every tile and never a reason for the
  dashboard to go down.
- **Light enough for a Raspberry Pi 4** for the hub and agent. First paint comes
  from cached hub data, never from live agent calls. Heavy jobs (image scanning)
  run on the worker.
- **The scanner is never bundled; its version is the owner's choice.** Trivy
  runs from a helper container the owner pins in their deploy backend.
  Pinned by digest is the recommended default; an automatic update policy
  is allowed, chosen by the owner, and always shown with a warning; Ops never
  picks one for the scanner by default. Do not use the compromised Trivy releases
  v0.69.4, or the Docker Hub images v0.69.5 and v0.69.6 (CVE-2026-33634);
  the worker and hub refuse them. Keep the scanner behind an adapter (Grype
  as an alternative).
- Firewall findings must account for the `DOCKER-USER` chain: published Docker
  ports skip the iptables INPUT chain.
- **Themes:** every colour, font, spacing value and corner shape comes from
  design tokens (CSS variables). Widgets never hard-code colours. Every theme
  keeps readable contrast for healthy, warning and critical states.

## 6. Stack and conventions

- Hubs: Python + FastAPI, SQLite (backups via the SQLite backup API, never a
  raw copy of a live database). Frontend: React, served prebuilt.
- Agent and executor: Go, single static binaries for arm64 and amd64.
- API: versioned under `/api/v1`, with the OpenAPI description FastAPI generates.
- Metric units throughout (°C, MB/GB, metres).
- CI: pin actions to full commit SHAs and tools to exact versions with
  checksums. No moving tags.
- Releases: a semver tag builds multi-arch images to GHCR and attaches executor
  binaries. Ordinary commits publish nothing.

## 7. How to work

- Read-only discovery first. Any step that changes a system gets a preview or
  dry run that a human confirms before it runs.
- Never remove or change someone's existing services on your own initiative.
  Explain the trade-off briefly and let the owner decide.
- Keep each build phase usable on its own.
- Check for known vulnerabilities in everything Ops ships: its Go, Python and
  npm dependencies and its hub, agent and worker images. The
  `Vulnerabilities` workflow does this on every pull request and weekly; it
  fails on any finding with a fix available. Treat a failure as work to do
  (update the dependency or rebuild), never as something to silence. Before
  proposing a release, make sure the latest run on `main` is green.
- Install hooks once per clone:
  `pre-commit install --hook-type pre-commit --hook-type commit-msg`

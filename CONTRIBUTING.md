# Contributing to Ops

Thanks for your interest. Ops is a small project; issues and pull requests
are welcome. For anything larger than a fix, open an issue first so we can
agree on the approach.

## Ground rules

These are checked in review, and some in CI:

- **Nothing personal.** No real hostnames, IP addresses, MAC addresses,
  usernames, email addresses or paths from anyone's machines, in code,
  tests, docs, screenshots or commit messages. Use `node-a`,
  `example.internal`, addresses from `192.0.2.0/24`, `198.51.100.0/24` or
  `203.0.113.0/24`, and `CHANGE_ME` for secrets.
- **No secrets.** No keys, tokens, passwords or certificates. Config comes
  from environment variables, secrets from mounted files (`*_FILE`).
  gitleaks runs in pre-commit and CI.
- **Licence.** Ops is `AGPL-3.0-or-later`. Every source file starts with an
  SPDX header, for example `# SPDX-License-Identifier: AGPL-3.0-or-later`.
  By contributing, you agree your contribution is licensed the same way.
  Don't copy code from projects with incompatible licences; credit anything
  you do reuse in `THIRD_PARTY_NOTICES.md`.
- **Dependencies** must pass `licence-policy.toml`. Prefer few,
  well-maintained ones.
- **Permissions.** A change to what a component can access (Docker API
  calls, mounts, host commands, ports, outbound destinations) updates
  `PERMISSIONS.md` in the same pull request.
- **Architecture.** The rules in [`CLAUDE.md`](CLAUDE.md), section 5, are
  not negotiable: hubs never hold the Docker socket, agents are read-only
  and open no ports, the executor runs only signed allowlisted commands,
  Ops never writes compose files, and an offline node is a normal state.
- **Themes and widgets** take every colour, font and spacing value from
  design tokens (CSS variables), and keep readable contrast for healthy,
  warning and critical states. No franchise names, logos or fonts.
- **Units** are metric throughout.

## Setting up

Install the hooks once per clone (needs [pre-commit](https://pre-commit.com)):

```bash
pre-commit install --hook-type pre-commit --hook-type commit-msg
```

Then, per component:

```bash
# Hub (Python)
cd hub && python -m venv .venv && .venv/bin/pip install --require-hashes -r requirements-test.txt
.venv/bin/python -m pytest
.venv/bin/pip install --require-hashes -r requirements-lint.txt && .venv/bin/ruff check .

# Web UI (TypeScript)
cd web && npm ci && npm run lint && npm run typecheck && npx vitest run && npm run build

# Agent, executor and worker (Go)
cd agent && gofmt -l . && go vet ./... && go test -race ./...
golangci-lint run ./...   # version pinned in .github/workflows/ci.yml
```

Lint settings live in `hub/pyproject.toml` (ruff), `web/.oxlintrc.json`
(oxlint) and `agent/.golangci.yml` (golangci-lint).

## Pull requests

- Keep each pull request to one change, with tests.
- Describe what changes for someone running Ops, and any change to
  permissions.
- CI must be green: lint, tests, gitleaks, licence headers, SBOM and licence
  check, image builds.

# Permissions

Everything each Ops component is allowed to do. Every pull request that
changes what a component can access must update this file in the same PR.

Status: **nothing is implemented yet.** The sections below list what will be
recorded for each component; they are filled in as each component is built.

## Agent

Runs on every node. Read-only.

- **Docker API endpoints** exposed by the socket proxy: _none yet_ (GET only, never POST)
- **Read-only mounts:** _none yet_
- **Host networking:** _not yet_
- **Host commands run:** _none yet_
- **Listening ports:** none. The agent only connects out to a hub.

## Executor

Runs on nodes that host containers, as a systemd service.

- **Runs as:** _not yet decided_
- **Command allowlist:** _none yet_
- **Deploy backend calls:** _none yet_
- **Audit log location:** _not yet decided_
- **Listening ports:** none. Commands arrive through the local agent.

## Hubs (primary and standby)

- **Listening ports:** _none yet_
- **Database location:** _not yet decided_
- **Stored encrypted:** _nothing yet_

## Scanner worker

- **Access:** _none yet_
- **Listening ports:** none. The worker only connects out to a hub.

## Outbound network access

| Component | Destination | Purpose |
|---|---|---|
| _none yet_ | | |

## What Ops never does

- No telemetry, analytics or usage reporting.
- No phoning home, no update checks to servers other than the ones listed above.
- No data leaves your network except the outbound calls listed in the table above.

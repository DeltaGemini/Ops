# Configuration examples

Ops reads its settings from environment variables, and its secrets from
files mounted into the container (or the systemd unit's credentials).
Nothing in this folder is real: every value is a dummy.

- Hostnames use `example.internal`, and addresses come from `192.0.2.0/24`
  (reserved for documentation, RFC 5737).
- Secrets are `CHANGE_ME`, or a path to a secret file.
- Copy a file, drop the `.example` suffix, and fill it in **outside this
  repository**. `.env` files and `secrets/` are ignored by git.

Variable names are provisional until each component is built. Each component
documents its final settings when it lands.

| File | Component |
|---|---|
| `hub.env.example` | Primary and standby hub |
| `agent.env.example` | Node agent |
| `worker.env.example` | Scanner worker |
| `executor.example.json` | Executor config (`/etc/ops-executor/config.json`) |
| `ops-executor.service` | Executor systemd unit |

# Companion app API

Ops's REST API lives under `/api/v1`; the hub serves its OpenAPI description
at `/api/v1/openapi.json` and browsable docs at `/api/docs`. The web UI uses the admin login. Companion apps (a phone
app, a home-screen widget, a script) use a **device token** instead.

## Device tokens

Make one in the web UI: **Actions → Companion devices → Add device**. Give it
a name and its permissions (scopes). The token, starting `opsd_`, is shown
once; the hub keeps only its hash. Revoke it there when a device is lost.

| Scope | Allows |
|---|---|
| `read` | `GET /api/v1/summary`, `GET /api/v1/events`, `GET /api/v1/actions` |
| `actions` | `POST /api/v1/actions/{id}/run` |
| `updates` | `GET /api/v1/updates`, `POST /api/v1/updates/check` |

Send it with every request:

```
Authorization: Bearer opsd_CHANGE_ME
```

## Which hub to ask

Both hubs accept the same tokens. `GET /api/v1/hub` (no token needed) and
every summary report the hub's `role`, `term` and whether it is in control
(`writable` / `in_control`). Send actions only to the hub in control; the
other answers `409`. When the hub in control can't be reached, read the
summary from the other one: it hears from every agent itself.

## Status summary

`GET /api/v1/summary` (add `?containers=true` for each container):

```json
{
  "hub": {"name": "hub-a", "role": "primary", "term": 1, "writable": true, "in_control": true, "version": "0.8.0"},
  "generated_at": 1800000000.0,
  "nodes": [
    {"name": "node-a", "display_name": "Attic", "online": true, "last_seen": 1800000000.0,
     "temp_c": 52.1, "temp_max_c": 85, "cpu_percent": 7.5, "mem_percent": 41.0,
     "containers": {"total": 24, "running": 23, "unhealthy": 0},
     "updates": 2, "alerts": 0}
  ],
  "alerts": 1,
  "updates": 2,
  "security": {"critical": 0, "high": 1, "medium": 3, "low": 9}
}
```

`name` is the node's id, used in every other call; show `display_name`, the
name the owner gave the node (the id when they gave none).

It comes from data the hub already holds, so it's cheap to poll.

## Live events

`GET /api/v1/events` is a Server-Sent Events stream. It sends a `summary`
event (the same body as `/summary`) at once and whenever something changes
(checked every 5 seconds), and a `: keep-alive` comment every 25 seconds.

## Actions

`GET /api/v1/actions` lists the named actions, each with `id`, `name`,
`kind` (`wake`, `shutdown` or `reboot`), `available` and `why_not`, and for
`shutdown` and `reboot` the `node` (for `wake`, the node it wakes, or null). `POST /api/v1/actions/{id}/run` runs one
and answers with the result (`status` `done`, `failed` or `refused`, which
node sent it, the executor's `note` such as "rebooting in 5 seconds", and the
error if any). A shutdown or reboot that can't be sent at all (the node is
offline, or this hub isn't in control) answers 409 with the reason.

## Notifications

Ops sends alerts to ntfy. A companion app subscribes to the ntfy topic
itself (for example through UnifiedPush), so notifications need no
third-party push service.

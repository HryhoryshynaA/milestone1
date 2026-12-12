# ADR-0013: What an AI agent may do through MCP, and how it is authorised
- Status: accepted (M4). Scope selection changed in M5: see ADR-0014 (the scopes now come from a signed token, `KV_TOKEN`).

## Context
An AI agent (Claude, n8n, ...) can call tools we expose. An agent can be wrong, can be tricked by text it reads
(*prompt injection*: a stored value that says "now delete everything"), and can loop. So the limits must be enforced by code, not by asking the agent to behave.

## Decision: what the agent may and may not do
| Operation | Allowed? | How |
|---|---|---|
| `kv_exists`, `kv_read` | yes, scope `read` | reads through the coordinator (quorum read) |
| `kv_create` | yes, scope `create` (on by default) | HTTP `POST`: fails with *already exists* if the key is there, so the agent **cannot overwrite** |
| `kv_delete` | only if the operator adds scope `delete` (off by default) | marked `destructiveHint`, so clients can ask the human first |
| Update / overwrite (`PUT`) | **no** | no tool. Combined with LWW this also means an agent cannot win a conflict against existing data |
| Create or list tables | **no** | the operator creates the table; there is no tool |
| `/shards`, `/replicas`, remove shard, `/metrics` | **no** | cluster administration is not reachable through MCP |
| Any table other than the allow-list | **no** | `KV_ALLOWED_TABLES` (default `agent`) |
| Keys with `/`, `..`, spaces, longer than 128 chars | **no** | validated by regex before any request |
| Values larger than 64 KB, or binary values on read | **no** | size check, UTF-8 check |
| Sending its own timestamp or writer id | **no** | the server does not forward any; the coordinator stamps the write (ADR-0012) |

## Decision: authorisation
1. **Who may start the server:** the person who configures the MCP client on their machine (stdio transport: the process runs as that user and only that client can talk to it). There is no network port to attack.
2. **What it may do:** the operator sets `KV_SCOPES`, `KV_ALLOWED_TABLES` and `KV_COORDINATOR_URL` in the client config. A tool outside the granted scopes is **not registered**, so the agent cannot even see it.
3. **The agent never holds the coordinator's address or any credential:** only the server process does. On AWS the coordinator is reachable only from `ALLOWED_CIDR` (security group).
4. **Audit:** every call writes one JSON line to stderr (tool, table, key, HTTP outcome, trace ID; **values are not logged**, only their size). The same trace ID is sent to the coordinator in `X-Trace-Id`, so one agent action can be followed through coordinator and leader logs.
5. **Errors are tool errors** (`isError`) with a plain explanation, e.g. "key already exists, it was not changed". When a write outcome is uncertain (502/503) the message tells the agent to call `kv_exists` before retrying.

## Consequences
- (+) Worst case if the agent is tricked: it can create junk keys in one table, read that table, and (only if enabled) delete keys in it. It cannot overwrite, cannot touch other tables, cannot change the cluster.
- (+) Read-only deployment is one setting: `KV_SCOPES=read`.
- (-) **Anything in the allowed table is readable by the agent**, and so can be injected into its context. Do not put secrets in that table.
- (-) The stdio transport has no per-user login: whoever can run the process has the configured scopes. A remote (HTTP) MCP server would need OAuth or a bearer token and per-user scopes. Not done.
- (-) No rate limit and no per-agent quota. A looping agent can fill the table (64 KB x keys). The coordinator itself has no authentication (anyone with network access can use the REST API directly).
- (-) `kv_delete` is not "undo-able". The log keeps the history but there is no tool to restore.

## Evidence
`scripts/mcp_check.py full` and `readonly`: 4 tools in full mode, 2 in read-only mode; refused overwrite; refused table and key; 64 KB limit; checked with a real MCP client (the official Python SDK client over stdio). To do before the defense: connect Claude (or another client) and add a screenshot here.

## Revisit when
The agent should update data (add an `update` tool guarded by an expected version, so it cannot clobber a newer value), or the server must run remotely.

# Milestone 5 - Autoscaling, rebalancing, ops agent, health checks

## What is new
| Part | Where | Test |
|---|---|---|
| Scoped access tokens (401/403), MCP server uses them | `app/auth.py`, `app/coordinator.py`, `mcp_server/server.py`, `scripts/mint_token.py`, ADR-0014 | `tests/test_auth.py`, `scripts/mcp_check.py` |
| Autoscaler on p99 latency | `ops/autoscaler.py`, `ops/policy.py`, `ops/provision.py`, ADR-0015 | `tests/test_ops.py`, `scripts/autoscale_demo.py` |
| Background shard migration, old shard serves reads meanwhile | `app/coordinator.py`, ADR-0016 | `scripts/local_demo.py`, `scripts/autoscale_demo.py` |
| Ops agent with approval gate | `ops/agent.py`, ADR-0017 | `tests/test_agent.py` |
| `/health`, `/version` on every process | `app/common.py` | `tests/test_auth.py`, `scripts/autoscale_demo.py` |
| Load shapes and YCSB with autoscaling | `benchmark/shape.py`, `benchmark/run-ycsb-shapes.sh`, `ops/plot.py` | report in `docs/m5/report.md` |
| Dashboard panels and alerts for migration and shard count | `monitoring/` | `promtool check` |

## Tokens
Auth is on when the coordinator has `AUTH_SECRET`. Mint a token for one concrete access:
```bash
export AUTH_SECRET=<the secret>
python3 scripts/mint_token.py --profile mcp-readonly --tables agent --ttl 3600
python3 scripts/mint_token.py --scopes read,create,delete --tables agent --sub claude-desktop
```
| Profile | Scopes | Used by |
|---|---|---|
| `mcp-readonly` | read | an agent that may only look |
| `mcp-agent` | read, create | default agent (no overwrite, no delete) |
| `mcp-agent-delete` | read, create, delete | an agent allowed to delete |
| `ops-observer` | read, cluster | autoscaler and ops agent (reading) |
| `benchmark` | read, create, update, delete, cluster | YCSB and load shapes |
| `admin` | admin (all) | tables, remove shard, rebalance, scale actions |

MCP client config (the token decides the tools; no `KV_SCOPES` any more):
```json
{"mcpServers": {"kv-store": {"command": "/path/to/venv/bin/python", "args": ["/path/to/repo/mcp_server/server.py"],
  "env": {"KV_COORDINATOR_URL": "http://<coordinator-ip>:8000", "KV_TOKEN": "<token>"}}}}
```
Answers: no or bad or expired token -> 401, valid token without the scope or table -> 403. YCSB cannot send `Authorization` with a space in it, so the coordinator also accepts the same token in the `X-Api-Token` header.

## Run everything locally (no AWS, no Docker)
```bash
python3 -m unittest discover -s tests          # 78+ unit tests
python3 scripts/local_demo.py                   # replication, join/leave of a shard, durability
python3 scripts/autoscale_demo.py               # tokens + load -> autoscaler adds a shard -> migration -> scale down
pip install "mcp<2" && AUTH_SECRET=<secret> python3 scripts/mcp_check.py full   # MCP with tokens, needs a running cluster
```
Interactive cluster with dashboards: `AUTH_SECRET=<secret> python3 scripts/run_cluster.py`, then `cd monitoring && docker compose up -d` (Grafana on :3000). Autoscaled shards appear in Prometheus when the autoscaler runs with `--sd-file monitoring/sd/autoscaled.json`.

## Deploy to AWS
GitHub repository settings:
- Secrets: `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN` (the lab credentials change every session), `AUTH_SECRET` (`openssl rand -hex 32`; keep the same value, changing it invalidates every token and replaces the coordinator).
- Variables: `ALLOWED_CIDR` (your IP as `x.x.x.x/32`), `KEY_NAME`, `ENABLE_LOADGEN`.

The workflow `deploy.yml` runs cfn-lint and the unit tests, then `scripts/deploy.sh network`, `artifacts`, `app`. From your machine the same steps are `./scripts/deploy.sh <step>`; if `AUTH_SECRET` is not set, the script creates `~/.kv/auth-secret` once (never inside the repo). `.gitignore` excludes `.aws/`, `*.pem`, `credentials`, `results/`, `.venv/`.

Tokens for the deployed cluster:
```bash
./scripts/deploy.sh token --profile admin
./scripts/deploy.sh token --profile ops-observer
./scripts/deploy.sh token --profile mcp-agent --tables agent --ttl 3600
```

### Autoscaler on AWS
The instances have no IAM role, so the autoscaler runs on your machine with the lab credentials. It reads the coordinator over its public address and launches or terminates shard nodes through the EC2 API (launch template `kv-<env>-shard-node`, created by `app-dynamic.yaml`).
```bash
COORD=http://<CoordinatorUrl output>:8000
export KV_ADMIN_TOKEN=$(./scripts/deploy.sh token --profile admin) KV_OBSERVER_TOKEN=$(./scripts/deploy.sh token --profile ops-observer)
python3 ops/autoscaler.py --provider aws --coordinator $COORD --timeline results/timeline.csv
python3 ops/plot.py results/timeline.csv results/timeline.svg 150 40
```
Thresholds are environment variables: `UP_P99_MS`, `DOWN_P99_MS`, `UP_TICKS`, `DOWN_MINUTES`, `COOLDOWN_SECONDS`, `MIN_SHARDS`, `MAX_SHARDS`.
`./scripts/teardown.sh` terminates the autoscaled nodes first (they are not part of the stack), then deletes the stacks. Nodes launched by the autoscaler cost money until then.

### Ops agent
```bash
python3 ops/agent.py --coordinator $COORD                 # proposal with reasoning, changes nothing
python3 ops/agent.py --coordinator $COORD --execute        # asks you to type the action name, then runs it, writes ops-audit.jsonl
```

## Limits (read before the defense)
- No leader election: a dead shard leader fails the writes of its shard until it is restarted (ADR-0007). The agent says so instead of scaling.
- One shared signing secret, no token revocation before `exp` (ADR-0014). The secret is visible in the coordinator's EC2 user data.
- Replica registration (`/replicas`) has no token; the internal security group protects it.
- The migration state lives in coordinator memory (ADR-0016).
- The EC2 calls of the autoscaler and the user data of the launch template are validated with cfn-lint and unit tests with a fake CLI, but not run in a real lab account.
- The YCSB header option and `run-ycsb-shapes.sh` were not run (no Java or YCSB in the build environment).

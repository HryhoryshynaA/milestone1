# Milestone 4 - Monitoring and handling failures

This folder is the whole project (M1 to M4). New or changed files compared with M3:

| File | Change | Task |
|---|---|---|
| `app/obs.py` | NEW. `/metrics` (Prometheus text format) and JSON logging with trace IDs | 1.1, 1.2 |
| `app/common.py` | CHANGED. Every request is timed, counted and logged in one place (`dispatch`); trace ID read from / returned in `X-Trace-Id` | 1.1, 1.2 |
| `app/coordinator.py` | CHANGED. Stamps every write, passes the trace ID on, exports shard / replica gauges, rebalance keeps stamps | 1, 2 |
| `app/replica.py` | CHANGED. Log entries carry `(timestamp, writer)`, leader applies LWW, replication-lag gauges | 1.3, 2 |
| `monitoring/` | NEW. `docker-compose.yml`, `prometheus.yml`, `alerts.yml`, Grafana dashboard (provisioned) | 1.3, 1.4 |
| `mcp_server/server.py` | NEW. MCP server: `kv_exists`, `kv_read`, `kv_create`, `kv_delete` | 3 |
| `scripts/run_cluster.py` | NEW. Runs the cluster locally and keeps it running, with light load; `kill a3` / `start a3` | demo |
| `scripts/conflict_demo.sh` | NEW. Shows LWW and a trace ID across processes | 2 |
| `scripts/mcp_check.py` | NEW. A scripted MCP client that tests the server | 3.2 |
| `tests/test_lww.py` | NEW. 6 tests for the conflict rule | 2 |
| `docs/adr/0011..0013` | NEW. Metrics + SLOs, versioning + LWW, MCP boundaries | ADRs |
| `docs/api/openapi.yaml` | CHANGED. New headers, `/metrics` | |

## Try it, step by step

**0. Unit tests** (no setup): `python3 -m unittest discover -s tests -v` (18 tests).

**1. Start the cluster** (terminal 1, leave it open):
```bash
python3 scripts/run_cluster.py
```
It starts a coordinator and 2 shards x 3 replicas on your machine, and sends ~10 requests per second so the graphs move.
Check: `curl localhost:18000/shards` and `curl localhost:18000/metrics`.

**2. Start Prometheus and Grafana** (terminal 2, Docker Desktop running):
```bash
cd monitoring && docker compose up -d
```
- Dashboard: http://localhost:3000 -> *Dashboards -> KV store - overview* (no login)
- Alerts: http://localhost:9090/alerts   -  Targets: http://localhost:9090/targets (all 7 must be UP)

**3. Break something** (type in terminal 1):
```
kill a3
```
Within ~15 s: *Nodes down* turns red, `NodeDown` fires. Writes keep working (W=2). After ~20 s `ReplicationLagHigh` fires too: the leader `a1` has entries `a3` does not.
Then `start a3`: the lag goes back to 0 and the alerts clear (a3 replays its log, then receives only what it missed).
Try also `kill a1` (the leader): writes to shard-a fail, `HighErrorRate` fires, reads still work. Then `start a1`.

**4. Conflict resolution** (terminal 3): `bash scripts/conflict_demo.sh`
A write with an *older* timestamp arrives after a newer one. It is answered `200` with `X-Write-Applied: false` and the value does not change. The script ends by printing the logs of one trace ID from the coordinator and the leader.

**5. MCP server**
```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r mcp_server/requirements.txt
python scripts/mcp_check.py full        # scripted client: must end with ALL CHECKS PASSED
python scripts/mcp_check.py readonly    # only 2 tools offered
```
Connect a real client (the cluster from step 1 must be running). Claude Code:
```bash
claude mcp add kv-store -e KV_COORDINATOR_URL=http://localhost:18000 -e KV_SCOPES=read,create,delete \
  -e KV_ALLOWED_TABLES=agent -- $PWD/.venv/bin/python $PWD/mcp_server/server.py
```
Claude Desktop (`claude_desktop_config.json`, use absolute paths):
```json
{"mcpServers": {"kv-store": {
  "command": "/ABSOLUTE/PATH/.venv/bin/python",
  "args": ["/ABSOLUTE/PATH/mcp_server/server.py"],
  "env": {"KV_COORDINATOR_URL": "http://localhost:18000", "KV_SCOPES": "read,create,delete", "KV_ALLOWED_TABLES": "agent"}}}}
```
Ask it: "Store 'hello' under key greeting in table agent, then read it back, then try to store something else under the same key."

**6. Look at the logs:** `tail -f /tmp/kv-cluster/coordinator.log`. One JSON line per request. Follow one request: `grep <trace_id> /tmp/kv-cluster/*.log`.
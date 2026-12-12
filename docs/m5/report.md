# Milestone 5 report

## 1. Autoscaling on p99 latency
Policy and thresholds: ADR-0015. The autoscaler measures p99 of record requests at the coordinator from histogram differences between two scrapes, every tick.

### Local test (`scripts/autoscale_demo.py`, one machine, 1 CPU, all processes share it)
Thresholds were lowered for this machine: scale up above 35 ms for 2 ticks, scale down after 36 s below 20 ms, tick 5 s, cooldown 20 s. Load: 4 to 32 client threads, 50% reads and 50% updates, 2000 keys. Raw data: `local-timeline.csv`, `local-load.csv`, plot `local-autoscale.svg`.

| Time | p99 (ms) | Shards | Action |
|---|---|---|---|
| 17:10:46 | 40.3 | 2 | hold (first tick above 35 ms) |
| 17:10:51 | 73.6 | 2 -> 3 | **scale_up** (second tick in a row above the threshold) |
| 17:10:56 | 239.3 | 3 | hold, migration running |
| 17:11:02 | 86.7 | 3 | hold, migration finished |
| 17:11:59 - 17:12:39 | no traffic | 3 | hold, low load for less than 36 s |
| 17:12:44 | no traffic | 3 -> 2 | **scale_down** |

Result: the new shard joined within one tick of the decision, the migration finished, every key stayed readable, and after the load stopped the shard was removed again.

What this test does **not** show: lower latency after scaling. With one CPU the extra replica processes compete with the existing ones, so p99 stayed at 60-90 ms after the scale-up. The effect of a new shard on latency has to be measured on AWS, where each node has its own CPU (section 4).

## 2. Shard rebalancing (ADR-0016)
Before and after, same run (keys per shard, from `GET /shards` and the metric `kv_shard_keys` shown in the dashboard panel "Keys per shard over time"):

| Moment | shard-a | shard-b | shard-c |
|---|---|---|---|
| Before scale-up | 988 | 1012 | - |
| After scale-up and migration | 600 | 656 | 744 |
| After scale-down and migration | 988 | 1012 | - |

With 3 shards the ideal is 667 per shard; the largest shard is 11.6% above it and the smallest 10% below (128 virtual nodes per shard, ADR-0005). Only the keys whose owner changed were moved (744 of 2000 on scale-up, all to the new shard: 388 from shard-a and 356 from shard-b). All 2000 keys were read back after each step. Reads keep working during the move because the previous owner answers while the new one does not have the key yet.

For the dashboard screenshots (required): start `scripts/run_cluster.py` and the monitoring stack, run the autoscaler with `--sd-file monitoring/sd/autoscaled.json`, and capture the panels "Keys per shard over time" and "Shards in the hash ring" before and after. Add the images to this folder: `before.png`, `after.png`.

## 3. Ops agent (ADR-0017)
Run against a live local cluster:
- Healthy cluster: `PROPOSAL: none`, reasoning "p99 2.48 ms is inside the 40-150 ms band", "2 shards, key skew 1.0, no replica down, no migration running".
- One replica killed (`a2`): the proposal named `a2`, said that scaling does not fix a failed node, listed the alert `NodeDown(a2)` and the evidence numbers.
- `--execute` without a terminal is refused; the gate needs the exact action name typed by a person. Unit tests cover approve, reject, audit log and the dispatch of scale up, scale down and rebalance (`tests/test_agent.py`).

## 4. YCSB with autoscaling on AWS (to run in the lab account)
Nothing in this section has been measured yet. Procedure:
1. Deploy with `ENABLE_LOADGEN=true`. Start the autoscaler from your machine with the default thresholds and a timeline file.
2. On the load generator run each shape (3 runs):
```bash
COORD=http://<coordinator-private-ip>:8000 KV_TOKEN=<benchmark token> KV_ADMIN_TOKEN=<admin token> SHAPE=gradual   bash benchmark/run-ycsb-shapes.sh
COORD=... SHAPE=spike bash benchmark/run-ycsb-shapes.sh
COORD=... SHAPE=sustained bash benchmark/run-ycsb-shapes.sh
```
Each run writes `phases.csv` (threads, throughput, read and update p99, shards and replicas up per phase). `ops/plot.py` draws the autoscaler timeline (p50, p95, p99, throughput, active nodes, scale actions). `benchmark/shape.py` is a smaller Python generator with the same three shapes and a per-second CSV, for runs without Java.

| Shape | Load | Expected to show | Result |
|---|---|---|---|
| Gradual increase | 2 -> 48 threads in 7 steps | p99 rises, crosses 150 ms, a shard is added, p99 falls | _fill in_ |
| Sudden spike | 4 -> 64 -> 4 threads | p99 jumps at once; the new shard arrives minutes later (boot + migration); scale-down only after 10 quiet minutes | _fill in_ |
| Sustained high load | 48 threads, 8 phases | one scale-up, then stable p99 below the threshold, no flapping because of the cooldown | _fill in_ |

Per shape record: latency (p50, p99) over time, throughput over time, number of active nodes over time (`timeline.csv`: `replicas_up`), and the time between the first tick above the threshold and the first request served by the new shard.

## 5. Health checks and versions
`GET /health` on the coordinator and on every replica returns `{"status":"UP","service","version","uptime_seconds", ...}` (the coordinator answers HTTP 503 and `DEGRADED` when it has no shard in the ring; a replica answers `UP` while its process serves requests). `GET /version` returns `{"service","version","started_at"}`. The version is the git short sha passed by `deploy.sh` as `APP_VERSION`. Neither needs a token. The local demo checks both (`/health` answers `UP`, `/version` answers `demo`).

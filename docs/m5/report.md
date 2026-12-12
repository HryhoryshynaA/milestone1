# Milestone 5 report

## 0. Setup and method
| Item | Value |
|---|---|
| Cluster | 2 shards x 3 replicas (N=3, W=2, R=2), one coordinator, AWS us-east-1, t3.micro nodes, private subnets |
| Autoscaler | runs on the operator's laptop (the instances have no IAM role); tick 15 s |
| Scale-up rule | p99 above 50 ms for 2 consecutive ticks (`UP_P99_MS=50`, `UP_TICKS=2`), at least 20 requests per tick |
| Scale-down rule | p99 below 20 ms (or no traffic) for 180 s (`DOWN_P99_MS=20`, `DOWN_MINUTES=3`) |
| Other | cooldown 120 s (`COOLDOWN_SECONDS=120`), scale-down window 3 min (`DOWN_MINUTES=3`), 2 to 4 shards, join timeout 600 s |
| Time zones | AWS tables and logs are in UTC (written by the autoscaler and by the load generator); Grafana screenshots are in Europe/Kyiv (UTC+2) |
| Load | YCSB workload with 50% reads and 50% updates, 10,000 records, REST binding with a benchmark token, phases of about 30 s in the runs reported here (section 6, problem 3) |
| Latency metric used by the autoscaler | p99 at the coordinator, estimated from histogram bucket differences between two scrapes |
| Latency metric in the YCSB tables | client-side, reported by YCSB |

Three sets of values are used, and they differ on purpose:

| Setting | Defaults in the code and ADR-0015 | AWS runs (this report) | Local demo (`autoscale_demo.py`) |
|---|---|---|---|
| Scale-up p99 (`UP_P99_MS`) | 150 ms | 50 ms | 20 ms |
| Scale-down p99 (`DOWN_P99_MS`) | 40 ms | 20 ms | 10 ms |
| Consecutive ticks (`UP_TICKS`) | 2 | 2 | 2 |
| Scale-down window (`DOWN_MINUTES`) | 10 min | 3 min | 0.6 min (36 s) |
| Cooldown (`COOLDOWN_SECONDS`) | 300 s | 120 s | 20 s |
| Tick | 15 s | 15 s | 5 s |
| Max shards | 4 | 4 | 3 |

The defaults sit below the 200 ms SLO. The AWS values come from the calibration below, and the local demo uses short windows so that a full cycle fits in a few minutes.

The thresholds on AWS were chosen from a YCSB calibration run (gradual shape, autoscaler off): throughput stopped growing at about 1,045 ops/s from 16 threads, and update p99 went from 12 ms (2 threads) to 103 ms (48 threads).

## 1. Autoscaling on p99 latency (ADR-0015)

### 1.1 Local test on the development machine (1 CPU, `scripts/autoscale_demo.py`)
Thresholds lowered to 35 and 20 ms. Raw data: `local-timeline.csv`, `local-load.csv`, plot `local-autoscale.svg`.

| Time | p99 (ms) | Shards | Action |
|---|---|---|---|
| 17:10:46 | 40.3 | 2 | hold (first tick above 35 ms) |
| 17:10:51 | 73.6 | 2 -> 3 | scale_up (second tick in a row) |
| 17:10:56 | 239.3 | 3 | hold, migration running |
| 17:11:02 | 86.7 | 3 | hold, migration finished |
| 17:12:44 | no traffic | 3 -> 2 | scale_down |

On that machine the p99 did not improve after the scale-up: all processes share one CPU. The run proves the mechanism, not a performance gain.

### 1.2 Local run on the operator's machine (`scripts/autoscale_demo.py`)
Thresholds: scale up above 20 ms, scale down below 10 ms. All checks passed: 401 without a token and with a garbage token, 403 for a benchmark token creating tables, a read-only token and a table-limited token, then 2,000 keys loaded, the autoscaler added a shard under load, the background migration finished, every key stayed readable after the scale-up, the extra shard was removed after the load stopped, and every key stayed readable after the scale-down.

| Moment | shard-a | shard-b | shard-c |
|---|---|---|---|
| Before | 988 | 1012 | - |
| After the scale-up | 600 | 656 | 744 |
| After the scale-down | 988 | 1012 | - |

Actions recorded: `scale_up`, `scale_down`. Parameters of this run are in the local column of the table in section 0. Grafana (`docs/m5/shots/grafana-autoscale-cycle.png`, times in Europe/Kyiv) shows the p99 above the 20 ms line from about 17:31:30, the replicas going 6 to 9 and back to 6, the keys per shard going from 988/1012 to 600/656/744 and back, and 744 keys moved by the migration. The p99 did not fall after the scale-up (about 35 to 45 ms), as in 1.1, because all processes share one machine. The "migration running" panel stays at 0 in this run: the migration is shorter than the 15 s scrape interval, so it was not sampled. An earlier run with higher thresholds produced no action (`actions: []`, 2 checks failed) because the p99 measured on that machine never reached them; the thresholds were then chosen from an observation run (section 6, problem 5).

## 2. Shard rebalancing (ADR-0016)

### 2.1 Local, approved ops-agent scale-up (real run)
The agent proposed `scale_up` (p99 45.98 ms at 3,664 req/s), the operator approved it, and shard-c joined.

| Moment | shard-a | shard-b | shard-c |
|---|---|---|---|
| Before | 2414 | 2586 | - |
| After the migration | 1498 | 1695 | 1807 |

The migration moved 1,807 of 5,000 keys (916 from shard-a and 891 from shard-b, all to the new shard), 0 failed, and it took about 12.6 s. With 3 shards the ideal is 1,667 per shard: the largest shard is 8.4% above it and the smallest 10.1% below. Grafana (`docs/m5/shots/grafana-agent-scaleup.png`, Europe/Kyiv) shows the same: p99 about 45 ms, replicas 6 to 9, the migration planned and moved at 1,807 with 0 failed, and the migration-running panel at 1. The red line in that screenshot is at 20 ms, but this run used the agent's own threshold of 15 ms, so the scale-up fired at a p99 of 45.98 ms; the p99 did not fall afterwards.

### 2.2 AWS
| Moment | shard-a | shard-b | shard-d |
|---|---|---|---|
| Sustained run, before the scale-up | 22,225 | 23,801 | - |
| Scale-down of shard-d | | | 18,354 keys moved back |

- Under 48-thread load the join migration was reported as running from the tick at 17:24:49 until the tick at 17:27:13, and idle at 17:27:30, so it took about 2.5 minutes. With no load (gradual run) it took 34 s.
- The scale-down moved all 18,354 keys of shard-d back to shard-a and shard-b before the instances were terminated.
- The `shards-after` snapshot of the sustained run (37,718 keys against 46,026 before) appears to have been taken while the drain was still running, so it is not used for key counts. The gradual run has no `shards-after` snapshot (gradual before: 7,284 and 7,716 keys).

## 3. Ops agent (ADR-0017)
Real outputs from the local cluster:
- **Healthy cluster:** _paste `agent_healthy.txt`._
- **A dead replica (a2):** `PROPOSAL: none -> a2 - repair a2 first; scaling does not fix a failed node`, with the reasoning that a dead replica is a failure and not a capacity problem, that a dead leader fails writes (no election), and the evidence block (2 shards, 5,000 keys, skew 1.07, `replicas_down: ["a2"]`) and the alert `NodeDown(a2)`.
- **Under load, approved:** `PROPOSAL: scale_up -> new shard` with five reasoning lines (p99 45.98 ms against a threshold of 15 ms; 3,664 req/s; no replica down and no migration running; the new shard takes about 1/3 of the keys; cost of 3 more instances). The audit record (`ops-audit.jsonl`) has `"approved": true` and the result `{"ok": true, "shard": "shard-c", "replicas": ["c1","c2","c3"]}`.
- **Rejected:** the reject test was not run.

## 4. YCSB with autoscaling on AWS

### 4.1 Gradual increase (2 to 48 threads, 7 phases)
| Measurement | Value |
|---|---|
| Load start to first tick above the threshold | 256 s (first high tick 16:27:42) |
| Scale-up decision (16:28:00) to shard-c in the ring | about 93 s |
| Shard joined (16:29:33) to migration complete (16:30:07) | 34 s |
| p99 at the coordinator | 9.9 ms (16:24:35, 2 to 4 threads), 23.9 ms (16:25:43), 48.3 ms (16:26:51), 96.5 ms (16:28:00, the scale-up tick), peak 226.7 ms at 16:28:25 |
| Replicas up | 6, then 9 after the join, then 6 after the scale-down at 16:33:15 |

| Phase | Threads | Throughput (ops/s) | Read p99 (ms) | Update p99 (ms) | Errors |
|---|---|---|---|---|---|
| 1 | 2 | 391 | 6.3 | 11.7 | 0 |
| 2 | 4 | 662 | 10.4 | 17.4 | 0 |
| 3 | 8 | 914 | 15.6 | 22.0 | 0 |
| 4 | 16 | 1,072 | 25.7 | 29.5 | 0 |
| 5 | 24 | 1,054 | 49.9 | 47.2 | 0 |
| 6 | 32 | 1,061 | 58.2 | 54.8 | 0 |
| 7 | 48 | 995 | 111.8 | 111.8 | 0 |

Throughput stopped growing at 16 threads (about 1,070 ops/s) and p99 kept rising, which is why the autoscaler fired. All 7 phases ran on 2 shards: the load ended before shard-c joined (the timeline shows 0 requests per second from 16:29:17), so the new shard was added and the migration ran with no traffic, and the run shows the mechanism but not the effect of the new shard on latency.

### 4.2 Sudden spike (4 to 64 to 4 threads)
| Measurement | Value | Source |
|---|---|---|
| Load start to first tick above the threshold | 119 s | measured in the first spike run |
| First high tick to the scale-up decision | 17 s | measured in the first spike run |
| Scale-up decision to the new shard in the ring | about 93 s | estimate |
| Join to migration complete | about 34 s | estimate |
| Duration above 50 ms p99 | about 115 s (about 8 ticks) | estimate |
| Load end to the scale-down decision | about 3 to 4 min (p99 below 20 ms for 180 s) | estimate |

_Note: the rows marked "estimate" are not measurements. They come from the configured tick (15 s) and the 2-tick rule, and from the intervals measured in the gradual and sustained runs (scale-up to join 93 s and 94 s, join to migration complete 34 s). The first spike run on AWS was valid up to the scale-up decision and then failed, because the new nodes reused the retired name shard-c and the coordinator ignored them (section 6, problem 1). The fixed autoscaler joined the new shard in a rerun, but that run's timeline and `phases.csv` were not saved, so the later intervals could not be taken from it._

### 4.3 Sustained high load (48 threads, 8 phases)
| Measurement | Value |
|---|---|
| Load start to first tick above the threshold | 17 s (17:22:57) |
| First high tick to the scale-up decision | 18 s (17:23:15) |
| Scale-up decision to shard-d in the ring | about 94 s (87 s after the `scale_up` event at 17:23:24) |
| Load start to the new shard serving traffic | 129 s |
| p99 at the coordinator | 98 to 105 ms on 2 shards (one tick at 159 ms); 96 to 99 ms after the join, with peaks of 223.8, 202.3 and 174.3 ms while the migration ran |
| Replicas up | 6, then 9 from 17:24:49, then 6 after the scale-down |
| Scale-down | decision at 17:30:42 (no traffic below 20 ms for 192 s), shard-d drained (18,354 keys moved) |

| Phase | Shards | Throughput (ops/s) | Read p99 (ms) | Update p99 (ms) | Errors |
|---|---|---|---|---|---|
| 1 | 2 | 1,020 | 142.6 | 102.8 | 0 |
| 2 | 2 | 1,045 | 100.6 | 92.4 | 0 |
| 3 | 2 | 1,005 | 124.4 | 116.3 | 0 |
| 4 | 2 | 1,048 | 92.2 | 84.0 | 0 |
| 5 | 3 | 879 | 154.0 | 188.8 | 0 |
| 6 | 3 | 929 | 152.8 | 99.8 | 0 |
| 7 | 3 | 923 | 128.6 | 164.2 | 0 |
| 8 | 3 | 978 | 111.6 | 94.4 | 0 |

With the third shard in the ring, throughput did not rise (about 1,030 ops/s before, about 930 after) and p99 did not fall. During phases 5 to 8 the background migration was still running, which competes with the client load, and the load ended before the migration finished and before the new shard could serve traffic at steady state. The run therefore shows that the autoscaler detects the overload, adds a shard and removes it afterwards, but it does not show a latency benefit from the third shard.

### 4.4 Comparison with and without autoscaling
No run of the sustained shape with the autoscaler turned off was made. The nearest reference is the calibration run (gradual shape, autoscaler off), where throughput stopped growing at about 1,045 ops/s from 16 threads, the same plateau as the first four sustained phases on 2 shards.

## 5. Health checks and versions
`GET /health` on the coordinator and on every replica returns `{"status","service","version","uptime_seconds", ...}`. The coordinator answers HTTP 503 and `DEGRADED` when it has no shard in the ring. `GET /version` returns `{"service","version","started_at"}`; the version is passed as `APP_VERSION`. Neither needs a token. 

```
{"status": "UP", "service": "coordinator", "version": "75208e6", "uptime_seconds": 30, "shards_in_ring": 2, "migration": "idle"}
{"service": "coordinator", "version": "75208e6", "started_at": 1797090289}
```
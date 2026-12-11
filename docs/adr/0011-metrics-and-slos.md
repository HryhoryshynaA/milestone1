# ADR-0011: Which metrics we collect, and the SLO values
- Status: accepted (M4)

## Context
We need to see whether the cluster is healthy, notice failures within seconds, and have a number that says "good enough".
Constraints from earlier milestones: instances have no IAM role (ADR-0009), the code uses only the Python standard library (ADR-0004),
and the whole system is small (1 coordinator, 6 replicas).

## Options considered
| Option | Verdict |
|---|---|
| CloudWatch | no: instances have no IAM role to push metrics, and the lab role is restricted |
| Datadog / Sentry | no: needs an external account and an agent or SDK. Sentry is for exceptions, not for latency percentiles |
| **Prometheus + Grafana** ✔ | Prometheus *pulls* `/metrics` over HTTP, so nothing needs credentials. Text format is easy to produce with the standard library. Alert rules and dashboards are plain files in the repo |

## Decision: metrics
Every process (coordinator and each replica) serves `GET /metrics`. Labels are kept small: no key and no table in any label (one series per key would explode the storage).

| Metric | Type | Why |
|---|---|---|
| `kv_http_requests_total{service,method,route,status}` | counter | **Throughput** (rate) and **error rate** (share of `5xx`). Same metric for coordinator and replicas |
| `kv_http_request_duration_seconds{service,route}` | histogram | **Latency p50/p95/p99** with `histogram_quantile`. A histogram, not an average: averages hide the slow tail that users feel. Buckets 1 ms to 10 s |
| `kv_replication_lag_entries`, `kv_replication_lag_seconds{follower}` | gauge | The one metric specific to our design: how far a follower is behind its leader. Lag is the time during which a second failure could lose a write that only 2 copies hold |
| `kv_replica_up{shard,replica,role}` | gauge | The coordinator's own view: can it reach each replica? Complements Prometheus' `up` |
| `kv_shard_keys{shard}`, `kv_shard_in_ring{shard}` | gauge | Shard distribution: shows a skewed ring or a rebalance that went wrong |
| `kv_lww_discarded_total` | counter | How often LWW rejected an older write (ADR-0012). A rising number means clients or retries arrive out of order |
| `kv_log_entries`, `kv_keys` | gauge | Size of each replica |
| `up` (from Prometheus itself) | gauge | Node down |

**Not collected, on purpose:** CPU, memory and disk of the machines (would need node_exporter; add it if a benchmark shows a machine limit),
per-key metrics, client-side metrics. `/health` and `/metrics` calls are not counted, so the probes do not distort the numbers.

## Decision: SLOs
Measured at the coordinator, on record requests (`/tables/{table}/records/{pk}`) only.

| SLO | Value | Where the number comes from |
|---|---|---|
| Availability | **99 %** of record requests answer without a 5xx, over 30 days | One replica or one follower may be down without any error (W=2, R=2, ADR-0007). A leader being down makes its shard's writes fail, so 100 % is not promised |
| Latency p99 | **< 200 ms** (5-minute window) | M3 YCSB at 16 threads: p99 between 28 ms and 65 ms. 200 ms leaves 3x room for a noisy neighbour on a t3.micro |
| Latency p95 | < 100 ms | Same benchmark: p95 well below p99 |
| Replication lag | **< 10 s** | Normal lag is 0 to a few entries. 10 s is long enough to ignore a short pause and short enough to act before a second node fails |
| Failure detection | a dead node is noticed within **15 s** | scrape interval 5 s + alert `for: 10s` |

## Alerts (monitoring/alerts.yml)
| Alert | Condition | Severity |
|---|---|---|
| NodeDown | `up == 0` for 10 s | critical |
| HighLatencyP99 | coordinator p99 > 200 ms for 1 min | warning |
| ReplicationLagHigh | lag > 10 s for 10 s | warning |
| HighErrorRate | 5xx share > 5 % for 30 s | critical |

## Consequences
- (+) Everything is in files: `docker compose up` gives the same dashboard and alerts on any machine.
- (+) Tested: killing replica `a3` made NodeDown and ReplicationLagHigh fire within 40 s; restarting it cleared both.
- (-) Alerts are only *shown* (Prometheus `/alerts`, Grafana panel). Nobody is notified. Alertmanager (e-mail/Slack) is the next step.
- (-) Prometheus is not deployed by the CloudFormation templates yet. Locally it runs in Docker; on AWS it needs one more instance or a laptop that can reach the private IPs.
- (-) Percentiles are estimated from buckets, so they are accurate only to the bucket width (about 2x at the top of a bucket).
- (-) Per-request JSON logs cost a little. Set `ACCESS_LOG=0` for benchmarks (5xx are always logged).

## Revisit when
We run M5 benchmarks (add node_exporter if CPU explains a limit), or when someone other than the developer must be woken up (Alertmanager).

# ADR-0015: Autoscaling on p99 latency
- Status: accepted (M5)

## Context
The task asks to scale on a latency metric, not on CPU. The unit we add is a whole shard (3 replicas, 3 instances), because a shard is the unit of the hash ring (ADR-0005). Instances have no IAM role, so the autoscaler cannot run on EC2 and call the EC2 API itself.

## Decision
- `ops/autoscaler.py` runs outside the cluster (the operator's machine, with the lab credentials). Every 15 s it scrapes the coordinator's `/metrics` and computes p99 of `kv_http_request_duration_seconds` for record requests from the **difference between two scrapes** of the histogram buckets (the same quantity as the `HighLatencyP99` alert, but over the tick, not over a Prometheus window).
- **Scale up** when p99 is above `UP_P99_MS` (default 150) for `UP_TICKS` (2) consecutive ticks with at least `MIN_REQUESTS` (20) requests per tick.
- **Scale down** only when p99 stays below `DOWN_P99_MS` (40) for `DOWN_MINUTES` (10) without a break. A single tick inside the band resets the timer. The newest autoscaled shard is removed first.
- **Holds** (no action): a migration is running, a launched shard has not joined the ring yet, a replica is down, within `COOLDOWN_SECONDS` (300) of the last action. Limits: `MIN_SHARDS` 2, `MAX_SHARDS` 4.
- Scale up = `AwsProvisioner` starts 3 instances from the launch template `kv-<env>-shard-node` (tags `KvShard`, `KvReplica`, `KvRole`); the user data reads its own tags and starts one replica container. The replicas register, the shard joins the ring, and the migration starts (ADR-0016).
- Scale down = `DELETE /shards/{id}` (drain in the background), wait until the shard is gone, then terminate its instances by tag.
- All thresholds are environment variables; every tick is written to `timeline.csv` (p50/p95/p99, rps, shards, replicas up, migration state, action, reason).

## Consequences
- (+) The 150 ms scale-up threshold sits below the 200 ms SLO alert, so scaling starts before the SLO is breached. The 40 ms down threshold leaves a wide band, so the system does not flap.
- (+) `LocalProvisioner` runs the same loop with subprocesses; the policy is unit-tested with fake clocks.
- (-) A new shard needs minutes to boot (Docker install, image download over the pre-signed URL, registration), so a sudden spike is served by the old nodes first. Scale-up is a reaction, not a prediction.
- (-) Scaling out a hash ring moves data and costs load while it migrates; we hold further actions during that time.
- (-) The autoscaler is a single process with no leader election; if it dies nothing scales (the cluster keeps working). Its EC2 calls need permissions the lab account may refuse (not verified).
- (-) Thresholds depend on the instance size. The defaults are a starting point; the demo uses lower values because the test machine is slower than the SLO assumes.

## Revisit when
There is an IAM role for the instances (move the autoscaler into the cluster), or when traffic has a daily pattern (add scheduled scaling).

# Task 6 - YCSB: replicated store (M3) against the M2 baseline

Same tool, same workloads, same record count, same instance types as in `docs/m2/benchmark.md`. Only the system changes.

**How the numbers are produced (important, the same for M2 and M3).** YCSB's REST binding cannot create data and reads its keys from trace files.
So `benchmark/load.py` fills the table (the `load` row), and then YCSB's `RestWorkload` runs workloads A, B, C against it.
The M2 baseline must be measured with exactly the same two files, otherwise the comparison is not fair.
`run-ycsb.sh` stops with an error message if any operation failed, because numbers with errors are meaningless.

## Setup
| Item | M2 baseline | M3 |
|---|---|---|
| Layout | coordinator + 2 shards (1 copy each) | coordinator + 2 shards x 3 replicas on 3 nodes |
| N / W / R | n/a | 3 / 2 / 2 |
| Durability | memory only | log on disk, `fsync`, 2 copies before ack |
| Instance types | t3.micro | t3.micro (3 nodes) |
| recordcount / operationcount / threads | 10000 / 20000 / 16 | 10000 / 20000 / 16 |
| Git commit | | |

## Results (fill in)
| Workload | Metric | M2 baseline | M3 (W=2, R=2) | Change |
|---|---|---:|---:|---:|
| load (`load.py`, 16 threads, POST) | throughput ops/s | | | |
| A (50/50) | throughput ops/s | | | |
| A | READ avg / p99 us | | | |
| A | UPDATE avg / p99 us | | | |
| B (95/5) | throughput ops/s | | | |
| B | READ avg / p99 us | | | |
| C (100% read) | throughput ops/s | | | |
| C | READ avg / p99 us | | | |

Optional second configuration (shows the trade-off): `WRITE_QUORUM=3 READ_QUORUM=1`. Unsafe pairs such as W=2, R=1 are refused by the coordinator.

## What I expect, and why (hypotheses, check them against the numbers)
- **Writes slower**: each write now does a `fsync` on the leader and waits for one follower to do the same, plus a network round trip.
- **Reads slower per request**: each read asks 2 replicas instead of 1 server, and waits for the slower one.
- **Reads scale differently**: every replica serves only 2/3 of its shard's reads, so total read capacity is higher than with one copy,
  but each read does twice the work. Whether throughput goes up or down depends on which limit is hit first (CPU of the t3.micro, or network round trips).
- Write throughput per shard is capped by the single leader lock and `fsync`.

## Failure test on AWS (for the defense)
```bash
aws ec2 stop-instances --instance-ids <node3 id>     # one replica of each shard disappears
COORD_URL=<CoordinatorUrl> bash scripts/smoke.sh      # still passes: W=2 and R=2 are met by the other two replicas
curl <CoordinatorUrl>/shards                          # node3's replicas have applied=null
aws ec2 start-instances --instance-ids <node3 id>     # Docker restarts the containers by itself (restart policy)
curl <CoordinatorUrl>/shards                          # after some seconds applied is equal again on all replicas
```

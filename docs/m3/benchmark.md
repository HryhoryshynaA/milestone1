# Task 6 - YCSB: replicated store (M3) against the M2 baseline

## Setup
| Item | M2 baseline | M3 |
|---|---|---|
| Layout | coordinator + 2 shards (1 copy each) | coordinator + 2 shards x 3 replicas on 3 nodes, in Docker |
| N / W / R | n/a | 3 / 2 / 2 |
| Durability | memory only | log on disk, `fsync`, 2 copies before ack |
| Instance types | t3.micro | coordinator, 3 nodes: t3.micro. Load generator: t3.small |
| recordcount / operationcount / threads | 10000 / 20000 / 16 | 10000 / 20000 / 16 (1 field of 100 bytes) |
| Run from | load generator inside the VPC | load generator inside the VPC |
| Date / region | | 2026-12-10, us-east-1 |
| Git commit | | (run `git rev-parse --short HEAD` on your Mac and write it here) |
| Runs | | 2 complete runs (fresh table each), all operations `Return=OK`, no errors |
 
## Results (times in microseconds)
| Workload | Metric | M2 baseline | M3 (W=2, R=2) | Change |
|---|---|---:|---:|---:|
| load (`load.py`, 16 threads, POST) | throughput ops/s | 1890 | 728 | -61% |
| A (50/50) | throughput ops/s | 1530 | 1059 | -31% |
| A | READ avg / p99 us | 11641 / 24655 | 10746 / 57087 | -8% / +132% |
| A | UPDATE avg / p99 us | 8401 / 21551 | 18290 / 64543 | +118% / +199% |
| B (95/5) | throughput ops/s | 1465 | 1019 | -30% |
| B | READ avg / p99 us | 10604 / 20543 | 15208 / 27799 | +43% / +35% |
| C (100% read) | throughput ops/s | 1270 | 1009 | -21% |
| C | READ avg / p99 us | 12165 / 58335 | 15434 / 27655 | +27% / -53% |
 
 
### The two runs separately
| Metric | Run 1 | Run 2 | Difference |
|---|---:|---:|---:|
| load throughput ops/s | 730.2 | 724.8 | 0.7% |
| A throughput ops/s | 1032.4 | 1085.0 | 5.0% |
| A READ avg / p99 us | 11651 / 62815 | 9841 / 51359 | 17% / 20% |
| A UPDATE avg / p99 us | 18159 / 69439 | 18421 / 59647 | 1% / 15% |
| B throughput ops/s | 1026.4 | 1011.1 | 1.5% |
| B READ avg / p99 us | 15083 / 27359 | 15334 / 28239 | 2% / 3% |
| C throughput ops/s | 1026.5 | 990.7 | 3.5% |
| C READ avg / p99 us | 15181 / 26975 | 15688 / 28335 | 3% / 5% |
 
Almost everything repeats within 5%. The exception is workload A: its READ latency and its p99 values moved by 15 to 20% between runs.
In both runs the first 10 seconds of workload A were slower and had spikes of 100 to 270 ms (the JVM and the Python servers warming up), which is why A's p99 is the least reliable number here.

## What I expected, and what the numbers say
1. **Writes slower than reads.** Partly true. In workload A an UPDATE (18.3 ms) is about 70% slower than a READ (10.7 ms). In workload B they are almost equal (15.4 ms and 15.2 ms).
   So the extra `fsync` and the wait for one follower cost a few milliseconds, but they are not the main cost of a request.
2. **Reads slower per request, but more read capacity.** Cannot be judged until the M2 numbers exist. What the M3 numbers show: a read costs about 15 ms at 16 threads, and throughput is about 1000 ops/s in B and C.
3. **Throughput is the same for all three workloads (about 1000 to 1060 ops/s).** With 16 threads and about 15 ms per request, throughput is roughly 16 / 0.015 = 1060 ops/s, so the system is limited by how fast it answers each request, not by the mix of reads and writes.
   My explanation (not measured yet): the single Python coordinator process is the shared bottleneck, because every request passes through it and a read makes 2 calls to replicas. To check: run `docker stats --no-stream` on the coordinator while workload C runs, and see if its CPU is near 100% of one core.
4. **Write throughput per shard is capped by the leader lock and `fsync`.** Not reached in this test. The load phase did about 728 inserts per second, but the coordinator, not the leader, seems to be the limit.
 
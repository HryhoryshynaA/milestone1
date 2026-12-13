# Read cache (bonus ADV-2)
 
Design and trade-offs: `docs/adr/0018-read-cache.md`. Code: `app/cache.py`, the read and write paths in `app/coordinator.py`. Tests: `tests/test_cache.py`.
 
## How to run
```bash
export AUTH_SECRET=$(cat /tmp/kv-local-secret)
CACHE_MAX_ENTRIES=500 CACHE_TTL_SECONDS=5 LOAD_RATE=1 python3 scripts/run_cluster.py
```
With `CACHE_MAX_ENTRIES` unset or 0 the cache is off and the coordinator answers exactly as before.
 
Check that it works:
```bash
curl -si -H "Authorization: Bearer $TOKEN" localhost:18000/tables/agent/records/k | grep -i x-cache
curl -s localhost:18000/metrics | grep kv_cache
```
The first read of a key shows `X-Cache: MISS`, the second `X-Cache: HIT`. After a `PUT` or `DELETE` of the key the next read is a `MISS` again.
 
## Benchmark
`benchmark/cache_bench.py` loads the keys, then runs closed-loop threads for a fixed time and prints one JSON line (and appends to a CSV):
```bash
KV_TOKEN=$BENCH python3 benchmark/cache_bench.py --label cache_on --dist zipf --writes 0.05 --seconds 30 --csv results/local/cache.csv
```
Options: `--dist zipf|uniform` (skewed or even key choice), `--writes` (share of updates), `--threads`, `--keys`. Run the same commands against a cluster started with the cache off and on, and compare the lines.
 
## Results (MacBook, local cluster, 16 threads, 2,000 keys, cache of 500 entries, TTL 5 s, 30 s per run, one run each)
Raw data: `cache-bench.csv`. The load generator and the cluster run on the same machine, so the numbers are relative, not absolute. The zipf run with 5% writes and the cache off was done twice (3,905 and 3,787 ops/s), which shows the run-to-run noise of about 3% in throughput and about 0.7 ms in p99.
 
| Workload | Cache | ops/s | read p50 | read p95 | read p99 | hit ratio |
|---|---|---|---|---|---|---|
| zipf, 5% writes | off | 3,905 / 3,787 | 3.95 / 4.00 ms | 6.08 / 6.37 ms | 7.89 / 8.64 ms | - |
| zipf, 5% writes | **on** | **7,123** | **1.70 ms** | 4.88 ms | 6.90 ms | 76.5% |
| uniform, 5% writes | off | 3,937 | 3.95 ms | 6.01 ms | 7.52 ms | - |
| uniform, 5% writes | on | 4,519 | 3.61 ms | 5.92 ms | 7.66 ms | 24.8% |
| zipf, 50% writes | off | 3,961 | 4.25 ms | 7.17 ms | 9.26 ms | - |
| zipf, 50% writes | on | 4,633 | 3.38 ms | 6.66 ms | 8.31 ms | 36.5% |
 
What it shows:
- **Skewed reads gain most**: throughput up by about 85% (3,846 to 7,123 ops/s) and the median read latency down by about 57% (4.0 to 1.7 ms), with a 76.5% hit ratio.
- **Uniform access gains little**: the hit ratio (24.8%) is about the share of keys that fit in the cache (500 of 2,000 = 25%). Throughput rises by about 15% and the median by 9%.
- **Many writes shrink the benefit**: every write removes an entry, so the hit ratio falls from 76.5% to 36.5% and the gain in throughput is about 17%.
- **The p99 does not change in a meaningful way** (the differences are inside the run-to-run noise): the slowest reads are the misses, which still pay the quorum read. A cache lowers the p99 only when almost every read is a hit.
- 0 errors in all runs, and in no case did the cache make the result worse.
- The absolute latencies are small (a few ms) because the cluster is on one machine. A miss costs more on AWS (two HTTP calls between instances), so the gain from a hit is expected to be larger there; this was not measured.
 
## When the cache hurts
- Keys are read once or evenly (scans, uniform access with more keys than the cache holds): low hit ratio, memory spent for little gain.
- Write-heavy workloads: entries are thrown away before they are reused.
- Data changed behind the coordinator (a direct write to a replica, a second coordinator) can be served stale for up to the TTL.
- The autoscaler (ADR-0015) sees fewer slow requests, and the shards see fewer reads, so scale-up starts later. After a restart the cache is cold and the shards take the full load again.
- Small instances: the cache uses memory that the OS and the process also need.
 
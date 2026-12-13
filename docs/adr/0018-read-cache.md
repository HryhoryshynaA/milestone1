# ADR-0018: Read cache in the coordinator
- Status: accepted (bonus ADV-2). Extends ADR-0007 and ADR-0012. Off by default.

## Context
A read asks R=2 replicas of the owning shard and returns the newest version. That costs two HTTP calls and a wait for the slower one. Most real workloads read a few hot keys many times, so answering those from the coordinator's memory should be faster and should take load off the shards.

## Decision
- `app/cache.py` holds a read-through cache inside the coordinator process: an `OrderedDict` with **LRU eviction**, a **TTL** per entry, a limit on the number of entries and a limit on the size of a cached value. It uses the standard library only.
- Settings are environment variables: `CACHE_MAX_ENTRIES` (default **0 = cache off**), `CACHE_TTL_SECONDS` (5), `CACHE_MAX_VALUE_BYTES` (4096). With the default nothing changes: no header, no extra work.
- Only `GET` of a record is cached. The entry stores the value, `X-Version` and `X-Timestamp`, so a hit returns the same headers as a miss. Responses carry `X-Cache: HIT` or `X-Cache: MISS`. `HEAD`, errors and 404 are never cached.
- **Write strategy: invalidate on write (write-around).** `POST`, `PUT` and `DELETE` go to the shard as before and then remove the key from the cache, whatever the result. The next read fills it again. Write-through was rejected because LWW (ADR-0012) can drop a write as older (`X-Write-Applied: false`), so the cache could hold a value the shard refused. Write-back was rejected because it would acknowledge a write before the quorum W=2 and fsync have made it durable.
- **Fill race.** A read registers a fill ticket before it asks the shard. A write cancels every open ticket of the key, so a slow read that started before the write cannot put its old value into the cache after the write.
- Authorization happens before the cache is looked at, so a hit still needs a valid token with the right scope and table.
- Migration (ADR-0016) moves values with their original stamp and does not change them, so cached entries stay valid. Deletes during a migration go through the same write path and invalidate.
- Metrics: `kv_cache_hits_total`, `kv_cache_misses_total`, `kv_cache_evictions_total`, `kv_cache_entries`. The CloudFormation parameters `CacheMaxEntries` and `CacheTtlSeconds` pass the settings to the coordinator container.

## Consequences
- (+) On a skewed workload most reads skip the quorum read: higher throughput and a much lower median latency (`docs/m5/cache.md`).
- (+) Writes through the coordinator are never served stale: they remove the entry first.
- (-) **Staleness up to the TTL** for writes that do not pass through this coordinator (a direct write to a replica, a second coordinator). A cache per coordinator is not shared, so with more than one coordinator each would need its own invalidation.
- (-) The cache lives in the process memory: it is lost on restart, and it uses memory on a t3.micro (bounded by `CACHE_MAX_ENTRIES` x `CACHE_MAX_VALUE_BYTES`).
- (-) **It hides load from the autoscaler.** The coordinator's p99 (ADR-0015) is measured over all reads. Hits are fast, so the p99 drops only when almost all reads are hits (above about 99%); at a lower hit ratio the slowest 1% are still misses. But the shards receive fewer reads, so scale-up starts later, and when the cache is cold (after a restart) the load on the shards jumps back.
- (-) It does not help, and costs a little, when keys are read once (uniform access, scans), when the hit ratio is low, or when most operations are writes, because every write throws an entry away.

## Evidence
`tests/test_cache.py` (LRU, TTL, size limit, invalidation, fill race, thread safety, headers, 404, authorization on a hit, off by default) and `benchmark/cache_bench.py` (`docs/m5/cache.md`).

# ADR-0016: Shard rebalancing with background migration
- Status: accepted (M5). Extends ADR-0005 and ADR-0008.

## Context
In M3/M4 a shard joining the ring moved its keys inside the request that registered it. That blocks the caller and, with many keys, makes reads miss during the move.

## Decision
- A shard joins the ring when it has a leader and at least W replicas. The coordinator keeps a copy of the previous ring (`PREV`) and starts one background migration (`app/coordinator.py`). Only one migration runs at a time.
- The plan lists the keys of each shard (from the leaders' `/keys`) and selects only the keys whose owner on the new ring is a different shard. With consistent hashing that is about 1/N of the keys, not all of them.
- Per key: copy to the new owner with the **original stamp** (so LWW is unchanged), read it back to verify, check that the source key has not changed meanwhile, then delete it from the source. If the source key was deleted during the move, a tombstone is written to the destination. Up to 3 attempts; failures are counted and the state becomes `partial` (visible at `GET /migration` and in `kv_migration_keys_failed`).
- **The old shard keeps serving reads until migration completes:** a read that finds nothing on the new owner falls back to the previous owner. A create checks the old owner too (409 if the key exists there) and a delete removes the key from both.
- Removing a shard (`DELETE /shards/{id}`, 202) takes it out of the ring first, marks it `draining`, and moves its keys in the background. It disappears from `/shards` only after a clean migration.
- Workers run in a thread pool (`MIGRATION_WORKERS`, default 4). `POST /rebalance` starts a plan manually (used by the ops agent).
- Metrics: `kv_shards_in_ring`, `kv_migration_running`, `kv_migration_keys_total`, `kv_migration_keys_moved`, `kv_migration_keys_failed`, and `kv_shard_keys{shard}` for the before/after distribution.

## Consequences
- (+) No request waits for the move, no key is unreadable during it (verified by reading every key after scale-up and scale-down).
- (+) A crash in the middle leaves a key on both shards, never on none (copy before delete). A rerun of `POST /rebalance` finishes the job.
- (-) During migration a read of a missing key costs one extra lookup on the previous owner.
- (-) The migration state is in coordinator memory. If the coordinator restarts mid-migration the fallback ring is lost until `POST /rebalance` is called.
- (-) The cluster still has no leader election: a dead shard leader pauses the migration of its keys.
- (-) A write racing with the move of the same key can lose to the old stamp only through LWW, which is the intended rule (ADR-0012).

## Evidence
`scripts/local_demo.py` (join and leave with all keys readable and none duplicated) and `scripts/autoscale_demo.py` (shard sizes before, after, and at the end).

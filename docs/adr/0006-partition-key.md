# ADR-0006: Partition key strategy - hash `table/pk`, the whole key, no sort key yet
- Status: accepted (M2)

## Context
The coordinator must decide which shard owns a record. YCSB generates keys like `user6284781860667377211` and picks them
with a Zipfian distribution (some keys are much hotter than others).

## Options considered
| Option | For | Against |
|---|---|---|
| **Hash `table/pk`** ✔ | Simple. Hot keys are still spread, because neighbours in key order land on different shards. Two tables with the same pk do not collide | Range scans (all keys from A to B) would have to ask every shard |
| Hash only `pk` | Slightly shorter | Same pk in two tables lands on the same shard and collides inside the shard's map |
| Range partitioning (A-M, N-Z) | Cheap range scans | Needs split/merge logic; sequential ids all hit one shard; YCSB would show a hot shard |
| Compound key (partition key + sort key) | Real range queries inside one partition | Optional in the task; more API and storage design. Not needed for the baseline |

## Decision
`ring key = "<table>/<pk>"`, hashed as in ADR-0005. The shard stores the same string as its map key, so it needs no
knowledge of tables. The optional compound key is **not built**. When added later, only the partition key part is hashed
and the sort key orders records inside the shard.

## Consequences
- (+) READ, UPDATE, DELETE and EXISTS touch exactly one shard. One hop from the coordinator.
- (+) A shard can be rebalanced by looking only at its keys (`/keys`), no table metadata needed.
- (-) A single extremely hot key still lives on one shard. Sharding does not fix that, replication or caching would (M3).

## Revisit when
We need range queries, or a workload with a dominant hot key.

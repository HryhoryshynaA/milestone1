# ADR-0009: Log structure and ordering guarantees - one append-only file per replica, offset = version
- Status: accepted (M3)

## Context
The leader must record each write as an event that followers can replay in the same order. We need a version per key to
decide which answer of a quorum read is newest, and a durable place so a restart loses nothing.

## Options considered
| Option | Verdict |
|---|---|
| Kafka / RabbitMQ | no: extra service, see ADR-0008 |
| Log file on S3 | no: S3 has no append, and instances have no IAM role to write to it |
| **Append-only file on each replica's disk** ✔ | works with what we have. Each replica keeps its own copy |

## Decision
- **One log per shard.** Each entry is one JSON line: `{"o": offset, "k": "table/pk", "v": base64 value or null}`. `null` means delete.
- **Offsets** are consecutive integers 1, 2, 3, ... assigned by the leader while it holds a lock, so writes of one shard have one total order.
  Different shards have independent logs and no order between them.
- **Version of a key = offset of the entry that last changed it.** A delete keeps a tombstone with its offset, so a quorum read
  can tell "deleted at version 9" from "older value at version 4". The coordinator returns the highest version.
- **Durability:** the leader writes the line and calls `fsync` before it counts the write. A follower does `fsync` once per received batch before it acknowledges.
  Environment variable `FSYNC=0` turns it off for experiments only.
- **Recovery:** on start a replica reads its file and rebuilds the key map. A half-written last line (crash) is cut off.
  Containers keep the file in a mounted host folder, so it survives container restarts and redeploys.
- **Delivery guarantees:** entries reach followers in offset order, exactly once in effect (duplicates are skipped by offset, gaps are refused).
- The log is kept forever. No compaction.

## Consequences
- (+) Simple to explain and to check: two replicas are equal if their `applied` offsets are equal.
- (+) Idempotent apply makes resending always safe.
- (-) One lock per shard serialises writes, and `fsync` inside it limits write throughput per shard. The benchmark shows how much.
- (-) The log and the memory grow without bound. Fine for a benchmark, not for production.
- (-) Offsets are only comparable inside one shard. That is enough, because all replicas of a key belong to one shard.

## Evidence
`tests/test_replica.py`: state is rebuilt from the file, a half-written last line is cut off, offsets stay consecutive.
Demo: a restarted leader replayed 655 entries from its file and every committed key was still readable.

## Revisit when
The log gets too big (add snapshots and compaction), or two writers must be allowed (conflict resolution, next milestone).

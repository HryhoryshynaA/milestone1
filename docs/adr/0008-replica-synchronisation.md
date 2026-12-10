# ADR-0008: Replica synchronisation mechanism - leader pushes its log, starting from where each follower is
- Status: accepted (M3)

## Context
Followers must get every write in order, keep up under load, and after a restart receive only what they missed.
The leader must know when W replicas hold an entry (ADR-0007).

## Options considered
| Option | For | Against |
|---|---|---|
| Followers poll the leader (pull) | Simple | Extra latency of the poll interval on every write, or long polling |
| Message broker (Kafka, RabbitMQ) | The textbook answer | One more service to run, pay for and secure. Private subnets have no internet, the sandbox forbids IAM roles |
| **Leader-driven push from the follower's offset** ✔ | No new service. Catch-up and normal replication are the same code path | Leader keeps one sender thread per follower |

## Decision
- The leader has one **sender thread per follower**. Its loop: ask the follower for its `applied` offset (`GET /status`),
  then repeatedly send `POST /append` with the entries after that offset (up to 500 per batch), and use the offset in the reply as the new position.
- A follower applies an entry only if it is exactly the next offset. Entries it already has are skipped, a gap stops the batch.
  It replies with its `applied` offset, so the leader resends from the right place.
- **Restart:** a follower rebuilds its state from its own log file, then the leader's sender learns its offset and sends only the missing range.
- **Commit:** a write is acknowledged to the client when the leader and at least W-1 followers report an offset at or above it
  (leader waits at most 5 s, then answers 503).
- **Discovery:** replicas register at the coordinator every 3 s. The leader asks the coordinator for the replicas of its shard every second and starts a sender for each new follower. No fixed IP addresses are needed in the IaC.

## Consequences
- (+) Same mechanism for the fast path (new write), a slow follower and a restarted follower.
- (+) Batching happens by itself: while a batch is in flight, new entries wait and go in the next batch.
- (-) A slow follower never blocks the leader, but if fewer than W-1 followers are reachable, writes return 503.
- (-) Leader state is the truth. There is no election and no handling of two leaders.

## Evidence
Demo: a follower was stopped, 300 more writes were made, the follower was started again. It rebuilt its own log from disk and then received exactly
the **156** entries it had missed (its log had 655 entries in total), not the whole log.

## Revisit when
We need automatic leader election (Raft style terms), or log compaction.

# ADR-0012: Record versioning and Last-Write-Wins conflict resolution
- Status: accepted (M4)

## Context
Until M3 the only version was the log offset (ADR-0009), which orders writes by *arrival* at the leader.
That is not enough when a write is delayed or replayed: a retry of an old PUT that arrives late would overwrite a newer value,
and the rebalance (copy a key to another shard, then delete it) could overwrite a write that reached the new shard first.
Two writers can disagree, so we need a rule for who wins.

## Options considered
| Option | Verdict |
|---|---|
| Vector clocks | no: they detect *concurrent* versions, which only exist with several writers per key (leaderless or multi-leader). We have one leader per shard, so there is nothing to detect, and the client would have to merge siblings |
| Log offset only (status quo) | no: ignores when the write was made, cannot reject a late duplicate |
| **Timestamp + writer id, Last-Write-Wins** ✔ | one comparison at the leader, no extra round trip, deterministic |
| Custom merge / client-side resolution (optional task) | not done. The hook exists: the response tells the client if its write lost (`X-Write-Applied: false`) |

## Decision
- **Version stamp = (timestamp, writer).** Timestamp is microseconds since the epoch, writer is a string. They are stored in every log entry (`"t"`, `"w"`), so they survive restarts and are copied to followers with the log. Old M3 log lines without them count as `(0, "")`.
- **Who sets it:** the coordinator, on every write, from a clock that never goes backwards (`max(now, last + 1)`). The writer id is `WRITER_ID` (default `coord-1`). A client *may* send `X-Timestamp` / `X-Writer` itself (needed for retries, replays and for the demo).
- **LWW rule, applied by the leader under its write lock:** a write is applied only if `(timestamp, writer)` is **>=** the stamp already stored for that key. Ties on timestamp are decided by the writer id, so every replica of the system agrees. Deletes are writes: a tombstone keeps its stamp, so an older PUT cannot bring a deleted key back, and an older DELETE cannot remove a newer value.
- **A losing write is not an error.** The leader answers `200` with `X-Write-Applied: false`; nothing is appended to the log, so followers never see it. The counter `kv_lww_discarded_total` and a `lww_discarded` log line record it. Existing rules still come first: `POST` on an existing key is `409`, `DELETE` on a missing key is `404`.
- **Reads** return `X-Timestamp` and `X-Version`. A quorum read picks the answer with the highest `(timestamp, offset)`.
- **Rebalance** copies a key together with its original stamp. If a newer write already reached the new shard, LWW drops the moved copy.

## Consequences
- (+) Late, duplicated or replayed writes cannot overwrite newer data (`tests/test_lww.py`, `scripts/conflict_demo.sh`).
- (+) The rebalance race noted in M3 ("does not handle writes that race with it") is reduced: the moved copy can no longer win over a newer write.
- (-) **LWW silently loses updates by design.** Two clients writing at almost the same time: one value disappears, even though both got `200`. Clients that care must read `X-Write-Applied`.
- (-) **It trusts clocks.** With one coordinator there is one clock, so no skew today. With several coordinators or clients with wrong clocks, a "later" write can lose. NTP on the instances is assumed.
- (-) **A client that sends a timestamp far in the future wins every conflict on that key for as long as the timestamp is ahead.** Any client able to reach the coordinator can do this (the coordinator has no authentication). The MCP server never sends a timestamp, so an agent cannot.
- (-) A write that wins on the leader but is later not acknowledged (503) is still in the leader's log. This is the old "uncommitted write" limit of ADR-0007, not new.

## Evidence
`tests/test_lww.py` (6 tests: newer wins, older loses, tie-break, delete tombstone, stale delete, restart). `scripts/conflict_demo.sh` against a running cluster.

## Revisit when
There is more than one coordinator, or leader election lets two nodes accept writes (then vector clocks or a hybrid logical clock become necessary).

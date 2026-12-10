# Milestone 3 - Durability with replication (in containers)

This folder is the whole project (M1 + M2 + M3). New or changed files compared with M2 are marked.

## What changed
| File | Change | Task |
|---|---|---|
| `app/replica.py` | NEW. A replica: leader (writes, log, fan-out, commit at W) or follower (applies the log). Replaces `shard.py` | 1, 2, 3 |
| `app/coordinator.py` | CHANGED. Writes go to the shard leader, reads are quorum reads (R replicas, newest version wins), replicas register at `/replicas` | 3, 4 |
| `app/common.py` | CHANGED. Shared HTTP client with keep-alive, `X-Version` header support | |
| `Dockerfile`, `.dockerignore` | NEW. One image for coordinator and replica | containers |
| `infra/cfn/app-dynamic.yaml` | CHANGED. Docker, 3 storage nodes x 2 replicas, `ReadQuorum` / `WriteQuorum` parameters | 1, 4 |
| `scripts/deploy.sh` | CHANGED (`app`). Builds the image, ships it through S3 | containers |
| `scripts/local_demo.py` (`local-demo.sh` calls it) | NEW. 8 end-to-end checks incl. failures | 2, 3, 4 |
| `tests/test_replica.py` | NEW. Log recovery tests | 2 |
| `.github/workflows/deploy.yml` | CHANGED. Builds the image, passes R and W | |
| `docs/adr/0007..0010` | NEW. N/W/R, sync mechanism, log and ordering, containers | ADRs |
| `docs/m3/benchmark.md` | NEW. Template: M3 against the M2 baseline | 6 |
| `docs/api/openapi.yaml` | CHANGED. `/replicas`, `X-Version`, quorum read | |
| Task 5 (Merkle trees) | NOT DONE (it was optional) | |

## The design in one picture
```
client -> coordinator (ring picks the shard)
            writes -> leader of the shard -> log file (fsync) -> sender threads -> followers (log file, fsync)
                                              commit when leader + 1 follower have it (W=2)
            reads  -> 2 of 3 replicas, rotating -> newest version wins (R=2)

node1: a1 (leader of shard-a)   b3        node2: a2   b1 (leader of shard-b)   node3: a3   b2
```

## Try it locally (no AWS, no Docker)
```bash
python3 -m unittest discover -s tests -v
bash scripts/local-demo.sh
```

## Deploy (Docker Desktop must be running on your Mac)
```bash
bash scripts/deploy.sh network      # no change since M2
bash scripts/deploy.sh artifacts
ALLOWED_CIDR=<my ip>/32 KEY_NAME=vockey ENABLE_LOADGEN=true bash scripts/deploy.sh app
COORD_URL=<CoordinatorUrl> bash scripts/smoke.sh
curl <CoordinatorUrl>/shards        # 2 shards, 3 replicas each, equal "applied"
```
Cost: 5 instances (coordinator, 3 nodes, load generator), roughly 0.08 to 0.10 USD per hour. Tear down after each session: `bash scripts/teardown.sh app`.

## Status
| Task | State |
|---|---|
| 1 replica sets | done, tested locally |
| 2 leader log, order, versions | done, tested locally (unit tests + demo) |
| 3 followers, offsets, balanced reads, restart resync | done, tested locally |
| 4 quorum reads, R + W > N | done, tested locally; unsafe R/W refused |
| 5 anti-entropy (optional) | not done |
| 6 YCSB vs M2 | **not run yet**: fill `docs/m3/benchmark.md` |
| Containers on AWS | image and template written, `cfn-lint` clean, **not run on AWS or with Docker yet** |

## Known limits (say them at the defense)
- No automatic leader election: if a leader is down, writes to its shard fail until it is back. Reads keep working.
- A read can return a write that the leader has not committed yet.
- The log is never compacted, and one lock per shard serialises writes.
- Rebalancing still stops the coordinator while it runs, and does not handle writes that race with it.
- Docker installs from the Amazon Linux repositories through the S3 endpoint. If the private nodes cannot reach them, enable NAT for the first boot.

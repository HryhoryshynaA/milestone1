# Milestone 2 - Sharding the load

## Map of files
| File | Responsible for |
|---|---|
| `docs/api/openapi.yaml` | Task 1: the API |
| `app/coordinator.py` | Tasks 2-4: tables, routing of writes and reads, shard registry, rebalancing |
| `app/ring.py` | Task 3: consistent hash ring with virtual nodes |
| `app/shard.py` | A shard: in-memory store, registers itself with the coordinator |
| `app/common.py` | Small HTTP helpers (standard library only) |
| `tests/test_ring.py`, `tests/measure_ring.py` | Ring unit tests, and the vnode numbers used in ADR-0005 |
| `scripts/local-demo.sh`, `scripts/smoke.sh` | Run everything locally / check a running coordinator |
| `infra/cfn/artifacts-static.yaml` | Task 5: bucket for the app tarball (static, retained) |
| `infra/cfn/app-dynamic.yaml` | Task 5: coordinator + 2 shards (+ optional loadgen), dynamic stack |
| `infra/cfn/network-static.yaml` | M1 template with ONE new rule: SSH (port 22) in the public NACL |
| `scripts/deploy.sh`, `scripts/teardown.sh` | Extended with `artifacts` and `app` |
| `.github/workflows/deploy.yml` | Task 6: test, deploy infra, deploy app |
| `benchmark/run-ycsb.sh`, `docs/m2/benchmark.md` | Task 7 |
| `docs/adr/0004..0006` | API protocol, hash and vnodes, partition key |

## Try it locally (no AWS needed)
```bash
python3 -m unittest discover -s tests -v
bash scripts/local-demo.sh
```

## Deploy
```bash
./scripts/deploy.sh network      # re-applies M1 template (adds the SSH rule)
./scripts/deploy.sh artifacts
ALLOWED_CIDR=<my ip>/32 KEY_NAME=vockey ENABLE_LOADGEN=true ./scripts/deploy.sh app
COORD_URL=<CoordinatorUrl output> ./scripts/smoke.sh
```

## Status
| Task | State |
|---|---|
| 1 API | done (OpenAPI) |
| 2 coordinator single-node ops | done, smoke test passes locally |
| 3 shard writes + dynamic shards | done, ring tested, rebalance tested locally (join and leave, no keys lost) |
| 4 shard reads | done (same routing) |
| 5 IaC | written, `cfn-lint` clean, **not yet deployed to the sandbox** |
| 6 CI/CD | written, **not yet run** |
| 7 YCSB | script written, **not yet run** |

## Known limits (say them at the defense)
- Data lives in memory: restart a shard and its keys are gone. Durability and replication are M3 topics.
- Rebalance is stop-the-world on the coordinator, and a write that races with it may land on the old shard.
- Instances have no IAM role (sandbox), so code is fetched with a pre-signed URL that expires with the lab session.
- The network stack's public NACL gets one more inbound rule (now 5 inbound, limit 20, see `06-quotas.md`).

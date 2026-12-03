# Task 7 - YCSB baseline (sharded store, 2 shards)

Fill this in after you run the benchmark. These numbers are the baseline for M3 and M5, so keep the setup fixed.

## Setup (write down EVERYTHING that could change the numbers)
| Item | Value |
|---|---|
| Date / region | |
| Git commit (`Version` tag on the instances) | |
| Coordinator / shards / loadgen instance types | t3.micro / t3.micro x2 / t3.small (defaults) |
| YCSB version, binding | 0.17.0, `rest` |
| recordcount / operationcount / threads | 10000 / 20000 / 16 (script defaults) |
| Record size | 1 field x 100 bytes |
| Run from | loadgen inside the VPC (not over the internet) |
| `VNODES` | 128 |

## Results
| Workload | Mix | Throughput (ops/s) | READ avg / p95 / p99 (us) | UPDATE avg / p95 / p99 (us) | Errors |
|---|---|---:|---|---|---|
| load | 100% insert | 1320.44 | n/a | 13954 / 27727 / 45087 *(INSERT)* | 4929 (`BAD_REQUEST`) |
| A | 50% read, 50% update | 1217.51 | 14955 / 28255 / 99519 | 15085 / 30463 / 86591 | 7229 (6636 `BAD_REQUEST`, 593 `ERROR`) |
| B | 95% read, 5% update | 1824.65 | 8639 / 17919 / 27295 | 7881 / 16671 / 23599 | 969 (963 `BAD_REQUEST`, 6 `ERROR`) |
| C | 100% read | 1962.71 | 7701 / 14431 / 21103 | n/a | 0 |

Key counts per shard after the run (`GET /shards`): shard-a = 7051, shard-b = 7312

## How I ran it
```bash
ENABLE_LOADGEN=true KEY_NAME=vockey ALLOWED_CIDR=<my ip>/32 ./scripts/deploy.sh app
ssh -i labsuser.pem ec2-user@<LoadGenPublicIp>
# copy benchmark/run-ycsb.sh there, then:
COORD=<CoordinatorPrivateUrl> ./run-ycsb.sh
```

## Notes to check before trusting the numbers
- Run each workload twice and compare. Large differences mean noise (burstable t3 CPU credits!). Record both.
- If the Errors column is not 0, the YCSB REST binding is rejecting a status code. Check `run-*.txt` for `Return=`.
- Tear the app stack down afterwards (`./scripts/teardown.sh app`). The Lab's spend display is not real time.

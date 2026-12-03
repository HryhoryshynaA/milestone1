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
| load | 100% insert | | | n/a | |
| A | 50% read, 50% update | | | | |
| B | 95% read, 5% update | | | | |
| C | 100% read | | | | |

Key counts per shard after the run (`GET /shards`): shard-a = ____, shard-b = ____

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

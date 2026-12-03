# Milestone 1

## Map of files
| File | Responsible for |
|---|---|
| `openspec/changes/m1-infrastructure-setup/proposal.md` | WHAT we build and why; requirements + testable scenarios|
| `docs/adr/0001-iac-tool.md` | WHY CloudFormation |
| `docs/adr/0002-stack-layout.md` | WHY three stacks |
| `docs/adr/0003-cidr-scheme.md` | WHY 10.42.0.0/16 and how subnets are numbered |
| `infra/cfn/network-static.yaml` | The network: VPC, 2 public + 2 private subnets, IGW, routes, NACLs, SG, S3 endpoint, optional NAT |
| `infra/cfn/iam-readonly.yaml` | The view-only policy and the assumable role |
| `scripts/deploy.sh` | Create/update a stack (`network` or `iam`) |
| `scripts/teardown.sh` | Delete the network stack |
| `scripts/verify.sh` | Check the LIVE stack against the spec scenarios |
| `docs/m1/01-labrole-dissection.md` | Tasks 1–3 |
| `docs/m1/06-quotas.md` | Task 6: quotas|
| `docs/m1/07-budget.md` | Task 7: monthly budget (2 shards) vs credit ceiling |
| `docs/m1/08-recreatability.md` | Task 8: teardown + rebuild timings, what broke |

## Important

1. **The lab terminal's role (`runserver`)** — an EC2 instance profile. Used to run the terminal; it has **no CloudFormation
   permissions** (`validate-template` → implicit deny). Don't deploy with it.
2. **The lab credentials**

## Verify it
```bash
./scripts/verify.sh   # public→IGW, private has no IGW, 4 subnets, no overlap — all on the live stack
```
IAM stack (task 3, **expected to fail** in the sandbox — keep the error as evidence):
```bash
TRUSTED_ACCOUNT_ID=<12 digits> ./scripts/deploy.sh iam
```

## Tear down
```bash
./scripts/teardown.sh
```

## Status (2026-11-13)
| Task | State |
|---|---|
| 1 LabRole dissection | done: two principals (`runserver`, `voclabs`), implicit vs explicit denies, simulator + direct probes (`01-…`); M2 implications in §7 |
| 2, 3 IAM policy + role as IaC | written, `cfn-lint` + `validate-template` OK; **deploy refused**: `iam:CreatePolicy` and `iam:CreateRole` implicitly denied (stack event + direct probes) |
| 4, 5 network stack | **deployed and verified** — 8/8 PASS, twice (first create and after rebuild) |
| 6 quotas | measured for VPC, Lambda, API Gateway, ELB, DynamoDB; **EC2 vCPU and Elastic IP rows still to fetch** (command in `06-…`) |
| 7 budget | done for the **$20** ceiling |
| 8 recreatability | done: delete 33 s + create 68 s ≈ 101 s, verified, new VPC id |

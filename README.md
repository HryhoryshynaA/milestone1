# KV Capstone 

Cloud Architectures (SE470) capstone. **Current milestone: M1 — Infrastructure setup.**

## Map of files
| File | Responsible for |
|---|---|
| `openspec/changes/m1-infrastructure-setup/proposal.md` | WHAT we build and why; requirements + testable scenarios; task checklist (written before code) |
| `docs/adr/0001-iac-tool.md` | WHY CloudFormation (vs Terraform / CDK / scripts / console) |
| `docs/adr/0002-stack-layout.md` | WHY three stacks (network-static, iam-readonly, later app-dynamic) |
| `docs/adr/0003-cidr-scheme.md` | WHY 10.42.0.0/16 and how subnets are numbered |
| `infra/cfn/network-static.yaml` | The network: VPC, 2 public + 2 private subnets, IGW, routes, NACLs, SG, S3 endpoint, optional NAT |
| `infra/cfn/iam-readonly.yaml` | The view-only policy and the assumable role (delivered as code; sandbox refuses it) |
| `scripts/deploy.sh` | Create/update a stack (`network` or `iam`) |
| `scripts/teardown.sh` | Delete the network stack |
| `scripts/verify.sh` | Check the LIVE stack against the spec scenarios |
| `docs/m1/01-labrole-dissection.md` | Tasks 1–3: what LabRole can/can't do and how I found out; the IAM policy/role explained |
| `docs/m1/06-quotas.md` | Task 6: quotas that can limit Milestone 2 |
| `docs/m1/07-budget.md` | Task 7: monthly budget (2 shards) vs credit ceiling |
| `docs/m1/08-recreatability.md` | Task 8: teardown + rebuild timings, what broke |

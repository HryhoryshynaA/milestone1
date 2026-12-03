# Task 6 — Service quotas that can limit Milestone 2

Measured as `voclabs` in **us-east-1**, 2026-11-13, with `aws service-quotas list-service-quotas --service-code <svc>`
(applied values)

| # | Quota | Why it can bite M2 | Measured | Adj. | Verdict |
|---|---|---|---:|---|---|
| 3 | Elastic IPs per Region (EC2) | NAT needs one; each costs $0.005/h | 5 | yes | ok |
| 3b | Elastic IP addresses per NAT gateway (VPC) | one NAT per AZ design | 2 | yes | ok |
| 4 | NAT gateways per Availability Zone | NAT-per-AZ design | 5 | yes | ok |
| 5 | VPCs per Region / Internet gateways per Region | rebuild tests: a failed attempt can leave a VPC; the default VPC already uses one | 5 / 5 | yes / yes | **watch** (default VPC + mine = 2 of 5) |
| 6 | Security groups per Region / rules per SG / SGs per ENI | one SG per shard + references | 2 500 / 60 / 5 | yes | ok |
| 6b | Rules per network ACL / NACLs per VPC | I add rules per port | 20 / 200 | yes | ok (my public NACL uses 4 inbound + 1 outbound) |
| 6c | Subnets per VPC / routes per route table | more AZs, data tier | 200 / 500 | yes | ok |
| 7 | Lambda concurrent executions | per-request fan-out to shards; a serverless store lives or dies here | 1 000 | yes | ok for benchmark scale |
| 7b | Lambda function timeout / sync payload | long scans, big values | 900 s / 6 MB | no | design constraint (values > 6 MB don't fit a sync call) |
| 8 | API Gateway throttle rate (account) | the benchmark hits this first | 10 000 req/s | yes | ok |
| 8b | API Gateway regional APIs / routes per HTTP API / stages per API | — | 600 / 300 / 10 | no / yes / yes | ok |
| 9 | Application Load Balancers per Region / targets per ALB | entry point | 50 / 1 000 | yes | ok |
| 10 | DynamoDB tables per Region / account-level throughput (provisioned) | shard map / membership table | 2 500 / 80 000 RCU+WCU | yes | ok |
| 11 | **Lab budget** (not a quota, but a hard stop) | see `07-budget.md` | **$20** | no | **binding constraint** |

## Observations
1. **The measured values are standard AWS defaults.** I do not see the quota cuts the lecturer described (his autoscaling demo
   broke when an account quota was reduced the day before). Caveat: Service Quotas lists *account* quotas only; Academy can
   restrict things through policies that never show up here (row 2) — so "quota looks fine" ≠ "I can do it". Prove by trying.
2. **Ranking of what will actually limit M2:** (1) the **$20 budget** — it binds long before any quota above;
   (2) unverified Academy caps on compute and the **IAM role problem** from `01-…` §7 (Lambda/EC2 need a role I cannot create);
   (3) the **5-VPC limit** if failed attempts are left behind; (4) Lambda's 6 MB sync payload as a hard design bound on value size.
3. **Mitigations:** run only while working and tear down (budget);
   at once (VPC count); keep one NAT, not one per AZ; request increases early for adjustable quotas (can take days).
4. **Method note:** the first run used `| head -40`, which cut the EC2 list (it is dominated by API request-bucket rate limits and
   dedicated-host quotas) — that is why rows 1 and 3 are missing. Fetch them directly:

```bash
aws service-quotas list-service-quotas --service-code ec2 \
  --query "Quotas[?contains(QuotaName,'Running On-Demand Standard') || contains(QuotaName,'Elastic IP')].[QuotaName,Value,Adjustable]" --output text
```

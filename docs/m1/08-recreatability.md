# Task 8 — Proof of recreatability

Procedure (time each phase, e.g. with `time`):
```bash
time ./scripts/teardown.sh          # 1. delete the whole stack
time ./scripts/deploy.sh network    # 2. recreate from the template ONLY
./scripts/verify.sh                 # 3. assert the spec scenarios on the live stack
aws cloudformation describe-stack-events --stack-name kv-network-static \
  --query "StackEvents[?contains(ResourceStatus,'FAILED')].[Timestamp,LogicalResourceId,ResourceStatusReason]" --output text
```

## Results (timed runs)
| Attempt | Delete (s) | Create (s) | Verify | Total (s) | Notes |
|---|---:|---:|---|---:|---|
| 1 (first create, untimed) | — | not timed | 8/8 PASS | — | created at first attempt |
| 2 (timed teardown + rebuild) | 33 | 68 | 8/8 PASS | **≈101** (delete + create; verify not timed) | new VPC id after rebuild (`vpc-07d6…` → `vpc-0f54…`): a real recreation, not a no-op |
| 3 (optional: `EnableNatGateway=true`) | — | — | — | — | **not run** (optional; NAT would add roughly a minute or two and ~$0.05/h) |

## What broke (real incidents from my first session, 2026-11-13)
| # | Symptom | Root cause | Fix | Lesson |
|---|---|---|---|---|
| 1 | `validate-template` → AccessDenied (implicit) | I was running as the terminal's instance role `runserver`, which has no CloudFormation rights | exported the lab credentials (`voclabs`) | check `get-caller-identity` **before** anything; `deploy.sh` now prints "acting as …" |
| 2 | `get-role LabRole` / `get-role runserver` → `NoSuchEntity` | I assumed a role name; `LabRole` does not exist in this account and `runserver` lives in another | looked up the real principal from the ARN | never hard-code the role name; read it from the ARN |
| 3 | IAM stack: `CREATE_FAILED` → `ROLLBACK_COMPLETE` | `iam:CreatePolicy` is implicitly denied (expected — see `01-…` §6) | none possible; kept as evidence | this is why IAM is a separate stack |
| 4 | Re-running the deploy → `ValidationError: … is in ROLLBACK_COMPLETE state and can not be updated` | a stack whose *first* create failed can only be deleted, not updated | `delete-stack`; **`deploy.sh` now deletes a `ROLLBACK_COMPLETE` stack itself (printing the failed events first so evidence is not lost)** | also: re-running with `tee` overwrote my evidence file — save evidence under a new name per attempt |

After the incidents above, the timed run (`real 0m32.9s` delete, `real 1m8.4s` create) had **no failures**.
The **network stack itself created successfully on the very first attempt** (no timing recorded then) and passed all 8 `verify.sh` checks.

## Watch-list — *predictions, not results* (delete the ones that did not happen to you)
- Wrong region (only us-east-1 / us-west-2 work) → AccessDenied on every call.
- Expired Learner Lab credentials mid-run (session timer) → `ExpiredToken`.
- `AWS::EC2::Subnet` AZ selection: `Fn::GetAZs` order differs per account; fine here because I select by index, but an AZ without capacity can fail.
- EIP / NAT: EIP quota, or NAT still `deleting` when the VPC delete starts → `DELETE_FAILED` with "dependency violation" (rerun delete).
- Leftover resources created by hand in the VPC (ENIs, extra SGs) block stack delete — the reason the rule is "never click in a stack-owned VPC".

## Why it is *actually* recreatable (explain, don't just show timings)
- Declarative template; no manual step between delete and create (the script is the only entry point).
- No retained/stateful resources in the stack (no buckets, no data) → idempotent under delete/create (the lecture's warning: not every resource is idempotent — buckets are the classic one).
- All names and addresses derive from parameters (`ProjectName`, `EnvironmentName`, `VpcCidr` → `Fn::Cidr`).
- Verification is **executable**, asserted against the live stack, not eyeballed.

## Evidence of a real rebuild
The stack was deleted and recreated from the template with no manual step; the second `verify.sh` printed 8/8 PASS and a **different VPC id** than the first one,
and the same four CIDRs (`10.42.0.0/24`, `10.42.1.0/24`, `10.42.16.0/24`, `10.42.17.0/24`) — proof that addressing is derived from the template, not from leftovers.

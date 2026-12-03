# Task 1 (+2, +3) — Dissecting the sandbox role (task says "LabRole"; in this sandbox the working role is `voclabs`)

> Rule for the defense: for every claim write **what** it is and **how I found out**.
> Evidence below comes from my sandbox session of 2026-11-13 (emails redacted).

## 1. How I found out — four independent methods
| # | Method | What it proves | Command / place |
|---|---|---|---|
| A | CLI identity | which principal I am (`assumed-role/<RoleName>/...`) | `aws sts get-caller-identity` |
| B | Read the role's policies | what is *written* (attached + inline JSON) | `aws iam get-role --role-name $ROLE`, `aws iam list-attached-role-policies --role-name $ROLE`, `aws iam get-policy-version …` — may itself be denied: that is a finding |
| C | **Policy Simulator** (console or `simulate-principal-policy`) | what the *evaluation engine decides*: `allowed` / `implicitDeny` / `explicitDeny` per action | https://policysim.aws.amazon.com (pick LabRole, tick `iam:CreateRole`, `iam:CreatePolicy`, `ec2:CreateVpc` …) or `aws iam simulate-principal-policy --policy-source-arn <LabRole ARN> --action-names iam:CreateRole iam:CreatePolicy ec2:CreateVpc` |
| D | Negative probe | what really happens when I try; the error text tells **why** | `aws iam create-policy --policy-name kv-probe --policy-document file://p.json` (delete it if it unexpectedly succeeds) |
| E | Deploy the real IaC | that CloudFormation hits the same wall | `TRUSTED_ACCOUNT_ID=<id> ./scripts/deploy.sh iam`, then `aws cloudformation describe-stack-events --stack-name kv-iam-readonly` |

Why more than one: reading policy JSON (B) shows intent but not the final decision — Service Control
Policies, permission boundaries and session policies can sit *above* it and are invisible to B. C and D
see the outcome. (Evaluation model, as corrected after lecture: an explicit Deny always wins;
identity-policy and resource-policy allows combine as a union; SCPs / permission boundaries / session
policies are **ceilings** — an intersection.)

AccessDenied wording is evidence:
| Message says | Meaning |
|---|---|
| "…because **no identity-based policy allows** the iam:CreateRole action" | **implicit** deny — nobody granted it |
| "…with an **explicit deny** in an identity-based policy / service control policy" | **explicit** deny — someone forbade it; cannot be overridden by any allow |

## 2. What it is — two principals in two accounts
| | Terminal role | Lab credentials (what I deploy with) |
|---|---|---|
| ARN | `…:assumed-role/runserver/i-0429…` | `…:assumed-role/voclabs/user…=<redacted>` |
| Account | …0740 | …8650 |
| Source | EC2 **instance profile** of the lab terminal (`UserId = AROA…:i-…`, session name = instance id) | *AWS Details → AWS CLI → Show* |
| Found by | method A | method A |

What I learned and **how**:
1. **The terminal runs on EC2 and uses `runserver`; it cannot use CloudFormation.** Method D: `validate-template` → `AccessDenied … no identity-based policy allows the cloudformation:ValidateTemplate action` → **implicit deny**. `runserver` exists to run the terminal, not to build infrastructure.
2. **Infrastructure is built with `voclabs` in a *different* account.** After exporting the lab credentials, `validate-template` succeeded for both templates.
3. **There is no role named `LabRole` in my account.** Method B: `get-role --role-name LabRole` → `NoSuchEntity`. The task text says "LabRole"; in this sandbox the equivalent working principal is **`voclabs`**. (Likewise `get-role runserver` under `voclabs` → `NoSuchEntity`: it lives in the other account.)
4. **I cannot read my own role's policies.** Method B: `get-role --role-name voclabs` → `AccessDenied … iam:GetRole on resource: role voclabs **with an explicit deny in an identity-based policy**`. Explicit deny = someone forbade it on purpose; no allow can override it. So the policy JSON stays hidden and I rely on methods C, D, E (outcomes) instead.
5. The default VPC `172.31.0.0/16` exists in the account (`describe-vpcs` works) — the reason ADR-0003 avoids that range.

## 3. What `voclabs` allows / denies (measured)
| Action | Decision | Method | Wording |
|---|---|---|---|
| `ec2:CreateVpc` | **allowed** | C (simulator) | — then proved for real by deploying the network stack (E) |
| `ec2:CreateNatGateway` | **allowed** | C | (not exercised yet) |
| `cloudformation:CreateStack` | **allowed** | C | proved by `kv-network-static` creating successfully |
| `iam:CreatePolicy` | **implicitDeny** | C **and** D (real call) | "…because no identity-based policy allows the iam:CreatePolicy action" |
| `iam:CreateRole` | **implicitDeny** | C **and** D (`aws iam create-role` on `kv-probe-role`) | "…because no identity-based policy allows the iam:CreateRole action" |
| `iam:GetRole` (on `voclabs`) | **explicit deny** | B | "…with an explicit deny in an identity-based policy" |
| `iam:AttachRolePolicy` | **implicitDeny** | C | — |
| `iam:PassRole` | **implicitDeny** (see caveat) | C | simulated against `*`, **no specific role ARN** — an allow scoped to one role would not match. Not proof that *no* role can be passed |
| `ec2:CreateSubnet`, `ec2:CreateVpcEndpoint` | **allowed** | C | subnets proved by the stack; endpoint is in the stack too |
| `ec2:RunInstances` | **allowed** | C | instance-type / vCPU caps (if any) are not visible to the simulator |
| `lambda:CreateFunction` | **allowed** | C | but a function needs an execution role → see §7 |
| `dynamodb:CreateTable`, `s3:CreateBucket` | **allowed** | C | — |
| `elasticloadbalancing:CreateLoadBalancer` | **allowed** | C | — |

Caveat to state at the defense: the simulator evaluates *identity policies*; `allowed` there is a strong hint, **not proof** — proof is the real call (E). That is why C and D/E are both shown, and why the two agreeing (CreatePolicy: implicit in C, implicit in D) is meaningful.

Implicit vs explicit in one line: *implicit* = nobody granted it (could be granted); *explicit* = someone forbade it (cannot be overridden).

## 4. Task 2 — the view-only policy (IaC: `infra/cfn/iam-readonly.yaml`, `ReadOnlyPolicy`)
What it would do once attached:
- **Allow** only `Describe*`, `List*`, selected `Get*` metadata calls (EC2/ELB/CloudFormation/CloudWatch/Logs/Lambda config/DynamoDB table metadata/S3 bucket metadata/IAM read/Service Quotas). No `Create*`, `Put*`, `Update*`, `Delete*`, `Run*`, `Attach*`.
- **Why not `Get*` everywhere or AWS's `ReadOnlyAccess`:** many `Get*`/`Describe*` calls *read data or secrets* — `secretsmanager:GetSecretValue`, `ssm:GetParameter` (decrypted), `s3:GetObject`, `dynamodb:GetItem/Scan`, `ec2:DescribeInstanceAttribute` (returns user-data). "View resources" ≠ "read the data inside them".
- **Explicit Deny** on exactly those, so even if the principal later receives a broader allow from another policy, the deny still wins.
- `Resource: "*"` is deliberate: Describe/List actions mostly cannot be resource-scoped.

## 5. Task 3 — the assumable role (`ReadOnlyRole`)
- **Trust policy**: principals of account `TrustedAccountId` may `sts:AssumeRole`, **only with MFA** (`aws:MultiFactorAuthPresent=true`) by default; 1-hour max session.
- **Two-sided trust**: the role's trust policy lets the principal in, but the principal's *own* identity policy must also allow `sts:AssumeRole` on this role. Missing either side → AccessDenied.
- A role is not a permanent identity: you *take it on temporarily* and get short-lived credentials ("a role is something we take on for a period of time").

## 6. Why the sandbox refuses tasks 2–3 (measured, method E)
`TRUSTED_ACCOUNT_ID=<acct> ./scripts/deploy.sh iam` → stack `kv-iam-readonly` → `CREATE_FAILED` → automatic **rollback** → `ROLLBACK_COMPLETE`.
Failed event (verbatim, email redacted):
> `ReadOnlyPolicy  Resource handler returned message: "User: arn:aws:sts::…8650:assumed-role/voclabs/user…=<redacted> is not authorized to perform: iam:CreatePolicy on resource: policy kv-qa-view-only because no identity-based policy allows the iam:CreatePolicy action … (Service: Iam, Status Code: 403 …, HandlerErrorCode: AccessDenied)"`

What this shows:
1. **Implicit deny**, not explicit: `voclabs` is simply not granted `iam:CreatePolicy` (same wording as my direct probe in method D).
2. **CloudFormation acted as me** (`voclabs` appears as the principal): without a service role, CloudFormation has *no extra privileges* — it can create only what I could create by hand. That is why the IAM stack fails exactly like the CLI call.
3. **The policy failed first and the role was never attempted**: `ReadOnlyRole` depends on the policy (`ManagedPolicyArns: !Ref ReadOnlyPolicy`). So this event proves the *policy* refusal only. Evidence for the *role* refusal comes from a direct probe (method D): `aws iam create-role --role-name kv-probe-role …` → `AccessDenied … iam:CreateRole on resource: arn:aws:iam::…8650:role/kv-probe-role because no identity-based policy allows the iam:CreateRole action` — **implicit deny**, same as the simulator said.
4. **Why a separate stack paid off:** the failure rolled back only `kv-iam-readonly`; `kv-network-static` was untouched and stayed `CREATE_COMPLETE` (ADR-0002).
5. What still works: `cfn-lint` and `aws cloudformation validate-template` **pass** for the IAM template (checked under `voclabs`: `ok-iam`), because they check syntax, not permissions — the artifact is verified even though it cannot be deployed here.

## 7. What this means for Milestone 2 (read before designing M2)
- **Allowed:** VPC/subnets/endpoints, EC2, Lambda, DynamoDB, S3, load balancers, CloudFormation (simulator) — a serverless or EC2-based shard design is *technically* possible.
- **Denied (implicit):** creating IAM policies and roles, attaching policies. Anything that needs **its own role** — a Lambda *execution role*, an EC2 *instance profile*, an API Gateway→Lambda role — cannot be created by me.
- **Open risk:** M2 must reuse a role that **already exists** in the account and that I may pass (`iam:PassRole`). The simulator said `implicitDeny` for `iam:PassRole` on `*`, but that does not rule out a role-specific allow.
  Probe before designing: `aws iam list-roles --query 'Roles[].RoleName' --output text`, then
  `aws iam simulate-principal-policy … --action-names iam:PassRole --resource-arns arn:aws:iam::<acct>:role/<existing-role>`.
  The outcome decides whether M2 can use Lambda / instance profiles at all (record it as a new ADR if it shapes the design).
- The IAM template stays valuable as *design evidence*: it states the policy I would deploy in an account where I own IAM.

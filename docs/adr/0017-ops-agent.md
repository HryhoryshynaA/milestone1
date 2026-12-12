# ADR-0017: Ops agent with a human approval gate
- Status: accepted (M5)

## Context
The task requires an agent that reads alerts and metrics and proposes an action (rebalance, scale up, scale down) with reasoning. The bonus is executing it behind a human approval gate.

## Decision
- `ops/agent.py` is a rule-based agent, not an LLM. It reads `/metrics`, `/shards`, `/migration` and, with `--prometheus`, the active alerts from Prometheus (`/api/v1/alerts`), and derives alerts from the metrics when Prometheus is not available.
- Rule order (first match wins): migration running (wait) -> dead replicas (alert a human, do not scale) -> partial migration (rebalance) -> p99 above the SLO (scale up, or "at max" hold) -> shard sizes skewed beyond `SKEW_RATIO` 1.5 with at least `SKEW_MIN_KEYS` keys (rebalance) -> low traffic per shard (scale down) -> no action.
- Output is a proposal: action, target, summary, **reasoning** (one line per fact used), evidence (numbers) and the alerts that fired.
- **Approval gate:** without `--execute` the agent only prints. With `--execute` it needs an interactive terminal and the operator must type the exact action name (for example `scale_up`). Anything else cancels. Execution uses an admin token from `KV_ADMIN_TOKEN`; reading uses `KV_OBSERVER_TOKEN` (scope `cluster`).
- Every proposal and decision (approved, rejected, executed, result) is appended to `ops-audit.jsonl`.
- The agent has no tool to delete keys, change tables or issue tokens.

## Consequences
- (+) Deterministic and testable (`tests/test_agent.py`): the same input gives the same proposal, and the reasoning shows which numbers caused it.
- (+) The gate cannot be bypassed by piping input: it needs a TTY.
- (-) Rules, not learning. It will not notice a new kind of failure.
- (-) It acts only when run (`--watch` repeats the cycle), so there is no 24/7 operation without a process manager.
- (-) The audit log is a local file, not tamper-proof.

## Revisit when
An LLM should write the reasoning: keep the same proposal structure and the same gate, and let the model fill only the text.

import os
import time
from dataclasses import dataclass, field
from typing import Optional


def _f(name, default):
    return float(os.environ.get(name, default))


@dataclass
class Policy:
    up_p99_ms: float = field(default_factory=lambda: _f("UP_P99_MS", 150))
    down_p99_ms: float = field(default_factory=lambda: _f("DOWN_P99_MS", 40))
    up_ticks: int = field(default_factory=lambda: int(_f("UP_TICKS", 2)))
    down_seconds: float = field(default_factory=lambda: _f("DOWN_MINUTES", 10) * 60)
    cooldown_seconds: float = field(default_factory=lambda: _f("COOLDOWN_SECONDS", 300))
    min_shards: int = field(default_factory=lambda: int(_f("MIN_SHARDS", 2)))
    max_shards: int = field(default_factory=lambda: int(_f("MAX_SHARDS", 4)))
    min_requests: int = field(default_factory=lambda: int(_f("MIN_REQUESTS", 20)))


@dataclass
class Decision:
    action: str
    reason: str


@dataclass
class PolicyState:
    high_ticks: int = 0
    low_since: Optional[float] = None
    last_action_at: Optional[float] = None


def decide(policy, state, snap, summary, migration, pending=(), now=None):
    now = time.time() if now is None else now
    shards = summary["shards_in_ring"]
    if migration.get("state") == "running":
        return Decision("hold", "migration in progress")
    if pending:
        return Decision("hold", f"waiting for {', '.join(sorted(pending))} to join the ring")
    if summary["replicas_down"]:
        state.high_ticks, state.low_since = 0, None
        return Decision("hold", f"replicas down: {', '.join(summary['replicas_down'])}")
    if state.last_action_at is not None and now - state.last_action_at < policy.cooldown_seconds:
        left = int(policy.cooldown_seconds - (now - state.last_action_at))
        return Decision("hold", f"cooldown, {left}s left")
    p99 = snap["p99_ms"] if snap and snap["requests"] >= policy.min_requests else None
    if p99 is not None and p99 > policy.up_p99_ms:
        state.low_since = None
        state.high_ticks += 1
        if state.high_ticks < policy.up_ticks:
            return Decision("hold", f"p99 {p99}ms above {policy.up_p99_ms}ms for {state.high_ticks}/{policy.up_ticks} ticks")
        if shards >= policy.max_shards:
            return Decision("hold", f"p99 {p99}ms above {policy.up_p99_ms}ms but already at {policy.max_shards} shards")
        state.high_ticks = 0
        state.last_action_at = now
        return Decision("scale_up", f"p99 {p99}ms above {policy.up_p99_ms}ms for {policy.up_ticks} consecutive ticks")
    state.high_ticks = 0
    if p99 is None or p99 < policy.down_p99_ms:
        if state.low_since is None:
            state.low_since = now
        held = now - state.low_since
        if held >= policy.down_seconds and shards > policy.min_shards:
            state.low_since = None
            state.last_action_at = now
            observed = "no traffic" if p99 is None else f"p99 {p99}ms"
            return Decision("scale_down", f"{observed} below {policy.down_p99_ms}ms for {int(held)}s")
        return Decision("hold", f"low load for {int(held)}s of {int(policy.down_seconds)}s")
    state.low_since = None
    return Decision("hold", f"p99 {p99}ms inside the {policy.down_p99_ms}-{policy.up_p99_ms}ms band")

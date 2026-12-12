#!/usr/bin/env python3
import argparse
import getpass
import json
import os
import sys
import time
from dataclasses import asdict, dataclass, field

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from actions import Actions
from observe import Observer, http_get, summarize
from policy import Policy
from provision import make

SLO_P99_MS = 200.0
SLO_ERROR_RATIO = 0.05
LAG_ENTRIES = 200
SKEW_RATIO = 1.5
SKEW_MIN_KEYS = 200
IDLE_RPS_PER_SHARD = 25


@dataclass
class Proposal:
    action: str
    target: str
    summary: str
    reasoning: list = field(default_factory=list)
    evidence: dict = field(default_factory=dict)
    alerts: list = field(default_factory=list)
    created: float = field(default_factory=time.time)


def prometheus_alerts(url):
    status, body = http_get(url.rstrip("/") + "/api/v1/alerts")
    if status != 200:
        raise OSError(f"prometheus /api/v1/alerts -> {status}")
    return [{"name": a["labels"]["alertname"], "detail": a["labels"].get("replica") or a["labels"].get("follower", ""),
             "source": "prometheus"} for a in json.loads(body)["data"]["alerts"] if a["state"] == "firing"]


def derived_alerts(snap, summary):
    alerts = [{"name": "NodeDown", "detail": r, "source": "derived"} for r in summary["replicas_down"]]
    if summary["max_lag"] >= LAG_ENTRIES:
        alerts.append({"name": "ReplicationLagHigh", "detail": f"{summary['max_lag']} entries", "source": "derived"})
    if snap and snap["error_ratio"] > SLO_ERROR_RATIO:
        alerts.append({"name": "HighErrorRate", "detail": f"{snap['error_ratio']:.1%}", "source": "derived"})
    if snap and snap["p99_ms"] is not None and snap["p99_ms"] > SLO_P99_MS:
        alerts.append({"name": "HighLatencyP99", "detail": f"{snap['p99_ms']} ms", "source": "derived"})
    return alerts


def propose(policy, snap, summary, migration, alerts):
    shards = summary["shards_in_ring"]
    p99 = snap["p99_ms"] if snap and snap["requests"] >= policy.min_requests else None
    rps = snap["rps"] if snap else 0.0
    per_shard = round(rps / shards, 1) if shards else 0.0
    evidence = {"p99_ms": p99, "rps": rps, "rps_per_shard": per_shard, "shards": shards, "skew": summary["skew"],
                "total_keys": summary["total_keys"], "keys_per_shard": summary["keys"],
                "replicas_down": summary["replicas_down"], "max_lag_entries": summary["max_lag"],
                "migration": migration.get("state")}

    def make_proposal(action, target, text, reasoning):
        return Proposal(action, target, text, reasoning, evidence, alerts)

    if migration.get("state") == "running":
        return make_proposal("none", "", "wait for the running migration", [
            f"A {migration.get('kind')} migration is moving keys ({migration.get('moved')}/{migration.get('total')} done).",
            "Starting another topology change now would stack two migrations on the same shards.",
            "Re-evaluate when /migration reports idle.",
        ])
    if summary["replicas_down"]:
        down = ", ".join(summary["replicas_down"])
        return make_proposal("none", down, f"repair {down} first; scaling does not fix a failed node", [
            f"{len(summary['replicas_down'])} replica(s) are unreachable: {down}.",
            "A dead replica or leader is a failure, not a capacity problem. A new shard would not take its traffic over.",
            "A dead leader fails every write of its shard (there is no election, ADR-0007). Restart it and let the followers catch up.",
        ])
    if migration.get("state") == "partial":
        return make_proposal("rebalance", "", "finish the interrupted migration", [
            f"The last migration ended with {migration.get('failed')} keys that could not be moved.",
            "Those keys are still on the old shard and are served through the read fallback.",
            "POST /rebalance scans every shard again and moves only the keys that sit on a shard that does not own them.",
        ])
    if p99 is not None and p99 > policy.up_p99_ms:
        if shards >= policy.max_shards:
            return make_proposal("none", "", f"p99 {p99} ms is high but {shards} shards is the configured maximum", [
                f"p99 {p99} ms is above the scale-up threshold {policy.up_p99_ms} ms.",
                f"The cluster already has {shards} shards (MAX_SHARDS={policy.max_shards}).",
                "Raise MAX_SHARDS (cost: 3 instances per shard) or reduce the load.",
            ])
        moved = summary["total_keys"] // (shards + 1)
        return make_proposal("scale_up", "new shard", f"add shard {shards + 1} of {policy.max_shards}", [
            f"p99 is {p99} ms against a scale-up threshold of {policy.up_p99_ms} ms and an SLO of {SLO_P99_MS:.0f} ms.",
            f"The load is {rps} req/s, {per_shard} req/s per shard. Each shard serialises its writes under one lock and an fsync (ADR-0009).",
            "No replica is down and no migration is running, so the latency is capacity and not a failure.",
            f"A new shard takes about 1/{shards + 1} of the keys (~{moved} of {summary['total_keys']}) through a background migration.",
            "Cost: 3 more instances until the load drops.",
        ])
    keys = summary["keys"]
    if shards >= 2 and summary["skew"] and summary["skew"] > SKEW_RATIO and summary["total_keys"] >= SKEW_MIN_KEYS:
        big, small = max(keys, key=keys.get), min(keys, key=keys.get)
        return make_proposal("rebalance", "", "even out the key distribution", [
            f"{big} holds {keys[big]} keys and {small} holds {keys[small]}: a ratio of {summary['skew']} (limit {SKEW_RATIO}).",
            "An uneven ring sends more traffic to one leader and one fsync queue.",
            "POST /rebalance moves only the keys that sit on a shard that does not own them.",
        ])
    idle = p99 is None or p99 < policy.down_p99_ms
    if idle and per_shard < IDLE_RPS_PER_SHARD and shards > policy.min_shards and not alerts:
        victim = sorted(summary["shard_ids"])[-1]
        observed = "there was no traffic" if p99 is None else f"p99 is {p99} ms"
        return make_proposal("scale_down", victim, f"drain and remove {victim}", [
            f"In the observed window {observed} (scale-down threshold {policy.down_p99_ms} ms) at {per_shard} req/s per shard.",
            f"The cluster has {shards} shards and the minimum is {policy.min_shards}; no alert is firing.",
            f"{victim} holds {keys.get(victim, '?')} keys, which are moved to the other shards before its nodes are terminated.",
            "This is one observation. The autoscaler only does this after the load stays low for N minutes.",
        ])
    return make_proposal("none", "", "no action needed", [
        f"p99 {p99} ms is inside the {policy.down_p99_ms}-{policy.up_p99_ms} ms band." if p99 is not None
        else "There is not enough traffic in the window to judge latency.",
        f"{shards} shards, key skew {summary['skew']}, no replica down, no migration running.",
    ])


def render(p):
    lines = [f"PROPOSAL: {p.action}" + (f"  ->  {p.target}" if p.target else ""), p.summary, "", "Reasoning:"]
    lines += [f"  {i}. {r}" for i, r in enumerate(p.reasoning, 1)]
    lines += ["", "Evidence: " + json.dumps(p.evidence)]
    lines += ["Alerts: " + (", ".join(f"{a['name']}({a['detail']})" for a in p.alerts) or "none")]
    return "\n".join(lines)


def approve(proposal, ask=input, out=print):
    out(render(proposal))
    answer = ask(f'\nType "{proposal.action}" to approve and execute, anything else rejects: ').strip()
    return answer == proposal.action


def audit(path, proposal, approved, result):
    entry = {"ts": round(time.time(), 3), "user": getpass.getuser(), "approved": approved,
             "proposal": asdict(proposal), "result": result}
    with open(path, "a") as f:
        f.write(json.dumps(entry) + "\n")


def execute(proposal, actions, observer):
    if proposal.action == "scale_up":
        return actions.scale_up(observer.cluster())
    if proposal.action == "scale_down":
        return actions.scale_down(proposal.target)
    if proposal.action == "rebalance":
        return actions.rebalance()
    return {"ok": True, "note": "nothing to execute"}


def observe_once(observer, window, sleep=time.sleep):
    observer.sample()
    sleep(window)
    snap = observer.sample()
    shards = observer.cluster()
    return snap, summarize(shards), observer.migration()


def cycle(args, observer, actions, policy, ask=input, out=print):
    snap, summary, migration = observe_once(observer, args.window)
    alerts = prometheus_alerts(args.prometheus) if args.prometheus else derived_alerts(snap, summary)
    proposal = propose(policy, snap, summary, migration, alerts)
    if args.json:
        out(json.dumps(asdict(proposal)))
    if not args.execute or proposal.action == "none":
        if not args.json:
            out(render(proposal))
        return proposal, None
    if not sys.stdin.isatty():
        out("refusing to execute: approval needs a person at a terminal")
        return proposal, None
    approved = approve(proposal, ask, out)
    result = execute(proposal, actions, observer) if approved else {"ok": False, "note": "rejected"}
    audit(args.audit, proposal, approved, result)
    out(json.dumps(result))
    return proposal, result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--coordinator", default=os.environ.get("COORDINATOR_URL", "http://127.0.0.1:18000"))
    ap.add_argument("--provider", choices=["local", "aws"], default="local")
    ap.add_argument("--prometheus", default=os.environ.get("PROMETHEUS_URL"))
    ap.add_argument("--window", type=float, default=30)
    ap.add_argument("--watch", type=float, default=0)
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--audit", default="ops-audit.jsonl")
    ap.add_argument("--workdir", default="/tmp/kv-agent")
    ap.add_argument("--stack", default="kv-app-dynamic")
    args = ap.parse_args()
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    observer = Observer(args.coordinator, os.environ.get("KV_OBSERVER_TOKEN"))
    provisioner = make(args.provider, app_dir=os.path.join(root, "app"), coordinator_url=args.coordinator,
                       workdir=args.workdir, stack=args.stack)
    actions = Actions(args.coordinator, observer, provisioner, os.environ.get("KV_ADMIN_TOKEN"))
    policy = Policy()
    try:
        while True:
            cycle(args, observer, actions, policy)
            if not args.watch:
                break
            time.sleep(args.watch)
    except KeyboardInterrupt:
        pass
    except OSError as e:
        sys.exit(f"cannot read the cluster: {e}")
    finally:
        if args.watch:
            provisioner.close()


if __name__ == "__main__":
    main()

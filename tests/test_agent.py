import json
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "ops"))
import agent
from policy import Policy

POLICY = Policy(up_p99_ms=150, down_p99_ms=40, min_shards=2, max_shards=4, min_requests=20)


def snap(p99=80, rps=60.0, requests=600, errors=0.0):
    return {"p99_ms": p99, "rps": rps, "requests": requests, "error_ratio": errors}


def summary(keys=None, down=(), lag=0, shards=None):
    keys = keys or {"shard-a": 500, "shard-b": 480}
    low, high = min(keys.values()), max(keys.values())
    return {"shards_in_ring": shards or len(keys), "shard_ids": sorted(keys), "replicas_down": list(down),
            "max_lag": lag, "keys": keys, "total_keys": sum(keys.values()), "skew": round(high / low, 2), "replicas_up": 6}


IDLE = {"state": "idle"}


class ProposalTest(unittest.TestCase):
    def test_high_latency_without_failures_proposes_scale_up_with_reasoning(self):
        p = agent.propose(POLICY, snap(p99=420), summary(), IDLE, [])
        self.assertEqual(p.action, "scale_up")
        self.assertTrue(any("420" in r and "150" in r for r in p.reasoning))
        self.assertTrue(any("migration" in r for r in p.reasoning))
        self.assertEqual(p.evidence["shards"], 2)

    def test_high_latency_with_a_dead_replica_is_not_a_scaling_problem(self):
        p = agent.propose(POLICY, snap(p99=420), summary(down=["a1"]), IDLE, [])
        self.assertEqual((p.action, p.target), ("none", "a1"))
        self.assertIn("a1", p.summary)

    def test_high_latency_during_a_migration_waits(self):
        p = agent.propose(POLICY, snap(p99=420), summary(), {"state": "running", "kind": "join", "moved": 5, "total": 100}, [])
        self.assertEqual(p.action, "none")
        self.assertIn("migration", p.summary)

    def test_at_the_maximum_it_does_not_propose_more_shards(self):
        keys = {f"shard-{c}": 100 for c in "abcd"}
        p = agent.propose(POLICY, snap(p99=420), summary(keys), IDLE, [])
        self.assertEqual(p.action, "none")
        self.assertIn("maximum", p.summary)

    def test_skewed_keys_propose_rebalance(self):
        p = agent.propose(POLICY, snap(), summary({"shard-a": 900, "shard-b": 300}), IDLE, [])
        self.assertEqual(p.action, "rebalance")
        self.assertTrue(any("900" in r and "300" in r for r in p.reasoning))

    def test_small_tables_do_not_trigger_a_skew_rebalance(self):
        p = agent.propose(POLICY, snap(), summary({"shard-a": 30, "shard-b": 10}), IDLE, [])
        self.assertEqual(p.action, "none")

    def test_interrupted_migration_proposes_rebalance(self):
        p = agent.propose(POLICY, snap(), summary(), {"state": "partial", "failed": 12}, [])
        self.assertEqual(p.action, "rebalance")
        self.assertTrue(any("12" in r for r in p.reasoning))

    def test_quiet_cluster_with_spare_shards_proposes_scale_down_of_the_newest(self):
        keys = {"shard-a": 300, "shard-b": 310, "shard-c": 290}
        p = agent.propose(POLICY, snap(p99=12, rps=30.0), summary(keys), IDLE, [])
        self.assertEqual((p.action, p.target), ("scale_down", "shard-c"))
        self.assertTrue(any("290" in r for r in p.reasoning))

    def test_never_scales_below_the_minimum(self):
        p = agent.propose(POLICY, snap(p99=12, rps=2.0), summary(), IDLE, [])
        self.assertEqual(p.action, "none")

    def test_no_scale_down_while_an_alert_is_firing(self):
        keys = {"shard-a": 300, "shard-b": 310, "shard-c": 290}
        alerts = [{"name": "HighErrorRate", "detail": "9%", "source": "derived"}]
        p = agent.propose(POLICY, snap(p99=12, rps=30.0), summary(keys), IDLE, alerts)
        self.assertEqual(p.action, "none")

    def test_healthy_cluster_needs_no_action(self):
        p = agent.propose(POLICY, snap(), summary(), IDLE, [])
        self.assertEqual(p.action, "none")

    def test_alerts_are_derived_from_the_same_signals(self):
        names = {a["name"] for a in agent.derived_alerts(snap(p99=300, errors=0.2), summary(down=["a2"], lag=500))}
        self.assertEqual(names, {"NodeDown", "ReplicationLagHigh", "HighErrorRate", "HighLatencyP99"})


class GateTest(unittest.TestCase):
    def proposal(self):
        return agent.propose(POLICY, snap(p99=420), summary(), IDLE, [])

    def test_only_the_exact_action_name_approves(self):
        for answer, expected in (("scale_up", True), (" scale_up ", True), ("yes", False), ("y", False), ("", False), ("scale_down", False)):
            self.assertEqual(agent.approve(self.proposal(), lambda _: answer, lambda _: None), expected, answer)

    def test_the_proposal_shows_reasoning_before_asking(self):
        shown = []
        agent.approve(self.proposal(), lambda _: "no", shown.append)
        self.assertIn("Reasoning", shown[0])
        self.assertIn("420", shown[0])

    def test_audit_log_records_who_what_and_the_decision(self):
        path = os.path.join(tempfile.mkdtemp(), "audit.jsonl")
        agent.audit(path, self.proposal(), False, {"ok": False, "note": "rejected"})
        entry = json.loads(open(path).read())
        self.assertEqual((entry["approved"], entry["proposal"]["action"]), (False, "scale_up"))
        self.assertTrue(entry["user"])

    def test_execute_dispatches_to_the_right_action(self):
        calls = []
        fake = types.SimpleNamespace(scale_up=lambda shards: calls.append("up") or {"ok": True},
                                     scale_down=lambda t: calls.append(("down", t)) or {"ok": True},
                                     rebalance=lambda: calls.append("rebalance") or {"ok": True})
        observer = types.SimpleNamespace(cluster=lambda: [])
        for action, target in (("scale_up", ""), ("scale_down", "shard-c"), ("rebalance", ""), ("none", "")):
            agent.execute(agent.Proposal(action, target, ""), fake, observer)
        self.assertEqual(calls, ["up", ("down", "shard-c"), "rebalance"])

    def test_cycle_never_executes_without_the_execute_flag(self):
        class Obs:
            def __init__(self):
                self.n = 0

            def sample(self):
                self.n += 1
                return None if self.n == 1 else snap(p99=420)

            def cluster(self):
                return []

            def migration(self):
                return IDLE

        import observe
        original = observe.summarize
        agent.summarize = lambda shards: summary()
        args = types.SimpleNamespace(window=0, prometheus=None, json=False, execute=False, audit="x")
        boom = types.SimpleNamespace(scale_up=lambda s: self.fail("executed"), scale_down=None, rebalance=None)
        try:
            proposal, result = agent.cycle(args, Obs(), boom, POLICY, out=lambda _: None)
        finally:
            agent.summarize = original
        self.assertEqual((proposal.action, result), ("scale_up", None))


if __name__ == "__main__":
    unittest.main()

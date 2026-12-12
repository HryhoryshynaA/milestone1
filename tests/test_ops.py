import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "ops"))
import actions
import autoscaler
import observe
import provision
from policy import Policy, PolicyState, decide

ROUTE = observe.RECORD_ROUTE


def metrics(counts, total, errors=0):
    lines = ["# TYPE kv_http_request_duration_seconds histogram"]
    cumulative = 0
    for le, n in counts:
        cumulative += n
        lines.append(f'kv_http_request_duration_seconds_bucket{{service="coordinator",route="{ROUTE}",le="{le}"}} {cumulative}')
    lines.append(f'kv_http_request_duration_seconds_bucket{{service="coordinator",route="{ROUTE}",le="+Inf"}} {cumulative}')
    lines.append(f'kv_http_requests_total{{service="coordinator",method="GET",route="{ROUTE}",status="200"}} {total - errors}')
    if errors:
        lines.append(f'kv_http_requests_total{{service="coordinator",method="GET",route="{ROUTE}",status="503"}} {errors}')
    lines.append('kv_http_requests_total{service="coordinator",method="GET",route="/other",status="200"} 999')
    return "\n".join(lines)


class ObserveTest(unittest.TestCase):
    def test_parse_handles_braces_inside_label_values(self):
        rows = list(observe.parse(f'm{{route="{ROUTE}",le="0.5"}} 12'))
        self.assertEqual(rows, [("m", {"route": ROUTE, "le": "0.5"}, 12.0)])

    def test_only_the_record_route_is_counted(self):
        r = observe.read_metrics(metrics([(0.01, 90), (0.1, 10)], 100, errors=4), at=0)
        self.assertEqual((r["total"], r["errors"]), (100, 4))

    def test_quantile_interpolates_inside_a_bucket(self):
        buckets = {0.01: 50.0, 0.1: 100.0, math.inf: 100.0}
        self.assertAlmostEqual(observe.quantile(0.5, buckets), 0.01)
        self.assertAlmostEqual(observe.quantile(0.75, buckets), 0.055)

    def test_quantile_of_nothing_is_none(self):
        self.assertIsNone(observe.quantile(0.99, {0.01: 0.0, math.inf: 0.0}))

    def test_window_uses_the_difference_between_two_readings(self):
        a = observe.read_metrics(metrics([(0.01, 1000), (0.5, 0)], 1000), at=100)
        b = observe.read_metrics(metrics([(0.01, 1000), (0.5, 100)], 1100, errors=10), at=110)
        w = observe.window(a, b)
        self.assertEqual(w["requests"], 100)
        self.assertEqual(w["rps"], 10.0)
        self.assertEqual(w["error_ratio"], 0.1)
        self.assertGreater(w["p99_ms"], 400)

    def test_summarize_reports_skew_and_down_replicas(self):
        shards = [
            {"id": "shard-a", "in_ring": True, "keys": 300, "replicas": [{"id": "a1", "up": True, "lag": 0}, {"id": "a2", "up": False, "lag": None}]},
            {"id": "shard-b", "in_ring": True, "keys": 100, "replicas": [{"id": "b1", "up": True, "lag": 7}]},
        ]
        s = observe.summarize(shards)
        self.assertEqual((s["shards_in_ring"], s["skew"], s["replicas_down"], s["max_lag"]), (2, 3.0, ["a2"], 7))


def snap(p99, requests=100):
    return {"p99_ms": p99, "requests": requests, "rps": 50, "error_ratio": 0}


def summary(shards=2, down=()):
    ids = [f"shard-{chr(97 + i)}" for i in range(shards)]
    return {"shards_in_ring": shards, "shard_ids": ids, "replicas_down": list(down), "replicas_up": 3 * shards}


IDLE = {"state": "idle"}


class PolicyTest(unittest.TestCase):
    def setUp(self):
        self.p = Policy(up_p99_ms=150, down_p99_ms=40, up_ticks=2, down_seconds=600, cooldown_seconds=300,
                        min_shards=2, max_shards=4, min_requests=20)
        self.s = PolicyState()

    def decide(self, p99, now, shards=2, migration=IDLE, pending=(), down=(), requests=100):
        return decide(self.p, self.s, snap(p99, requests), summary(shards, down), migration, pending, now)

    def test_scale_up_needs_consecutive_high_ticks(self):
        self.assertEqual(self.decide(300, 0).action, "hold")
        self.assertEqual(self.decide(300, 15).action, "scale_up")

    def test_one_spike_between_normal_ticks_does_not_scale(self):
        self.decide(300, 0)
        self.decide(80, 15)
        self.assertEqual(self.decide(300, 30).action, "hold")

    def test_cooldown_blocks_the_next_action(self):
        self.decide(300, 0)
        self.decide(300, 15)
        self.assertIn("cooldown", self.decide(300, 30).reason)
        self.assertIn("cooldown", self.decide(300, 314).reason)
        self.decide(300, 316)
        self.assertEqual(self.decide(300, 331).action, "scale_up")

    def test_never_exceeds_max_shards(self):
        self.decide(300, 0, shards=4)
        d = self.decide(300, 15, shards=4)
        self.assertEqual(d.action, "hold")
        self.assertIn("already at 4", d.reason)

    def test_too_few_requests_means_no_signal_and_no_scale_up(self):
        self.decide(900, 0, requests=3)
        self.assertEqual(self.decide(900, 15, requests=3).action, "hold")

    def test_scale_down_only_after_the_whole_quiet_period(self):
        self.assertEqual(self.decide(10, 0, shards=3).action, "hold")
        self.assertEqual(self.decide(10, 599, shards=3).action, "hold")
        self.assertEqual(self.decide(10, 600, shards=3).action, "scale_down")

    def test_a_busy_moment_restarts_the_quiet_period(self):
        self.decide(10, 0, shards=3)
        self.decide(100, 300, shards=3)
        self.assertEqual(self.decide(10, 600, shards=3).action, "hold")
        self.assertEqual(self.decide(10, 1200, shards=3).action, "scale_down")

    def test_idle_cluster_shrinks_too(self):
        self.decide(None, 0, shards=3)
        self.assertEqual(self.decide(None, 600, shards=3).action, "scale_down")

    def test_never_below_min_shards(self):
        self.decide(10, 0, shards=2)
        self.assertEqual(self.decide(10, 9999, shards=2).action, "hold")

    def test_hold_while_migrating_waiting_for_a_shard_or_a_replica_is_down(self):
        self.assertIn("migration", self.decide(300, 0, migration={"state": "running"}).reason)
        self.assertIn("join", self.decide(300, 0, pending=["shard-c"]).reason)
        self.assertIn("replicas down", self.decide(300, 0, down=["a2"]).reason)


class FakeObserver:
    def __init__(self, snaps, shards):
        self.snaps, self.shards, self.removed = list(snaps), shards, False

    def sample(self):
        return self.snaps.pop(0) if self.snaps else self.snaps_last

    def cluster(self):
        return [s for s in self.shards if not (self.removed and s["id"] == "shard-c")]

    def migration(self):
        return {"state": "idle", "moved": 7, "failed": 0}


class FakeProvisioner:
    def __init__(self):
        self.launched, self.terminated, self.live = [], [], []

    def launch(self, shard_id):
        self.launched.append(shard_id)
        self.live.append(shard_id)
        return [shard_id + "-1"]

    def terminate(self, shard_id):
        self.terminated.append(shard_id)
        self.live.remove(shard_id)

    def managed(self):
        return sorted(self.live)


def cluster(*ids):
    return [{"id": i, "in_ring": True, "keys": 10, "replicas": [{"id": i[-1] + "1", "up": True, "lag": 0}]} for i in ids]


class AutoscalerTest(unittest.TestCase):
    def build(self, snaps, ids):
        obs = FakeObserver(snaps, cluster(*ids))
        obs.snaps_last = snaps[-1]
        prov = FakeProvisioner()
        policy = Policy(up_p99_ms=150, down_p99_ms=40, up_ticks=1, down_seconds=0, cooldown_seconds=0, min_shards=2, max_shards=4, min_requests=1)
        calls = []

        def fake_call(url, method, token=None, timeout=15):
            calls.append((method, url, token))
            obs.removed = True
            return 202, b"{}"

        actions.http_call = fake_call
        scaler = autoscaler.Autoscaler("http://c:8000", obs, prov, policy, "admin-token", sleep=lambda s: None)
        return scaler, obs, prov, calls

    def test_scale_up_launches_the_next_free_shard(self):
        scaler, _, prov, _ = self.build([snap(400)], ["shard-a", "shard-b"])
        self.assertEqual(scaler.tick()[0], "scale_up")
        self.assertEqual(prov.launched, ["shard-c"])

    def test_scale_down_drains_through_the_api_then_terminates_the_nodes(self):
        scaler, obs, prov, calls = self.build([snap(5)], ["shard-a", "shard-b", "shard-c"])
        prov.live.append("shard-c")
        self.assertEqual(scaler.tick()[0], "scale_down")
        self.assertEqual(calls, [("DELETE", "http://c:8000/shards/shard-c", "admin-token")])
        self.assertEqual(prov.terminated, ["shard-c"])

    def test_scale_down_never_removes_a_shard_it_did_not_create(self):
        scaler, _, prov, calls = self.build([snap(5)], ["shard-a", "shard-b", "shard-c"])
        self.assertEqual(scaler.tick()[0], "scale_down")
        self.assertEqual((calls, prov.terminated), ([], []))

    def test_failed_tick_does_not_stop_the_loop(self):
        scaler, obs, _, _ = self.build([snap(5)], ["shard-a", "shard-b"])
        obs.cluster = lambda: (_ for _ in ()).throw(OSError("down"))
        scaler.run(0, once=True)


class ProvisionTest(unittest.TestCase):
    def test_next_shard_id_skips_used_letters(self):
        self.assertEqual(provision.next_shard_id(["shard-a", "shard-b"]), "shard-c")
        self.assertEqual(provision.next_shard_id(["shard-a", "shard-c"]), "shard-b")

    def test_local_ports_follow_the_letter(self):
        self.assertEqual(provision.LocalProvisioner.ports("shard-a"), [19001, 19002, 19003])
        self.assertEqual(provision.LocalProvisioner.ports("shard-c"), [19021, 19022, 19023])

    def test_aws_launch_builds_tagged_run_instances_calls(self):
        calls = []

        def run(cmd):
            calls.append(cmd)
            if "describe-stacks" in cmd:
                return "kv-qa-shard-node\n" if "ShardNodeTemplateName" in " ".join(cmd) else "subnet-1,subnet-2\n"
            return "i-123\n"

        aws = provision.AwsProvisioner(run=run)
        self.assertEqual(aws.launch("shard-c"), ["i-123"] * 3)
        launches = [c for c in calls if "run-instances" in c]
        self.assertEqual(len(launches), 3)
        self.assertEqual([c[c.index("--subnet-id") + 1] for c in launches], ["subnet-1", "subnet-2", "subnet-1"])
        self.assertIn("LaunchTemplateName=kv-qa-shard-node,Version=$Latest", launches[0])
        tags = launches[0][launches[0].index("--tag-specifications") + 1]
        for expected in ("KvShard,Value=shard-c", "KvReplica,Value=c1", "KvRole,Value=leader", "KvManaged,Value=autoscaler"):
            self.assertIn(expected, tags)
        self.assertIn("KvRole,Value=follower", launches[1][launches[1].index("--tag-specifications") + 1])

    def test_aws_terminate_only_touches_instances_tagged_for_that_shard(self):
        calls = []

        def run(cmd):
            calls.append(cmd)
            if "describe-stacks" in cmd:
                return "t\n" if "ShardNodeTemplateName" in " ".join(cmd) else "s-1\n"
            return "i-1\tshard-c\ni-2\tshard-c\n" if "describe-instances" in cmd else ""

        aws = provision.AwsProvisioner(run=run)
        self.assertEqual(aws.terminate("shard-c"), ["i-1", "i-2"])
        describe = next(c for c in calls if "describe-instances" in c)
        self.assertIn("Name=tag:KvShard,Values=shard-c", describe)
        self.assertIn("Name=tag:KvManaged,Values=autoscaler", describe)
        self.assertEqual(calls[-1][calls[-1].index("--instance-ids") + 1:calls[-1].index("--instance-ids") + 3], ["i-1", "i-2"])


if __name__ == "__main__":
    unittest.main()

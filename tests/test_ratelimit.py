import os
import sys
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import auth
import coordinator
import obs
from common import Server
from ratelimit import TokenBuckets

SECRET = "s" * 32


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class TokenBucketTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.buckets = TokenBuckets(clock=self.clock)

    def test_burst_is_allowed_then_rejected(self):
        results = [self.buckets.take("a", rate=2, burst=5).allowed for _ in range(7)]
        self.assertEqual(results, [True] * 5 + [False] * 2)

    def test_remaining_counts_down(self):
        self.assertEqual([self.buckets.take("a", 2, 3).remaining for _ in range(3)], [2, 1, 0])

    def test_tokens_refill_with_time(self):
        for _ in range(5):
            self.buckets.take("a", rate=2, burst=5)
        self.assertFalse(self.buckets.take("a", 2, 5).allowed)
        self.clock.now += 1.0
        self.assertTrue(self.buckets.take("a", 2, 5).allowed)
        self.assertTrue(self.buckets.take("a", 2, 5).allowed)
        self.assertFalse(self.buckets.take("a", 2, 5).allowed)

    def test_refill_never_exceeds_burst(self):
        self.buckets.take("a", rate=10, burst=3)
        self.clock.now += 3600
        self.assertEqual(self.buckets.take("a", 10, 3).remaining, 2)

    def test_retry_after_is_the_time_to_the_next_token(self):
        for _ in range(4):
            self.buckets.take("a", rate=2, burst=4)
        d = self.buckets.take("a", 2, 4)
        self.assertFalse(d.allowed)
        self.assertAlmostEqual(d.retry_after, 0.5)
        self.clock.now += d.retry_after
        self.assertTrue(self.buckets.take("a", 2, 4).allowed)

    def test_reset_is_the_time_to_a_full_bucket(self):
        d = self.buckets.take("a", rate=2, burst=4)
        self.assertAlmostEqual(d.reset, 0.5)

    def test_clients_do_not_share_a_bucket(self):
        for _ in range(3):
            self.buckets.take("noisy", rate=1, burst=3)
        self.assertFalse(self.buckets.take("noisy", 1, 3).allowed)
        self.assertTrue(self.buckets.take("quiet", 1, 3).allowed)

    def test_idle_full_buckets_are_pruned(self):
        buckets = TokenBuckets(clock=self.clock, max_clients=3)
        for name in "abc":
            buckets.take(name, rate=1, burst=2)
        self.clock.now += 10
        buckets.take("d", rate=1, burst=2)
        self.assertEqual(buckets.size(), 1)

    def test_busy_buckets_are_kept_when_pruning(self):
        buckets = TokenBuckets(clock=self.clock, max_clients=1)
        buckets.take("a", rate=1, burst=2)
        buckets.take("b", rate=1, burst=2)
        self.assertEqual(buckets.size(), 2)

    def test_the_quota_is_never_exceeded_under_threads(self):
        allowed = []

        def work():
            for _ in range(200):
                allowed.append(self.buckets.take("a", rate=1, burst=50).allowed)

        threads = [threading.Thread(target=work) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(allowed), 50)


class FakeWriteClient:
    def request(self, url, method, path, body=None, headers=None):
        return 200, {"x-write-applied": "true"}, b""


class CoordinatorRateLimitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        obs.ACCESS_LOG = False
        cls.saved = (coordinator.quorum_read, coordinator.WRITE_CLIENT, coordinator.AUTH_SECRET, coordinator.LIMITER,
                     coordinator.RATE_LIMIT_RPS, coordinator.RATE_LIMIT_BURST)
        coordinator.quorum_read = lambda sid, urls, path, trace="-": ((1, 1), 200, b"v")
        coordinator.WRITE_CLIENT = FakeWriteClient()
        coordinator.AUTH_SECRET = SECRET
        coordinator.TABLES["t"] = {"name": "t"}
        coordinator.RING.add("shard-a")
        coordinator.SHARDS["shard-a"] = {"leader": "http://leader", "replicas": {"a1": {"url": "http://leader"}}}
        cls.server = Server(("127.0.0.1", 0), coordinator.Coordinator)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        (coordinator.quorum_read, coordinator.WRITE_CLIENT, coordinator.AUTH_SECRET, coordinator.LIMITER,
         coordinator.RATE_LIMIT_RPS, coordinator.RATE_LIMIT_BURST) = cls.saved
        coordinator.RING.remove("shard-a")
        coordinator.SHARDS.clear()
        coordinator.TABLES.clear()

    def setUp(self):
        self.clock = Clock()
        coordinator.LIMITER = TokenBuckets(clock=self.clock)
        coordinator.RATE_LIMIT_RPS = 0.0
        coordinator.RATE_LIMIT_BURST = 0

    def token(self, sub, **quota):
        return auth.issue(SECRET, sub, ["read", "update"], ["t"], **quota)

    def call(self, token, method="GET", path="/tables/t/records/k"):
        headers = {"Authorization": "Bearer " + token} if token else {}
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=method, headers=headers,
                                     data=b"x" if method == "PUT" else None)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                r.read()
                return r.status, r.headers
        except urllib.error.HTTPError as e:
            e.read()
            return e.code, e.headers

    def test_no_quota_means_no_limit_and_no_headers(self):
        token = self.token("free")
        for _ in range(30):
            status, headers = self.call(token)
            self.assertEqual(status, 200)
        self.assertIsNone(headers["X-RateLimit-Limit"])

    def test_quota_in_the_token_is_enforced(self):
        token = self.token("limited", rps=1, burst=3)
        self.assertEqual([self.call(token)[0] for _ in range(5)], [200, 200, 200, 429, 429])

    def test_headers_on_success_and_on_429(self):
        token = self.token("limited", rps=1, burst=2)
        s, h = self.call(token)
        self.assertEqual((s, h["X-RateLimit-Limit"], h["X-RateLimit-Remaining"]), (200, "2", "1"))
        self.call(token)
        s, h = self.call(token)
        self.assertEqual((s, h["X-RateLimit-Remaining"]), (429, "0"))
        self.assertEqual(h["Retry-After"], "1")
        self.assertIsNotNone(h["X-RateLimit-Reset"])

    def test_a_client_can_continue_after_retry_after(self):
        token = self.token("limited", rps=1, burst=1)
        self.call(token)
        self.assertEqual(self.call(token)[0], 429)
        self.clock.now += 1
        self.assertEqual(self.call(token)[0], 200)

    def test_each_client_has_its_own_bucket(self):
        noisy = self.token("noisy", rps=1, burst=2)
        quiet = self.token("quiet", rps=1, burst=2)
        for _ in range(4):
            self.call(noisy)
        self.assertEqual(self.call(noisy)[0], 429)
        self.assertEqual(self.call(quiet)[0], 200)

    def test_default_quota_applies_to_tokens_without_one(self):
        coordinator.RATE_LIMIT_RPS = 1.0
        coordinator.RATE_LIMIT_BURST = 2
        token = self.token("plain")
        self.assertEqual([self.call(token)[0] for _ in range(3)], [200, 200, 429])

    def test_token_quota_overrides_the_default(self):
        coordinator.RATE_LIMIT_RPS = 1.0
        coordinator.RATE_LIMIT_BURST = 1
        token = self.token("big", rps=50, burst=10)
        self.assertEqual([self.call(token)[0] for _ in range(10)], [200] * 10)

    def test_writes_use_the_same_bucket(self):
        token = self.token("w", rps=1, burst=2)
        self.assertEqual(self.call(token, "PUT")[0], 200)
        self.assertEqual(self.call(token, "GET")[0], 200)
        self.assertEqual(self.call(token, "PUT")[0], 429)

    def test_health_and_metrics_are_not_limited(self):
        token = self.token("limited", rps=1, burst=1)
        self.call(token)
        self.assertEqual(self.call(token)[0], 429)
        self.assertEqual(self.call(None, path="/health")[0], 200)
        self.assertEqual(self.call(None, path="/metrics")[0], 200)

    def test_a_rejected_request_is_not_authorized_around(self):
        self.assertEqual(self.call(None)[0], 401)
        self.assertEqual(self.call("x.y.z")[0], 401)

    def test_a_token_without_the_scope_is_refused_before_the_limiter(self):
        token = auth.issue(SECRET, "reader", ["read"], ["t"], rps=1, burst=1)
        self.assertEqual(self.call(token, "PUT")[0], 403)
        self.assertEqual(self.call(token)[0], 200)

    def test_counters_are_exported_per_client(self):
        token = self.token("metered", rps=1, burst=1)
        self.call(token)
        self.call(token)
        text = obs.render()
        self.assertIn(f'kv_ratelimit_allowed_total{{service="{obs.SERVICE}",client="metered"}} 1', text)
        self.assertIn(f'kv_ratelimit_rejected_total{{service="{obs.SERVICE}",client="metered"}} 1', text)

    def test_the_quota_claim_cannot_be_changed_without_the_secret(self):
        token = self.token("cheat", rps=1, burst=1)
        head, body, sig = token.split(".")
        forged_body = auth._b64e(auth._b64d(body).replace(b'"rps":1.0', b'"rps":9999.0'))
        self.assertEqual(self.call(f"{head}.{forged_body}.{sig}")[0], 401)


class IssueTest(unittest.TestCase):
    def test_quota_claims(self):
        claims = auth.verify(SECRET, auth.issue(SECRET, "c", ["read"], rps=5, burst=20))
        self.assertEqual((claims["rps"], claims["burst"]), (5.0, 20))

    def test_default_burst_is_one_second(self):
        claims = auth.verify(SECRET, auth.issue(SECRET, "c", ["read"], rps=7.5))
        self.assertEqual(claims["burst"], 7)

    def test_no_quota_claims_by_default(self):
        claims = auth.verify(SECRET, auth.issue(SECRET, "c", ["read"]))
        self.assertNotIn("rps", claims)

    def test_invalid_quota_is_refused(self):
        with self.assertRaises(ValueError):
            auth.issue(SECRET, "c", ["read"], rps=0)
        with self.assertRaises(ValueError):
            auth.issue(SECRET, "c", ["read"], rps=5, burst=0)


if __name__ == "__main__":
    unittest.main()

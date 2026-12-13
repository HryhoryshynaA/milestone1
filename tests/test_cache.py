import os
import sys
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import coordinator
import obs
from cache import ReadCache
from common import Server


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def fill(cache, key, value=b"v", version=1, stamp=10):
    token = cache.begin(key)
    return cache.put(key, token, value, version, stamp)


class ReadCacheTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.cache = ReadCache(max_entries=2, ttl=5, max_value_bytes=8, clock=self.clock)

    def test_miss_then_hit(self):
        self.assertIsNone(self.cache.get("a"))
        fill(self.cache, "a", b"x", 3, 42)
        self.assertEqual(self.cache.get("a"), (b"x", 3, 42))

    def test_disabled_by_default(self):
        self.assertFalse(ReadCache().enabled)
        self.assertFalse(ReadCache(max_entries=10, ttl=0).enabled)
        self.assertTrue(self.cache.enabled)

    def test_entry_expires_after_ttl(self):
        fill(self.cache, "a")
        self.clock.now += 4.9
        self.assertIsNotNone(self.cache.get("a"))
        self.clock.now += 0.2
        self.assertIsNone(self.cache.get("a"))
        self.assertEqual(self.cache.size(), 0)

    def test_least_recently_used_is_evicted(self):
        fill(self.cache, "a")
        fill(self.cache, "b")
        self.cache.get("a")
        self.assertEqual(fill(self.cache, "c"), 1)
        self.assertIsNotNone(self.cache.get("a"))
        self.assertIsNone(self.cache.get("b"))
        self.assertIsNotNone(self.cache.get("c"))

    def test_fifo_would_differ(self):
        fill(self.cache, "a")
        fill(self.cache, "b")
        self.cache.get("a")
        fill(self.cache, "c")
        self.assertEqual(sorted(self.cache.entries), ["a", "c"])

    def test_large_value_is_not_cached(self):
        self.assertEqual(fill(self.cache, "a", b"123456789"), 0)
        self.assertIsNone(self.cache.get("a"))

    def test_invalidate_removes_entry(self):
        fill(self.cache, "a")
        self.cache.invalidate("a")
        self.assertIsNone(self.cache.get("a"))

    def test_invalidate_cancels_a_fill_in_flight(self):
        token = self.cache.begin("a")
        self.cache.invalidate("a")
        self.cache.put("a", token, b"old", 1, 1)
        self.assertIsNone(self.cache.get("a"))
        self.assertEqual(self.cache.pending, {})

    def test_fill_started_after_invalidate_is_kept(self):
        self.cache.invalidate("a")
        fill(self.cache, "a", b"new")
        self.assertEqual(self.cache.get("a")[0], b"new")

    def test_end_cleans_pending(self):
        token = self.cache.begin("a")
        self.cache.end("a", token)
        self.assertEqual(self.cache.pending, {})

    def test_put_replaces_and_refreshes_ttl(self):
        fill(self.cache, "a", b"one")
        self.clock.now += 4
        fill(self.cache, "a", b"two")
        self.clock.now += 4
        self.assertEqual(self.cache.get("a")[0], b"two")

    def test_thread_safety(self):
        cache = ReadCache(max_entries=50, ttl=60)

        def work(n):
            for i in range(500):
                key = f"k{(i * n) % 80}"
                if i % 7 == 0:
                    cache.invalidate(key)
                elif cache.get(key) is None:
                    fill(cache, key)

        threads = [threading.Thread(target=work, args=(n,)) for n in range(1, 6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertLessEqual(cache.size(), 50)
        self.assertEqual(cache.pending, {})


class FakeWriteClient:
    def __init__(self, store):
        self.store = store
        self.calls = 0

    def request(self, url, method, path, body=None, headers=None):
        self.calls += 1
        if method == "DELETE":
            existed = self.store.pop(path, None) is not None
            return (200 if existed else 404), {"x-write-applied": "true"}, b""
        self.store[path] = (body, len(self.store) + 1, int(headers["X-Timestamp"]))
        return 200, {"x-write-applied": "true"}, b""


class CoordinatorCacheTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        obs.ACCESS_LOG = False
        cls.saved = (coordinator.quorum_read, coordinator.WRITE_CLIENT, coordinator.CACHE, coordinator.AUTH_SECRET)
        cls.store = {}
        cls.reads = 0

        def quorum_read(sid, urls, path, trace="-"):
            cls.reads += 1
            item = cls.store.get(path)
            if item is None:
                return (0, 0), 404, b""
            return (item[2], item[1]), 200, item[0]

        coordinator.quorum_read = quorum_read
        coordinator.WRITE_CLIENT = FakeWriteClient(cls.store)
        coordinator.AUTH_SECRET = ""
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
        coordinator.quorum_read, coordinator.WRITE_CLIENT, coordinator.CACHE, coordinator.AUTH_SECRET = cls.saved
        coordinator.RING.remove("shard-a")
        coordinator.SHARDS.clear()
        coordinator.TABLES.clear()

    def setUp(self):
        self.store.clear()
        type(self).reads = 0
        coordinator.CACHE = ReadCache(max_entries=100, ttl=60)

    def call(self, method, key, data=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/tables/t/records/{key}", method=method, data=data)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    def test_second_read_is_a_hit_and_skips_the_store(self):
        self.call("POST", "k", b"hello")
        s1, d1, h1 = self.call("GET", "k")
        s2, d2, h2 = self.call("GET", "k")
        self.assertEqual((s1, d1, h1["X-Cache"]), (200, b"hello", "MISS"))
        self.assertEqual((s2, d2, h2["X-Cache"]), (200, b"hello", "HIT"))
        self.assertEqual(self.reads, 1)
        self.assertEqual((h1["X-Version"], h1["X-Timestamp"]), (h2["X-Version"], h2["X-Timestamp"]))

    def test_update_invalidates(self):
        self.call("POST", "k", b"one")
        self.call("GET", "k")
        self.call("PUT", "k", b"two")
        s, d, h = self.call("GET", "k")
        self.assertEqual((d, h["X-Cache"]), (b"two", "MISS"))
        self.assertEqual(self.call("GET", "k")[1], b"two")

    def test_delete_invalidates(self):
        self.call("POST", "k", b"one")
        self.call("GET", "k")
        self.assertEqual(self.call("DELETE", "k")[0], 200)
        self.assertEqual(self.call("GET", "k")[0], 404)

    def test_missing_key_is_not_cached(self):
        self.assertEqual(self.call("GET", "nope")[0], 404)
        self.call("POST", "nope", b"now")
        s, d, h = self.call("GET", "nope")
        self.assertEqual((s, d), (200, b"now"))

    def test_large_value_is_served_but_not_cached(self):
        coordinator.CACHE = ReadCache(max_entries=10, ttl=60, max_value_bytes=4)
        self.call("POST", "big", b"123456789")
        self.assertEqual(self.call("GET", "big")[2]["X-Cache"], "MISS")
        self.assertEqual(self.call("GET", "big")[2]["X-Cache"], "MISS")

    def test_disabled_cache_changes_nothing(self):
        coordinator.CACHE = ReadCache()
        self.call("POST", "k", b"v")
        s, d, h = self.call("GET", "k")
        self.assertEqual((s, d), (200, b"v"))
        self.assertIsNone(h["X-Cache"])
        self.call("GET", "k")
        self.assertEqual(self.reads, 2)

    def test_hit_still_requires_authorization(self):
        coordinator.AUTH_SECRET = "s" * 32
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}/tables/t/records/k")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 401)
        finally:
            coordinator.AUTH_SECRET = ""

    def test_counters_are_exported(self):
        self.call("POST", "m", b"v")
        self.call("GET", "m")
        self.call("GET", "m")
        text = obs.render()
        self.assertIn("kv_cache_hits_total", text)
        self.assertIn("kv_cache_misses_total", text)


if __name__ == "__main__":
    unittest.main()

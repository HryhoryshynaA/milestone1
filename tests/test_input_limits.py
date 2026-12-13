import http.client
import os
import sys
import threading
import unittest
from urllib.parse import quote

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import auth
import coordinator
import obs
from common import Server

SECRET = "s" * 32


class FakeWriteClient:
    def request(self, url, method, path, body=None, headers=None):
        return 200, {"x-write-applied": "true"}, b""


class InputLimitsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        obs.ACCESS_LOG = False
        cls.saved = (coordinator.quorum_read, coordinator.WRITE_CLIENT, coordinator.AUTH_SECRET,
                     coordinator.MAX_BODY_BYTES, coordinator.RATE_LIMIT_RPS)
        coordinator.quorum_read = lambda sid, urls, path, trace="-": ((1, 1), 200, b"v")
        coordinator.WRITE_CLIENT = FakeWriteClient()
        coordinator.AUTH_SECRET = SECRET
        coordinator.MAX_BODY_BYTES = 100
        coordinator.RATE_LIMIT_RPS = 0.0
        coordinator.TABLES["t"] = {"name": "t"}
        coordinator.RING.add("shard-a")
        coordinator.SHARDS["shard-a"] = {"leader": "http://leader", "replicas": {"a1": {"url": "http://leader"}}}
        cls.server = Server(("127.0.0.1", 0), coordinator.Coordinator)
        cls.port = cls.server.server_address[1]
        cls.token = auth.issue(SECRET, "writer", ["read", "create", "update"], ["t"])
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        (coordinator.quorum_read, coordinator.WRITE_CLIENT, coordinator.AUTH_SECRET,
         coordinator.MAX_BODY_BYTES, coordinator.RATE_LIMIT_RPS) = cls.saved
        coordinator.RING.remove("shard-a")
        coordinator.SHARDS.clear()
        coordinator.TABLES.clear()

    def call(self, method, path, body=None, chunked=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Authorization": "Bearer " + self.token}
        try:
            if chunked:
                conn.putrequest(method, path)
                for k, v in headers.items():
                    conn.putheader(k, v)
                conn.putheader("Transfer-Encoding", "chunked")
                conn.endheaders()
                try:
                    for i in range(0, len(body), 40):
                        part = body[i:i + 40]
                        conn.send(b"%x\r\n%s\r\n" % (len(part), part))
                    conn.send(b"0\r\n\r\n")
                except (BrokenPipeError, ConnectionResetError):
                    pass
            else:
                conn.request(method, path, body=body, headers=headers)
            r = conn.getresponse()
            return r.status, r.read()
        finally:
            conn.close()

    def test_small_body_is_accepted(self):
        self.assertEqual(self.call("PUT", "/tables/t/records/k", b"x" * 100)[0], 200)

    def test_large_body_is_refused_with_413(self):
        status, data = self.call("PUT", "/tables/t/records/k", b"x" * 101)
        self.assertEqual(status, 413)
        self.assertIn(b"100", data)

    def test_large_chunked_body_is_refused_with_413(self):
        self.assertEqual(self.call("PUT", "/tables/t/records/k", b"x" * 500, chunked=True)[0], 413)

    def test_small_chunked_body_is_accepted(self):
        self.assertEqual(self.call("PUT", "/tables/t/records/k", b"x" * 60, chunked=True)[0], 200)

    def test_server_still_works_after_a_413(self):
        self.call("PUT", "/tables/t/records/k", b"x" * 500)
        self.assertEqual(self.call("GET", "/tables/t/records/k")[0], 200)

    def test_normal_keys_are_accepted(self):
        for key in ("user:42", "a b", "ключ", "a" * 256, "x/y/z"):
            with self.subTest(key=key):
                path = "/tables/t/records/" + quote(key, safe="/")
                self.assertEqual(self.call("GET", path)[0], 200)

    def test_long_key_is_refused_with_400(self):
        self.assertEqual(self.call("GET", "/tables/t/records/" + "a" * 257)[0], 400)

    def test_control_characters_in_a_key_are_refused(self):
        for encoded in ("a%00b", "a%0ab", "a%1fb", "a%7fb", "k%0a"):
            with self.subTest(key=encoded):
                self.assertEqual(self.call("GET", "/tables/t/records/" + encoded)[0], 400)

    def test_limits_apply_to_every_write_method(self):
        for method in ("POST", "PUT"):
            with self.subTest(method=method):
                self.assertEqual(self.call(method, "/tables/t/records/k", b"x" * 101)[0], 413)
                self.assertEqual(self.call(method, "/tables/t/records/a%0ab", b"x")[0], 400)


if __name__ == "__main__":
    unittest.main()

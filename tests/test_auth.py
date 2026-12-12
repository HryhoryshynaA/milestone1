import base64
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import auth
import coordinator
from common import Server

SECRET = "test-secret"


def b64(obj):
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()


class TokenTest(unittest.TestCase):
    def test_round_trip_keeps_claims(self):
        token = auth.issue(SECRET, "claude", ["read", "create"], ["agent"], ttl=60, now=1000)
        claims = auth.verify(SECRET, token, now=1010)
        self.assertEqual((claims["sub"], claims["scopes"], claims["tables"]), ("claude", ["create", "read"], ["agent"]))

    def test_expired_token_is_rejected(self):
        token = auth.issue(SECRET, "claude", ["read"], ttl=60, now=1000)
        with self.assertRaises(auth.AuthError):
            auth.verify(SECRET, token, now=1060)

    def test_wrong_secret_is_rejected(self):
        token = auth.issue(SECRET, "claude", ["read"], now=1000)
        with self.assertRaises(auth.AuthError):
            auth.verify("other", token, now=1001)

    def test_tampered_scopes_break_the_signature(self):
        head, body, sig = auth.issue(SECRET, "claude", ["read"], now=1000).split(".")
        claims = json.loads(base64.urlsafe_b64decode(body + "=="))
        claims["scopes"] = ["admin"]
        with self.assertRaises(auth.AuthError):
            auth.verify(SECRET, f"{head}.{b64(claims)}.{sig}", now=1001)

    def test_alg_none_is_rejected(self):
        claims = {"sub": "x", "scopes": ["admin"], "tables": ["*"], "exp": 9999999999}
        with self.assertRaises(auth.AuthError):
            auth.verify(SECRET, f"{b64({'alg': 'none'})}.{b64(claims)}.", now=1)

    def test_garbage_is_rejected(self):
        for token in ("", "a.b", "a.b.c.d", "not-a-token"):
            with self.assertRaises(auth.AuthError):
                auth.verify(SECRET, token)

    def test_unknown_scope_cannot_be_issued(self):
        with self.assertRaises(ValueError):
            auth.issue(SECRET, "x", ["read", "root"])


class ScopeTest(unittest.TestCase):
    def test_route_to_scope_mapping(self):
        cases = [
            (("GET", "/tables/agent/records/k"), ("read", "agent")),
            (("HEAD", "/tables/agent/records/k"), ("read", "agent")),
            (("POST", "/tables/agent/records/k"), ("create", "agent")),
            (("PUT", "/tables/agent/records/k"), ("update", "agent")),
            (("DELETE", "/tables/agent/records/k"), ("delete", "agent")),
            (("POST", "/tables"), ("admin", None)),
            (("GET", "/shards"), ("cluster", None)),
            (("GET", "/migration"), ("cluster", None)),
            (("DELETE", "/shards/shard-c"), ("admin", None)),
            (("POST", "/rebalance"), ("admin", None)),
            (("GET", "/shards/shard-a/replicas"), (None, None)),
            (("POST", "/replicas"), (None, None)),
        ]
        for (method, path), expected in cases:
            self.assertEqual(auth.required(method, path), expected, f"{method} {path}")

    def test_scope_and_table_checks(self):
        claims = {"scopes": ["read", "create"], "tables": ["agent"]}
        self.assertTrue(auth.allows(claims, "read", "agent"))
        self.assertFalse(auth.allows(claims, "delete", "agent"))
        self.assertFalse(auth.allows(claims, "read", "usertable"))
        self.assertTrue(auth.allows({"scopes": ["admin"], "tables": ["*"]}, "delete", "anything"))
        self.assertFalse(auth.allows({"scopes": ["read"], "tables": ["*"]}, "cluster"))

    def test_every_profile_uses_known_scopes(self):
        for scopes in auth.PROFILES.values():
            self.assertFalse(set(scopes) - set(auth.SCOPES))


class CoordinatorAuthTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        coordinator.AUTH_SECRET = SECRET
        coordinator.TABLES["agent"] = {"name": "agent"}
        coordinator.TABLES["other"] = {"name": "other"}
        cls.server = Server(("127.0.0.1", 0), coordinator.Coordinator)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        coordinator.AUTH_SECRET = ""
        coordinator.TABLES.clear()

    def call(self, method, path, token=None, header="Authorization"):
        headers = {}
        if token:
            headers[header] = f"Bearer {token}" if header == "Authorization" else token
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=method, headers=headers,
                                     data=b"v" if method in ("POST", "PUT") else None)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as e:
            e.read()
            return e.code

    def token(self, scopes, tables=("agent",)):
        return auth.issue(SECRET, "tester", scopes, tables)

    def test_missing_token_is_401(self):
        self.assertEqual(self.call("GET", "/tables/agent/records/k"), 401)

    def test_bad_token_is_401(self):
        self.assertEqual(self.call("GET", "/tables/agent/records/k", "x.y.z"), 401)

    def test_expired_token_is_401(self):
        token = auth.issue(SECRET, "t", ["read"], ["agent"], ttl=-5)
        self.assertEqual(self.call("GET", "/tables/agent/records/k", token), 401)

    def test_missing_scope_is_403(self):
        self.assertEqual(self.call("POST", "/tables/agent/records/k", self.token(["read"])), 403)
        self.assertEqual(self.call("DELETE", "/tables/agent/records/k", self.token(["read", "create"])), 403)

    def test_other_table_is_403(self):
        self.assertEqual(self.call("GET", "/tables/other/records/k", self.token(["read"])), 403)

    def test_cluster_and_admin_endpoints_need_their_scopes(self):
        self.assertEqual(self.call("GET", "/shards", self.token(["read"])), 403)
        self.assertEqual(self.call("DELETE", "/shards/shard-a", self.token(["cluster"])), 403)
        self.assertEqual(self.call("POST", "/rebalance", self.token(["cluster"])), 403)
        self.assertEqual(self.call("POST", "/tables", self.token(["create"])), 403)

    def test_valid_token_passes_authorization(self):
        self.assertEqual(self.call("GET", "/tables/agent/records/k", self.token(["read"])), 503)
        self.assertEqual(self.call("GET", "/migration", self.token(["cluster"])), 200)

    def test_api_token_header_works_for_clients_that_cannot_send_bearer(self):
        self.assertEqual(self.call("GET", "/tables/agent/records/k", self.token(["read"]), "X-Api-Token"), 503)

    def test_probes_need_no_token(self):
        self.assertEqual(self.call("GET", "/health"), 503)
        self.assertEqual(self.call("GET", "/version"), 200)
        self.assertEqual(self.call("GET", "/metrics"), 200)


if __name__ == "__main__":
    unittest.main()

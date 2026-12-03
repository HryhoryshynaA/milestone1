"""Coordinator: table registry + router. Hashes table/pk onto the ring and forwards to a shard."""
import http.client
import json
import os
import re
import socket
import threading
from urllib.parse import quote, unquote, urlsplit

from common import BaseHandler, serve
from ring import Ring

RING = Ring(int(os.environ.get("VNODES", "128")))
SHARDS = {}   # shard id -> base url
TABLES = {}   # table name -> definition (dict)
LOCK = threading.RLock()
TABLES_FILE = os.environ.get("TABLES_FILE", "tables.json")
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_local = threading.local()


def load_tables():
    try:
        with open(TABLES_FILE) as f:
            TABLES.update(json.load(f))
    except (OSError, ValueError):
        pass


def save_tables():
    tmp = TABLES_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(TABLES, f)
    os.replace(tmp, TABLES_FILE)


def call(base_url, method, path, body=None):
    """HTTP call to a shard. One keep-alive connection per (thread, shard)."""
    conns = getattr(_local, "conns", None)
    if conns is None:
        conns = _local.conns = {}
    for attempt in (0, 1):
        c = conns.get(base_url)
        if c is None:
            u = urlsplit(base_url)
            c = conns[base_url] = http.client.HTTPConnection(u.hostname, u.port, timeout=5)
        try:
            if c.sock is None:
                c.connect()
                c.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            c.request(method, path, body=body)
            r = c.getresponse()
            return r.status, r.read()
        except (OSError, http.client.HTTPException):
            c.close()
            conns.pop(base_url, None)
            if attempt:
                raise


def data_path(key):
    return "/data/" + quote(key, safe="")


def rebalance(sources):
    """After the ring changed, move every key that now belongs to another shard."""
    moved = 0
    for sid, url in sources:
        _, raw = call(url, "GET", "/keys")
        for key in json.loads(raw):
            new = RING.get(key)
            if new == sid:
                continue
            status, value = call(url, "GET", data_path(key))
            if status != 200:
                continue
            call(SHARDS[new], "PUT", data_path(key), value)
            call(url, "DELETE", data_path(key))
            moved += 1
    return moved


def add_shard(sid, url):
    with LOCK:
        if sid in SHARDS:           # heartbeat or restart: same place on the ring, nothing moves
            SHARDS[sid] = url
            return {"id": sid, "moved": 0, "new": False}
        before = list(SHARDS.items())
        SHARDS[sid] = url
        RING.add(sid)
        return {"id": sid, "moved": rebalance(before), "new": True}


def remove_shard(sid):
    with LOCK:
        url = SHARDS[sid]
        if len(SHARDS) == 1:
            raise ValueError("cannot remove the last shard")
        RING.remove(sid)
        moved = rebalance([(sid, url)])
        del SHARDS[sid]
        return {"id": sid, "moved": moved}


class Coordinator(BaseHandler):
    def handle_any(self, method):
        try:
            raw = self.body()
            path = self.path.split("?")[0]
            if path == "/health":
                return self.send(200, "ok")
            if path == "/tables":
                return self.tables(method, raw)
            if path.startswith("/tables/"):
                parts = path.split("/", 4)  # ['', 'tables', name, 'records', pk]
                if len(parts) == 3 and method == "GET":
                    t = TABLES.get(parts[2])
                    return self.send(200, t) if t else self.send(404, {"error": "unknown table"})
                if len(parts) == 5 and parts[3] == "records" and parts[4]:
                    return self.record(method, parts[2], unquote(parts[4]), raw)
            if path == "/shards":
                return self.shards(method, raw)
            if path.startswith("/shards/") and method == "DELETE":
                sid = path[len("/shards/"):]
                if sid not in SHARDS:
                    return self.send(404, {"error": "unknown shard"})
                return self.send(200, remove_shard(sid))
            self.send(404, {"error": "not found"})
        except ValueError as e:
            self.send(409, {"error": str(e)})
        except (OSError, http.client.HTTPException) as e:
            self.send(502, {"error": f"shard unreachable: {e}"})
        except Exception as e:
            self.send(500, {"error": str(e)})

    def tables(self, method, raw):
        if method == "GET":
            return self.send(200, sorted(TABLES.values(), key=lambda t: t["name"]))
        if method != "POST":
            return self.send(405, {"error": "method not allowed"})
        d = json.loads(raw or b"{}")
        name = d.get("name", "")
        if not NAME_RE.match(name):
            return self.send(400, {"error": "name must match [A-Za-z0-9_-]{1,64}"})
        with LOCK:
            if name in TABLES:
                return self.send(409, {"error": "table exists"})
            TABLES[name] = {"name": name, "description": d.get("description", "")}
            save_tables()
        self.send(200, TABLES[name])

    def shards(self, method, raw):
        if method == "GET":
            out = []
            with LOCK:  # waits for a running rebalance, so the counts are consistent
                for sid, url in sorted(SHARDS.items()):
                    try:
                        keys = json.loads(call(url, "GET", "/count")[1])["count"]
                    except Exception:
                        keys = None
                    out.append({"id": sid, "url": url, "keys": keys})
            return self.send(200, out)
        if method != "POST":
            return self.send(405, {"error": "method not allowed"})
        d = json.loads(raw or b"{}")
        sid, url = d.get("id", ""), d.get("url", "")
        if not re.match(r"^[a-z0-9-]{1,32}$", sid) or not url.startswith("http://"):
            return self.send(400, {"error": "need id [a-z0-9-] and an http:// url"})
        call(url, "GET", "/health")  # shard must already be serving, else 502 and it retries
        self.send(200, add_shard(sid, url))

    def record(self, method, table, pk, raw):
        if method not in ("GET", "HEAD", "POST", "PUT", "DELETE"):
            return self.send(405, {"error": "method not allowed"})
        if table not in TABLES:
            return self.send(404, {"error": "unknown table"})
        key = f"{table}/{pk}"
        with LOCK:
            try:
                url = SHARDS[RING.get(key)]
            except LookupError:
                return self.send(503, {"error": "no shards registered"})
        status, data = call(url, method, data_path(key), raw if method in ("POST", "PUT") else None)
        self.send(status, data)


if __name__ == "__main__":
    load_tables()
    serve(Coordinator, int(os.environ.get("PORT", "8000")))

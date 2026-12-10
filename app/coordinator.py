"""Coordinator: table registry, router (ring), and quorum reader."""
import http.client
import itertools
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, unquote

from common import BaseHandler, Client, serve
from ring import Ring

RING = Ring(int(os.environ.get("VNODES", "128")))
R = int(os.environ.get("READ_QUORUM", "2"))      # replicas asked per read (ADR-0007)
SHARDS = {}     # shard id -> {"leader": url, "w": int, "replicas": {replica id: {"url", "role"}}}
RETIRED = set()
TABLES = {}
DOWN = {}       # replica url -> time until which it is tried last
RR = {}         # shard id -> counter that rotates which replicas serve reads
LOCK = threading.RLock()
TABLES_FILE = os.environ.get("TABLES_FILE", "tables.json")
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
CLIENT = Client(timeout=3)          # reads and admin calls
WRITE_CLIENT = Client(timeout=10)   # writes wait for the leader's commit (up to 5 s)
POOL = ThreadPoolExecutor(max_workers=64)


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


def data_path(key):
    return "/data/" + quote(key, safe="")


def try_get(url, path):
    """One replica's answer: (version, status, body), or None if it did not answer."""
    try:
        st, h, data = CLIENT.request(url, "GET", path)
        DOWN.pop(url, None)
        return int(h.get("x-version", "0")), st, data
    except (OSError, http.client.HTTPException):
        DOWN[url] = time.time() + 10
        return None


def quorum_read(sid, urls, path):
    """Ask R replicas (rotating, so every replica gets an equal share) and return the newest version."""
    if not urls:
        return None
    start = next(RR.setdefault(sid, itertools.count())) % len(urls)
    rotated = urls[start:] + urls[:start]
    now = time.time()
    order = [u for u in rotated if DOWN.get(u, 0) <= now] + [u for u in rotated if DOWN.get(u, 0) > now]
    results, i = [], 0
    while len(results) < R and i < len(order):
        batch = order[i:i + R - len(results)]      # if a replica did not answer, the next loop asks another one
        i += len(batch)
        results += [r for r in POOL.map(lambda u: try_get(u, path), batch) if r]
    return max(results, key=lambda r: r[0]) if len(results) >= R else None


def rebalance(sources):
    """After the ring changed, move every key that now belongs to another shard. Goes through the leaders."""
    moved = 0
    for sid, leader in sources:
        _, _, raw = WRITE_CLIENT.request(leader, "GET", "/keys")
        for key in json.loads(raw):
            new = RING.get(key)
            if new == sid:
                continue
            st, _, value = WRITE_CLIENT.request(leader, "GET", data_path(key))
            if st != 200:
                continue
            for _ in range(5):
                st, _, _ = WRITE_CLIENT.request(SHARDS[new]["leader"], "PUT", data_path(key), value)
                if st == 200:
                    break
                time.sleep(1)
            else:
                print("rebalance: could not move", key, flush=True)
                continue
            WRITE_CLIENT.request(leader, "DELETE", data_path(key))
            moved += 1
    return moved


def register(d):
    sid, rid, url, role = d["shard"], d["id"], d["url"], d["role"]
    w, n = int(d.get("w", 2)), int(d.get("n", 3))
    if role == "leader" and R + w <= n:
        raise ValueError(f"R + W must be greater than N, got R={R} W={w} N={n}")
    with LOCK:
        if sid in RETIRED:
            return None
        g = SHARDS.setdefault(sid, {"leader": None, "w": w, "replicas": {}})
        g["replicas"][rid] = {"url": url, "role": role}
        if role == "leader":
            g["leader"], g["w"] = url, w
        moved = 0
        # a shard joins the ring once it has a leader and enough replicas to commit writes
        if g["leader"] and len(g["replicas"]) >= g["w"] and sid not in RING.shards():
            before = [(s, SHARDS[s]["leader"]) for s in RING.shards()]
            RING.add(sid)
            moved = rebalance(before)
        return {"moved": moved}


def remove_shard(sid):
    with LOCK:
        if len(RING.shards()) == 1:
            raise ValueError("cannot remove the last shard")
        leader = SHARDS[sid]["leader"]
        RING.remove(sid)
        moved = rebalance([(sid, leader)])
        RETIRED.add(sid)          # its replicas keep sending heartbeats, we answer 410 Gone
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
            if path == "/replicas" and method == "POST":
                return self.replicas(raw)
            if path == "/shards" and method == "GET":
                return self.shards()
            if path.startswith("/shards/"):
                parts = path.split("/")
                if len(parts) == 4 and parts[3] == "replicas" and method == "GET":
                    g = SHARDS.get(parts[2])          # no lock on purpose: leaders call this during a rebalance
                    if not g:
                        return self.send(404, {"error": "unknown shard"})
                    return self.send(200, [{"id": k, **v} for k, v in list(g["replicas"].items())])
                if len(parts) == 3 and method == "DELETE":
                    if parts[2] not in SHARDS:
                        return self.send(404, {"error": "unknown shard"})
                    return self.send(200, remove_shard(parts[2]))
            self.send(404, {"error": "not found"})
        except ValueError as e:
            self.send(409, {"error": str(e)})
        except (OSError, http.client.HTTPException) as e:
            self.send(502, {"error": f"replica unreachable: {e}"})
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

    def replicas(self, raw):
        try:
            d = json.loads(raw or b"{}")
            if not (re.match(r"^[a-z0-9-]{1,32}$", d["shard"]) and re.match(r"^[a-z0-9-]{1,32}$", d["id"])
                    and d["url"].startswith("http://") and d["role"] in ("leader", "follower")):
                raise ValueError("bad shard, id, url or role")
            out = register(d)
        except (ValueError, KeyError) as e:
            return self.send(400, {"error": str(e)})
        if out is None:
            return self.send(410, {"error": "shard was removed"})
        self.send(200, out)

    def shards(self):
        out = []
        with LOCK:   # waits for a running rebalance, so the numbers are consistent
            for sid, g in sorted(SHARDS.items()):
                reps = []
                for rid in sorted(g["replicas"]):
                    r = g["replicas"][rid]
                    info = {"id": rid, "url": r["url"], "role": r["role"], "applied": None, "received": None, "reads": None}
                    try:
                        s = json.loads(CLIENT.request(r["url"], "GET", "/status")[2])
                        info.update(applied=s["applied"], received=s["received"], reads=s["reads"])
                    except Exception:
                        pass
                    reps.append(info)
                try:
                    keys = json.loads(CLIENT.request(g["leader"], "GET", "/count")[2])["count"]
                except Exception:
                    keys = None
                out.append({"id": sid, "in_ring": sid in RING.shards(), "keys": keys, "replicas": reps})
        self.send(200, out)

    def record(self, method, table, pk, raw):
        if method not in ("GET", "HEAD", "POST", "PUT", "DELETE"):
            return self.send(405, {"error": "method not allowed"})
        if table not in TABLES:
            return self.send(404, {"error": "unknown table"})
        key = f"{table}/{pk}"
        with LOCK:
            try:
                sid = RING.get(key)
            except LookupError:
                return self.send(503, {"error": "no shards registered"})
            g = SHARDS[sid]
            leader = g["leader"]
            urls = [g["replicas"][r]["url"] for r in sorted(g["replicas"])]
        path = data_path(key)
        if method in ("POST", "PUT", "DELETE"):       # writes: always the leader
            status, _, data = WRITE_CLIENT.request(leader, method, path, raw if method != "DELETE" else None)
            return self.send(status, data)
        best = quorum_read(sid, urls, path)           # reads: newest version among R replicas
        if best is None:
            return self.send(503, {"error": f"fewer than {R} replicas answered"})
        ver, status, data = best
        self.send(200 if status == 200 else 404, data if status == 200 else b"", {"X-Version": str(ver)})


if __name__ == "__main__":
    load_tables()
    serve(Coordinator, int(os.environ.get("PORT", "8000")))

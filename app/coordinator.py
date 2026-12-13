import http.client
import itertools
import json
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, unquote

import auth
import obs
from cache import ReadCache
from ratelimit import TokenBuckets
from common import BaseHandler, BodyTooLarge, Client, serve
from ring import Ring

RING = Ring(int(os.environ.get("VNODES", "128")))
PREV = None
MIGRATION = {"state": "idle", "kind": None, "shard": None, "started": None, "finished": None,
             "total": 0, "moved": 0, "failed": 0}
MIG_LOCK = threading.Lock()
MIGRATION_WORKERS = int(os.environ.get("MIGRATION_WORKERS", "4"))
AUTH_SECRET = os.environ.get("AUTH_SECRET", "")
R = int(os.environ.get("READ_QUORUM", "2"))
SHARDS = {}
RETIRED = set()
LIMITER = TokenBuckets()
RATE_LIMIT_RPS = float(os.environ.get("RATE_LIMIT_RPS", "0"))
RATE_LIMIT_BURST = int(os.environ.get("RATE_LIMIT_BURST", "0"))
CLIENT_LABEL = re.compile(r"[^A-Za-z0-9_.:@-]")
CACHE = ReadCache(int(os.environ.get("CACHE_MAX_ENTRIES", "0")), float(os.environ.get("CACHE_TTL_SECONDS", "5")),
                  int(os.environ.get("CACHE_MAX_VALUE_BYTES", "4096")))
TABLES = {}
DOWN = {}
RR = {}
LOCK = threading.RLock()
TABLES_FILE = os.environ.get("TABLES_FILE", "tables.json")
MAX_BODY_BYTES = int(os.environ.get("MAX_BODY_BYTES", str(1024 * 1024)))
MAX_KEY_LENGTH = int(os.environ.get("MAX_KEY_LENGTH", "256"))
KEY_RE = re.compile(r"[^\x00-\x1f\x7f]{1,%d}" % MAX_KEY_LENGTH)
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
CLIENT = Client(timeout=3)
WRITE_CLIENT = Client(timeout=10)
POOL = ThreadPoolExecutor(max_workers=64)
obs.SERVICE = "coordinator"
WRITER_ID = os.environ.get("WRITER_ID", "coord-1")
_ts_lock = threading.Lock()
_last_ts = 0


def next_ts():
    global _last_ts
    with _ts_lock:
        _last_ts = max(int(time.time() * 1_000_000), _last_ts + 1)
        return _last_ts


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


def try_get(url, path, trace="-"):
    try:
        st, h, data = CLIENT.request(url, "GET", path, headers={"X-Trace-Id": trace})
        DOWN.pop(url, None)
        return (int(h.get("x-timestamp", "0")), int(h.get("x-version", "0"))), st, data
    except (OSError, http.client.HTTPException):
        DOWN[url] = time.time() + 10
        return None


def quorum_read(sid, urls, path, trace="-"):
    if not urls:
        return None
    start = next(RR.setdefault(sid, itertools.count())) % len(urls)
    rotated = urls[start:] + urls[:start]
    now = time.time()
    order = [u for u in rotated if DOWN.get(u, 0) <= now] + [u for u in rotated if DOWN.get(u, 0) > now]
    results, i = [], 0
    while len(results) < R and i < len(order):
        batch = order[i:i + R - len(results)]
        i += len(batch)
        results += [r for r in POOL.map(lambda u: try_get(u, path, trace), batch) if r]
    return max(results, key=lambda r: r[0]) if len(results) >= R else None


def put_with_retry(dst, path, value, headers):
    for _ in range(5):
        st, _, _ = WRITE_CLIENT.request(dst, "PUT", path, value, headers)
        if st == 200:
            return True
        time.sleep(1)
    return False


def move_key(key, src, dst, th):
    path = data_path(key)
    for _ in range(3):
        st, h, value = WRITE_CLIENT.request(src, "GET", path, headers=th)
        if st != 200:
            return True
        stamp = {**th, "X-Timestamp": h.get("x-timestamp", "0"), "X-Writer": h.get("x-writer", "")}
        if not put_with_retry(dst, path, value, stamp):
            return False
        st2, h2, _ = WRITE_CLIENT.request(src, "HEAD", path, headers=th)
        if st2 == 200 and h2.get("x-timestamp") == h.get("x-timestamp"):
            WRITE_CLIENT.request(src, "DELETE", path, headers=th)
            return True
        if st2 == 404:
            tombstone = {**th, "X-Timestamp": h2.get("x-timestamp", "0"), "X-Writer": h2.get("x-writer", "")}
            WRITE_CLIENT.request(dst, "DELETE", path, headers=tombstone)
            return True
    return False


def migrate_one(key, src, dst_sid, th):
    try:
        with LOCK:
            dst = SHARDS[dst_sid]["leader"]
        ok = move_key(key, src, dst, th)
    except (OSError, http.client.HTTPException, KeyError) as e:
        obs.log("migration_key_failed", th["X-Trace-Id"], key=key, error=str(e))
        ok = False
    with MIG_LOCK:
        MIGRATION["moved" if ok else "failed"] += 1


def run_migration():
    global PREV
    trace = "migration-" + obs.new_trace_id()[:8]
    th = {"X-Trace-Id": trace}
    try:
        with LOCK:
            sources = [(sid, g["leader"]) for sid, g in SHARDS.items() if g["leader"]]
        plan = []
        for sid, leader in sources:
            keys = json.loads(WRITE_CLIENT.request(leader, "GET", "/keys", headers=th)[2])
            plan += [(k, leader, RING.get(k)) for k in keys if RING.get(k) != sid]
        with MIG_LOCK:
            MIGRATION["total"] = len(plan)
        with ThreadPoolExecutor(MIGRATION_WORKERS) as pool:
            list(pool.map(lambda p: migrate_one(p[0], p[1], p[2], th), plan))
    except Exception as e:
        obs.log("migration_failed", trace, error=str(e))
        with MIG_LOCK:
            MIGRATION["failed"] += 1
    with LOCK:
        clean = MIGRATION["failed"] == 0
        MIGRATION["finished"] = time.time()
        MIGRATION["state"] = "idle" if clean else "partial"
        if clean:
            PREV = None
            for sid in [s for s, g in SHARDS.items() if g.get("draining")]:
                RETIRED.add(sid)
                del SHARDS[sid]
    obs.log("migration_finished", trace, **{k: MIGRATION[k] for k in ("kind", "shard", "total", "moved", "failed", "state")})


def begin_migration(kind, target, prev):
    global PREV
    PREV = prev
    with MIG_LOCK:
        MIGRATION.update(state="running", kind=kind, shard=target, started=time.time(), finished=None,
                         total=0, moved=0, failed=0)
    threading.Thread(target=run_migration, daemon=True).start()


def prev_owner(key, sid):
    prev = PREV
    if prev is None or not prev.shards():
        return None
    old = prev.get(key)
    return old if old != sid and old in SHARDS else None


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
        eligible = g["leader"] and len(g["replicas"]) >= g["w"] and sid not in RING.shards() and not g.get("draining")
        if eligible and MIGRATION["state"] != "running":
            prev = RING.copy()
            RING.add(sid)
            if prev.shards():
                begin_migration("join", sid, prev)
        return {"in_ring": sid in RING.shards(), "migration": MIGRATION["state"]}


def remove_shard(sid):
    with LOCK:
        if MIGRATION["state"] == "running":
            raise ValueError("a migration is already running")
        if sid not in RING.shards():
            raise ValueError("shard is not in the ring")
        if len(RING.shards()) == 1:
            raise ValueError("cannot remove the last shard")
        prev = RING.copy()
        RING.remove(sid)
        SHARDS[sid]["draining"] = True
        begin_migration("drain", sid, prev)
        return {"id": sid, "state": "draining"}


def rebalance():
    with LOCK:
        if MIGRATION["state"] == "running":
            raise ValueError("a migration is already running")
        begin_migration("rebalance", None, PREV or RING.copy())
        return {"state": "running"}


def shard_status():
    out = []
    for sid, g in sorted(list(SHARDS.items())):
        reps = []
        for rid in sorted(list(g["replicas"])):
            r = g["replicas"][rid]
            info = {"id": rid, "url": r["url"], "role": r["role"], "up": False, "applied": None, "received": None, "reads": None}
            try:
                s = json.loads(CLIENT.request(r["url"], "GET", "/status")[2])
                info.update(up=True, applied=s["applied"], received=s["received"], reads=s["reads"])
            except Exception:
                pass
            reps.append(info)
        leader_applied = next((r["applied"] for r in reps if r["url"] == g["leader"] and r["applied"] is not None), None)
        for r in reps:
            r["lag"] = None if leader_applied is None or r["applied"] is None else leader_applied - r["applied"]
        try:
            keys = json.loads(CLIENT.request(g["leader"], "GET", "/count")[2])["count"]
        except Exception:
            keys = None
        out.append({"id": sid, "in_ring": sid in RING.shards(), "draining": bool(g.get("draining")),
                    "keys": keys, "replicas": reps})
    return out


def collect():
    st = shard_status()
    keys = [({"shard": s["id"]}, s["keys"] if s["keys"] is not None else -1) for s in st]
    ring = [({"shard": s["id"]}, int(s["in_ring"])) for s in st]
    up = [({"shard": s["id"], "replica": r["id"], "role": r["role"]}, int(r["up"])) for s in st for r in s["replicas"]]
    lines = obs.gauge_lines("kv_shard_keys", "Keys held by the shard leader (-1 = leader unreachable)", keys)
    lines += obs.gauge_lines("kv_shard_in_ring", "1 if the shard takes part in the hash ring", ring)
    lines += obs.gauge_lines("kv_replica_up", "1 if the coordinator can reach the replica", up)
    lines += obs.gauge_lines("kv_shards_in_ring", "Shards taking part in the hash ring", [({}, len(RING.shards()))])
    with MIG_LOCK:
        mig = dict(MIGRATION)
    lines += obs.gauge_lines("kv_migration_running", "1 while keys are being moved between shards", [({}, int(mig["state"] == "running"))])
    lines += obs.gauge_lines("kv_migration_keys_total", "Keys to move in the current or last migration", [({}, mig["total"])])
    lines += obs.gauge_lines("kv_migration_keys_moved", "Keys moved so far in the current or last migration", [({}, mig["moved"])])
    lines += obs.gauge_lines("kv_migration_keys_failed", "Keys that could not be moved in the current or last migration", [({}, mig["failed"])])
    lines += obs.gauge_lines("kv_cache_entries", "Records held in the coordinator read cache", [({}, CACHE.size())])
    return lines


class Coordinator(BaseHandler):
    rate_headers = None

    def send(self, code, data=b"", headers=None):
        if self.rate_headers:
            headers = {**self.rate_headers, **(headers or {})}
        super().send(code, data, headers)

    def quota(self):
        claims = self.claims or {}
        try:
            rps = float(claims["rps"]) if "rps" in claims else RATE_LIMIT_RPS
            burst = int(claims["burst"]) if "burst" in claims else RATE_LIMIT_BURST
        except (TypeError, ValueError):
            return None
        if rps <= 0:
            return None
        return rps, burst if burst >= 1 else max(1, int(rps))

    def throttle(self):
        quota = self.quota()
        if quota is None:
            return True
        key = self.principal or self.client_address[0]
        label = CLIENT_LABEL.sub("_", key)[:64]
        d = LIMITER.take(key, *quota)
        self.rate_headers = {"X-RateLimit-Limit": str(d.limit), "X-RateLimit-Remaining": str(d.remaining),
                             "X-RateLimit-Reset": str(math.ceil(d.reset))}
        if d.allowed:
            obs.inc("kv_ratelimit_allowed_total", client=label)
            return True
        obs.inc("kv_ratelimit_rejected_total", client=label)
        wait = max(1, math.ceil(d.retry_after))
        self.rate_headers["Retry-After"] = str(wait)
        self.send(429, {"error": "rate limit exceeded", "retry_after_seconds": wait})
        return False

    def health(self):
        in_ring = len(RING.shards())
        return in_ring > 0, {"shards_in_ring": in_ring, "migration": MIGRATION["state"]}

    def authorize(self, method, path):
        scope, table = auth.required(method, path)
        if scope is None or not AUTH_SECRET:
            return True
        header = self.headers.get("Authorization", "")
        token = header[7:] if header.startswith("Bearer ") else self.headers.get("X-Api-Token", "")
        if not token:
            self.send(401, {"error": "missing bearer token"}, {"WWW-Authenticate": "Bearer"})
            return False
        try:
            self.claims = auth.verify(AUTH_SECRET, token)
        except auth.AuthError as e:
            self.send(401, {"error": str(e)}, {"WWW-Authenticate": 'Bearer error="invalid_token"'})
            return False
        self.principal = self.claims["sub"]
        if not auth.allows(self.claims, scope, table):
            detail = f" on table '{table}'" if table else ""
            self.send(403, {"error": f"token does not grant '{scope}'{detail}"})
            return False
        return True

    def handle_any(self, method):
        self.rate_headers = None
        try:
            raw = self.body(MAX_BODY_BYTES)
            path = self.path.split("?")[0]
            if not self.authorize(method, path):
                return
            if path == "/migration" and method == "GET":
                with MIG_LOCK:
                    return self.send(200, {**MIGRATION, "ring": RING.shards(), "fallback_active": PREV is not None})
            if path == "/rebalance" and method == "POST":
                return self.send(202, rebalance())
            if path == "/tables":
                return self.tables(method, raw)
            if path.startswith("/tables/"):
                parts = path.split("/", 4)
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
                    g = SHARDS.get(parts[2])
                    if not g:
                        return self.send(404, {"error": "unknown shard"})
                    return self.send(200, [{"id": k, **v} for k, v in list(g["replicas"].items())])
                if len(parts) == 3 and method == "DELETE":
                    if parts[2] not in SHARDS:
                        return self.send(404, {"error": "unknown shard"})
                    return self.send(202, remove_shard(parts[2]))
            self.send(404, {"error": "not found"})
        except BodyTooLarge:
            self.close_connection = True
            self.send(413, {"error": f"body larger than {MAX_BODY_BYTES} bytes"})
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
        with LOCK:
            self.send(200, shard_status())

    def stamp(self):
        trusted = not AUTH_SECRET or (self.claims is not None and "admin" in self.claims["scopes"])
        raw_ts = self.headers.get("X-Timestamp") if trusted else None
        ts = int(raw_ts) if raw_ts else next_ts()
        default_writer = self.claims["sub"] if self.claims else WRITER_ID
        writer = (self.headers.get("X-Writer") if trusted else None) or default_writer
        return {"X-Trace-Id": self.trace, "X-Timestamp": str(ts), "X-Writer": writer}

    def record(self, method, table, pk, raw):
        if method not in ("GET", "HEAD", "POST", "PUT", "DELETE"):
            return self.send(405, {"error": "method not allowed"})
        if not self.throttle():
            return
        if table not in TABLES:
            return self.send(404, {"error": "unknown table"})
        if not KEY_RE.fullmatch(pk):
            return self.send(400, {"error": f"key must be 1-{MAX_KEY_LENGTH} characters without control characters"})
        key = f"{table}/{pk}"
        with LOCK:
            try:
                sid = RING.get(key)
            except LookupError:
                return self.send(503, {"error": "no shards registered"})
            g = SHARDS[sid]
            leader = g["leader"]
            urls = [g["replicas"][r]["url"] for r in sorted(g["replicas"])]
            old = prev_owner(key, sid)
            old_g = SHARDS[old] if old else None
            old_leader = old_g["leader"] if old_g else None
            old_urls = [old_g["replicas"][r]["url"] for r in sorted(old_g["replicas"])] if old_g else []
        path = data_path(key)
        if method in ("POST", "PUT", "DELETE"):
            try:
                hdr = self.stamp()
            except ValueError:
                return self.send(400, {"error": "X-Timestamp must be an integer (microseconds)"})
            if method == "POST" and old:
                existing = quorum_read(old, old_urls, path, self.trace)
                if existing is None:
                    return self.send(503, {"error": "cannot verify the key on the shard that is being drained"})
                if existing[1] == 200:
                    return self.send(409, b"key exists")
            body = raw if method != "DELETE" else None
            try:
                status, h, data = WRITE_CLIENT.request(leader, method, path, body, hdr)
                if method == "DELETE" and old:
                    old_status, _, _ = WRITE_CLIENT.request(old_leader, "DELETE", path, None, hdr)
                    if status == 404 and old_status == 200:
                        status, data = 200, b""
            finally:
                CACHE.invalidate(key)
            return self.send(status, data, {"X-Timestamp": hdr["X-Timestamp"],
                                            "X-Write-Applied": h.get("x-write-applied", "true") if status == 200 else "false"})
        use_cache = method == "GET" and CACHE.enabled
        token = None
        if use_cache:
            hit = CACHE.get(key)
            if hit is not None:
                obs.inc("kv_cache_hits_total")
                return self.send(200, hit[0], {"X-Version": str(hit[1]), "X-Timestamp": str(hit[2]), "X-Cache": "HIT"})
            obs.inc("kv_cache_misses_total")
            token = CACHE.begin(key)
        try:
            return self.read_record(sid, urls, old, old_urls, path, key, token)
        finally:
            if token is not None:
                CACHE.end(key, token)

    def read_record(self, sid, urls, old, old_urls, path, key, token):
        best = quorum_read(sid, urls, path, self.trace)
        if best is None:
            return self.send(503, {"error": f"fewer than {R} replicas answered"})
        if best[1] != 200 and old:
            fallback = quorum_read(old, old_urls, path, self.trace)
            if fallback is not None and fallback[1] == 200:
                best = fallback
        (ts, ver), status, data = best
        headers = {"X-Version": str(ver), "X-Timestamp": str(ts)}
        if token is not None:
            headers["X-Cache"] = "MISS"
            if status == 200:
                evicted = CACHE.put(key, token, data, ver, ts)
                if evicted:
                    obs.inc("kv_cache_evictions_total", evicted)
        self.send(200 if status == 200 else 404, data if status == 200 else b"", headers)


if __name__ == "__main__":
    obs.register_collector(collect)
    load_tables()
    serve(Coordinator, int(os.environ.get("PORT", "8000")))

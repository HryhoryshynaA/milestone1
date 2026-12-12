import base64
import json
import os
import threading
import time
from urllib.parse import unquote

import obs
from common import BaseHandler, Client, serve

SHARD = os.environ.get("SHARD", "shard-a")
RID = os.environ.get("REPLICA_ID", "r1")
ROLE = os.environ.get("ROLE", "follower")
PORT = int(os.environ.get("PORT", "9000"))
SELF_URL = os.environ.get("SELF_URL", f"http://127.0.0.1:{PORT}")
COORD = os.environ.get("COORDINATOR_URL", "")
W = int(os.environ.get("WRITE_QUORUM", "2"))
N = int(os.environ.get("REPLICATION_FACTOR", "3"))
DATA_DIR = os.environ.get("DATA_DIR", "./data")
FSYNC = os.environ.get("FSYNC", "1") == "1"
COMMIT_TIMEOUT = float(os.environ.get("COMMIT_TIMEOUT", "5"))
BATCH = 500
obs.SERVICE = os.environ.get("SERVICE_NAME", RID)


def encode(o, k, v, t=0, w=""):
    return json.dumps({"o": o, "k": k, "v": None if v is None else base64.b64encode(v).decode(), "t": t, "w": w})


def decode(e):
    return e["o"], e["k"], None if e["v"] is None else base64.b64decode(e["v"]), e.get("t", 0), e.get("w", "")


class State:

    def __init__(self, data_dir, fsync=True):
        os.makedirs(data_dir, exist_ok=True)
        self.path = os.path.join(data_dir, "log.jsonl")
        self.fsync = fsync
        self.log = []
        self.store = {}
        self.stamps = {}
        self._recover()
        self.file = open(self.path, "ab")

    def _recover(self):
        if not os.path.exists(self.path):
            return
        good = 0
        with open(self.path, "rb") as f:
            for line in f:
                try:
                    o, k, v, t, w = decode(json.loads(line))
                    if not line.endswith(b"\n") or o != len(self.log) + 1:
                        raise ValueError("bad line")
                except (ValueError, KeyError, TypeError):
                    break
                self._apply(o, k, v, t, w)
                good += len(line)
        if good != os.path.getsize(self.path):
            with open(self.path, "r+b") as f:
                f.truncate(good)

    def _apply(self, o, k, v, t=0, w=""):
        self.log.append((o, k, v, t, w))
        self.store[k] = (o, v)
        self.stamps[k] = (t, w)

    def append(self, entries):
        self.file.write("".join(encode(*e) + "\n" for e in entries).encode())
        self.file.flush()
        if self.fsync:
            os.fsync(self.file.fileno())
        for e in entries:
            self._apply(*e)


STATE = None
LOCK = threading.Lock()
COND = threading.Condition()
MATCH = {}
RECEIVED = 0
READS = 0
CLIENT = Client(timeout=3)
REG = Client(timeout=60)


def leader_write(method, key, data, ts=None, writer="", trace="-"):
    ts = int(time.time() * 1_000_000) if ts is None else ts
    with LOCK:
        cur = STATE.store.get(key)
        exists = cur is not None and cur[1] is not None
        if method == "POST" and exists:
            return 409, b"key exists", False
        if method == "DELETE" and not exists:
            return 404, b"not found", False
        stamp = STATE.stamps.get(key)
        if stamp is not None and (ts, writer) < stamp:
            obs.inc("kv_lww_discarded_total", method=method)
            obs.log("lww_discarded", trace, key=key, incoming=[ts, writer], current=list(stamp))
            return 200, b"", False
        o = len(STATE.log) + 1
        STATE.append([(o, key, None if method == "DELETE" else data, ts, writer)])
    with COND:
        COND.notify_all()
        need = W - 1
        ok = COND.wait_for(lambda: sum(1 for m in MATCH.values() if m >= o) >= need, COMMIT_TIMEOUT)
    if not ok:
        obs.log("commit_timeout", trace, key=key, offset=o)
    return (200, b"", True) if ok else (503, b"write not acknowledged by enough replicas", True)


def follower_append(entries):
    global RECEIVED
    with LOCK:
        new = []
        for e in entries:
            o, k, v, t, w = decode(e)
            if o <= len(STATE.log):
                continue
            if o != len(STATE.log) + len(new) + 1:
                break
            new.append((o, k, v, t, w))
        if new:
            STATE.append(new)
            RECEIVED += len(new)
        return len(STATE.log)


def sender(url):
    match = None
    while True:
        try:
            if match is None:
                _, _, b = CLIENT.request(url, "GET", "/status")
                match = json.loads(b)["applied"]
                with COND:
                    MATCH[url] = match
                    COND.notify_all()
            with COND:
                COND.wait_for(lambda: len(STATE.log) > match, 1.0)
            batch = STATE.log[match:match + BATCH]
            if not batch:
                continue
            body = json.dumps([json.loads(encode(*e)) for e in batch]).encode()
            st, _, b = CLIENT.request(url, "POST", "/append", body)
            if st != 200:
                raise OSError(f"append -> {st}")
            match = json.loads(b)["applied"]
            with COND:
                MATCH[url] = match
                COND.notify_all()
        except Exception as e:
            obs.log("sender_error", follower=url, error=str(e))
            match = None
            time.sleep(1)


def discover_forever():
    started = set()
    while True:
        try:
            st, _, b = CLIENT.request(COORD, "GET", f"/shards/{SHARD}/replicas")
            if st == 200:
                for r in json.loads(b):
                    if r["role"] == "follower" and r["url"] not in started:
                        started.add(r["url"])
                        threading.Thread(target=sender, args=(r["url"],), daemon=True).start()
        except Exception as e:
            obs.log("discover_failed", error=str(e))
        time.sleep(1)


def register_forever():
    body = json.dumps({"shard": SHARD, "id": RID, "url": SELF_URL, "role": ROLE, "w": W, "n": N}).encode()
    while True:
        delay = 3
        try:
            st, _, b = REG.request(COORD, "POST", "/replicas", body)
            if st != 200:
                obs.log("register_refused", status=st, body=b[:200].decode(errors="replace"))
        except Exception as e:
            obs.log("register_failed", error=str(e))
            delay = 2
        time.sleep(delay)


CAUGHT_UP = {}


def collect():
    lab = {"service": RID, "shard": SHARD, "role": ROLE}
    lines = obs.gauge_lines("kv_log_entries", "Entries in this replica's log (= applied offset)", [(lab, len(STATE.log))])
    lines += obs.gauge_lines("kv_keys", "Live keys on this replica", [(lab, sum(1 for _, v in STATE.store.values() if v is not None))])
    if ROLE == "leader":
        now, entries, seconds = time.time(), [], []
        for url, matched in dict(MATCH).items():
            lag = len(STATE.log) - matched
            if lag == 0:
                CAUGHT_UP[url] = now
            f = {"service": RID, "shard": SHARD, "follower": url}
            entries.append((f, lag))
            seconds.append((f, 0 if lag == 0 else round(now - CAUGHT_UP.setdefault(url, now), 3)))
        lines += obs.gauge_lines("kv_replication_lag_entries", "Log entries the follower is behind the leader", entries)
        lines += obs.gauge_lines("kv_replication_lag_seconds", "Seconds since the follower was last fully caught up (0 if it is)", seconds)
    return lines


class Replica(BaseHandler):
    def health(self):
        return True, {"shard": SHARD, "replica": RID, "role": ROLE, "applied": len(STATE.log)}

    def handle_any(self, method):
        global READS
        try:
            data = self.body()
            p = self.path
            if p == "/status":
                return self.send(200, {"shard": SHARD, "id": RID, "role": ROLE, "applied": len(STATE.log),
                                       "received": RECEIVED, "reads": READS, "match": dict(MATCH)})
            if p in ("/keys", "/count"):
                with LOCK:
                    keys = [k for k, (_, v) in STATE.store.items() if v is not None]
                return self.send(200, keys if p == "/keys" else {"count": len(keys)})
            if p == "/append" and method == "POST":
                if ROLE == "leader":
                    return self.send(421, "a leader does not take a log")
                return self.send(200, {"applied": follower_append(json.loads(data))})
            if not p.startswith("/data/"):
                return self.send(404, "not found")
            key = unquote(p[len("/data/"):])
            if method in ("GET", "HEAD"):
                READS += 1
                ver, val = STATE.store.get(key, (0, None))
                ts, writer = STATE.stamps.get(key, (0, ""))
                hdr = {"X-Version": str(ver), "X-Timestamp": str(ts), "X-Writer": writer}
                return self.send(200, val, hdr) if val is not None else self.send(404, b"", hdr)
            if ROLE != "leader":
                return self.send(421, "not the leader")
            ts = self.headers.get("X-Timestamp")
            code, body, applied = leader_write(method, key, data, int(ts) if ts else None,
                                                self.headers.get("X-Writer", ""), self.trace)
            self.send(code, body, {"X-Write-Applied": "true" if applied else "false"})
        except Exception as e:
            self.send(500, str(e))


if __name__ == "__main__":
    STATE = State(DATA_DIR, FSYNC)
    obs.log("started", role=ROLE, shard=SHARD, recovered_entries=len(STATE.log))
    obs.register_collector(collect)
    if COORD:
        threading.Thread(target=register_forever, daemon=True).start()
        if ROLE == "leader":
            threading.Thread(target=discover_forever, daemon=True).start()
    serve(Replica, PORT)

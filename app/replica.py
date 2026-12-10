"""One replica of one shard.
ROLE=leader : takes the writes, appends them to its log, ships the log to followers, waits for W acks.
ROLE=follower: applies the log entries the leader sends, in order. Serves reads.
Every replica keeps the log in a file, so it survives a restart (ADR-0009)."""
import base64
import json
import os
import threading
import time
from urllib.parse import unquote

from common import BaseHandler, Client, serve

SHARD = os.environ.get("SHARD", "shard-a")
RID = os.environ.get("REPLICA_ID", "r1")
ROLE = os.environ.get("ROLE", "follower")
PORT = int(os.environ.get("PORT", "9000"))
SELF_URL = os.environ.get("SELF_URL", f"http://127.0.0.1:{PORT}")
COORD = os.environ.get("COORDINATOR_URL", "")
W = int(os.environ.get("WRITE_QUORUM", "2"))             # replicas that must hold a write before it commits
N = int(os.environ.get("REPLICATION_FACTOR", "3"))       # replicas per shard
DATA_DIR = os.environ.get("DATA_DIR", "./data")
FSYNC = os.environ.get("FSYNC", "1") == "1"
COMMIT_TIMEOUT = float(os.environ.get("COMMIT_TIMEOUT", "5"))
BATCH = 500


def encode(o, k, v):
    return json.dumps({"o": o, "k": k, "v": None if v is None else base64.b64encode(v).decode()})


def decode(e):
    return e["o"], e["k"], None if e["v"] is None else base64.b64decode(e["v"])


class State:
    """The log (list + file) and the key map built from it."""

    def __init__(self, data_dir, fsync=True):
        os.makedirs(data_dir, exist_ok=True)
        self.path = os.path.join(data_dir, "log.jsonl")
        self.fsync = fsync
        self.log = []     # self.log[i] is the entry with offset i+1: (offset, key, value or None)
        self.store = {}   # key -> (version, value or None). None = deleted (a tombstone keeps the version)
        self._recover()
        self.file = open(self.path, "ab")

    def _recover(self):
        """Rebuild memory from the file. A half-written last line (crash) is cut off."""
        if not os.path.exists(self.path):
            return
        good = 0
        with open(self.path, "rb") as f:
            for line in f:
                try:
                    o, k, v = decode(json.loads(line))
                    if not line.endswith(b"\n") or o != len(self.log) + 1:
                        raise ValueError("bad line")
                except (ValueError, KeyError, TypeError):
                    break
                self._apply(o, k, v)
                good += len(line)
        if good != os.path.getsize(self.path):
            with open(self.path, "r+b") as f:
                f.truncate(good)

    def _apply(self, o, k, v):
        self.log.append((o, k, v))
        self.store[k] = (o, v)

    def append(self, entries):
        """entries: [(offset, key, value)]. Written to disk first (one fsync per batch), then applied."""
        self.file.write("".join(encode(*e) + "\n" for e in entries).encode())
        self.file.flush()
        if self.fsync:
            os.fsync(self.file.fileno())
        for e in entries:
            self._apply(*e)


STATE = None
LOCK = threading.Lock()        # one writer at a time: this is what gives every write a unique, ordered offset
COND = threading.Condition()   # wakes senders (new entry) and writers (new ack)
MATCH = {}                     # leader only: follower url -> highest offset durable on that follower
RECEIVED = 0                   # follower only: entries received since this process started
READS = 0
CLIENT = Client(timeout=3)
REG = Client(timeout=60)       # registration can wait while the coordinator rebalances


def leader_write(method, key, data):
    with LOCK:
        cur = STATE.store.get(key)
        exists = cur is not None and cur[1] is not None
        if method == "POST" and exists:
            return 409, b"key exists"
        if method == "DELETE" and not exists:
            return 404, b"not found"
        o = len(STATE.log) + 1
        STATE.append([(o, key, None if method == "DELETE" else data)])
    with COND:
        COND.notify_all()                                  # wake the senders
        need = W - 1                                       # the leader itself is one of the W
        ok = COND.wait_for(lambda: sum(1 for m in MATCH.values() if m >= o) >= need, COMMIT_TIMEOUT)
    return (200, b"") if ok else (503, b"write not acknowledged by enough replicas")


def follower_append(entries):
    global RECEIVED
    with LOCK:
        new = []
        for e in entries:
            o, k, v = decode(e)
            if o <= len(STATE.log):
                continue                                   # already have it (duplicate)
            if o != len(STATE.log) + len(new) + 1:
                break                                      # gap: stop, the leader will resend from where we are
            new.append((o, k, v))
        if new:
            STATE.append(new)
            RECEIVED += len(new)
        return len(STATE.log)


def sender(url):
    """Leader side: keeps one follower up to date. Always sends 'everything after what the follower has'."""
    match = None
    while True:
        try:
            if match is None:                              # (re)learn where the follower is, e.g. after its restart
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
            print(f"sender {url}: {e}", flush=True)
            match = None
            time.sleep(1)


def discover_forever():
    """Leader side: ask the coordinator who my followers are, start one sender per follower."""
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
            print("discover failed:", e, flush=True)
        time.sleep(1)


def register_forever():
    """Tell the coordinator we exist, every 3 s (also how it learns about us again after its own restart)."""
    body = json.dumps({"shard": SHARD, "id": RID, "url": SELF_URL, "role": ROLE, "w": W, "n": N}).encode()
    while True:
        delay = 3
        try:
            st, _, b = REG.request(COORD, "POST", "/replicas", body)
            if st != 200:
                print("register refused:", st, b[:200], flush=True)
        except Exception as e:
            print("register failed, retrying:", e, flush=True)
            delay = 2
        time.sleep(delay)


class Replica(BaseHandler):
    def handle_any(self, method):
        global READS
        try:
            data = self.body()
            p = self.path
            if p == "/health":
                return self.send(200, "ok")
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
                hdr = {"X-Version": str(ver)}
                return self.send(200, val, hdr) if val is not None else self.send(404, b"", hdr)
            if ROLE != "leader":
                return self.send(421, "not the leader")
            code, body = leader_write(method, key, data)
            self.send(code, body)
        except Exception as e:
            self.send(500, str(e))


if __name__ == "__main__":
    STATE = State(DATA_DIR, FSYNC)
    print(f"{RID} ({ROLE}) of {SHARD}: recovered {len(STATE.log)} log entries", flush=True)
    if COORD:
        threading.Thread(target=register_forever, daemon=True).start()
        if ROLE == "leader":
            threading.Thread(target=discover_forever, daemon=True).start()
    serve(Replica, PORT)

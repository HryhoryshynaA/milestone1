import json
import math
import re
import time
import urllib.error
import urllib.request

RECORD_ROUTE = "/tables/{table}/records/{pk}"
LINE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{(.*)\})?\s+(\S+)$")
LABEL = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')


def parse(text):
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        m = LINE.match(line)
        if m:
            yield m.group(1), dict(LABEL.findall(m.group(3) or "")), float(m.group(4))


def read_metrics(text, at=None):
    buckets, total, errors = {}, 0.0, 0.0
    for name, labels, value in parse(text):
        if labels.get("route") != RECORD_ROUTE:
            continue
        if name == "kv_http_request_duration_seconds_bucket":
            buckets[math.inf if labels["le"] == "+Inf" else float(labels["le"])] = value
        elif name == "kv_http_requests_total":
            total += value
            if labels.get("status", "").startswith("5"):
                errors += value
    return {"at": time.time() if at is None else at, "buckets": buckets, "total": total, "errors": errors}


def quantile(q, buckets):
    items = sorted(buckets.items())
    if not items or items[-1][1] <= 0:
        return None
    rank = q * items[-1][1]
    prev_le, prev_count = 0.0, 0.0
    for le, count in items:
        if count >= rank:
            if math.isinf(le):
                return prev_le
            if count == prev_count:
                return le
            return prev_le + (le - prev_le) * (rank - prev_count) / (count - prev_count)
        prev_le, prev_count = (le if not math.isinf(le) else prev_le), count
    return prev_le


def window(prev, cur):
    seconds = max(cur["at"] - prev["at"], 1e-9)
    delta = {le: max(cur["buckets"].get(le, 0.0) - prev["buckets"].get(le, 0.0), 0.0) for le in cur["buckets"]}
    requests = max(cur["total"] - prev["total"], 0.0)
    errors = max(cur["errors"] - prev["errors"], 0.0)
    ms = lambda q: None if quantile(q, delta) is None or requests <= 0 else round(quantile(q, delta) * 1000, 2)
    return {
        "at": cur["at"],
        "seconds": round(seconds, 2),
        "requests": int(requests),
        "rps": round(requests / seconds, 2),
        "error_ratio": round(errors / requests, 4) if requests else 0.0,
        "p50_ms": ms(0.50),
        "p95_ms": ms(0.95),
        "p99_ms": ms(0.99),
    }


def http_get(url, token=None, timeout=5):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def http_call(url, method, token=None, timeout=15):
    req = urllib.request.Request(url, method=method, headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class Observer:
    def __init__(self, coordinator, token=None):
        self.coordinator = coordinator.rstrip("/")
        self.token = token
        self.last = None

    def reading(self):
        status, body = http_get(self.coordinator + "/metrics")
        if status != 200:
            raise OSError(f"/metrics -> {status}")
        return read_metrics(body.decode())

    def sample(self):
        cur = self.reading()
        prev, self.last = self.last, cur
        return window(prev, cur) if prev else None

    def cluster(self):
        status, body = http_get(self.coordinator + "/shards", self.token)
        if status != 200:
            raise OSError(f"/shards -> {status}: {body[:120].decode(errors='replace')}")
        return json.loads(body)

    def migration(self):
        status, body = http_get(self.coordinator + "/migration", self.token)
        if status != 200:
            raise OSError(f"/migration -> {status}: {body[:120].decode(errors='replace')}")
        return json.loads(body)

    def version(self):
        status, body = http_get(self.coordinator + "/version")
        return json.loads(body) if status == 200 else None


def summarize(shards):
    in_ring = [s for s in shards if s["in_ring"]]
    replicas = [r for s in shards for r in s["replicas"]]
    keys = {s["id"]: s["keys"] for s in in_ring if s["keys"] is not None}
    down = [r["id"] for r in replicas if not r["up"]]
    lags = [r["lag"] for r in replicas if r.get("lag")]
    low, high = (min(keys.values()), max(keys.values())) if keys else (0, 0)
    return {
        "shards_in_ring": len(in_ring),
        "shard_ids": sorted(s["id"] for s in in_ring),
        "replicas_up": sum(1 for r in replicas if r["up"]),
        "replicas_total": len(replicas),
        "replicas_down": down,
        "max_lag": max(lags) if lags else 0,
        "keys": keys,
        "total_keys": sum(keys.values()),
        "skew": round(high / low, 2) if low else (None if high else 1.0),
        "draining": [s["id"] for s in shards if s.get("draining")],
    }

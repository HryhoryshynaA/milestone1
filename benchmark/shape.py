#!/usr/bin/env python3
import argparse
import csv
import http.client
import os
import random
import threading
import time
from urllib.parse import urlsplit

VALUE = b"x" * 100


def target(shape, frac, low, high):
    if shape == "gradual":
        return max(low, round(low + (high - low) * frac))
    if shape == "spike":
        return high if 0.35 <= frac < 0.55 else low
    if shape == "sustained":
        return max(low, round(low + (high - low) * min(frac / 0.1, 1.0)))
    raise ValueError(shape)


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.latencies = []
        self.errors = 0

    def add(self, seconds, ok):
        with self.lock:
            self.latencies.append(seconds)
            self.errors += 0 if ok else 1

    def drain(self):
        with self.lock:
            lat, err = self.latencies, self.errors
            self.latencies, self.errors = [], 0
        return sorted(lat), err


def pct(values, q):
    return values[min(len(values) - 1, int(q * len(values)))] * 1000 if values else 0.0


def worker(index, host, port, table, keys, read_ratio, headers, state, stats):
    conn = http.client.HTTPConnection(host, port, timeout=15)
    while not state["stop"]:
        if index >= state["threads"]:
            time.sleep(0.2)
            continue
        key = f"/tables/{table}/records/user{random.randrange(keys)}"
        method = "GET" if random.random() < read_ratio else "PUT"
        began = time.perf_counter()
        try:
            conn.request(method, key, body=VALUE if method == "PUT" else None, headers=headers)
            response = conn.getresponse()
            response.read()
            ok = response.status < 500 and response.status not in (401, 403)
        except Exception:
            ok = False
            conn.close()
            conn = http.client.HTTPConnection(host, port, timeout=15)
        stats.add(time.perf_counter() - began, ok)


def preload(host, port, table, keys, headers):
    conn = http.client.HTTPConnection(host, port, timeout=30)
    for i in range(keys):
        conn.request("PUT", f"/tables/{table}/records/user{i}", body=VALUE, headers=headers)
        conn.getresponse().read()
    conn.close()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("coordinator")
    p.add_argument("--table", default="usertable")
    p.add_argument("--shape", choices=["gradual", "spike", "sustained"], required=True)
    p.add_argument("--duration", type=int, default=600)
    p.add_argument("--low", type=int, default=2)
    p.add_argument("--high", type=int, default=32)
    p.add_argument("--keys", type=int, default=5000)
    p.add_argument("--read-ratio", type=float, default=0.5)
    p.add_argument("--out", default="load.csv")
    p.add_argument("--no-preload", action="store_true")
    a = p.parse_args()
    u = urlsplit(a.coordinator)
    token = os.environ.get("KV_TOKEN", "")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if not a.no_preload:
        preload(u.hostname, u.port, a.table, a.keys, headers)
    state = {"stop": False, "threads": a.low}
    stats = Stats()
    pool = [threading.Thread(target=worker, args=(i, u.hostname, u.port, a.table, a.keys, a.read_ratio, headers, state, stats), daemon=True)
            for i in range(a.high)]
    for t in pool:
        t.start()
    with open(a.out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["second", "threads", "ops_per_s", "p50_ms", "p99_ms", "errors"])
        start = time.time()
        for sec in range(a.duration):
            state["threads"] = target(a.shape, sec / a.duration, a.low, a.high)
            time.sleep(max(0.0, start + sec + 1 - time.time()))
            lat, err = stats.drain()
            w.writerow([sec + 1, state["threads"], len(lat), round(pct(lat, 0.5), 2), round(pct(lat, 0.99), 2), err])
            f.flush()
    state["stop"] = True


if __name__ == "__main__":
    main()

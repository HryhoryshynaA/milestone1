#!/usr/bin/env python3

import argparse
import bisect
import csv
import http.client
import json
import os
import random
import threading
import time
from urllib.parse import urlsplit


def parse():
    p = argparse.ArgumentParser()
    p.add_argument("--coord", default=os.environ.get("COORD", "http://localhost:18000"))
    p.add_argument("--table", default="cachebench")
    p.add_argument("--keys", type=int, default=2000)
    p.add_argument("--threads", type=int, default=16)
    p.add_argument("--seconds", type=float, default=30)
    p.add_argument("--dist", choices=["zipf", "uniform"], default="zipf")
    p.add_argument("--zipf-s", type=float, default=1.1)
    p.add_argument("--writes", type=float, default=0.0)
    p.add_argument("--value-bytes", type=int, default=100)
    p.add_argument("--label", default="run")
    p.add_argument("--csv")
    return p.parse_args()


class Client:
    def __init__(self, coord, token):
        u = urlsplit(coord)
        self.host, self.port = u.hostname, u.port or 80
        self.headers = {"Authorization": "Bearer " + token} if token else {}
        self.conn = http.client.HTTPConnection(self.host, self.port, timeout=10)

    def call(self, method, path, body=None):
        for attempt in (0, 1):
            try:
                self.conn.request(method, path, body=body, headers=self.headers)
                r = self.conn.getresponse()
                return r.status, r.getheader("X-Cache"), r.read()
            except (http.client.HTTPException, OSError):
                self.conn.close()
                self.conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
                if attempt:
                    raise


def preload(args, token):
    admin = os.environ.get("KV_ADMIN_TOKEN", token)
    Client(args.coord, admin).call("POST", "/tables", json.dumps({"name": args.table}).encode())
    value = b"x" * args.value_bytes

    def load(lo, hi):
        c = Client(args.coord, token)
        for i in range(lo, hi):
            c.call("POST", f"/tables/{args.table}/records/key{i}", value)

    step = max(args.keys // 8, 1)
    threads = [threading.Thread(target=load, args=(lo, min(lo + step, args.keys))) for lo in range(0, args.keys, step)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def picker(args):
    if args.dist == "uniform":
        return lambda rnd: rnd.randrange(args.keys)
    total, cum = 0.0, []
    for i in range(args.keys):
        total += 1.0 / (i + 1) ** args.zipf_s
        cum.append(total)
    return lambda rnd: min(bisect.bisect_left(cum, rnd.random() * total), args.keys - 1)


def worker(args, token, pick, stop, out, seed):
    rnd = random.Random(seed)
    c = Client(args.coord, token)
    value = b"y" * args.value_bytes
    lat, hits, misses, plain, errors, writes = [], 0, 0, 0, 0, 0
    while time.time() < stop:
        path = f"/tables/{args.table}/records/key{pick(rnd)}"
        t0 = time.perf_counter()
        try:
            if rnd.random() < args.writes:
                status, _, _ = c.call("PUT", path, value)
                writes += 1
                if status != 200:
                    errors += 1
                continue
            status, cache, _ = c.call("GET", path)
        except (http.client.HTTPException, OSError):
            errors += 1
            continue
        lat.append(time.perf_counter() - t0)
        if status != 200:
            errors += 1
        elif cache == "HIT":
            hits += 1
        elif cache == "MISS":
            misses += 1
        else:
            plain += 1
    out.append((lat, hits, misses, plain, errors, writes))


def percentile(values, q):
    values = sorted(values)
    return values[min(int(q * len(values)), len(values) - 1)] * 1000 if values else float("nan")


def main():
    args = parse()
    token = os.environ.get("KV_TOKEN", "")
    preload(args, token)
    pick = picker(args)
    stop = time.time() + args.seconds
    out = []
    threads = [threading.Thread(target=worker, args=(args, token, pick, stop, out, n)) for n in range(args.threads)]
    started = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.time() - started
    lat = [x for o in out for x in o[0]]
    hits, misses, plain, errors, writes = (sum(o[i] for o in out) for i in range(1, 6))
    reads = len(lat)
    ratio = hits / (hits + misses) if hits + misses else float("nan")
    row = {"label": args.label, "dist": args.dist, "writes": args.writes, "threads": args.threads,
           "ops_s": round((reads + writes) / elapsed, 1), "read_p50_ms": round(percentile(lat, 0.50), 2),
           "read_p95_ms": round(percentile(lat, 0.95), 2), "read_p99_ms": round(percentile(lat, 0.99), 2),
           "hit_ratio": round(ratio, 3), "errors": errors}
    print(json.dumps(row))
    if args.csv:
        new = not os.path.exists(args.csv)
        with open(args.csv, "a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(row))
            if new:
                w.writeheader()
            w.writerow(row)


main()

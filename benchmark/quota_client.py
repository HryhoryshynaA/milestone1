#!/usr/bin/env python3

import argparse
import csv
import http.client
import json
import math
import multiprocessing
import os
import random
import sys
import threading
import time
from urllib.parse import urlsplit

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))
from ratelimit import TokenBuckets

KEYS = 100


def parse():
    p = argparse.ArgumentParser()
    p.add_argument("--coord", default=os.environ.get("COORD", "http://localhost:18000"))
    p.add_argument("--table", default="quotabench")
    p.add_argument("--mode", choices=["polite", "naive"], default="polite")
    p.add_argument("--quota-rps", type=float, required=True)
    p.add_argument("--instances", type=int, default=4)
    p.add_argument("--threads", type=int, default=4)
    p.add_argument("--seconds", type=float, default=20)
    p.add_argument("--label", default="run")
    p.add_argument("--csv")
    return p.parse_args()


def connect(coord):
    u = urlsplit(coord)
    return http.client.HTTPConnection(u.hostname, u.port or 80, timeout=10)


def call(conn, coord, method, path, token, body=None):
    for attempt in (0, 1):
        try:
            conn.request(method, path, body=body, headers={"Authorization": "Bearer " + token})
            r = conn.getresponse()
            r.read()
            return conn, r.status, r.getheader("Retry-After")
        except (http.client.HTTPException, OSError):
            conn.close()
            conn = connect(coord)
            if attempt:
                raise


def preload(args, admin):
    conn = connect(args.coord)
    conn, _, _ = call(conn, args.coord, "POST", "/tables", admin, json.dumps({"name": args.table}).encode())
    for i in range(KEYS):
        conn, _, _ = call(conn, args.coord, "POST", f"/tables/{args.table}/records/key{i}", admin, b"x" * 100)


def instance(opts, share, stop, queue, seed):
    limiter = TokenBuckets()
    burst = max(1, int(share / 10))
    totals = {"sent": 0, "ok": 0, "throttled": 0, "errors": 0}
    lock = threading.Lock()
    token = os.environ["KV_TOKEN"]

    def work(n):
        rnd = random.Random(seed * 100 + n)
        conn = connect(opts["coord"])
        while time.time() < stop:
            if opts["mode"] == "polite":
                while True:
                    d = limiter.take("self", share, burst)
                    if d.allowed:
                        break
                    time.sleep(d.retry_after)
            path = f"/tables/{opts['table']}/records/key{rnd.randrange(KEYS)}"
            try:
                conn, status, retry = call(conn, opts["coord"], "GET", path, token)
            except (http.client.HTTPException, OSError):
                with lock:
                    totals["errors"] += 1
                continue
            with lock:
                totals["sent"] += 1
                if status == 200:
                    totals["ok"] += 1
                elif status == 429:
                    totals["throttled"] += 1
                else:
                    totals["errors"] += 1
            if status == 429 and opts["mode"] == "polite":
                time.sleep(float(retry or 1))

    threads = [threading.Thread(target=work, args=(n,)) for n in range(opts["threads"])]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    queue.put(totals)


def main():
    args = parse()
    token = os.environ.get("KV_TOKEN")
    if not token:
        sys.exit("KV_TOKEN is not set: mint a token with --rps")
    preload(args, os.environ.get("KV_ADMIN_TOKEN", token))
    share = args.quota_rps / args.instances
    opts = {"coord": args.coord, "table": args.table, "mode": args.mode, "threads": args.threads}
    queue = multiprocessing.Queue()
    stop = time.time() + args.seconds + 1
    started = time.time()
    procs = [multiprocessing.Process(target=instance, args=(opts, share, stop, queue, n)) for n in range(args.instances)]
    for p in procs:
        p.start()
    results = [queue.get() for _ in procs]
    for p in procs:
        p.join()
    elapsed = time.time() - started - 1
    sent = sum(r["sent"] for r in results)
    ok = sum(r["ok"] for r in results)
    throttled = sum(r["throttled"] for r in results)
    row = {"label": args.label, "mode": args.mode, "instances": args.instances, "threads_total": args.instances * args.threads,
           "quota_rps": args.quota_rps, "sent_rps": round(sent / elapsed, 1), "ok_rps": round(ok / elapsed, 1),
           "throttled": throttled, "throttled_share": round(throttled / sent, 3) if sent else 0.0,
           "errors": sum(r["errors"] for r in results)}
    print(json.dumps(row))
    if args.csv:
        new = not os.path.exists(args.csv)
        with open(args.csv, "a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(row))
            if new:
                w.writeheader()
            w.writerow(row)


if __name__ == "__main__":
    main()

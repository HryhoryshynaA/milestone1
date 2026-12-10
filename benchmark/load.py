#!/usr/bin/env python3
"""Fills a table with records. YCSB's REST binding cannot load data itself, so we do it here.
Usage: load.py COORD_URL TABLE RECORDS THREADS
Prints YCSB-style lines (throughput, latency) so the numbers can be read the same way. Exit code 1 if any insert failed."""
import http.client
import sys
import threading
import time
from urllib.parse import urlsplit

coord, table, n, nthreads = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
u = urlsplit(coord)
VALUE = b"x" * 100           # same record size as the YCSB run: 1 field of 100 bytes
latencies, failed = [], [0]
lock = threading.Lock()


def worker(first):
    c = http.client.HTTPConnection(u.hostname, u.port, timeout=30)
    mine, bad = [], 0
    for i in range(first, n, nthreads):
        t = time.perf_counter()
        try:
            c.request("POST", f"/tables/{table}/records/user{i}", body=VALUE)   # POST = CREATE
            r = c.getresponse()
            r.read()
            ok = r.status == 200
        except Exception:
            ok = False
            c.close()
            c = http.client.HTTPConnection(u.hostname, u.port, timeout=30)
        mine.append((time.perf_counter() - t) * 1e6)
        bad += 0 if ok else 1
    with lock:
        latencies.extend(mine)
        failed[0] += bad


start = time.perf_counter()
threads = [threading.Thread(target=worker, args=(k,)) for k in range(nthreads)]
[t.start() for t in threads]
[t.join() for t in threads]
secs = time.perf_counter() - start
latencies.sort()
pct = lambda p: latencies[min(len(latencies) - 1, int(len(latencies) * p))]
print(f"[OVERALL], RunTime(ms), {secs * 1000:.0f}")
print(f"[OVERALL], Throughput(ops/sec), {n / secs:.1f}")
print(f"[INSERT], Operations, {len(latencies)}")
print(f"[INSERT], AverageLatency(us), {sum(latencies) / len(latencies):.0f}")
print(f"[INSERT], 95thPercentileLatency(us), {pct(0.95):.0f}")
print(f"[INSERT], 99thPercentileLatency(us), {pct(0.99):.0f}")
print(f"[INSERT], Return=OK, {n - failed[0]}")
if failed[0]:
    print(f"[INSERT], Return=ERROR, {failed[0]}")
    sys.exit(1)
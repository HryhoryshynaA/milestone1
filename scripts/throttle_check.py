#!/usr/bin/env python3

import json
import os
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))
import auth

COORD = os.environ.get("COORD", "http://localhost:18000")
SECRET = os.environ.get("AUTH_SECRET", "")
failed = []


def check(cond, msg):
    print(("PASS  " if cond else "FAIL  ") + msg)
    if not cond:
        failed.append(msg)


def call(token, method="GET", path="/tables/ratecheck/records/k", body=None):
    headers = {"Authorization": "Bearer " + token} if token else {}
    req = urllib.request.Request(COORD + path, method=method, headers=headers, data=body)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def mint(sub, scopes, **quota):
    return auth.issue(SECRET, sub, scopes, ["ratecheck"], 3600, **quota)


def main():
    if not SECRET:
        sys.exit("AUTH_SECRET is not set")
    admin = auth.issue(SECRET, "setup", ["admin"], ["*"], 3600)
    call(admin, "POST", "/tables", json.dumps({"name": "ratecheck"}).encode())
    call(admin, "POST", "/tables/ratecheck/records/k", body=b"value")

    noisy = mint("noisy", ["read"], rps=5, burst=10)
    quiet = mint("quiet", ["read"], rps=100, burst=100)
    free = mint("free", ["read"])

    codes, last = [], None
    for _ in range(15):
        status, headers, _ = call(noisy)
        codes.append(status)
        if status == 429:
            last = headers
    allowed = codes.count(200)
    check(10 <= allowed <= 11, f"the noisy client (5 req/s, burst 10) gets {allowed} of 15 requests through at once")
    check(codes.count(429) >= 4 and codes[-1] == 429, f"the others are answered 429 ({codes.count(429)} of 15)")
    check(last is not None and last["Retry-After"] is not None and int(last["Retry-After"]) >= 1,
          f"429 carries Retry-After: {last['Retry-After'] if last else None}")
    check(last is not None and last["X-RateLimit-Limit"] == "10" and last["X-RateLimit-Remaining"] == "0",
          f"429 carries X-RateLimit-Limit {last['X-RateLimit-Limit'] if last else None} and X-RateLimit-Remaining {last['X-RateLimit-Remaining'] if last else None}")

    quiet_codes = [call(quiet)[0] for _ in range(20)]
    check(quiet_codes.count(200) == 20, "a second client with its own quota is not affected by the noisy one")

    free_codes = [call(free)[0] for _ in range(100)]
    check(free_codes.count(200) == 100, "a token without a quota is never limited")

    check(call(None, path="/health")[0] == 200, "/health is not limited")
    metrics = call(None, path="/metrics")
    check(metrics[0] == 200 and b'kv_ratelimit_rejected_total' in metrics[2] and b'client="noisy"' in metrics[2],
          "rejected requests are counted per client in /metrics")

    wait = int(last["Retry-After"]) if last else 1
    time.sleep(wait + 0.2)
    check(call(noisy)[0] == 200, f"the noisy client is served again after Retry-After ({wait} s)")

    head, body, sig = noisy.split(".")
    forged = ".".join([head, auth._b64e(auth._b64d(body).replace(b'"rps":5.0', b'"rps":9999.0')), sig])
    check(call(forged)[0] == 401, "a token with a changed quota is rejected (401), the quota is signed")

    print("\nALL CHECKS PASSED" if not failed else f"\n{len(failed)} CHECK(S) FAILED")
    sys.exit(1 if failed else 0)


main()

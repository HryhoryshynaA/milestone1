import json
import os
import re
import sys
import threading
import time
import uuid

SERVICE = os.environ.get("SERVICE_NAME", "unnamed")
ACCESS_LOG = os.environ.get("ACCESS_LOG", "1") == "1"
BUCKETS = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)

_lock = threading.Lock()
_requests = {}
_hist = {}
_counters = {}
_collectors = []


def new_trace_id():
    return uuid.uuid4().hex[:16]


def log(event, trace_id="-", **fields):
    rec = {"ts": round(time.time(), 3), "service": SERVICE, "trace_id": trace_id, "event": event, **fields}
    sys.stdout.write(json.dumps(rec) + "\n")
    sys.stdout.flush()


_ID = re.compile(r"^/(tables)/[^/]+/records/.+$")


def route_of(path):
    path = path.split("?")[0]
    if _ID.match(path):
        return "/tables/{table}/records/{pk}"
    if path.startswith("/data/"):
        return "/data/{key}"
    if path.startswith("/tables/"):
        return "/tables/{table}"
    if path.startswith("/shards/"):
        return "/shards/{id}"
    return path


def observe(method, route, status, seconds):
    with _lock:
        _requests[(method, route, status)] = _requests.get((method, route, status), 0) + 1
        h = _hist.setdefault(route, [0] * (len(BUCKETS) + 1) + [0.0])
        for i, b in enumerate(BUCKETS):
            if seconds <= b:
                h[i] += 1
                break
        else:
            h[len(BUCKETS)] += 1
        h[-1] += seconds


def inc(name, amount=1, **labels):
    key = tuple(sorted(labels.items()))
    with _lock:
        d = _counters.setdefault(name, {})
        d[key] = d.get(key, 0) + amount


def register_collector(fn):
    _collectors.append(fn)


def gauge_lines(name, help_text, samples):
    out = [f"# HELP {name} {help_text}", f"# TYPE {name} gauge"]
    for labels, value in samples:
        out.append(f"{name}{_fmt(labels)} {value}")
    return out


def _fmt(labels):
    if not labels:
        return ""
    return "{" + ",".join(f'{k}="{v}"' for k, v in labels.items()) + "}"


def render():
    s = SERVICE
    out = ["# HELP kv_http_requests_total HTTP requests handled", "# TYPE kv_http_requests_total counter"]
    with _lock:
        for (m, r, st), n in sorted(_requests.items()):
            out.append(f'kv_http_requests_total{{service="{s}",method="{m}",route="{r}",status="{st}"}} {n}')
        out += ["# HELP kv_http_request_duration_seconds Request latency", "# TYPE kv_http_request_duration_seconds histogram"]
        for r, h in sorted(_hist.items()):
            cum = 0
            for i, b in enumerate(BUCKETS):
                cum += h[i]
                out.append(f'kv_http_request_duration_seconds_bucket{{service="{s}",route="{r}",le="{b}"}} {cum}')
            cum += h[len(BUCKETS)]
            out.append(f'kv_http_request_duration_seconds_bucket{{service="{s}",route="{r}",le="+Inf"}} {cum}')
            out.append(f'kv_http_request_duration_seconds_sum{{service="{s}",route="{r}"}} {h[-1]:.6f}')
            out.append(f'kv_http_request_duration_seconds_count{{service="{s}",route="{r}"}} {cum}')
        for name, d in sorted(_counters.items()):
            out += [f"# TYPE {name} counter"]
            for labels, v in d.items():
                out.append(f"{name}{_fmt({'service': s, **dict(labels)})} {v}")
    for fn in _collectors:
        try:
            out += fn()
        except Exception as e:
            log("collector_failed", error=str(e))
    return "\n".join(out) + "\n"

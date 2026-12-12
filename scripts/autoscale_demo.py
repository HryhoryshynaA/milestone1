#!/usr/bin/env python3
import csv
import http.client
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))
import auth

APP = os.path.join(ROOT, "app")
OPS = os.path.join(ROOT, "ops")
TMP = tempfile.mkdtemp(prefix="kv-autoscale-")
PORT = int(os.environ.get("DEMO_PORT", "18000"))
COORD = f"http://127.0.0.1:{PORT}"
SECRET = "demo-secret-for-local-runs-only-0123456789"
LOAD_SECONDS = int(os.environ.get("LOAD_SECONDS", "75"))
IDLE_SECONDS = int(os.environ.get("IDLE_SECONDS", "70"))
KEYS = int(os.environ.get("KEYS", "2000"))
TOKENS = {
    "admin": auth.issue(SECRET, "admin", ["admin"]),
    "benchmark": auth.issue(SECRET, "benchmark", auth.PROFILES["benchmark"], ["usertable"]),
    "observer": auth.issue(SECRET, "ops-observer", auth.PROFILES["ops-observer"]),
    "reader": auth.issue(SECRET, "mcp-readonly", auth.PROFILES["mcp-readonly"], ["usertable"]),
}
PROCS = []
failed = []


def check(cond, msg):
    print(("PASS  " if cond else "FAIL  ") + msg, flush=True)
    if not cond:
        failed.append(msg)


def spawn(cmd, log, **env):
    e = dict(os.environ, PYTHONUNBUFFERED="1", **{k: str(v) for k, v in env.items()})
    p = subprocess.Popen(cmd, env=e, stdout=open(os.path.join(TMP, log), "ab"), stderr=subprocess.STDOUT)
    PROCS.append(p)
    return p


def request(method, path, token=None, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=15)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        c.request(method, path, body=body, headers=headers)
        r = c.getresponse()
        return r.status, r.read()
    except OSError:
        return 0, b""
    finally:
        c.close()


def shards():
    status, body = request("GET", "/shards", TOKENS["observer"])
    return {s["id"]: s["keys"] for s in json.loads(body)} if status == 200 else {}


def migration_state():
    status, body = request("GET", "/migration", TOKENS["observer"])
    return json.loads(body).get("state") if status == 200 else None


def wait(cond, timeout, step=1.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(step)
    return False


def all_readable(count):
    missing = 0
    for i in range(count):
        status, _ = request("GET", f"/tables/usertable/records/user{i}", TOKENS["benchmark"])
        missing += status != 200
    return missing


def main():
    spawn([sys.executable, os.path.join(APP, "coordinator.py")], "coordinator.log", PORT=PORT, READ_QUORUM=2,
          TABLES_FILE=os.path.join(TMP, "tables.json"), AUTH_SECRET=SECRET, APP_VERSION="demo")
    for letter in "ab":
        base = 19000 + 10 * (ord(letter) - ord("a"))
        for i in (1, 2, 3):
            spawn([sys.executable, os.path.join(APP, "replica.py")], f"{letter}{i}.log", SHARD=f"shard-{letter}",
                  REPLICA_ID=f"{letter}{i}", PORT=base + i, ROLE="leader" if i == 1 else "follower",
                  SELF_URL=f"http://127.0.0.1:{base + i}", COORDINATOR_URL=COORD, WRITE_QUORUM=2,
                  REPLICATION_FACTOR=3, DATA_DIR=os.path.join(TMP, "data", f"{letter}{i}"), APP_VERSION="demo")
    check(wait(lambda: len(shards()) == 2, 30), "coordinator and 2 shards are up")
    time.sleep(3)

    status, _ = request("GET", "/shards")
    check(status == 401, f"no token -> 401 (got {status})")
    status, _ = request("GET", "/shards", "garbage.token.value")
    check(status == 401, f"garbage token -> 401 (got {status})")
    status, _ = request("POST", "/tables", TOKENS["benchmark"], b'{"name":"usertable"}')
    check(status == 403, f"benchmark token cannot create tables -> 403 (got {status})")
    status, _ = request("POST", "/tables", TOKENS["admin"], b'{"name":"usertable"}')
    check(status in (200, 201), f"admin token creates the table (got {status})")
    status, _ = request("PUT", "/tables/usertable/records/x", TOKENS["reader"], b"1")
    check(status == 403, f"read-only token cannot write -> 403 (got {status})")
    status, _ = request("GET", "/tables/other/records/x", TOKENS["benchmark"])
    check(status == 403, f"token limited to usertable cannot read another table -> 403 (got {status})")
    status, body = request("GET", "/health")
    check(status == 200 and json.loads(body)["status"] == "UP", "/health answers without a token")
    status, body = request("GET", "/version")
    check(status == 200 and json.loads(body)["version"] == "demo", "/version reports the build")

    loader = spawn([sys.executable, os.path.join(ROOT, "benchmark", "shape.py"), COORD, "--shape", "sustained",
                    "--duration", "1", "--low", "1", "--high", "1", "--keys", str(KEYS), "--out", os.path.join(TMP, "preload.csv")],
                   "preload.log", KV_TOKEN=TOKENS["benchmark"])
    loader.wait()
    before = shards()
    print("shard sizes BEFORE:", before, flush=True)
    check(sum(before.values()) >= KEYS, f"{KEYS} keys loaded")

    timeline = os.path.join(TMP, "timeline.csv")
    scaler = spawn([sys.executable, os.path.join(OPS, "autoscaler.py"), "--coordinator", COORD, "--provider", "local",
                    "--interval", "5", "--timeline", timeline, "--workdir", os.path.join(TMP, "scaler")] + (["--sd-file", os.environ["SD_FILE"]] if os.environ.get("SD_FILE") else []),
                   "autoscaler.log", KV_ADMIN_TOKEN=TOKENS["admin"], KV_OBSERVER_TOKEN=TOKENS["observer"],
                   UP_P99_MS=os.environ.get("UP_P99_MS", "60"), DOWN_P99_MS=os.environ.get("DOWN_P99_MS", "25"),
                   UP_TICKS=2, DOWN_MINUTES=0.6, COOLDOWN_SECONDS=20, MAX_SHARDS=3, MIN_REQUESTS=20)
    time.sleep(int(os.environ.get("PRE_LOAD_PAUSE", "0")))
    load = spawn([sys.executable, os.path.join(ROOT, "benchmark", "shape.py"), COORD, "--shape", "sustained",
                  "--duration", str(LOAD_SECONDS), "--low", "4", "--high", os.environ.get("HIGH", "24"), "--keys", str(KEYS),
                  "--no-preload", "--out", os.path.join(TMP, "load.csv")], "load.log", KV_TOKEN=TOKENS["benchmark"])
    load.wait()
    grew = wait(lambda: len(shards()) >= 3, 60)
    check(grew, "autoscaler added a shard under load")
    check(wait(lambda: migration_state() == "idle", 120), "background migration finished")
    after = shards()
    print("shard sizes AFTER:", after, flush=True)
    check(all_readable(KEYS) == 0, "every key is readable after the scale-up")

    time.sleep(IDLE_SECONDS)
    check(wait(lambda: len(shards()) == 2, 120), "autoscaler removed the extra shard after the load stopped")
    check(wait(lambda: migration_state() == "idle", 120), "scale-down migration finished")
    check(all_readable(KEYS) == 0, "every key is readable after the scale-down")
    print("shard sizes END:", shards(), flush=True)

    scaler.terminate()
    scaler.wait()
    with open(timeline) as f:
        rows = list(csv.DictReader(f))
    actions = [r["action"] for r in rows if r["action"] not in ("hold", "none")]
    print("actions:", actions, flush=True)
    check("scale_up" in actions and "scale_down" in actions, "timeline records scale_up and scale_down")
    out = os.environ.get("OUT_DIR")
    if out:
        os.makedirs(out, exist_ok=True)
        for name in ("timeline.csv", "load.csv", "autoscaler.log"):
            subprocess.run(["cp", os.path.join(TMP, name), out])
    print("\nALL CHECKS PASSED" if not failed else f"\n{len(failed)} CHECK(S) FAILED", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        for p in PROCS:
            if p.poll() is None:
                p.terminate()
        for p in PROCS:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
    sys.exit(code)

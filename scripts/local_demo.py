#!/usr/bin/env python3
"""Runs a coordinator and 3 replicas per shard on this machine, then checks:
replication, balanced quorum reads, follower catch-up, leader restart (durability), shard join and leave."""
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "app")
TMP = tempfile.mkdtemp(prefix="kv-demo-")
COORD_PORT = 18000
COORD = f"http://127.0.0.1:{COORD_PORT}"
PROCS, PORTS = {}, {}
conn = http.client.HTTPConnection("127.0.0.1", COORD_PORT)   # one reused connection (macOS runs out of ports otherwise)


def spawn(name, script, **env):
    e = dict(os.environ, PYTHONUNBUFFERED="1", **{k: str(v) for k, v in env.items()})
    PROCS[name] = subprocess.Popen([sys.executable, os.path.join(APP, script)], env=e,
                                   stdout=open(os.path.join(TMP, name + ".log"), "ab"), stderr=subprocess.STDOUT)


def start_replica(shard, rid, port, role):
    PORTS[rid] = port
    spawn(rid, "replica.py", SHARD=shard, REPLICA_ID=rid, PORT=port, ROLE=role, SELF_URL=f"http://127.0.0.1:{port}",
          COORDINATOR_URL=COORD, WRITE_QUORUM=2, REPLICATION_FACTOR=3, DATA_DIR=os.path.join(TMP, rid))


def start_shard(letter, base):
    for i in (1, 2, 3):
        start_replica(f"shard-{letter}", f"{letter}{i}", base + i, "leader" if i == 1 else "follower")


def stop(name):
    PROCS[name].terminate()
    PROCS[name].wait()


def req(method, path, body=None):
    global conn
    for attempt in (0, 1):
        try:
            conn.request(method, path, body=body)
            r = conn.getresponse()
            return r.status, r.read()
        except (OSError, http.client.HTTPException):
            conn.close()
            conn = http.client.HTTPConnection("127.0.0.1", COORD_PORT)
            if attempt:
                raise


def status_of(rid):
    c = http.client.HTTPConnection("127.0.0.1", PORTS[rid], timeout=3)
    try:
        c.request("GET", "/status")
        return json.loads(c.getresponse().read())
    finally:
        c.close()


def shards():
    return json.loads(req("GET", "/shards")[1])


def wait(fn, what, timeout=40):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if fn():
                return
        except Exception:
            pass
        time.sleep(0.3)
    raise SystemExit(f"FAIL  timed out waiting for: {what}")


def check(cond, msg):
    if not cond:
        raise SystemExit("FAIL  " + msg)
    print("PASS ", msg)


def put(key, val):
    return req("PUT", f"/tables/usertable/records/{key}", val.encode())[0]


def get(key):
    st, body = req("GET", f"/tables/usertable/records/{key}")
    return st, body.decode()


def all_readable(expected):
    bad = [k for k, v in expected.items() if get(k) != (200, v)]
    return bad


def replicas_in_sync():
    return all(len({r["applied"] for r in s["replicas"]}) == 1 and None not in {r["applied"] for r in s["replicas"]}
               for s in shards())


try:
    spawn("coordinator", "coordinator.py", PORT=COORD_PORT, READ_QUORUM=2, TABLES_FILE=os.path.join(TMP, "tables.json"))
    start_shard("a", 19000)
    start_shard("b", 19010)
    wait(lambda: len(shards()) == 2 and all(s["in_ring"] and len(s["replicas"]) == 3 for s in shards()),
         "2 shards with 3 replicas each in the ring")
    print("PASS  2 shards x 3 replicas registered, 1 leader each")

    subprocess.run(["bash", os.path.join(ROOT, "scripts", "smoke.sh")], check=True, env=dict(os.environ, COORD_URL=COORD),
                   stdout=subprocess.DEVNULL)
    print("PASS  API smoke test (CRUD + quorum read right after a write)")
    req("POST", "/tables", json.dumps({"name": "usertable"}).encode())

    # 1. replication: every replica of a shard ends with the same log
    expected = {}
    for i in range(1000):
        expected[f"user{i}"] = f"value-{i}"
        assert put(f"user{i}", f"value-{i}") == 200
    wait(replicas_in_sync, "followers to catch up")
    for s in shards():
        print(f"      {s['id']}: keys={s['keys']} applied per replica={[r['applied'] for r in s['replicas']]}")
    check(sum(s["keys"] for s in shards()) == 1000, "1000 writes committed, all replicas hold the same log")

    # 2. reads are spread over all replicas (R=2 of N=3, rotating)
    before = {r["id"]: r["reads"] for s in shards() for r in s["replicas"]}
    for i in range(900):
        assert get(f"user{i % 1000}")[0] == 200
    after = {r["id"]: r["reads"] for s in shards() for r in s["replicas"]}
    delta = {k: after[k] - before[k] for k in after}
    print("      reads served per replica:", delta)
    for letter in "ab":
        d = [delta[f"{letter}{i}"] for i in (1, 2, 3)]
        check(max(d) - min(d) <= 0.2 * max(d), f"shard-{letter}: read load is even over its 3 replicas {d}")

    # 3. follower down: writes still commit (W=2), reads still work, the follower catches up on restart
    applied_before_kill = status_of("a3")["applied"]
    stop("a3")
    for i in range(1000, 1300):
        expected[f"user{i}"] = f"value-{i}"
        assert put(f"user{i}", f"value-{i}") == 200
    check(not all_readable({k: expected[k] for k in list(expected)[:200]}), "reads fine with a follower down (R=2 of the other 2)")
    leader_applied = status_of("a1")["applied"]
    start_replica("shard-a", "a3", 19003, "follower")
    wait(lambda: status_of("a3")["applied"] == leader_applied, "a3 to catch up")
    st = status_of("a3")
    missed = leader_applied - applied_before_kill
    check(st["received"] == missed, f"a3 recovered its own log, then received only the {missed} missed entries (not all {leader_applied})")

    # 4. leader down: writes to its shard fail, reads work, restart keeps every committed write
    stop("a1")
    codes = []
    for i in range(1300, 1340):
        c = put(f"user{i}", f"value-{i}")
        codes.append(c)
        if c == 200:
            expected[f"user{i}"] = f"value-{i}"
    check(200 in codes and any(c >= 500 for c in codes), f"leader a1 down: shard-a writes fail, shard-b writes work ({codes.count(200)} ok, {len(codes) - codes.count(200)} failed)")
    check(all_readable(expected) == [], f"all {len(expected)} committed keys readable with a leader down")
    start_replica("shard-a", "a1", 19001, "leader")
    wait(lambda: status_of("a1")["applied"] > 0, "a1 to come back")
    print(f"      a1 restarted and replayed {status_of('a1')['applied']} log entries from its file")
    for i in range(1300, 1340):
        k = f"user{i}"
        if k not in expected:
            wait(lambda: put(k, f"value-{i}") == 200, "writes to resume on shard-a")
            expected[k] = f"value-{i}"
    check(all_readable(expected) == [], "after the leader restart nothing was lost and writes work again")

    # 5. dynamic shards: a third shard joins, then one leaves
    start_shard("c", 19020)
    wait(lambda: len(shards()) == 3 and all(s["in_ring"] for s in shards()), "shard-c in the ring")
    wait(replicas_in_sync, "replicas in sync after the join")
    wait(lambda: sum(s["keys"] for s in shards()) == len(expected), "key counts to settle")
    ks = {s["id"]: s["keys"] for s in shards()}
    check(ks["shard-c"] > 0 and all_readable(expected) == [], f"shard-c joined, keys moved {ks}, none lost or duplicated")
    st, body = req("DELETE", "/shards/shard-b")
    print("      remove shard-b:", body.decode())
    wait(lambda: sum(s["keys"] for s in shards()) == len(expected), "key counts to settle")
    check(all_readable(expected) == [], "shard-b removed, all keys still readable")
    print("\nALL CHECKS PASSED")
finally:
    for p in PROCS.values():
        if p.poll() is None:
            p.terminate()
    shutil.rmtree(TMP, ignore_errors=True)

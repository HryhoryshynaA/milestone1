#!/usr/bin/env python3

import http.client
import os
import random
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))
import auth

SECRET = os.environ.get("AUTH_SECRET", "")
APP = os.path.join(ROOT, "app")
TMP = "/tmp/kv-cluster"
COORD_PORT = 18000
COORD = f"http://127.0.0.1:{COORD_PORT}"
REPLICAS = {f"{s}{i}": (f"shard-{s}", 19000 + (0 if s == "a" else 10) + i, "leader" if i == 1 else "follower")
            for s in "ab" for i in (1, 2, 3)}
PROCS = {}
LOAD = {"on": True, "rate": float(os.environ.get("LOAD_RATE", "40"))}


def spawn(name, script, **env):
    e = dict(os.environ, PYTHONUNBUFFERED="1", SERVICE_NAME=name, **{k: str(v) for k, v in env.items()})
    PROCS[name] = subprocess.Popen([sys.executable, os.path.join(APP, script)], env=e,
                                   stdout=open(os.path.join(TMP, name + ".log"), "ab"), stderr=subprocess.STDOUT)


def start_replica(name):
    shard, port, role = REPLICAS[name]
    spawn(name, "replica.py", SHARD=shard, REPLICA_ID=name, PORT=port, ROLE=role, SELF_URL=f"http://127.0.0.1:{port}",
          COORDINATOR_URL=COORD, WRITE_QUORUM=2, REPLICATION_FACTOR=3, DATA_DIR=os.path.join(TMP, "data", name))


def bearer(profile, tables=("*",)):
    if not SECRET:
        return {}
    return {"Authorization": "Bearer " + auth.issue(SECRET, profile, auth.PROFILES[profile], tables)}


def load_forever():
    headers = bearer("benchmark")
    c = http.client.HTTPConnection("127.0.0.1", COORD_PORT, timeout=5)
    n = 0
    while True:
        time.sleep(1 / LOAD["rate"])
        if not LOAD["on"]:
            continue
        n += 1
        k = f"/tables/usertable/records/user{random.randint(0, 2000)}"
        try:
            if n % 4 == 0:
                c.request("PUT", k, body=b"value-%d" % n, headers=headers)
            else:
                c.request("GET", k, headers=headers)
            c.getresponse().read()
        except Exception:
            c.close()
            c = http.client.HTTPConnection("127.0.0.1", COORD_PORT, timeout=5)


def main():
    os.makedirs(TMP, exist_ok=True)
    spawn("coordinator", "coordinator.py", PORT=COORD_PORT, READ_QUORUM=2, TABLES_FILE=os.path.join(TMP, "tables.json"))
    for name in REPLICAS:
        start_replica(name)
    time.sleep(4)
    c = http.client.HTTPConnection("127.0.0.1", COORD_PORT, timeout=5)
    for table in ("usertable", "agent"):
        c.request("POST", "/tables", body=b'{"name":"%s"}' % table.encode(), headers=bearer("admin"))
        c.getresponse().read()
    threading.Thread(target=load_forever, daemon=True).start()
    print("cluster is up. Metrics: curl localhost:18000/metrics   Cluster view: curl localhost:18000/shards")
    try:
        for line in sys.stdin:
            cmd = line.split()
            if not cmd:
                continue
            if cmd[0] == "quit":
                break
            if len(cmd) == 2 and cmd[0] == "kill" and cmd[1] in PROCS and PROCS[cmd[1]].poll() is None:
                PROCS[cmd[1]].terminate()
                PROCS[cmd[1]].wait()
                print(f"stopped {cmd[1]}")
            elif len(cmd) == 2 and cmd[0] == "start" and cmd[1] in REPLICAS:
                start_replica(cmd[1])
                print(f"started {cmd[1]}")
            else:
                print("commands: kill <name> | start <name> | quit   names:", " ".join(REPLICAS))
    except KeyboardInterrupt:
        pass
    finally:
        for p in PROCS.values():
            if p.poll() is None:
                p.terminate()


if __name__ == "__main__":
    main()

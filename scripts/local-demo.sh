#!/usr/bin/env bash
# Runs coordinator + 3 shards on this machine. Proves: routing, spread, and rebalancing when a shard joins/leaves.
set -euo pipefail
cd "$(dirname "$0")/.."
export TABLES_FILE="$(mktemp -u)"
PIDS=()
cleanup(){ kill "${PIDS[@]}" 2>/dev/null || true; }
trap cleanup EXIT
start_shard(){ PORT=$2 SHARD_ID=$1 SHARD_URL=http://127.0.0.1:$2 COORDINATOR_URL=http://127.0.0.1:18000 python3 app/shard.py & PIDS+=($!); }

PORT=18000 python3 app/coordinator.py & PIDS+=($!)
start_shard shard-a 19001
start_shard shard-b 19002
for i in $(seq 1 30); do [[ "$(curl -s http://127.0.0.1:18000/shards 2>/dev/null | python3 -c 'import sys,json;print(len(json.load(sys.stdin)))' 2>/dev/null)" == 2 ]] && break; sleep 0.5; done
export COORD_URL=http://127.0.0.1:18000
bash scripts/smoke.sh

python3 - <<'PY'
import http.client, json
# One reused keep-alive connection. A new connection per request used up the ports on macOS.
conn = http.client.HTTPConnection("127.0.0.1", 18000)
def req(m, p, b=None):
    conn.request(m, p, body=b)
    r = conn.getresponse()
    return r.status, r.read()
def counts(): return {s["id"]: s["keys"] for s in json.loads(req("GET", "/shards")[1])}
req("POST", "/tables", json.dumps({"name": "usertable"}).encode())
N = 3000
for i in range(N): assert req("PUT", f"/tables/usertable/records/user{i}", f"value-{i}".encode())[0] == 200
print("after loading", N, "keys on 2 shards:", counts())
PY

start_shard shard-c 19003
for i in $(seq 1 30); do [[ "$(curl -s $COORD_URL/shards | python3 -c 'import sys,json;print(len(json.load(sys.stdin)))' 2>/dev/null)" == 3 ]] && break; sleep 0.5; done
python3 - <<'PY'
import http.client, json
# One reused keep-alive connection. A new connection per request used up the ports on macOS.
conn = http.client.HTTPConnection("127.0.0.1", 18000)
def req(m, p, b=None):
    conn.request(m, p, body=b)
    r = conn.getresponse()
    return r.status, r.read()
def counts(): return {s["id"]: s["keys"] for s in json.loads(req("GET", "/shards")[1])}
N = 3000
c = counts(); print("after shard-c joined:", c, "total", sum(c.values()))
bad = [i for i in range(N) if req("GET", f"/tables/usertable/records/user{i}") != (200, f"value-{i}".encode())]
assert not bad and sum(c.values()) == N, f"lost or wrong keys: {bad[:5]}"
print("PASS  all", N, "keys still readable, none lost, none duplicated")
print("remove shard-b:", req("DELETE", "/shards/shard-b")[1].decode())
c = counts(); print("after shard-b left:", c, "total", sum(c.values()))
bad = [i for i in range(N) if req("GET", f"/tables/usertable/records/user{i}") != (200, f"value-{i}".encode())]
assert not bad and sum(c.values()) == N, f"lost or wrong keys: {bad[:5]}"
print("PASS  all", N, "keys still readable after removal")
PY
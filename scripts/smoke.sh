#!/usr/bin/env bash
# Quick end-to-end check of the coordinator API. COORD_URL=http://host:8000 ./scripts/smoke.sh
set -euo pipefail
C="${COORD_URL:-http://localhost:8000}"
ok(){ echo "PASS  $*"; }; bad(){ echo "FAIL  $*"; exit 1; }
code(){ curl -s -m 10 -o /dev/null -w '%{http_code}' "$@" || true; }
expect(){ local want="$1" what="$2"; shift 2; local got; got=$(code "$@"); [[ "$got" == "$want" ]] && ok "$what ($got)" || bad "$what: wanted $want, got $got (000 = cannot connect to $C)"; }

curl -s -m 10 -o /dev/null -X POST -H 'Content-Type: application/json' -d '{"name":"smoke"}' "$C/tables" || true
curl -s -m 10 -o /dev/null -X DELETE "$C/tables/smoke/records/k1" || true

expect 404 "EXISTS on missing key"        -I "$C/tables/smoke/records/k1"
expect 200 "CREATE new key"               -X POST -d v1 "$C/tables/smoke/records/k1"
expect 200 "EXISTS on present key"        -I "$C/tables/smoke/records/k1"
expect 409 "CREATE same key again"        -X POST -d v1 "$C/tables/smoke/records/k1"
[[ "$(curl -s "$C/tables/smoke/records/k1")" == "v1" ]] && ok "READ returns v1" || bad "READ returned wrong value"
expect 200 "UPDATE (PUT)"                 -X PUT -d v2 "$C/tables/smoke/records/k1"
[[ "$(curl -s "$C/tables/smoke/records/k1")" == "v2" ]] && ok "READ returns v2" || bad "READ returned wrong value"
expect 200 "DELETE"                       -X DELETE "$C/tables/smoke/records/k1"
expect 404 "READ after delete"            "$C/tables/smoke/records/k1"
expect 404 "unknown table"                "$C/tables/nope/records/k1"
echo "shards: $(curl -s "$C/shards")"

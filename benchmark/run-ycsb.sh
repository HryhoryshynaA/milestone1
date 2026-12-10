#!/usr/bin/env bash
# Run ON THE LOADGEN instance, with load.py in the same folder:
#   COORD=http://<coordinator private ip>:8000 ./run-ycsb.sh
# The REST binding of YCSB cannot create data and takes its keys from "trace files",
# so: (1) write the trace files, (2) load the table with load.py, (3) run workloads A, B, C with RestWorkload.
set -euo pipefail
COORD="${COORD:?set COORD=http://<coordinator-private-ip>:8000}"
HERE="$(cd "$(dirname "$0")" && pwd)"
VER=0.17.0
TABLE="${TABLE:-ycsb$(date +%H%M%S)}"     # a fresh table per run, so a repeated run starts clean
RECORDS="${RECORDS:-10000}"; OPS="${OPS:-20000}"; THREADS="${THREADS:-16}"
OUT="$PWD/results/$(date +%Y%m%d-%H%M%S)"; mkdir -p "$OUT"
[[ -d "ycsb-$VER" ]] || curl -fsSL "https://github.com/brianfrankcooper/YCSB/releases/download/$VER/ycsb-$VER.tar.gz" | tar xz

# 1. trace files: which keys YCSB may read and update. Insert/delete traces are required by the binding but unused (proportion 0).
seq 0 $((RECORDS - 1)) | sed 's/^/user/' > "$OUT/readtrace.txt"
cp "$OUT/readtrace.txt" "$OUT/updatetrace.txt"
seq 0 9 | sed 's/^/newuser/' > "$OUT/inserttrace.txt"
cp "$OUT/inserttrace.txt" "$OUT/deletetrace.txt"

# 2. table and data
curl -s -X POST -H 'Content-Type: application/json' -d "{\"name\":\"$TABLE\"}" "$COORD/tables"; echo
python3 "$HERE/load.py" "$COORD" "$TABLE" "$RECORDS" "$THREADS" | tee "$OUT/load.txt"
[[ "$(curl -s -o /dev/null -w '%{http_code}' "$COORD/tables/$TABLE/records/user0")" == 200 ]] || { echo "load check failed"; exit 1; }
echo "table $TABLE loaded: $(curl -s "$COORD/shards" | python3 -c 'import sys,json;print([(s["id"],s["keys"]) for s in json.load(sys.stdin)])')"

# 3. workloads. -p on the command line overrides the workload file.
cd "ycsb-$VER"
P=(-p workload=site.ycsb.workloads.RestWorkload
   -p "url.prefix=$COORD/tables/$TABLE/records/"
   -p "url.trace.read=$OUT/readtrace.txt" -p "url.trace.update=$OUT/updatetrace.txt"
   -p "url.trace.insert=$OUT/inserttrace.txt" -p "url.trace.delete=$OUT/deletetrace.txt"
   -p operationcount="$OPS" -p fieldcount=1 -p fieldlength=100 -threads "$THREADS")
# We call java directly. YCSB's bin/ycsb launcher is a Python 2 script and breaks on machines without it.
CP="rest-binding/conf:conf:lib/*:rest-binding/lib/*"
for w in a b c; do
  java -cp "$CP" site.ycsb.Client -db site.ycsb.webservice.rest.RestClient -t -s -P "workloads/workload$w" "${P[@]}" | tee "$OUT/run-$w.txt"
done

echo; echo "=== summary (copy into docs/m3/benchmark.md) ==="
for f in "$OUT"/load.txt "$OUT"/run-*.txt; do
  echo "--- $(basename "$f")"
  grep -E '^\[OVERALL\], Throughput|^\[(READ|UPDATE|INSERT)\], (Operations|AverageLatency|99thPercentileLatency|Return=)' "$f" || true
done
if grep -q 'Return=\(ERROR\|NOT_FOUND\|BAD\)' "$OUT"/run-*.txt; then echo "!!! some operations failed: do NOT use these numbers"; exit 1; fi
curl -s "$COORD/shards"; echo
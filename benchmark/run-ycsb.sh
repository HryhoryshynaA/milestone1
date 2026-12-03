#!/usr/bin/env bash
set -euo pipefail
COORD="${COORD:?set COORD=http://<coordinator-private-ip>:8000}"
VER=0.17.0
RECORDS="${RECORDS:-10000}"; OPS="${OPS:-20000}"; THREADS="${THREADS:-16}"
OUT="$PWD/results/$(date +%Y%m%d-%H%M%S)"; mkdir -p "$OUT"
[[ -d "ycsb-$VER" ]] || curl -fsSL "https://github.com/brianfrankcooper/YCSB/releases/download/$VER/ycsb-$VER.tar.gz" | tar xz
cd "ycsb-$VER"

TRACE_INS="$OUT/insert.trace"
TRACE_RUN="$OUT/run.trace"
seq 0 "$OPS" | awk -v ts="$(date +%s)" '{print "ins_" ts "_" $1}' > "$TRACE_INS"
seq 0 "$RECORDS" | awk '{print "user" $1}' > "$TRACE_RUN"

curl -s -X POST -H 'Content-Type: application/json' -d '{"name":"usertable"}' "$COORD/tables" || true
echo; curl -s "$COORD/shards"; echo

P=(
  -p workload=site.ycsb.workloads.RestWorkload
  -p "url.prefix=$COORD/tables/usertable/records/"
  -p "url.trace.insert=$TRACE_INS"
  -p "url.trace.read=$TRACE_RUN"
  -p "url.trace.update=$TRACE_RUN"
  -p "url.trace.delete=$TRACE_RUN"
  -p "insertrecordcount=$OPS"
  -p "readrecordcount=$RECORDS"
  -p "updaterecordcount=$RECORDS"
  -p "deleterecordcount=$RECORDS"
  -p recordcount="$RECORDS"
  -p operationcount="$OPS"
  -p fieldlength=100
  -p requestdistribution=uniform
  -threads "$THREADS"
)

PAYLOAD=$(head -c 100 /dev/zero | tr '\0' 'x')
xargs -P "$THREADS" -I {} curl -s -o /dev/null -X PUT -d "data=$PAYLOAD" "$COORD/tables/usertable/records/{}" < "$TRACE_RUN"

bin/ycsb.sh run rest -s -P workloads/workloada "${P[@]}" \
  -p insertproportion=1 -p readproportion=0 -p updateproportion=0 -p scanproportion=0 \
  | tee "$OUT/load.txt"

for w in a b c; do
  bin/ycsb.sh run rest -s -P "workloads/workload$w" "${P[@]}" | tee "$OUT/run-$w.txt"
done

echo; echo "=== summary (copy into docs/m2/benchmark.md) ==="
for f in "$OUT"/*.txt; do
  echo "--- $(basename "$f")"
  grep -E '^\[(OVERALL)\], (RunTime|Throughput)|^\[(READ|UPDATE|INSERT)\], (Operations|AverageLatency|95thPercentileLatency|99thPercentileLatency|Return=)' "$f" || true
done
curl -s "$COORD/shards"; echo

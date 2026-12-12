#!/usr/bin/env bash
set -euo pipefail
COORD="${COORD:?set COORD=http://<coordinator-private-ip>:8000}"
SHAPE="${SHAPE:?set SHAPE=gradual|spike|sustained}"
HERE="$(cd "$(dirname "$0")" && pwd)"
VER=0.17.0
TABLE="${TABLE:-ycsb$(date +%H%M%S)}"
RECORDS="${RECORDS:-10000}"
OPS="${OPS:-100000000}"
PHASE_SECONDS="${PHASE_SECONDS:-180}"
OUT="$PWD/results/$SHAPE-$(date +%Y%m%d-%H%M%S)"; mkdir -p "$OUT"
[[ -d "ycsb-$VER" ]] || curl -fsSL "https://github.com/brianfrankcooper/YCSB/releases/download/$VER/ycsb-$VER.tar.gz" | tar xz

case "$SHAPE" in
  gradual)   PHASES="2 4 8 16 24 32 48" ;;
  spike)     PHASES="4 4 64 64 4 4" ;;
  sustained) PHASES="48 48 48 48 48 48 48 48" ;;
  *) echo "unknown SHAPE"; exit 2 ;;
esac

AUTH=(); [[ -n "${KV_TOKEN:-}" ]] && AUTH=(-H "Authorization: Bearer $KV_TOKEN")
ADMIN=(${AUTH[@]+"${AUTH[@]}"}); [[ -n "${KV_ADMIN_TOKEN:-}" ]] && ADMIN=(-H "Authorization: Bearer $KV_ADMIN_TOKEN")
seq 0 $((RECORDS - 1)) | sed 's/^/user/' > "$OUT/readtrace.txt"
cp "$OUT/readtrace.txt" "$OUT/updatetrace.txt"
seq 0 9 | sed 's/^/newuser/' > "$OUT/inserttrace.txt"
cp "$OUT/inserttrace.txt" "$OUT/deletetrace.txt"
curl -s -X POST ${ADMIN[@]+"${ADMIN[@]}"} -H 'Content-Type: application/json' -d "{\"name\":\"$TABLE\"}" "$COORD/tables"; echo
python3 "$HERE/load.py" "$COORD" "$TABLE" "$RECORDS" 16 | tee "$OUT/load.txt"

CP="rest-binding/conf:conf:lib/*:rest-binding/lib/*"
echo "shape,phase,threads,started,throughput_ops_s,read_avg_us,read_p99_us,update_p99_us,shards,replicas_up,errors" > "$OUT/phases.csv"
cd "ycsb-$VER"
n=0
for threads in $PHASES; do
  n=$((n + 1))
  P=(-p workload=site.ycsb.workloads.RestWorkload -p "url.prefix=$COORD/tables/$TABLE/records/"
     -p "url.trace.read=$OUT/readtrace.txt" -p "url.trace.update=$OUT/updatetrace.txt"
     -p "url.trace.insert=$OUT/inserttrace.txt" -p "url.trace.delete=$OUT/deletetrace.txt"
     -p operationcount="$OPS" -p maxexecutiontime="$PHASE_SECONDS" -p fieldcount=1 -p fieldlength=100 -threads "$threads")
  [[ -n "${KV_TOKEN:-}" ]] && P+=(-p "headers=Accept */* X-Api-Token $KV_TOKEN")
  started=$(date +%H:%M:%S)
  java -cp "$CP" site.ycsb.Client -db site.ycsb.webservice.rest.RestClient -t -s -P workloads/workloada "${P[@]}" | tee "$OUT/phase-$n.txt" > /dev/null
  f="$OUT/phase-$n.txt"
  val() { grep -E "^\[$1\], $2" "$f" | head -1 | awk -F', ' '{print $3}'; }
  info=$(curl -s ${AUTH[@]+"${AUTH[@]}"} "$COORD/shards" | python3 -c 'import sys,json;s=json.load(sys.stdin);print(len(s),sum(1 for x in s for r in x["replicas"] if r.get("up")))' 2>/dev/null || echo "? ?")
  errors=$(grep -cE 'Return=(ERROR|BAD)' "$f" || true)
  echo "$SHAPE,$n,$threads,$started,$(val OVERALL 'Throughput'),$(val READ 'AverageLatency'),$(val READ '99thPercentileLatency'),$(val UPDATE '99thPercentileLatency'),${info% *},${info#* },$errors" | tee -a "$OUT/phases.csv"
done
echo "results in $OUT"
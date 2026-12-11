#!/usr/bin/env bash
set -euo pipefail
C="${COORD_URL:-http://localhost:18000}"
NOW=$(python3 -c 'import time; print(int(time.time()*1_000_000))')
OLD=$NOW; NEW=$((NOW + 5000000))          # NEW is 5 seconds "later" than OLD
K="$C/tables/demo/records/conflict-$NOW"
hdr(){ grep -i "^$1:" | tr -d '\r'; }
curl -s -o /dev/null -X POST -d '{"name":"demo"}' "$C/tables"

echo "1) client A writes 'from-A' with timestamp NEW"
curl -si -X PUT -H "X-Timestamp: $NEW" -H "X-Writer: client-A" -H "X-Trace-Id: demo-trace-1" -d from-A "$K" | hdr x-write-applied
echo "2) client B writes 'from-B' with an OLDER timestamp (it was delayed on the network). It must lose:"
curl -si -X PUT -H "X-Timestamp: $OLD" -H "X-Writer: client-B" -d from-B "$K" | hdr x-write-applied
echo "3) read the key: the value must still be 'from-A', and the version stamp is shown"
curl -si "$K" | tr -d '\r' | grep -i -E "^(x-timestamp|x-version)|^from-"
echo "4) an old DELETE must not delete the newer value"
curl -si -X DELETE -H "X-Timestamp: $OLD" "$K" | hdr x-write-applied
echo "   still there? -> $(curl -s "$K")"
echo "5) a newer write wins again"
curl -si -X PUT -H "X-Timestamp: $((NEW + 1000000))" -d from-A2 "$K" | hdr x-write-applied
echo "   value now: $(curl -s "$K")"
echo
echo "Trace 'demo-trace-1' in the logs of every process (works if the logs are in /tmp/kv-cluster):"
grep -h '"demo-trace-1"' /tmp/kv-cluster/*.log 2>/dev/null | python3 -c "import sys,json;[print('  ',(r:=json.loads(l))['service'],r['event'],r.get('method',''),r.get('route',''),r.get('status',''),str(r.get('ms',''))+' ms') for l in sys.stdin]" || true

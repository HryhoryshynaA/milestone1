import csv
import sys

rows = list(csv.DictReader(open(sys.argv[1])))
up = float(sys.argv[2])


def num(v):
    return float(v) if v not in ("", None) else None


first_high = next((r["time"] for r in rows if (num(r["p99_ms"]) or 0) > up), None)
actions = [(r["time"], r["action"], r["shards"]) for r in rows if r["action"] not in ("hold", "none", "")]
peak = max(rows, key=lambda r: num(r["p99_ms"]) or 0)
print("first tick above threshold:", first_high)
print("actions:", actions)
print("peak p99:", peak["p99_ms"], "at", peak["time"], "shards", peak["shards"])
print("max shards:", max(int(r["shards"]) for r in rows))
print("max replicas up:", max(int(float(r["replicas_up"])) for r in rows if r["replicas_up"]))

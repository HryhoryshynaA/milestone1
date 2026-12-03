"""Numbers for ADR-0005: spread and data movement for different vnode counts.
Averaged over 20 different sets of shard names, so one lucky or unlucky layout does not decide."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from ring import Ring  # noqa: E402

KEYS = [f"usertable/user{i}" for i in range(20000)]
TRIALS = 20
print("vnodes | 3 shards: biggest share, avg of 20 layouts (ideal 33.3%) | worst layout | ring size")
for v in (1, 8, 32, 128, 512):
    biggest = []
    for t in range(TRIALS):
        r = Ring(v)
        for s in "abc":
            r.add(f"t{t}-shard-{s}")
        cnt = {}
        for k in KEYS:
            o = r.get(k)
            cnt[o] = cnt.get(o, 0) + 1
        biggest.append(max(cnt.values()) / len(KEYS) * 100)
    print(f"{v:6d} | avg {sum(biggest)/TRIALS:5.1f}%  | worst {max(biggest):5.1f}% | {v*3} ring points")

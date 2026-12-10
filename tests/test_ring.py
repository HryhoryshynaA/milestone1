import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from ring import Ring  # noqa: E402

KEYS = [f"usertable/user{i}" for i in range(20000)]


def ring_of(*ids):
    r = Ring(128)
    for i in ids:
        r.add(i)
    return r


class RingTest(unittest.TestCase):
    def test_same_key_same_shard(self):
        r = ring_of("a", "b")
        self.assertEqual(r.get("t/x"), r.get("t/x"))

    def test_empty_ring_raises(self):
        with self.assertRaises(LookupError):
            Ring().get("k")

    def test_spread_is_roughly_even(self):
        r, counts = ring_of("a", "b", "c"), {}
        for k in KEYS:
            counts[r.get(k)] = counts.get(r.get(k), 0) + 1
        for c in counts.values():
            self.assertAlmostEqual(c / len(KEYS), 1 / 3, delta=0.08)

    def test_adding_a_shard_moves_only_keys_to_the_new_shard(self):
        before, after = ring_of("a", "b"), ring_of("a", "b", "c")
        moved = [k for k in KEYS if before.get(k) != after.get(k)]
        self.assertTrue(all(after.get(k) == "c" for k in moved))
        self.assertAlmostEqual(len(moved) / len(KEYS), 1 / 3, delta=0.08)

    def test_removing_a_shard_restores_old_owners(self):
        r = ring_of("a", "b", "c")
        r.remove("c")
        two = ring_of("a", "b")
        self.assertTrue(all(r.get(k) == two.get(k) for k in KEYS))


if __name__ == "__main__":
    unittest.main()

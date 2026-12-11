import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import replica  # noqa: E402


class LwwTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        replica.STATE = replica.State(self.dir, fsync=False)
        replica.W = 1

    def put(self, v, ts, writer="c1", method="PUT", key="k"):
        return replica.leader_write(method, key, v, ts, writer)

    def value(self, key="k"):
        return replica.STATE.store[key][1]

    def test_newer_write_wins(self):
        self.put(b"old", 100)
        code, _, applied = self.put(b"new", 200)
        self.assertEqual((code, applied), (200, True))
        self.assertEqual(self.value(), b"new")

    def test_older_write_is_discarded_even_if_it_arrives_last(self):
        self.put(b"new", 200)
        code, _, applied = self.put(b"old", 100)
        self.assertEqual((code, applied), (200, False))
        self.assertEqual(self.value(), b"new")
        self.assertEqual(len(replica.STATE.log), 1)

    def test_same_timestamp_is_decided_by_writer_id(self):
        self.put(b"from-b", 100, "writer-b")
        self.put(b"from-a", 100, "writer-a")
        self.assertEqual(self.value(), b"from-b")

    def test_delete_is_a_write_too(self):
        self.put(b"v", 100)
        self.assertEqual(self.put(None, 300, method="DELETE")[2], True)
        self.assertEqual(self.put(b"zombie", 200)[2], False)
        self.assertIsNone(self.value())

    def test_stale_delete_does_not_delete_newer_value(self):
        self.put(b"v", 500)
        self.assertEqual(self.put(None, 100, method="DELETE")[2], False)
        self.assertEqual(self.value(), b"v")

    def test_stamps_survive_a_restart(self):
        self.put(b"new", 200, "c9")
        again = replica.State(self.dir, fsync=False)
        self.assertEqual(again.stamps["k"], (200, "c9"))
        replica.STATE = again
        self.assertEqual(self.put(b"old", 100)[2], False)


if __name__ == "__main__":
    unittest.main()

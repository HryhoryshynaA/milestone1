import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from replica import State  # noqa: E402


class StateTest(unittest.TestCase):
    def test_restart_rebuilds_state_from_the_log_file(self):
        d = tempfile.mkdtemp()
        State(d).append([(1, "a", b"x"), (2, "b", b"y"), (3, "a", None)])
        s = State(d)
        self.assertEqual(len(s.log), 3)
        self.assertEqual(s.store["a"], (3, None))   # deleted, but the tombstone keeps version 3
        self.assertEqual(s.store["b"], (2, b"y"))

    def test_half_written_last_line_is_cut_off(self):
        d = tempfile.mkdtemp()
        State(d).append([(1, "a", b"x"), (2, "b", b"y")])
        with open(os.path.join(d, "log.jsonl"), "ab") as f:
            f.write(b'{"o": 3, "k": "c", "v"')      # crash in the middle of a write
        s = State(d)
        self.assertEqual(len(s.log), 2)
        s.append([(3, "c", b"z")])
        self.assertEqual(len(State(d).log), 3)       # the file is clean again

    def test_offsets_are_consecutive(self):
        d = tempfile.mkdtemp()
        s = State(d)
        s.append([(1, "a", b"1")])
        s.append([(2, "a", b"2")])
        self.assertEqual([e[0] for e in State(d).log], [1, 2])
        self.assertEqual(State(d).store["a"], (2, b"2"))


if __name__ == "__main__":
    unittest.main()

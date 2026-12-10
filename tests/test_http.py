import io
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from common import BaseHandler  # noqa: E402


def handler(headers, raw):
    h = BaseHandler.__new__(BaseHandler)   # no socket needed to test body parsing
    h.headers, h.rfile = headers, io.BytesIO(raw)
    return h


class BodyTest(unittest.TestCase):
    def test_content_length_body(self):
        self.assertEqual(handler({"Content-Length": "5"}, b"hello").body(), b"hello")

    def test_no_body(self):
        self.assertEqual(handler({}, b"").body(), b"")

    def test_chunked_body(self):
        raw = b"3\r\nabc\r\n2\r\nde\r\n0\r\n\r\nGET /next"
        h = handler({"Transfer-Encoding": "chunked"}, raw)
        self.assertEqual(h.body(), b"abcde")
        self.assertEqual(h.rfile.read(), b"GET /next")   # nothing of the next request was eaten

    def test_chunked_hex_size_and_extension(self):
        h = handler({"Transfer-Encoding": "chunked"}, b"64;ext=1\r\n" + b"x" * 100 + b"\r\n0\r\n\r\n")
        self.assertEqual(h.body(), b"x" * 100)


if __name__ == "__main__":
    unittest.main()

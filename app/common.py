"""Tiny HTTP helpers shared by coordinator and replicas. Standard library only (ADR-0004)."""
import http.client
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


class BaseHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"   # keep-alive: no new TCP connection per request
    disable_nagle_algorithm = True  # without this, header+body writes wait ~40 ms for a delayed ACK

    def log_message(self, *args):
        pass  # logging every request would distort the benchmark

    def body(self):
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            return self._read_chunked()   # Java's HttpClient (YCSB) sends bodies like this
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def _read_chunked(self):
        data = b""
        while True:
            size = int(self.rfile.readline(1024).split(b";")[0].strip() or b"0", 16)   # chunk size in hex
            if size == 0:
                while self.rfile.readline(1024).strip():   # skip trailers up to the empty line
                    pass
                return data
            data += self.rfile.read(size)
            self.rfile.readline(4)                         # the CRLF after each chunk

    def send(self, code, data=b"", headers=None):
        ctype = "application/octet-stream"
        if isinstance(data, (dict, list)):
            data, ctype = json.dumps(data).encode(), "application/json"
        elif isinstance(data, str):
            data, ctype = data.encode(), "text/plain"
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_GET(self): self.handle_any("GET")
    def do_HEAD(self): self.handle_any("HEAD")
    def do_POST(self): self.handle_any("POST")
    def do_PUT(self): self.handle_any("PUT")
    def do_DELETE(self): self.handle_any("DELETE")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 256


def serve(handler, port):
    Server(("0.0.0.0", port), handler).serve_forever()


class Client:
    """HTTP client with one keep-alive connection per (thread, server)."""

    def __init__(self, timeout=3):
        self.timeout = timeout
        self._local = threading.local()

    def request(self, base_url, method, path, body=None):
        """Returns (status, lower-case headers dict, body bytes). Raises OSError if the server is unreachable."""
        conns = getattr(self._local, "conns", None)
        if conns is None:
            conns = self._local.conns = {}
        for attempt in (0, 1):
            c = conns.get(base_url)
            reused = c is not None and c.sock is not None
            if c is None:
                u = urlsplit(base_url)
                c = conns[base_url] = http.client.HTTPConnection(u.hostname, u.port, timeout=self.timeout)
            try:
                if c.sock is None:
                    c.connect()
                    c.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                c.request(method, path, body=body)
                r = c.getresponse()
                data = r.read()
                return r.status, {k.lower(): v for k, v in r.getheaders()}, data
            except (OSError, http.client.HTTPException):
                c.close()
                conns.pop(base_url, None)
                if attempt or not reused:   # retry once only if an old keep-alive connection went stale
                    raise
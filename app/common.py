import http.client
import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import obs

VERSION = os.environ.get("APP_VERSION", "dev")
STARTED = time.time()


class BodyTooLarge(Exception):
    pass


class BaseHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, *args):
        pass

    trace = "-"
    status = 0
    principal = None
    claims = None

    def health(self):
        return True, {}

    def body(self, limit=None):
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            return self._read_chunked(limit)
        n = int(self.headers.get("Content-Length") or 0)
        if limit is not None and n > limit:
            raise BodyTooLarge(limit)
        return self.rfile.read(n) if n else b""

    def _read_chunked(self, limit=None):
        data = b""
        while True:
            size = int(self.rfile.readline(1024).split(b";")[0].strip() or b"0", 16)
            if size == 0:
                while self.rfile.readline(1024).strip():
                    pass
                return data
            if limit is not None and len(data) + size > limit:
                raise BodyTooLarge(limit)
            data += self.rfile.read(size)
            self.rfile.readline(4)

    def send(self, code, data=b"", headers=None):
        ctype = "application/octet-stream"
        if isinstance(data, (dict, list)):
            data, ctype = json.dumps(data).encode(), "application/json"
        elif isinstance(data, str):
            data, ctype = data.encode(), "text/plain"
        self.status = code
        self.send_response(code)
        self.send_header("X-Trace-Id", self.trace)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def dispatch(self, method):
        self.trace = self.headers.get("X-Trace-Id") or obs.new_trace_id()
        self.principal = None
        self.claims = None
        path = self.path.split("?")[0]
        if path == "/metrics":
            return self.send(200, obs.render())
        if path == "/health":
            ok, details = self.health()
            return self.send(200 if ok else 503, {
                "status": "UP" if ok else "DEGRADED",
                "service": obs.SERVICE,
                "version": VERSION,
                "uptime_seconds": int(time.time() - STARTED),
                **details,
            })
        if path == "/version":
            return self.send(200, {"service": obs.SERVICE, "version": VERSION, "started_at": int(STARTED)})
        start = time.time()
        self.status = 500
        try:
            self.handle_any(method)
        finally:
            took = time.time() - start
            route = obs.route_of(self.path)
            obs.observe(method, route, self.status, took)
            if obs.ACCESS_LOG or self.status >= 500:
                extra = {"sub": self.principal} if self.principal else {}
                obs.log(
                    "request",
                    self.trace,
                    method=method,
                    route=route,
                    status=self.status,
                    ms=round(took * 1000, 2),
                    **extra
                )

    def do_GET(self):
        self.dispatch("GET")

    def do_HEAD(self):
        self.dispatch("HEAD")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 256


def serve(handler, port):
    Server(("0.0.0.0", port), handler).serve_forever()


class Client:
    def __init__(self, timeout=3):
        self.timeout = timeout
        self._local = threading.local()

    def request(self, base_url, method, path, body=None, headers=None):
        conns = getattr(self._local, "conns", None)
        if conns is None:
            conns = self._local.conns = {}
        for attempt in (0, 1):
            c = conns.get(base_url)
            reused = c is not None and c.sock is not None
            if c is None:
                u = urlsplit(base_url)
                c = conns[base_url] = http.client.HTTPConnection(
                    u.hostname,
                    u.port,
                    timeout=self.timeout
                )
            try:
                if c.sock is None:
                    c.connect()
                    c.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                c.request(method, path, body=body, headers=headers or {})
                r = c.getresponse()
                data = r.read()
                return r.status, {k.lower(): v for k, v in r.getheaders()}, data
            except (OSError, http.client.HTTPException):
                c.close()
                conns.pop(base_url, None)
                if attempt or not reused:
                    raise

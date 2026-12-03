"""Tiny HTTP helpers shared by coordinator and shard. Standard library only,
because the private subnets have no internet (no NAT, ADR-0004)."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class BaseHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alive: no new TCP connection per request
    disable_nagle_algorithm = True  # without this, header+body writes wait ~40 ms for a delayed ACK

    def log_message(self, *args):
        pass  # logging every request would distort the benchmark

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def send(self, code, data=b""):
        ctype = "application/octet-stream"
        if isinstance(data, (dict, list)):
            data, ctype = json.dumps(data).encode(), "application/json"
        elif isinstance(data, str):
            data, ctype = data.encode(), "text/plain"
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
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

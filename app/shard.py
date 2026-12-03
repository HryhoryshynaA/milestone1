"""Shard node: a dumb in-memory key-value store. It knows nothing about tables or hashing."""
import json
import os
import threading
import time
import urllib.request
from urllib.parse import unquote

from common import BaseHandler, serve

STORE = {}
LOCK = threading.Lock()


class Shard(BaseHandler):
    def handle_any(self, method):
        try:
            data = self.body()  # always read the body first, keeps keep-alive in sync
            p = self.path
            if p == "/health":
                return self.send(200, "ok")
            if p == "/count":
                return self.send(200, {"count": len(STORE)})
            if p == "/keys":
                with LOCK:
                    keys = list(STORE)
                return self.send(200, keys)
            if not p.startswith("/data/"):
                return self.send(404, "not found")
            key = unquote(p[len("/data/"):])
            code, payload = 200, b""
            with LOCK:
                if method in ("GET", "HEAD"):
                    if key in STORE:
                        payload = STORE[key]
                    else:
                        code = 404
                elif method == "PUT":          # upsert
                    STORE[key] = data
                elif method == "POST":         # create only
                    if key in STORE:
                        code = 409
                    else:
                        STORE[key] = data
                elif method == "DELETE":
                    if STORE.pop(key, None) is None:
                        code = 404
            self.send(code, payload)
        except Exception as e:
            self.send(500, str(e))


def register_forever():
    """Tell the coordinator we exist. Repeat every 10 s so a restarted coordinator learns us again."""
    body = json.dumps({"id": os.environ["SHARD_ID"], "url": os.environ["SHARD_URL"]}).encode()
    url = os.environ["COORDINATOR_URL"] + "/shards"
    time.sleep(1)
    while True:
        delay = 10
        try:
            req = urllib.request.Request(url, data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=30).read()
        except Exception as e:
            print("register failed, retrying:", e, flush=True)
            delay = 3
        time.sleep(delay)


if __name__ == "__main__":
    if os.environ.get("COORDINATOR_URL"):
        threading.Thread(target=register_forever, daemon=True).start()
    serve(Shard, int(os.environ.get("PORT", "9000")))

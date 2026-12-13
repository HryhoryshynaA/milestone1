import itertools
import threading
import time
from collections import OrderedDict


class ReadCache:
    def __init__(self, max_entries=0, ttl=5.0, max_value_bytes=4096, clock=time.monotonic):
        self.max_entries = max_entries
        self.ttl = ttl
        self.max_value_bytes = max_value_bytes
        self.clock = clock
        self.entries = OrderedDict()
        self.pending = {}
        self.tokens = itertools.count(1)
        self.lock = threading.Lock()

    @property
    def enabled(self):
        return self.max_entries > 0 and self.ttl > 0

    def get(self, key):
        with self.lock:
            item = self.entries.get(key)
            if item is None:
                return None
            if item[3] <= self.clock():
                del self.entries[key]
                return None
            self.entries.move_to_end(key)
            return item[:3]

    def begin(self, key):
        token = next(self.tokens)
        with self.lock:
            self.pending.setdefault(key, set()).add(token)
        return token

    def end(self, key, token):
        with self.lock:
            tokens = self.pending.get(key)
            if tokens is not None:
                tokens.discard(token)
                if not tokens:
                    del self.pending[key]

    def put(self, key, token, data, version, stamp):
        with self.lock:
            tokens = self.pending.get(key)
            alive = tokens is not None and token in tokens
            if tokens is not None:
                tokens.discard(token)
                if not tokens:
                    del self.pending[key]
            if not alive or len(data) > self.max_value_bytes:
                return 0
            self.entries[key] = (data, version, stamp, self.clock() + self.ttl)
            self.entries.move_to_end(key)
            evicted = 0
            while len(self.entries) > self.max_entries:
                self.entries.popitem(last=False)
                evicted += 1
            return evicted

    def invalidate(self, key):
        with self.lock:
            self.entries.pop(key, None)
            self.pending.pop(key, None)

    def size(self):
        with self.lock:
            return len(self.entries)

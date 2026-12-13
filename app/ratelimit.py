import collections
import threading
import time

Decision = collections.namedtuple("Decision", "allowed limit remaining retry_after reset")


class TokenBuckets:
    def __init__(self, clock=time.monotonic, max_clients=10000):
        self.clock = clock
        self.max_clients = max_clients
        self.buckets = {}
        self.lock = threading.Lock()

    def take(self, key, rate, burst, cost=1.0):
        now = self.clock()
        with self.lock:
            tokens, last, _, _ = self.buckets.get(key, (float(burst), now, rate, burst))
            tokens = min(float(burst), tokens + (now - last) * rate)
            allowed = tokens >= cost
            if allowed:
                tokens -= cost
            self.buckets[key] = (tokens, now, rate, burst)
            if len(self.buckets) > self.max_clients:
                self.prune(now)
            retry_after = 0.0 if allowed else (cost - tokens) / rate
            return Decision(allowed, burst, int(tokens), retry_after, (burst - tokens) / rate)

    def prune(self, now):
        for key in [k for k, (tokens, last, rate, burst) in self.buckets.items() if tokens + (now - last) * rate >= burst]:
            del self.buckets[key]

    def size(self):
        with self.lock:
            return len(self.buckets)

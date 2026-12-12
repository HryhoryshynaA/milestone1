import bisect
import hashlib


def h(text):
    return int.from_bytes(hashlib.md5(text.encode()).digest()[:8], "big")


class Ring:
    def __init__(self, vnodes=128):
        self.vnodes = vnodes
        self._owner = {}
        self._points = []

    def add(self, shard_id):
        for i in range(self.vnodes):
            self._owner[h(f"{shard_id}#{i}")] = shard_id
        self._points = sorted(self._owner)

    def copy(self):
        other = Ring(self.vnodes)
        other._owner = dict(self._owner)
        other._points = list(self._points)
        return other

    def remove(self, shard_id):
        self._owner = {p: s for p, s in self._owner.items() if s != shard_id}
        self._points = sorted(self._owner)

    def get(self, key):
        if not self._points:
            raise LookupError("no shards registered")
        i = bisect.bisect(self._points, h(key)) % len(self._points)
        return self._owner[self._points[i]]

    def shards(self):
        return sorted(set(self._owner.values()))

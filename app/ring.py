"""Consistent hash ring with virtual nodes (ADR-0005)."""
import bisect
import hashlib


def h(text):
    """64-bit position on the ring. MD5 is used for spread, not for security."""
    return int.from_bytes(hashlib.md5(text.encode()).digest()[:8], "big")


class Ring:
    def __init__(self, vnodes=128):
        self.vnodes = vnodes
        self._owner = {}    # ring position -> shard id
        self._points = []   # sorted ring positions

    def add(self, shard_id):
        for i in range(self.vnodes):
            self._owner[h(f"{shard_id}#{i}")] = shard_id
        self._points = sorted(self._owner)

    def remove(self, shard_id):
        self._owner = {p: s for p, s in self._owner.items() if s != shard_id}
        self._points = sorted(self._owner)

    def get(self, key):
        """The shard that owns key: first ring point clockwise from hash(key)."""
        if not self._points:
            raise LookupError("no shards registered")
        i = bisect.bisect(self._points, h(key)) % len(self._points)
        return self._owner[self._points[i]]

    def shards(self):
        return sorted(set(self._owner.values()))

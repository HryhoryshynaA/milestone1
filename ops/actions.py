import json
import os
import time

from observe import http_call
from provision import next_shard_id


def emit(event, **fields):
    print(json.dumps({"ts": round(time.time(), 3), "event": event, **fields}), flush=True)


class Actions:
    def __init__(self, coordinator, observer, provisioner, admin_token=None, sleep=time.sleep, clock=time.time,
                 drain_timeout=900):
        self.coordinator = coordinator.rstrip("/")
        self.observer = observer
        self.provisioner = provisioner
        self.admin_token = admin_token
        self.sleep = sleep
        self.clock = clock
        self.drain_timeout = drain_timeout

    def scale_up(self, shards):
        retired = list(self.observer.migration().get("retired", []))
        retired += [s.strip() for s in os.environ.get("RETIRED_SHARDS", "").split(",") if s.strip()]
        shard_id = next_shard_id([s["id"] for s in shards] + self.provisioner.managed() + retired)
        ids = self.provisioner.launch(shard_id)
        emit("scale_up", shard=shard_id, replicas=ids)
        return {"ok": True, "shard": shard_id, "replicas": ids}

    def scale_down(self, victim):
        status, body = http_call(f"{self.coordinator}/shards/{victim}", "DELETE", self.admin_token)
        if status != 202:
            detail = body[:200].decode(errors="replace")
            emit("scale_down_failed", shard=victim, status=status, body=detail)
            return {"ok": False, "status": status, "error": detail}
        deadline = self.clock() + self.drain_timeout
        while self.clock() < deadline:
            self.sleep(2)
            migration = self.observer.migration()
            gone = all(s["id"] != victim for s in self.observer.cluster())
            if migration["state"] == "idle" and gone:
                self.provisioner.terminate(victim)
                emit("scale_down", shard=victim, moved=migration["moved"])
                return {"ok": True, "shard": victim, "moved": migration["moved"]}
            if migration["state"] == "partial":
                emit("scale_down_failed", shard=victim, reason="migration finished with failures", failed=migration["failed"])
                return {"ok": False, "error": "migration finished with failures", "failed": migration["failed"]}
        emit("scale_down_failed", shard=victim, reason="drain timed out")
        return {"ok": False, "error": "drain timed out"}

    def rebalance(self):
        status, body = http_call(f"{self.coordinator}/rebalance", "POST", self.admin_token)
        emit("rebalance", status=status)
        return {"ok": status == 202, "status": status, "body": body[:200].decode(errors="replace")}

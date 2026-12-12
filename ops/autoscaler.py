#!/usr/bin/env python3
import argparse
import csv
import json
import os
import signal
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from actions import Actions, emit
from observe import Observer, summarize
from policy import Policy, PolicyState, decide
from provision import make

COLUMNS = ["time", "epoch", "p50_ms", "p95_ms", "p99_ms", "rps", "error_ratio", "shards", "replicas_up",
           "migration", "action", "reason"]


class Autoscaler:
    def __init__(self, coordinator, observer, provisioner, policy, admin_token=None, timeline=None,
                 sleep=time.sleep, clock=time.time, drain_timeout=900, join_timeout=None):
        self.observer = observer
        self.provisioner = provisioner
        self.policy = policy
        self.state = PolicyState()
        self.join_timeout = join_timeout if join_timeout is not None else float(os.environ.get("JOIN_TIMEOUT_SECONDS", "600"))
        self.pending_since = {}
        self.timeline = timeline
        self.sleep = sleep
        self.clock = clock
        self.actions = Actions(coordinator, observer, provisioner, admin_token, sleep, clock, drain_timeout)
        if timeline and not os.path.exists(timeline):
            with open(timeline, "w", newline="") as f:
                csv.writer(f).writerow(COLUMNS)

    def tick(self):
        now = self.clock()
        snap = self.observer.sample()
        shards = self.observer.cluster()
        summary = summarize(shards)
        migration = self.observer.migration()
        pending = self.stuck_free_pending(summary, now)
        if snap is None:
            decision = ("hold", "warming up")
        else:
            d = decide(self.policy, self.state, snap, summary, migration, pending, now)
            decision = (d.action, d.reason)
        self.record(now, snap, summary, migration, *decision)
        if decision[0] == "scale_up":
            self.actions.scale_up(shards)
        elif decision[0] == "scale_down":
            self.scale_down(summary)
        return decision

    def stuck_free_pending(self, summary, now):
        pending = [s for s in self.provisioner.managed() if s not in summary["shard_ids"]]
        self.pending_since = {s: self.pending_since.get(s, now) for s in pending}
        waiting = []
        for shard in pending:
            if now - self.pending_since[shard] > self.join_timeout:
                emit("join_timeout", shard=shard, waited_seconds=int(now - self.pending_since[shard]))
                self.provisioner.terminate(shard)
                del self.pending_since[shard]
            else:
                waiting.append(shard)
        return waiting

    def scale_down(self, summary):
        candidates = [s for s in self.provisioner.managed() if s in summary["shard_ids"]]
        if not candidates:
            emit("scale_down_skipped", reason="no autoscaled shard to remove")
            return
        self.actions.scale_down(candidates[-1])

    def record(self, now, snap, summary, migration, action, reason):
        snap = snap or {}
        row = [datetime.fromtimestamp(now, timezone.utc).strftime("%H:%M:%S"), int(now),
               snap.get("p50_ms"), snap.get("p95_ms"), snap.get("p99_ms"), snap.get("rps"), snap.get("error_ratio"),
               summary["shards_in_ring"], summary["replicas_up"], migration.get("state"), action, reason]
        emit("tick", **dict(zip(COLUMNS, row)))
        if self.timeline:
            with open(self.timeline, "a", newline="") as f:
                csv.writer(f).writerow(row)

    def run(self, interval, once=False):
        while True:
            try:
                self.tick()
            except Exception as e:
                emit("tick_failed", error=str(e))
            if once:
                return
            self.sleep(interval)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--coordinator", default=os.environ.get("COORDINATOR_URL", "http://127.0.0.1:18000"))
    ap.add_argument("--provider", choices=["local", "aws"], default="local")
    ap.add_argument("--interval", type=float, default=float(os.environ.get("TICK_SECONDS", "15")))
    ap.add_argument("--timeline", default="timeline.csv")
    ap.add_argument("--workdir", default="/tmp/kv-autoscaler")
    ap.add_argument("--stack", default="kv-app-dynamic")
    ap.add_argument("--sd-file")
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    provisioner = make(args.provider, app_dir=os.path.join(root, "app"), coordinator_url=args.coordinator,
                       workdir=args.workdir, sd_file=args.sd_file, stack=args.stack)
    scaler = Autoscaler(args.coordinator, Observer(args.coordinator, os.environ.get("KV_OBSERVER_TOKEN")),
                        provisioner, Policy(), os.environ.get("KV_ADMIN_TOKEN"), args.timeline)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    emit("started", provider=args.provider, **{k: v for k, v in vars(scaler.policy).items()})
    try:
        scaler.run(args.interval, args.once)
    except KeyboardInterrupt:
        pass
    finally:
        provisioner.close()


if __name__ == "__main__":
    main()

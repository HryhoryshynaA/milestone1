import json
import os
import shutil
import subprocess
import sys
import time


def shard_letter(shard_id):
    return shard_id.split("-")[-1]


def next_shard_id(existing):
    used = {shard_letter(s) for s in existing}
    for code in range(ord("a"), ord("z") + 1):
        if chr(code) not in used:
            return f"shard-{chr(code)}"
    raise RuntimeError("no free shard letters")


class LocalProvisioner:
    def __init__(self, app_dir, coordinator_url, workdir, sd_file=None, sd_host="host.docker.internal"):
        self.app_dir = app_dir
        self.coordinator_url = coordinator_url
        self.workdir = workdir
        self.sd_file = sd_file
        self.sd_host = sd_host
        self.procs = {}
        self.shards = {}
        os.makedirs(os.path.join(workdir, "logs"), exist_ok=True)

    @staticmethod
    def ports(shard_id):
        base = 19000 + 10 * (ord(shard_letter(shard_id)) - ord("a"))
        return [base + 1, base + 2, base + 3]

    def launch(self, shard_id):
        letter = shard_letter(shard_id)
        ids = []
        for i, port in enumerate(self.ports(shard_id), 1):
            rid = f"{letter}{i}"
            data = os.path.join(self.workdir, "data", rid)
            shutil.rmtree(data, ignore_errors=True)
            env = dict(
                os.environ,
                PYTHONUNBUFFERED="1",
                SERVICE_NAME=rid,
                SHARD=shard_id,
                REPLICA_ID=rid,
                PORT=str(port),
                ROLE="leader" if i == 1 else "follower",
                SELF_URL=f"http://127.0.0.1:{port}",
                COORDINATOR_URL=self.coordinator_url,
                WRITE_QUORUM="2",
                REPLICATION_FACTOR="3",
                DATA_DIR=data,
            )
            log = open(os.path.join(self.workdir, "logs", rid + ".log"), "ab")
            self.procs[rid] = subprocess.Popen([sys.executable, os.path.join(self.app_dir, "replica.py")],
                                               env=env, stdout=log, stderr=subprocess.STDOUT)
            ids.append(rid)
        self.shards[shard_id] = ids
        self._write_targets()
        return ids

    def terminate(self, shard_id):
        for rid in self.shards.pop(shard_id, []):
            proc = self.procs.pop(rid, None)
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
        self._write_targets()

    def managed(self):
        return sorted(self.shards)

    def close(self):
        for shard_id in list(self.shards):
            self.terminate(shard_id)

    def _write_targets(self):
        if not self.sd_file:
            return
        targets = []
        for shard_id, ids in sorted(self.shards.items()):
            for rid, port in zip(ids, self.ports(shard_id)):
                targets.append({"targets": [f"{self.sd_host}:{port}"], "labels": {"replica": rid, "shard": shard_id}})
        tmp = self.sd_file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(targets, f)
        os.replace(tmp, self.sd_file)


class AwsProvisioner:
    def __init__(self, stack="kv-app-dynamic", network_stack="kv-network-static", run=None, region=None):
        self.run = run or self._run
        self.region = region or os.environ.get("REGION", "us-east-1")
        self.template = self._output(stack, "ShardNodeTemplateName")
        self.subnets = self._output(network_stack, "PrivateSubnetIds").split(",")
        self.name = stack

    def _output(self, stack, key):
        out = self.run(["aws", "cloudformation", "describe-stacks", "--stack-name", stack,
                        "--query", f"Stacks[0].Outputs[?OutputKey=='{key}'].OutputValue", "--output", "text"])
        return out.strip()

    def _run(self, cmd):
        out = subprocess.run(cmd + ["--region", self.region], check=True, capture_output=True, text=True)
        return out.stdout

    def launch(self, shard_id):
        letter = shard_letter(shard_id)
        ids = []
        for i in (1, 2, 3):
            rid = f"{letter}{i}"
            role = "leader" if i == 1 else "follower"
            tags = ",".join([
                f"{{Key=Name,Value={self.name}-{rid}}}",
                f"{{Key=KvShard,Value={shard_id}}}",
                f"{{Key=KvReplica,Value={rid}}}",
                f"{{Key=KvRole,Value={role}}}",
                "{Key=KvManaged,Value=autoscaler}",
            ])
            out = self.run(["aws", "ec2", "run-instances",
                            "--launch-template", f"LaunchTemplateName={self.template},Version=$Latest",
                            "--subnet-id", self.subnets[(i - 1) % len(self.subnets)],
                            "--count", "1",
                            "--tag-specifications", f"ResourceType=instance,Tags=[{tags}]",
                            "--query", "Instances[0].InstanceId", "--output", "text"])
            ids.append(out.strip())
        return ids

    def _instances(self, shard_id=None):
        filters = ["Name=tag:KvManaged,Values=autoscaler", "Name=instance-state-name,Values=pending,running"]
        if shard_id:
            filters.append(f"Name=tag:KvShard,Values={shard_id}")
        out = self.run(["aws", "ec2", "describe-instances", "--filters", *filters,
                        "--query", "Reservations[].Instances[].[InstanceId,Tags[?Key=='KvShard']|[0].Value]",
                        "--output", "text"])
        return [line.split("\t") for line in out.strip().splitlines() if line.strip()]

    def terminate(self, shard_id):
        ids = [i for i, _ in self._instances(shard_id)]
        if ids:
            self.run(["aws", "ec2", "terminate-instances", "--instance-ids", *ids, "--output", "text"])
        return ids

    def managed(self):
        return sorted({shard for _, shard in self._instances()})

    def close(self):
        pass


def make(provider, **kwargs):
    if provider == "aws":
        return AwsProvisioner(stack=kwargs.get("stack", "kv-app-dynamic"), network_stack=kwargs.get("network_stack", "kv-network-static"))
    return LocalProvisioner(kwargs["app_dir"], kwargs["coordinator_url"], kwargs["workdir"], kwargs.get("sd_file"))

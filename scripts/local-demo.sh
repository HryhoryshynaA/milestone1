#!/usr/bin/env bash
# Everything on this machine, no AWS, no Docker: coordinator + 3 replicas per shard.
exec python3 "$(dirname "$0")/local_demo.py"

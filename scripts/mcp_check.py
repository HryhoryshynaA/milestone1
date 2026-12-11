#!/usr/bin/env python3

import asyncio
import json
import os
import sys
import time
import urllib.request

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COORD = os.environ.get("KV_COORDINATOR_URL", "http://localhost:18000")
MODE = sys.argv[1] if len(sys.argv) > 1 else "full"
SCOPES = "read,create,delete" if MODE == "full" else "read"
failed = []


def check(cond, msg):
    print(("PASS  " if cond else "FAIL  ") + msg)
    if not cond:
        failed.append(msg)


async def call(s, tool, **args):
    r = await s.call_tool(tool, args)
    text = r.content[0].text if r.content else ""
    return r.isError, text


async def main():
    try:
        urllib.request.urlopen(urllib.request.Request(COORD + "/tables", data=b'{"name":"agent"}', method="POST"), timeout=5)
    except Exception:
        pass
    params = StdioServerParameters(command=sys.executable, args=[os.path.join(ROOT, "mcp_server", "server.py")],
                                   env={**os.environ, "KV_COORDINATOR_URL": COORD, "KV_SCOPES": SCOPES, "KV_ALLOWED_TABLES": "agent"})
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        tools = (await s.list_tools()).tools
        names = sorted(t.name for t in tools)
        print(f"tools offered with scopes [{SCOPES}]: {names}")
        for t in tools:
            print(f"   {t.name}: required={t.inputSchema.get('required')} properties={list(t.inputSchema['properties'])}")
        k = f"check-{int(time.time())}"
        if MODE == "readonly":
            check(names == ["kv_exists", "kv_read"], "read-only mode: the agent only sees kv_exists and kv_read")
            err, text = await call(s, "kv_exists", table="agent", key=k)
            check(not err and json.loads(text)["exists"] is False, "kv_exists works in read-only mode")
        else:
            check(names == ["kv_create", "kv_delete", "kv_exists", "kv_read"], "full mode: 4 tools offered")
            err, t = await call(s, "kv_exists", table="agent", key=k)
            check(not err and json.loads(t)["exists"] is False, "EXISTS on a missing key -> false")
            err, t = await call(s, "kv_create", table="agent", key=k, value="hello from an agent")
            check(not err and json.loads(t)["created"], "CREATE new key")
            err, t = await call(s, "kv_exists", table="agent", key=k)
            check(not err and json.loads(t)["exists"] is True, "EXISTS on the new key -> true")
            err, t = await call(s, "kv_read", table="agent", key=k)
            d = json.loads(t)
            check(not err and d["value"] == "hello from an agent" and d["timestamp"] > 0, f"READ returns value + version stamp {d.get('timestamp')}")
            err, t = await call(s, "kv_create", table="agent", key=k, value="overwrite?")
            check(err and "already exists" in t, f"CREATE again is refused, no overwrite -> {t[:70]}")
            err, t = await call(s, "kv_read", table="agent", key=k)
            check(json.loads(t)["value"] == "hello from an agent", "value unchanged after the refused overwrite")
            err, t = await call(s, "kv_delete", table="agent", key=k)
            check(not err and json.loads(t)["deleted"], "DELETE")
            err, t = await call(s, "kv_read", table="agent", key=k)
            check(err and "does not exist" in t, f"READ after delete -> error: {t[:60]}")
            err, t = await call(s, "kv_create", table="agent", key=k, value="x" * 70000)
            check(err and "limit" in t, "value over 64 KB is refused")
        err, t = await call(s, "kv_read", table="usertable", key="user1")
        check(err and "not available to this agent" in t, f"a table that is not on the allow-list is refused -> {t[:75]}")
        err, t = await call(s, "kv_read", table="agent", key="../shards")
        check(err and "invalid key" in t, "a key with path characters is refused")
    print("\nALL CHECKS PASSED" if not failed else f"\n{len(failed)} CHECK(S) FAILED")
    sys.exit(1 if failed else 0)


asyncio.run(main())

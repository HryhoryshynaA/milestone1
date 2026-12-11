#!/usr/bin/env python3
"""MCP server: lets an AI agent use the key-value store through 4 tools (ADR-0013).

    kv_exists, kv_read   need scope "read"
    kv_create            needs scope "create"   (never overwrites)
    kv_delete            needs scope "delete"

The limits are enforced HERE, in code, not in a prompt. What the agent can do is decided by the person who starts this
process, with environment variables:
    KV_COORDINATOR_URL   default http://localhost:18000
    KV_SCOPES            default "read,create"            (add ",delete" to allow deleting)
    KV_ALLOWED_TABLES    default "agent"                  (comma separated; the agent cannot touch any other table)
A tool whose scope is not granted is not even registered, so the agent does not see it.
stdout belongs to the MCP protocol, so all logging goes to stderr (one JSON line per call, with a trace ID)."""
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from typing import Annotated
from urllib.parse import quote

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

COORD = os.environ.get("KV_COORDINATOR_URL", "http://localhost:18000").rstrip("/")
SCOPES = {s.strip() for s in os.environ.get("KV_SCOPES", "read,create").split(",") if s.strip()}
TABLES = {t.strip() for t in os.environ.get("KV_ALLOWED_TABLES", "agent").split(",") if t.strip()}
MAX_VALUE_BYTES = 64 * 1024
KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")

Table = Annotated[str, Field(description="Table name. Only the tables this server was configured with are accessible.")]
Key = Annotated[str, Field(description="Record key: 1-128 characters from A-Z a-z 0-9 _ . : -")]

mcp = FastMCP("kv-store", instructions=(
    "Access to a distributed key-value store. Values are UTF-8 text. "
    f"Tables you may use: {', '.join(sorted(TABLES))}. Granted abilities: {', '.join(sorted(SCOPES))}. "
    "kv_create never overwrites an existing key. Errors are returned as tool errors with an explanation."))


def audit(tool, trace, table, key, outcome, **extra):
    sys.stderr.write(json.dumps({"ts": round(time.time(), 3), "service": "mcp", "trace_id": trace, "tool": tool,
                                 "table": table, "key": key, "outcome": outcome, **extra}) + "\n")
    sys.stderr.flush()


def check(table, key):
    if table not in TABLES:
        raise ToolError(f"table '{table}' is not available to this agent. Allowed tables: {', '.join(sorted(TABLES))}")
    if not KEY_RE.match(key):
        raise ToolError("invalid key: use 1-128 characters from A-Z a-z 0-9 _ . : -")


def call(method, table, key, trace, body=None):
    """One request to the coordinator. Returns (status, headers dict with lower-case names, body bytes)."""
    url = f"{COORD}/tables/{quote(table, safe='')}/records/{quote(key, safe='')}"
    req = urllib.request.Request(url, data=body, method=method, headers={"X-Trace-Id": trace, "X-Writer": "mcp-agent"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    except urllib.error.HTTPError as e:           # 404, 409, 503 ... are answers, not failures of the transport
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        raise ToolError(f"the store is unreachable ({e}). Nothing was changed by this call.")


def unavailable(status):
    return ToolError(f"the store could not serve this request right now (HTTP {status}); a replica or shard leader may be down. Try again later.")


if "read" in SCOPES:
    @mcp.tool(annotations=ToolAnnotations(title="Check if a key exists", readOnlyHint=True, idempotentHint=True))
    def kv_exists(table: Table, key: Key) -> dict:
        """Check whether a record exists. Returns {"exists": true|false}. Does not return the value."""
        trace = uuid.uuid4().hex[:16]
        check(table, key)
        status, _, _ = call("HEAD", table, key, trace)
        audit("kv_exists", trace, table, key, status)
        if status in (200, 404):
            return {"exists": status == 200}
        raise unavailable(status)

    @mcp.tool(annotations=ToolAnnotations(title="Read a record", readOnlyHint=True, idempotentHint=True))
    def kv_read(table: Table, key: Key) -> dict:
        """Read a record. Returns {"value", "version", "timestamp"}. Fails with 'not found' if the key does not exist."""
        trace = uuid.uuid4().hex[:16]
        check(table, key)
        status, h, body = call("GET", table, key, trace)
        audit("kv_read", trace, table, key, status)
        if status == 404:
            raise ToolError(f"key '{key}' does not exist in table '{table}'")
        if status != 200:
            raise unavailable(status)
        try:
            value = body.decode("utf-8")
        except UnicodeDecodeError:
            raise ToolError("the stored value is binary, not UTF-8 text, so it cannot be returned")
        return {"value": value, "version": int(h.get("x-version", 0)), "timestamp": int(h.get("x-timestamp", 0))}

if "create" in SCOPES:
    @mcp.tool(annotations=ToolAnnotations(title="Create a record", readOnlyHint=False, destructiveHint=False, idempotentHint=False))
    def kv_create(table: Table, key: Key,
                  value: Annotated[str, Field(description="Text to store, at most 64 KB")]) -> dict:
        """Create a new record. Fails if the key already exists: this tool never overwrites existing data."""
        trace = uuid.uuid4().hex[:16]
        check(table, key)
        data = value.encode("utf-8")
        if len(data) > MAX_VALUE_BYTES:
            raise ToolError(f"value is {len(data)} bytes; the limit is {MAX_VALUE_BYTES}")
        status, h, _ = call("POST", table, key, trace, data)
        audit("kv_create", trace, table, key, status, bytes=len(data))
        if status == 200:
            return {"created": True, "table": table, "key": key, "timestamp": int(h.get("x-timestamp", 0))}
        if status == 409:
            raise ToolError(f"key '{key}' already exists in table '{table}'. It was not changed; this agent cannot overwrite records.")
        if status in (502, 503):
            raise ToolError(f"the write was not confirmed (HTTP {status}). It may or may not have been stored: call kv_exists before retrying.")
        raise unavailable(status)

if "delete" in SCOPES:
    @mcp.tool(annotations=ToolAnnotations(title="Delete a record", readOnlyHint=False, destructiveHint=True, idempotentHint=False))
    def kv_delete(table: Table, key: Key) -> dict:
        """Delete a record permanently. Fails if the key does not exist."""
        trace = uuid.uuid4().hex[:16]
        check(table, key)
        status, _, _ = call("DELETE", table, key, trace)
        audit("kv_delete", trace, table, key, status)
        if status == 200:
            return {"deleted": True, "table": table, "key": key}
        if status == 404:
            raise ToolError(f"key '{key}' does not exist in table '{table}', nothing to delete")
        if status in (502, 503):
            raise ToolError(f"the delete was not confirmed (HTTP {status}). Call kv_exists to see whether the key is still there.")
        raise unavailable(status)

if __name__ == "__main__":
    audit("startup", "-", "-", "-", "ok", scopes=sorted(SCOPES), tables=sorted(TABLES), coordinator=COORD)
    mcp.run()   # stdio transport

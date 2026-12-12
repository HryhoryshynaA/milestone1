import base64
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
MAX_VALUE_BYTES = 64 * 1024
KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
TOOL_SCOPES = {"kv_exists": "read", "kv_read": "read", "kv_create": "create", "kv_delete": "delete"}


def load_claims(token):
    if not token:
        sys.stderr.write("KV_TOKEN is not set: mint one with scripts/mint_token.py\n")
        sys.exit(2)
    try:
        body = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        return str(claims["sub"]), set(claims["scopes"]), set(claims["tables"]), int(claims["exp"])
    except (IndexError, ValueError, KeyError, TypeError):
        sys.stderr.write("KV_TOKEN is not a valid token\n")
        sys.exit(2)


TOKEN = os.environ.get("KV_TOKEN", "").strip()
SUBJECT, SCOPES, TABLES, EXPIRES = load_claims(TOKEN)
if "admin" in SCOPES:
    SCOPES = SCOPES | set(TOOL_SCOPES.values())
if EXPIRES <= time.time():
    sys.stderr.write("KV_TOKEN has expired: mint a new one\n")
    sys.exit(2)


def table_label():
    return "all" if "*" in TABLES else ", ".join(sorted(TABLES))


Table = Annotated[str, Field(description="Table name. Only the tables granted to the token are accessible.")]
Key = Annotated[str, Field(description="Record key: 1-128 characters from A-Z a-z 0-9 _ . : -")]

mcp = FastMCP("kv-store", instructions=(
    "Access to a distributed key-value store. Values are UTF-8 text. "
    f"Tables you may use: {table_label()}. Granted abilities: {', '.join(sorted(SCOPES))}. "
    "kv_create never overwrites an existing key. Errors are returned as tool errors with an explanation."))


def audit(tool, trace, table, key, outcome, **extra):
    sys.stderr.write(json.dumps({"ts": round(time.time(), 3), "service": "mcp", "trace_id": trace, "sub": SUBJECT,
                                 "tool": tool, "table": table, "key": key, "outcome": outcome, **extra}) + "\n")
    sys.stderr.flush()


def check(table, key):
    if "*" not in TABLES and table not in TABLES:
        raise ToolError(f"table '{table}' is not allowed for this token. Allowed tables: {table_label()}")
    if not KEY_RE.match(key):
        raise ToolError("invalid key: use 1-128 characters from A-Z a-z 0-9 _ . : -")


def call(method, table, key, trace, body=None):
    url = f"{COORD}/tables/{quote(table, safe='')}/records/{quote(key, safe='')}"
    req = urllib.request.Request(url, data=body, method=method,
                                 headers={"X-Trace-Id": trace, "Authorization": f"Bearer {TOKEN}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        raise ToolError(f"the store is unreachable ({e}). Nothing was changed by this call.")


def refused(status):
    if status == 401:
        return ToolError("the store rejected the token (expired or invalid). Ask the operator for a new token.")
    if status == 403:
        return ToolError("the store refused this action: the token does not grant it for this table.")
    return ToolError(f"the store could not serve this request right now (HTTP {status}); a replica or shard leader may be down. Try again later.")


if "read" in SCOPES:
    @mcp.tool(annotations=ToolAnnotations(title="Check if a key exists", readOnlyHint=True, idempotentHint=True))
    def kv_exists(table: Table, key: Key) -> dict:
        trace = uuid.uuid4().hex[:16]
        check(table, key)
        status, _, _ = call("HEAD", table, key, trace)
        audit("kv_exists", trace, table, key, status)
        if status in (200, 404):
            return {"exists": status == 200}
        raise refused(status)

    @mcp.tool(annotations=ToolAnnotations(title="Read a record", readOnlyHint=True, idempotentHint=True))
    def kv_read(table: Table, key: Key) -> dict:
        trace = uuid.uuid4().hex[:16]
        check(table, key)
        status, h, body = call("GET", table, key, trace)
        audit("kv_read", trace, table, key, status)
        if status == 404:
            raise ToolError(f"key '{key}' does not exist in table '{table}'")
        if status != 200:
            raise refused(status)
        try:
            value = body.decode("utf-8")
        except UnicodeDecodeError:
            raise ToolError("the stored value is binary, not UTF-8 text, so it cannot be returned")
        return {"value": value, "version": int(h.get("x-version", 0)), "timestamp": int(h.get("x-timestamp", 0))}

if "create" in SCOPES:
    @mcp.tool(annotations=ToolAnnotations(title="Create a record", readOnlyHint=False, destructiveHint=False, idempotentHint=False))
    def kv_create(table: Table, key: Key,
                  value: Annotated[str, Field(description="Text to store, at most 64 KB")]) -> dict:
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
        raise refused(status)

if "delete" in SCOPES:
    @mcp.tool(annotations=ToolAnnotations(title="Delete a record", readOnlyHint=False, destructiveHint=True, idempotentHint=False))
    def kv_delete(table: Table, key: Key) -> dict:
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
        raise refused(status)

if __name__ == "__main__":
    audit("startup", "-", "-", "-", "ok", scopes=sorted(SCOPES), tables=sorted(TABLES), coordinator=COORD)
    mcp.run()

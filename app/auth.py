import base64
import hashlib
import hmac
import json
import time
import uuid

SCOPES = ("read", "create", "update", "delete", "cluster", "admin")

PROFILES = {
    "mcp-readonly": ["read"],
    "mcp-agent": ["read", "create"],
    "mcp-agent-delete": ["read", "create", "delete"],
    "ops-observer": ["read", "cluster"],
    "benchmark": ["read", "create", "update", "delete", "cluster"],
    "admin": ["admin"],
}


class AuthError(Exception):
    pass


def _b64e(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _b64d(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(secret, signing_input):
    return _b64e(hmac.new(secret.encode(), signing_input.encode(), hashlib.sha256).digest())


def issue(secret, sub, scopes, tables=("*",), ttl=28800, now=None, rps=None, burst=None):
    unknown = set(scopes) - set(SCOPES)
    if unknown:
        raise ValueError(f"unknown scopes: {sorted(unknown)}")
    if not scopes:
        raise ValueError("at least one scope is required")
    issued = int(time.time() if now is None else now)
    claims = {
        "sub": sub,
        "scopes": sorted(set(scopes)),
        "tables": sorted(set(tables)),
        "iat": issued,
        "exp": issued + int(ttl),
        "jti": uuid.uuid4().hex[:12],
    }
    if rps is not None:
        if float(rps) <= 0 or (burst is not None and int(burst) < 1):
            raise ValueError("rps must be positive and burst at least 1")
        claims["rps"] = float(rps)
        claims["burst"] = int(burst) if burst is not None else max(1, int(float(rps)))
    head = _b64e(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64e(json.dumps(claims, separators=(",", ":")).encode())
    return f"{head}.{body}.{_sign(secret, head + '.' + body)}"


def decode(token):
    try:
        head, body, _ = token.split(".")
        return json.loads(_b64d(head)), json.loads(_b64d(body))
    except (ValueError, TypeError):
        raise AuthError("malformed token")


def verify(secret, token, now=None):
    header, claims = decode(token)
    head, body, sig = token.split(".")
    if header.get("alg") != "HS256":
        raise AuthError("unsupported algorithm")
    if not hmac.compare_digest(sig, _sign(secret, head + "." + body)):
        raise AuthError("bad signature")
    if not isinstance(claims.get("scopes"), list) or not isinstance(claims.get("tables"), list):
        raise AuthError("malformed claims")
    if int(claims.get("exp", 0)) <= int(time.time() if now is None else now):
        raise AuthError("token expired")
    return claims


def required(method, path):
    path = path.split("?")[0]
    parts = path.strip("/").split("/")
    if parts == ["tables"]:
        return ("read", None) if method == "GET" else ("admin", None)
    if parts[0] == "tables" and len(parts) == 2:
        return "read", parts[1]
    if parts[0] == "tables" and len(parts) >= 4 and parts[2] == "records":
        scope = {"GET": "read", "HEAD": "read", "POST": "create", "PUT": "update", "DELETE": "delete"}.get(method)
        return (scope or "admin"), parts[1]
    if parts == ["shards"] or parts == ["migration"]:
        return "cluster", None
    if parts[0] == "shards" and len(parts) == 3 and parts[2] == "replicas":
        return None, None
    if parts[0] == "shards" or parts == ["rebalance"]:
        return "admin", None
    return None, None


def allows(claims, scope, table=None):
    scopes = claims["scopes"]
    if scope not in scopes and "admin" not in scopes:
        return False
    return table is None or "*" in claims["tables"] or table in claims["tables"]

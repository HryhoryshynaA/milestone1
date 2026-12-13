# ADR-0014: Scoped access tokens for the coordinator and the MCP server
- Status: accepted (M5). Replaces the "coordinator has no authentication" limit of ADR-0013.

## Context
In M4 the MCP scopes were an environment variable of the MCP process (`KV_SCOPES`). The coordinator trusted every caller, so anyone who could reach port 8000 could write, delete and remove shards. The instances have no IAM role (the lab forbids it), so AWS IAM cannot issue or check credentials for us.

## Decision
- The coordinator verifies a bearer token on every data and admin request. Tokens are signed with HMAC-SHA256 and have the JWT shape `header.claims.signature`, implemented with the standard library only (`app/auth.py`).
- Claims: `sub` (who), `scopes`, `tables` (`*` or a list), `iat`, `exp`, `jti`.
- Scopes: `read`, `create`, `update`, `delete`, `cluster` (read `/shards`, `/migration`), `admin` (tables, remove shard, rebalance; implies every other scope).
- A token is minted for a concrete access with `scripts/mint_token.py --profile <name> --tables <t1,t2> --ttl <seconds>` (or `scripts/deploy.sh token ...`). Profiles: `mcp-readonly`, `mcp-agent` (read, create), `mcp-agent-delete`, `ops-observer`, `benchmark`, `admin`.
- Answers: **401** for a missing, malformed, badly signed or expired token. **403** for a valid token whose scope or table does not allow the request.
- The MCP server reads `KV_TOKEN`, decodes the claims (no secret needed) and registers only the tools its scopes allow. It sends the token to the coordinator, so the coordinator checks it again. The MCP client config no longer chooses the scopes; the token does.
- The write stamp's `writer` is the token's `sub`. `X-Timestamp` and `X-Writer` from the client are honoured only for `admin` tokens, so an agent cannot forge a newer timestamp and win a conflict.
- Auth is on when `AUTH_SECRET` is set. The CloudFormation parameter `AuthSecret` is `NoEcho`; `scripts/deploy.sh` generates it once into `~/.kv/auth-secret` (outside the repo) or takes it from `AUTH_SECRET` (a GitHub secret in CI).
- Input limits on the record path: a key is 1 to `MAX_KEY_LENGTH` (256) characters without control characters, otherwise **400**. A request body larger than `MAX_BODY_BYTES` (1 MiB), declared by `Content-Length` or accumulated in chunks, is answered **413** before it is read and the connection is closed. The body limit is checked before the token, so an anonymous caller cannot make the coordinator buffer a large body. The key check runs after authorization and before any shard is contacted. Table names must match `[A-Za-z0-9_-]{1,64}`, and the key is URL-quoted before it becomes a file path.
- Open without a token: `/health`, `/version`, `/metrics`, `/replicas`, `/shards/{id}/replicas`. Replicas register themselves and are protected by the security group (internal SG only), not by tokens.

## Consequences
- (+) Different access gets a different token; losing a read-only token cannot delete data. Each log line carries `sub`.
- (+) No database, no external service, works with no IAM role.
- (-) One shared signing secret. Anyone who has it can mint any token. It is also visible in the coordinator's EC2 user data, because instances cannot read Secrets Manager without a role.
- (-) No revocation before `exp`. Use short lifetimes (default 8 hours) and rotate the secret to revoke everything.
- (-) `/metrics` is open to the internal network and to `ALLOWED_CIDR`.

## Evidence
`tests/test_auth.py` (token round trip, tampering, `alg: none`, expiry, scope and table checks, real HTTP server for 401/403/200) and the first checks of `scripts/autoscale_demo.py`.

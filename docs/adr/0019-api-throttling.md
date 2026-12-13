# ADR-0019: API throttling with a per-client token bucket
- Status: accepted (bonus ADV-1). Extends ADR-0014. Off unless a quota is set.

## Context
Any client with a valid token can send as many requests as the cluster accepts. One noisy client slows every other client down and, through the p99 (ADR-0015), makes the autoscaler add shards. Authorization (ADR-0014) says who may do what, but not how much.

## Decision
- **Algorithm: token bucket** (`app/ratelimit.py`). A bucket holds up to `burst` tokens and is refilled at `rps` tokens per second. Each request takes one token. With no token left the request is refused. The long-run rate is `rps`; a client that was quiet may send up to `burst` requests at once. State per client is two numbers (tokens and the time of the last refill), computed lazily on each request, so there is no timer thread.
- **Per client.** The bucket key is the token's `sub`; when auth is off it is the client IP. A noisy client empties its own bucket only.
- **Quota in the token.** `scripts/mint_token.py --rps 50 --burst 100` adds the claims `rps` and `burst`. They are signed like every other claim, so a client cannot raise its own quota (tested). Without a quota in the token, the default from the environment is used: `RATE_LIMIT_RPS` (default **0 = no limit**) and `RATE_LIMIT_BURST` (default 0 = one second of `rps`). A quota in the token overrides the default, in both directions.
- **Where.** In the coordinator, for record requests (`/tables/{table}/records/{key}`, all methods, one token per request), after authorization and before the cache and the shards. A request with no or a bad token gets 401 and does not use anyone's tokens. `/health`, `/version`, `/metrics`, `/shards`, `/migration` and the internal replica calls are never limited, so monitoring and the autoscaler keep working when a client is throttled.
- **Answer.** `429` with `Retry-After` (whole seconds until a token is available, at least 1). Requests that are admitted and refused carry `X-RateLimit-Limit` (the bucket size), `X-RateLimit-Remaining` (whole tokens left) and `X-RateLimit-Reset` (seconds until the bucket is full again).
- **Metrics.** `kv_ratelimit_allowed_total{client}` and `kv_ratelimit_rejected_total{client}`.
- **Client side.** `benchmark/quota_client.py` shows a client that stays within its quota. Each instance runs its own token bucket at `quota / instances`, so N copies of the client together send at most the quota, and it stops for `Retry-After` if it is refused anyway.
- CloudFormation parameters `RateLimitRps` and `RateLimitBurst` pass the defaults to the coordinator container.

## Algorithms considered
| Algorithm | How it works | Why not |
|---|---|---|
| **Token bucket** (chosen) | tokens refill at a fixed rate up to a cap, a request takes one | allows short bursts, O(1) memory, gives `Retry-After` and `Remaining` directly |
| Leaky bucket | requests enter a queue that is drained at a constant rate, a full queue drops | smooths traffic, but queued requests add latency and hold a server thread; the quota is a limit, not a shaper |
| Fixed window | a counter per time window (for example 100 per second), reset at the boundary | up to twice the limit can pass around a window boundary |
| Sliding window | counts requests in the last N seconds (a log of timestamps, or a weighted count of two windows) | exact, but a log costs memory per request; the weighted version is only approximate |

## Consequences
- (+) A noisy client is limited without affecting the others; the quota is chosen when the token is minted, with no extra service.
- (+) A well-behaved client sees no change; with no quota anywhere there is no header and no extra work.
- (-) **Bursts are allowed.** A client may send `burst` requests at once, which can still hurt a shard for a moment. A smaller burst is stricter.
- (-) **State is in the memory of one coordinator.** After a restart every client has a full bucket again, and with two coordinators each would enforce its own quota, so the total would be doubled. A shared store would be needed (not implemented).
- (-) Behind a NAT or a proxy, with auth off, all clients share one IP and one bucket.
- (-) A refused request still costs a connection, a read of the request and a response, so throttling reduces load but is not free.
- (-) **It changes what the autoscaler measures.** The p99 (ADR-0015) is taken over all record requests, and a 429 is a very fast answer. A flood of refused requests lowers the p50 and dilutes the p99 and the request count, so the load of a throttled client is hidden.
- (-) The static split on the client side wastes quota when one instance is idle, and needs the number of instances to be known.

## Evidence
`tests/test_ratelimit.py` (bucket arithmetic, refill, `Retry-After`, per-client buckets, thread safety, quota in the token, forged quota, default quota, headers, unlimited routes) and `scripts/throttle_check.py` and `benchmark/quota_client.py` (`docs/m5/throttling.md`).

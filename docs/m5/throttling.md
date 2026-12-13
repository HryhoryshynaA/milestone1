# API throttling


## Resultі
Raw data: `throttle-bench.csv`, `throttle-check.txt`.

| Client | Instances | Threads | Sent/s | Served/s | Refused (429) |
|---|---|---|---|---|---|
| polite | 1 | 4 | 207 | 207 | 0 |
| polite | 4 | 16 | 207 | 207 | 0 |
| polite | 8 | 32 | 206 | 206 | 0 |
| naive | 4 | 16 | 9,964 | 213 | 292,692 (97.9%) |

What it shows:
- The quota is 200 requests per second, and the served rate is about 206 to 213 in every row. The extra 6 to 13 is the initial burst: the bucket starts full (200 tokens), spread over 30 s it adds about 7 requests per second. In a longer run the rate converges to 200.
- **The server enforces the quota regardless of the client**: the naive client tries 9,964 requests per second and is served 213.
- **A polite client stays inside the quota with 1, 4 or 8 instances** (the same 206 to 207 served and no refusals), because each instance takes `quota / instances`.
- The automatic check (`throttle_check.txt`): 10 of 10 checks pass, including that the noisy client does not affect the quiet one, that a token without a quota is never limited, that `/health` and `/metrics` are not limited, and that a token with an edited quota is refused with 401.

## What to look at
- `429` and `Retry-After` for the noisy client, `200` for the others at the same time.
- `X-RateLimit-Remaining` going down by one per request, and back up when the client waits.
- `kv_ratelimit_rejected_total` per `client` in `/metrics`.
- In the cluster log, the `status: 429` request lines with the client's `sub`.

## Limits
- The buckets live in the memory of one coordinator: after a restart every client starts with a full bucket, and two coordinators would each give the full quota.
- The first `burst` requests of a client pass at once.
- Refused requests are fast, so they make the coordinator's p50 and p99 look better than the real load (this matters for the autoscaler).

# ADR-0004: API protocol and format - plain HTTP/1.1 REST, values as raw bytes
- Status: accepted (M2)
- Spec: `docs/api/openapi.yaml`

## Context
The coordinator needs an API to register tables and do EXISTS / CREATE / READ / UPDATE / DELETE. The benchmark
tool (YCSB) must be able to call it without me writing a client. The private subnets have no internet (NAT is off,
ADR from M1), so the nodes cannot `pip install` anything.

## Options considered
| Option | For | Against |
|---|---|---|
| **REST over HTTP/1.1** ✔ | Works with `curl`; YCSB has a ready `rest` binding; the verbs map 1:1 to the operations (HEAD, POST, GET, PUT, DELETE); Python standard library can serve it | Text headers cost some bytes per request |
| gRPC | Fast, typed, streaming | Needs `grpcio` + protoc (no internet on shards); no YCSB binding, I would write one |
| GraphQL | Flexible queries | A key-value store has no queries to be flexible about; extra layer to defend |
| Custom TCP protocol | Fastest | Everything from scratch; nothing to benchmark with |

## Decision
- REST. `/tables/{table}/records/{pk}`: HEAD = EXISTS, POST = CREATE (409 if present), GET = READ, PUT = UPDATE (upsert), DELETE.
- The value is the raw request body (opaque bytes), not JSON. The store does not care what is inside.
- Every success returns **200**. I believe YCSB's REST binding only treats 200 as success, and I could not check that from
  my sandbox terminal. Errors are 404 (absent), 409 (create on existing key), 502 (shard unreachable), 503 (no shards).
- Shards use the same style on `/data/{key}` plus `/keys` and `/count`. They are internal; the security group keeps them private.
- Server: Python standard library only (`http.server`, threaded, keep-alive, TCP_NODELAY).

## Consequences
- (+) No dependencies, nothing to install on the private shards. Code ships as a 10 KB tarball.
- (+) `curl` is enough to debug and demo.
- (-) `http.server` is not the fastest server. Fine for a baseline; M3 and M5 compare against the same server, so the comparison stays fair.
- (-) No schema: the table definition is only a name and a description.

## Evidence
`scripts/smoke.sh` checks every operation and status code on a live coordinator (10 checks, all PASS locally).
While testing locally, heartbeats timed out until I switched on TCP_NODELAY: with keep-alive and separate header/body
writes, each request waited about 40 ms for a delayed ACK. Fixed in `common.py` and in the coordinator's shard connections.

## Revisit when
The benchmark shows the HTTP layer, not the sharding, is the bottleneck, or the shards get internet access (then gRPC becomes possible).

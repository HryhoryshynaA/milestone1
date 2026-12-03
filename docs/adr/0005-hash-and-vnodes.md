# ADR-0005: Hash function and number of virtual nodes - MD5 (first 64 bits), 128 vnodes per shard
- Status: accepted (M2)

## Context
Keys must spread evenly over shards, and adding or removing a shard must move as few keys as possible.
Plain `hash(key) % N` moves almost every key when N changes. A consistent hash ring moves only about 1/N of them.
With only a few points per shard the ring is lumpy, so each shard gets many "virtual nodes".

## Hash function options
| Option | Verdict |
|---|---|
| Python `hash()` | no: changes between processes (hash randomisation), the coordinator would disagree with itself after a restart |
| CRC32 | fine, but only 32 bits and weaker spread |
| **MD5, first 8 bytes** ✔ | in the standard library, same result everywhere, very even. Security does not matter here, only spread |
| SHA-256 | same result, slower, no benefit for this use |
| xxHash / murmur | faster, but needs a package (no internet on shards) |

## Virtual nodes: measured, not guessed
`python3 tests/measure_ring.py`: 3 shards, 20000 keys, average over 20 different sets of shard names (ideal share per shard = 33.3%).

| vnodes per shard | biggest share (average) | biggest share (worst layout) |
|---:|---:|---:|
| 1 | 58.9% | 96.4% |
| 8 | 44.1% | 69.5% |
| 32 | 38.5% | 43.7% |
| **128** | **35.6%** | **38.4%** |
| 512 | 34.7% | 36.5% |

Going from 128 to 512 gains about 1 point of balance but makes the ring 4 times bigger (more memory, slower rebuild on each change).

## Decision
MD5 (first 64 bits) and **128 vnodes per shard**, configurable with the `VNODES` environment variable.
A vnode position is `md5("<shard-id>#<i>")`. A key is owned by the first ring point clockwise from `md5("<table>/<pk>")`.

## Consequences
- (+) Adding a shard moves only keys that now belong to the new shard, about 1/N of the data. Test `test_adding_a_shard_moves_only_keys_to_the_new_shard`.
  Locally: 3000 keys on 2 shards, then a third joined, 1107 keys moved (37%), none lost.
- (+) Removing a shard sends its keys back to the others and everything else stays put.
- (-) With 2 shards, one shard can still hold about 36 to 38% / 62 to 64%. It is balanced on average, not perfect.
- (-) Changing `VNODES` after data exists changes ownership of keys. It is a deploy-time setting, not a runtime one.

## Revisit when
M3 adds replication (the ring then needs "next N distinct shards"), or the benchmark shows a hot shard.

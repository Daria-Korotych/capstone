# M3 architecture

Coordinator and 2 shards, each shard a replica set of 3 (7 × t3.micro). `r1`, `r2` in `us-east-1a`, `r3` in `us-east-1b`. Decisions: [ADR-0010](../adr/0010-quorum-n-w-r.md), [ADR-0011](../adr/0011-replica-sync.md), [ADR-0012](../adr/0012-log-structure-and-ordering.md), [ADR-0013](../adr/0013-replica-topology-and-membership.md).

```mermaid
flowchart TB
    Op((Operator / YCSB))
    subgraph VPC["VPC 10.20.0.0/16"]
        subgraph AZA["us-east-1a · kv-dev-public-1"]
            C["coordinator :8080<br/>ring, registry, W/R"]:::coord
            S1L["shard-1-r1 (leader)"]:::leader
            S1B["shard-1-r2"]:::shard
            S2L["shard-2-r1 (leader)"]:::leader
            S2B["shard-2-r2"]:::shard
        end
        subgraph AZB["us-east-1b · kv-dev-public-2"]
            S1C["shard-1-r3"]:::shard
            S2C["shard-2-r3"]:::shard
        end
    end
    Op -->|":8080"| C
    C -->|"write, W"| S1L
    C -->|"write, W"| S2L
    C -.->|"read, R of 3"| S1B
    C -.->|"read, R of 3"| S1C
    S1L -->|"replicate :8081"| S1B
    S1L -->|"replicate :8081"| S1C
    S2L -->|"replicate :8081"| S2B
    S2L -->|"replicate :8081"| S2C
    S1L -.->|"heartbeat + follower_acks"| C

    classDef coord fill:#c8f7c5,stroke:#2e7d32,color:#000
    classDef leader fill:#f7e3c5,stroke:#e65100,color:#000
    classDef shard fill:#c5d8f7,stroke:#1565c0,color:#000
```

## Who can talk to whom

| To | Port | Allowed from |
|---|---|---|
| coordinator | 8080 | `OperatorCidr`, `CiCidr`, shard SG (heartbeat) |
| replicas | 8081 | coordinator SG, shard SG (replication, catch-up) |

## Start and leader recovery

```mermaid
sequenceDiagram
    participant L as leader r1
    participant F as follower r2
    participant C as coordinator
    L->>L: replay /data/log.jsonl, last_offset
    L->>C: heartbeat (role, incarnation, last_offset)
    C-->>L: replica set (followers, urls)
    F->>C: heartbeat
    C-->>F: replica set (leader url)
    L->>F: ask last_offset
    F-->>L: last_offset
    Note over L: a follower is ahead? GET /internal/log?after= from the one with max offset
    Note over L: until done: writes get 503 leader_recovering
    L->>L: accept writes
```

## Heartbeat with follower_acks

```mermaid
sequenceDiagram
    participant L as leader
    participant F as follower
    participant C as coordinator
    loop every 2 s
        L->>C: heartbeat (last_offset, last_ts, follower_acks{id: offset, ts})
        F->>C: heartbeat (last_offset, last_ts)
        C-->>L: replica set
    end
    Note over C: dead if now - last_seen > 6 s
    Note over C: lag = leader.last_offset - max(ack, own last_offset), one leader snapshot
```

## Write with W=2

```mermaid
sequenceDiagram
    participant K as client
    participant C as coordinator
    participant L as leader
    participant F1 as follower r2
    participant F2 as follower r3
    K->>C: PUT item
    C->>L: PUT /internal/items?w=2
    L->>L: next offset, apply, append + flush
    par
        L->>F1: POST /internal/replicate
    and
        L->>F2: POST /internal/replicate
    end
    F1-->>L: 200
    L-->>C: 201 + ETag (version = offset), after W-1 acks
    C-->>K: 201
    F2-->>L: 200 (async, after the reply)
```

## Read with R=2, lag filter, read repair

```mermaid
sequenceDiagram
    participant K as client
    participant C as coordinator
    participant A as replica A
    participant B as replica B
    K->>C: GET item
    Note over C: alive and lag <= 100, round-robin pick R=2<br/>fewer than R? top up with lagging, least lagging first
    par
        C->>A: GET /internal/items
    and
        C->>B: GET /internal/items
    end
    A-->>C: v7
    B-->>C: v5
    C-->>K: v7 (tombstone with max version = 404)
    C--)B: POST /internal/repair (v7), in background
```

## Follower restart and catch-up

```mermaid
sequenceDiagram
    participant F as follower
    participant L as leader
    participant C as coordinator
    F->>F: replay log, last_offset = 5, new incarnation
    F->>C: heartbeat
    C-->>F: replica set
    F->>L: GET /internal/log?after=5
    L-->>F: entries 6..105
    L->>F: POST /internal/replicate (offset 108)
    F-->>L: 409 {last_offset: 105}
    L->>F: entries 106..108
    Note over C: acks of this replica are not trusted until its own<br/>last_offset reaches the leader's ack
```

## Facts

- Ring over `shard_id`; key positions are the same as in M2. Leader fixed by config, no election (M4).
- `offset` is gapless per shard, issued by the leader; `version = offset`. A store applies a record only if its version is newer.
- Delete is a tombstone, so read repair cannot resurrect a key.
- W and R live in the coordinator env (compose: `KV_W=.. KV_R=.. docker compose up -d --no-deps --force-recreate coordinator`; AWS: `scripts/m3/set-quorum.sh <Owner> <W> <R>`). `R + W <= N` adds `X-Kv-Quorum: weak`.
- Lag comes from the leader's `follower_acks`; fallback is the max offset of alive replicas when the leader is dead or sends no acks.
- Internal HTTP uses one keep-alive pool per process (`KV_HTTP_POOL_SIZE=128`); instances raise `nf_conntrack_max` to 131072 ([ADR-0008](../adr/0008-compute-and-exposure.md)).

## Errors

| Case | Response |
|---|---|
| fewer than W-1 follower acks in 1 s | `503 write_quorum_not_reached` (outcome unknown, PUT is idempotent) |
| leader dead or silent | `503 leader_unavailable`, reads still work |
| leader replaying after a host crash | `503 leader_recovering` |
| fewer than R replicas answered | `503 read_quorum_not_reached` |
| empty ring in sharded mode | `503` |
| follower gap on replicate | `409 {last_offset}`, leader resends the range |
| duplicate on replicate | `200`, no change |

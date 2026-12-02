# AI architecture critique (M2)

Source: a separate AI session with read-only access to the repository, 2026-12-02. Input: `docs/adr/0005`–`0009`, `infra/app.yaml`, `src/kv/coordinator/`, `src/kv/ring.py`, `docs/m2/architecture.md`, `docs/m2/benchmark.md`, `.github/workflows/deploy.yml`. The transcript below is verbatim.


## Моя позиція

- **Point 1 (membership has no liveness or incarnation) — accepted.** Verified in `src/kv/shard/register.py` and `src/kv/coordinator/registry.py`.
  - Our "heartbeat" is re-registration, not failure detection: the shard POSTs `{id, url}` every 15 s, the registry returns `unchanged` when the url matches, nothing stores last-seen, nothing expires.
  - Plan (M3, replication): per-process incarnation id in the heartbeat; coordinator tracks `last_seen` and incarnation; shard marked down after 2–3 missed heartbeats (503 for its keys).

- **Point 4 (catalog is local to one coordinator) — accepted, for M5.** Verified in `src/kv/coordinator/catalog.py` and `infra/app.yaml`.
  - Table definitions live only in `/data/catalog.json` on the coordinator's Docker volume `kvdata`; shards know nothing about tables.
  - With N coordinators (M5) each has its own catalog: a table created via A returns 404 on B.
  - The ring is fine
  - The file survives only container restarts; a deploy replaces the instance and its volume.
  - Fix in M5: move the catalog to a system table `_catalog` on the ring. Needs M3 replication first, otherwise
  a shard crash loses all table definitions.
  - ADR before M5.

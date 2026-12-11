# Proposal: M3 — Adding durability with replication

## Why

- Зараз шард — 1 EC2, дані в памʼяті. Шард впав — його ключі зникли.
- M3: кожен шард = 3 репліки. Одна впала — дані живі, читання тривають.
- Навички: ★DS-3, ★DS-4, DS-6, DS-7, ★PRO-1, PRO-2.

## What Changes

1. Replica set з 3 реплік на кожен із 2 шардів.
2. Лідер приймає записи, пише їх у append-only лог, розсилає фоловерам.
3. Фоловери застосовують лог, памʼятають offset, після рестарту доганяють лише пропущене.
4. Читання розподілені між усіма живими репліками шарда.
5. Кворум: N=3, W=2, R=2 за замовчуванням, перемикаються.
6. Версія на ключ + read repair.
7. Детекція мертвих і відсталих реплік, replication lag у записах і секундах (закриває пункт 1 AI-критики M2).
8. YCSB проти baseline M2.
9. ADR-0010…0013 + демо відмови репліки.

## Non-goals

- Автоматична заміна лідера (failover): M4. Лідер впав = записи шарда 503, читання з фоловерів працюють.
- Leaderless, sloppy quorum, hinted handoff.
- Merkle tree / anti-entropy (опційний пункт 5).
- Conflict resolution, vector clocks, LWW між лідерами: M4.
- Збереження даних при деплої: деплой замінює EC2 (ADR-0009), диски зникають. Durability M3 = переживає відмову вузла, не деплой.
- Compaction і snapshot логу: M5, якщо знадобиться.
- Нові шарди, ребалансинг: M5.
- Зміни `kv-network`.

Анти-цілі (провал, навіть якщо «працює»):

- Код до спеки й ADR.
- Стара версія перезаписує нову (replay, catch-up, read repair).
- Видалений ключ «воскресає» через read repair.
- Бенчмарк без зафіксованих умов або з умовами, відмінними від M2.
- Механізм, який автор не пояснить без нотаток.

## Capabilities

### New Capabilities

- `replication`: replica set, лог, шлях запису і читання, read repair, кворум, liveness і lag.

### Modified Capabilities

- `sharding`: registry тримає репліки шарда, не один URL; heartbeat 2 с.
- `delivery`: 7 інстансів, репліки в двох AZ, нові правила SG.
- `benchmark`: умови M2 + W/R у `conditions.txt`, порівняння W.

## Impact

- Код: `src/kv/` (лог, store з версіями, лідер, фоловер, registry, читання R, repair); `api/openapi.yaml`.
- Інфра: `infra/app.yaml` 3 → 7 × t3.micro; ≈ $0.11/год, сесія ≈ $0.33.
- Docs: `docs/adr/0010…0013`, `docs/m3/*`.
- Звʼязок: ADR-0006 (кільце над `shard_id`), ADR-0007 (ключ кільця), ADR-0008 (public підмережі), ADR-0009 (деплой заміняє EC2).

# Spec Delta: ring-membership

## Purpose

Склад кільця задається явно, а не heartbeat'ом; стан переживає рестарт координатора.

## ADDED Requirements

### Requirement: Ring membership is explicit
Кільце SHALL NOT змінюватися від heartbeat: `heartbeat` не викликає `ring.add`, реєстр реплік (живість, лідер, lag) працює як у M4. Стан кільця в координаторі SHALL бути `shards` (цільовий набір), `previous` (попередній набір лише поки йде міграція, інакше `null`) і `migration` (`idle` / `running` / `failed`, з лічильниками). 

#### Scenario: Heartbeat does not add a shard
- **GIVEN** кільце `[shard-1]`
- **WHEN** репліки `shard-2` шлють heartbeat
- **THEN** `GET /ring` повертає `shards = [shard-1]`, а `GET /shards` містить `shard-2`

#### Scenario: Initial ring from env
- **GIVEN** `KV_RING_SHARDS` не задано і `ring.json` немає
- **WHEN** координатор стартує
- **THEN** `shards = [shard-1]`

### Requirement: Ring state survives restart
Стан кільця SHALL зберігатися в `/data/ring.json`; після рестарту з `previous != null` міграція SHALL починатися заново.

#### Scenario: Restart during migration
- **GIVEN** `ring.json` з `previous != null`
- **WHEN** координатор перезапущено
- **THEN** міграція стартує заново і завершується без втрати ключів

### Requirement: Ring API
`GET /ring` (scope `admin`) SHALL повертати `{shards, previous, migration: {state, copied, skipped, total, started_at, finished_at, error}}`. `PUT /ring {shards: [...]}` (scope `admin`) SHALL повертати `202`; `409`, якщо міграція вже йде; `400`, якщо набір порожній або в новому наборі є шард без живого лідера і 3 живих реплік.

#### Scenario: Concurrent change rejected
- **GIVEN** міграція `running`
- **WHEN** надіслано `PUT /ring`
- **THEN** відповідь 409

#### Scenario: Shard that is not ready
- **GIVEN** `shard-2` без живого лідера
- **WHEN** надіслано `PUT /ring {shards: [shard-1, shard-2]}`
- **THEN** відповідь 400, кільце не змінилося

### Requirement: Ring metrics
Координатор SHALL віддавати `kv_ring_shards` (gauge, кількість у `shards`), `kv_migration_active` (0/1) і `kv_migration_keys_total{result=copied|skipped}`.

#### Scenario: Metrics follow the ring
- **GIVEN** кільце з двома шардами
- **WHEN** прочитано `/metrics`
- **THEN** `kv_ring_shards` дорівнює 2

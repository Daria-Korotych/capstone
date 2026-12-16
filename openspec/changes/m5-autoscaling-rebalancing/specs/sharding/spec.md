# Spec Delta: sharding

## Purpose

Heartbeat реєструє репліки, але не змінює кільце; читання під час міграції питає обох власників.

## MODIFIED Requirements

### Requirement: Shards register themselves
Кожна репліка шарда SHALL при старті викликати `POST /shards {shard_id, replica_id, url, role, incarnation, last_offset, last_ts}` і повторювати виклик кожні 2 с. Нова репліка повертає 201, відома — 200, некоректне тіло — 400; відповідь `{shard_id, replicas: [ReplicaView]}`. `GET /shards` повертає `[{shard_id, replicas: [ReplicaView]}]`, де `ReplicaView = {replica_id, url, role, alive, last_offset, lag_records, lag_seconds}`; `DELETE /shards/{id}` — 204. Heartbeat SHALL реєструвати репліку в реєстрі, але SHALL NOT додавати шард у кільце (див. `ring-membership`).

#### Scenario: Shard joins at start
- **GIVEN** працює coordinator з `KV_MODE=sharded`
- **WHEN** стартують 3 репліки шарда
- **THEN** `GET /shards` містить цей шард з 3 репліками, а кільце не змінилося

#### Scenario: Heartbeat is idempotent
- **GIVEN** зареєстрована репліка
- **WHEN** вона повторює heartbeat з тим самим `url` і `incarnation`
- **THEN** відповідь 200, а склад кільця не змінюється

#### Scenario: Shard removed
- **GIVEN** зареєстрований шард, процеси реплік якого зупинено
- **WHEN** надіслано `DELETE /shards/{id}`
- **THEN** відповідь 204 і шард зникає з `GET /shards`

#### Scenario: Live shard comes back
- **GIVEN** працюючий шард, якого видалено з кільця через `PUT /ring`
- **WHEN** минає наступний heartbeat
- **THEN** шард є в `GET /shards`, але не в кільці (кільце змінює лише `PUT /ring`)

### Requirement: Writes and reads follow the ring
Coordinator SHALL обирати шард кільцем `shards` і виконувати `PUT`, `DELETE` через лідера цього шарда з кворумом W, а `GET`, `HEAD` — з R живих реплік (див. `replication`); коди відповідей ті самі, що в single-node режимі, плюс 503 з `write_quorum_not_reached`, `leader_unavailable`, `leader_recovering`, `read_quorum_not_reached`. Під час міграції читання ключа, що змінив власника, SHALL питати і власника за `previous` (див. `rebalancing`).

#### Scenario: Round trip through a shard
- **GIVEN** два шарди в кільці по 3 репліки
- **WHEN** записано, а потім прочитано запис
- **THEN** читання повертає записане значення, а запис є принаймні на W репліках шарда, обраного кільцем

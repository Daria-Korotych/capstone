# sharding Specification

## Purpose
Розподіляє записи між шардами за consistent hashing і дає шардам зареєструватися самим, щоб набір шардів міг змінюватись без перезапуску coordinator.

## Requirements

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

### Requirement: Keys are placed by a consistent hash ring
Coordinator SHALL обирати шард стабільним хешем ключа `table + partition key` на кільці з віртуальними вузлами; sort key у хеші не бере участі, тож усі записи однієї партиції лежать на одному шарді. Хеш SHALL бути однаковим між процесами і перезапусками та SHALL NOT бути вбудованою `hash()` Python; обраний алгоритм — BLAKE2b з 64-бітним дайджестом, як записано в ADR-0006.

#### Scenario: Same key, same shard
- **GIVEN** незмінний набір шардів
- **WHEN** один ключ обчислюють багато разів, у тому числі після перезапуску coordinator
- **THEN** він завжди потрапляє на той самий шард

#### Scenario: Partition stays together
- **GIVEN** записи з однаковим partition key і різними sort key
- **WHEN** обчислено шард кожного
- **THEN** це завжди один шард

#### Scenario: Load is spread
- **GIVEN** кільце з двома шардами і велика кількість різних ключів
- **WHEN** підраховано ключі на шард
- **THEN** розкид відповідає допуску, записаному в ADR-0006

#### Scenario: Adding a shard moves only part of the keys
- **GIVEN** кільце з двома шардами і набір ключів
- **WHEN** додано третій шард
- **THEN** ключі, що змінили власника, всі перейшли на новий шард, а їхня частка близька до 1/3

### Requirement: Writes and reads follow the ring
Coordinator SHALL обирати шард кільцем `shards` і виконувати `PUT`, `DELETE` через лідера цього шарда з кворумом W, а `GET`, `HEAD` — з R живих реплік (див. `replication`); коди відповідей ті самі, що в single-node режимі, плюс 503 з `write_quorum_not_reached`, `leader_unavailable`, `leader_recovering`, `read_quorum_not_reached`. Під час міграції читання ключа, що змінив власника, SHALL питати і власника за `previous` (див. `rebalancing`).

#### Scenario: Round trip through a shard
- **GIVEN** два шарди в кільці по 3 репліки
- **WHEN** записано, а потім прочитано запис
- **THEN** читання повертає записане значення, а запис є принаймні на W репліках шарда, обраного кільцем

### Requirement: Shard failures surface to the client
Coordinator SHALL викликати репліку з connect timeout 0,5 с і read timeout 2,0 с без повторних спроб. Втрата однієї репліки SHALL NOT давати помилку клієнту, якщо лишилось ≥ W живих (запис) або ≥ R (читання). Коли кворум недосяжний чи лідер недоступний, SHALL бути 503 з відповідним `error`; якщо кільце порожнє в sharded режимі — 503.

#### Scenario: Shard is down
- **GIVEN** усі репліки обраного кільцем шарда не відповідають
- **WHEN** надіслано `GET` запису з його ключовою областю
- **THEN** відповідь 503 з `read_quorum_not_reached`

#### Scenario: Shard does not answer
- **GIVEN** репліки шарда приймають з'єднання, але не відповідають
- **WHEN** надіслано запит до запису з його ключовою областю
- **THEN** 503 приходить не пізніше ніж через 2,5 с

#### Scenario: One replica is down
- **GIVEN** одна з 3 реплік шарда не відповідає, W=2, R=2
- **WHEN** надіслано запис, а потім читання ключа цього шарда
- **THEN** обидва успішні

#### Scenario: Leader is down
- **GIVEN** лідер шарда не відповідає
- **WHEN** надіслано PUT у цей шард
- **THEN** `503 leader_unavailable`, а GET ключа цього шарда успішний

#### Scenario: No shards left
- **GIVEN** у режимі `sharded` процеси всіх реплік зупинено, а потім шарди видалено через `DELETE /shards/{id}`
- **WHEN** надіслано запит до запису
- **THEN** відповідь 503

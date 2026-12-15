# Spec Delta: rebalancing

## Purpose

Додавання й видалення шарда переносить лише ключі, що змінили власника, без простою і без втрати чи воскресіння ключів.

## ADDED Requirements

### Requirement: Migration procedure
Додавання й видалення шарда SHALL бути однією процедурою. `PUT /ring` атомарно виконує `previous ← shards`, `shards ← новий набір`, `migration ← running`; далі пауза `2 × replicate_timeout`. Для кожного шарда з `previous` координатор SHALL посторінково читати знімок сховища лідера, включно з tombstone (`GET /internal/scan?after=<cursor>&limit=500`), лише останню версію кожного ключа, не лог, і надсилати запис, чий власник змінився, на `POST /internal/import` лідера нового власника. 

#### Scenario: Only moved keys are copied
- **GIVEN** шард `shard-1` з ключами і кільце `[shard-1]`
- **WHEN** виконано `PUT /ring [shard-1, shard-2]`
- **THEN** на `shard-2` копіюються лише ключі, чий власник за новим кільцем `shard-2`

#### Scenario: Repeat is a no-op
- **GIVEN** завершена міграція набору S
- **WHEN** виконано `PUT /ring` з тим самим S
- **THEN** `copied = 0`

### Requirement: Migration completion
Після всіх шардів координатор SHALL виставити `previous ← null`, `migration ← idle` і надіслати `POST /internal/purge {shards}` на кожну репліку шардів, що лишилися.

#### Scenario: Previous cleared
- **GIVEN** усі шарди з `previous` оброблено
- **WHEN** міграція завершилась
- **THEN** `previous = null`, `migration.state = idle`

### Requirement: Import preserves version
`/internal/import` (лідер) SHALL застосовувати запис з його оригінальним `hlc` і `replica_id` через LWW, писати в лог, реплікувати з W = 2 і викликати `clock.observe(hlc)`. Якщо в нового власника вже є новіший запис, результат SHALL бути `skipped`, не помилка.

#### Scenario: Newer write is not overwritten
- **GIVEN** новий власник уже має запис ключа з більшим HLC
- **WHEN** імпортовано старішу копію
- **THEN** запис не змінився, результат `skipped`

### Requirement: Routing during migration
Під час міграції (`previous != null`) записи (PUT, DELETE) SHALL йти до власника за `shards`. Читання (GET, HEAD) SHALL йти до власника за `shards`; якщо там запису немає зовсім, SHALL йти до власника за `previous`; якщо там tombstone, відповідь SHALL бути «видалено» без fallback. Координатор SHALL NOT згортати tombstone в «немає» до цього рішення. Кворум R = 2 в обох запитах.

#### Scenario: Not-yet-copied key is readable
- **GIVEN** ключ ще не скопійований на нового власника
- **WHEN** виконано GET
- **THEN** повернуто значення зі старого власника, не 404

#### Scenario: Delete does not resurrect
- **GIVEN** міграція `running`
- **WHEN** ключ видалено, а старий власник ще має його значення
- **THEN** GET повертає «видалено» і ні копія, ні fallback не повертають значення

### Requirement: Failure keeps data readable
Помилка міграції (немає лідера, 503 після 3 повторів) SHALL ставити `migration ← failed`, лишати `previous`, а читання з fallback SHALL продовжувати працювати. Повтор SHALL бути `PUT /ring` з тим самим набором.

#### Scenario: Failed migration
- **GIVEN** лідер нового власника недоступний під час міграції
- **WHEN** міграція вичерпала повтори
- **THEN** `migration.state = failed`, `previous` не `null`, читання ключів працюють

### Requirement: Purge keeps rebalance visible and safe
`/internal/purge` SHALL локально прибирати ключі, яких репліка не володіє за переданим кільцем. Копія, що повернулася з логу після рестарту репліки, SHALL бути безпечною: координатор її не читає, а наступна міграція віддає перемогу новішому запису за LWW.

#### Scenario: Purge aligns shard sizes
- **GIVEN** завершена міграція 1 → 2
- **WHEN** виконано purge
- **THEN** `kv_replica_items` шарда `shard-1` зменшився на кількість переселених ключів

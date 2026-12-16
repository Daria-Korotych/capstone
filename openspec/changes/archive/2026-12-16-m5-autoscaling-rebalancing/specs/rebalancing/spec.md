# Spec Delta: rebalancing

## Purpose

Додавання й видалення шарда переносить лише ключі, що змінили власника, без простою і без втрати чи воскресіння ключів.

## ADDED Requirements

### Requirement: Migration procedure
Додавання й видалення шарда SHALL бути однією процедурою. `PUT /ring` атомарно виконує `previous ← shards`, `shards ← новий набір`, `migration ← running`; далі пауза `max(2 × replicate_timeout, connect_timeout + 2 × read_timeout)`. Після `failed` старий `previous` SHALL лишатися, лише якщо новий набір дорівнює поточному `shards` (порядок не важливий); інакше `previous ← shards`. Для кожного шарда з `previous` координатор SHALL посторінково читати знімок сховища лідера, включно з tombstone (`GET /internal/scan?after=<cursor>&limit=500`), лише останню версію кожного ключа, не лог, і надсилати запис, чий власник змінився, на `POST /internal/import` лідера нового власника. 

#### Scenario: Only moved keys are copied
- **GIVEN** шард `shard-1` з ключами і кільце `[shard-1]`
- **WHEN** виконано `PUT /ring [shard-1, shard-2]`
- **THEN** на `shard-2` копіюються лише ключі, чий власник за новим кільцем `shard-2`

#### Scenario: Repeat is a no-op
- **GIVEN** завершена міграція набору S
- **WHEN** виконано `PUT /ring` з тим самим S
- **THEN** `copied = 0`

#### Scenario: Different set after a failure
- **GIVEN** міграція `[shard-1] → [shard-1, shard-2]` завершилась `failed`, і `shard-2` підтвердив нові записи й видалення
- **WHEN** виконано `PUT /ring [shard-1]`
- **THEN** `shard-2` скановано до `idle`, записи читаються, видалені ключі не воскресають; якщо лідер `shard-2` недоступний, стан `failed`, не `idle`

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
Під час міграції (`previous != null`) записи (PUT, DELETE) SHALL йти до власника за `shards`. Для читання (GET, HEAD) координатор SHALL визначити обох власників до першого запиту; якщо вони різні, SHALL прочитати спершу власника за `previous`, потім за `shards`, і повернути новіший запис за LWW, включно з tombstone («видалено»). Якщо хоч один шард не дав кворуму R = 2, відповідь SHALL бути 503.

#### Scenario: Not-yet-copied key is readable
- **GIVEN** ключ ще не скопійований на нового власника
- **WHEN** виконано GET
- **THEN** повернуто значення зі старого власника, не 404

#### Scenario: Delete does not resurrect
- **GIVEN** міграція `running`
- **WHEN** ключ видалено, а старий власник ще має його значення
- **THEN** GET повертає «видалено» і ні копія, ні старий власник не повертають значення

#### Scenario: Stale copy on the new owner
- **GIVEN** новий власник має стару копію ключа, а старий — новіший запис або tombstone
- **WHEN** виконано GET до завершення копіювання
- **THEN** повернуто новіший запис, а для tombstone — 404

#### Scenario: Migration ends between the two reads
- **GIVEN** ключ, що змінив власника
- **WHEN** міграція завершилась між двома запитами одного GET
- **THEN** повернуто значення, не 404

### Requirement: Failure keeps data readable
Помилка міграції (немає лідера, 503 після 3 повторів) SHALL ставити `migration ← failed`, лишати `previous`, а читання з обох власників SHALL продовжувати працювати. Помилка диска під час завершення SHALL теж давати `failed`, хоча б у пам'яті. `/internal/scan` на лідері, що відновлюється, SHALL повертати 503. Повтор SHALL бути `PUT /ring` з тим самим набором.

#### Scenario: Failed migration
- **GIVEN** лідер нового власника недоступний під час міграції
- **WHEN** міграція вичерпала повтори
- **THEN** `migration.state = failed`, `previous` не `null`, читання ключів працюють

### Requirement: Purge keeps rebalance visible and safe
`/internal/purge` SHALL локально прибирати ключі, яких репліка не володіє за переданим кільцем. Копія, що повернулася з логу після рестарту репліки, SHALL бути безпечною: поза міграцією координатор її не читає, а під час міграції читання й імпорт віддають перемогу новішому запису за LWW.

#### Scenario: Purge aligns shard sizes
- **GIVEN** завершена міграція 1 → 2
- **WHEN** виконано purge
- **THEN** `kv_replica_items` шарда `shard-1` зменшився на кількість переселених ключів

# Spec Delta: replication

## Purpose

Версія запису стає HLC, конфлікти вирішує LWW; читання має fallback на іншу репліку.

## ADDED Requirements

### Requirement: Hybrid logical clock
Лідер шарда SHALL тримати HLC: `hlc = (physical_ms << 16) | logical`. При кожному записі: `pt = now_ms`; якщо `pt > last.physical` → `(pt, 0)`, інакше `(last.physical, last.logical + 1)`; годинник, що пішов назад, SHALL NOT зменшувати HLC. Після рестарту лідер SHALL відновлювати HLC як max з логу. Фоловер при застосуванні запису SHALL оновлювати свій HLC за правилом receive (`max(local, entry.hlc)`). Кожен `Entry` SHALL мати поле `hlc`; `offset` лишається для порядку логу і реплікації. Усередині шарда порядок за `hlc` SHALL збігатися з порядком за `offset`.

#### Scenario: Monotonic under clock step back
- **GIVEN** лідер із останнім HLC при фізичному часі T
- **WHEN** годинник іде назад і приходить запис
- **THEN** новий HLC більший за попередній (`logical + 1`)

#### Scenario: Restart does not issue a smaller HLC
- **GIVEN** лідер з логом, що містить max HLC H
- **WHEN** він перезапущений
- **THEN** наступний HLC > H

#### Scenario: Follower follows receive rule
- **GIVEN** фоловер із HLC L і запис з `hlc` > L
- **WHEN** запис застосовано
- **THEN** HLC фоловера = `hlc` запису

#### Scenario: HLC order equals offset order
- **GIVEN** лог шарда
- **WHEN** записи впорядковано за `hlc`
- **THEN** порядок збігається з порядком за `offset`

### Requirement: LWW by version
Версія для порівняння SHALL бути `hlc`; tie-break SHALL бути за `replica_id` лідера (лексикографічно, більший виграє). Правило «застосовувати лише новіше» в store, read path (вибір переможця) і read repair SHALL порівнювати `(hlc, replica_id)`. Функція `lww(a, b) -> Entry` SHALL існувати в одному місці. Tombstone з більшим HLC SHALL перемагати put. Для записів логу M3 без `hlc` SHALL діяти `hlc = offset` при читанні; окремої міграції даних немає.

#### Scenario: Newer HLC wins
- **GIVEN** два записи з різним HLC
- **WHEN** викликано `lww`
- **THEN** перемагає більший HLC

#### Scenario: Equal HLC, larger replica_id wins
- **GIVEN** два записи з рівним HLC і різними `replica_id`
- **WHEN** викликано `lww`
- **THEN** перемагає більший `replica_id`

#### Scenario: Tombstone does not resurrect
- **GIVEN** tombstone з більшим HLC, ніж put
- **WHEN** викликано `lww` або read repair
- **THEN** перемагає tombstone, ключ не воскресає

#### Scenario: M5 cost is recorded
- **GIVEN** два лідери різних шардів пишуть той самий ключ, годинник одного відстає на 2 с
- **WHEN** викликано `lww`
- **THEN** перемагає запис з більшим HLC, «повільніший» мовчки програє; тест фіксує цю ціну LWW

#### Scenario: M3 log entry without hlc
- **GIVEN** запис логу M3 без поля `hlc`
- **WHEN** його прочитано
- **THEN** `hlc = offset`, менше за будь-який реальний HLC

### Requirement: Read fallback
Якщо репліка з `read_set` не відповіла (transport error), координатор SHALL пробувати наступну eligible репліку того ж шарда, доки не набере R відповідей або не закінчаться репліки; лише тоді `503 read_quorum_not_reached`. Координатор SHALL рахувати `kv_read_fallbacks_total{shard}`. Записи SHALL NOT ретраїтися.

#### Scenario: Dead replica still alive in registry
- **GIVEN** репліка мертва, але `alive` у реєстрі (вікно ≤ 6 с), R=2
- **WHEN** виконано читання
- **THEN** читання успішне, `kv_read_fallbacks_total` = 1

#### Scenario: Not enough replicas
- **GIVEN** відповідей менше за R і eligible реплік не лишилось
- **WHEN** виконано читання
- **THEN** `503 read_quorum_not_reached`

#### Scenario: Writes are not retried
- **GIVEN** лідер не відповів на запис
- **WHEN** координатор отримав transport error
- **THEN** запис не повторюється, відповідь 503

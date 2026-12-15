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

## MODIFIED Requirements

### Requirement: Append-only log
Репліка SHALL тримати `/data/log.jsonl` у Docker volume; один рядок = один запис `{offset, op: put|delete, table, pk, sk, item, ts, hlc, replica_id, version}`. `offset` SHALL зростати строго на 1 у межах шарда і видаватись лише лідером; `version = hlc` (HLC лідера), `replica_id` — лідер, що видав запис. Для записів M3 без `hlc` SHALL діяти `hlc = offset`.

#### Scenario: Offsets are gapless
- **GIVEN** лідер прийняв 3 записи
- **WHEN** прочитано `/data/log.jsonl`
- **THEN** offset кожного на 1 більший за попередній, `version` дорівнює `hlc`, а `hlc` зростає разом з `offset`

### Requirement: Catch-up and version rule
Після рестарту фоловер SHALL сам тягти `GET /internal/log?after=<last_offset>` у лідера. Store SHALL застосовувати запис лише якщо він новіший за збережений за LWW, тобто за `(hlc, replica_id)` (replay, replicate, catch-up, repair). `/internal/log` SHALL бути на кожній репліці.

#### Scenario: Older version is ignored
- **GIVEN** у store ключ з HLC 7
- **WHEN** прийшов запис цього ключа з HLC 4
- **THEN** store лишається з HLC 7

#### Scenario: Equal HLC breaks by replica_id
- **GIVEN** у store ключ з HLC 7 від `r1`
- **WHEN** прийшов запис цього ключа з HLC 7 від `r2`
- **THEN** store зберігає запис від `r2`

#### Scenario: Resync
- **GIVEN** фоловер лежав, поки пройшло 100 записів
- **WHEN** він піднявся
- **THEN** він отримує лише ці 100 записів (`after=<last_offset>`), не весь лог

### Requirement: Read path
Coordinator SHALL обирати R живих реплік шарда по колу (round-robin зі зсувом), слати паралельно і повертати переможця за LWW `(hlc, replica_id)`; tombstone-переможець дає 404. Якщо репліка не відповіла (transport error), coordinator SHALL пробувати наступну eligible репліку того ж шарда; лише коли відповідей менше за R і eligible реплік не лишилось → `503 {error: read_quorum_not_reached}`. HEAD іде тим самим шляхом.

#### Scenario: Even spread
- **GIVEN** шард з 3 живими репліками, R=2
- **WHEN** виконано 30 000 GET на цей шард
- **THEN** кожна репліка обслужила 33 % ± 5 % (лічильник у `/health`)

#### Scenario: Dead replica is replaced by the next one
- **GIVEN** одна з R обраних реплік не відповідає, а в шарді є ще eligible репліка
- **WHEN** виконано GET
- **THEN** відповідь 200, а `kv_read_fallbacks_total{shard}` зріс на 1

### Requirement: Read repair
Якщо серед R відповідей є запис, старіший за переможця за LWW `(hlc, replica_id)`, coordinator SHALL фоном слати відсталій репліці `POST /internal/repair {entry}`. Репліка застосовує за тим самим правилом LWW; `last_offset` не змінюється. Відповідь клієнту SHALL NOT чекати repair.

#### Scenario: Stale read and repair
- **GIVEN** фоловер зупинено, записано v2, фоловер запущено до того, як догнав (catch-up вимкнено тестовим перемикачем)
- **WHEN** `set-quorum.sh 2 1` і 3 читання з R=1
- **THEN** одне з них повертає v1
- **WHEN** `set-quorum.sh 2 2` і читання з R=2
- **THEN** повертається v2, і після repair фоловер теж має v2

#### Scenario: Tombstone is not resurrected
- **GIVEN** ключ видалено (tombstone з більшим HLC), а репліка має старіший put
- **WHEN** read repair розвозить переможця за LWW
- **THEN** репліка отримує tombstone, ключ лишається 404

# Spec Delta: replication

## Purpose

Робить кожен шард replica set з 3 реплік: лідер пише лог, фоловери його застосовують, читання йдуть кворумом.

## ADDED Requirements

### Requirement: Replica set
Кожен шард SHALL складатися з 3 реплік: `shard-1-r1` (лідер), `shard-1-r2`, `shard-1-r3`; так само `shard-2-*`. Роль задає env: `KV_ROLE=shard`, `KV_SHARD_ID`, `KV_REPLICA_ID`, `KV_REPLICA_ROLE=leader|follower`. Кільце SHALL лишатися над `shard_id`, позиції ключів не змінюються проти M2. Registry SHALL мати вигляд `shard_id → {replica_id → url, role, incarnation, last_seen}`.

#### Scenario: Registration
- **GIVEN** працює coordinator
- **WHEN** репліка шле heartbeat `{shard_id, replica_id, url, role, incarnation, last_offset, last_ts, follower_acks?}` (`follower_acks` лише від лідера)
- **THEN** coordinator оновлює `last_seen` і у відповіді повертає склад replica set цього шарда, тож лідер знає фоловерів, а фоловер — лідера

### Requirement: Append-only log
Репліка SHALL тримати `/data/log.jsonl` у Docker volume; один рядок = один запис `{offset, op: put|delete, table, pk, sk, item, version, ts}`. `offset` SHALL зростати строго на 1 у межах шарда і видаватись лише лідером; `version = offset`.

#### Scenario: Offsets are gapless
- **GIVEN** лідер прийняв 3 записи
- **WHEN** прочитано `/data/log.jsonl`
- **THEN** offset кожного на 1 більший за попередній, а `version` дорівнює `offset`

### Requirement: Log durability and tombstones
`ts` — wall clock лідера, лише для `lag_seconds`, не для порядку. Delete SHALL бути tombstone з версією, не фізичним видаленням; GET/HEAD на tombstone повертають 404. Кожен запис SHALL бути `flush`-нутий; `fsync` вимкнений за замовчуванням, перемикач `KV_LOG_FSYNC`. Після рестарту репліка SHALL перечитати лог у store і знати свій `last_offset`.

#### Scenario: Delete is a tombstone
- **GIVEN** існуючий ключ
- **WHEN** виконано DELETE
- **THEN** у лозі новий рядок `op: delete` з більшою версією, а GET повертає 404

#### Scenario: Restart
- **GIVEN** репліка з непорожнім логом
- **WHEN** контейнер перезапущено
- **THEN** store відновлено з логу, `last_offset` дорівнює останньому рядку, дані доступні

#### Scenario: Leader returns with a shorter log
- **GIVEN** лідер втратив хвіст логу після краху хоста, а фоловери його вже підтвердили
- **WHEN** лідер стартує
- **THEN** до першого запису він питає `last_offset` у живих фоловерів, дотягує відсутнє з `GET /internal/log?after=` того, у кого offset найбільший, і лише тоді приймає записи
- **AND** поки дотягує, відповідь `503 leader_recovering`

### Requirement: Write path
Coordinator SHALL слати `PUT|DELETE /internal/items/...?w=<W>` лідеру шарда. Лідер SHALL взяти наступний offset, застосувати в store, дописати в лог, паралельно розіслати запис усім живим фоловерам через `POST /internal/replicate` і відповісти coordinator після W−1 підтверджень; відповідь містить версію (`ETag`). Решта фоловерів отримують запис асинхронно.

#### Scenario: Quorum not reached
- **GIVEN** підтверджень менше за W−1 за `KV_REPLICATE_TIMEOUT_S` (1 с)
- **WHEN** coordinator чекає відповіді лідера
- **THEN** клієнт отримує `503 {error: write_quorum_not_reached}`
- **AND** запис лишається в лозі лідера і пізніше дійде до фоловерів; повтор PUT ідемпотентний; 503 означає «результат невідомий»

#### Scenario: Leader unavailable
- **GIVEN** лідер шарда мертвий або не відповідає
- **WHEN** надіслано запис у цей шард
- **THEN** `503 {error: leader_unavailable, shard}`, читання з фоловерів працюють

### Requirement: Follower apply
`POST /internal/replicate {entries}` SHALL застосовувати запис лише якщо `offset == last_offset + 1`. Дірка (`offset > last_offset + 1`) SHALL давати `409 {last_offset}`, і лідер досилає діапазон з `GET /internal/log?after=<offset>`. Повтор (`offset ≤ last_offset`) SHALL давати `200` без змін.

#### Scenario: Gap
- **GIVEN** фоловер з `last_offset=5`
- **WHEN** лідер шле запис з offset 8
- **THEN** `409 {last_offset: 5}` і запис не застосовано

#### Scenario: Duplicate
- **GIVEN** фоловер з `last_offset=5`
- **WHEN** лідер повторно шле запис з offset 5
- **THEN** `200`, store не змінюється

### Requirement: Catch-up and version rule
Після рестарту фоловер SHALL сам тягти `GET /internal/log?after=<last_offset>` у лідера. Store SHALL застосовувати запис лише якщо його версія більша за збережену (replay, replicate, catch-up, repair). `/internal/log` SHALL бути на кожній репліці.

#### Scenario: Older version is ignored
- **GIVEN** у store ключ з версією 7
- **WHEN** прийшов запис цього ключа з версією 4
- **THEN** store лишається з версією 7

#### Scenario: Resync
- **GIVEN** фоловер лежав, поки пройшло 100 записів
- **WHEN** він піднявся
- **THEN** він отримує лише ці 100 записів (`after=<last_offset>`), не весь лог

### Requirement: Read path
Coordinator SHALL обирати R живих реплік шарда по колу (round-robin зі зсувом), слати паралельно і повертати запис з найбільшою версією; tombstone з найбільшою версією дає 404. Відповіло менше за R → `503 {error: read_quorum_not_reached}`. HEAD іде тим самим шляхом.

#### Scenario: Even spread
- **GIVEN** шард з 3 живими репліками, R=2
- **WHEN** виконано 30 000 GET на цей шард
- **THEN** кожна репліка обслужила 33 % ± 5 % (лічильник у `/health`)

### Requirement: Read repair
Якщо серед R відповідей є версія, старіша за максимальну, coordinator SHALL фоном слати відсталій репліці `POST /internal/repair {entry}`. Репліка застосовує за правилом «версія новіша»; `last_offset` не змінюється. Відповідь клієнту SHALL NOT чекати repair.

#### Scenario: Stale read and repair
- **GIVEN** фоловер зупинено, записано v2, фоловер запущено до того, як догнав (catch-up вимкнено тестовим перемикачем)
- **WHEN** `set-quorum.sh 2 1` і 3 читання з R=1
- **THEN** одне з них повертає v1
- **WHEN** `set-quorum.sh 2 2` і читання з R=2
- **THEN** повертається v2, і після repair фоловер теж має v2

#### Scenario: Tombstone is not resurrected
- **GIVEN** ключ видалено (tombstone версії v3), а репліка має v2
- **WHEN** read repair розвозить найбільшу версію
- **THEN** репліка отримує tombstone, ключ лишається 404

### Requirement: Quorum switch
`KV_N=3`, `KV_W=2`, `KV_R=2` SHALL задаватись лише env coordinator, тобто рестартом його контейнера (`scripts/m3/set-quorum.sh <W> <R>`). Публічне API і per-request override SHALL NOT з'являтись. Якщо `R + W ≤ N`, coordinator SHALL писати warning у лог і додавати заголовок `X-Kv-Quorum: weak`.

#### Scenario: Weak quorum
- **GIVEN** coordinator запущено з `KV_W=2`, `KV_R=1`
- **WHEN** виконано GET
- **THEN** відповідь має `X-Kv-Quorum: weak`

### Requirement: Liveness and lag
Репліка SHALL слати heartbeat кожні 2 с; coordinator вважає її мертвою, якщо `now − last_seen > 6 с`. Новий `incarnation` (UUID процесу) означає рестарт. Мертві репліки SHALL NOT потрапляти у вибір для читання і запису.

#### Scenario: Dead replica
- **GIVEN** репліка не слала heartbeat понад 6 с
- **WHEN** coordinator обирає репліки
- **THEN** вона не вибирається, `alive=false` у `GET /shards`

### Requirement: Replication lag
Лідер SHALL передавати в heartbeat `follower_acks` `{replica_id: {offset, ts}}`: до якого запису кожен фоловер підтвердив. Для кожного фоловера coordinator SHALL рахувати `lag_records = last_offset лідера − max(ack лідера, власний last_offset фоловера)` і `lag_seconds` як різницю `ts` тих самих записів (0, якщо offset рівні); lag лідера завжди 0. Обидва значення видно в `GET /shards`.

#### Scenario: Healthy replicas under load
- **GIVEN** запис ~58 с⁻¹ на шард і heartbeat, зняті в різні моменти
- **WHEN** coordinator рахує lag за `follower_acks` лідера
- **THEN** здорові репліки мають малий lag і не виключаються з читань

#### Scenario: Restarted follower with a truncated log
- **GIVEN** (після рестарту фоловера з новим `incarnation` його ack недовірений, доки власний `last_offset` не досягне ack лідера) фоловер перезапущений і його `last_offset` менший за старий ack лідера
- **WHEN** coordinator рахує lag
- **THEN** старий ack не береться до уваги, lag рахується від власного `last_offset` фоловера

### Requirement: Lag fallback and read filter
Якщо лідер мертвий або `follower_acks` немає, coordinator SHALL порівнювати з найбільшим offset серед живих реплік. Якщо `lag_records > KV_MAX_LAG` (100), фоловер SHALL NOT отримувати читань, доки не дожене; push-записи він отримує далі. Якщо невідсталих живих реплік менше за R, набір SHALL добиратись відсталими, спершу найменш відсталими.

#### Scenario: Stuck follower
- **GIVEN** фоловер живий (heartbeat іде), але відстав на більш ніж 100 записів
- **WHEN** coordinator обирає репліки для читання, а невідсталих живих реплік не менше R
- **THEN** цей фоловер пропускається
- **AND** коли він дожене, читання повертаються на нього автоматично

#### Scenario: Read set is topped up
- **GIVEN** невідсталих живих реплік менше за R
- **WHEN** coordinator обирає репліки для читання
- **THEN** набір добирається відсталими, спершу найменш відсталими, і читання не дає 503

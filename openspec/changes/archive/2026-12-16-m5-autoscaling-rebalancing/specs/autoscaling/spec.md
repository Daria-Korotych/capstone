# Spec Delta: autoscaling

## Purpose

Кількість шардів 1 ↔ 2 керується p99 з M4 контролером на ноутбуці оператора, без втрати даних і флапінгу.

## ADDED Requirements

### Requirement: Decision loop
`scripts/m5/autoscaler.py` SHALL раз на 30 с брати `p99 = max by (op)` з `histogram_quantile(0.99, rate(kv_request_duration_seconds_bucket[1m]))` (вираз алерту `HighP99`). На 1 шарді p99 > 150 мс безперервно 2 хв SHALL давати scale up; на 2 шардах p99 < 75 мс безперервно 10 хв SHALL давати scale down. Пороги й вікна SHALL бути аргументами з цими дефолтами.

#### Scenario: Sustained high p99 scales up
- **GIVEN** 1 шард і p99 > 150 мс 2 хв
- **WHEN** спрацював тік
- **THEN** починається scale up

### Requirement: Guards against flapping
Під час міграції `running` або менш ніж 5 хв від кінця останньої дії контролер SHALL NOT робити нічого. Відсутність даних SHALL вважатися «низьким» p99 для scale down.

#### Scenario: Cooldown prevents flapping
- **GIVEN** дія завершилася 3 хв тому
- **WHEN** умова scale down виконана
- **THEN** контролер нічого не робить

#### Scenario: No traffic counts as low
- **GIVEN** 2 шарди і немає даних 10 хв
- **WHEN** спрацював тік
- **THEN** починається scale down

### Requirement: Safe action order
Scale up SHALL бути: `set-desired-capacity 1` для 3 ASG shard-2, чекати лідера і 3 живих реплік у `/shards` (таймаут 10 хв), `PUT /ring [shard-1, shard-2]`, чекати `migration idle`. Scale down SHALL бути: `PUT /ring [shard-1]`, чекати `migration idle`, `set-desired-capacity 0`, чекати термінації, `DELETE /shards/shard-2`. Якщо крок не вдався, контролер SHALL зупинитися, залогувати причину і SHALL NOT термінувати нічого.

#### Scenario: Drain before terminate
- **GIVEN** scale down
- **WHEN** міграція не завершилася
- **THEN** `set-desired-capacity 0` не викликається

### Requirement: Modes, lock and log
Контролер SHALL мати режими `--loop` і `--do scale_up|scale_down|rebalance`. Lock-файл SHALL братися на час однієї дії; якщо зайнятий, `--loop` SHALL пропускати тік. Cooldown SHALL рахуватися від кінця дії. Токен: `issue-token.sh autoscaler admin "*" 10800`. Кожна дія SHALL писатися в JSON-лог (`ts`, `action`, `p99`, `reason`).

#### Scenario: Lock held
- **GIVEN** `--do scale_up` виконується
- **WHEN** `--loop` робить тік
- **THEN** тік пропущено

# Spec Delta: observability

## Purpose

Метрики, збір, дашборд, алерти, SLO/SLI і структуровані логи з trace ID, щоб відмову видно без SSH.

## ADDED Requirements

### Requirement: Process metrics
Кожен процес SHALL віддавати `GET /metrics` у форматі Prometheus (`prometheus_client`). Імена, типи й мітки: `kv_requests_total{op,status}` counter (`op` ∈ get/head/put/delete, `status` ∈ 2xx/4xx/5xx); `kv_request_duration_seconds{op}` histogram; `kv_upstream_errors_total{reason}` counter; `kv_replica_up{shard,replica,role}` gauge 0/1; `kv_replica_lag_records{shard,replica}` і `kv_replica_lag_seconds{shard,replica}` gauge; `kv_replica_items{shard,replica}` gauge; `kv_replica_reads_total{shard,replica}` counter; `kv_replicate_duration_seconds{shard}` histogram; `kv_read_fallbacks_total{shard}` counter. `kv_requests_total`, `kv_request_duration_seconds`, `kv_upstream_errors_total`, `kv_replica_up`, `kv_replica_lag_*` SHALL віддавати координатор (останні з реєстру); `kv_replica_items`, `kv_replica_reads_total` — кожна репліка; `kv_replicate_duration_seconds` — лідер. Buckets histogram SHALL бути (с): 0.001, 0.002, 0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.15, 0.25, 0.5, 1, 2.5. `/metrics` і `/health` SHALL бути без автентифікації. CPU і пам'ять хоста SHALL NOT збиратися (node_exporter не ставиться; свідомий пробіл, ADR-0014).

#### Scenario: Metrics are exposed
- **GIVEN** працюючий процес
- **WHEN** виконано `GET /metrics`
- **THEN** відповідь `200` у форматі Prometheus з метриками цього процесу

#### Scenario: Request is counted and timed
- **GIVEN** координатор
- **WHEN** виконано `PUT` запису з відповіддю 2xx
- **THEN** `kv_requests_total{op="put",status="2xx"}` зростає на 1 і `kv_request_duration_seconds{op="put"}` отримує спостереження

#### Scenario: 5xx has a reason
- **GIVEN** читання не набрало R відповідей
- **WHEN** координатор віддає 503
- **THEN** `kv_upstream_errors_total{reason="read_quorum_not_reached"}` зростає на 1

#### Scenario: Metrics need no token
- **GIVEN** координатор з увімкненим JWT
- **WHEN** виконано `GET /metrics` без токена
- **THEN** відповідь `200`

### Requirement: Service discovery
Координатор SHALL віддавати `GET /sd/targets` у форматі Prometheus `http_sd_config`: масив `{targets: [host:port], labels: {role, shard, replica}}`, що містить координатора й усі живі репліки з реєстру. Prometheus SHALL опитувати його кожні 30 с. Адреси SHALL NOT бути захардкоджені в конфігурації Prometheus.

#### Scenario: Live replicas are listed
- **GIVEN** 2 шарди по 3 живі репліки
- **WHEN** виконано `GET /sd/targets`
- **THEN** відповідь містить 7 записів (координатор + 6 реплік) з мітками `role`, `shard`, `replica`

#### Scenario: Dead replica is not listed
- **GIVEN** репліка мертва за правилом liveness
- **WHEN** виконано `GET /sd/targets`
- **THEN** її адреси в відповіді немає

#### Scenario: New node appears by itself
- **GIVEN** нова репліка зареєструвалась heartbeat-ом
- **WHEN** виконано `GET /sd/targets`
- **THEN** її адреса є в відповіді без зміни конфігурації Prometheus

### Requirement: Monitoring stack and dashboard
Стек `kv-monitoring` SHALL запускати Prometheus (`:9090`, scrape 5 с, retention 24 год) і Grafana (`:3000`) на одному `t3.small`. Конфіги (datasource, dashboard JSON, alert rules) SHALL лежати в `monitoring/` і потрапляти на хост через образ CI; на хості нічого не редагується руками. Grafana SHALL мати анонімний доступ з роллю Viewer, порт 3000 відкритий лише для `OperatorCidr`; пароль admin SHALL генеруватися на хості при старті й лишатися лише там. Дашборд «KV cluster» SHALL мати 6 панелей: (1) живі репліки по шардах, червоне, якщо < 3; (2) p50/p95/p99 по `op` з лінією SLO 150 мс і p99 `kv_replicate_duration_seconds` лідера; (3) throughput по `op`; (4) error rate з лінією SLO 0,5 %, 5xx за `reason` і `kv_read_fallbacks_total`; (5) replication lag у записах і секундах з лінією 5 с; (6) `kv_replica_items` і `kv_replica_reads_total` по шардах і репліках.

#### Scenario: Prometheus sees all targets
- **GIVEN** задеплоєні `kv-app` і `kv-monitoring`
- **WHEN** виконано `scripts/verify-monitoring.sh`
- **THEN** Prometheus бачить 7 targets з `up == 1`

#### Scenario: Dashboard is provisioned
- **GIVEN** запущена Grafana
- **WHEN** відкрито дашборд «KV cluster»
- **THEN** він має 6 панелей і завантажений без ручних дій

#### Scenario: No secret in the template
- **GIVEN** `infra/monitoring.yaml` і UserData
- **WHEN** виконано пошук пароля admin
- **THEN** його немає; він генерується на хості

### Requirement: Alerts
Grafana unified alerting SHALL мати 3 правила, видимі в Grafana UI, без сповіщень поза UI: `ReplicaDown` (`kv_replica_up == 0`, `for` 15 с); `HighP99` (p99 будь-якої `op` за 1 хв > 150 мс, `for` 2 хв); `ReplicationLagHigh` (`kv_replica_lag_seconds > 5 and kv_replica_up == 1`, `for` 1 хв). Час детекції «вузол упав» до стану Firing SHALL бути ≤ ~41 с (heartbeat → `dead_after_s` 6 с → scrape ≤ 5 с → оцінка ≤ 10 с → `for` 15 с, тобто дві оцінки раз на 10 с, 20 с) і SHALL бути виміряний на демо.

#### Scenario: ReplicaDown fires
- **GIVEN** працюючий кластер
- **WHEN** зупинено фоловера
- **THEN** `ReplicaDown` переходить у Firing за ≤ ~41 с, а після запуску фоловера — у Resolved

#### Scenario: ReplicationLagHigh fires
- **GIVEN** запис під навантаженням
- **WHEN** трафік лідер → фоловер перерізано (iptables), а heartbeat фоловера триває
- **THEN** `ReplicationLagHigh` переходить у Firing, а після відновлення трафіку — у Resolved

#### Scenario: HighP99 fires
- **GIVEN** навантаження 32 потоки
- **WHEN** p99 перевищує 150 мс довше 2 хв
- **THEN** `HighP99` переходить у Firing, а після зняття навантаження — у Resolved

#### Scenario: Dead replica does not duplicate
- **GIVEN** репліка мертва
- **WHEN** оцінюється `ReplicationLagHigh`
- **THEN** він не спрацьовує, бо `kv_replica_up == 0`; алерт лише `ReplicaDown`

### Requirement: SLO and SLI
Проєкт SHALL мати 3 SLO з вікном 1 год: Latency (p99 `kv_request_duration_seconds` по `op` ≤ 150 мс при навантаженні ≤ 8 потоків YCSB), Availability (1 − 5xx / усі з `kv_requests_total` ≥ 99,5 %), Freshness (max `kv_replica_lag_seconds` ≤ 5 с). Відповіді 4xx SHALL NOT витрачати error budget. Походження чисел SHALL бути записане в ADR-0015 з посиланням на бенчмарк M3.

#### Scenario: 4xx does not burn budget
- **GIVEN** потік запитів з відповідями 404
- **WHEN** рахується SLI availability
- **THEN** 404 не входять у 5xx і budget не витрачається

#### Scenario: Numbers have a source
- **GIVEN** ADR-0015
- **WHEN** читач шукає, чому 150 мс
- **THEN** ADR наводить p99 бенчмарку M3 (68–71 мс, найгірший чистий 99,6 мс; на 32 потоках 390–730 мс)

### Requirement: Structured logs with trace ID
Усі процеси SHALL логувати JSON, один рядок = одна подія: `ts`, `level`, `logger`, `trace_id`, `msg`; для HTTP додатково `method`, `route` (шаблон, не шлях), `status`, `duration_ms`, `shard`, `replica`. Координатор SHALL брати `trace_id` з `X-Trace-Id` клієнта або генерувати (uuid4 hex) і повертати в заголовку відповіді `X-Trace-Id`; передавати його на кожен внутрішній виклик; лідер SHALL логувати запис з ним і передавати `X-Trace-Id` у push фоловерам (для пачки — trace ID першого запису і кількість у пачці). Значення записів, сирий pk і токени SHALL NOT логуватися; замість pk SHALL бути `pk_hash` (перші 12 hex sha256). Пошук за trace ID SHALL бути `scripts/m4/trace.sh <trace_id>`: збирає рядки з усіх 7 хостів через SSH і сортує за `ts`.

#### Scenario: Trace ID is generated and returned
- **GIVEN** запит без `X-Trace-Id`
- **WHEN** координатор відповідає
- **THEN** відповідь має `X-Trace-Id`, а лог-рядок має той самий `trace_id`

#### Scenario: Trace ID reaches followers
- **GIVEN** запис з `X-Trace-Id: T`
- **WHEN** лідер пушить фоловерам
- **THEN** рядки логів координатора, лідера і фоловерів мають `trace_id = T`

#### Scenario: Sensitive data is not logged
- **GIVEN** запис зі значенням, pk і токеном
- **WHEN** перевірено всі лог-рядки запиту
- **THEN** значення, сирого pk і токена немає, є `pk_hash`

#### Scenario: Route is a template
- **GIVEN** запит `GET /tables/t/items/abc`
- **WHEN** він залоговано
- **THEN** `route` = `/tables/{table}/items/{pk}`

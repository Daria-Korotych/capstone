# Spec Delta: delivery

## Purpose

Доставка моніторингу: окремий стек, образ із CI, скрипти розгортання й перевірки, локальний compose.

## ADDED Requirements

### Requirement: Monitoring infrastructure is code
Стек `kv-monitoring` (`infra/monitoring.yaml`) SHALL описувати 1 × `t3.small` у `PublicSubnet1` і імпортувати `kv-network` та outputs `kv-app` (окремий стек, ADR-0003: інша частота змін). SG SHALL відкривати порт 3000 лише для `OperatorCidr` і дозволяти monitoring SG → coordinator `8080` і shard SG `8081`. Ресурси SHALL мати теги `Project=capstone-kv`, `Environment`, `Milestone=m4`, `Owner`. Шаблон SHALL NOT містити секретів.

#### Scenario: Template passes lint
- **GIVEN** `infra/monitoring.yaml`
- **WHEN** запущено `cfn-lint`
- **THEN** помилок немає

#### Scenario: Grafana is closed to the world
- **GIVEN** задеплоєний стек
- **WHEN** з довільної адреси поза `OperatorCidr` звернутися до `:3000`
- **THEN** з'єднання не встановлюється

### Requirement: Monitoring image from CI
CI SHALL збирати образ `capstone-monitoring:<sha>` (Prometheus + Grafana з provisioning із `monitoring/`) або два образи; конфіг SHALL бути з repo, тег = SHA.

#### Scenario: Image tag is the commit
- **GIVEN** push у основну гілку
- **WHEN** CI збирає образ
- **THEN** тег образу = SHA коміту, а конфіг узято з `monitoring/`

### Requirement: Monitoring scripts and local stack
Repo SHALL мати `scripts/deploy-monitoring.sh <Owner>`, `scripts/verify-monitoring.sh` (Prometheus бачить 7 targets `up == 1`; Grafana відповідає; 3 правила алертів завантажені) і `scripts/m4/demo-alerts.sh [compose|aws]` (кожен з 3 алертів спрацьовує без вбудованих у код «поломок»). `docker-compose.yml` SHALL отримати `prometheus` і `grafana`; `scripts/smoke.sh` SHALL перевіряти `/metrics` (є `kv_requests_total`) і авторизацію (без токена 401, з `read` на PUT 403).

#### Scenario: Verify passes
- **GIVEN** задеплоєні стеки
- **WHEN** виконано `scripts/verify-monitoring.sh`
- **THEN** 7 targets up, Grafana відповідає, 3 правила завантажені

#### Scenario: Smoke checks metrics
- **GIVEN** запущений кластер
- **WHEN** виконано `scripts/smoke.sh <url>`
- **THEN** `GET /metrics` без токена віддає `kv_requests_total`, інакше smoke падає

#### Scenario: Demo triggers every alert
- **GIVEN** кластер
- **WHEN** виконано `scripts/m4/demo-alerts.sh compose`
- **THEN** `ReplicaDown`, `ReplicationLagHigh` і `HighP99` по черзі переходять у Firing і Resolved, виміряний час записано в `docs/m4/evidence/`

### Requirement: Connection pool size is measured
Розмір пулу `KV_HTTP_POOL_SIZE` SHALL бути перевірений за метриками M4 на тих самих інстансах: A t8 з пулом 20 / 40 / 128, порівняння throughput, p99 і CPU координатора на запит. Обраним SHALL бути найменший пул, що не дає conntrack-проблеми на t32; вибір і цифри SHALL бути в ADR-0016.

#### Scenario: Pool choice has numbers
- **GIVEN** прогони A t8 для 20, 40, 128
- **WHEN** читач відкриває ADR-0016
- **THEN** є таблиця throughput, p99, CPU на запит і обраний розмір з обґрунтуванням

### Requirement: Milestone documents
Repo SHALL мати `docs/m4/architecture.md` (діаграма, шлях запиту з trace ID, де відповідь на кожне контрольне питання), `docs/m4/runbook.md` (для кожного з 3 алертів: що означає, як підтвердити, як відновити), `docs/m4/ai-critique.md` і розділ README «що змінилось з M3». Вивід демо алертів і скріншоти Grafana SHALL лежати в `docs/m4/evidence/`.

#### Scenario: Runbook covers every alert
- **GIVEN** `docs/m4/runbook.md`
- **WHEN** спрацьовує `ReplicaDown`, `ReplicationLagHigh` або `HighP99`
- **THEN** у runbook є розділ цього алерту з кроками підтвердження й відновлення

## MODIFIED Requirements

### Requirement: Application infrastructure is code
Стек `kv-app` SHALL описувати сім інстансів t3.micro: coordinator і по три репліки на кожен із двох шардів. Репліки `r1`, `r2` SHALL бути в `PublicSubnet1` (AZ-a), `r3` — у `PublicSubnet2` (AZ-b); coordinator і bench-клієнт — в AZ-a. Кожна репліка SHALL мати Docker volume `/data`. Security Group реплік SHALL приймати порт 8081 від Security Group coordinator і від Security Group реплік (реплікація між собою). Внутрішні HTTP-виклики SHALL йти через keep-alive пул (`KV_HTTP_POOL_SIZE`, дефолт 40, обраний за вимірами M4 в ADR-0016), а інстанси SHALL піднімати `nf_conntrack_max` до 131072, щоб перевикористання з'єднань і розмір таблиці витримували 32 потоки. Імпорти мережі лишаються з експортів `kv-network`. Публічний ключ JWT SHALL приходити параметром стеку `JwtPublicKey`.

#### Scenario: Template passes lint
- **GIVEN** `infra/app.yaml`
- **WHEN** запущено `cfn-lint`
- **THEN** немає помилок

#### Scenario: Shards are not reachable from outside
- **GIVEN** задеплоєний стек
- **WHEN** з довільної зовнішньої адреси звернутися до порту 8081 репліки
- **THEN** з'єднання не встановлюється, а запит від coordinator і від іншої репліки проходить

#### Scenario: Replicas span two zones
- **GIVEN** задеплоєний стек
- **WHEN** переглянуто підмережі реплік шарда
- **THEN** дві в AZ-a і одна в AZ-b

#### Scenario: Connections do not overflow conntrack
- **GIVEN** задеплоєний стек і `m2-a` на 32 потоках
- **WHEN** прогін завершено
- **THEN** у `dmesg` немає `table full` і немає `ConnectTimeout` між coordinator і репліками

#### Scenario: Resources are tagged
- **GIVEN** задеплоєний стек
- **WHEN** переглянуто теги ресурсів
- **THEN** вони мають `Project=capstone-kv`, `Environment`, `Milestone=m4`, `Owner`

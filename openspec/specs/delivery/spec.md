# delivery Specification

## Purpose
Описує інфраструктуру M2 кодом і конвеєр, що розгортає інфраструктуру й застосунок з коміту, щоб кожна зміна доходила до AWS одним і тим самим відтворюваним шляхом.

## Requirements

### Requirement: Application infrastructure is code
Стек `kv-app` SHALL описувати coordinator і три звичайні EC2 `shard-1`; репліки `shard-2` SHALL бути трьома `AWS::AutoScaling::AutoScalingGroup` з тим самим `ReplicaLt`, `MinSize 0`, `MaxSize 1`, `HealthCheckType: EC2`, без ELB. Шаблон SHALL NOT задавати `DesiredCapacity` (дефолт = `MinSize`), а процеси `ReplaceUnhealthy` і `AZRebalance` SHALL бути призупинені. Теги з `PropagateAtLaunch: true`: `KvShardId=shard-2`, `KvReplicaId=r1|r2|r3`, `KvReplicaRole=leader|follower|follower`. Репліки `r1`, `r2` SHALL бути в `PublicSubnet1` (AZ-a), `r3` — у `PublicSubnet2` (AZ-b); coordinator і bench-клієнт — в AZ-a. Кожна репліка SHALL мати Docker volume `/data`. `KV_RING_SHARDS` SHALL бути параметром стеку (дефолт `shard-1`). Outputs SHALL містити імена 3 ASG. Security Group реплік SHALL приймати порт 8081 від Security Group coordinator і від Security Group реплік. Внутрішні HTTP-виклики SHALL йти через keep-alive пул (`KV_HTTP_POOL_SIZE`, дефолт 128), а інстанси SHALL піднімати `nf_conntrack_max` до 131072. Імпорти мережі лишаються з експортів `kv-network`. Одночасно SHALL NOT бути більше 9 EC2.

#### Scenario: Template passes lint
- **GIVEN** `infra/app.yaml`
- **WHEN** запущено `cfn-lint`
- **THEN** немає помилок

#### Scenario: Connections do not overflow conntrack
- **GIVEN** задеплоєний стек і `m2-a` на 32 потоках
- **WHEN** прогін завершено
- **THEN** у `dmesg` немає `table full` і немає `ConnectTimeout` між coordinator і репліками

#### Scenario: Deploy starts with one shard
- **GIVEN** свіжий деплой
- **WHEN** переглянуто бажану місткість 3 ASG
- **THEN** вона 0, у кільці лише `shard-1`

#### Scenario: Shards are not reachable from outside
- **GIVEN** задеплоєний стек
- **WHEN** з довільної зовнішньої адреси звернутися до порту 8081 репліки
- **THEN** з'єднання не встановлюється, а запит від coordinator і від іншої репліки проходить

#### Scenario: Replicas span two zones
- **GIVEN** задеплоєний стек
- **WHEN** переглянуто підмережі реплік шарда
- **THEN** дві в AZ-a і одна в AZ-b

#### Scenario: Resources are tagged
- **GIVEN** задеплоєний стек
- **WHEN** переглянуто теги ресурсів
- **THEN** вони мають `Project=capstone-kv`, `Environment`, `Milestone=m5`, `Owner`

### Requirement: Coordinator ingress is restricted
Security Group coordinator SHALL приймати порт 8080 лише від Security Group шардів (реєстрація і heartbeat на приватну IP coordinator), з CIDR обов'язкового параметра `OperatorCidr` без значення за замовчуванням і з CIDR необов'язкового параметра `CiCidr`; порожній `CiCidr` не створює правила.

#### Scenario: Shard heartbeat reaches the coordinator
- **GIVEN** задеплоєний стек
- **WHEN** шард шле `POST /shards` на приватну IP coordinator
- **THEN** запит проходить, і шард з'являється в `GET /shards`

#### Scenario: Unlisted address is rejected
- **GIVEN** задеплоєний стек, `CiCidr` порожній
- **WHEN** з адреси поза `OperatorCidr` звернутися до порту 8080 coordinator
- **THEN** з'єднання не встановлюється

### Requirement: One image, two roles
Збірка SHALL створювати один Docker-образ, що запускає coordinator або шард залежно від ролі в змінній середовища.

#### Scenario: Both roles start from one image
- **GIVEN** зібраний образ
- **WHEN** його запущено з роллю `coordinator`, а потім з роллю `shard`
- **THEN** обидва контейнери відповідають на своєму порту (8080 і 8081)

### Requirement: Pipeline builds, tests and deploys
Пайплайн GitHub Actions SHALL на кожен коміт у `main` запускати lint і тести, збирати образ у GHCR з тегом за SHA коміту, а потім деплоїти стек з цим тегом, замінюючи інстанси.

#### Scenario: Commit reaches AWS
- **GIVEN** коміт у `main`, що проходить тести
- **WHEN** завершується пайплайн
- **THEN** образ з тегом за SHA існує в GHCR, стек у стані `UPDATE_COMPLETE` або `CREATE_COMPLETE`, а `GET /health` coordinator повертає 200

#### Scenario: Failing tests stop the deploy
- **GIVEN** коміт, що ламає тест
- **WHEN** виконується пайплайн
- **THEN** образ не публікується і стек не змінюється

### Requirement: Infrastructure changes are previewed
Пайплайн SHALL створювати change set для стеку `kv-app` перед його застосуванням і зберігати його опис у журналі прогону.

#### Scenario: Change set is visible
- **GIVEN** зміна в `infra/app.yaml`
- **WHEN** виконується пайплайн
- **THEN** у журналі є список змін до виконання деплою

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

### Requirement: Deploy is a reset within the instance limit
`deploy-app.sh` і CI SHALL перед `cloudformation deploy` ставити 3 ASG shard-2 у 0 і чекати термінації; стек `kv-bench` SHALL бути видалений. Перед цим `deploy-app.sh` SHALL відмовити, якщо в `/health` координатора кільце не `[shard-1]` або `migration` не `idle` (поля немає = не `idle`). `FORCE_RESET=1` SHALL обходити лише координатор, який не відповідає. Причина: CloudFormation створює заміну EC2 до видалення старого, тож на 1 шарді 5 + 4 заміни = 9. `verify-app.sh` SHALL перевіряти версію на shard-1 і coordinator та співставляти з задеплоєним SHA.

#### Scenario: Deploy stays within nine
- **GIVEN** кільце `[shard-1]`, `migration = idle`, а 3 ASG shard-2 ще мають інстанси
- **WHEN** запущено `deploy-app.sh`
- **THEN** shard-2 зведено до 0 до `cloudformation deploy`, і одночасно живих EC2 не більше 9

#### Scenario: Unfinished drain blocks the deploy
- **GIVEN** кільце `[shard-1]`, а `migration` — `running` або `failed`
- **WHEN** запущено `deploy-app.sh`
- **THEN** відмова з підказкою, що робити, і жодної зміни в AWS

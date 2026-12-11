# delivery Specification

## Purpose
Описує інфраструктуру M2 кодом і конвеєр, що розгортає інфраструктуру й застосунок з коміту, щоб кожна зміна доходила до AWS одним і тим самим відтворюваним шляхом.

## Requirements

### Requirement: Application infrastructure is code
Стек `kv-app` SHALL описувати сім інстансів t3.micro: coordinator і по три репліки на кожен із двох шардів. Репліки `r1`, `r2` SHALL бути в `PublicSubnet1` (AZ-a), `r3` — у `PublicSubnet2` (AZ-b); coordinator і bench-клієнт — в AZ-a. Кожна репліка SHALL мати Docker volume `/data`. Security Group реплік SHALL приймати порт 8081 від Security Group coordinator і від Security Group реплік (реплікація між собою). Внутрішні HTTP-виклики SHALL йти через keep-alive пул (`KV_HTTP_POOL_SIZE`, дефолт 128), а інстанси SHALL піднімати `nf_conntrack_max` до 131072, щоб перевикористання з'єднань і розмір таблиці витримували 32 потоки. Імпорти мережі лишаються з експортів `kv-network`.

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
- **THEN** вони мають `Project=capstone-kv`, `Environment`, `Milestone=m3`, `Owner`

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

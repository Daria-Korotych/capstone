# Spec Delta: delivery

## MODIFIED Requirements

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

# Spec Delta: delivery

## Purpose

Shard-2 живе в ASG, якими керує лише контролер; деплой не перевищує 9 EC2.

## MODIFIED Requirements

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

## ADDED Requirements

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

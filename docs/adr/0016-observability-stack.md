# ADR-0016: Стек observability — Prometheus + Grafana на окремому EC2

Status: Accepted

**Рішення коротко:** Prometheus і Grafana на одному `t3.small` у стеку `kv-monitoring`. Targets через HTTP SD координатора. Алерти лише в Grafana UI.

## Context

- Sandbox: у EC2 немає креденшелів AWS (IAM-ролей немає): жодних CloudWatch, SSM, Secrets Manager з інстансів.
- +1 `t3.small` ≈ $0,026/год, ≈ $0,08 за сесію; разом з M3 ≈ $0,14/год.
- Вузли M5 мають з'являтися в моніторингу самі.

## Options considered

| Варіант | Плюс | Мінус | Вердикт |
|---|---|---|---|
| **Prometheus + Grafana на своєму EC2** | працює без IAM; той самий стек локально в compose; алерти в Grafana UI | +1 вузол; автоскейлер M5 — свій скрипт | **Обрано** |
| CloudWatch | алярми з коробки, M5-автоскейлінг через ASG | EC2 без креденшелів у пісочниці | відкинуто |
| Datadog / Sentry | SaaS, мало зусиль | API-ключ на інстансі = секрет в UserData | відкинуто |

## Decision

- Стек `kv-monitoring`: окремий від `kv-app` ([ADR-0003](0003-stack-layout.md): інша частота змін). Імпортує `kv-network` і outputs `kv-app`.
- Targets: `GET /sd/targets` координатора (формат `http_sd_config`), refresh 30 с. Scrape 5 с, retention 24 год.
- Конфіги в repo `monitoring/`, потрапляють на хост через образ CI (тег = SHA). Руками на хості нічого.
- Алерти: Grafana unified alerting, лише в UI, без сповіщень (`ReplicaDown`, `HighP99`, `ReplicationLagHigh`). Мертва репліка не дублюється: `ReplicationLagHigh` має `and kv_replica_up == 1`.
- Час детекції відмови вузла: ≤ ~36 с (heartbeat → dead 6 с → scrape ≤ 5 с → оцінка ≤ 10 с → `for` 15 с). Вимірюється на демо.
- Grafana: анонімний Viewer; порт 3000 лише для `OperatorCidr`; пароль admin генерується на хості й лишається там (`/root/grafana-admin`).
- Saturation хоста не збираємо ([ADR-0014](0014-metrics-and-sli.md)).

### Розмір пулу з'єднань (R9a)

Борг M3: після пулу 128 A t8 став на 14 % повільнішим, p99 +45 %, при тому самому CPU. Причину (пул чи шум сесій) не розділено. Перевірка за метриками M4: A t8 з `KV_HTTP_POOL_SIZE` = 20 / 40 / 128; обрати найменший пул без conntrack-проблеми на t32.

Результат (заповнюється в Task 9):

| Пул | Throughput | p99 | CPU координатора на запит | conntrack на t32 |
|---|---|---|---|---|
| 20 | _TBD_ | _TBD_ | _TBD_ | _TBD_ |
| 40 | _TBD_ | _TBD_ | _TBD_ | _TBD_ |
| 128 | _TBD_ | _TBD_ | _TBD_ | _TBD_ |

Обрано: _TBD_.

## Consequences

- Плюс: 0 секретів, той самий стек локально й в AWS.
- Плюс: нові вузли M5 з'являються самі через SD.
- Мінус: +1 вузол, ≈ $0,08 за сесію.
- Мінус: алерти живуть у Grafana (state у БД Grafana); на новому хості провізіонуються з repo.
- Мінус: немає нотифікацій поза UI: оператор має дивитись у Grafana.
- Мінус: CPU координатора для R9a беремо з хоста, не з метрик (ADR-0014).

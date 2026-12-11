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
- Час детекції відмови вузла: ≤ ~41 с (heartbeat → dead 6 с → scrape ≤ 5 с → оцінка ≤ 10 с → `for` 15 с, що при оцінці раз на 10 с стає 20 с). Виміряно: AWS 36 с, compose 39 с ([evidence](../m4/evidence/alerts/)).
- Grafana: анонімний Viewer; порт 3000 лише для `OperatorCidr`; пароль admin генерується на хості й лишається там (`/root/grafana-admin`).
- Saturation хоста не збираємо ([ADR-0014](0014-metrics-and-sli.md)).

### Розмір пулу з'єднань (R9a)

Борг M3: після пулу 128 A t8 став на 14 % повільнішим, p99 +45 %, при тому самому CPU. Причину (пул чи шум сесій) не розділено. Перевірка за метриками M4: A t8 з `KV_HTTP_POOL_SIZE` = 20 / 40 / 128; обрати найменший пул без conntrack-проблеми на t32.

**Рішення:** `DEFAULT_HTTP_POOL_SIZE = 40`. Найменший пул без churn з'єднань на t32; на швидкість і CPU розмір пулу не впливає.

- Прогін 2026-12-11, AWS, W2/R2, YCSB A, 40 000 операцій на прогін (M3: 200 000), змінювали лише пул координатора. Сирі дані: [pool/20261211T143752Z](../m4/evidence/pool/20261211T143752Z/), скрипт `scripts/m4/pool-bench.sh`.
- CPU на запит = CPU контейнера координатора з cgroup хоста (`cpu.stat`) / приріст `kv_requests_total` координатора.
- conntrack: з'єднання координатора до реплік одразу після t32 (`/proc/net/tcp` у netns контейнера) і `table full` у `dmesg` на всіх 7 хостах.

| Пул | Throughput t8 / t32, ops/s | p99 READ / UPDATE t8, мс | p99 READ / UPDATE t32, мс | CPU на запит t8 / t32, мс | conntrack на t32 |
|---|---|---|---|---|---|
| 20 | 175 / 154 | 74 / 111 | 320 / 392 | 5,6 / 6,5 | TIME_WAIT 2 098, conntrack 1 216; table full 0 |
| 40 | 173 / 148 | 75 / 111 | 356 / 433 | 5,7 / 6,7 | TIME_WAIT 0, ESTABLISHED 22, conntrack 128; table full 0 |
| 128 | 174 / 146 | 74 / 106 | 345 / 424 | 5,7 / 6,8 | TIME_WAIT 0, ESTABLISHED 22, conntrack 124; table full 0 |

- Між пулами throughput і CPU в межах ±3 %, p99 ±6 % без тренду за розміром, тобто шум. Борг M3 (−14 % на t8 після пулу 128) — шум сесій, не пул.
- Пулам 40 і 128 вистачає 22 keep-alive з'єднань. Пул 20 менший за цю потребу: з'єднання закриваються й відкриваються (TIME_WAIT 2 098), це симптом бага 2 з M3. 40 — запас ≈ 2× над піком.
- Пул 40 діє і на репліки (реплікація leader → follower); їх у прогоні не змінювали (128).

## Consequences

- Плюс: 0 секретів, той самий стек локально й в AWS.
- Плюс: нові вузли M5 з'являються самі через SD.
- Мінус: +1 вузол, ≈ $0,08 за сесію.
- Мінус: алерти живуть у Grafana (state у БД Grafana); на новому хості провізіонуються з repo.
- Мінус: немає нотифікацій поза UI: оператор має дивитись у Grafana.
- Мінус: CPU координатора для R9a беремо з cgroup контейнера на хості, не з метрик (ADR-0014); з метрик лише кількість запитів (`kv_requests_total`).

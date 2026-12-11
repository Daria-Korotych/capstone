# ADR-0014: Метрики і SLI — 4 золоті сигнали без saturation

Status: Accepted

**Рішення коротко:** кожен процес віддає `/metrics` (Prometheus). SLI — три: `kv_request_duration_seconds`, `kv_requests_total`, `kv_replica_lag_seconds`. Решта метрик — діагностика: кожна має панель або алерт. Saturation хоста не збираємо.

## Context

- Обидва баги M3 (lag, conntrack) знайдено вручну через SSH і `dmesg`.
- Метрика без споживача — анти-ціль: кожна має SLI, панель або алерт.
- Сигнали: latency, traffic, errors, saturation. Контрольне питання 1: які метрики, які з них SLI, чому не всі.

## Options considered

| Варіант | Плюс | Мінус | Вердикт |
|---|---|---|---|
| **`prometheus_client` у кожному процесі, `/metrics`** | стандарт, 0 нових сервісів, pull | кожен процес віддає свої | **Обрано** |
| Push у CloudWatch | алярми з коробки | EC2 без креденшелів у пісочниці | відкинуто ([ADR-0016](0016-observability-stack.md)) |
| node_exporter на кожному хості | CPU, пам'ять, диск | +7 сервісів, +target, не потрібно для SLO | відкинуто, свідомий пробіл |

## Decision

| Метрика | Тип | Мітки | Хто | SLI? | Де використана |
|---|---|---|---|---|---|
| `kv_requests_total` | counter | `op`, `status` | coordinator | так (availability) | панелі 3, 4 |
| `kv_request_duration_seconds` | histogram | `op` | coordinator | так (latency) | панель 2, алерт `HighP99` |
| `kv_replica_lag_seconds` | gauge | `shard`, `replica` | coordinator | так (freshness) | панель 5, алерт `ReplicationLagHigh` |
| `kv_replica_lag_records` | gauge | `shard`, `replica` | coordinator | ні | панель 5 |
| `kv_replica_up` | gauge 0/1 | `shard`, `replica`, `role` | coordinator | ні | панель 1, алерти `ReplicaDown`, `ReplicationLagHigh` |
| `kv_upstream_errors_total` | counter | `reason` | coordinator | ні | панель 4 (5xx за `reason`) |
| `kv_replica_items` | gauge | `shard`, `replica` | кожна репліка | ні | панель 6 |
| `kv_replica_reads_total` | counter | `shard`, `replica` | кожна репліка | ні | панель 6 |
| `kv_replicate_duration_seconds` | histogram | `shard` | лідер | ні | панель 2 (p99 replicate лідера) |
| `kv_read_fallbacks_total` | counter | `shard` | coordinator | ні | панель 4 |

- Панелей 6. Розподіл метрик по панелях — рішення цього ADR.
- Buckets (с): 0.001, 0.002, 0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.15, 0.25, 0.5, 1, 2.5.
- `/metrics` і `/health` без автентифікації: захищені Security Group.
- **Чому не всі SLI:** SLI має описувати досвід клієнта (швидко, без помилок, свіжо). `kv_replica_up`, `items`, `reads`, `fallbacks`, `upstream_errors`, `replicate_duration` пояснюють причину, а не вимірюють ціль.
- **Saturation:** CPU і пам'ять хоста не збираємо (немає node_exporter). Проксі — `kv_request_duration_seconds` і `kv_replicate_duration_seconds` ростуть при перевантаженні. Пробіл свідомий.

## Consequences

- Плюс: 5xx пояснюється без SSH: `reason` у `kv_upstream_errors_total`.
- Плюс: кожна метрика має споживача.
- Мінус: перевантаження CPU видно лише непрямо, через latency; прямий CPU координатора для R9a беремо з `docker stats`/`top` на прогоні.
- Мінус: метрики координатора про репліки (`up`, `lag`) беруться з реєстру heartbeat, тож відстають до 6 с.

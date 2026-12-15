# Design: M4 — Monitoring and handling failures

## Context

- Мотивація — `proposal.md`. Тут лише обмеження й рішення.
- Sandbox: `us-east-1`, сесія 3 год, кредит $20, лише t2/t3, IAM-ролей немає. В EC2 немає креденшелів AWS: жодних Secrets Manager, SSM, CloudWatch, S3 з інстансів.
- Мережа та сама: 2 AZ, public підмережі. Python 3.12 + FastAPI, один образ застосунку; моніторинг — офіційні образи Prometheus і Grafana.

## Decisions

| Рішення | Вибір | ADR |
|---|---|---|
| Метрики і SLI | 4 золоті сигнали (без saturation) + реплікаційні | ADR-0014 |
| SLO | p99 ≤ 150 мс; ≥ 99,5 % не-5xx; lag ≤ 5 с; вікно 1 год | ADR-0015 |
| Стек observability | Prometheus + Grafana на окремому `t3.small`; алерти лише в Grafana UI; targets через HTTP SD | ADR-0016 |
| Версії і конфлікти | HLC на лідері; LWW за `(hlc, replica_id)` | ADR-0017 |
| Межі агента | 4 tools; JWT Ed25519 зі scope і `exp`; перевіряє координатор | ADR-0018 |

## Metrics used where (R1)

| Метрика | Де використана |
|---|---|
| `kv_requests_total` | панель 3, панель 4, SLI availability |
| `kv_request_duration_seconds` | панель 2, алерт `HighP99`, SLI latency |
| `kv_upstream_errors_total` | панель 4 (5xx за `reason`) |
| `kv_replica_up` | панель 1, алерти `ReplicaDown` і `ReplicationLagHigh` |
| `kv_replica_lag_records`, `kv_replica_lag_seconds` | панель 5, алерт `ReplicationLagHigh`, SLI freshness |
| `kv_replica_items` | панель 6 |
| `kv_replica_reads_total` | панель 6 |
| `kv_replicate_duration_seconds` | панель 2 (p99 replicate лідера) |
| `kv_read_fallbacks_total` | панель 4 |

Панелей 6. Кожна метрика має споживача (анти-ціль «метрика без SLI, панелі чи алерта»).

## Detection time

heartbeat пропущено → `dead_after_s` 6 с → scrape ≤ 5 с → оцінка правила ≤ 10 с → `for` 15 с, що при оцінці раз на 10 с означає дві оцінки, 20 с ⇒ ≤ ~41 с до Firing. Виміряно: AWS 36 с, compose 39 с.

## Risks

- HTTP без TLS: токен відкритим текстом, але лише з `OperatorCidr` (/32) до 8080; короткий `exp` обмежує шкоду (ADR-0018).
- Відкликання токена лише через `exp`; denylist не робимо.
- LWW мовчки відкидає «повільніший» запис; ціна відома, тест її фіксує (ADR-0017).
- Saturation хоста не збирається (немає node_exporter); свідомий пробіл (ADR-0014).
- Пул з'єднань: причина регресії A t8 в M3 не розділена; перевіряється за метриками M4 (R9a, ADR-0016).

## Left to the builder

- Внутрішня структура модулів, імена класів, точний формат dashboard JSON.
- Один образ моніторингу чи два.
- Бібліотека JSON-логера (stdlib `logging` з formatter або `python-json-logger`).
- Як `trace.sh` паралелить SSH.

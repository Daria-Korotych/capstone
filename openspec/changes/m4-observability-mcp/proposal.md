# Proposal: M4 — Monitoring and handling failures

## Why

- Система працює «наосліп»: немає метрик, дашборда, алертів; логи — текст у `docker logs`. Обидва баги M3 (lag, conntrack) знайдено вручну через SSH і `dmesg`.
- Store має стати інструментом для AI-агента (MCP), але без права зламати дані.
- Версії мають бути порівнюваними між шардами (HLC + LWW): M5 переноситиме ключі між шардами.
- Навички: DS-5, ★OBS-1, OBS-2, ★AGT-2, SEC-4, ★PRO-1, PRO-2.

## What Changes

1. Метрики з кожного процесу: p50/p95/p99, throughput, error rate, здоров'я реплік, lag, розподіл ключів.
2. Prometheus + Grafana на окремому EC2: дашборд і 3 алерти в Grafana UI; targets через HTTP SD координатора.
3. Структуровані JSON-логи з trace ID наскрізь: координатор → лідер → фоловери.
4. SLO з числами і SLI, які їх міряють.
5. Версія запису = HLC; конфлікти вирішує LWW за `(hlc, replica_id)`.
6. JWT (Ed25519) зі scope на координаторі; токени `agent`, `operator`, `bench`.
7. MCP-сервер з 4 tools: `kv_exists`, `kv_read`, `kv_create`, `kv_delete`.
8. Fallback читання на іншу репліку; перевірка розміру пулу з'єднань (борг M3).
9. ADR-0014…0018 і демо: відмова вузла → алерт; агент читає й пише, але не видаляє.

## Non-goals

- Автоматичний failover лідера (рішення: варіант B, LWW по-справжньому знадобиться в M5).
- Vector clocks, siblings, custom merge, client-side resolution.
- CloudWatch, Datadog, Sentry.
- Сповіщення поза Grafana (Telegram, Slack, email).
- Центральний збір логів (Loki, ELK) і візуалізація трасування (Jaeger, Tempo, OpenTelemetry).
- Опційна автоматизація інцидентів (тікети, бекапи в S3, щоденні звіти).
- Rate limiting і квоти (окремий бонус-таск 1).
- Повторний YCSB-бенчмарк (не вимагається; SLO спирається на бенчмарк M3).

Анти-цілі (провал, навіть якщо «працює»):

- Агент може видалити дані без людини, яка свідомо видала токен зі scope `delete`.
- Секрет (сирий токен, пароль) у UserData, шаблоні або repo.
- Значення записів або сирий pk у логах.
- Алерт, який ніколи не спрацьовує на демо, або спрацьовує без причини (шум).
- Метрика, яку не використовує жоден SLI, панель чи алерт.
- Зміна поведінки реплікації M3 (кворуми, порядок логу) без нового тесту.

## Capabilities

### New Capabilities

- `observability`: метрики, збір, дашборд, алерти, SLO/SLI, JSON-логи з trace ID.
- `mcp`: MCP-сервер з 4 tools, мапінг помилок, захист від prompt injection.

### Modified Capabilities

- `access-control`: JWT зі scope на `/tables/*`, токени, ключі.
- `replication`: HLC, LWW, fallback читання.
- `kv-api`: `bearerAuth`, 401/403, `ETag`, `X-Kv-Written-At`, `X-Trace-Id`, `/metrics`, `/sd/targets`.
- `delivery`: стек `kv-monitoring`, CI-образ моніторингу, скрипти, compose.

## Impact

- Код: `src/kv/` (метрики, логи, HLC/LWW, JWT middleware, fallback, `kv.mcp`); `api/openapi.yaml`; `monitoring/`.
- Інфра: новий `infra/monitoring.yaml`, +1 × `t3.small` ≈ $0,026/год, ≈ $0,08 за сесію; разом з M3 ≈ $0,14/год.
- Docs: `docs/adr/0014…0018`, `docs/m4/*`.
- Звʼязок: ADR-0003 (окремий стек), ADR-0010…0013 (кворум, лог, лідер, heartbeat), ADR-0009 (CI/CD).

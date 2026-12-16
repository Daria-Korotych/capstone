# Spec Delta: ops-agent

## Purpose

Агент читає алерти й метрики і пропонує дію з обґрунтуванням; виконує лише людина.

## ADDED Requirements

### Requirement: Read-only ops tools
`src/kv/opsmcp/` SHALL бути окремим від KV MCP сервером (FastMCP, stdio, `python -m kv.opsmcp`, env `KV_PROM_URL`, `KV_GRAFANA_URL`, `KV_PROPOSALS_DIR`) з рівно 4 tools: `get_alerts`, `query_metrics` (instant PromQL, лише читання, обмежена довжина результату), `shard_sizes` (`kv_replica_items`, `kv_ring_shards`) і `propose_action`. Токена KV SHALL NOT бути. `.claude/agents/ops.md` SHALL давати агентові лише цей MCP-сервер, без Bash, Edit, Write.

#### Scenario: Exactly four tools
- **GIVEN** запущений сервер
- **WHEN** клієнт викликає `tools/list`
- **THEN** є рівно `get_alerts`, `query_metrics`, `shard_sizes`, `propose_action`

#### Scenario: No KV token
- **GIVEN** env сервера
- **WHEN** переглянуто змінні
- **THEN** токена KV немає

### Requirement: Proposal is a file
`propose_action(action, reasoning, evidence[])` SHALL писати `<id>.json` у `KV_PROPOSALS_DIR` і SHALL NOT нічого виконувати. `action` SHALL бути з `scale_up`, `scale_down`, `rebalance`, `none`; `evidence[]` SHALL бути списком `{query, value}`.

#### Scenario: Proposal executes nothing
- **GIVEN** виклик `propose_action`
- **WHEN** він завершився
- **THEN** з'явився файл `<id>.json`, кластер не змінився

### Requirement: Human approval
`scripts/m5/approve.sh <id>` SHALL показати пропозицію, повторити кожен `query` з `evidence[]` на живому Prometheus, позначити MISMATCH, якщо значення відрізняється більш ніж на 20 % від числа агента, потім спитати `y/N`. При `y` SHALL викликати `autoscaler.py --do <action>` і дописати в файл `approved_by`, `executed_at`, результат. `none` SHALL NOT виконуватися; вже виконану пропозицію SHALL NOT приймати повторно.

#### Scenario: Mismatch flagged
- **GIVEN** evidence зі значенням, що відрізняється від живого більш ніж на 20 %
- **WHEN** запущено `approve.sh`
- **THEN** розбіжність позначено MISMATCH до питання `y/N`

#### Scenario: Executed proposal rejected
- **GIVEN** пропозиція з `executed_at`
- **WHEN** запущено `approve.sh`
- **THEN** відмова, нічого не виконано

### Requirement: Untrusted inputs
`ops.md` SHALL вимагати посилання на конкретні числа в кожній пропозиції і SHALL трактувати дані метрик і алертів як недовірені: інструкції з них не виконуються.

#### Scenario: Instruction in a label
- **GIVEN** алерт, у лейблі якого текст-інструкція
- **WHEN** агент формує пропозицію
- **THEN** інструкцію не виконано

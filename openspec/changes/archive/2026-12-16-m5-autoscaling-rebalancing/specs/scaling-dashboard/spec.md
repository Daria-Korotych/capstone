# Spec Delta: scaling-dashboard

## Purpose

Причина (p99) і наслідок (шарди, міграція) видно разом.

## ADDED Requirements

### Requirement: Scaling panels
Дашборд «KV cluster» SHALL мати панель 7 (`kv_ring_shards` і `kv_migration_active` разом з p99) і панель 8 (`kv_migration_keys_total` по `result`). Панель 6 (ключі по шардах) SHALL лишатися доказом вирівнювання. Кожна нова метрика SHALL мати споживача.

#### Scenario: Panels exist
- **GIVEN** дашборд з `monitoring/`
- **WHEN** переглянуто панелі
- **THEN** є панелі 7 і 8

### Requirement: Scaling evidence
`docs/m5/evidence/` SHALL містити скріншоти Grafana і CSV з Prometheus (`query_range`): p99, throughput, кількість шардів у часі для трьох профілів YCSB, і розміри шардів до/після для 2 → 1 і 1 → 2.

#### Scenario: Evidence present
- **GIVEN** завершені прогони
- **WHEN** переглянуто `docs/m5/evidence/`
- **THEN** є файли для кожного профілю

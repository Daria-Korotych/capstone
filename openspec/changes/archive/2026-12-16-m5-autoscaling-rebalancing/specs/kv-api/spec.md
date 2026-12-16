# Spec Delta: kv-api

## Purpose

Версія збірки видно на кожному вузлі.

## ADDED Requirements

### Requirement: Version endpoint
Coordinator і кожна репліка SHALL віддавати `GET /version` → `{version: <git sha>, built_at: <ISO>}` без автентифікації; локально `version = dev`. CI SHALL передавати `GIT_SHA` і `BUILD_TIME` як build-args образу.

#### Scenario: Version matches deployed sha
- **GIVEN** задеплоєний образ зібраний з коміту X
- **WHEN** надіслано `GET /version`
- **THEN** `version` дорівнює X

## MODIFIED Requirements

### Requirement: Coordinator reports health and mode
`GET /health` SHALL повертати 200 з `{status, mode, shards, version, ring, migration}`, де `ring` — шарди в кільці, `migration` — стан міграції (`idle`, `running`, `failed`), `mode` — режим, заданий при старті змінною `KV_MODE` (`single` або `sharded`, за замовчуванням `sharded`); автоматичного переходу між режимами немає. `/health` на репліках SHALL також містити `version`.

#### Scenario: Single-node mode
- **GIVEN** coordinator запущено з `KV_MODE=single`
- **WHEN** надіслано `GET /health`
- **THEN** `mode` дорівнює `single`, записи зберігаються і читаються самим coordinator, а реєстрація шардів не впливає на маршрутизацію

#### Scenario: Health carries version
- **GIVEN** працюючий вузол
- **WHEN** надіслано `GET /health`
- **THEN** відповідь містить `version`

#### Scenario: Health carries migration state
- **GIVEN** координатор, у якого остання міграція `failed`
- **WHEN** надіслано `GET /health`
- **THEN** `migration` дорівнює `failed`

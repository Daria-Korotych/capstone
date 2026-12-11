# Spec Delta: kv-api

## Purpose

Контракт M4: автентифікація, версії у заголовках, trace ID, `/metrics` і `/sd/targets`.

## ADDED Requirements

### Requirement: Authorization in the contract
`api/openapi.yaml` SHALL описувати `bearerAuth` (JWT) для всіх операцій `/tables/*` і для кожної з них відповіді `401 {error: "unauthorized", reason}` та `403 {error: "forbidden", missing}`.

#### Scenario: Contract describes 401 and 403
- **GIVEN** `api/openapi.yaml`
- **WHEN** переглянуто операції `/tables/*`
- **THEN** кожна має `bearerAuth`, 401 і 403

### Requirement: Version and trace headers
Відповіді GET, PUT, DELETE запису SHALL мати `ETag` (HLC як рядок); GET SHALL додавати `X-Kv-Written-At` (ISO-час із фізичної частини HLC). Усі операції SHALL приймати і повертати `X-Trace-Id`.

#### Scenario: ETag is the HLC
- **GIVEN** запис, створений PUT
- **WHEN** виконано GET
- **THEN** `ETag` = HLC запису, а `X-Kv-Written-At` = час його фізичної частини

#### Scenario: Trace ID round trip
- **GIVEN** запит з `X-Trace-Id: T`
- **WHEN** координатор відповідає
- **THEN** відповідь має `X-Trace-Id: T`

### Requirement: Metrics and discovery endpoints
Контракт SHALL описувати `GET /metrics` (`text/plain`) і `GET /sd/targets` (масив `{targets: [string], labels: {role, shard, replica}}`). Тест `tests/test_contract.py` SHALL порівнювати шляхи контракту з маршрутами застосунку.

#### Scenario: Contract matches routes
- **GIVEN** реалізований застосунок
- **WHEN** виконано `tests/test_contract.py`
- **THEN** операції контракту збігаються з маршрутами, включно з `/metrics` і `/sd/targets`

#### Scenario: Contract is valid
- **GIVEN** `api/openapi.yaml`
- **WHEN** виконано `openapi-spec-validator`
- **THEN** помилок немає

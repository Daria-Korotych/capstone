# Spec Delta: access-control

## Purpose

Додає автентифікацію й авторизацію запитів до `/tables/*`: JWT зі scope, який перевіряє координатор.

## ADDED Requirements

### Requirement: JWT verification on the coordinator
Координатор SHALL мати middleware перед `/tables/*`, що вимагає `Authorization: Bearer <jwt>`. Перевірка (PyJWT) SHALL охоплювати підпис, `exp` (leeway 30 с), `aud = kv-coordinator`, `iss = kv-operator` і алгоритм строго `EdDSA` (не `none`, не HS*). Координатор SHALL мати лише публічний ключ (параметр стеку `JwtPublicKey`, локально env `KV_JWT_PUBLIC_KEY`). `/health`, `/metrics`, `/sd/targets`, `/shards` (heartbeat) SHALL бути без токена, захищені Security Group. Claims: `iss`, `aud`, `sub`, `scope` (рядок через пробіл), `tables` (список glob-шаблонів, порожньо = усі), `iat`, `exp`.

#### Scenario: Missing token
- **GIVEN** запит до `/tables/*` без `Authorization`
- **WHEN** координатор його обробляє
- **THEN** `401 {error: "unauthorized", reason}`

#### Scenario: Bad token is rejected
- **GIVEN** токен із поганим підписом, простроченим `exp`, чужим `aud` або алгоритмом `none`/HS256
- **WHEN** координатор його обробляє
- **THEN** `401 {error: "unauthorized", reason}`

#### Scenario: Unauthenticated endpoints stay open
- **GIVEN** запит без токена до `/health`, `/metrics`, `/sd/targets`, `/shards`
- **WHEN** координатор його обробляє
- **THEN** відповідь не 401

### Requirement: Scopes and table patterns
Scope SHALL бути `read` (GET/HEAD записів, GET таблиць), `write` (PUT записів), `delete` (DELETE записів), `admin` (POST таблиць). Бракує scope або таблиця не підходить під `tables` SHALL давати `403 {error: "forbidden", missing: "<scope>"}`.

#### Scenario: Read-only token cannot write
- **GIVEN** токен зі scope `read`
- **WHEN** виконано `PUT` запису
- **THEN** `403 {error: "forbidden", missing: "write"}`

#### Scenario: Agent cannot delete
- **GIVEN** токен `agent` (`read write`)
- **WHEN** виконано `DELETE` запису
- **THEN** `403 {error: "forbidden", missing: "delete"}` і запис лишається

#### Scenario: Table outside the pattern
- **GIVEN** токен `agent` з `tables = [agent_*]`
- **WHEN** виконано `PUT` у таблицю `users`
- **THEN** `403`

### Requirement: Tokens and keys
Токени SHALL видаватися `scripts/m4/issue-token.sh <sub> <scopes> <tables> <ttl>` на ноутбуці оператора, підпис Ed25519 (`EdDSA`). Пара ключів SHALL генеруватися `scripts/m4/make-keys.sh` і лежати в `~/.config/kv/jwt-ed25519.pem`, поза repo. Стандартні токени: `agent` = `read write`, таблиці `agent_*`, 1 год; `operator` = `read write delete admin`, усі таблиці, 8 год; `bench` (YCSB, smoke, CI) = `read write admin`, усі таблиці, 8 год. Відкликання SHALL бути лише коротким `exp` (denylist немає). Приватний ключ SHALL NOT бути в repo, UserData чи шаблоні; у CI він лежить у GitHub secret `KV_JWT_PRIVATE_KEY`, публічний — у GitHub variable → параметр стеку.

#### Scenario: No secret in repo
- **GIVEN** repo, `infra/*.yaml` і UserData
- **WHEN** виконано пошук приватного ключа й сирого токена
- **THEN** їх немає

#### Scenario: Agent token lifetime
- **GIVEN** токен `agent`, виданий скриптом
- **WHEN** декодовано claims
- **THEN** `exp − iat` = 1 год

#### Scenario: Smoke checks authorization
- **GIVEN** `scripts/smoke.sh`
- **WHEN** він виконує запити
- **THEN** без токена 401, з `read` на PUT 403

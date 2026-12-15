import stat
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from fastapi.testclient import TestClient

from kv.auth import (
    ADMIN,
    AUDIENCE,
    BAD_CLAIMS,
    BAD_SIGNATURE,
    DELETE,
    ERROR_FORBIDDEN,
    ERROR_UNAUTHORIZED,
    EXPIRED,
    ISSUER,
    LEEWAY_S,
    MISSING_TABLE,
    MISSING_TOKEN,
    READ,
    WRITE,
    load_public_key,
    required_scope,
    verify,
)
from kv.coordinator.app import create_coordinator_app
from kv.obs.logs import TRACE_HEADER
from kv.settings import ROLE_COORDINATOR, Settings, load_settings
from kv.tokens import ALL_TABLES, issue, keygen, main

SINGLE_MODE = "single"
CATALOG_FILE = "c.json"
AGENT_TABLE = "agent_notes"
UPPER_AGENT_TABLE = "AGENT_notes"
OTHER_TABLE = "users"
AGENT_GLOB = "agent_*"
PK = "n1"
ITEM = {"text": "hello"}
AGENT_SCOPES = "read write"
OPERATOR_SCOPES = "read write delete admin"
EMPTY_SCOPE = ""
CREATED, NOT_FOUND = 201, 404
UNAUTHORIZED, FORBIDDEN = 401, 403
EXPIRED_BEYOND_LEEWAY_S = LEEWAY_S + 1
EXPIRED_WITHIN_LEEWAY_S = 10
SHORT_TTL_S = 1
WRONG_AUDIENCE = "someone-else"
WRONG_ISSUER = "mallory"
HMAC_ALG = "HS256"
NONE_ALG = "none"
EDDSA_ALG = "EdDSA"
CLAIM_TTL_S = 60
AGENT, OPERATOR, READER = "agent", "operator", "reader"
REJECTED_GET_SAMPLE = 'kv_requests_total{op="get",status="4xx"} 1.0'
OPEN_GETS = ("/health", "/metrics", "/sd/targets", "/version")
RING_PATH = "/ring"
RING_METHODS = ("GET", "PUT", "POST", "DELETE")
OK = 200
TABLES_PATH = "/tables"
METRICS_PATH = "/metrics"
HEARTBEAT_PATH = "/shards"
HEARTBEAT = {
    "shard_id": "shard-1",
    "replica_id": "r1",
    "url": "http://r1:8081",
    "role": "leader",
    "incarnation": "i1",
    "last_offset": 0,
    "last_ts": 0.0,
}
NON_STRING_SUB = 42
UNLISTED_METHODS = ("PATCH", "OPTIONS", "POST")
EMPTY_TABLES = ""
AUTH_HEADER = "Authorization"
KEY_FILE = "jwt-ed25519.pem"
PRIVATE_MODE = 0o600


def load_private(path) -> Ed25519PrivateKey:
    return load_pem_private_key(path.read_bytes(), password=None)


def item_url(table: str) -> str:
    return f"/tables/{table}/items/{PK}"


def bearer(token: str) -> dict[str, str]:
    return {AUTH_HEADER: f"Bearer {token}"}


def table_def(name: str) -> dict[str, str]:
    return {"name": name, "partition_key": "id"}


@pytest.fixture
def client(tmp_path, public_key_b64, make_token):
    settings = Settings(
        role=ROLE_COORDINATOR,
        mode=SINGLE_MODE,
        catalog_path=tmp_path / CATALOG_FILE,
        jwt_public_key=public_key_b64,
    )
    c = TestClient(create_coordinator_app(settings))
    operator = bearer(make_token(OPERATOR, OPERATOR_SCOPES))
    for name in (AGENT_TABLE, OTHER_TABLE):
        assert c.post(TABLES_PATH, json=table_def(name), headers=operator).status_code == CREATED
    return c


@pytest.fixture
def agent(make_token) -> dict[str, str]:
    return bearer(make_token(AGENT, AGENT_SCOPES, (AGENT_GLOB,)))


def claims(**overrides) -> dict:
    now = int(time.time())
    return {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": AGENT,
        "scope": AGENT_SCOPES,
        "tables": [AGENT_GLOB],
        "iat": now,
        "exp": now + CLAIM_TTL_S,
        **overrides,
    }


def assert_unauthorized(response, reason: str) -> None:
    assert response.status_code == UNAUTHORIZED
    assert response.json() == {"error": ERROR_UNAUTHORIZED, "reason": reason}


def assert_forbidden(response, missing: str) -> None:
    assert response.status_code == FORBIDDEN
    assert response.json() == {"error": ERROR_FORBIDDEN, "missing": missing}


def test_valid_token_scopes(client, agent):
    assert client.get(item_url(AGENT_TABLE), headers=agent).status_code == NOT_FOUND
    assert client.put(item_url(AGENT_TABLE), json=ITEM, headers=agent).status_code == CREATED


def test_missing_token_401(client):
    response = client.get(item_url(AGENT_TABLE))
    assert_unauthorized(response, MISSING_TOKEN)
    assert response.headers[TRACE_HEADER]


def test_rejected_request_is_counted(client):
    client.get(item_url(AGENT_TABLE))
    assert REJECTED_GET_SAMPLE in client.get(METRICS_PATH).text


def test_non_bearer_scheme_401(client, make_token):
    token = make_token(AGENT, AGENT_SCOPES, (AGENT_GLOB,))
    response = client.get(item_url(AGENT_TABLE), headers={AUTH_HEADER: f"Basic {token}"})
    assert_unauthorized(response, MISSING_TOKEN)


def test_expired_beyond_leeway_401(client, make_token):
    issued = int(time.time()) - EXPIRED_BEYOND_LEEWAY_S - SHORT_TTL_S
    token = make_token(AGENT, AGENT_SCOPES, (AGENT_GLOB,), SHORT_TTL_S, now=issued)
    assert_unauthorized(client.get(item_url(AGENT_TABLE), headers=bearer(token)), EXPIRED)


def test_expired_within_leeway_ok(client, make_token):
    issued = int(time.time()) - EXPIRED_WITHIN_LEEWAY_S - SHORT_TTL_S
    token = make_token(AGENT, AGENT_SCOPES, (AGENT_GLOB,), SHORT_TTL_S, now=issued)
    assert client.get(item_url(AGENT_TABLE), headers=bearer(token)).status_code == NOT_FOUND


def forged_tokens(signing_key, public_key_b64) -> dict[str, tuple[str, str]]:
    stranger = Ed25519PrivateKey.generate()
    return {
        "alg none": (jwt.encode(claims(), None, algorithm=NONE_ALG), BAD_SIGNATURE),
        # The attacker knows the public key: it must not work as an HMAC secret.
        "hs256 with public key": (
            jwt.encode(claims(), public_key_b64.encode(), algorithm=HMAC_ALG),
            BAD_SIGNATURE,
        ),
        "other ed25519 key": (
            issue(stranger, AGENT, AGENT_SCOPES, (AGENT_GLOB,), CLAIM_TTL_S),
            BAD_SIGNATURE,
        ),
        "garbage": ("not.a.jwt", BAD_SIGNATURE),
        "wrong aud": (
            jwt.encode(claims(aud=WRONG_AUDIENCE), signing_key, algorithm=EDDSA_ALG),
            BAD_CLAIMS,
        ),
        "wrong iss": (
            jwt.encode(claims(iss=WRONG_ISSUER), signing_key, algorithm=EDDSA_ALG),
            BAD_CLAIMS,
        ),
        "no tables claim": (
            jwt.encode(
                {k: v for k, v in claims().items() if k != "tables"},
                signing_key,
                algorithm=EDDSA_ALG,
            ),
            BAD_CLAIMS,
        ),
        "non-string sub": (
            jwt.encode(claims(sub=NON_STRING_SUB), signing_key, algorithm=EDDSA_ALG),
            BAD_CLAIMS,
        ),
        "no exp": (
            jwt.encode(
                {k: v for k, v in claims().items() if k != "exp"}, signing_key, algorithm=EDDSA_ALG
            ),
            BAD_CLAIMS,
        ),
    }


def test_rejects_forged_tokens(client, signing_key, public_key_b64):
    for name, (token, reason) in forged_tokens(signing_key, public_key_b64).items():
        response = client.put(item_url(AGENT_TABLE), json=ITEM, headers=bearer(token))
        assert response.status_code == UNAUTHORIZED, name
        assert response.json()["reason"] == reason, name


def test_agent_cannot_delete(client, agent):
    assert_forbidden(client.delete(item_url(AGENT_TABLE), headers=agent), DELETE)


def test_agent_cannot_create_tables(client, agent):
    assert_forbidden(client.post(TABLES_PATH, json=table_def(AGENT_TABLE), headers=agent), ADMIN)


def test_read_token_cannot_write(client, make_token):
    reader = bearer(make_token(READER, READ))
    assert_forbidden(client.put(item_url(OTHER_TABLE), json=ITEM, headers=reader), WRITE)


def test_empty_scope_cannot_read(client, make_token):
    nobody = bearer(make_token(READER, EMPTY_SCOPE))
    assert_forbidden(client.get(item_url(OTHER_TABLE), headers=nobody), READ)


def test_unlisted_methods_need_admin(client, agent):
    for method in UNLISTED_METHODS:
        response = client.request(method, item_url(AGENT_TABLE), headers=agent)
        assert_forbidden(response, ADMIN)


def test_agent_cannot_read_other_table_definition(client, agent):
    assert_forbidden(client.get(f"{TABLES_PATH}/{OTHER_TABLE}", headers=agent), MISSING_TABLE)


def test_table_glob_case_sensitive(client, agent):
    for table in (UPPER_AGENT_TABLE, OTHER_TABLE):
        response = client.put(item_url(table), json=ITEM, headers=agent)
        assert_forbidden(response, MISSING_TABLE)
    assert client.put(item_url(AGENT_TABLE), json=ITEM, headers=agent).status_code == CREATED


def test_head_forbidden_has_no_body(client, agent):
    response = client.head(item_url(OTHER_TABLE), headers=agent)
    assert response.status_code == FORBIDDEN
    assert response.content == b""


def test_ring_needs_admin_scope():
    for method in RING_METHODS:
        assert required_scope(method, RING_PATH) == ADMIN, method


def test_ring_is_protected(client, agent, make_token):
    assert client.get(RING_PATH).status_code == UNAUTHORIZED
    assert_forbidden(client.get(RING_PATH, headers=agent), ADMIN)
    operator = bearer(make_token(OPERATOR, OPERATOR_SCOPES))
    assert client.get(RING_PATH, headers=operator).status_code == OK


def test_open_endpoints_without_token(client):
    for path in OPEN_GETS:
        assert client.get(path).status_code != UNAUTHORIZED, path
    assert client.post(HEARTBEAT_PATH, json=HEARTBEAT).status_code == CREATED


def test_coordinator_requires_public_key():
    with pytest.raises(ValueError, match="KV_JWT_PUBLIC_KEY"):
        load_settings({"KV_ROLE": ROLE_COORDINATOR})


def test_shard_needs_no_public_key():
    assert load_settings({"KV_ROLE": "shard"}).jwt_public_key is None


def test_keygen_is_private_and_never_overwrites(tmp_path):
    path = tmp_path / KEY_FILE
    line = keygen(path)
    assert stat.S_IMODE(path.stat().st_mode) == PRIVATE_MODE
    assert verify(
        issue(load_private(path), AGENT, AGENT_SCOPES, (AGENT_GLOB,), CLAIM_TTL_S),
        load_public_key(line),
    ).scopes == frozenset(AGENT_SCOPES.split())
    with pytest.raises(FileExistsError):
        keygen(path)


def cli_args(path, tables: str) -> list[str]:
    return [
        "--key", str(path), "--sub", AGENT, "--scopes", AGENT_SCOPES,
        "--tables", tables, "--ttl", str(CLAIM_TTL_S),
    ]  # fmt: skip


def test_cli_refuses_empty_tables_and_maps_star_to_all(tmp_path, capsys):
    path = tmp_path / KEY_FILE
    public = load_public_key(keygen(path))
    with pytest.raises(SystemExit):
        main(cli_args(path, EMPTY_TABLES))
    capsys.readouterr()
    main(cli_args(path, ALL_TABLES))
    assert verify(capsys.readouterr().out.strip(), public).tables == ()

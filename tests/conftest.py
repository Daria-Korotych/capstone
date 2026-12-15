import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from kv.tokens import issue, public_key_line

# Throwaway keys live only in memory: no key material is ever written to disk by the tests.
TOKEN_TTL_S = 3600


@pytest.fixture(scope="session")
def signing_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


@pytest.fixture(scope="session")
def public_key_b64(signing_key) -> str:
    return public_key_line(signing_key.public_key())


@pytest.fixture
def make_token(signing_key):
    def make(
        sub: str, scopes: str, tables: tuple[str, ...] = (), ttl_s: int = TOKEN_TTL_S, now=None
    ):
        return issue(signing_key, sub, scopes, tables, ttl_s, now=now)

    return make

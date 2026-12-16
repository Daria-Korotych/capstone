import pytest
from cluster import SHARD_IDS, Cluster, started
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from kv.tokens import issue, public_key_line

# Throwaway keys live only in memory: no key material is ever written to disk by the tests.
TOKEN_TTL_S = 3600
ONE_SHARD = SHARD_IDS[:1]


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


@pytest.fixture
async def cluster(tmp_path):
    c = Cluster(tmp_path)
    await started(c)
    yield c
    await c.close()


@pytest.fixture
async def cluster_one_shard(tmp_path):
    """The ring holds shard-1 only, while shard-2's replicas heartbeat as well."""
    c = Cluster(tmp_path)
    await started(c, ring_shards=ONE_SHARD)
    yield c
    await c.close()

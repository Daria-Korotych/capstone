"""Issuer side of ADR-0018: runs on the operator's laptop or in CI, never on the coordinator.

python -m kv.tokens --key PATH --sub S --scopes "read write" --tables "agent_*" --ttl 3600
python -m kv.tokens --key PATH --sub S --scopes "read write admin" --tables "*" --ttl 3600
python -m kv.tokens keygen --key PATH    # writes PATH (mode 600) and PATH.pub
"""

import argparse
import base64
import os
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
)

from kv.auth import ALGORITHMS, AUDIENCE, ISSUER

KEYGEN = "keygen"
PRIVATE_KEY_MODE = 0o600
PUBLIC_KEY_MODE = 0o644
PUBLIC_SUFFIX = ".pub"
# The CLI wants "*" for all tables, so a forgotten or empty argument never grants everything.
ALL_TABLES = "*"


def issue(
    key: Ed25519PrivateKey,
    sub: str,
    scopes: str,
    tables: Sequence[str],
    ttl_s: int,
    now: int | None = None,
) -> str:
    iat = int(time.time()) if now is None else now
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": sub,
        "scope": scopes,
        "tables": list(tables),
        "iat": iat,
        "exp": iat + ttl_s,
    }
    return jwt.encode(claims, key, algorithm=ALGORITHMS[0])


def public_key_line(key: Ed25519PublicKey) -> str:
    """The KV_JWT_PUBLIC_KEY value: one base64 line, since env files cannot carry a PEM."""
    der = key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(der).decode()


def _write_new(path: Path, data: bytes, mode: int) -> None:
    # O_EXCL: never overwrite an existing key; the mode applies at creation, so no readable window.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def keygen(path: Path) -> str:
    public_path = path.with_name(path.name + PUBLIC_SUFFIX)
    if path.exists() or public_path.exists():
        raise FileExistsError(f"refusing to overwrite {path} or {public_path}")
    key = Ed25519PrivateKey.generate()
    private_pem = key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    public_pem = key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    _write_new(path, private_pem, PRIVATE_KEY_MODE)
    _write_new(public_path, public_pem, PUBLIC_KEY_MODE)
    return public_key_line(key.public_key())


def main(argv: Sequence[str]) -> int:
    if argv[:1] == [KEYGEN]:
        parser = argparse.ArgumentParser(prog="python -m kv.tokens keygen")
        parser.add_argument("--key", type=Path, required=True)
        try:
            print(keygen(parser.parse_args(argv[1:]).key))
        except FileExistsError as e:
            parser.exit(1, f"{e}\n")
        return 0
    parser = argparse.ArgumentParser(prog="python -m kv.tokens")
    parser.add_argument("--key", type=Path, required=True, help="Ed25519 private key, PEM")
    parser.add_argument("--sub", required=True)
    parser.add_argument("--scopes", required=True, help='space-separated, e.g. "read write"')
    parser.add_argument(
        "--tables", required=True, help=f'space-separated globs; "{ALL_TABLES}" = all tables'
    )
    parser.add_argument("--ttl", type=int, required=True, help="seconds")
    args = parser.parse_args(argv)
    tables = args.tables.split()
    if not tables:
        parser.error(f'--tables is empty: pass globs, or "{ALL_TABLES}" for all tables')
    key = load_pem_private_key(args.key.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        parser.error(f"{args.key} is not an Ed25519 private key")
    # The claim's own encoding of "all tables" is an empty list (spec R7).
    print(issue(key, args.sub, args.scopes, [] if ALL_TABLES in tables else tables, args.ttl))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Coordinator side of ADR-0018: verify Ed25519 JWTs with the public key only."""

import base64
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_der_public_key
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

ISSUER = "kv-operator"
AUDIENCE = "kv-coordinator"
LEEWAY_S = 30
# Pinned: the token header must never choose the algorithm (alg none, HS256 with the public key).
ALGORITHMS = ["EdDSA"]
REQUIRED_CLAIMS = ["iss", "aud", "sub", "iat", "exp"]
READ, WRITE, DELETE, ADMIN = "read", "write", "delete", "admin"
GET, HEAD, PUT, DELETE_METHOD = "GET", "HEAD", "PUT", "DELETE"
READ_METHODS = frozenset({GET, HEAD})
RING_PREFIX = "/ring"
PROTECTED_PREFIXES = ("/tables", RING_PREFIX)
ITEM_PATH_RE = re.compile(r"^/tables/[^/]+/items/")
BEARER = "bearer"
AUTH_HEADER = "Authorization"
UNAUTHORIZED, FORBIDDEN = 401, 403
ERROR_UNAUTHORIZED, ERROR_FORBIDDEN = "unauthorized", "forbidden"
MISSING_TOKEN, BAD_SIGNATURE, EXPIRED, BAD_CLAIMS = (
    "missing_token",
    "bad_signature",
    "expired",
    "bad_claims",
)
MISSING_TABLE = "table"
TABLE_SEGMENT = 2  # "/tables/<table>/..." split on "/"


@dataclass(frozen=True)
class Principal:
    sub: str
    scopes: frozenset[str]
    tables: tuple[str, ...]


class AuthError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def load_public_key(b64: str) -> Ed25519PublicKey:
    """`b64` is the body line of the public PEM: DER SubjectPublicKeyInfo, base64."""
    key = load_der_public_key(base64.b64decode(b64, validate=True))
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("KV_JWT_PUBLIC_KEY must be an Ed25519 public key")
    return key


def verify(token: str, key: Ed25519PublicKey) -> Principal:
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=ALGORITHMS,
            audience=AUDIENCE,
            issuer=ISSUER,
            leeway=LEEWAY_S,
            options={"require": REQUIRED_CLAIMS},
        )
    except jwt.ExpiredSignatureError:
        raise AuthError(EXPIRED) from None
    except (jwt.DecodeError, jwt.InvalidAlgorithmError):
        # Bad signature (a DecodeError), disallowed alg, or not a JWT at all.
        raise AuthError(BAD_SIGNATURE) from None
    except jwt.InvalidTokenError:
        # Signed by us but a claim is wrong: aud, iss, sub type, iat, nbf, a missing claim.
        raise AuthError(BAD_CLAIMS) from None
    scope, tables = claims.get("scope"), claims.get("tables")
    valid_tables = isinstance(tables, list) and all(isinstance(t, str) for t in tables)
    if not isinstance(scope, str) or not valid_tables:
        raise AuthError(BAD_CLAIMS)
    return Principal(claims["sub"], frozenset(scope.split()), tuple(tables))


def required_scope(method: str, path: str) -> str:
    """Anything not listed needs admin: unknown methods are denied by default."""
    if path.startswith(RING_PREFIX):
        return ADMIN
    if method in READ_METHODS:
        return READ
    if ITEM_PATH_RE.match(path):
        if method == PUT:
            return WRITE
        if method == DELETE_METHOD:
            return DELETE
    return ADMIN


def table_allowed(p: Principal, table: str) -> bool:
    """Empty `tables` means all tables; globs match the whole name, case-sensitively."""
    return not p.tables or any(fnmatchcase(table, pattern) for pattern in p.tables)


def _deny(request: Request, status: int, body: dict[str, str]) -> Response:
    if request.method == HEAD:
        return Response(status_code=status)
    return JSONResponse(body, status_code=status)


def install_auth_middleware(app: FastAPI, key: Ed25519PublicKey) -> None:
    """Guards /tables and /ring; install before the trace middleware so it wraps this."""

    @app.middleware("http")
    async def authorize(request: Request, call_next):
        path = request.scope["path"]  # decoded, exactly what the router matches
        if not path.startswith(PROTECTED_PREFIXES):
            return await call_next(request)
        scheme, _, token = request.headers.get(AUTH_HEADER, "").partition(" ")
        try:
            if scheme.lower() != BEARER or not token.strip():
                raise AuthError(MISSING_TOKEN)
            principal = verify(token.strip(), key)
        except AuthError as e:
            return _deny(request, UNAUTHORIZED, {"error": ERROR_UNAUTHORIZED, "reason": e.reason})
        scope = required_scope(request.method, path)
        if scope not in principal.scopes:
            return _deny(request, FORBIDDEN, {"error": ERROR_FORBIDDEN, "missing": scope})
        segments = path.split("/")
        if len(segments) > TABLE_SEGMENT and not table_allowed(principal, segments[TABLE_SEGMENT]):
            return _deny(request, FORBIDDEN, {"error": ERROR_FORBIDDEN, "missing": MISSING_TABLE})
        return await call_next(request)

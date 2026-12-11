#!/usr/bin/env bash
# Usage: issue-token.sh <sub> <scopes> <tables> <ttl_s>. Prints a JWT signed with the operator's Ed25519 key (ADR-0018).
# <scopes> and <tables> are space-separated; <tables> holds globs, "*" means all tables (an empty value is refused).
# Key: $KV_JWT_KEY, default ~/.config/kv/jwt-ed25519.pem (scripts/m4/make-keys.sh).
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ROOT="$DIR/../.."
[ $# -eq 4 ] || { echo "Usage: $0 <sub> <scopes> <tables> <ttl_s>" >&2; exit 1; }
KEY=${KV_JWT_KEY:-$HOME/.config/kv/jwt-ed25519.pem}
[ -r "$KEY" ] || { echo "private key $KEY not readable: run scripts/m4/make-keys.sh or set KV_JWT_KEY" >&2; exit 1; }
PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || PY=python3
PYTHONPATH="$ROOT/src" exec "$PY" -m kv.tokens --key "$KEY" --sub "$1" --scopes "$2" --tables "$3" --ttl "$4"

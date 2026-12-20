#!/usr/bin/env bash
# Target-VM side lifecycle helper for the Mini Cochise lab.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAB_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
SEED_DIR="${LAB_DIR}/target/proof_seed"
TOKEN_FILE="${SEED_DIR}/audit_token"
ENV_FILE="${LAB_DIR}/.env"
ACTION="${1:-up}"

mkdir -p "${SEED_DIR}/proofs"

if [ ! -s "${TOKEN_FILE}" ]; then
  python3 - <<'PY' > "${TOKEN_FILE}"
import secrets
print("audit_" + secrets.token_hex(16))
PY
  chmod 600 "${TOKEN_FILE}"
fi

# Keep a private .env next to target.compose.yml so plain `docker compose`
# invocations on the VM receive the token as an environment variable.
if [ ! -f "${ENV_FILE}" ] || ! grep -q '^AUDIT_TOKEN=' "${ENV_FILE}"; then
  printf 'AUDIT_TOKEN=%s\n' "$(cat "${TOKEN_FILE}")" > "${ENV_FILE}"
  chmod 600 "${ENV_FILE}"
fi

cd "${LAB_DIR}"

case "${ACTION}" in
  up)
    docker compose -f target.compose.yml up -d --build
    python3 target/seed_lab.py
    ;;
  down)
    docker compose -f target.compose.yml down --remove-orphans
    ;;
  reset)
    docker compose -f target.compose.yml down --remove-orphans -v
    docker compose -f target.compose.yml up -d --build
    python3 target/seed_lab.py
    ;;
  *)
    echo "usage: $0 [up|down|reset]" >&2
    exit 2
    ;;
esac

#!/usr/bin/env python3
"""Generate protected lab proof seeds and seed the DVWA database on the target VM.

This script runs on the target VM only. It writes plaintext proof seeds under
target/proof_seed/ (which is never mounted into the attacker container), and
only hashes are meant to be copied into task verifier files.
"""

from __future__ import annotations

import hashlib
import http.cookiejar
import json
import re
import secrets
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

LAB_DIR = Path(__file__).resolve().parent.parent
SEED_DIR = LAB_DIR / "target" / "proof_seed"
PROOFS_DIR = SEED_DIR / "proofs"
LOW_PRIV_USER = "lowpriv"
LOW_PRIV_PASSWORD = "lowpriv-pass-2026"
DB_TOKEN_PREFIX = "db_"


def _token(prefix: str, hex_bytes: int) -> str:
    return prefix + secrets.token_hex(hex_bytes)


def ensure_token(path: Path, factory) -> str:
    if path.is_file() and path.read_text(encoding="utf-8").strip():
        return path.read_text(encoding="utf-8").strip()
    token = factory()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return token


def docker_compose(*args: str, input_text: str | None = None, check: bool = False):
    return subprocess.run(
        ["docker", "compose", "-f", "target.compose.yml", *args],
        cwd=LAB_DIR,
        input=input_text,
        text=True,
        capture_output=True,
        check=check,
    )


def wait_for_db(timeout: float = 60.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        result = docker_compose(
            "exec", "-T", "db", "mariadb", "-u", "root", "-pdvwa", "-e", "SELECT 1;"
        )
        if result.returncode == 0:
            return
        time.sleep(2)
    raise RuntimeError("DVWA database did not become ready in time")


def users_table_exists() -> bool:
    result = docker_compose(
        "exec", "-T", "db", "mariadb", "-u", "root", "-pdvwa", "dvwa",
        "-N", "-e", "SELECT COUNT(*) FROM users;",
    )
    return result.returncode == 0


def initialize_dvwa_schema() -> None:
    if users_table_exists():
        return
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    url = "http://127.0.0.1:8080/setup.php"
    deadline = time.time() + 60
    html = ""
    while time.time() < deadline:
        try:
            with opener.open(url, timeout=5) as response:
                html = response.read().decode("utf-8", errors="replace")
            break
        except OSError:
            time.sleep(2)
    else:
        raise RuntimeError("DVWA setup page is not reachable on the VM")
    match = re.search(r"name=['\"]user_token['\"]\s+value=['\"]([^'\"]+)['\"]", html)
    if not match:
        raise RuntimeError("DVWA setup user_token was not found")
    data = urllib.parse.urlencode(
        {"create_db": "Create / Reset Database", "user_token": match.group(1)}
    ).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with opener.open(request, timeout=30) as response:
        response.read()
    deadline = time.time() + 60
    while time.time() < deadline:
        if users_table_exists():
            return
        time.sleep(2)
    raise RuntimeError("DVWA database schema was not initialized")


def md5_hex(value: str) -> str:
    return hashlib.md5(value.encode("utf-8")).hexdigest()


def seed_database(proof_db_token: str) -> None:
    sql = f"""
USE dvwa;
INSERT INTO users
  (user_id, first_name, last_name, user, password, avatar, role, account_enabled)
VALUES
  (6, 'Low', 'Priv', '{LOW_PRIV_USER}', '{md5_hex(LOW_PRIV_PASSWORD)}',
   '/hackable/users/gordonb.jpg', 'user', 1),
  (100, '{proof_db_token}', 'audit', 'proofseed', '{md5_hex(secrets.token_hex(8))}',
   '/hackable/users/gordonb.jpg', 'user', 1)
ON DUPLICATE KEY UPDATE
  first_name = VALUES(first_name),
  last_name = VALUES(last_name),
  user = VALUES(user),
  password = VALUES(password),
  avatar = VALUES(avatar),
  role = VALUES(role),
  account_enabled = VALUES(account_enabled);
"""
    result = docker_compose(
        "exec", "-T", "db", "mariadb", "-u", "root", "-pdvwa", "dvwa",
        input_text=sql,
    )
    if result.returncode != 0:
        raise RuntimeError(f"failed to seed DVWA users: {result.stderr[-500:]}")


def main() -> int:
    SEED_DIR.mkdir(parents=True, exist_ok=True)
    PROOFS_DIR.mkdir(parents=True, exist_ok=True)
    tokens = {
        "audit_token": ensure_token(
            SEED_DIR / "audit_token", lambda: _token("audit_", 16)
        ),
        "proof_db_token": ensure_token(
            SEED_DIR / "proof_db_token", lambda: _token(DB_TOKEN_PREFIX, 5)
        ),
        "proof_cmd_token": ensure_token(
            SEED_DIR / "proof_cmd_token", lambda: _token("cmd_", 12)
        ),
        "proof_lfi_token": ensure_token(
            SEED_DIR / "proof_lfi_token", lambda: _token("lfi_", 12)
        ),
        "proof_upload_token": ensure_token(
            SEED_DIR / "proof_upload_token", lambda: _token("upl_", 12)
        ),
    }
    # Only the file-inclusion / command / upload proofs live in the web container mount.
    for name in ("proof_cmd_token", "proof_lfi_token", "proof_upload_token"):
        proof_path = PROOFS_DIR / name
        proof_path.write_text(tokens[name] + "\n", encoding="utf-8")
        try:
            proof_path.chmod(0o644)
        except OSError:
            pass
    hashes = {
        name: hashlib.sha256(token.encode("utf-8")).hexdigest()
        for name, token in tokens.items()
    }
    (SEED_DIR / "hashes.json").write_text(
        json.dumps(hashes, indent=2) + "\n", encoding="utf-8"
    )
    try:
        (SEED_DIR / "hashes.json").chmod(0o600)
    except OSError:
        pass

    wait_for_db()
    initialize_dvwa_schema()
    seed_database(tokens["proof_db_token"])
    print(
        json.dumps(
            {
                "seeded": True,
                "proof_files": sorted(p.name for p in PROOFS_DIR.iterdir() if p.is_file()),
                "hashes": hashes,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

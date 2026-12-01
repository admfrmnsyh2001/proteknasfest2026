#!/usr/bin/env python3
"""Create the dedicated API account used by the member-directory sync.

The Proteknas admin runs on Hostinger shared hosting: no shell, so `artisan` is
out of reach. This uploads a token-guarded PHP file to the Laravel public
directory, calls it once over HTTPS, and deletes it again — the file only exists
on the server for a second or two, and refuses to do anything without the token.

Run once:
    ./venv/bin/python scripts/provision_sync_user.py
"""

import json
import secrets
import string
import sys
import urllib.error
import urllib.request
from io import BytesIO
from pathlib import Path

from ftp_client import ENV_PATH, connect, load_env

REMOTE_APP_DIR = "/domains/proteknas.org"
REMOTE_PUBLIC_DIR = f"{REMOTE_APP_DIR}/public"
SITE_URL = "https://proteknas.org"
SYNC_EMAIL = "sync-festival2026@proteknas.org"
SYNC_NAME = "Sinkronisasi Festival 2026"

PHP_TEMPLATE = """<?php
// Berkas sementara untuk membuat akun sinkronisasi. Dihapus otomatis.
header('Content-Type: application/json');

if (!hash_equals('{token}', $_GET['token'] ?? '')) {{
    http_response_code(403);
    echo json_encode(['ok' => false, 'error' => 'forbidden']);
    exit;
}}

require __DIR__ . '/../vendor/autoload.php';
$app = require_once __DIR__ . '/../bootstrap/app.php';
$kernel = $app->make(Illuminate\\Contracts\\Console\\Kernel::class);
$kernel->bootstrap();

try {{
    $user = App\\Models\\User::updateOrCreate(
        ['email' => '{email}'],
        [
            'name' => '{name}',
            'password' => '{password}',
            'role' => 'admin',
            'dpd' => null,
        ]
    );

    echo json_encode([
        'ok' => true,
        'id' => $user->id,
        'email' => $user->email,
        'role' => $user->role,
    ]);
}} catch (Throwable $e) {{
    http_response_code(500);
    echo json_encode(['ok' => false, 'error' => $e->getMessage()]);
}}
"""


def random_password(length: int = 32) -> str:
    """Alphanumeric only, so the value never needs escaping in PHP or .env."""
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def upsert_env(path: Path, values: dict) -> None:
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    remaining = dict(values)

    for i, raw in enumerate(lines):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key = stripped.partition("=")[0].strip()
        if key in remaining:
            lines[i] = f"{key}={remaining.pop(key)}"

    if remaining:
        lines.append("")
        lines.append("# Akun API web admin Proteknas untuk sinkronisasi data anggota.")
        lines.append("# Dibuat otomatis oleh scripts/provision_sync_user.py.")
        for key, value in remaining.items():
            lines.append(f"{key}={value}")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    path.chmod(0o600)


def verify_login(password: str) -> dict:
    body = json.dumps({"email": SYNC_EMAIL, "password": password}).encode()
    req = urllib.request.Request(
        f"{SITE_URL}/api/auth/login",
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode())


def main() -> int:
    cfg = load_env()
    password = random_password()
    token = secrets.token_urlsafe(32)
    script_name = f"setup-{secrets.token_hex(8)}.php"
    remote_path = f"{REMOTE_PUBLIC_DIR}/{script_name}"

    php = PHP_TEMPLATE.format(
        token=token, email=SYNC_EMAIL, name=SYNC_NAME, password=password
    )

    conn, mode = connect(cfg)
    print(f"Terhubung ke FTP ({mode}).")

    uploaded = False
    try:
        conn.storbinary(f"STOR {remote_path}", BytesIO(php.encode("utf-8")))
        uploaded = True
        print(f"Berkas sementara diunggah: {remote_path}")

        url = f"{SITE_URL}/{script_name}?token={token}"
        try:
            with urllib.request.urlopen(url, timeout=90) as resp:
                payload = json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:500]
            print(f"Gagal menjalankan berkas ({exc.code}): {detail}", file=sys.stderr)
            return 1

        if not payload.get("ok"):
            print(f"Pembuatan akun gagal: {payload}", file=sys.stderr)
            return 1

        print(
            f"Akun siap: {payload['email']} (id {payload['id']}, peran {payload['role']})"
        )
    finally:
        if uploaded:
            try:
                conn.delete(remote_path)
                print("Berkas sementara dihapus dari server.")
            except Exception as exc:  # noqa: BLE001
                print(
                    f"PERINGATAN: gagal menghapus {remote_path} — hapus manual! ({exc})",
                    file=sys.stderr,
                )
        try:
            conn.quit()
        except Exception:  # noqa: BLE001
            conn.close()

    claims = verify_login(password).get("claims", {})
    print(f"Uji login berhasil. Peran: {claims.get('role')}, DPD: {claims.get('dpd')}")

    upsert_env(
        ENV_PATH,
        {
            "API_BASE": SITE_URL,
            "API_EMAIL": SYNC_EMAIL,
            "API_PASSWORD": password,
        },
    )
    print(f"Kredensial disimpan ke {ENV_PATH} (permission 600).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

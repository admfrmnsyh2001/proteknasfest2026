#!/usr/bin/env python3
"""Refresh the member directory used as the reference for member registration.

Logs in to the Proteknas admin API with the dedicated sync account, downloads the
member export, and writes data/members.json. The running Flask app notices the
new file on its own — no restart needed.

The old file is only replaced once the new one has been fetched and sanity
checked, so a failed run leaves registration working on the last good data.

    ./venv/bin/python scripts/sync_members.py [--force] [--dry-run]
"""

import argparse
import json
import logging
import os
import socket
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from openpyxl import load_workbook

from ftp_client import API_KEYS, load_env

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
MEMBERS_JSON = DATA_DIR / "members.json"
PREVIOUS_JSON = DATA_DIR / "members.previous.json"
STATE_PATH = DATA_DIR / "members_sync.json"
LOG_PATH = DATA_DIR / "sync.log"
JAKARTA_TZ = ZoneInfo("Asia/Jakarta")

# Columns are matched by heading, not position, so the export can grow new
# columns without breaking the sync.
COLUMN_MAP = {
    "No": "nomor_anggota",
    "Full Name": "nama_lengkap",
    "DPD": "dpd",
    "Business Name": "perusahaan",
    "Business Address": "alamat",
    "City": "kota",
    "Phone WA": "no_hp",
    "Email": "email",
    "Valid To": "valid_to",
}
# Deliberately not imported: Identity No (nomor KTP) and Residential Address.
# The festival app never uses them, so they should not sit on this server.

REQUIRED_COLUMNS = {"No", "Full Name", "DPD"}
MIN_ROWS = 20
# A healthy export should not suddenly lose a large share of its members; that
# usually means a truncated download or a half-finished change upstream.
SHRINK_TOLERANCE = 0.6

log = logging.getLogger("sync_members")


def setup_logging(verbose: bool) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")

    file_handler = logging.FileHandler(LOG_PATH, encoding="utf-8")
    file_handler.setFormatter(fmt)
    log.addHandler(file_handler)

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(fmt)
    log.addHandler(stream)

    log.setLevel(logging.DEBUG if verbose else logging.INFO)


def check_source(cfg: dict) -> str:
    """Refuse anything but the live site over HTTPS, and record where we landed.

    The member directory must come from the production admin on Hostinger. A
    plain-HTTP or local address would mean a development database — or traffic
    someone else can tamper with — so the run stops instead of quietly importing
    the wrong data. The resolved address goes into the log as proof per run.
    """
    parts = urllib.parse.urlsplit(cfg["API_BASE"])
    host = parts.hostname or ""

    if parts.scheme != "https":
        raise RuntimeError(
            f"API_BASE harus memakai https, bukan '{parts.scheme}': {cfg['API_BASE']}"
        )

    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        raise RuntimeError(
            f"API_BASE menunjuk ke server lokal ({host}). "
            "Data anggota harus diambil dari server live Hostinger."
        )

    try:
        addresses = sorted({info[4][0] for info in socket.getaddrinfo(host, 443)})
    except socket.gaierror as exc:
        raise RuntimeError(f"Alamat {host} tidak dapat diterjemahkan: {exc}") from exc

    log.info("Sumber data: %s (%s) — server live.", cfg["API_BASE"], ", ".join(addresses))
    return host


def api_login(cfg: dict) -> str:
    payload = json.dumps(
        {"email": cfg["API_EMAIL"], "password": cfg["API_PASSWORD"]}
    ).encode()
    req = urllib.request.Request(
        f"{cfg['API_BASE']}/api/auth/login",
        data=payload,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        body = json.loads(resp.read().decode())

    token = body.get("token")
    if not token:
        raise RuntimeError("Respons login tidak memuat token.")

    claims = body.get("claims") or {}
    if claims.get("dpd"):
        raise RuntimeError(
            f"Akun sync terikat pada DPD {claims['dpd']}, "
            "sehingga hanya melihat sebagian anggota."
        )
    log.info("Login berhasil sebagai %s (peran %s).", cfg["API_EMAIL"], claims.get("role"))
    return token


def download_export(cfg: dict, token: str) -> bytes:
    req = urllib.request.Request(
        f"{cfg['API_BASE']}/api/member/-/download",
        headers={"Authorization": f"Bearer {token}", "Accept": "*/*"},
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        data = resp.read()
    log.info("Berkas anggota diunduh (%s byte).", f"{len(data):,}")
    return data


def parse_export(raw: bytes) -> list:
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
        tmp.write(raw)
        tmp_path = Path(tmp.name)

    try:
        wb = load_workbook(tmp_path, data_only=True, read_only=True)
        rows = list(wb.active.iter_rows(values_only=True))
        wb.close()
    finally:
        tmp_path.unlink(missing_ok=True)

    if not rows:
        raise RuntimeError("Berkas anggota kosong.")

    headings = [str(h).strip() if h is not None else "" for h in rows[0]]
    missing = REQUIRED_COLUMNS - set(headings)
    if missing:
        raise RuntimeError(
            f"Kolom wajib tidak ditemukan pada berkas: {', '.join(sorted(missing))}"
        )

    index = {
        headings.index(heading): field
        for heading, field in COLUMN_MAP.items()
        if heading in headings
    }

    members = []
    for row in rows[1:]:
        member = {field: "" for field in COLUMN_MAP.values()}
        for position, field in index.items():
            value = row[position] if position < len(row) else None
            if isinstance(value, datetime):
                value = value.date().isoformat()
            member[field] = str(value).strip() if value is not None else ""

        if not member["nama_lengkap"]:
            continue
        member["dpd"] = member["dpd"].upper().replace(" ", "")
        members.append(member)

    return members


def previous_count() -> int:
    if not MEMBERS_JSON.exists():
        return 0
    try:
        payload = json.loads(MEMBERS_JSON.read_text(encoding="utf-8"))
        return len(payload.get("members", []))
    except (json.JSONDecodeError, OSError):
        return 0


def check_sane(members: list, force: bool) -> None:
    if len(members) < MIN_ROWS:
        raise RuntimeError(
            f"Hanya {len(members)} anggota terbaca (minimal {MIN_ROWS}). "
            "Data lama dipertahankan."
        )

    before = previous_count()
    if before and len(members) < before * SHRINK_TOLERANCE:
        message = (
            f"Jumlah anggota turun drastis: {before} menjadi {len(members)}. "
            "Data lama dipertahankan."
        )
        if not force:
            raise RuntimeError(message + " Jalankan dengan --force bila memang benar.")
        log.warning("%s Dilanjutkan karena --force.", message)


def write_atomic(members: list, source: str) -> None:
    """Swap in the new file only once it is fully written to disk."""
    payload = {
        "synced_at": datetime.now(JAKARTA_TZ).isoformat(timespec="seconds"),
        "source": source,
        "count": len(members),
        "members": members,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=1)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=DATA_DIR, prefix=".members-", suffix=".json")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())

        if MEMBERS_JSON.exists():
            PREVIOUS_JSON.write_bytes(MEMBERS_JSON.read_bytes())
            PREVIOUS_JSON.chmod(0o640)

        tmp_path.replace(MEMBERS_JSON)
        MEMBERS_JSON.chmod(0o640)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def write_state(status: str, count: int = 0, error: str = "", source: str = "") -> None:
    state = {
        "status": status,
        "finished_at": datetime.now(JAKARTA_TZ).isoformat(timespec="seconds"),
        "count": count,
        "source": source,
    }
    if error:
        state["error"] = error
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--force",
        action="store_true",
        help="lanjutkan meski jumlah anggota menyusut drastis",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="ambil dan periksa data, tetapi jangan menimpa berkas",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    setup_logging(args.verbose)
    source = ""

    try:
        cfg = load_env(required=API_KEYS)
        source = cfg["API_BASE"]
        check_source(cfg)
        token = api_login(cfg)
        members = parse_export(download_export(cfg, token))
        log.info("%s anggota terbaca dari berkas.", len(members))
        check_sane(members, args.force)

        if args.dry_run:
            log.info("Uji coba: berkas tidak ditimpa.")
            return 0

        write_atomic(members, cfg["API_BASE"])
        write_state("ok", len(members), source=cfg["API_BASE"])
        log.info("Selesai. %s ditulis dengan %s anggota.", MEMBERS_JSON.name, len(members))
        return 0

    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        message = f"HTTP {exc.code} dari {exc.url}: {detail}"
    except Exception as exc:  # noqa: BLE001 - every failure must be logged, not crash
        message = str(exc) or exc.__class__.__name__

    log.error("Sinkronisasi gagal: %s", message)
    log.error("Data anggota yang lama tetap dipakai.")
    try:
        write_state("gagal", previous_count(), message, source)
    except OSError:
        pass
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

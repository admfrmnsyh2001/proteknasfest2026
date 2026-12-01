#!/usr/bin/env python3
"""Shared FTP helpers for the Proteknas member-directory sync."""

import ftplib
import os
import socket
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = BASE_DIR / ".env.sync"

FTP_KEYS = ("FTP_HOST", "FTP_USER", "FTP_PASSWORD")
API_KEYS = ("API_BASE", "API_EMAIL", "API_PASSWORD")


def load_env(path: Path = ENV_PATH, required=FTP_KEYS) -> dict:
    """Read KEY=VALUE pairs from the credentials file, falling back to os.environ.

    Each caller declares only the keys it actually needs, so the sync job keeps
    running even if the FTP credentials are later rotated or removed.
    """
    cfg = {}
    if path.exists():
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            cfg[key] = value

    for key in (*FTP_KEYS, *API_KEYS, "FTP_PORT", "FTP_TLS"):
        if os.environ.get(key):
            cfg[key] = os.environ[key]

    missing = [k for k in required if not cfg.get(k)]
    if missing:
        raise SystemExit(
            f"Kredensial belum lengkap di {path}: {', '.join(missing)} masih kosong."
        )
    return cfg


class ReusingFTP_TLS(ftplib.FTP_TLS):
    """FTP_TLS that reuses the control TLS session for data connections.

    Many hosts (Hostinger included) run vsftpd/ProFTPD with `require_ssl_reuse`,
    which rejects data transfers that negotiate a fresh TLS session.
    """

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.sock.context.wrap_socket(
                conn, server_hostname=self.host, session=self.sock.session
            )
        return conn, size


def connect(cfg: dict, timeout: int = 30):
    """Connect and log in, preferring explicit FTPS and falling back to plain FTP.

    Returns (connection, mode) where mode is "FTPS" or "FTP".
    """
    host = cfg["FTP_HOST"].strip()
    for scheme in ("ftp://", "ftps://", "sftp://"):
        if host.lower().startswith(scheme):
            host = host[len(scheme) :]
    host = host.rstrip("/").split("/")[0]

    user = cfg["FTP_USER"]
    password = cfg["FTP_PASSWORD"]
    port = int(cfg.get("FTP_PORT") or 21)

    errors = (*ftplib.all_errors, OSError)
    tls_error = None

    if cfg.get("FTP_TLS", "").lower() not in ("0", "no", "false", "off"):
        try:
            ftps = ReusingFTP_TLS(timeout=timeout)
            ftps.connect(host, port)
            ftps.login(user, password)
            ftps.prot_p()
            ftps.set_pasv(True)
            return ftps, "FTPS"
        except errors as exc:
            tls_error = exc

    try:
        ftp = ftplib.FTP(timeout=timeout)
        ftp.connect(host, port)
        ftp.login(user, password)
        ftp.set_pasv(True)
        return ftp, "FTP"
    except errors as exc:
        detail = f"FTP: {exc}"
        if tls_error is not None:
            detail += f" | FTPS: {tls_error}"
        raise SystemExit(f"Gagal login ke {host}:{port} — {detail}") from exc


def listdir(conn, path: str):
    """List a directory as [(name, is_dir, size)], using MLSD when available."""
    entries = []
    try:
        for name, facts in conn.mlsd(path):
            if name in (".", ".."):
                continue
            kind = facts.get("type", "")
            if kind in ("cdir", "pdir"):
                continue
            size = int(facts.get("size") or 0)
            entries.append((name, kind == "dir", size))
        return entries
    except (ftplib.error_perm, ftplib.error_proto, UnicodeDecodeError):
        pass

    lines = []
    conn.retrlines(f"LIST {path}", lines.append)
    for line in lines:
        parts = line.split(maxsplit=8)
        if len(parts) < 9:
            continue
        perms, size, name = parts[0], parts[4], parts[8]
        if name in (".", ".."):
            continue
        entries.append((name, perms.startswith("d"), int(size) if size.isdigit() else 0))
    return entries

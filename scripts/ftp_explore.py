#!/usr/bin/env python3
"""Inspect the Hostinger FTP account to locate the member-directory data source.

Usage:
    ./venv/bin/python scripts/ftp_explore.py [start_path] [--depth N]
"""

import sys
from pathlib import PurePosixPath

from ftp_client import connect, listdir, load_env

DATA_EXT = {".xlsx", ".xls", ".csv", ".json", ".sql", ".sqlite", ".db", ".txt"}
CONFIG_NAMES = {
    "wp-config.php",
    "config.php",
    "configuration.php",
    "database.php",
    "db.php",
    "koneksi.php",
    "config.inc.php",
    ".env",
}
SKIP_DIRS = {
    "node_modules",
    "vendor",
    ".git",
    "cache",
    "wp-includes",
    "wp-admin",
    ".trash",
    "logs",
}

MAX_ENTRIES_PER_DIR = 60


def walk(conn, path: str, depth: int, max_depth: int, findings: dict):
    try:
        entries = listdir(conn, path)
    except Exception as exc:  # noqa: BLE001 - surface and keep exploring
        print(f"{'  ' * depth}[tidak bisa dibaca] {path} ({exc})")
        return

    entries.sort(key=lambda e: (not e[1], e[0].lower()))
    shown = entries[:MAX_ENTRIES_PER_DIR]

    for name, is_dir, size in shown:
        child = str(PurePosixPath(path) / name)
        indent = "  " * depth
        if is_dir:
            print(f"{indent}{name}/")
            if depth < max_depth and name.lower() not in SKIP_DIRS:
                walk(conn, child, depth + 1, max_depth, findings)
        else:
            print(f"{indent}{name}  ({size:,} B)")
            lower = name.lower()
            suffix = PurePosixPath(lower).suffix
            if suffix in DATA_EXT:
                findings["data"].append((child, size))
            if lower in CONFIG_NAMES:
                findings["config"].append((child, size))

    if len(entries) > MAX_ENTRIES_PER_DIR:
        print(f"{'  ' * depth}... dan {len(entries) - MAX_ENTRIES_PER_DIR} entri lain")


def main():
    args = [a for a in sys.argv[1:]]
    max_depth = 3
    if "--depth" in args:
        i = args.index("--depth")
        max_depth = int(args[i + 1])
        del args[i : i + 2]
    start = args[0] if args else None

    cfg = load_env()
    conn, mode = connect(cfg)
    print(f"Terhubung sebagai {cfg['FTP_USER']} ({mode})")
    try:
        print(f"Server: {conn.getwelcome()}")
    except Exception:  # noqa: BLE001
        pass

    root = start or conn.pwd()
    print(f"\nMenjelajah dari: {root} (kedalaman {max_depth})\n")

    findings = {"data": [], "config": []}
    walk(conn, root, 0, max_depth, findings)

    print("\n" + "=" * 60)
    print("KANDIDAT FILE DATA (xlsx/csv/json/sql):")
    for path, size in sorted(findings["data"], key=lambda x: -x[1])[:40]:
        print(f"  {size:>12,} B  {path}")
    if not findings["data"]:
        print("  (tidak ada)")

    print("\nFILE KONFIGURASI DATABASE (petunjuk kredensial MySQL):")
    for path, _ in findings["config"]:
        print(f"  {path}")
    if not findings["config"]:
        print("  (tidak ada)")

    try:
        conn.quit()
    except Exception:  # noqa: BLE001
        conn.close()


if __name__ == "__main__":
    main()

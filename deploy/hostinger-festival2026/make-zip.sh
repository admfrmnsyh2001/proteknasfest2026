#!/usr/bin/env bash
# Buat zip siap upload ke Hostinger
set -euo pipefail
cd "$(dirname "$0")"
rm -f festival2026-hostinger-proxy.zip
zip -r festival2026-hostinger-proxy.zip index.php .htaccess README.txt
echo "Created: $(pwd)/festival2026-hostinger-proxy.zip"

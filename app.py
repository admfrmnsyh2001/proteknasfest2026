#!/usr/bin/env python3
"""Proteknas Festival 2026 — Online Registration"""

import hmac
import io
import json
import mimetypes
import os
import sqlite3
import threading
import time
import uuid
from datetime import datetime
from functools import wraps
from html import escape as html_escape
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import (
    Flask,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from openpyxl import load_workbook
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Image as RLImage,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename
from werkzeug.middleware.proxy_fix import ProxyFix
from PIL import Image, ImageOps

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "static" / "uploads"
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "registrations.db"
MEMBERS_JSON = DATA_DIR / "members.json"
MEMBERS_XLSX_FALLBACK = BASE_DIR / "kontak-anggota-proteknas-20260817.xlsx"
MEMBERS_SYNC_STATE = DATA_DIR / "members_sync.json"
BANNER_PATH = BASE_DIR / "static" / "banner.jpg"
JAKARTA_TZ = ZoneInfo("Asia/Jakarta")
APP_PREFIX = os.environ.get("APP_PREFIX", "/festival2026").rstrip("/") or ""

UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "proteknas-fest-2026-secret-key")
# Phone camera photos are often large; raise Werkzeug/Flask body & form limits
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024  # 32 MB
app.config["MAX_FORM_MEMORY_SIZE"] = 32 * 1024 * 1024
app.config["MAX_FORM_PARTS"] = 1000
app.config["APPLICATION_ROOT"] = APP_PREFIX or "/"
app.config["PREFERRED_URL_SCHEME"] = "https"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
# Secure cookies when served via HTTPS reverse proxy (proteknas.org)
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("SESSION_COOKIE_SECURE", "0") == "1"
# VMS REST API key (header: X-API-Key). Override in production via env.
VMS_API_KEY = os.environ.get("VMS_API_KEY", "proteknas-vms-2026")
# Existing public JSON endpoints that must stay open (registration form).
API_PUBLIC_ENDPOINTS = frozenset({"api_cari_member"})
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}


class PrefixMiddleware:
    """Serve app under /festival2026 while keeping direct :9090 access working."""

    def __init__(self, wsgi_app, prefix: str):
        self.app = wsgi_app
        self.prefix = prefix.rstrip("/")

    def __call__(self, environ, start_response):
        qs = environ.get("QUERY_STRING") or ""
        # Hostinger PHP proxy historically glued QUERY_STRING onto a path that
        # already had "?...". Flatten so filters (and PDF export) stay valid.
        if "?" in qs:
            environ["QUERY_STRING"] = qs.split("?", 1)[0]

        if not self.prefix:
            return self.app(environ, start_response)

        path = environ.get("PATH_INFO", "") or "/"
        # Honor reverse-proxy forwarded prefix if present
        forwarded = (environ.get("HTTP_X_FORWARDED_PREFIX") or "").rstrip("/")
        if forwarded and not path.startswith(self.prefix):
            environ["SCRIPT_NAME"] = forwarded
            return self.app(environ, start_response)

        if path == self.prefix or path.startswith(self.prefix + "/"):
            environ["SCRIPT_NAME"] = self.prefix
            new_path = path[len(self.prefix) :] or "/"
            environ["PATH_INFO"] = new_path
        return self.app(environ, start_response)


# Trust Hostinger / reverse-proxy HTTPS headers
app.wsgi_app = PrefixMiddleware(app.wsgi_app, APP_PREFIX)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

# Admin users: email/username -> password hash
ADMIN_USERS = {
    "admin@proteknas.org": generate_password_hash("Proteknas180324"),
    "sponsor": generate_password_hash("proteknasfest26"),
}

DPD_OPTIONS = [
    ("BALI", "DPD Bali"),
    ("BANTEN", "DPD Banten"),
    ("JABAR", "DPD Jabar"),
    ("JABODETABEK", "DPD Jabodetabek"),
    ("JAMBI", "DPD Jambi"),
    ("JATENGDIY", "DPD Jateng DIY"),
    ("JATIM", "DPD Jatim"),
    ("KEPRI", "DPD Kepri"),
    ("LAMPUNGBENGKULU", "DPD Lampung Bengkulu"),
    ("RIAU", "DPD Riau"),
    ("SULAMPAPUA", "DPD Sulampapua"),
    ("SULTRA", "DPD Sultra"),
    ("SUMBAR", "DPD Sumbar"),
    ("SUMSELBABEL", "DPD Sumsel Babel"),
    ("SUMUTACEH", "DPD Sumut Aceh"),
    # Sebagian anggota terdaftar tanpa DPD di database pusat; tanpa pilihan ini
    # mereka tidak bisa menemukan datanya sendiri saat mendaftar.
    ("NON", "Non DPD"),
]

TECH_OPTIONS = [
    "CCTV",
    "Access Control",
    "Alarm System",
    "PABX",
    "Networking",
    "Fire Alarm",
    "Video Wall",
    "Lainnya",
]

NONMEMBER_KEHADIRAN = [
    "28-29 Agustus 2026",
    "28 Agustus 2026",
    "29 Agustus 2026",
]

MEMBER_KEHADIRAN = [
    "28-29 Agustus 2026 (Tidak Menginap)",
    "28-29 Agustus 2026 (Menginap)",
    "28 Agustus 2026",
    "29 Agustus 2026",
]

VALID_JENIS = {"member", "non-member"}
VALID_DPD = {code for code, _ in DPD_OPTIONS}
VALID_KEHADIRAN = set(MEMBER_KEHADIRAN + NONMEMBER_KEHADIRAN)
REGISTRATION_PASS_1_DAY = "1 hari"
REGISTRATION_PASS_2_DAY = "2 hari"
VALID_REGISTRATION_PASS = {REGISTRATION_PASS_1_DAY, REGISTRATION_PASS_2_DAY}
PDF_FONT_REGULAR = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
PDF_FONT_BOLD = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
_PDF_FONTS_REGISTERED = False


def now_jakarta() -> datetime:
    """Current time in Asia/Jakarta (GMT+7)."""
    return datetime.now(JAKARTA_TZ)


def now_jakarta_str() -> str:
    """Store timestamps as Jakarta local time with WIB label."""
    return now_jakarta().strftime("%Y-%m-%d %H:%M:%S WIB")


def to_jakarta_display(value) -> str:
    """Normalize any stored timestamp to Jakarta display: YYYY-MM-DD HH:MM:SS WIB."""
    if value is None:
        return "-"
    text = str(value).strip()
    if not text:
        return "-"

    # Already in target storage format
    if text.endswith(" WIB"):
        core = text[:-4].strip()
        try:
            dt = datetime.strptime(core, "%Y-%m-%d %H:%M:%S")
            return dt.strftime("%Y-%m-%d %H:%M:%S WIB")
        except ValueError:
            return text

    dt = None
    candidates = [
        text,
        text.replace("Z", "+00:00"),
    ]
    for cand in candidates:
        try:
            dt = datetime.fromisoformat(cand)
            break
        except ValueError:
            continue

    if dt is None:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M"):
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue

    if dt is None:
        return text

    # Naive timestamps from early version were server UTC
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo("UTC"))
    return dt.astimezone(JAKARTA_TZ).strftime("%Y-%m-%d %H:%M:%S WIB")


def migrate_created_at_to_jakarta():
    """Rewrite legacy created_at values into Jakarta (WIB) format."""
    with get_db() as conn:
        rows = conn.execute("SELECT id, created_at FROM participants").fetchall()
        for row in rows:
            new_val = to_jakarta_display(row["created_at"])
            if new_val != row["created_at"]:
                conn.execute(
                    "UPDATE participants SET created_at = ? WHERE id = ?",
                    (new_val, row["id"]),
                )
        conn.commit()


def derive_registration_pass(kehadiran: str) -> str:
    """Map form kehadiran choice to VMS registration_pass (1 hari / 2 hari)."""
    choice = (kehadiran or "").strip()
    if not choice:
        return REGISTRATION_PASS_2_DAY
    if choice == "28 Agustus 2026" or choice == "29 Agustus 2026":
        return REGISTRATION_PASS_1_DAY
    if "28-29" in choice:
        return REGISTRATION_PASS_2_DAY
    return REGISTRATION_PASS_2_DAY


def resolve_registration_pass(kehadiran: str, form_pass: str | None = None) -> str:
    """Prefer explicit form value; otherwise derive from kehadiran."""
    value = (form_pass or "").strip()
    if value in VALID_REGISTRATION_PASS:
        return value
    return derive_registration_pass(kehadiran)


def migrate_registration_pass():
    """Add registration_pass column and backfill from kehadiran."""
    with get_db() as conn:
        cols = {
            row[1] for row in conn.execute("PRAGMA table_info(participants)").fetchall()
        }
        if "registration_pass" not in cols:
            conn.execute(
                "ALTER TABLE participants ADD COLUMN registration_pass TEXT "
                "NOT NULL DEFAULT '2 hari'"
            )
        rows = conn.execute("SELECT id, kehadiran FROM participants").fetchall()
        for row in rows:
            conn.execute(
                "UPDATE participants SET registration_pass = ? WHERE id = ?",
                (derive_registration_pass(row["kehadiran"]), row["id"]),
            )
        conn.commit()


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def normalize_name(value: str) -> str:
    return " ".join((value or "").upper().split())


def normalize_email(value: str) -> str:
    return (value or "").strip().lower()


def normalize_phone(value: str) -> str:
    """Normalize ID phone numbers for duplicate comparison."""
    digits = "".join(ch for ch in (value or "") if ch.isdigit())
    if digits.startswith("62") and len(digits) >= 10:
        digits = "0" + digits[2:]
    elif digits.startswith("8") and len(digits) >= 9:
        digits = "0" + digits
    # drop leading zeros duplication like 00...
    while len(digits) > 1 and digits.startswith("00"):
        digits = digits[1:]
    return digits


def find_duplicate_registration(nama: str, email: str, no_hp: str, exclude_id=None):
    """
    Return (field, existing_row) if nama / email / phone already registered.
    Checks each field independently to prevent duplicate submissions.
    """
    nama_n = normalize_name(nama)
    email_n = normalize_email(email)
    phone_n = normalize_phone(no_hp)

    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, nama_lengkap, email, no_hp FROM participants"
        ).fetchall()

    for row in rows:
        if exclude_id is not None and row["id"] == exclude_id:
            continue
        if nama_n and normalize_name(row["nama_lengkap"]) == nama_n:
            return "nama", row
        if email_n and normalize_email(row["email"]) == email_n:
            return "email", row
        if phone_n and normalize_phone(row["no_hp"]) == phone_n:
            return "telepon", row
    return None, None


def duplicate_warning(field: str) -> str:
    labels = {
        "nama": "Nama lengkap",
        "email": "Email",
        "telepon": "Nomor HP/WhatsApp",
    }
    label = labels.get(field, "Data")
    return (
        f"{label} sudah terdaftar. "
        "Anda tidak perlu mengisi form lagi. "
        "Jika ini bukan Anda, periksa kembali data yang diisi."
    )


def init_db():
    with get_db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS participants (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                jenis TEXT NOT NULL,
                dpd TEXT,
                nomor_member TEXT,
                nama_lengkap TEXT NOT NULL,
                perusahaan TEXT,
                alamat TEXT,
                kota TEXT,
                no_hp TEXT NOT NULL,
                email TEXT NOT NULL,
                kehadiran TEXT NOT NULL,
                registration_pass TEXT NOT NULL DEFAULT '2 hari',
                teknologi TEXT NOT NULL,
                teknologi_lainnya TEXT,
                foto_selfie TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()


# Where the loaded file says it came from. Filled in while parsing, so the admin
# screen can report the origin of the data actually in use rather than the origin
# of the most recent sync attempt, which may have failed.
_json_meta = {"source": "", "synced_at": ""}

MEMBER_FIELDS = (
    "nomor_anggota",
    "nama_lengkap",
    "dpd",
    "perusahaan",
    "alamat",
    "kota",
    "no_hp",
    "email",
)


def members_source():
    """Synced directory wins; the bundled workbook is the fallback."""
    if MEMBERS_JSON.exists():
        return MEMBERS_JSON
    if MEMBERS_XLSX_FALLBACK.exists():
        return MEMBERS_XLSX_FALLBACK
    return None


def load_members_json(path):
    """Read the directory produced by scripts/sync_members.py."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    _json_meta.update(
        source=payload.get("source", ""), synced_at=payload.get("synced_at", "")
    )
    members = []
    for row in payload.get("members", []):
        member = {field: str(row.get(field) or "").strip() for field in MEMBER_FIELDS}
        if not member["nama_lengkap"]:
            continue
        member["dpd"] = member["dpd"].upper().replace(" ", "")
        members.append(member)
    return members


def load_members_xlsx(path):
    """Load member directory from Excel workbook."""
    members = []
    wb = load_workbook(path, data_only=True)
    ws = wb.active
    for i, row in enumerate(ws.iter_rows(values_only=True)):
        if i < 4:
            continue
        if not row or not row[2]:
            continue
        dpd = (row[3] or "").strip().upper().replace(" ", "")
        members.append(
            {
                "nomor_anggota": str(row[1] or "").strip(),
                "nama_lengkap": str(row[2] or "").strip(),
                "dpd": dpd,
                "perusahaan": str(row[4] or "").strip(),
                "alamat": str(row[5] or "").strip(),
                "kota": str(row[7] or "").strip(),
                "no_hp": str(row[8] or "").strip(),
                "email": str(row[9] or "").strip() if row[9] else "",
            }
        )
    return members


def load_members(path=None):
    path = path or members_source()
    if path is None or not path.exists():
        return []
    if path.suffix == ".json":
        return load_members_json(path)
    return load_members_xlsx(path)


_members_lock = threading.Lock()
_members_cache = {"path": None, "mtime": 0.0, "data": [], "checked_at": 0.0}
# Re-stat the file at most this often, so a finished sync is picked up without a
# restart while a burst of lookups still costs one stat() at most.
MEMBERS_STAT_INTERVAL = 5.0


def get_members():
    """Return the member directory, reloading whenever the source file changes."""
    now = time.monotonic()
    with _members_lock:
        if _members_cache["path"] and now - _members_cache["checked_at"] < MEMBERS_STAT_INTERVAL:
            return _members_cache["data"]
        _members_cache["checked_at"] = now

        path = members_source()
        if path is None:
            return _members_cache["data"]

        mtime = path.stat().st_mtime
        if path == _members_cache["path"] and mtime == _members_cache["mtime"]:
            return _members_cache["data"]

        try:
            data = load_members(path)
        except Exception as exc:  # noqa: BLE001 - a bad file must not break lookup
            app.logger.warning("Gagal memuat %s: %s", path, exc)
            return _members_cache["data"]

        _members_cache.update(path=path, mtime=mtime, data=data)
        return data


def members_status():
    """Summary of the member directory for the admin screen."""
    members = get_members()
    path = _members_cache["path"]
    updated_at = ""
    if _members_cache["mtime"]:
        updated_at = datetime.fromtimestamp(_members_cache["mtime"], JAKARTA_TZ).strftime(
            "%d-%m-%Y %H:%M WIB"
        )

    state = {}
    if MEMBERS_SYNC_STATE.exists():
        try:
            state = json.loads(MEMBERS_SYNC_STATE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            state = {}

    return {
        "total": len(members),
        "source": path.name if path else None,
        "is_synced": path == MEMBERS_JSON if path else False,
        "updated_at": updated_at,
        "last_status": state.get("status"),
        "last_attempt_at": to_jakarta_display(state.get("finished_at") or ""),
        "last_error": state.get("error", ""),
        "source_url": _json_meta["source"] if path == MEMBERS_JSON else "",
    }


get_members()


def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


# Face-recognition selfie targets:
# - ~1024px long edge keeps face detail for embedding (ArcFace/InsightFace ~112px face crop)
# - avoid upscaling small images
# - adaptive JPEG quality to land around 120–250 KB
FR_MAX_EDGE = 1024
FR_MIN_EDGE = 480
FR_TARGET_BYTES = 220 * 1024
FR_QUALITY_START = 88
FR_QUALITY_MIN = 70


def _prepare_fr_image(img: Image.Image) -> Image.Image:
    """Normalize orientation/color and resize for face-recognition enrollment."""
    img = ImageOps.exif_transpose(img)
    if img.mode != "RGB":
        img = img.convert("RGB")

    w, h = img.size
    long_edge = max(w, h)

    # Downscale large phone photos; never upscale (hurts FR quality)
    if long_edge > FR_MAX_EDGE:
        scale = FR_MAX_EDGE / float(long_edge)
        new_size = (max(1, int(w * scale)), max(1, int(h * scale)))
        img = img.resize(new_size, Image.Resampling.LANCZOS)

    return img


def _encode_fr_jpeg(img: Image.Image) -> bytes:
    """Encode JPEG with adaptive quality to hit a small but FR-usable size."""
    quality = FR_QUALITY_START
    best = b""
    while quality >= FR_QUALITY_MIN:
        buf = io.BytesIO()
        img.save(
            buf,
            format="JPEG",
            quality=quality,
            optimize=True,
            progressive=True,
            subsampling=2,  # 4:2:0 — fine for FR at ~1K edge
        )
        data = buf.getvalue()
        best = data
        if len(data) <= FR_TARGET_BYTES:
            break
        quality -= 6
    return best


def save_selfie(file_storage):
    """Save selfie optimized for face-recognition template extraction."""
    if not file_storage or not file_storage.filename:
        return None
    if not allowed_file(file_storage.filename):
        return None

    name = f"{uuid.uuid4().hex}.jpg"
    path = UPLOAD_DIR / name
    try:
        img = Image.open(file_storage.stream)
        img = _prepare_fr_image(img)
        data = _encode_fr_jpeg(img)
        path.write_bytes(data)
    except Exception:
        try:
            file_storage.stream.seek(0)
        except Exception:
            pass
        file_storage.save(path)
    return name


@app.errorhandler(413)
def request_entity_too_large(_error):
    return (
        "<h2>Ukuran file terlalu besar</h2>"
        "<p>Maksimal upload 32 MB. Silakan kompres foto selfie atau ambil ulang dengan resolusi lebih rendah, lalu coba lagi.</p>"
        '<p><a href="javascript:history.back()">Kembali</a></p>',
        413,
    )


def selected_teknologi():
    """Read the checked technologies, whichever field name they arrive under.

    The checkboxes are named "teknologi[]" because the Hostinger PHP proxy
    rebuilds form data from $_POST, and PHP keeps only the last value of a
    repeated plain name — which silently reduced every multi-pick to one entry.
    With the suffix, PHP keeps an array and forwards the values as a repeated
    plain "teknologi", which is what arrives here through the proxy. Direct
    requests that bypass the proxy still carry the suffix, so both are accepted.
    """
    return request.form.getlist("teknologi[]") or request.form.getlist("teknologi")


def parse_teknologi():
    selected = selected_teknologi()
    lainnya = (request.form.get("teknologi_lainnya") or "").strip()
    if "Lainnya" in selected and not lainnya:
        return None, None, "Isian 'Lainnya' wajib diisi jika dipilih."
    if not selected:
        return None, None, "Pilih minimal satu teknologi yang diminati."
    return selected, lainnya, None


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("admin_user"):
            return redirect(url_for("login"))
        return view(*args, **kwargs)

    return wrapped


def api_key_required(view):
    """Require X-API-Key header for VMS / protected API endpoints."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        provided = request.headers.get("X-API-Key", "")
        if not VMS_API_KEY or not hmac.compare_digest(provided, VMS_API_KEY):
            return jsonify({"error": "Unauthorized"}), 401
        return view(*args, **kwargs)

    return wrapped


@app.before_request
def enforce_api_key_for_api_routes():
    """Protect all /api/* except known public registration helpers."""
    if not request.path.startswith("/api/"):
        return None
    endpoint = request.endpoint or ""
    if endpoint in API_PUBLIC_ENDPOINTS:
        return None
    # Unmatched /api/* still requires a key (defense in depth for future routes)
    if endpoint.startswith("api_") or request.path.startswith("/api/"):
        provided = request.headers.get("X-API-Key", "")
        if not VMS_API_KEY or not hmac.compare_digest(provided, VMS_API_KEY):
            return jsonify({"error": "Unauthorized"}), 401
    return None


def visitor_photo_url(participant_id: int) -> str:
    return url_for("api_visitor_photo", visitor_id=participant_id, _external=True)


def participant_to_visitor(row) -> dict:
    """Map participants row to VMS visitor JSON payload."""
    registration_pass = row["registration_pass"] if "registration_pass" in row.keys() else ""
    if not registration_pass:
        registration_pass = derive_registration_pass(row["kehadiran"] if "kehadiran" in row.keys() else "")
    return {
        "id": row["id"],
        "name": row["nama_lengkap"],
        "company": row["perusahaan"] or "",
        "photo_url": visitor_photo_url(row["id"]),
        "is_member": row["jenis"] == "member",
        "registration_pass": registration_pass,
    }


@app.context_processor
def inject_globals():
    return {
        "year": 2026,
        "app_root": (request.script_root or APP_PREFIX or ""),
    }


@app.template_filter("tech_label")
def tech_label(value, lainnya=None):
    try:
        items = json.loads(value) if isinstance(value, str) else list(value or [])
    except (TypeError, json.JSONDecodeError):
        items = [str(value)] if value else []
    if lainnya and "Lainnya" in items:
        items = [f"Lainnya: {lainnya}" if i == "Lainnya" else i for i in items]
    return ", ".join(items)


@app.template_filter("jakarta_time")
def jakarta_time_filter(value):
    return to_jakarta_display(value)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("admin_user"):
        return redirect(url_for("admin"))
    error = None
    if request.method == "POST":
        username = (request.form.get("akses") or request.form.get("username") or "").strip()
        password = request.form.get("kunci") or request.form.get("password") or ""
        pw_hash = ADMIN_USERS.get(username)
        if pw_hash and check_password_hash(pw_hash, password):
            session["admin_user"] = username
            return redirect(url_for("admin"))
        error = "Email/username atau password salah."
    return render_template("login.html", error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


def parse_request_filters():
    """Read jenis / DPD / kehadiran from the query string, ignoring invalid values."""
    return sanitize_filters(
        {
            "jenis": (request.args.get("jenis") or "").strip(),
            "dpd": (request.args.get("dpd") or "").strip().upper().replace(" ", ""),
            "kehadiran": (request.args.get("kehadiran") or "").strip(),
        }
    )


def sanitize_filters(filters=None):
    filters = filters or {}
    jenis = (filters.get("jenis") or "").strip()
    dpd = (filters.get("dpd") or "").strip().upper().replace(" ", "")
    kehadiran = (filters.get("kehadiran") or "").strip()
    if jenis not in VALID_JENIS:
        jenis = ""
    if dpd not in VALID_DPD:
        dpd = ""
    if kehadiran not in VALID_KEHADIRAN:
        kehadiran = ""
    return {"jenis": jenis, "dpd": dpd, "kehadiran": kehadiran}


def filter_summary(filters):
    parts = []
    if filters.get("jenis") == "member":
        parts.append("Jenis: Member")
    elif filters.get("jenis") == "non-member":
        parts.append("Jenis: Non-Member")
    if filters.get("dpd"):
        label = dict(DPD_OPTIONS).get(filters["dpd"], filters["dpd"])
        parts.append(f"DPD: {label}")
    if filters.get("kehadiran"):
        parts.append(f"Kehadiran: {filters['kehadiran']}")
    return " | ".join(parts) if parts else "Semua peserta"


def ensure_pdf_fonts():
    global _PDF_FONTS_REGISTERED
    if _PDF_FONTS_REGISTERED:
        return True
    if not PDF_FONT_REGULAR.exists():
        return False
    pdfmetrics.registerFont(TTFont("DejaVu", str(PDF_FONT_REGULAR)))
    bold = PDF_FONT_BOLD if PDF_FONT_BOLD.exists() else PDF_FONT_REGULAR
    pdfmetrics.registerFont(TTFont("DejaVu-Bold", str(bold)))
    _PDF_FONTS_REGISTERED = True
    return True


def pdf_font(bold=False):
    if ensure_pdf_fonts():
        return "DejaVu-Bold" if bold else "DejaVu"
    return "Helvetica-Bold" if bold else "Helvetica"


def pdf_cell(text, style):
    safe = html_escape(str(text if text not in (None, "") else "-")).replace("\n", "<br/>")
    return Paragraph(safe, style)


@app.route("/admin")
@login_required
def admin():
    filters = parse_request_filters()
    rows, total_all = query_participants(filters, order="DESC")
    kehadiran_filter_options = list(
        dict.fromkeys(MEMBER_KEHADIRAN + NONMEMBER_KEHADIRAN)
    )
    export_args = {key: value for key, value in filters.items() if value}
    return render_template(
        "admin.html",
        participants=rows,
        user=session.get("admin_user"),
        filters=filters,
        export_args=export_args,
        total_all=total_all,
        dpd_options=DPD_OPTIONS,
        kehadiran_filter_options=kehadiran_filter_options,
        members_info=members_status(),
    )


def query_participants(filters=None, order="DESC"):
    """Fetch participants with optional jenis / DPD / kehadiran filters."""
    filters = sanitize_filters(filters)
    jenis = filters["jenis"]
    dpd = filters["dpd"]
    kehadiran = filters["kehadiran"]

    clauses = []
    params = []
    if jenis in VALID_JENIS:
        clauses.append("jenis = ?")
        params.append(jenis)
    if dpd:
        clauses.append("dpd = ?")
        params.append(dpd)
    if kehadiran:
        clauses.append("kehadiran = ?")
        params.append(kehadiran)

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sort = "DESC" if order.upper() == "DESC" else "ASC"

    with get_db() as conn:
        total_all = conn.execute("SELECT COUNT(*) FROM participants").fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM participants {where} ORDER BY created_at {sort}",
            params,
        ).fetchall()
    return rows, total_all


@app.route("/admin/export")
@login_required
def export_pdf():
    filters = parse_request_filters()
    rows, _ = query_participants(filters, order="ASC")

    page_w, _page_h = landscape(A4)
    left = 8 * mm
    right = 8 * mm
    usable = page_w - left - right

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=landscape(A4),
        leftMargin=left,
        rightMargin=right,
        topMargin=8 * mm,
        bottomMargin=10 * mm,
    )
    styles = getSampleStyleSheet()
    font_reg = pdf_font(False)
    font_bold = pdf_font(True)
    title_style = ParagraphStyle(
        "TitleCenter",
        parent=styles["Heading2"],
        fontName=font_bold,
        alignment=TA_CENTER,
        fontSize=13,
        spaceAfter=4,
        textColor=colors.HexColor("#0a3d6e"),
    )
    meta_style = ParagraphStyle(
        "meta",
        parent=styles["Normal"],
        fontName=font_reg,
        fontSize=8,
        alignment=TA_CENTER,
        textColor=colors.HexColor("#334155"),
        spaceAfter=2,
    )
    header_style = ParagraphStyle(
        "HeadCell",
        parent=styles["Normal"],
        fontName=font_bold,
        fontSize=7,
        leading=9,
        textColor=colors.white,
        alignment=TA_LEFT,
    )
    cell_style = ParagraphStyle(
        "Cell",
        parent=styles["Normal"],
        fontName=font_reg,
        fontSize=7,
        leading=9,
        alignment=TA_LEFT,
        textColor=colors.HexColor("#0e1c2c"),
    )

    story = []
    if BANNER_PATH.exists():
        with Image.open(BANNER_PATH) as banner_im:
            bw, bh = banner_im.size
        banner_width = min(usable, 250 * mm)
        banner_height = banner_width * (bh / bw) if bw else 40 * mm
        banner_height = min(banner_height, 42 * mm)
        banner = RLImage(str(BANNER_PATH), width=banner_width, height=banner_height)
        story.append(banner)
        story.append(Spacer(1, 3 * mm))

    story.append(Paragraph("Data Peserta Proteknas Festival 2026", title_style))
    story.append(
        Paragraph(
            f"Diekspor: {now_jakarta().strftime('%d-%m-%Y %H:%M')} WIB"
            f" &nbsp;|&nbsp; Total: {len(rows)} peserta"
            f" &nbsp;|&nbsp; {html_escape(filter_summary(filters))}",
            meta_style,
        )
    )
    story.append(Spacer(1, 3 * mm))

    if not rows:
        empty_style = ParagraphStyle(
            "EmptyPdf",
            parent=cell_style,
            alignment=TA_CENTER,
            fontSize=10,
            textColor=colors.HexColor("#5a6f84"),
        )
        story.append(Paragraph("Tidak ada data peserta untuk filter ini.", empty_style))
        doc.build(story)
        buffer.seek(0)
        filename = f"peserta-proteknas-fest-2026-{now_jakarta().strftime('%Y%m%d-%H%M')}.pdf"
        return send_file(buffer, mimetype="application/pdf", as_attachment=True, download_name=filename)

    header = [
        "No",
        "Jenis",
        "Nama",
        "DPD / Perusahaan",
        "Kota",
        "HP",
        "Email",
        "Kehadiran",
        "Teknologi",
    ]
    data = [[pdf_cell(h, header_style) for h in header]]

    for idx, r in enumerate(rows, 1):
        org = r["dpd"] if r["jenis"] == "member" and r["dpd"] else (r["perusahaan"] or "-")
        tech = tech_label(r["teknologi"], r["teknologi_lainnya"]) or "-"
        data.append(
            [
                pdf_cell(str(idx), cell_style),
                pdf_cell("Member" if r["jenis"] == "member" else "Non-Member", cell_style),
                pdf_cell(r["nama_lengkap"], cell_style),
                pdf_cell(org, cell_style),
                pdf_cell(r["kota"], cell_style),
                pdf_cell(r["no_hp"], cell_style),
                pdf_cell(r["email"], cell_style),
                pdf_cell(r["kehadiran"], cell_style),
                pdf_cell(tech, cell_style),
            ]
        )

    col_widths = [x * usable for x in (0.04, 0.09, 0.14, 0.14, 0.10, 0.10, 0.14, 0.13, 0.12)]
    table = Table(data, colWidths=col_widths, repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0a3d6e")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), font_bold),
                ("FONTSIZE", (0, 0), (-1, -1), 7),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#9bb8d4")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#eef5fb")]),
                ("LEFTPADDING", (0, 0), (-1, -1), 3),
                ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    story.append(table)
    doc.build(story)
    buffer.seek(0)
    filename = f"peserta-proteknas-fest-2026-{now_jakarta().strftime('%Y%m%d-%H%M')}.pdf"
    return send_file(buffer, mimetype="application/pdf", as_attachment=True, download_name=filename)


def get_participant(participant_id: int):
    with get_db() as conn:
        return conn.execute(
            "SELECT * FROM participants WHERE id = ?", (participant_id,)
        ).fetchone()


def parse_tech_list(value):
    try:
        items = json.loads(value) if isinstance(value, str) else list(value or [])
        return [str(i) for i in items]
    except (TypeError, json.JSONDecodeError):
        return []


def delete_selfie_file(filename: str):
    if not filename:
        return
    path = UPLOAD_DIR / filename
    if path.exists() and path.is_file():
        try:
            path.unlink()
        except OSError:
            pass


@app.route("/admin/peserta/<int:participant_id>")
@login_required
def admin_detail(participant_id):
    p = get_participant(participant_id)
    if not p:
        flash("Data peserta tidak ditemukan.", "error")
        return redirect(url_for("admin"))
    return render_template(
        "admin_detail.html",
        p=p,
        user=session.get("admin_user"),
        tech_list=parse_tech_list(p["teknologi"]),
    )


@app.route("/admin/peserta/<int:participant_id>/edit", methods=["GET", "POST"])
@login_required
def admin_edit(participant_id):
    p = get_participant(participant_id)
    if not p:
        flash("Data peserta tidak ditemukan.", "error")
        return redirect(url_for("admin"))

    error = None
    if request.method == "POST":
        jenis = p["jenis"]
        nama = (request.form.get("nama_lengkap") or "").strip()
        perusahaan = (request.form.get("perusahaan") or "").strip()
        alamat = (request.form.get("alamat") or "").strip()
        kota = (request.form.get("kota") or "").strip()
        no_hp = (request.form.get("no_hp") or "").strip()
        email = (request.form.get("email") or "").strip()
        kehadiran = (request.form.get("kehadiran") or "").strip()
        tech, lainnya, tech_err = parse_teknologi()
        foto_file = request.files.get("foto_selfie")

        dpd = p["dpd"]
        nomor_member = p["nomor_member"]
        if jenis == "member":
            dpd = (request.form.get("dpd") or "").strip().upper().replace(" ", "")
            nomor_member = (request.form.get("nomor_member") or "").strip()
            valid_kehadiran = MEMBER_KEHADIRAN
            valid_dpd = {code for code, _ in DPD_OPTIONS}
            if dpd not in valid_dpd:
                error = "Pilihan DPD tidak valid."
        else:
            valid_kehadiran = NONMEMBER_KEHADIRAN

        if error:
            pass
        elif not all([nama, perusahaan, alamat, kota, no_hp, email, kehadiran]) or tech_err:
            error = tech_err or "Semua field wajib diisi."
        elif jenis == "member" and not nomor_member:
            error = "Nomor member wajib diisi."
        elif kehadiran not in valid_kehadiran:
            error = "Pilihan kehadiran tidak valid."
        else:
            registration_pass = resolve_registration_pass(
                kehadiran, request.form.get("registration_pass")
            )
            dup_field, _ = find_duplicate_registration(
                nama, email, no_hp, exclude_id=participant_id
            )
            if dup_field:
                error = duplicate_warning(dup_field)
            else:
                new_foto = p["foto_selfie"]
                if foto_file and foto_file.filename:
                    saved = save_selfie(foto_file)
                    if not saved:
                        error = "Format foto tidak didukung. Gunakan JPG, PNG, atau WEBP."
                    else:
                        if saved != p["foto_selfie"]:
                            delete_selfie_file(p["foto_selfie"])
                        new_foto = saved

                if not error:
                    with get_db() as conn:
                        conn.execute(
                            """
                            UPDATE participants SET
                              dpd = ?, nomor_member = ?, nama_lengkap = ?, perusahaan = ?,
                              alamat = ?, kota = ?, no_hp = ?, email = ?, kehadiran = ?,
                              registration_pass = ?, teknologi = ?, teknologi_lainnya = ?, foto_selfie = ?
                            WHERE id = ?
                            """,
                            (
                                dpd if jenis == "member" else None,
                                nomor_member if jenis == "member" else None,
                                nama,
                                perusahaan,
                                alamat,
                                kota,
                                no_hp,
                                email,
                                kehadiran,
                                registration_pass,
                                json.dumps(tech, ensure_ascii=False),
                                lainnya or None,
                                new_foto,
                                participant_id,
                            ),
                        )
                        conn.commit()
                    flash("Data peserta berhasil diperbarui.", "ok")
                    return redirect(url_for("admin_detail", participant_id=participant_id))

    # Prefill: POST form on error, else DB row as dict-like
    form_data = request.form if request.method == "POST" else None
    tech_selected = (
        selected_teknologi()
        if request.method == "POST"
        else parse_tech_list(p["teknologi"])
    )
    kehadiran_options = MEMBER_KEHADIRAN if p["jenis"] == "member" else NONMEMBER_KEHADIRAN
    return render_template(
        "admin_edit.html",
        p=p,
        error=error,
        form=form_data,
        tech_selected=tech_selected,
        tech_options=TECH_OPTIONS,
        kehadiran_options=kehadiran_options,
        dpd_options=DPD_OPTIONS,
        user=session.get("admin_user"),
    )


@app.route("/admin/peserta/<int:participant_id>/hapus", methods=["POST"])
@login_required
def admin_delete(participant_id):
    p = get_participant(participant_id)
    if not p:
        flash("Data peserta tidak ditemukan.", "error")
        return redirect(url_for("admin"))
    delete_selfie_file(p["foto_selfie"])
    with get_db() as conn:
        conn.execute("DELETE FROM participants WHERE id = ?", (participant_id,))
        conn.commit()
    flash(f"Peserta “{p['nama_lengkap']}” berhasil dihapus.", "ok")
    return redirect(url_for("admin"))


@app.route("/registrasi")
def register_choice():
    return render_template("register_choice.html")


@app.route("/registrasi/non-member", methods=["GET", "POST"])
def register_nonmember():
    error = None
    if request.method == "POST":
        nama = (request.form.get("nama_lengkap") or "").strip()
        perusahaan = (request.form.get("perusahaan") or "").strip()
        alamat = (request.form.get("alamat") or "").strip()
        kota = (request.form.get("kota") or "").strip()
        no_hp = (request.form.get("no_hp") or "").strip()
        email = (request.form.get("email") or "").strip()
        kehadiran = (request.form.get("kehadiran") or "").strip()
        tech, lainnya, tech_err = parse_teknologi()
        foto_file = request.files.get("foto_selfie")

        if not all([nama, perusahaan, alamat, kota, no_hp, email, kehadiran]) or tech_err:
            error = tech_err or "Semua field wajib diisi, termasuk foto selfie."
        elif not foto_file or not foto_file.filename:
            error = "Foto selfie wajib diunggah."
        elif kehadiran not in NONMEMBER_KEHADIRAN:
            error = "Pilihan kehadiran tidak valid."
        else:
            registration_pass = resolve_registration_pass(
                kehadiran, request.form.get("registration_pass")
            )
            dup_field, _ = find_duplicate_registration(nama, email, no_hp)
            if dup_field:
                error = duplicate_warning(dup_field)
            else:
                foto = save_selfie(foto_file)
                if not foto:
                    error = "Format foto tidak didukung. Gunakan JPG, PNG, atau WEBP."
                else:
                    with get_db() as conn:
                        conn.execute(
                            """
                            INSERT INTO participants
                            (jenis, dpd, nomor_member, nama_lengkap, perusahaan, alamat, kota,
                             no_hp, email, kehadiran, registration_pass, teknologi, teknologi_lainnya,
                             foto_selfie, created_at)
                            VALUES (?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                "non-member",
                                nama,
                                perusahaan,
                                alamat,
                                kota,
                                no_hp,
                                email,
                                kehadiran,
                                registration_pass,
                                json.dumps(tech, ensure_ascii=False),
                                lainnya or None,
                                foto,
                                now_jakarta_str(),
                            ),
                        )
                        conn.commit()
                    return redirect(url_for("thank_you"))

    return render_template(
        "register_nonmember.html",
        error=error,
        tech_options=TECH_OPTIONS,
        tech_selected=selected_teknologi(),
        kehadiran_options=NONMEMBER_KEHADIRAN,
        form=request.form,
    )


@app.route("/api/cari-member", methods=["POST"])
def api_cari_member():
    payload = request.get_json(silent=True) or {}
    dpd = (payload.get("dpd") or "").strip().upper().replace(" ", "")
    nama = (payload.get("nama_lengkap") or "").strip()
    if not dpd or not nama:
        return jsonify({"ok": False, "message": "DPD dan Nama Lengkap wajib diisi."}), 400

    members = get_members()
    nama_norm = " ".join(nama.upper().split())
    matches = [
        m
        for m in members
        if m["dpd"] == dpd and " ".join(m["nama_lengkap"].upper().split()) == nama_norm
    ]
    if not matches:
        # partial / contains fallback with same DPD
        matches = [
            m
            for m in members
            if m["dpd"] == dpd
            and nama_norm in " ".join(m["nama_lengkap"].upper().split())
        ]

    if not matches:
        return jsonify(
            {
                "ok": False,
                "message": "Cek kembali DPD, Nama dan Tanggal Lahir Anda.",
            }
        )

    m = matches[0]
    return jsonify(
        {
            "ok": True,
            "data": {
                "nomor_member": m["nomor_anggota"],
                "perusahaan": m["perusahaan"],
                "alamat": m["alamat"],
                "kota": m["kota"],
                "no_hp": m["no_hp"],
                "email": m["email"],
                "nama_lengkap": m["nama_lengkap"],
            },
        }
    )


# ---------------------------------------------------------------------------
# VMS REST API — registered visitors (participants)
# Auth: X-API-Key header (see VMS_API_KEY / before_request guard)
# ---------------------------------------------------------------------------


@app.route("/api/visitors", methods=["GET"])
@api_key_required
def api_visitors_list():
    """Return all registered visitors for VMS enrollment."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, jenis, nama_lengkap, perusahaan, registration_pass, kehadiran, "
            "foto_selfie FROM participants ORDER BY id ASC"
        ).fetchall()
    return jsonify([participant_to_visitor(row) for row in rows])


@app.route("/api/visitors/<int:visitor_id>", methods=["GET"])
@api_key_required
def api_visitor_detail(visitor_id):
    """Return one registered visitor by ID."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT id, jenis, nama_lengkap, perusahaan, registration_pass, kehadiran, "
            "foto_selfie FROM participants WHERE id = ?",
            (visitor_id,),
        ).fetchone()
    if not row:
        return jsonify({"error": "Visitor not found"}), 404
    return jsonify(participant_to_visitor(row))


@app.route("/api/visitors/<int:visitor_id>/photo", methods=["GET"])
@api_key_required
def api_visitor_photo(visitor_id):
    """Return the visitor selfie as a binary image file."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT foto_selfie FROM participants WHERE id = ?",
            (visitor_id,),
        ).fetchone()
    if not row or not row["foto_selfie"]:
        return jsonify({"error": "Visitor not found"}), 404

    filename = secure_filename(row["foto_selfie"])
    path = UPLOAD_DIR / filename
    if not path.is_file() or not path.resolve().is_relative_to(UPLOAD_DIR.resolve()):
        return jsonify({"error": "Photo not found"}), 404

    mime, _ = mimetypes.guess_type(str(path))
    return send_file(path, mimetype=mime or "image/jpeg", conditional=True)


@app.route("/registrasi/member", methods=["GET", "POST"])
def register_member():
    error = None
    if request.method == "POST":
        dpd = (request.form.get("dpd") or "").strip().upper().replace(" ", "")
        nama = (request.form.get("nama_lengkap") or "").strip()
        nomor_member = (request.form.get("nomor_member") or "").strip()
        perusahaan = (request.form.get("perusahaan") or "").strip()
        alamat = (request.form.get("alamat") or "").strip()
        kota = (request.form.get("kota") or "").strip()
        no_hp = (request.form.get("no_hp") or "").strip()
        email = (request.form.get("email") or "").strip()
        kehadiran = (request.form.get("kehadiran") or "").strip()
        tech, lainnya, tech_err = parse_teknologi()
        foto_file = request.files.get("foto_selfie")
        valid_dpd = {code for code, _ in DPD_OPTIONS}

        if dpd not in valid_dpd:
            error = "Pilihan DPD tidak valid."
        elif not all([nama, nomor_member, perusahaan, alamat, kota, no_hp, email, kehadiran]) or tech_err:
            error = tech_err or "Semua field wajib diisi. Gunakan tombol Cari data untuk mengisi data member."
        elif not foto_file or not foto_file.filename:
            error = "Foto selfie wajib diunggah."
        elif kehadiran not in MEMBER_KEHADIRAN:
            error = "Pilihan kehadiran tidak valid."
        else:
            registration_pass = resolve_registration_pass(
                kehadiran, request.form.get("registration_pass")
            )
            dup_field, _ = find_duplicate_registration(nama, email, no_hp)
            if dup_field:
                error = duplicate_warning(dup_field)
            else:
                foto = save_selfie(foto_file)
                if not foto:
                    error = "Format foto tidak didukung. Gunakan JPG, PNG, atau WEBP."
                else:
                    with get_db() as conn:
                        conn.execute(
                            """
                            INSERT INTO participants
                            (jenis, dpd, nomor_member, nama_lengkap, perusahaan, alamat, kota,
                             no_hp, email, kehadiran, registration_pass, teknologi, teknologi_lainnya,
                             foto_selfie, created_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                "member",
                                dpd,
                                nomor_member,
                                nama,
                                perusahaan,
                                alamat,
                                kota,
                                no_hp,
                                email,
                                kehadiran,
                                registration_pass,
                                json.dumps(tech, ensure_ascii=False),
                                lainnya or None,
                                foto,
                                now_jakarta_str(),
                            ),
                        )
                        conn.commit()
                    return redirect(url_for("thank_you"))

    return render_template(
        "register_member.html",
        error=error,
        dpd_options=DPD_OPTIONS,
        tech_options=TECH_OPTIONS,
        tech_selected=selected_teknologi(),
        kehadiran_options=MEMBER_KEHADIRAN,
        form=request.form,
    )


@app.route("/terima-kasih")
def thank_you():
    return render_template("thankyou.html")


init_db()
migrate_created_at_to_jakarta()
migrate_registration_pass()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=9090, debug=False)

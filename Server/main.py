"""Server RVC untuk SuaraKu.
- Tetap bisa menyala walau paket RVC belum terpasang (cek di /health).
- Model "demo" memakai ffmpeg (tanpa AI) untuk menguji koneksi web ke server.
- Model RVC dibaca dari folder_info.json + Models/<grup>/model_info.json (atau models.json lama),
  dan hanya dilayani bila ada "owner" (pemilik/pemberi izin) dan "consent_verified": true."""
import asyncio, base64, hashlib, hmac, importlib.util, json, logging, math, os, re, secrets, shutil, sqlite3, subprocess, tempfile, threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4
import numpy as np
from fastapi import FastAPI, UploadFile, File, Form, Header, HTTPException, WebSocket, WebSocketDisconnect, Body
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("SUARAKU_DB", os.path.join(BASE, "suaraku.db"))
MODEL_ROOT = os.environ.get("SUARAKU_MODEL_ROOT", BASE)
MAX_BYTES = 10 * 1024 * 1024
TRIAL_DAYS = 90
DEMO = {"id": "demo", "name": "Demo server (tanpa AI, tes koneksi)", "owner": "SuaraKu", "license": "Bawaan"}
logger = logging.getLogger(__name__)

LOCAL_ORIGIN_PATTERN = r"https?://(?:localhost|127\.0\.0\.1|192\.168\.\d{1,3}\.\d{1,3}):\d+"
LOCAL_ORIGIN_RE = re.compile(LOCAL_ORIGIN_PATTERN)
ALLOWED_ORIGINS = [
    origin.strip().rstrip("/")
    for origin in os.environ.get("SUARAKU_ALLOWED_ORIGINS", "").split(",")
    if origin.strip()
]


def origin_allowed(origin):
    return not origin or origin in ALLOWED_ORIGINS or bool(LOCAL_ORIGIN_RE.fullmatch(origin))


app = FastAPI(title="SuaraKu RVC")
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_origin_regex=LOCAL_ORIGIN_PATTERN,
    allow_methods=["*"],
    allow_headers=["*"],
)

_converter = None
_converter_device = None
_converter_lock = threading.Lock()
LIVE_SAMPLE_RATE = 16000
LIVE_CHUNK_SECONDS = 4
LIVE_CHUNK_BYTES = LIVE_SAMPLE_RATE * LIVE_CHUNK_SECONDS * 2
LIVE_QUEUE_SIZE = 1


@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db():
    with db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            premium_until TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            plan TEXT NOT NULL,
            amount INTEGER NOT NULL,
            status TEXT NOT NULL,
            provider TEXT NOT NULL,
            created_at TEXT NOT NULL,
            order_id TEXT,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        """)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(payments)")}
        if "order_id" not in columns:
            conn.execute("ALTER TABLE payments ADD COLUMN order_id TEXT")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_payments_order_id ON payments(order_id)"
        )


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("ascii"), 120000).hex()
    return f"{salt}${digest}"


def verify_password(password, stored):
    try:
        salt, expected = stored.split("$", 1)
        return secrets.compare_digest(hash_password(password, salt).split("$", 1)[1], expected)
    except (AttributeError, ValueError):
        return False


def bearer_token(authorization):
    if not authorization or not authorization.startswith("Bearer "):
        return ""
    return authorization[7:].strip()


def current_user(authorization=None):
    token = bearer_token(authorization)
    if not token:
        raise HTTPException(401, "Silakan masuk untuk melanjutkan.")
    with db() as conn:
        row = conn.execute(
            """SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=?""",
            (token,),
        ).fetchone()
    if not row:
        raise HTTPException(401, "Sesi tidak valid atau sudah berakhir.")
    return dict(row)


AUTH_URL = os.environ.get("SUARAKU_AUTH_URL", "").strip().rstrip("/")
AUTH_CACHE_SECONDS = 60
_remote_auth_cache = {}
_remote_auth_lock = threading.Lock()


def remote_account(authorization):
    """Tanyakan akun ke backend akun eksternal (Netlify Function) lalu cache sebentar."""
    token = bearer_token(authorization)
    if not token:
        raise HTTPException(401, "Silakan masuk untuk melanjutkan.")
    key = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc).timestamp()
    with _remote_auth_lock:
        cached = _remote_auth_cache.get(key)
        if cached and cached[0] > now:
            return cached[1]
    request = Request(
        AUTH_URL + "/auth/account",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    try:
        with urlopen(request, timeout=10) as response:
            account = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        if exc.code == 401:
            raise HTTPException(401, "Sesi tidak valid atau sudah berakhir.") from exc
        logger.warning("Auth server returned HTTP %s", exc.code)
        raise HTTPException(502, "Server akun tidak dapat memverifikasi login.") from exc
    except (URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.exception("Could not reach auth server %s", AUTH_URL)
        raise HTTPException(502, "Tidak dapat menghubungi server akun.") from exc
    if not isinstance(account, dict):
        raise HTTPException(502, "Respons server akun tidak valid.")
    with _remote_auth_lock:
        if len(_remote_auth_cache) > 1000:
            _remote_auth_cache.clear()
        _remote_auth_cache[key] = (now + AUTH_CACHE_SECONDS, account)
    return account


def require_premium(authorization=None):
    if AUTH_URL:
        account = remote_account(authorization)
        if not account.get("premium"):
            raise HTTPException(403, "Model RVC hanya tersedia untuk pengguna Premium.")
        return account
    user = current_user(authorization)
    premium_until = user.get("premium_until")
    if not premium_until:
        raise HTTPException(403, "Model RVC hanya tersedia untuk pengguna Premium.")
    try:
        active = datetime.fromisoformat(premium_until).replace(tzinfo=None) > datetime.now(timezone.utc).replace(tzinfo=None)
    except ValueError:
        active = False
    if not active:
        raise HTTPException(403, "Langganan Premium sudah berakhir.")
    return user


init_db()


def has_ffmpeg():
    return shutil.which("ffmpeg") is not None


def has_rvc():
    return importlib.util.find_spec("infer_rvc_python") is not None


def gpu_status():
    if not has_rvc():
        return {"available": False, "name": ""}
    import torch
    try:
        available = torch.cuda.is_available()
        torch.backends.cudnn.benchmark = True
    except (AttributeError, RuntimeError):
        available = False
    return {
        "available": available,
        "name": torch.cuda.get_device_name(0) if available else "",
    }


def get_converter(device="auto"):
    global _converter, _converter_device
    gpu = gpu_status()
    if device == "gpu" and not gpu["available"]:
        raise HTTPException(503, "GPU CUDA tidak tersedia pada server ini.")
    selected_device = "gpu" if device == "gpu" or device == "auto" and gpu["available"] else "cpu"
    if _converter is None or _converter_device != selected_device:
        if _converter is not None:
            _converter.unload_models()
        from infer_rvc_python import BaseLoader  # impor lambat, hanya saat dibutuhkan
        _converter = BaseLoader(only_cpu=selected_device == "cpu", hubert_path=None, rmvpe_path=None)
        _converter_device = selected_device
    return _converter


def apply_audio_gain(input_path, gain_db):
    output = tempfile.NamedTemporaryFile(delete=False, suffix=".wav")
    output.close()
    factor = math.pow(10, gain_db / 20)
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-i", input_path, "-vn", "-af", f"volume={factor:.8f}", output.name],
            check=True, capture_output=True,
        )
    except subprocess.CalledProcessError as exc:
        try:
            os.unlink(output.name)
        except OSError:
            pass
        raise HTTPException(500, "ffmpeg gagal menerapkan pengaturan gain audio.") from exc
    except OSError as exc:
        try:
            os.unlink(output.name)
        except OSError:
            pass
        raise HTTPException(503, "ffmpeg tidak tersedia untuk menerapkan pengaturan gain.") from exc
    return output.name


def smooth_rvc_output(input_path):
    output = tempfile.NamedTemporaryFile(delete=False, suffix=".wav")
    output.close()
    filters = (
        "afftdn=nf=-30,"
        "highpass=f=70,"
        "lowpass=f=16000,"
        "deesser=i=0.35:m=0.5,"
        "alimiter=limit=0.88"
    )
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-i", input_path, "-vn", "-ac", "1", "-ar", "44100",
             "-af", filters, output.name],
            check=True, capture_output=True,
        )
        if not os.path.isfile(output.name) or os.path.getsize(output.name) == 0:
            raise HTTPException(500, "Pemulusan hasil RVC tidak menghasilkan audio.")
    except subprocess.CalledProcessError as exc:
        remove_files([output.name])
        raise HTTPException(500, "ffmpeg gagal memuluskan hasil RVC.") from exc
    except OSError as exc:
        remove_files([output.name])
        raise HTTPException(503, "ffmpeg tidak tersedia untuk memuluskan hasil RVC.") from exc
    return output.name


def normalize_rvc_input(input_path, silence_front=1, silent_threshold=0.00001):
    output = tempfile.NamedTemporaryFile(delete=False, suffix=".wav")
    output.close()
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-i", input_path, "-vn", "-ac", "1", "-ar", "16000",
             "-af", ("highpass=f=70,afftdn=nf=-28,aresample=16000,atrim=start=0.03," if silence_front else "highpass=f=70,afftdn=nf=-28,aresample=16000,")
             + "volume=2dB", output.name],
            check=True, capture_output=True,
        )
        if not os.path.isfile(output.name) or os.path.getsize(output.name) == 0:
            raise HTTPException(500, "Normalisasi audio input tidak menghasilkan file.")
        level = subprocess.run(
            ["ffmpeg", "-hide_banner", "-i", output.name, "-af", "volumedetect", "-f", "null", os.devnull],
            capture_output=True,
        )
        match = re.search(r"mean_volume:\s*(-?(?:inf|\d+(?:\.\d+)?)\s*dB)", level.stderr.decode("utf-8", "ignore"))
        if match:
            text = match.group(1).lower()
            if "inf" in text:
                remove_files([output.name])
                raise HTTPException(400, "Audio input tidak mengandung sinyal suara yang terdeteksi.")
            try:
                mean_db = float(text.replace("dB", "").strip())
                threshold_db = 20 * math.log10(max(silent_threshold, 0.000001))
                if mean_db < max(-55, threshold_db):
                    remove_files([output.name])
                    raise HTTPException(400, "Audio terlalu sunyi atau mikrofon tidak menangkap suara.")
            except ValueError:
                pass
    except (subprocess.CalledProcessError, OSError) as exc:
        remove_files([output.name])
        if isinstance(exc, OSError):
            raise HTTPException(503, "ffmpeg tidak tersedia untuk memproses audio.") from exc
        raise HTTPException(500, "ffmpeg gagal membaca atau menormalisasi audio input.") from exc
    return output.name


def get_audio_duration(input_path):
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", input_path],
            check=True, capture_output=True,
        )
        return max(0.0, float(result.stdout.decode("utf-8").strip()))
    except (subprocess.CalledProcessError, ValueError, OSError):
        return 0.0


def remove_files(paths):
    for path in paths:
        try:
            os.unlink(path)
        except OSError:
            logger.warning("Could not remove temporary audio file %s", path)


def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def scan_models():
    """Kumpulkan SEMUA kandidat model beserta daftar masalahnya (dipakai juga oleh check.py).
    Sumber 1: folder_info.json -> Models/<folder>/model_info.json
    Sumber 2 (lama): models.json berupa list."""
    found = []
    folders = _read_json(os.path.join(MODEL_ROOT, "folder_info.json"), {})
    for group, g in (folders.items() if isinstance(folders, dict) else []):
        if not g.get("enable", True):
            continue
        gdir = os.path.join("Models", g.get("folder_path", group))
        info = _read_json(os.path.join(MODEL_ROOT, gdir, "model_info.json"), {})
        for key, m in (info.items() if isinstance(info, dict) else []):
            if not m.get("enable", True):
                continue
            mdir = os.path.join(gdir, key)
            idx = m.get("feature_retrieval_library")
            found.append({
                "id": f"{group}/{key}", "name": m.get("title", key),
                "owner": m.get("owner", ""), "author": m.get("author", ""),
                "license": m.get("license", ""), "consent_verified": m.get("consent_verified"),
                "model": os.path.join(MODEL_ROOT, mdir, m.get("model_path", "")),
                "index": os.path.join(MODEL_ROOT, mdir, idx) if idx else "",
            })
    legacy = _read_json(os.path.join(MODEL_ROOT, "models.json"), [])
    found += [m for m in legacy if isinstance(m, dict) and m.get("id")] if isinstance(legacy, list) else []

    for m in found:
        p = []
        if m.get("model") and not os.path.isabs(m["model"]):
            m["model"] = os.path.join(MODEL_ROOT, m["model"])
        if m.get("index") and not os.path.isabs(m["index"]):
            m["index"] = os.path.join(MODEL_ROOT, m["index"])
        if m.get("consent_verified") is not True: p.append("consent_verified bukan true")
        if not str(m.get("owner", "")).strip(): p.append("owner (pemilik suara) kosong")
        if not m.get("model") or not os.path.isfile(m["model"]):
            p.append("file model tidak ditemukan: " + str(m.get("model")))
        if m.get("index") and not os.path.isfile(m["index"]):
            m["index"] = ""  # index opsional; abaikan bila hilang
        m["problems"] = p
    return found


def load_models():
    """Hanya model dengan pemilik/pemberi izin, izin terverifikasi, dan file .pth yang dilayani."""
    return {m["id"]: m for m in scan_models() if not m["problems"]}


@app.get("/health")
def health():
    gpu = gpu_status()
    return {
        "status": "ok", "ffmpeg": has_ffmpeg(), "rvc_installed": has_rvc(),
        "models": len(load_models()), "gpu_available": gpu["available"], "gpu_name": gpu["name"],
    }


@app.get("/models")
def models():
    out = [DEMO] if has_ffmpeg() else []
    out += [{"id": m["id"], "name": m["name"], "owner": m["owner"], "license": m.get("license", "")} for m in load_models().values()]
    return out


@app.post("/auth/register")
def register(name: str = Form(...), email: str = Form(...), password: str = Form(...)):
    name = name.strip()
    email = email.strip().lower()
    if len(name) < 2:
        raise HTTPException(400, "Nama minimal 2 karakter.")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise HTTPException(400, "Format email tidak valid.")
    if len(password) < 8:
        raise HTTPException(400, "Password minimal 8 karakter.")
    now = datetime.now(timezone.utc)
    premium_until = now + timedelta(days=TRIAL_DAYS)
    token = secrets.token_urlsafe(32)
    try:
        with db() as conn:
            cursor = conn.execute(
                "INSERT INTO users(name,email,password_hash,premium_until,created_at) VALUES(?,?,?,?,?)",
                (name, email, hash_password(password), premium_until.isoformat(), now.isoformat()),
            )
            user_id = cursor.lastrowid
            conn.execute("INSERT INTO sessions(token,user_id,created_at) VALUES(?,?,?)",
                         (token, user_id, now.isoformat()))
            conn.execute(
                "INSERT INTO payments(user_id,plan,amount,status,provider,created_at) VALUES(?,?,?,?,?,?)",
                (user_id, "3_month_trial", 0, "trial", "suaraku", now.isoformat()),
            )
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Email sudah terdaftar.")
    return {"token": token, "user": account_payload({
        "id": user_id, "name": name, "email": email, "premium_until": premium_until.isoformat(),
    })}


def account_payload(user):
    premium_until = user.get("premium_until")
    premium = False
    if premium_until:
        try:
            premium = datetime.fromisoformat(premium_until).replace(tzinfo=None) > datetime.now(timezone.utc).replace(tzinfo=None)
        except ValueError:
            premium = False
    return {
        "id": user["id"],
        "name": user["name"],
        "email": user["email"],
        "premium": premium,
        "premium_until": premium_until if premium else None,
    }


@app.post("/auth/login")
def login(email: str = Form(...), password: str = Form(...)):
    email = email.strip().lower()
    with db() as conn:
        user = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    if not user or not verify_password(password, user["password_hash"]):
        raise HTTPException(401, "Email atau password salah.")
    user = dict(user)
    token = secrets.token_urlsafe(32)
    with db() as conn:
        conn.execute("INSERT INTO sessions(token,user_id,created_at) VALUES(?,?,?)",
                     (token, user["id"], datetime.now(timezone.utc).isoformat()))
    return {"token": token, "user": account_payload(user)}


@app.get("/auth/account")
def account(authorization: str = Header(default="")):
    return account_payload(current_user(authorization))


@app.post("/auth/logout")
def logout(authorization: str = Header(default="")):
    token = bearer_token(authorization)
    with db() as conn:
        conn.execute("DELETE FROM sessions WHERE token=?", (token,))
    return {"status": "logged_out"}


def midtrans_server_key():
    key = os.environ.get("MIDTRANS_SERVER_KEY", "").strip()
    if not key:
        raise HTTPException(503, "Midtrans Sandbox belum dikonfigurasi di server.")
    if not key.startswith("SB-Mid-server-"):
        raise HTTPException(503, "MIDTRANS_SERVER_KEY harus menggunakan Server Key Sandbox.")
    return key


def midtrans_signature_secret_key():
    key = os.environ.get("MIDTRANS_SIGNATURE_SECRET_KEY", "").strip()
    if not key:
        raise HTTPException(503, "MIDTRANS_SIGNATURE_SECRET_KEY belum dikonfigurasi di server.")
    return key


def midtrans_request(method, path, payload=None):
    server_key = midtrans_server_key()
    encoded_key = base64.b64encode(f"{server_key}:".encode("utf-8")).decode("ascii")
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = Request(
        "https://app.sandbox.midtrans.com" + path
        if path.startswith("/snap/")
        else "https://api.sandbox.midtrans.com" + path,
        data=body,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Basic {encoded_key}",
        },
        method=method,
    )
    try:
        with urlopen(request, timeout=20) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        logger.warning("Midtrans Sandbox returned HTTP %s", exc.code)
        raise HTTPException(502, "Gateway Midtrans Sandbox menolak permintaan.") from exc
    except (URLError, TimeoutError, OSError) as exc:
        logger.exception("Could not reach Midtrans Sandbox")
        raise HTTPException(502, "Tidak dapat menghubungi Midtrans Sandbox.") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.exception("Midtrans Sandbox returned invalid JSON")
        raise HTTPException(502, "Respons Midtrans Sandbox tidak valid.") from exc
    if not isinstance(result, dict):
        raise HTTPException(502, "Respons Midtrans Sandbox tidak valid.")
    return result


def midtrans_qr_data_url(qr_url):
    parts = urlsplit(qr_url)
    if (
        parts.scheme != "https"
        or parts.hostname != "api.sandbox.midtrans.com"
        or parts.username
        or parts.password
    ):
        raise HTTPException(502, "URL kode QR Midtrans Sandbox tidak valid.")

    encoded_key = base64.b64encode(
        f"{midtrans_server_key()}:".encode("utf-8")
    ).decode("ascii")
    request = Request(
        qr_url,
        headers={
            "Accept": "image/png",
            "Authorization": f"Basic {encoded_key}",
        },
        method="GET",
    )
    try:
        with urlopen(request, timeout=20) as response:
            content_type = response.headers.get_content_type()
            image = response.read(1024 * 1024 + 1)
    except HTTPError as exc:
        logger.warning("Midtrans QR endpoint returned HTTP %s", exc.code)
        raise HTTPException(502, "Gagal mengambil gambar QR dari Midtrans.") from exc
    except (URLError, TimeoutError, OSError) as exc:
        logger.exception("Could not retrieve QR image from Midtrans Sandbox")
        raise HTTPException(502, "Tidak dapat mengambil gambar QR dari Midtrans.") from exc

    if content_type != "image/png" or len(image) > 1024 * 1024:
        raise HTTPException(502, "Respons gambar QR Midtrans tidak valid.")
    encoded_image = base64.b64encode(image).decode("ascii")
    return f"data:{content_type};base64,{encoded_image}"


def valid_midtrans_signature(payload, server_key):
    order_id = payload.get("order_id")
    status_code = payload.get("status_code")
    gross_amount = payload.get("gross_amount")
    signature = payload.get("signature_key")
    if not all(value is not None for value in (order_id, status_code, gross_amount, signature)):
        return False
    source = f"{order_id}{status_code}{gross_amount}{server_key}".encode("utf-8")
    expected = hashlib.sha512(source).hexdigest()
    return hmac.compare_digest(str(signature), expected)


def midtrans_result_is_paid(result):
    return result.get("transaction_status") == "settlement" or (
        result.get("transaction_status") == "capture"
        and result.get("fraud_status") == "accept"
    )


def apply_midtrans_status(order_id, result):
    if result.get("order_id") != order_id or result.get("currency") != "IDR":
        raise HTTPException(502, "Status transaksi Midtrans tidak cocok.")
    try:
        paid_amount = Decimal(str(result.get("gross_amount")))
    except (InvalidOperation, ValueError):
        raise HTTPException(502, "Nominal transaksi Midtrans tidak valid.")

    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        payment = conn.execute(
            """SELECT p.*, u.premium_until FROM payments p
               JOIN users u ON u.id=p.user_id
               WHERE p.order_id=? AND p.provider='midtrans'""",
            (order_id,),
        ).fetchone()
        if not payment:
            raise HTTPException(404, "Transaksi tidak ditemukan.")
        if paid_amount != Decimal(payment["amount"]):
            raise HTTPException(502, "Nominal transaksi Midtrans tidak cocok.")

        status = payment["status"]
        if status != "paid":
            transaction_status = result.get("transaction_status")
            if midtrans_result_is_paid(result):
                days_by_plan = {"1_month": 30, "12_month": 365}
                days = days_by_plan.get(payment["plan"])
                if not days:
                    raise HTTPException(500, "Paket pembayaran tidak valid.")
                now = datetime.now(timezone.utc)
                premium_until = None
                if payment["premium_until"]:
                    try:
                        existing = datetime.fromisoformat(payment["premium_until"])
                        if existing.tzinfo is None:
                            existing = existing.replace(tzinfo=timezone.utc)
                        if existing > now:
                            premium_until = existing
                    except ValueError:
                        pass
                premium_until = (premium_until or now) + timedelta(days=days)
                conn.execute(
                    "UPDATE users SET premium_until=? WHERE id=?",
                    (premium_until.isoformat(), payment["user_id"]),
                )
                status = "paid"
            elif transaction_status in {"deny", "cancel", "expire"}:
                status = "failed"
            elif status != "failed":
                status = "pending"
            conn.execute(
                "UPDATE payments SET status=? WHERE order_id=?",
                (status, order_id),
            )

        user = conn.execute(
            "SELECT * FROM users WHERE id=?", (payment["user_id"],)
        ).fetchone()
        return {"status": status, "user": account_payload(dict(user))}


def refresh_midtrans_payment(order_id, user_id=None):
    with db() as conn:
        payment = conn.execute(
            "SELECT user_id, status FROM payments WHERE order_id=? AND provider='midtrans'",
            (order_id,),
        ).fetchone()
    if not payment or user_id is not None and payment["user_id"] != user_id:
        raise HTTPException(404, "Transaksi tidak ditemukan.")
    if payment["status"] == "paid":
        with db() as conn:
            user = conn.execute(
                "SELECT * FROM users WHERE id=?", (payment["user_id"],)
            ).fetchone()
        return {"status": "paid", "user": account_payload(dict(user))}

    result = midtrans_request("GET", f"/v2/{quote(order_id, safe='')}/status")
    return apply_midtrans_status(order_id, result)


@app.post("/payments/midtrans/create", status_code=201)
def create_midtrans_payment(
    months: int = Form(...),
    payment_method: str = Form(default=""),
    authorization: str = Header(default=""),
):
    if months not in {1, 12}:
        raise HTTPException(400, "Pilih paket 1 bulan atau 1 tahun.")
    if payment_method and payment_method not in {"qris", "gopay", "bank_transfer"}:
        raise HTTPException(400, "Pilih metode pembayaran QRIS, GoPay, atau Virtual Account.")
    user = current_user(authorization)
    midtrans_server_key()
    amount = 49000 if months == 1 else 499000
    plan = f"{months}_month"
    order_id = f"suara-{uuid4().hex}"
    frontend_url = os.environ.get(
        "SUARAKU_FRONTEND_URL", "http://localhost:5173"
    ).strip().rstrip("/")
    frontend_parts = urlsplit(frontend_url)
    if frontend_parts.scheme not in {"http", "https"} or not frontend_parts.netloc:
        raise HTTPException(503, "SUARAKU_FRONTEND_URL belum dikonfigurasi dengan benar.")

    with db() as conn:
        conn.execute(
            """INSERT INTO payments(user_id,plan,amount,status,provider,created_at,order_id)
               VALUES(?,?,?,?,?,?,?)""",
            (
                user["id"], plan, amount, "pending", "midtrans",
                datetime.now(timezone.utc).isoformat(), order_id,
            ),
        )

    try:
        payload = {
            "transaction_details": {
                "order_id": order_id,
                "gross_amount": amount,
            },
            "item_details": [{
                "id": f"premium-{months}",
                "price": amount,
                "quantity": 1,
                "name": f"SuaraKu Premium {months} bulan",
            }],
            "customer_details": {
                "first_name": user["name"],
                "email": user["email"],
            },
            "callbacks": {
                "finish": f"{frontend_url}/#/langganan?order_id={quote(order_id, safe='')}",
            },
        }
        if payment_method:
            payload["enabled_payments"] = [payment_method]
        result = midtrans_request("POST", "/snap/v1/transactions", payload)
        checkout_url = result.get("redirect_url", "")
        checkout_parts = urlsplit(checkout_url)
        if checkout_parts.scheme != "https" or checkout_parts.netloc != "app.sandbox.midtrans.com":
            raise HTTPException(502, "URL pembayaran Midtrans Sandbox tidak valid.")
    except HTTPException:
        with db() as conn:
            conn.execute(
                "UPDATE payments SET status='failed' WHERE order_id=? AND status='pending'",
                (order_id,),
            )
        raise
    return {"order_id": order_id, "redirect_url": checkout_url}


@app.post("/payments/midtrans/charge", status_code=201)
def charge_midtrans_payment(
    months: int = Form(...),
    payment_type: str = Form(...),
    authorization: str = Header(default=""),
):
    if months not in {1, 12}:
        raise HTTPException(400, "Pilih paket 1 bulan atau 1 tahun.")
    if payment_type not in {"qris", "gopay"}:
        raise HTTPException(400, "Metode harus QRIS atau GoPay.")
    user = current_user(authorization)
    midtrans_server_key()
    amount = 49000 if months == 1 else 499000
    order_id = f"suara-{uuid4().hex}"

    with db() as conn:
        conn.execute(
            """INSERT INTO payments(user_id,plan,amount,status,provider,created_at,order_id)
               VALUES(?,?,?,?,?,?,?)""",
            (
                user["id"], f"{months}_month", amount, "pending", "midtrans",
                datetime.now(timezone.utc).isoformat(), order_id,
            ),
        )

    try:
        payload = {
            "payment_type": payment_type,
            "transaction_details": {
                "order_id": order_id,
                "gross_amount": amount,
            },
            "item_details": [{
                "id": f"premium-{months}",
                "price": amount,
                "quantity": 1,
                "name": f"SuaraKu Premium {months} bulan",
            }],
            "customer_details": {
                "first_name": user["name"],
                "email": user["email"],
            },
            "custom_expiry": {"expiry_duration": 15, "unit": "minute"},
        }
        frontend_url = os.environ.get(
            "SUARAKU_FRONTEND_URL", "http://localhost:5173"
        ).strip().rstrip("/")
        if payment_type == "qris":
            payload["qris"] = {"acquirer": "gopay"}
        else:
            payload["gopay"] = {
                "enable_callback": True,
                "callback_url": (
                    f"{frontend_url}/#/langganan?order_id={quote(order_id, safe='')}"
                ),
            }

        result = midtrans_request("POST", "/v2/charge", payload)
        if str(result.get("status_code")) != "201":
            logger.warning(
                "Midtrans charge rejected with status %s",
                result.get("status_code"),
            )
            raise HTTPException(
                502,
                f"Midtrans menolak transaksi: {result.get('status_message') or 'tidak diketahui'}.",
            )

        actions = result.get("actions", [])
        if not isinstance(actions, list):
            actions = []

        def action_url(name):
            action = next(
                (item for item in actions if isinstance(item, dict) and item.get("name") == name),
                {},
            )
            url = action.get("url", "")
            if not isinstance(url, str):
                return ""
            parts = urlsplit(url)
            if (
                parts.scheme == "https"
                and parts.hostname
                and not parts.username
                and not parts.password
            ):
                return url
            return ""

        qr_url = action_url("generate-qr-code") or action_url("generate-qr-code-v2")
        deeplink_url = action_url("deeplink-redirect")
        if payment_type == "qris" and not qr_url:
            raise HTTPException(502, "Midtrans tidak mengirim kode QR.")
        if payment_type == "gopay" and not (qr_url or deeplink_url):
            raise HTTPException(502, "Midtrans tidak mengirim instruksi pembayaran GoPay.")

        return {
            "order_id": order_id,
            "payment_type": payment_type,
            "amount": amount,
            "qr_url": qr_url,
            "qr_data_url": midtrans_qr_data_url(qr_url) if qr_url else "",
            "deeplink_url": deeplink_url,
            "expiry_time": result.get("expiry_time"),
        }
    except HTTPException:
        with db() as conn:
            conn.execute(
                "UPDATE payments SET status='failed' WHERE order_id=? AND status='pending'",
                (order_id,),
            )
        raise


@app.get("/payments/midtrans/status")
def midtrans_payment_status(order_id: str, authorization: str = Header(default="")):
    user = current_user(authorization)
    return refresh_midtrans_payment(order_id, user["id"])


@app.post("/payments/midtrans/notification")
def midtrans_notification(payload: dict = Body(...)):
    if not isinstance(payload, dict) or not valid_midtrans_signature(
        payload, midtrans_signature_secret_key()
    ):
        raise HTTPException(403, "Notifikasi pembayaran Midtrans tidak valid.")
    order_id = payload.get("order_id")
    if not isinstance(order_id, str) or not order_id:
        raise HTTPException(400, "Order ID notifikasi tidak valid.")
    result = refresh_midtrans_payment(order_id)
    return {"status": result["status"]}


@app.post("/convert")
async def convert(
    authorization: str = Header(default=""),
    model_id: str = Form(...),
    pitch: int = Form(0, ge=-50, le=50),
    input_gain_db: float = Form(0, ge=-24, le=12),
    output_gain_db: float = Form(0, ge=-24, le=12),
    chunk_seconds: int = Form(30, ge=10, le=40),
    index_influence: float = Form(0.85, ge=0, le=1),
    rms_mix_rate: float = Form(0.25, ge=0, le=1),
    consonant_protection: float = Form(0.35, ge=0, le=0.5),
    device: str = Form("auto"),
    silent_threshold: float = Form(0.00001, ge=0, le=0.001),
    silence_front: int = Form(1, ge=0, le=1),
    rvc_quality: int = Form(1, ge=0, le=1),
    audio: UploadFile = File(...),
):
    await asyncio.to_thread(require_premium, authorization)
    if device not in {"auto", "cpu", "gpu"}:
        raise HTTPException(400, "Pilihan perangkat harus auto, cpu, atau gpu.")
    raw = await audio.read()
    if not raw:
        raise HTTPException(400, "File audio kosong.")
    if len(raw) > MAX_BYTES:
        raise HTTPException(413, "File terlalu besar (maks. 10 MB).")
    suffix = os.path.splitext(audio.filename or "")[1] or ".wav"
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    tmp.write(raw); tmp.close()
    input_path = tmp.name
    try:
        if model_id == "demo":
            if not has_ffmpeg():
                raise HTTPException(503, "ffmpeg belum terpasang.")
            out = tmp.name + "_demo.wav"
            subprocess.run(["ffmpeg", "-y", "-i", tmp.name, "-ar", "44100", "-af",
                            "asetrate=55125,aresample=44100,atempo=0.8", out], check=True, capture_output=True)
            if not os.path.isfile(out) or os.path.getsize(out) == 0:
                raise HTTPException(500, "Konversi demo tidak menghasilkan file audio.")
            return FileResponse(
                out, media_type="audio/wav", headers={"X-AI-Generated": "false"},
                background=BackgroundTask(remove_files, [out]),
            )
        m = load_models().get(model_id)
        if not m:
            raise HTTPException(400, "Model tidak tersedia atau belum terverifikasi izinnya.")
        if not has_rvc():
            raise HTTPException(503, "Paket infer_rvc_python belum terpasang.")
        try:
            with _converter_lock:
                conv = get_converter(device)
                normalized_input = normalize_rvc_input(tmp.name, silence_front, silent_threshold)
                input_path = normalized_input
                if input_gain_db:
                    gain_path = apply_audio_gain(normalized_input, input_gain_db)
                    remove_files([normalized_input])
                    normalized_input = gain_path
                    input_path = gain_path
                duration = get_audio_duration(input_path)
                if duration > 0 and duration <= 6:
                    adaptive_chunk = 10
                elif duration <= 15:
                    adaptive_chunk = 12
                else:
                    adaptive_chunk = max(10, min(40, chunk_seconds))
                conv.config.x_center = adaptive_chunk
                conv.config.x_max = adaptive_chunk + (5 if rvc_quality else 3)
                conv.apply_conf(
                    tag=m["id"], file_model=os.path.join(BASE, m["model"]), pitch_algo="rmvpe+",
                    pitch_lvl=pitch, file_index=os.path.join(BASE, m["index"]) if m.get("index") else "",
                    index_influence=index_influence, respiration_median_filtering=5 if rvc_quality else 3, envelope_ratio=rms_mix_rate,
                    consonant_breath_protection=consonant_protection)
                res = conv(input_path, m["id"], overwrite=False, parallel_workers=1)
        except Exception as exc:
            if isinstance(exc, HTTPException):
                raise
            logger.exception("RVC conversion failed for model %s", model_id)
            raise HTTPException(
                503,
                "Mesin RVC gagal dimuat atau memproses audio. Periksa terminal server; "
                "jika ada error NumPy/pyworld, jalankan Server\\setup.bat lalu mulai ulang server.",
            ) from exc
        if not res or not res[0] or not os.path.isfile(res[0]) or os.path.getsize(res[0]) == 0:
            raise HTTPException(500, "Konversi RVC tidak menghasilkan file audio.")
        try:
            smoothed_path = smooth_rvc_output(res[0])
            output_path = apply_audio_gain(smoothed_path, output_gain_db) if output_gain_db else smoothed_path
        except HTTPException:
            remove_files([res[0]])
            raise
        cleanup = [res[0], smoothed_path]
        cleanup.append(output_path)
        return FileResponse(
            output_path, media_type="audio/wav", headers={"X-AI-Generated": "true"},
            background=BackgroundTask(remove_files, cleanup),
        )
    except subprocess.CalledProcessError:
        raise HTTPException(500, "ffmpeg gagal memproses file.")
    finally:
        remove_files([tmp.name] + ([input_path] if input_path != tmp.name else []))


def convert_live_chunk(raw_audio, model, settings):
    """Convert one little-endian mono PCM chunk and return PCM plus its sample rate."""
    samples = np.frombuffer(raw_audio, dtype="<i2").astype(np.float32) / 32768
    if samples.size < LIVE_SAMPLE_RATE:
        raise ValueError("Potongan audio Live minimal berdurasi 1 detik.")
    if settings["input_gain_db"]:
        samples *= math.pow(10, settings["input_gain_db"] / 20)
        samples = np.clip(samples, -1, 1)

    with _converter_lock:
        conv = get_converter(settings["device"])
        conv.config.x_center = LIVE_CHUNK_SECONDS
        conv.config.x_max = LIVE_CHUNK_SECONDS + 2
        conv.apply_conf(
            tag=model["id"],
            file_model=os.path.join(BASE, model["model"]),
            pitch_algo="rmvpe+",
            pitch_lvl=settings["pitch"],
            file_index=os.path.join(BASE, model["index"]) if model.get("index") else "",
            index_influence=settings["index_influence"],
            respiration_median_filtering=5 if settings["rvc_quality"] else 3,
            envelope_ratio=settings["rms_mix_rate"],
            consonant_breath_protection=settings["consonant_protection"],
        )
        audio, sample_rate = conv.generate_from_cache((samples, LIVE_SAMPLE_RATE), model["id"])

    if settings["output_gain_db"]:
        audio = np.clip(
            audio.astype(np.float32) * math.pow(10, settings["output_gain_db"] / 20),
            -32768,
            32767,
        ).astype(np.int16)
    audio = audio.astype(np.float32)
    if audio.size > 8:
        kernel = np.array([0.1, 0.2, 0.4, 0.2, 0.1], dtype=np.float32)
        audio = np.convolve(audio, kernel, mode="same")
        fade = min(int(sample_rate * 0.04), audio.size // 2)
        if fade:
            audio[:fade] *= np.linspace(0.2, 1.0, fade, dtype=np.float32)
            audio[-fade:] *= np.linspace(1.0, 0.2, fade, dtype=np.float32)
    peak = float(np.max(np.abs(audio))) if audio.size else 0
    if peak > 24576:
        audio *= 24576 / peak
    return np.clip(audio, -32768, 32767).astype("<i2").tobytes(), sample_rate


@app.websocket("/live")
async def live_convert(websocket: WebSocket):
    origin = websocket.headers.get("origin", "")
    if not origin_allowed(origin):
        await websocket.close(code=1008)
        return

    await websocket.accept()
    try:
        try:
            settings = await websocket.receive_json()
        except ValueError:
            await websocket.send_json({"type": "error", "message": "Pengaturan RVC Live tidak valid."})
            await websocket.close(code=1008)
            return
        if not isinstance(settings, dict):
            await websocket.send_json({"type": "error", "message": "Pengaturan RVC Live tidak valid."})
            await websocket.close(code=1008)
            return
        try:
            await asyncio.to_thread(require_premium, f"Bearer {settings.get('access_token', '')}")
        except HTTPException as exc:
            await websocket.send_json({"type": "error", "message": exc.detail})
            await websocket.close(code=1008)
            return
        model_id = settings.get("model_id") if isinstance(settings, dict) else None
        if not isinstance(model_id, str):
            model_id = None
        model = load_models().get(model_id)
        if not model:
            await websocket.send_json({"type": "error", "message": "Pilih model RVC yang tersedia dan terverifikasi."})
            await websocket.close(code=1008)
            return
        if not has_rvc():
            await websocket.send_json({"type": "error", "message": "Paket infer_rvc_python belum terpasang di server."})
            await websocket.close(code=1011)
            return

        try:
            options = {
                "pitch": int(settings.get("pitch", 0)),
                "input_gain_db": float(settings.get("input_gain_db", 0)),
                "output_gain_db": float(settings.get("output_gain_db", 0)),
                "index_influence": float(settings.get("index_influence", 0.85)),
                "rms_mix_rate": float(settings.get("rms_mix_rate", 0.25)),
                "consonant_protection": float(settings.get("consonant_protection", 0.35)),
                "device": str(settings.get("device", "auto")),
                "rvc_quality": int(settings.get("rvc_quality", 1)),
            }
        except (TypeError, ValueError):
            await websocket.send_json({"type": "error", "message": "Pengaturan RVC Live tidak valid."})
            await websocket.close(code=1008)
            return

        if not -50 <= options["pitch"] <= 50:
            await websocket.send_json({"type": "error", "message": "Tune harus antara -50 dan 50."})
            await websocket.close(code=1008)
            return
        if not -24 <= options["input_gain_db"] <= 12 or not -24 <= options["output_gain_db"] <= 12:
            await websocket.send_json({"type": "error", "message": "Gain harus antara -24 dan 12 dB."})
            await websocket.close(code=1008)
            return
        if not 0 <= options["index_influence"] <= 1 or not 0 <= options["rms_mix_rate"] <= 1:
            await websocket.send_json({"type": "error", "message": "Nilai index/RMS harus antara 0 dan 1."})
            await websocket.close(code=1008)
            return
        if not 0 <= options["consonant_protection"] <= 0.5:
            await websocket.send_json({"type": "error", "message": "Perlindungan konsonan harus antara 0 dan 0.5."})
            await websocket.close(code=1008)
            return
        if options["device"] not in {"auto", "cpu", "gpu"}:
            await websocket.send_json({"type": "error", "message": "Perangkat harus auto, cpu, atau gpu."})
            await websocket.close(code=1008)
            return
        if options["rvc_quality"] not in {0, 1}:
            await websocket.send_json({"type": "error", "message": "RVC Quality harus low atau high."})
            await websocket.close(code=1008)
            return

        await websocket.send_json({"type": "ready", "chunk_seconds": LIVE_CHUNK_SECONDS})
        queue = asyncio.Queue(maxsize=LIVE_QUEUE_SIZE)

        async def receive_chunks():
            try:
                while True:
                    message = await websocket.receive()
                    if message["type"] == "websocket.disconnect":
                        break
                    if message.get("text") is not None:
                        try:
                            control = json.loads(message["text"])
                        except ValueError:
                            await websocket.send_json({"type": "error", "message": "Pesan kontrol RVC Live tidak valid."})
                            break
                        if control.get("type") == "stop":
                            break
                        continue
                    chunk = message.get("bytes")
                    if chunk is None or len(chunk) > LIVE_CHUNK_BYTES or len(chunk) % 2:
                        await websocket.send_json({"type": "error", "message": "Format atau ukuran potongan audio Live tidak valid."})
                        break
                    await queue.put(chunk)
            except WebSocketDisconnect:
                pass
            finally:
                await queue.put(None)

        receiver = asyncio.create_task(receive_chunks())
        try:
            while True:
                chunk = await queue.get()
                if chunk is None:
                    break
                try:
                    audio, sample_rate = await asyncio.to_thread(convert_live_chunk, chunk, model, options)
                except Exception as exc:
                    logger.exception("RVC live conversion failed for model %s", model_id)
                    await websocket.send_json({"type": "error", "message": "Mesin RVC gagal memproses potongan audio. Periksa terminal server."})
                    await websocket.close(code=1011)
                    return
                try:
                    await websocket.send_json({"type": "audio", "sample_rate": sample_rate})
                    await websocket.send_bytes(audio)
                except (WebSocketDisconnect, RuntimeError):
                    return
            await websocket.send_json({"type": "done"})
            await websocket.close()
        finally:
            if not receiver.done():
                receiver.cancel()
                try:
                    await receiver
                except asyncio.CancelledError:
                    pass
    except WebSocketDisconnect:
        return

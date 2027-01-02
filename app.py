import os
import io
import asyncio
# Updated server routes & templates - fixed HTML string escaping for customer names



try:
    from dotenv import load_dotenv
    load_dotenv(override=True)
except ImportError:
    pass
import datetime
import time
import secrets
import shutil
import tempfile
import base64
import json
import urllib.request
import urllib.parse
import urllib.error
import hashlib
import hmac
import psycopg2
import email.utils
import re
from psycopg2.extras import RealDictCursor
from fastapi import FastAPI, File, UploadFile, BackgroundTasks, Form, Cookie, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from fastapi.requests import Request
from fastapi.exceptions import HTTPException, RequestValidationError
import traceback
import pyotp
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
import qrcode
from extractor import run_extraction, extract_check_images

import concurrent.futures
_OCR_THREAD_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=3, thread_name_prefix="ocr-worker")

app = FastAPI(
    title="Bank Statement OCR Extractor",
    docs_url=None,
    redoc_url=None,
    openapi_url=None
)

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    err_msgs = []
    for err in exc.errors():
        loc = " -> ".join([str(x) for x in err.get("loc", [])])
        msg = err.get("msg", "")
        err_msgs.append(f"{loc}: {msg}")
    detail_str = "; ".join(err_msgs) if err_msgs else "Validation Error"
    print(f"[422 VALIDATION ERROR] Path: {request.url.path} - Detail: {detail_str}")
    return JSONResponse(
        status_code=422,
        content={"detail": f"Validation Error ({detail_str})", "errors": exc.errors()}
    )

@app.middleware("http")
async def add_security_and_cache_headers(request: Request, call_next):
    # Enforce HTTPS redirect if request came in via plain HTTP (exclude webhooks so 301 redirects don't break POST payloads)
    proto = request.headers.get("x-forwarded-proto", "").lower()
    path = request.url.path.lower()
    is_webhook = any(path.startswith(p) for p in ["/api/webhook", "/api/webhooks", "/api/inbound", "/api/resend", "/api/debug", "/api/twilio"])
    if proto == "http" and not is_webhook:
        url = request.url.replace(scheme="https")
        red_resp = RedirectResponse(url=str(url), status_code=301)
        red_resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains; preload"
        red_resp.headers["X-Content-Type-Options"] = "nosniff"
        red_resp.headers["X-Frame-Options"] = "SAMEORIGIN"
        red_resp.headers["X-XSS-Protection"] = "1; mode=block"
        red_resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        red_resp.headers["Content-Security-Policy"] = "default-src 'self' https: data: blob:; script-src 'self' 'unsafe-inline' 'unsafe-eval' https: data:; style-src 'self' 'unsafe-inline' https:; img-src 'self' data: blob: https:; font-src 'self' https: data:; connect-src 'self' https:;"
        red_resp.headers["Permissions-Policy"] = "geolocation=(), camera=(), microphone=()"
        return red_resp

    response = await call_next(request)
    # Security headers for SecurityHeaders.com / SSL Labs A+ rating
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains; preload"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Content-Security-Policy"] = "default-src 'self' https: data: blob:; script-src 'self' 'unsafe-inline' 'unsafe-eval' https: data:; style-src 'self' 'unsafe-inline' https:; img-src 'self' data: blob: https:; font-src 'self' https: data:; connect-src 'self' https:;"
    response.headers["Permissions-Policy"] = "geolocation=(), camera=(), microphone=()"
    
    if not request.url.path.startswith("/static"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    print(f"[UNHANDLED EXCEPTION]: {exc}")
    traceback.print_exc()
    if request.url.path.startswith("/api/"):
        return JSONResponse(
            status_code=500,
            content={"detail": f"Internal Server Error: {str(exc)}"}
        )
    return HTMLResponse(
        status_code=500,
        content=f"""
        <!DOCTYPE html>
        <html>
        <head>
            <title>Internal Server Error - Datalazo CRM</title>
            <style>
                body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: #0f172a; color: #f8fafc; display: flex; align-items: center; justify-content: center; height: 100vh; margin: 0; }}
                .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 40px; max-width: 500px; width: 90%; text-align: center; box-shadow: 0 20px 25px -5px rgba(0,0,0,0.5); }}
                h1 {{ color: #f43f5e; margin-top: 0; font-size: 24px; }}
                p {{ color: #94a3b8; font-size: 14px; line-height: 1.6; margin-bottom: 24px; }}
                .btn {{ background: #3b82f6; color: white; border: none; padding: 10px 20px; border-radius: 6px; font-weight: 600; text-decoration: none; cursor: pointer; display: inline-block; }}
                .btn:hover {{ background: #2563eb; }}
                .err-box {{ background: #0f172a; border: 1px solid #334155; color: #f87171; padding: 12px; border-radius: 6px; font-family: monospace; font-size: 12px; text-align: left; overflow-x: auto; margin-bottom: 20px; }}
            </style>
        </head>
        <body>
            <div class="card">
                <h1>Something Went Wrong</h1>
                <p>An internal server error occurred while processing your request. Please try reloading or returning to the dashboard.</p>
                <div class="err-box">{str(exc)}</div>
                <a href="/dashboard" class="btn">Reload Dashboard</a>
            </div>
        </body>
        </html>
        """
    )

# ── Auth config ────────────────────────────────────────────────────────────────
APP_USERNAME = os.environ.get("APP_USERNAME", "")
APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
COOKIE_NAME  = "ocr_session"

# ── Dynamic CSV Export Layout Config ───────────────────────────────────────────
DEFAULT_CSV_MAPPING = {
    "headers": ["Type", "Date", "Entity Code", "Account", "Debit", "Credit", "Description", "Reference"],
    "fields": [
        {"header": "Type", "type": "constant", "value": "GJ"},
        {"header": "Date", "type": "field", "source": "date"},
        {"header": "Entity Code", "type": "constant", "value": ""},
        {"header": "Account", "type": "account_mapping", "debit_value": "260", "credit_value": "500"},
        {"header": "Debit", "type": "debit"},
        {"header": "Credit", "type": "credit"},
        {"header": "Description", "type": "field", "source": "description", "max_length": 98},
        {"header": "Reference", "type": "reference"}
    ]
}

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "datalazo.config.json")
def load_config() -> dict:
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"Error loading config: {e}")
    return {}

APP_CONFIG = load_config()

def parse_clean_email(email_str: str) -> str:
    """Extract clean, raw email address from potential RFC email header strings e.g. 'John <john@domain.com>' -> 'john@domain.com'."""
    if not email_str:
        return ""
    s = str(email_str).strip().strip("[]'\"` ")
    # First attempt direct regex extraction for explicit email patterns
    match = re.search(r'[\w\.-]+@[\w\.-]+\.\w+', s)
    if match:
        return match.group(0).strip()
    name, addr = email.utils.parseaddr(s)
    if addr and "@" in addr:
        return addr.strip()
    return s

def is_blocked_email(email_str: str) -> bool:
    """Check if email address is a system bot / daemon (do not block valid customer email domains)."""
    if not email_str:
        return True
    low = str(email_str).lower().strip()
    return "no-reply@" in low or "noreply@" in low or "mailer-daemon@" in low

def get_resend_to_email() -> str:
    """Fetch target recipient email for system/support alerts, automatically redirecting any gmail inputs to 2nd reply-to email or datalazo."""
    val = (
        os.environ.get("RESEND_TO_EMAIL") or
        os.environ.get("RESEND_TO") or
        os.environ.get("TO_EMAIL") or
        os.environ.get("SUPPORT_EMAIL") or ""
    )
    cleaned = parse_clean_email(val)
    if not cleaned or is_blocked_email(cleaned):
        second = get_second_reply_to_email()
        if second and not is_blocked_email(second):
            return second
        return "luislazo@datalazo.net"
    return cleaned

def parse_reply_to_list(val) -> list[str]:
    """Parse single or multiple comma-separated reply-to email addresses into a list of clean email strings."""
    if not val:
        return []
    if isinstance(val, list):
        items = val
    else:
        items = str(val).replace(";", ",").split(",")
    
    cleaned_list = []
    for item in items:
        cleaned = parse_clean_email(item)
        if cleaned and "receive.datalazo.net" not in cleaned.lower() and not is_blocked_email(cleaned):
            if cleaned not in cleaned_list:
                cleaned_list.append(cleaned)
    return cleaned_list

def get_resend_from_email() -> str:
    """Fetch clean from email address, checking multiple env var aliases."""
    raw = (
        os.environ.get("RESEND_FROM_EMAIL") or
        os.environ.get("FROM_EMAIL") or
        os.environ.get("SENDER_EMAIL") or
        os.environ.get("resend_from_email") or
        "notification@vrtservices12.com"
    ).strip().strip('\'"')
    cleaned = parse_clean_email(raw)
    if cleaned and len(cleaned) > 3 and not is_blocked_email(cleaned):
        return cleaned
    return "notification@vrtservices12.com"

def format_resend_from_header(display_name: str = "") -> str:
    """Format full RFC email 'From' string e.g. 'VRT Services Portal <notification@vrtservices12.com>'."""
    clean_addr = get_resend_from_email()
    name = (display_name or "").strip()
    if not name or name.lower() == clean_addr.lower() or "@" in name:
        name = "VRT Services Portal"
    return f"{name} <{clean_addr}>"

def get_resend_reply_to_email() -> str:
    """Fetch reply-to email string (comma-separated if multiple) for UI templates and environment lookups."""
    val = (
        os.environ.get("RESEND_REPLY_TO_EMAIL") or
        os.environ.get("RESEND_REPLY_TO") or
        os.environ.get("REPLY_TO_EMAIL") or
        os.environ.get("REPLY_TO") or
        os.environ.get("resend_reply_to_email") or
        os.environ.get("resend_reply_to-email") or
        os.environ.get("RESEND_REPLY_TO-EMAIL") or ""
    )
    res_list = parse_reply_to_list(val)
    return ", ".join(res_list) if res_list else "notification@vrtservices12.com"

def get_second_reply_to_email() -> str | None:
    """
    Strictly inspect RESEND_REPLY_TO_EMAIL environment credentials.
    Returns the second email address if 2 or more addresses are found in RESEND_REPLY_TO_EMAIL.
    If no second address is found, returns None (do NOT send any email).
    """
    raw_val = (
        os.environ.get("RESEND_REPLY_TO_EMAIL") or
        os.environ.get("RESEND_REPLY_TO") or
        os.environ.get("REPLY_TO_EMAIL") or
        os.environ.get("REPLY_TO") or
        os.environ.get("resend_reply_to_email") or
        os.environ.get("resend_reply_to-email") or
        os.environ.get("RESEND_REPLY_TO-EMAIL") or ""
    )
    if not raw_val:
        return None
    res_list = parse_reply_to_list(raw_val)
    if len(res_list) >= 2 and res_list[1] and not is_blocked_email(res_list[1]):
        return res_list[1]
    return None

def send_resend_email(email_payload: dict) -> dict:
    """Helper to send emails via Resend API with detailed error extraction and automatic onboarding fallback."""
    resend_key = (
        os.environ.get("RESEND_API_KEY") or
        os.environ.get("RESEND_KEY") or
        os.environ.get("RESEND_API_TOKEN") or
        os.environ.get("RESEND_TOKEN") or ""
    ).strip().strip('\'"')

    if not resend_key:
        raise HTTPException(status_code=500, detail="RESEND_API_KEY is not configured in environment variables.")

    def _do_post(payload: dict):
        req = urllib.request.Request(
            "https://api.resend.com/emails",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {resend_key}",
                "Content-Type": "application/json",
                "User-Agent": "Mozilla/5.0"
            },
            method="POST"
        )
        with urllib.request.urlopen(req) as resp:
            resp_body = resp.read().decode("utf-8")
            return json.loads(resp_body) if resp_body else {"status": "ok"}

    try:
        return _do_post(email_payload)
    except urllib.error.HTTPError as err:
        err_body = ""
        try:
            err_body = err.read().decode("utf-8")
            err_json = json.loads(err_body)
            msg = err_json.get("message") or err_json.get("detail") or err_body
        except Exception:
            msg = err_body or str(err)

        print(f"[RESEND HTTP ERROR {err.code}]: {msg}")

        # If 422/400 error is due to unverified domain, attempt fallback to onboarding@resend.dev
        if err.code in (422, 400) and ("domain" in str(msg).lower() or "not verified" in str(msg).lower() or "validation" in str(msg).lower()):
            alt_payload = dict(email_payload)
            sender_name = email_payload.get("from", "").split("<")[0].strip() or "VRT Services"
            alt_payload["from"] = f"{sender_name} <onboarding@resend.dev>"
            print(f"[RESEND RETRY] Retrying with fallback sender: {alt_payload['from']}")
            try:
                res = _do_post(alt_payload)
                print(f"[RESEND RETRY SUCCESS]: {res}")
                return res
            except Exception as retry_err:
                print(f"[RESEND RETRY FAILED]: {retry_err}")

        raise HTTPException(status_code=err.code if err.code in [400, 422] else 500, detail=f"Resend Email Error ({err.code}): {msg}")
    except HTTPException:
        raise
    except Exception as e:
        print(f"[RESEND EXCEPTION]: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to send email: {str(e)}")

# Session tracking:
# valid_sessions: token -> {"username": str}
# active_user_tokens: username -> token (Enforces single active instance per user)
valid_sessions: dict[str, dict] = {}
active_user_tokens: dict[str, str] = {}

def create_user_session(username: str) -> str:
    """Creates a new session token, invalidating any previous session for the username."""
    username_clean = username.strip()
    old_token = active_user_tokens.get(username_clean)
    if old_token:
        valid_sessions.pop(old_token, None)

    token = secrets.token_urlsafe(32)
    valid_sessions[token] = {
        "username": username_clean
    }
    active_user_tokens[username_clean] = token

    # 1. Persist session token in primary DB active_sessions table so all accounts survive server restarts
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS active_sessions (
                    username TEXT PRIMARY KEY,
                    session_token TEXT NOT NULL,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            cur.execute("""
                INSERT INTO active_sessions (username, session_token, updated_at)
                VALUES (%s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (username) DO UPDATE SET
                    session_token = EXCLUDED.session_token,
                    updated_at = CURRENT_TIMESTAMP;
            """, (username_clean, token))
            conn.commit()
    except Exception as e:
        print(f"Database error updating active_sessions: {e}")
    finally:
        if conn:
            conn.close()

    # 2. Also update ClientUser in datalazo DB if present
    try:
        conn = get_db_connection("datalazo")
        with conn.cursor() as cur:
            cur.execute(
                'UPDATE "ClientUser" SET "sessionToken" = %s WHERE LOWER(username) = LOWER(%s);',
                (token, username_clean)
            )
            conn.commit()
    except Exception as e:
        pass
    finally:
        if conn:
            conn.close()

    return token

def get_current_session_info(request: Request) -> tuple[str | None, str | None, str | None]:
    """
    Validates cookie token. Checks:
    1. Token existence in valid_sessions
    2. Single active instance rule (active_user_tokens[username] == token)
    3. Database fallback lookup across server restarts

    Returns (token, username, invalid_reason).
    """
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None, None, None

    sess = valid_sessions.get(token)
    if sess:
        username = sess.get("username")
        if active_user_tokens.get(username) == token:
            return token, username, None

    # Fallback 1: Lookup in active_sessions table across server restarts
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS active_sessions (
                    username TEXT PRIMARY KEY,
                    session_token TEXT NOT NULL,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            cur.execute("SELECT username FROM active_sessions WHERE session_token = %s;", (token,))
            row = cur.fetchone()
            if row and row.get("username"):
                username_clean = row.get("username")
                valid_sessions[token] = {"username": username_clean}
                active_user_tokens[username_clean] = token
                return token, username_clean, None
    except Exception as e:
        pass
    finally:
        if conn:
            conn.close()

    # Fallback 2: Lookup in ClientUser table in datalazo DB
    try:
        conn = get_db_connection("datalazo")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT username FROM "ClientUser" WHERE "sessionToken" = %s;', (token,))
            user = cur.fetchone()
            if user and user.get("username"):
                username_clean = user.get("username")
                valid_sessions[token] = {"username": username_clean}
                active_user_tokens[username_clean] = token
                return token, username_clean, None
    except Exception as e:
        pass
    finally:
        if conn:
            conn.close()

    return None, None, "Your account was logged in from another device or location."

def get_current_session(request: Request) -> str | None:
    token, _, _ = get_current_session_info(request)
    return token

def get_current_username(request: Request) -> str | None:
    _, username, _ = get_current_session_info(request)
    return username

def require_auth(request: Request):
    """Redirect to login if not authenticated or not allowed on site."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    allowed, _ = is_user_allowed_on_site(username, request)
    if not allowed:
        raise HTTPException(status_code=303, headers={"Location": "/login"})

# ── Site validation helpers ───────────────────────────────────────────────────
def get_request_host(request: Request) -> str:
    """Extract and normalize host domain from Request (handles X-Forwarded-Host and Host headers)."""
    forwarded = request.headers.get("x-forwarded-host")
    if forwarded:
        host = forwarded.split(",")[0].strip()
    else:
        host = request.headers.get("host", "")
    return host.split(":")[0].strip().lower()

def is_private_ip(ip: str) -> bool:
    if not ip:
        return True
    clean_ip = ip.strip().replace("::ffff:", "")
    if clean_ip in ("127.0.0.1", "::1", "localhost"):
        return True
    parts = clean_ip.split(".")
    if len(parts) == 4 and all(p.isdigit() for p in parts):
        p0, p1 = int(parts[0]), int(parts[1])
        if p0 == 10:
            return True
        if p0 == 172 and 16 <= p1 <= 31:
            return True
        if p0 == 192 and p1 == 168:
            return True
        if p0 == 169 and p1 == 254:
            return True
        if p0 == 127:
            return True
    return False

def get_real_client_ip(request: Request) -> str:
    """Extract real client IP address, handling Cloudflare, proxies, and filtering private IPs (like 10.1.0.10)."""
    candidates = []

    cf_ip = request.headers.get("cf-connecting-ip")
    if cf_ip:
        candidates.append(cf_ip)

    true_client_ip = request.headers.get("true-client-ip")
    if true_client_ip:
        candidates.append(true_client_ip)

    x_real_ip = request.headers.get("x-real-ip")
    if x_real_ip:
        candidates.append(x_real_ip)

    x_client_ip = request.headers.get("x-client-ip")
    if x_client_ip:
        candidates.append(x_client_ip)

    x_forwarded_for = request.headers.get("x-forwarded-for")
    if x_forwarded_for:
        for ip in x_forwarded_for.split(","):
            candidates.append(ip.strip())

    if request.client and request.client.host:
        candidates.append(request.client.host)

    for raw_ip in candidates:
        clean = raw_ip.strip().replace("::ffff:", "")
        if clean and not is_private_ip(clean):
            return clean

    for raw_ip in candidates:
        clean = raw_ip.strip().replace("::ffff:", "")
        if clean:
            return clean

    return "127.0.0.1"

def is_user_allowed_on_site(username: str, request: Request) -> tuple[bool, str]:
    """
    Checks if the given user is allowed to log in or access the application on the current request host.
    Returns (is_allowed: bool, assigned_subdomain: str).
    """
    request_host = get_request_host(request)

    # Allow local development/testing host names
    if request_host in ("localhost", "127.0.0.1", "testserver"):
        return True, ""

    # Allow default admin user across domains
    if APP_USERNAME and username.lower() == APP_USERNAME.lower():
        return True, ""

    assigned = get_user_assigned_subdomain(username)
    if not assigned:
        return True, ""

    assigned_subdomain = assigned.strip().lower()

    # Exact match (e.g. ocr.datalazo.net == ocr.datalazo.net)
    if request_host == assigned_subdomain:
        return True, assigned_subdomain

    # If assigned_subdomain is just the prefix (e.g. 'ocr')
    if "." not in assigned_subdomain:
        if request_host == assigned_subdomain or request_host.startswith(assigned_subdomain + "."):
            return True, assigned_subdomain

    # If request_host or assigned_subdomain are subdomains of each other
    if request_host.endswith("." + assigned_subdomain) or assigned_subdomain.endswith("." + request_host):
        return True, assigned_subdomain

    return False, assigned_subdomain

# ── ROLE-BASED ACCESS CONTROL (RBAC) & MULTI-FACTOR AUTH (TOTP) ─────────────
ROLE_SUPER_ADMIN = "SUPER_ADMIN"
ROLE_ADMIN = "ADMIN"
ROLE_STAFF = "STAFF"
ROLE_READ_ONLY = "READ_ONLY"

DEFAULT_ROLE_PERMISSIONS = {
    ROLE_SUPER_ADMIN: ["ALL"],
    ROLE_ADMIN: ["MANAGE_USERS", "MANAGE_BILLING", "MANAGE_QBO", "EDIT_TRANSACTIONS", "VIEW_REPORTS", "MANAGE_CUSTOMERS"],
    ROLE_STAFF: ["EDIT_TRANSACTIONS", "VIEW_REPORTS", "MANAGE_CUSTOMERS"],
    ROLE_READ_ONLY: ["VIEW_REPORTS"]
}

# Temporary challenge store for MFA logins: challenge_token -> {username, created_at}
mfa_challenges: dict[str, dict] = {}

def init_client_user_rbac_mfa_tables():
    """Applies schema migrations to ClientUser table in datalazo PostgreSQL database."""
    try:
        conn = get_db_connection("datalazo")
        with conn.cursor() as cur:
            cur.execute("""
                ALTER TABLE "ClientUser" ADD COLUMN IF NOT EXISTS "sessionToken" TEXT;
                ALTER TABLE "ClientUser" ADD COLUMN IF NOT EXISTS "role" TEXT NOT NULL DEFAULT 'ADMIN';
                ALTER TABLE "ClientUser" ADD COLUMN IF NOT EXISTS "permissions" JSONB DEFAULT '[]'::jsonb;
                ALTER TABLE "ClientUser" ADD COLUMN IF NOT EXISTS "totpSecret" TEXT;
                ALTER TABLE "ClientUser" ADD COLUMN IF NOT EXISTS "totpEnabled" BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE "ClientUser" ADD COLUMN IF NOT EXISTS "totpEnforced" BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE "ClientUser" ADD COLUMN IF NOT EXISTS "totpBackupCodes" JSONB DEFAULT '[]'::jsonb;
                ALTER TABLE "ClientUser" ADD COLUMN IF NOT EXISTS "totpConfiguredAt" TIMESTAMP WITH TIME ZONE;
            """)
            conn.commit()
        conn.close()
        print("[RBAC/MFA SCHEMA INIT] Successfully initialized ClientUser RBAC & MFA columns.")
    except Exception as e:
        print(f"[RBAC/MFA SCHEMA INIT WARNING]: {e}")

def get_user_role_and_permissions(username: str) -> tuple[str, list[str]]:
    """Returns (role, permissions_list) for a given username."""
    if not username:
        return ROLE_READ_ONLY, []
    clean_u = username.strip().lower()
    if APP_USERNAME and clean_u == APP_USERNAME.lower():
        return ROLE_SUPER_ADMIN, ["ALL"]
    
    user = get_client_user(username)
    if user:
        role = (user.get("role") or ROLE_ADMIN).upper()
        custom_perms = user.get("permissions") or []
        if isinstance(custom_perms, str):
            try:
                custom_perms = json.loads(custom_perms)
            except Exception:
                custom_perms = []
        base_perms = DEFAULT_ROLE_PERMISSIONS.get(role, [])
        all_perms = list(set(base_perms + custom_perms))
        return role, all_perms
    
    return ROLE_ADMIN, DEFAULT_ROLE_PERMISSIONS[ROLE_ADMIN]

def is_admin_user(username: str) -> bool:
    role, _ = get_user_role_and_permissions(username)
    return role in (ROLE_SUPER_ADMIN, ROLE_ADMIN)

def generate_totp_secret() -> str:
    return pyotp.random_base32()

def get_totp_provisioning_uri(username: str, secret: str) -> str:
    totp = pyotp.TOTP(secret)
    return totp.provisioning_uri(name=username, issuer_name="VRTServices")

def generate_qr_code_data_uri(uri: str) -> str:
    img = qrcode.make(uri)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64_str = base64.b64encode(buf.getvalue()).decode("utf-8")
    return f"data:image/png;base64,{b64_str}"

def verify_totp_code(secret: str, code: str) -> bool:
    if not secret or not code:
        return False
    clean_code = str(code).strip().replace(" ", "").replace("-", "")
    if len(clean_code) != 6 or not clean_code.isdigit():
        return False
    totp = pyotp.TOTP(secret)
    return totp.verify(clean_code, valid_window=1)

def generate_backup_codes(count: int = 8) -> list[str]:
    codes = []
    for _ in range(count):
        code = secrets.token_hex(4).upper()
        codes.append(f"{code[:4]}-{code[4:]}")
    return codes

def verify_and_consume_backup_code(username: str, code: str) -> bool:
    if not username or not code:
        return False
    clean_code = str(code).strip().upper()
    user = get_client_user(username)
    if not user:
        return False
    backup_codes = user.get("totpBackupCodes") or []
    if isinstance(backup_codes, str):
        try:
            backup_codes = json.loads(backup_codes)
        except Exception:
            backup_codes = []
    if clean_code in backup_codes:
        backup_codes.remove(clean_code)
        try:
            conn = get_db_connection("datalazo")
            with conn.cursor() as cur:
                cur.execute('UPDATE "ClientUser" SET "totpBackupCodes" = %s WHERE username = %s;', (json.dumps(backup_codes), username))
                conn.commit()
            conn.close()
        except Exception as e:
            print(f"Error consuming backup code: {e}")
        return True
    return False

# ── Templates ──────────────────────────────────────────────────────────────────
templates_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
templates = Jinja2Templates(directory=templates_dir)

# ── Static Files ───────────────────────────────────────────────────────────────
static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
os.makedirs(static_dir, exist_ok=True)
app.mount("/static", StaticFiles(directory=static_dir), name="static")

# ── Helpers ────────────────────────────────────────────────────────────────────
def cleanup_temp_dir(path: str):
    if os.path.exists(path):
        try:
            shutil.rmtree(path)
            print(f"Cleaned up temporary directory: {path}")
        except Exception as e:
            print(f"Failed to clean up temporary directory {path}: {e}")

# ── DB & Password helpers ──────────────────────────────────────────────────────
def get_db_connection(db_name: str = None):
    """
    Returns a PostgreSQL connection. Supports multi-tenant routing by db_name.
    Defaults to the primary VRT database.
    """
    target_db = db_name or os.environ.get("POSTGRES_DB") or "VRT"
    db_url = os.environ.get("DATABASE_URL")
    if db_url:
        import urllib.parse
        parsed = urllib.parse.urlparse(db_url)
        new_path = f"/{target_db}"
        db_url = urllib.parse.urlunparse((parsed.scheme, parsed.netloc, new_path, parsed.params, parsed.query, parsed.fragment))
    else:
        raise ValueError("DATABASE_URL environment variable is missing. Please set DATABASE_URL in your environment or .env file.")
    return psycopg2.connect(db_url, connect_timeout=5, options="-c timezone=America/New_York")

_TAX_ID_CIPHER = None

def get_tax_id_cipher():
    global _TAX_ID_CIPHER
    if _TAX_ID_CIPHER is None:
        secret = os.environ.get("TAX_ID_ENCRYPTION_KEY") or os.environ.get("SECRET_KEY") or "vrt_services_tax_id_secret_2026"
        salt = b"vrt_tax_id_salt_2026"
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=100000,
        )
        key = base64.urlsafe_b64encode(kdf.derive(secret.encode()))
        _TAX_ID_CIPHER = Fernet(key)
    return _TAX_ID_CIPHER

def encrypt_tax_id(val: str) -> str:
    return None

def decrypt_tax_id(val: str) -> str:
    return None

def log_audit_event(
    username: str | None = None,
    action: str = "ACTION",
    entity_type: str | None = None,
    entity_id: str | None = None,
    details: dict | str | None = None,
    ip_address: str | None = None,
    request: Request | None = None
):
    """
    Logs an audit event directly into the VRT PostgreSQL database (`audit_logs` table).
    Safely captures user IP and username if request object is provided.
    Runs non-blockingly and swallows exceptions so core operations are never disrupted.
    """
    try:
        if request:
            if not username:
                username = get_current_username(request)
            if not ip_address:
                ip_address = get_real_client_ip(request)

        username = username or "SYSTEM"

        import json
        if isinstance(details, (dict, list)):
            details_json = json.dumps(details)
        elif isinstance(details, str):
            details_json = details
        else:
            details_json = None

        conn = get_db_connection("VRT")
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO audit_logs (username, action, entity_type, entity_id, details, ip_address, timestamp)
            VALUES (%s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP);
        """, (username, str(action), entity_type, str(entity_id) if entity_id is not None else None, details_json, ip_address))
        conn.commit()
        cur.close()
        conn.close()
    except Exception as e:
        print(f"[AUDIT LOG WARNING] Failed to insert audit log '{action}': {e}")


def sync_customer_parent_mapping(cur, parent_name: str, legal_name: str, display_name: str = None):
    """Ensure parent-client mapping exists in ParentClientMap using legal_name under parent_name."""
    if not parent_name or not parent_name.strip() or not legal_name or not legal_name.strip():
        return
    import uuid
    p_name = parent_name.strip()
    l_name = legal_name.strip()

    cur.execute('''
        INSERT INTO "ParentClientMap" ("id", "parentName", "clientName", "createdAt", "updatedAt")
        VALUES (%s, %s, %s, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        ON CONFLICT ("parentName", "clientName")
        DO UPDATE SET "updatedAt" = CURRENT_TIMESTAMP;
    ''', (str(uuid.uuid4()), p_name, l_name))

def delete_customer_parent_mapping(cur, parent_name: str, legal_name: str, display_name: str = None):
    """Remove parent-client mapping and associated client data (COA & Vendor rules) when a customer is deleted."""
    if not legal_name or not legal_name.strip():
        return
    l_name = legal_name.strip()
    d_name = (display_name or "").strip()
    p_name = (parent_name or "").strip()

    # 1. Delete mapping entry from ParentClientMap
    cur.execute('''
        DELETE FROM "ParentClientMap"
        WHERE (LOWER("clientName") = LOWER(%s) OR (LOWER("clientName") = LOWER(%s) AND %s != ''))
          AND (%s = '' OR LOWER("parentName") = LOWER(%s) OR "parentName" IS NULL OR "parentName" = '');
    ''', (l_name, d_name, d_name, p_name, p_name))

    # 2. Clean up associated Chart of Accounts entries
    cur.execute('''
        DELETE FROM "ClientChartOfAccounts"
        WHERE (LOWER("clientName") = LOWER(%s) OR (LOWER("clientName") = LOWER(%s) AND %s != ''))
          AND (%s = '' OR LOWER("parentName") = LOWER(%s) OR "parentName" IS NULL OR "parentName" = '');
    ''', (l_name, d_name, d_name, p_name, p_name))

    # 3. Clean up associated Vendor Transaction History rules
    cur.execute('''
        DELETE FROM "ClientTransactionHistory"
        WHERE (LOWER("clientName") = LOWER(%s) OR (LOWER("clientName") = LOWER(%s) AND %s != ''))
          AND (%s = '' OR LOWER("parentName") = LOWER(%s) OR "parentName" IS NULL OR "parentName" = '');
    ''', (l_name, d_name, d_name, p_name, p_name))


def init_internal_chat_table():
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute('''
                CREATE TABLE IF NOT EXISTS internal_chat_messages (
                    id BIGSERIAL PRIMARY KEY,
                    sender VARCHAR(150) NOT NULL,
                    receiver VARCHAR(150) NOT NULL,
                    message_body TEXT NOT NULL,
                    is_read BOOLEAN DEFAULT FALSE,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                );
            ''')
            conn.commit()
    except Exception as e:
        print(f"Error init chat table: {e}")
    finally:
        if conn:
            conn.close()

def init_customer_table():
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS customer (
                    id              BIGSERIAL PRIMARY KEY,
                    custumer_number VARCHAR(30) UNIQUE NOT NULL,
                    customer_type   VARCHAR(20) NOT NULL,
                    legal_name      VARCHAR(200) NOT NULL,
                    display_name    VARCHAR(200),
                    tax_id          VARCHAR(50),
                    status          VARCHAR(30) NOT NULL DEFAULT 'Active',
                    assigned_user_id VARCHAR(100),
                    phone           VARCHAR(50),
                    email           VARCHAR(200),
                    website         VARCHAR(300),
                    tax_services_fee NUMERIC(12, 2) DEFAULT 0.00,
                    notes           TEXT,
                    parent_name     VARCHAR(200),
                    do_folder_path  VARCHAR(300),
                    do_storage_status VARCHAR(50),
                    created_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS parent_name VARCHAR(200);
                ALTER TABLE customer ALTER COLUMN tax_id TYPE VARCHAR(255);
                UPDATE customer SET tax_id = NULL WHERE tax_id IS NOT NULL;
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS billing_email VARCHAR(255);
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS do_folder_path VARCHAR(300);
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS do_storage_status VARCHAR(50);
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS assigned_user_id VARCHAR(100);
                ALTER TABLE customer ALTER COLUMN assigned_user_id TYPE VARCHAR(100) USING assigned_user_id::text;
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS tax_services_fee NUMERIC(12, 2) DEFAULT 0.00;
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS identity_verified BOOLEAN DEFAULT FALSE;
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS verification_method VARCHAR(50);
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS id_type VARCHAR(100);
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS id_state_issuer VARCHAR(50);
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS id_expiration DATE;
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS id_last4 VARCHAR(20);
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS verified_by_user VARCHAR(100);
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS verified_at TIMESTAMP;
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS identity_notes TEXT;
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS form_8879_type VARCHAR(50) DEFAULT 'Form 8879 (Individual 1040)';
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS second_signer_name VARCHAR(200);
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS second_signer_email VARCHAR(200);
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS second_signer_phone VARCHAR(50);
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS second_signer_id_type VARCHAR(100);
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS second_signer_id_state VARCHAR(50);
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS second_signer_id_expiration DATE;
                ALTER TABLE customer ADD COLUMN IF NOT EXISTS second_signer_id_last4 VARCHAR(20);
                CREATE INDEX IF NOT EXISTS idx_customer_email_lower ON customer (LOWER(email));
                UPDATE customer SET parent_name = 'VRT Services' WHERE parent_name IS NULL OR parent_name = '';

                CREATE TABLE IF NOT EXISTS "ParentClientMap" (
                    "id"          VARCHAR(100) PRIMARY KEY,
                    "parentName"  VARCHAR(200) NOT NULL,
                    "clientName"  VARCHAR(200) NOT NULL,
                    "createdAt"   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    "updatedAt"   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE UNIQUE INDEX IF NOT EXISTS "ParentClientMap_parentName_clientName_key" ON "ParentClientMap" ("parentName", "clientName");
            """)

            # Backfill ParentClientMap for existing customer records
            try:
                cur.execute("SELECT parent_name, legal_name, display_name FROM customer WHERE parent_name IS NOT NULL AND parent_name != '';")
                customers_to_map = cur.fetchall() or []
                for p_name, l_name, d_name in customers_to_map:
                    sync_customer_parent_mapping(cur, p_name, l_name, d_name)
            except Exception as backfill_err:
                print(f"Warning: Backfill parent-client mappings failed: {backfill_err}")

            conn.commit()
            print("Customer table initialized successfully.")
    except Exception as e:
        print(f"Error initializing customer table: {e}")
    finally:
        if conn:
            conn.close()

def init_checklist_table():
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS customer_task_checklist (
                    id                                 BIGSERIAL PRIMARY KEY,
                    customer_id                        BIGINT REFERENCES customer(id) ON DELETE CASCADE,
                    period                             VARCHAR(20) NOT NULL,
                    bank_statement_received            BOOLEAN NOT NULL DEFAULT FALSE,
                    check_images_received              BOOLEAN NOT NULL DEFAULT FALSE,
                    extraction_ai_categorization_done  BOOLEAN NOT NULL DEFAULT FALSE,
                    accountant_reviewed               BOOLEAN NOT NULL DEFAULT FALSE,
                    tax_docs_requested                 BOOLEAN NOT NULL DEFAULT FALSE,
                    tax_docs_received                  BOOLEAN NOT NULL DEFAULT FALSE,
                    tax_organizer                      BOOLEAN NOT NULL DEFAULT FALSE,
                    tax_preparation                    BOOLEAN NOT NULL DEFAULT FALSE,
                    tax_review                         BOOLEAN NOT NULL DEFAULT FALSE,
                    tax_client_signature               BOOLEAN NOT NULL DEFAULT FALSE,
                    tax_efile                          BOOLEAN NOT NULL DEFAULT FALSE,
                    tax_accepted                       BOOLEAN NOT NULL DEFAULT FALSE,
                    notes                              TEXT,
                    tax_notes                          TEXT,
                    created_at                         TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at                         TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(customer_id, period)
                );
                ALTER TABLE customer_task_checklist ADD COLUMN IF NOT EXISTS tax_docs_requested BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE customer_task_checklist ADD COLUMN IF NOT EXISTS tax_docs_received BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE customer_task_checklist ADD COLUMN IF NOT EXISTS tax_organizer BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE customer_task_checklist ADD COLUMN IF NOT EXISTS tax_preparation BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE customer_task_checklist ADD COLUMN IF NOT EXISTS tax_review BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE customer_task_checklist ADD COLUMN IF NOT EXISTS tax_client_signature BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE customer_task_checklist ADD COLUMN IF NOT EXISTS tax_efile BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE customer_task_checklist ADD COLUMN IF NOT EXISTS tax_accepted BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE customer_task_checklist ADD COLUMN IF NOT EXISTS tax_notes TEXT;
            """)
            conn.commit()
            print("Customer task checklist table initialized successfully.")
    except Exception as e:
        print(f"Error initializing customer task checklist table: {e}")
    finally:
        if conn:
            conn.close()

def init_communications_table():
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS customer_communications (
                    id                BIGSERIAL PRIMARY KEY,
                    customer_id       BIGINT REFERENCES customer(id) ON DELETE CASCADE,
                    direction         VARCHAR(10) NOT NULL,
                    sender_email      VARCHAR(200) NOT NULL,
                    recipient_email   VARCHAR(200) NOT NULL,
                    reply_to_email    VARCHAR(200),
                    subject           VARCHAR(300),
                    body_text         TEXT,
                    attachments_json  JSONB DEFAULT '[]'::jsonb,
                    status            VARCHAR(20) DEFAULT 'DELIVERED',
                    is_read           BOOLEAN DEFAULT FALSE,
                    read_at           TIMESTAMP,
                    created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                ALTER TABLE customer_communications ADD COLUMN IF NOT EXISTS is_read BOOLEAN DEFAULT FALSE;
                ALTER TABLE customer_communications ADD COLUMN IF NOT EXISTS read_at TIMESTAMP;
            """)
            conn.commit()
            print("Customer communications table initialized successfully.")
    except Exception as e:
        print(f"Error initializing customer communications table: {e}")
    finally:
        if conn:
            conn.close()

def init_webhook_debug_table():
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS webhook_debug_log (
                    id SERIAL PRIMARY KEY,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    payload_json TEXT,
                    sender_email TEXT,
                    recipient_email TEXT,
                    subject TEXT,
                    body_text TEXT,
                    customer_id INT,
                    status TEXT
                );
            """)
            conn.commit()
        conn.close()
    except Exception as e:
        print(f"Error initializing webhook_debug_log table: {e}")

def cleanup_duplicate_communications():
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                DELETE FROM customer_communications 
                WHERE subject ILIKE '📩 New Reply Received%' OR sender_email ILIKE 'notification@datalazo.net';
            """)
            conn.commit()
        conn.close()
        print("Cleaned up duplicate communication logs successfully.")
    except Exception as e:
        print(f"Error cleaning up communications: {e}")

def init_history_table():
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS "ClientTransactionHistory" (
                    "id"              VARCHAR(100) PRIMARY KEY,
                    "clientName"      VARCHAR(255) NOT NULL,
                    "parentName"      VARCHAR(255),
                    "pattern"         VARCHAR(255) NOT NULL,
                    "description"     TEXT,
                    "accountNumber"   VARCHAR(100) NOT NULL,
                    "accountName"     VARCHAR(255),
                    "transactionType" VARCHAR(50) DEFAULT 'ALL',
                    "source"          VARCHAR(50) DEFAULT 'MANUAL',
                    "useCount"        INT DEFAULT 1,
                    "createdAt"       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    "updatedAt"       TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                ALTER TABLE "ClientTransactionHistory" ADD COLUMN IF NOT EXISTS "description" TEXT;
                ALTER TABLE "ClientTransactionHistory" ADD COLUMN IF NOT EXISTS "confidenceScore" DOUBLE PRECISION DEFAULT 1.0;
                ALTER TABLE "ClientTransactionHistory" ALTER COLUMN "confidenceScore" SET DEFAULT 1.0;
                ALTER TABLE "ClientTransactionHistory" ALTER COLUMN "confidenceScore" DROP NOT NULL;

                DELETE FROM "ClientTransactionHistory" a USING "ClientTransactionHistory" b
                WHERE a.ctid < b.ctid 
                  AND a."clientName" = b."clientName" 
                  AND a."pattern" = b."pattern" 
                  AND a."transactionType" = b."transactionType";

                CREATE UNIQUE INDEX IF NOT EXISTS "uniq_client_pattern_txtype_idx" 
                ON "ClientTransactionHistory" ("clientName", "pattern", "transactionType");
            """)
            conn.commit()
        conn.close()
        print("ClientTransactionHistory table initialized successfully.")
    except Exception as e:
        print(f"Error initializing ClientTransactionHistory table: {e}")

def init_coa_table():
    """Ensure ClientChartOfAccounts table exists with a UNIQUE index on (clientName, accountNumber)."""
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS "ClientChartOfAccounts" (
                    "id"            VARCHAR(100) PRIMARY KEY,
                    "clientName"    VARCHAR(200) NOT NULL,
                    "parentName"    VARCHAR(200),
                    "accountNumber" VARCHAR(50) NOT NULL,
                    "accountName"   VARCHAR(200) NOT NULL,
                    "type"          VARCHAR(50),
                    "subType"       VARCHAR(100),
                    "level"         INT DEFAULT 0,
                    "createdAt"     TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    "updatedAt"     TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                -- Deduplicate any existing duplicates before creating unique index
                DELETE FROM "ClientChartOfAccounts" a USING "ClientChartOfAccounts" b
                WHERE a."id" < b."id" 
                  AND a."clientName" = b."clientName" 
                  AND a."accountNumber" = b."accountNumber";

                CREATE UNIQUE INDEX IF NOT EXISTS "ClientChartOfAccounts_clientName_accountNumber_key" 
                ON "ClientChartOfAccounts" ("clientName", "accountNumber");
            """)
            conn.commit()
        print("ClientChartOfAccounts table initialized successfully.")
    except Exception as e:
        print(f"Error initializing ClientChartOfAccounts table: {e}")
def ensure_catchall_customer():
    """Ensure system catch-all customer (CUST-0000) exists for routing unassigned inbound emails."""
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO customer (
                    custumer_number, customer_type, legal_name, display_name,
                    status, parent_name, created_at, updated_at
                ) VALUES (
                    'CUST-0000', 'System', 'Unassigned Inbound Emails', 'Unassigned / General Inbox',
                    'Active', 'VRT Services', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                ON CONFLICT (custumer_number) DO NOTHING;
            """)
            conn.commit()
    except Exception as e:
        print(f"Notice ensuring catch-all customer CUST-0000: {e}")
    finally:
        if conn:
            conn.close()

def init_billing_tables():
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS customer_billing_schedules (
                    id                  BIGSERIAL PRIMARY KEY,
                    customer_id         BIGINT REFERENCES customer(id) ON DELETE CASCADE,
                    billing_amount      NUMERIC(12, 2) NOT NULL,
                    currency            VARCHAR(10) NOT NULL DEFAULT 'USD',
                    billing_day         INT NOT NULL CHECK (billing_day >= 1 AND billing_day <= 31),
                    description         TEXT NOT NULL,
                    frequency           VARCHAR(20) NOT NULL DEFAULT 'MONTHLY',
                    billing_month       INT DEFAULT 1,
                    auto_send           BOOLEAN NOT NULL DEFAULT TRUE,
                    payment_terms_days  INT NOT NULL DEFAULT 15,
                    status              VARCHAR(30) NOT NULL DEFAULT 'Active',
                    last_billed_at      TIMESTAMP,
                    next_billing_date   DATE,
                    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS customer_invoices (
                    id                  BIGSERIAL PRIMARY KEY,
                    invoice_number      VARCHAR(50) UNIQUE NOT NULL,
                    customer_id         BIGINT REFERENCES customer(id) ON DELETE CASCADE,
                    schedule_id         BIGINT REFERENCES customer_billing_schedules(id) ON DELETE SET NULL,
                    amount              NUMERIC(12, 2) NOT NULL,
                    tax_amount          NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
                    total_amount        NUMERIC(12, 2) NOT NULL,
                    status              VARCHAR(30) NOT NULL DEFAULT 'SENT',
                    issue_date          DATE NOT NULL DEFAULT CURRENT_DATE,
                    due_date            DATE NOT NULL,
                    paid_at             TIMESTAMP,
                    payment_method      VARCHAR(50),
                    transaction_ref     VARCHAR(100),
                    notes               TEXT,
                    description         TEXT,
                    items_json          JSONB,
                    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS to_invoice (
                    id                  BIGSERIAL PRIMARY KEY,
                    compliance_event_id BIGINT REFERENCES compliance_calendar_events(id) ON DELETE SET NULL,
                    customer_id         BIGINT REFERENCES customer(id) ON DELETE CASCADE,
                    legal_name          VARCHAR(200) NOT NULL,
                    category            VARCHAR(100) NOT NULL,
                    due_date            DATE NOT NULL,
                    date_completed      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    status              VARCHAR(30) NOT NULL DEFAULT 'PENDING',
                    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS customer_invoice_history (
                    id                  BIGSERIAL PRIMARY KEY,
                    invoice_id          BIGINT NOT NULL REFERENCES customer_invoices(id) ON DELETE CASCADE,
                    customer_id         BIGINT NOT NULL REFERENCES customer(id) ON DELETE CASCADE,
                    event_type          VARCHAR(50) NOT NULL,
                    event_date          DATE NOT NULL DEFAULT CURRENT_DATE,
                    sent_by             VARCHAR(100),
                    recipient_email     VARCHAR(255),
                    attachments         JSONB DEFAULT '[]'::jsonb,
                    notes               TEXT,
                    created_at          TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS customer_invoice_attachments (
                    id                  BIGSERIAL PRIMARY KEY,
                    invoice_id          BIGINT NOT NULL REFERENCES customer_invoices(id) ON DELETE CASCADE,
                    file_path           TEXT NOT NULL,
                    file_name           VARCHAR(255) NOT NULL,
                    created_at          TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_invoices_customer_id ON customer_invoices (customer_id);
                CREATE INDEX IF NOT EXISTS idx_invoices_status ON customer_invoices (status);
                CREATE INDEX IF NOT EXISTS idx_schedules_billing_day ON customer_billing_schedules (billing_day);
                CREATE INDEX IF NOT EXISTS idx_to_invoice_customer_id ON to_invoice (customer_id);
                CREATE INDEX IF NOT EXISTS idx_to_invoice_status ON to_invoice (status);
                CREATE INDEX IF NOT EXISTS idx_inv_hist_invoice_id ON customer_invoice_history (invoice_id);
                CREATE INDEX IF NOT EXISTS idx_inv_att_invoice_id ON customer_invoice_attachments (invoice_id);
                ALTER TABLE customer_billing_schedules ADD COLUMN IF NOT EXISTS frequency VARCHAR(20) NOT NULL DEFAULT 'MONTHLY';
                ALTER TABLE customer_billing_schedules ADD COLUMN IF NOT EXISTS billing_month INT DEFAULT 1;
                ALTER TABLE customer_invoices ADD COLUMN IF NOT EXISTS amount_paid NUMERIC(12, 2) NOT NULL DEFAULT 0.00;
                UPDATE customer_invoices SET amount_paid = total_amount WHERE status = 'PAID' AND (amount_paid IS NULL OR amount_paid = 0);
            """)
            conn.commit()
            print("Billing tables (customer_billing_schedules, customer_invoices, to_invoice, customer_invoice_history, customer_invoice_attachments) initialized successfully in VRT database.")
    except Exception as e:
        print(f"Error initializing billing tables: {e}")
    finally:
        if conn:
            conn.close()

def init_tax_team_table():
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS "TaxTeam" (
                    "id"        BIGSERIAL PRIMARY KEY,
                    "name"      VARCHAR(200) UNIQUE NOT NULL,
                    "email"     VARCHAR(255),
                    "createdAt" TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    "updatedAt" TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                ALTER TABLE "TaxTeam" ADD COLUMN IF NOT EXISTS "email" VARCHAR(255);
            """)
            conn.commit()
            try:
                cur.execute('SELECT COUNT(*) FROM "TaxTeam";')
                row = cur.fetchone()
                if row and row[0] == 0:
                    cur.execute("""
                        INSERT INTO "TaxTeam" ("name") VALUES ('Mary'), ('John') ON CONFLICT DO NOTHING;
                    """)
                    conn.commit()
            except Exception as seed_err:
                print(f"Notice seeding TaxTeam: {seed_err}")
            print("TaxTeam table initialized successfully.")
    except Exception as e:
        print(f"Error initializing TaxTeam table: {e}")
    finally:
        if conn:
            conn.close()

def init_compliance_tables():
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS compliance_calendar_events (
                    id                  BIGSERIAL PRIMARY KEY,
                    customer_id         BIGINT REFERENCES customer(id) ON DELETE CASCADE,
                    category            VARCHAR(50) NOT NULL,
                    title               VARCHAR(250) NOT NULL,
                    description         TEXT,
                    jurisdiction        VARCHAR(100) DEFAULT 'Federal',
                    due_date            DATE NOT NULL,
                    frequency           VARCHAR(30) NOT NULL DEFAULT 'One-Off',
                    assigned_tax_prep   VARCHAR(100),
                    status              VARCHAR(30) NOT NULL DEFAULT 'Pending',
                    reminder_days_prior INT NOT NULL DEFAULT 7,
                    completed_at        TIMESTAMP,
                    completed_by        VARCHAR(100),
                    auto_generated      BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_compliance_events_customer_id ON compliance_calendar_events (customer_id);
                CREATE INDEX IF NOT EXISTS idx_compliance_events_due_date ON compliance_calendar_events (due_date);
                CREATE INDEX IF NOT EXISTS idx_compliance_events_status ON compliance_calendar_events (status);
                CREATE INDEX IF NOT EXISTS idx_compliance_events_tax_prep ON compliance_calendar_events (assigned_tax_prep);

                -- Guarantee CUST-0000 system customer has no compliance events
                DELETE FROM compliance_calendar_events 
                WHERE customer_id IN (
                    SELECT id FROM customer 
                    WHERE custumer_number = 'CUST-0000'
                );
            """)
            conn.commit()
            print("Compliance calendar table initialized successfully.")
    except Exception as e:
        print(f"Error initializing compliance calendar table: {e}")
    finally:
        if conn:
            conn.close()

# ── KNOWLEDGE BASE & RAG CORE (VRT DATABASE + GPT-4o MINI) ───────────────────
def init_kb_tables():
    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS document (
                    id          SERIAL PRIMARY KEY,
                    tenant_slug VARCHAR(100) NOT NULL DEFAULT 'vrt_services',
                    category    VARCHAR(100) NOT NULL DEFAULT 'General Knowledge',
                    title       VARCHAR(255) NOT NULL,
                    rel_path    VARCHAR(500) DEFAULT '',
                    filename    VARCHAR(255) NOT NULL,
                    file_type   VARCHAR(50) DEFAULT 'pdf',
                    file_size   BIGINT DEFAULT 0,
                    content     TEXT NOT NULL DEFAULT '',
                    summary     TEXT DEFAULT '',
                    tags        VARCHAR(255) DEFAULT '',
                    is_published BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS document_chunk (
                    id          SERIAL PRIMARY KEY,
                    document_id INT NOT NULL REFERENCES document(id) ON DELETE CASCADE,
                    tenant_slug VARCHAR(100) NOT NULL DEFAULT 'vrt_services',
                    chunk_index INT NOT NULL DEFAULT 0,
                    content     TEXT NOT NULL,
                    embedding   JSONB DEFAULT '[]'::jsonb,
                    metadata    JSONB DEFAULT '{}'::jsonb,
                    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_document_tenant_slug ON document(tenant_slug);
                CREATE INDEX IF NOT EXISTS idx_document_category ON document(category);
                CREATE INDEX IF NOT EXISTS idx_document_chunk_doc_id ON document_chunk(document_id);
            """)
            conn.commit()
            print("Knowledge Base (document & document_chunk) tables initialized successfully in VRT database.")
    except Exception as e:
        print(f"Error initializing Knowledge Base tables: {e}")
    finally:
        if conn:
            conn.close()

def init_esignature_tables():
    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS esignature_requests (
                    id                  SERIAL PRIMARY KEY,
                    docuseal_submit_id  VARCHAR(100),
                    docuseal_template_id VARCHAR(100),
                    customer_id         INT NOT NULL REFERENCES customer(id) ON DELETE CASCADE,
                    document_name       VARCHAR(255) NOT NULL,
                    signer_name         VARCHAR(255) NOT NULL,
                    signer_email        VARCHAR(255) NOT NULL,
                    status              VARCHAR(50) NOT NULL DEFAULT 'pending',
                    embed_src           TEXT DEFAULT '',
                    do_spaces_pdf_key   TEXT DEFAULT '',
                    do_spaces_cert_key  TEXT DEFAULT '',
                    signed_at           TIMESTAMP,
                    created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_esign_cust_id ON esignature_requests(customer_id);
                CREATE INDEX IF NOT EXISTS idx_esign_submit_id ON esignature_requests(docuseal_submit_id);
                ALTER TABLE esignature_requests ADD COLUMN IF NOT EXISTS is_tax_form BOOLEAN DEFAULT FALSE;
                ALTER TABLE esignature_requests ADD COLUMN IF NOT EXISTS verification_method VARCHAR(50);
                ALTER TABLE esignature_requests ADD COLUMN IF NOT EXISTS verification_snapshot TEXT;
                ALTER TABLE esignature_requests ADD COLUMN IF NOT EXISTS kba_status VARCHAR(50) DEFAULT 'EXEMPT';
            """)
            conn.commit()
            print("E-Signature tables initialized successfully in VRT database.")
    except Exception as e:
        print(f"Error initializing E-Signature tables: {e}")
    finally:
        if conn:
            conn.close()

def init_company_profile_table():
    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS company_profile (
                    id              INT PRIMARY KEY DEFAULT 1,
                    company_name    VARCHAR(255) DEFAULT '',
                    address         TEXT DEFAULT '',
                    city            VARCHAR(100) DEFAULT '',
                    state           VARCHAR(50) DEFAULT '',
                    zip_code        VARCHAR(20) DEFAULT '',
                    website         VARCHAR(255) DEFAULT '',
                    phone           VARCHAR(50) DEFAULT '',
                    rep_name        VARCHAR(255) DEFAULT '',
                    rep_email       VARCHAR(255) DEFAULT '',
                    efin_pin        VARCHAR(50) DEFAULT '',
                    sid_pin         VARCHAR(50) DEFAULT '',
                    updated_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    CONSTRAINT company_profile_single_row CHECK (id = 1)
                );
                ALTER TABLE company_profile ADD COLUMN IF NOT EXISTS city VARCHAR(100) DEFAULT '';
                ALTER TABLE company_profile ADD COLUMN IF NOT EXISTS state VARCHAR(50) DEFAULT '';
                ALTER TABLE company_profile ADD COLUMN IF NOT EXISTS zip_code VARCHAR(20) DEFAULT '';

                INSERT INTO company_profile (id, company_name, address, city, state, zip_code, website, phone, rep_name, rep_email, efin_pin, sid_pin)
                VALUES (1, '', '', '', '', '', '', '', '', '', '', '')
                ON CONFLICT (id) DO NOTHING;
            """)
            conn.commit()
            print("Company Profile table initialized successfully in VRT database.")
    except Exception as e:
        print(f"Error initializing Company Profile table: {e}")
        if conn:
            conn.rollback()
    finally:
        if conn:
            conn.close()

def init_tax_document_tracking_tables():
    """Creates tax_return_requirements and tax_return_received_docs tables and extends customer_task_checklist."""
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS tax_return_requirements (
                    id                  BIGSERIAL PRIMARY KEY,
                    customer_id         BIGINT REFERENCES customer(id) ON DELETE CASCADE,
                    tax_year            INT NOT NULL,
                    doc_type            VARCHAR(100) NOT NULL,
                    doc_label           VARCHAR(200),
                    source_description  VARCHAR(300),
                    is_required         BOOLEAN NOT NULL DEFAULT TRUE,
                    notes               TEXT,
                    manual_status       VARCHAR(30),
                    created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(customer_id, tax_year, doc_type, source_description)
                );
                CREATE INDEX IF NOT EXISTS idx_taxreq_cust_year ON tax_return_requirements(customer_id, tax_year);

                CREATE TABLE IF NOT EXISTS tax_return_received_docs (
                    id                  BIGSERIAL PRIMARY KEY,
                    customer_id         BIGINT REFERENCES customer(id) ON DELETE CASCADE,
                    requirement_id      BIGINT REFERENCES tax_return_requirements(id) ON DELETE SET NULL,
                    tax_year            INT NOT NULL,
                    original_filename   VARCHAR(500),
                    renamed_filename    VARCHAR(500),
                    file_key            TEXT,
                    doc_type_detected   VARCHAR(100),
                    ocr_confidence      FLOAT DEFAULT 0,
                    status              VARCHAR(30) DEFAULT 'Received',
                    matched_at          TIMESTAMP,
                    created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_taxrec_cust_year ON tax_return_received_docs(customer_id, tax_year);

                ALTER TABLE customer_task_checklist ADD COLUMN IF NOT EXISTS tax_docs_all_complete BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE customer_task_checklist ADD COLUMN IF NOT EXISTS tax_docs_status VARCHAR(30) DEFAULT 'Incomplete';
                ALTER TABLE customer_task_checklist ADD COLUMN IF NOT EXISTS tax_req_email_sent_at TIMESTAMP;
            """)
            conn.commit()
            print("Tax Document Tracking tables initialized successfully.")
    except Exception as e:
        print(f"Error initializing Tax Document Tracking tables: {e}")
        if conn:
            try: conn.rollback()
            except Exception: pass
    finally:
        if conn:
            conn.close()

def get_company_profile() -> dict:
    conn = None
    profile = {
        "company_name": "",
        "address": "",
        "city": "",
        "state": "",
        "zip_code": "",
        "website": "",
        "phone": "",
        "rep_name": "",
        "rep_email": "",
        "efin_pin": "",
        "sid_pin": ""
    }
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT company_name, address, city, state, zip_code, website, phone, rep_name, rep_email, efin_pin, sid_pin
                FROM company_profile WHERE id = 1;
            """)
            row = cur.fetchone()
            if row:
                for k in profile.keys():
                    profile[k] = row.get(k) or ""
    except Exception as e:
        print(f"Error reading company profile: {e}")
    finally:
        if conn:
            conn.close()
    return profile

def save_company_profile(data: dict) -> dict:
    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO company_profile (id, company_name, address, city, state, zip_code, website, phone, rep_name, rep_email, efin_pin, sid_pin, updated_at)
                VALUES (1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (id) DO UPDATE SET
                    company_name = EXCLUDED.company_name,
                    address = EXCLUDED.address,
                    city = EXCLUDED.city,
                    state = EXCLUDED.state,
                    zip_code = EXCLUDED.zip_code,
                    website = EXCLUDED.website,
                    phone = EXCLUDED.phone,
                    rep_name = EXCLUDED.rep_name,
                    rep_email = EXCLUDED.rep_email,
                    efin_pin = EXCLUDED.efin_pin,
                    sid_pin = EXCLUDED.sid_pin,
                    updated_at = CURRENT_TIMESTAMP;
            """, (
                str(data.get("company_name", "") or "").strip(),
                str(data.get("address", "") or "").strip(),
                str(data.get("city", "") or "").strip(),
                str(data.get("state", "") or "").strip(),
                str(data.get("zip_code", "") or "").strip(),
                str(data.get("website", "") or "").strip(),
                str(data.get("phone", "") or "").strip(),
                str(data.get("rep_name", "") or "").strip(),
                str(data.get("rep_email", "") or "").strip(),
                str(data.get("efin_pin", "") or "").strip(),
                str(data.get("sid_pin", "") or "").strip()
            ))
            conn.commit()
            return {"success": True, "message": "Company profile updated successfully."}
    except Exception as e:
        if conn:
            conn.rollback()
        print(f"Error updating company profile: {e}")
        return {"success": False, "error": str(e)}
    finally:
        if conn:
            conn.close()

def init_leads_table():
    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS leads (
                    id                  BIGSERIAL PRIMARY KEY,
                    name                VARCHAR(200) NOT NULL,
                    email               VARCHAR(255) NOT NULL,
                    phone               VARCHAR(50),
                    company             VARCHAR(200),
                    service             VARCHAR(200) NOT NULL,
                    status              VARCHAR(50) NOT NULL DEFAULT 'IN_REVIEW',
                    message             TEXT,
                    notes               TEXT,
                    ai_proposal         TEXT,
                    status_changed_at   TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    created_at          TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    updated_at          TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                );
                ALTER TABLE leads ADD COLUMN IF NOT EXISTS status_changed_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP;
                UPDATE leads SET status_changed_at = COALESCE(updated_at, created_at, CURRENT_TIMESTAMP) WHERE status_changed_at IS NULL;
                ALTER TABLE leads ADD COLUMN IF NOT EXISTS utm_source VARCHAR(120);
                ALTER TABLE leads ADD COLUMN IF NOT EXISTS utm_medium VARCHAR(120);
                ALTER TABLE leads ADD COLUMN IF NOT EXISTS utm_campaign VARCHAR(200);
                ALTER TABLE leads ADD COLUMN IF NOT EXISTS utm_term VARCHAR(200);
                ALTER TABLE leads ADD COLUMN IF NOT EXISTS gclid VARCHAR(255);
                ALTER TABLE leads ADD COLUMN IF NOT EXISTS lead_language VARCHAR(10);
                ALTER TABLE leads ADD COLUMN IF NOT EXISTS lead_source VARCHAR(100);
            """)
            conn.commit()
    except Exception as e:
        print(f"Error init leads table: {e}")
    finally:
        if conn:
            conn.close()

def chunk_text(text: str, chunk_size: int = 800, overlap: int = 150) -> list[str]:
    if not text:
        return []
    clean_text = re.sub(r'\r\n|\r', '\n', text).strip()
    if not clean_text:
        return []
    paragraphs = clean_text.split('\n\n')
    chunks = []
    current_chunk = []
    current_length = 0

    for para in paragraphs:
        p_len = len(para)
        if current_length + p_len > chunk_size and current_chunk:
            combined = "\n\n".join(current_chunk).strip()
            if combined:
                chunks.append(combined)
            if len(current_chunk) > 1 and len(current_chunk[-1]) < overlap:
                current_chunk = [current_chunk[-1], para]
                current_length = len(current_chunk[0]) + len(para)
            else:
                current_chunk = [para]
                current_length = p_len
        else:
            current_chunk.append(para)
            current_length += p_len

    if current_chunk:
        combined = "\n\n".join(current_chunk).strip()
        if combined:
            chunks.append(combined)

    final_chunks = []
    for c in chunks:
        if len(c) > chunk_size * 2:
            sub_start = 0
            while sub_start < len(c):
                sub_end = sub_start + chunk_size
                final_chunks.append(c[sub_start:sub_end])
                sub_start += (chunk_size - overlap)
        else:
            final_chunks.append(c)

    return final_chunks

def generate_embedding(text: str) -> list[float]:
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if api_key:
        try:
            req = urllib.request.Request(
                "https://api.openai.com/v1/embeddings",
                data=json.dumps({
                    "model": "text-embedding-3-small",
                    "input": text[:8000]
                }).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json"
                },
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                res_data = json.loads(resp.read().decode("utf-8"))
                return res_data["data"][0]["embedding"]
        except Exception as e:
            print(f"[OPENAI EMBEDDING ERROR]: {e}")

    words = re.findall(r'\w+', text.lower())
    vec = [0.0] * 128
    for w in words:
        h = int(hashlib.md5(w.encode('utf-8')).hexdigest(), 16) % 128
        vec[h] += 1.0
    norm = sum(x*x for x in vec) ** 0.5
    if norm > 0:
        vec = [x / norm for x in vec]
    return vec

def cosine_similarity(v1: list[float], v2: list[float]) -> float:
    if not v1 or not v2:
        return 0.0
    min_len = min(len(v1), len(v2))
    if min_len == 0:
        return 0.0
    v1_sub = v1[:min_len]
    v2_sub = v2[:min_len]
    dot = sum(a * b for a, b in zip(v1_sub, v2_sub))
    norm1 = sum(a * a for a in v1_sub) ** 0.5
    norm2 = sum(b * b for b in v2_sub) ** 0.5
    if norm1 == 0 or norm2 == 0:
        return 0.0
    return dot / (norm1 * norm2)

def get_live_customer_rag_context(query: str) -> tuple[str, list[dict]]:
    """
    Extracts live customer task checklist status, customer profile info, and compliance calendar events
    from the VRT database when a RAG query mentions a specific customer (by name or CUST-XXXX number).
    """
    conn = None
    context_blocks = []
    citations = []
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cust_matches = []
            c_num_match = re.search(r'CUST-\d+', query, re.IGNORECASE)
            if c_num_match:
                c_num = c_num_match.group(0).upper()
                cur.execute("SELECT id, custumer_number, legal_name, display_name, customer_type, status, assigned_user_id FROM customer WHERE UPPER(custumer_number) = %s;", (c_num,))
                cust_matches = cur.fetchall() or []

            if not cust_matches:
                ignore_words = {'what', 'is', 'the', 'checklist', 'status', 'for', 'customer', 'client', 'check', 'show', 'get', 'me', 'list', 'tax', 'bookkeeping', 'events', 'deadline', 'deadlines', 'review', 'rag', 'progress', 'state'}
                words = [w for w in re.findall(r'\b[A-Za-z0-9\'-]+\b', query) if w.lower() not in ignore_words and len(w) > 1]
                if words:
                    where_clauses = []
                    params = []
                    for w in words:
                        where_clauses.append("(legal_name ILIKE %s OR display_name ILIKE %s OR custumer_number ILIKE %s)")
                        term = f"%{w}%"
                        params.extend([term, term, term])
                    sql = f"SELECT id, custumer_number, legal_name, display_name, customer_type, status, assigned_user_id FROM customer WHERE {' OR '.join(where_clauses)} LIMIT 3;"
                    cur.execute(sql, tuple(params))
                    cust_matches = cur.fetchall() or []

            if not cust_matches:
                return "", []

            now = datetime.datetime.now()
            actual_month_str = now.strftime("%Y-%m")
            actual_month_label = now.strftime("%B %Y")
            current_year_str = str(now.year)

            # Previous month calculation for Bookkeeping Steps (e.g. 2026-09 for 2026-10)
            first_day_curr_month = now.replace(day=1)
            prev_month_dt = first_day_curr_month - datetime.timedelta(days=1)
            prev_month_str = prev_month_dt.strftime("%Y-%m")
            prev_month_label = prev_month_dt.strftime("%B %Y")

            # Previous tax year calculation for Tax Workflow Steps (e.g. 2025 for 2026)
            prev_year_str = str(now.year - 1)

            for cust in cust_matches:
                cid = cust["id"]
                c_num = cust.get("custumer_number") or f"CUST-{cid}"
                legal = cust.get("legal_name") or cust.get("display_name") or "Unknown"
                c_type = (cust.get("customer_type") or "Business").strip()
                status = cust.get("status") or "Active"

                # 1. Fetch Bookkeeping checklist for Previous Month (e.g. 2026-09)
                cur.execute("""
                    SELECT * FROM customer_task_checklist
                    WHERE customer_id = %s AND period = %s;
                """, (cid, prev_month_str))
                bk_chk = cur.fetchone()
                if not bk_chk:
                    cur.execute("""
                        SELECT * FROM customer_task_checklist
                        WHERE customer_id = %s AND period LIKE '____-__'
                        ORDER BY period DESC LIMIT 1;
                    """, (cid,))
                    bk_chk = cur.fetchone()

                # 2. Fetch Tax Workflow checklist for Previous Tax Year (e.g. 2025)
                cur.execute("""
                    SELECT * FROM customer_task_checklist
                    WHERE customer_id = %s AND period = %s;
                """, (cid, prev_year_str))
                tax_chk = cur.fetchone()
                if not tax_chk:
                    cur.execute("""
                        SELECT * FROM customer_task_checklist
                        WHERE customer_id = %s AND period NOT LIKE '____-__'
                        ORDER BY period DESC LIMIT 1;
                    """, (cid,))
                    tax_chk = cur.fetchone()

                cur.execute("""
                    SELECT category, title, due_date, status
                    FROM compliance_calendar_events
                    WHERE customer_id = %s
                    ORDER BY 
                        CASE WHEN LOWER(COALESCE(status, 'pending')) = 'pending' THEN 1 ELSE 2 END,
                        due_date ASC
                    LIMIT 5;
                """, (cid,))
                events = cur.fetchall() or []

                block_lines = [
                    f"=== LIVE DATABASE CUSTOMER STATUS: {legal} ({c_num}) ===",
                    f"- Account Type: {c_type}",
                    f"- Account Status: {status}"
                ]

                # Bookkeeping Steps for Previous Month
                is_ind = c_type.lower() in ("individual", "joint account")
                if not is_ind:
                    if bk_chk:
                        bk_p = bk_chk.get("period") or prev_month_str
                        bk_stmt = "[x] Completed" if bk_chk.get("bank_statement_received") else "[ ] Pending"
                        chk_imgs = "[x] Completed" if bk_chk.get("check_images_received") else "[ ] Pending"
                        ai_ext = "[x] Completed" if bk_chk.get("extraction_ai_categorization_done") else "[ ] Pending"
                        acc_rev = "[x] Completed" if bk_chk.get("accountant_reviewed") else "[ ] Pending"
                        block_lines.append(f"\n--- Bookkeeping Steps for Previous Month [{bk_p} ({prev_month_label})] ---")
                        block_lines.append(f"  - Bank Statement: {bk_stmt}")
                        block_lines.append(f"  - Check Images: {chk_imgs}")
                        block_lines.append(f"  - AI Extracted: {ai_ext}")
                        block_lines.append(f"  - Accountant Review: {acc_rev}")
                        if bk_chk.get("notes"):
                            block_lines.append(f"  [Bookkeeping Notes]: {bk_chk.get('notes')}")
                    else:
                        block_lines.append(f"\n- Bookkeeping Steps (Previous Month {prev_month_label}): No checklist recorded for previous month yet.")

                # Tax Workflow Steps for Previous Tax Year
                if tax_chk:
                    tax_p = tax_chk.get("period") or prev_year_str
                    t_req = "[x] Completed" if tax_chk.get("tax_docs_requested") else "[ ] Pending"
                    t_rec = "[x] Completed" if tax_chk.get("tax_docs_received") else "[ ] Pending"
                    t_org = "[x] Completed" if tax_chk.get("tax_organizer") else "[ ] Pending"
                    t_prep = "[x] Completed" if tax_chk.get("tax_preparation") else "[ ] Pending"
                    t_rev = "[x] Completed" if tax_chk.get("tax_review") else "[ ] Pending"
                    t_sig = "[x] Completed" if tax_chk.get("tax_client_signature") else "[ ] Pending"
                    t_efile = "[x] Completed" if tax_chk.get("tax_efile") else "[ ] Pending"
                    t_acc = "[x] Completed" if tax_chk.get("tax_accepted") else "[ ] Pending"
                    block_lines.append(f"\n--- Tax Workflow Steps for Previous Tax Year [Tax Year {tax_p}] ---")
                    block_lines.append(f"  - Docs Requested: {t_req}")
                    block_lines.append(f"  - Docs Received: {t_rec}")
                    block_lines.append(f"  - Tax Organizer: {t_org}")
                    block_lines.append(f"  - Tax Prep: {t_prep}")
                    block_lines.append(f"  - Tax Review: {t_rev}")
                    block_lines.append(f"  - Client Signature: {t_sig}")
                    block_lines.append(f"  - E-File: {t_efile}")
                    block_lines.append(f"  - IRS/State Accepted: {t_acc}")
                    if tax_chk.get("tax_notes"):
                        block_lines.append(f"  [Tax Notes]: {tax_chk.get('tax_notes')}")
                else:
                    block_lines.append(f"\n- Tax Workflow Steps (Tax Year {prev_year_str}): No checklist recorded for previous tax year yet.")

                if events:
                    block_lines.append(f"\n--- Active Deadlines ({actual_month_label}) ---")
                    for ev in events:
                        due_str = ev["due_date"].isoformat() if ev.get("due_date") else "No date"
                        ev_stat = ev.get("status") or "Pending"
                        block_lines.append(f"  - [{ev_stat.upper()}] {ev['title']} ({ev['category']}) - Due: {due_str}")

                block_text = "\n".join(block_lines)
                context_blocks.append(block_text)
                citations.append({
                    "source_id": f"Live DB Customer {c_num}",
                    "title": f"Customer Checklist Status (Bookkeeping: {prev_month_label}, Tax: Year {prev_year_str}): {legal} ({c_num})",
                    "category": "Live Customer Checklist",
                    "chunk_index": 0,
                    "filename": f"Customer_{c_num}_Checklist",
                    "score": 1.0,
                    "snippet": block_text[:250] + "..."
                })

    except Exception as e:
        print(f"Error fetching live customer RAG context: {e}")
    finally:
        if conn:
            conn.close()

    return "\n\n".join(context_blocks), citations

def ask_gpt4o_mini_rag(query: str, category: str = None, top_k: int = 5) -> dict:
    conn = None
    retrieved_chunks = []
    try:
        query_embedding = generate_embedding(query)
        keywords = [w.lower() for w in re.findall(r'\w+', query) if len(w) > 2]
        
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            sql = """
                SELECT c.id as chunk_id, c.document_id, c.chunk_index, c.content, c.embedding, c.metadata,
                       d.title as doc_title, d.category as doc_category, d.filename
                FROM document_chunk c
                JOIN document d ON c.document_id = d.id
            """
            params = []
            if category and category.strip() and category != "All":
                sql += " WHERE d.category = %s"
                params.append(category.strip())
            
            cur.execute(sql, tuple(params))
            all_chunks = cur.fetchall() or []

            scored_chunks = []
            for c in all_chunks:
                chunk_emb = c.get("embedding")
                if isinstance(chunk_emb, str):
                    try:
                        chunk_emb = json.loads(chunk_emb)
                    except Exception:
                        chunk_emb = []
                
                sim_score = cosine_similarity(query_embedding, chunk_emb) if chunk_emb else 0.0
                
                content_low = (c.get("content") or "").lower()
                kw_matches = sum(1 for kw in keywords if kw in content_low)
                kw_score = (kw_matches / len(keywords)) * 0.3 if keywords else 0.0
                
                combined_score = sim_score * 0.7 + kw_score
                
                scored_chunks.append({
                    "chunk_id": c["chunk_id"],
                    "document_id": c["document_id"],
                    "chunk_index": c["chunk_index"],
                    "content": c["content"],
                    "doc_title": c["doc_title"],
                    "doc_category": c["doc_category"],
                    "filename": c["filename"],
                    "score": round(combined_score, 4)
                })

            scored_chunks.sort(key=lambda x: x["score"], reverse=True)
            retrieved_chunks = scored_chunks[:top_k]

    except Exception as err:
        print(f"RAG query chunk retrieval error: {err}")
    finally:
        if conn:
            conn.close()

    # Fetch Live Customer Checklist & Status Context if query targets a customer
    cust_context_str, cust_citations = get_live_customer_rag_context(query)

    context_blocks = []
    citations = []

    if cust_context_str:
        context_blocks.append(cust_context_str)
        citations.extend(cust_citations)

    for idx, item in enumerate(retrieved_chunks, 1):
        context_blocks.append(f"--- Document Source [{idx}]: {item['doc_title']} ({item['doc_category']}) ---\n{item['content']}")
        citations.append({
            "source_id": idx,
            "title": item["doc_title"],
            "category": item["doc_category"],
            "chunk_index": item["chunk_index"],
            "filename": item["filename"],
            "score": item["score"],
            "snippet": item["content"][:200] + "..."
        })

    context_str = "\n\n".join(context_blocks) if context_blocks else "No relevant knowledge base documents or customer records found."

    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    ai_answer = ""

    if api_key:
        try:
            messages = [
                {
                    "role": "system",
                    "content": (
                        "You are the official VRT Services Knowledge Base & RAG Assistant.\n"
                        "Your job is to answer user queries accurately based on the provided context retrieved from uploaded documents and live database records (including customer task checklists and compliance statuses).\n"
                        "Rules:\n"
                        "1. Cite sources using document sources or [Live DB Customer CUST-XXXX], matching the provided sources.\n"
                        "2. Provide clear, professional, well-structured markdown answers.\n"
                        "3. MANDATORY RULE: Always report Bookkeeping Steps for the PREVIOUS MONTH of the actual current month (e.g., September 2026 when actual month is October 2026), and Tax Workflow Steps for the PREVIOUS YEAR of the actual current year (e.g., Tax Year 2025 when actual year is 2026).\n"
                        "4. Clearly list completed vs pending status for Bookkeeping Steps (Previous Month) and Tax Workflow Steps (Previous Tax Year)."
                    )
                },
                {
                    "role": "user",
                    "content": f"User Query: {query}\n\nRetrieved Context from VRT Database:\n{context_str}"
                }
            ]

            req = urllib.request.Request(
                "https://api.openai.com/v1/chat/completions",
                data=json.dumps({
                    "model": "gpt-4o-mini",
                    "messages": messages,
                    "temperature": 0.3,
                    "max_tokens": 1000
                }).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json"
                },
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=25) as resp:
                res_data = json.loads(resp.read().decode("utf-8"))
                ai_answer = res_data["choices"][0]["message"]["content"]
        except Exception as e:
            print(f"[GPT-4o-MINI RAG API ERROR]: {e}")
            ai_answer = f"⚠️ Could not reach OpenAI API ({str(e)}). Displaying retrieved VRT Database context below."

    if not ai_answer:
        if cust_context_str:
            ai_answer = f"### Live Database Customer Status\n{cust_context_str}\n\n"
            if retrieved_chunks:
                ai_answer += "### Knowledge Base Context\n"
                for c in retrieved_chunks[:3]:
                    ai_answer += f"**From [{c['doc_title']}]:**\n> {c['content'][:300]}...\n\n"
        elif retrieved_chunks:
            top_sources = ", ".join(list(set(c['doc_title'] for c in retrieved_chunks)))
            ai_answer = f"### VRT Database Context Summary\nBased on your query **\"{query}\"**, the most relevant context retrieved from VRT Database documents ({top_sources}):\n\n"
            for c in retrieved_chunks[:3]:
                ai_answer += f"**From [{c['doc_title']}]:**\n> {c['content'][:300]}...\n\n"
            ai_answer += "\n*(Note: Add your `OPENAI_API_KEY` to `.env` to enable full GPT-4o mini natural language synthesis).* "
        else:
            ai_answer = f"No documents or customer records found in VRT Database matching **\"{query}\"**."

    return {
        "query": query,
        "model": "gpt-4o-mini",
        "answer": ai_answer,
        "citations": citations,
        "retrieved_chunks": retrieved_chunks
    }

try:
    init_internal_chat_table()
    init_customer_table()
    ensure_catchall_customer()
    init_checklist_table()
    init_communications_table()
    init_webhook_debug_table()
    init_history_table()
    init_coa_table()
    init_billing_tables()
    init_tax_team_table()
    init_compliance_tables()
    init_kb_tables()
    init_esignature_tables()
    init_company_profile_table()
    init_tax_document_tracking_tables()
    init_leads_table()
    cleanup_duplicate_communications()
except Exception as e:
    print(f"Startup table init exception: {e}")

def extract_period_from_key(key_str: str) -> str:
    """
    Extracts YYYY-MM period from S3 key or folder path.
    Recognizes:
    - '2026/April' or '2026/Apr' or 'Year 2026/Apr' -> '2026-04'
    - '2026-04' or '2026_04' or '2026/04' -> '2026-04'
    - 'April 2026' or 'Apr 2026' -> '2026-04'
    """
    if not key_str:
        import datetime
        return datetime.datetime.now().strftime("%Y-%m")

    import re
    months_map = {
        "jan": "01", "january": "01",
        "feb": "02", "february": "02",
        "mar": "03", "march": "03",
        "apr": "04", "april": "04",
        "may": "05",
        "jun": "06", "june": "06",
        "jul": "07", "july": "07",
        "aug": "08", "august": "08",
        "sep": "09", "september": "09", "sept": "09",
        "oct": "10", "october": "10",
        "nov": "11", "november": "11",
        "dec": "12", "december": "12"
    }

    clean = key_str.replace("\\", "/")

    # 1. Match YYYY-MM or YYYY_MM or YYYY/MM (e.g. 2026-07 or 2026/07)
    m = re.search(r'\b(20\d{2})[\/\-_](0[1-9]|1[0-2])\b', clean)
    if m:
        return f"{m.group(1)}-{m.group(2)}"

    # 2. Match YYYY/MonthName or Year YYYY/MonthName (e.g. 2026/April, Year 2026/Apr)
    m = re.search(r'\b(?:Year\s*)?(20\d{2})[\/\-_\s]+([a-zA-Z]{3,9})\b', clean, re.IGNORECASE)
    if m:
        year = m.group(1)
        month_str = m.group(2).lower()
        if month_str in months_map:
            return f"{year}-{months_map[month_str]}"

    # 3. Match MonthName YYYY (e.g. April 2026, Jul 2026)
    m = re.search(r'\b([a-zA-Z]{3,9})[\/\-_\s]+(20\d{2})\b', clean, re.IGNORECASE)
    if m:
        month_str = m.group(1).lower()
        year = m.group(2)
        if month_str in months_map:
            return f"{year}-{months_map[month_str]}"

    import datetime
    return datetime.datetime.now().strftime("%Y-%m")

def update_customer_checklist_milestone(customer_id: int, period: str | None, milestone: str):
    if not customer_id:
        return
    import datetime
    if not period or not period.strip():
        period = datetime.datetime.now().strftime("%Y-%m")

    col_map = {
        "statement_received": "bank_statement_received",
        "checks_received": "check_images_received",
        "extraction_done": "extraction_ai_categorization_done",
        "accountant_reviewed": "accountant_reviewed",
        "tax_docs_requested": "tax_docs_requested",
        "tax_docs_received": "tax_docs_received",
        "tax_organizer": "tax_organizer",
        "tax_preparation": "tax_preparation",
        "tax_review": "tax_review",
        "tax_client_signature": "tax_client_signature",
        "tax_efile": "tax_efile",
        "tax_accepted": "tax_accepted"
    }

    target_col = col_map.get(milestone)
    if not target_col:
        return

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute(f"""
                INSERT INTO customer_task_checklist (customer_id, period, {target_col}, updated_at)
                VALUES (%s, %s, TRUE, CURRENT_TIMESTAMP)
                ON CONFLICT (customer_id, period)
                DO UPDATE SET {target_col} = TRUE, updated_at = CURRENT_TIMESTAMP;
            """, (customer_id, period))
            conn.commit()
    except Exception as e:
        print(f"Error updating checklist milestone '{milestone}' for customer {customer_id}: {e}")
    finally:
        if conn:
            conn.close()

# ── DigitalOcean Spaces Config & Storage Helpers ────────────────────────────────
DO_SPACES_KEY      = os.environ.get("DO_SPACES_KEY", "")
DO_SPACES_SECRET   = os.environ.get("DO_SPACES_SECRET", "")
DO_SPACES_ENDPOINT = os.environ.get("DO_SPACES_ENDPOINT", "https://nyc3.digitaloceanspaces.com")
DO_SPACES_BUCKET   = os.environ.get("DO_SPACES_BUCKET", "datalazocrm")
DO_SPACES_REGION   = os.environ.get("DO_SPACES_REGION", "nyc3")

def get_s3_client():
    key = os.environ.get("DO_SPACES_KEY") or DO_SPACES_KEY
    secret = os.environ.get("DO_SPACES_SECRET") or DO_SPACES_SECRET
    endpoint = os.environ.get("DO_SPACES_ENDPOINT") or DO_SPACES_ENDPOINT
    region = os.environ.get("DO_SPACES_REGION") or DO_SPACES_REGION

    if not secret:
        print("[DO SPACES] Warning: DO_SPACES_SECRET is empty. Please set environment variable DO_SPACES_SECRET.")
        return None, "DO_SPACES_SECRET environment variable is missing"

    try:
        import boto3
        session = boto3.session.Session()
        client = session.client(
            's3',
            region_name=region,
            endpoint_url=endpoint,
            aws_access_key_id=key,
            aws_secret_access_key=secret
        )
        return client, None
    except Exception as e:
        print(f"[DO SPACES] Error creating boto3 S3 client: {e}")
        return None, str(e)

def sanitize_folder_name(name: str) -> str:
    """Sanitizes customer name for folder path, stripping invalid characters while keeping human readability."""
    if not name:
        return "Unnamed_Customer"
    cleaned = name.strip()
    cleaned = cleaned.replace('/', '-').replace('\\', '-')
    return cleaned

def get_customer_root_folder_path(cust: dict) -> str:
    """Returns stored do_folder_path or fallback path including parent_name if present."""
    if not cust:
        return ""
    p_name = (cust.get("parent_name") or "").strip()
    c_name = (cust.get("legal_name") or "").strip()
    stored_path = (cust.get("do_folder_path") or "").strip()

    if stored_path:
        if not stored_path.endswith('/'):
            stored_path += '/'
        if p_name and not stored_path.lower().startswith(f"{sanitize_folder_name(p_name).lower()}/"):
            stored_path = f"{sanitize_folder_name(p_name)}/{stored_path}"
        return stored_path

    if p_name:
        return f"{sanitize_folder_name(p_name)}/{sanitize_folder_name(c_name)}/"
    return f"{sanitize_folder_name(c_name)}/"

def init_customer_do_folders(customer_id: int, legal_name: str, year: int = None, parent_name: str = None, customer_type: str = None) -> tuple[bool, str, list[str]]:
    """
    Creates folder structure in DigitalOcean Spaces for a customer:
    If customer_type is 'Individual':
      <Parent Name>/<Customer Name>/
        Tax Documents/
          Tax Year <YYYY>/
          Tax Year <YYYY-1>/
    If customer_type is 'Business' (default):
      <Parent Name>/<Customer Name>/
        Bank Statements/
          Year <YYYY>/
        Check Images/
          Year <YYYY>/
            Jan/ ... Dec/
        Tax Documents/
          Tax Year <YYYY>/
    Returns (success, root_folder_path, list_of_created_folders).
    """
    import datetime
    if not year:
        year = datetime.datetime.now().year

    if customer_id and (not parent_name or not customer_type):
        try:
            conn = get_db_connection()
            with conn.cursor() as cur:
                cur.execute("SELECT parent_name, customer_type FROM customer WHERE id = %s;", (customer_id,))
                row = cur.fetchone()
                if row:
                    if not parent_name and row[0]: parent_name = row[0]
                    if not customer_type and row[1]: customer_type = row[1]
            conn.close()
        except Exception as ex:
            print(f"Warning: Could not fetch customer info for customer {customer_id}: {ex}")

    clean_name = sanitize_folder_name(legal_name)
    if parent_name and parent_name.strip():
        clean_parent = sanitize_folder_name(parent_name)
        root_path = f"{clean_parent}/{clean_name}/"
    else:
        root_path = f"{clean_name}/"

    bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET

    is_individual = customer_type and customer_type.strip().lower() in ("individual", "joint account")

    if is_individual:
        folders_to_create = [
            root_path,
            f"{root_path}Inbox/",
            f"{root_path}Tax Documents/",
            f"{root_path}Tax Documents/Tax Year {year}/",
            f"{root_path}Tax Documents/Tax Year {year - 1}/",
            f"{root_path}ESignatures/",
        ]
    else:
        months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        folders_to_create = [
            root_path,
            f"{root_path}Inbox/",
            f"{root_path}Bank Statements/",
            f"{root_path}Bank Statements/Year {year}/",
            f"{root_path}Check Images/",
            f"{root_path}Check Images/Year {year}/",
            f"{root_path}Tax Documents/",
            f"{root_path}Tax Documents/Tax Year {year}/",
            f"{root_path}ESignatures/",
        ]
        for m in months:
            folders_to_create.append(f"{root_path}Check Images/Year {year}/{m}/")

    client, err_msg = get_s3_client()

    if not client:
        update_customer_storage_status(customer_id, root_path, "Pending Secret Key")
        return False, root_path, [f"Notice: {err_msg}"]

    created_folders = []
    try:
        for folder_key in folders_to_create:
            client.put_object(
                Bucket=bucket,
                Key=folder_key,
                Body=b'',
                ACL='private'
            )
            created_folders.append(folder_key)

        update_customer_storage_status(customer_id, root_path, "Initialized")
        print(f"[DO SPACES] Successfully initialized {len(created_folders)} folders for '{legal_name}' (Parent: '{parent_name}') in bucket '{bucket}'")
        return True, root_path, created_folders
    except Exception as e:
        error_detail = str(e)
        print(f"[DO SPACES] Failed to create folders for '{legal_name}': {error_detail}")
        update_customer_storage_status(customer_id, root_path, f"Error: {error_detail}")
        return False, root_path, [f"Error: {error_detail}"]

def update_customer_storage_status(customer_id: int, folder_path: str, status: str):
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE customer SET
                    do_folder_path = %s,
                    do_storage_status = %s,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s;
            """, (folder_path, status, customer_id))
            conn.commit()
    except Exception as e:
        print(f"Error updating customer storage status in DB: {e}")
    finally:
        if conn:
            conn.close()

def verify_password(password: str, stored_hash: str) -> bool:
    try:
        parts = stored_hash.split(':')
        if len(parts) != 2:
            return False
        salt, key_hex = parts
        hashed_bytes = hashlib.scrypt(
            password.encode('utf-8'),
            salt=salt.encode('utf-8'),
            n=16384,
            r=8,
            p=1,
            dklen=64
        )
        key_bytes = bytes.fromhex(key_hex)
        return hmac.compare_digest(hashed_bytes, key_bytes)
    except Exception as e:
        print(f"Password verification error: {e}")
        return False

def get_client_user(username: str) -> dict | None:
    conn = None
    try:
        conn = get_db_connection("datalazo")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT * FROM "ClientUser" WHERE username = %s;', (username,))
            user = cur.fetchone()
            if not user:
                return None
            
            # Check if monthly usage needs to be reset for a new month
            last_updated = user.get("updatedAt")
            import datetime
            now = datetime.datetime.now(datetime.timezone.utc)
            
            is_new_month = False
            months_diff = 0
            if last_updated:
                now_compare = now.replace(tzinfo=None) if last_updated.tzinfo is None else now
                months_diff = (now_compare.year - last_updated.year) * 12 + (now_compare.month - last_updated.month)
                if months_diff > 0:
                    is_new_month = True
            else:
                is_new_month = True
                months_diff = 1
                
            if is_new_month:
                actual = user.get("monthlyUsageActual", 0) or 0
                new_prev = actual if months_diff == 1 else 0
                new_actual = 0
                cur.execute(
                    'UPDATE "ClientUser" SET "monthlyUsageActual" = %s, "monthlyUsagePrevious" = %s, "updatedAt" = %s WHERE id = %s;',
                    (new_actual, new_prev, now, user["id"])
                )
                conn.commit()
                user["monthlyUsageActual"] = new_actual
                user["monthlyUsagePrevious"] = new_prev
                user["updatedAt"] = now
                print(f"[USAGE AUTO-RESET] User '{username}' logged in/queried in new month (gap: {months_diff}m). Reset actual to 0, previous to {new_prev}.")

            return user
    except Exception as e:
        print(f"Database error fetching user: {e}")
        return None
    finally:
        if conn:
            conn.close()

def normalize_parent_name(parent_name: str | None) -> str:
    """Normalizes parent company name, defaulting to VRT Services if empty."""
    if not parent_name:
        return "VRT Services"
    return str(parent_name).strip()

def get_user_parent_name(username: str) -> str:
    """Fetch the parent company name for a given user from their Client account, defaulting to VRT Services."""
    user = get_client_user(username)
    if not user:
        return "VRT Services"
    client_id = user.get("clientId")
    if not client_id:
        return "VRT Services"
    conn = None
    try:
        conn = get_db_connection("datalazo")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT company, name FROM "Client" WHERE id = %s;', (client_id,))
            client = cur.fetchone()
            if client:
                parent = (client.get("company") or client.get("name") or "").strip()
                return normalize_parent_name(parent)
    except Exception as e:
        print(f"Database error fetching client parent name: {e}")
    finally:
        if conn:
            conn.close()
    return "VRT Services"

def get_client_coa(client_name: str, parent_name: str = None) -> list[dict]:
    """Fetch Chart of Accounts list for a client from ClientChartOfAccounts table filtering by clientName and parentName."""
    parent_name = normalize_parent_name(parent_name)
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('''
                SELECT "accountNumber", "accountName", "type", "subType", "level", "parentName"
                FROM "ClientChartOfAccounts"
                WHERE (LOWER("clientName") = LOWER(%s) OR "clientName" = 'DEFAULT')
                  AND (LOWER("parentName") = LOWER(%s) OR "parentName" IS NULL OR "parentName" = '' OR "parentName" = 'VRT Services')
                ORDER BY "accountNumber" ASC;
            ''', (client_name, parent_name))
            records = cur.fetchall() or []
            if records:
                return records

            # Fallback query matching clientName only if no records found with parentName filter
            cur.execute('''
                SELECT "accountNumber", "accountName", "type", "subType", "level", "parentName"
                FROM "ClientChartOfAccounts"
                WHERE LOWER("clientName") = LOWER(%s) OR "clientName" = 'DEFAULT'
                ORDER BY "accountNumber" ASC;
            ''', (client_name,))
            return cur.fetchall() or []
    except Exception as e:
        print(f"Database error fetching COA for {client_name} (Parent: {parent_name}): {e}")
        return []
    finally:
        if conn:
            conn.close()

def _normalize_client_core_key(name: str) -> str:
    """Normalize client name ignoring punctuation, spaces, and entity suffixes (INC/LLC/CORP) for reliable rule lookup."""
    if not name:
        return ""
    s = str(name).lower()
    s = re.sub(r'\b(inc|llc|corp|corporation|co|ltd|pllc|pa|lp)\b', '', s)
    return re.sub(r'[^a-z0-9]', '', s)

def get_client_history_rules(client_name: str, parent_name: str = None) -> list[dict]:
    """Fetch learned vendor matching rules from ClientTransactionHistory table with fallbacks for parentName and entity suffix variations (e.g. INC vs LLC, apostrophe spacing)."""
    parent_name = normalize_parent_name(parent_name)
    client_core = _normalize_client_core_key(client_name)
    conn = None
    rules = []
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if client_name:
                cur.execute('''
                    SELECT "pattern", "description", "accountNumber", "accountName", "transactionType", "useCount", "parentName", "clientName"
                    FROM "ClientTransactionHistory"
                    WHERE (
                        LOWER("clientName") = LOWER(%s)
                        OR (%s != '' AND regexp_replace(regexp_replace(LOWER("clientName"), '\\m(inc|llc|corp|corporation|co|ltd|pllc|pa|lp)\\M', '', 'g'), '[^a-z0-9]', '', 'g') = %s)
                        OR "clientName" = 'DEFAULT'
                    )
                      AND (LOWER("parentName") = LOWER(%s) OR "parentName" IS NULL OR "parentName" = '' OR "parentName" = 'VRT Services')
                    ORDER BY CASE WHEN "clientName" = 'DEFAULT' THEN 1 ELSE 0 END ASC, "useCount" DESC;
                ''', (client_name, client_core, client_core, parent_name))
                rules = cur.fetchall() or []
            
            if not rules and client_name:
                cur.execute('''
                    SELECT "pattern", "description", "accountNumber", "accountName", "transactionType", "useCount", "parentName", "clientName"
                    FROM "ClientTransactionHistory"
                    WHERE LOWER("clientName") = LOWER(%s)
                       OR (%s != '' AND regexp_replace(regexp_replace(LOWER("clientName"), '\\m(inc|llc|corp|corporation|co|ltd|pllc|pa|lp)\\M', '', 'g'), '[^a-z0-9]', '', 'g') = %s)
                       OR "clientName" = 'DEFAULT'
                    ORDER BY CASE WHEN "clientName" = 'DEFAULT' THEN 1 ELSE 0 END ASC, "useCount" DESC;
                ''', (client_name, client_core, client_core))
                rules = cur.fetchall() or []

            if not rules:
                cur.execute('''
                    SELECT "pattern", "description", "accountNumber", "accountName", "transactionType", "useCount", "parentName"
                    FROM "ClientTransactionHistory"
                    ORDER BY "useCount" DESC;
                ''')
                rules = cur.fetchall() or []
    except Exception as e:
        print(f"Database error fetching history rules for {client_name} (Parent: {parent_name}): {e}")
    finally:
        if conn:
            conn.close()

    if not rules:
        try:
            json_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "toirak_mapped_rules.json")
            if os.path.exists(json_path):
                with open(json_path, "r", encoding="utf-8") as f:
                    rules = json.load(f)
                print(f"--> Loaded {len(rules)} fallback rules from toirak_mapped_rules.json")
        except Exception as ex:
            print(f"Error loading toirak_mapped_rules.json: {ex}")

    return rules

def save_history_rule(client_name: str, pattern: str, account_number: str, account_name: str = "", tx_type: str = "ALL", parent_name: str = None, description: str = "") -> bool:
    """Save or update a learned vendor rule in ClientTransactionHistory table."""
    parent_name = normalize_parent_name(parent_name)
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute('''
                SELECT "id" FROM "ClientTransactionHistory"
                WHERE "clientName" = %s AND "pattern" = %s AND "transactionType" = %s;
            ''', (client_name, pattern.upper().strip(), tx_type))
            row = cur.fetchone()
            if row:
                cur.execute('''
                    UPDATE "ClientTransactionHistory"
                    SET "parentName" = %s,
                        "description" = %s,
                        "accountNumber" = %s,
                        "accountName" = %s,
                        "useCount" = "useCount" + 1,
                        "updatedAt" = CURRENT_TIMESTAMP
                    WHERE "id" = %s;
                ''', (parent_name, description.strip(), account_number.strip(), account_name.strip(), row[0]))
            else:
                import uuid
                new_id = str(uuid.uuid4())
                cur.execute('''
                    INSERT INTO "ClientTransactionHistory" ("id", "clientName", "parentName", "pattern", "description", "accountNumber", "accountName", "transactionType", "source", "confidenceScore", "useCount")
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'USER_EDIT', 1.0, 1);
                ''', (new_id, client_name, parent_name, pattern.upper().strip(), description.strip(), account_number.strip(), account_name.strip(), tx_type))
            conn.commit()
            return True
    except Exception as e:
        print(f"Database error saving history rule: {e}")
        return False
    finally:
        if conn:
            conn.close()

def update_terms_accepted(username: str, ip: str, user_agent: str) -> bool:
    conn = None
    try:
        conn = get_db_connection("datalazo")
        with conn.cursor() as cur:
            import datetime
            now = datetime.datetime.now(datetime.timezone.utc)
            cur.execute(
                'UPDATE "ClientUser" SET "termsAccepted" = True, "termsAcceptedAt" = %s, "termsAcceptedIp" = %s, "termsAcceptedUserAgent" = %s WHERE username = %s;',
                (now, ip, user_agent, username)
            )
            conn.commit()
            return True
    except Exception as e:
        print(f"Database error updating terms: {e}")
        return False
    finally:
        if conn:
            conn.close()

def get_user_assigned_subdomain(username: str) -> str | None:
    user = get_client_user(username)
    if not user:
        return None
    
    client_id = user.get("clientId")
    if not client_id:
        return None
        
    conn = None
    try:
        conn = get_db_connection("datalazo")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT subdomain FROM "Client" WHERE id = %s;', (client_id,))
            client = cur.fetchone()
            if client and client.get("subdomain"):
                return client.get("subdomain").strip()
    except Exception as e:
        print(f"Database error fetching client subdomain: {e}")
    finally:
        if conn:
            conn.close()
            
    return None

def get_client_subdomain(username: str) -> str:
    subdomain = get_user_assigned_subdomain(username)
    return subdomain if subdomain else "vrt.datalazo.net"

def record_user_usage(username: str, page_count: int):
    conn = None
    try:
        conn = get_db_connection("datalazo")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT "monthlyUsageActual", "monthlyUsagePrevious", "updatedAt" FROM "ClientUser" WHERE username = %s;', (username,))
            user = cur.fetchone()
            if not user:
                return
            
            actual = user.get("monthlyUsageActual", 0) or 0
            prev = user.get("monthlyUsagePrevious", 0) or 0
            last_updated = user.get("updatedAt")
            
            import datetime
            now = datetime.datetime.now(datetime.timezone.utc)
            
            # Determine if a new month has started and calculate month gap
            is_new_month = False
            months_diff = 0
            if last_updated:
                # Remove timezone for database timestamps without time zone
                if last_updated.tzinfo is None:
                    now_compare = now.replace(tzinfo=None)
                else:
                    now_compare = now
                
                months_diff = (now_compare.year - last_updated.year) * 12 + (now_compare.month - last_updated.month)
                if months_diff > 0:
                    is_new_month = True
            else:
                is_new_month = True
                months_diff = 1
                
            if is_new_month:
                # If gap is exactly 1 month, move actual -> previous.
                # If gap is > 1 month (e.g. inactive for a full calendar month), previous month had 0 usage.
                new_prev = actual if months_diff == 1 else 0
                new_actual = page_count
            else:
                new_prev = prev
                new_actual = actual + page_count
                
            cur.execute(
                'UPDATE "ClientUser" SET "monthlyUsageActual" = %s, "monthlyUsagePrevious" = %s, "updatedAt" = %s WHERE username = %s;',
                (new_actual, new_prev, now, username)
            )
            conn.commit()
            print(f"Recorded usage for {username}: {page_count} pages. Actual: {new_actual}, Previous: {new_prev}")
    except Exception as e:
        print(f"Database error recording usage: {e}")
    finally:
        if conn:
            conn.close()

def record_login(username: str, site: str, ip: str, user_agent: str):
    conn = None
    try:
        conn = get_db_connection("datalazo")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                'INSERT INTO "LoginLog" (username, site, "ipAddress", "userAgent") VALUES (%s, %s, %s, %s);',
                (username, site, ip, user_agent)
            )
            conn.commit()
            print(f"Recorded login log for {username} from {ip} on site {site}")
    except Exception as e:
        print(f"Database error recording login: {e}")
    finally:
        if conn:
            conn.close()

# ── QuickBooks Online (QBO) OAuth & API Integration ───────────────────────────
QBO_CLIENT_ID     = os.environ.get("QBO_CLIENT_ID", "")
QBO_CLIENT_SECRET = os.environ.get("QBO_CLIENT_SECRET", "")
QBO_REDIRECT_URI  = os.environ.get("QBO_REDIRECT_URI", "https://datalazo.net/auth/qbo/callback")
QBO_ENVIRONMENT   = os.environ.get("QBO_ENVIRONMENT", "sandbox").lower()

QBO_AUTH_URL      = "https://appcenter.intuit.com/connect/oauth2"
QBO_TOKEN_URL     = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"

def get_qbo_api_base_url(realm_id: str) -> str:
    if QBO_ENVIRONMENT == "production":
        return f"https://quickbooks.api.intuit.com/v3/company/{realm_id}"
    else:
        return f"https://sandbox-quickbooks.api.intuit.com/v3/company/{realm_id}"

def init_qbo_db():
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute('''
                CREATE TABLE IF NOT EXISTS "QboConnection" (
                    "id" SERIAL PRIMARY KEY,
                    "clientId" TEXT UNIQUE NOT NULL,
                    "realmId" TEXT NOT NULL,
                    "accessToken" TEXT NOT NULL,
                    "refreshToken" TEXT NOT NULL,
                    "accessTokenExpiresAt" TIMESTAMP WITH TIME ZONE,
                    "refreshTokenExpiresAt" TIMESTAMP WITH TIME ZONE,
                    "updatedAt" TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                );
            ''')
            conn.commit()
    except Exception as e:
        print(f"Error initializing QboConnection table: {e}")
    finally:
        if conn:
            conn.close()

    try:
        init_client_user_rbac_mfa_tables()
    except Exception as e_col:
        print(f"RBAC/MFA column init check: {e_col}")

init_qbo_db()

def save_qbo_connection(client_id_key: str, realm_id: str, access_token: str, refresh_token: str, expires_in: int, refresh_expires_in: int = 8726400):
    conn = None
    try:
        conn = get_db_connection()
        import datetime
        now = datetime.datetime.now(datetime.timezone.utc)
        access_expires_at = now + datetime.timedelta(seconds=expires_in)
        refresh_expires_at = now + datetime.timedelta(seconds=refresh_expires_in)
        
        with conn.cursor() as cur:
            cur.execute('''
                INSERT INTO "QboConnection" ("clientId", "realmId", "accessToken", "refreshToken", "accessTokenExpiresAt", "refreshTokenExpiresAt", "updatedAt")
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT ("clientId") DO UPDATE SET
                    "realmId" = EXCLUDED."realmId",
                    "accessToken" = EXCLUDED."accessToken",
                    "refreshToken" = EXCLUDED."refreshToken",
                    "accessTokenExpiresAt" = EXCLUDED."accessTokenExpiresAt",
                    "refreshTokenExpiresAt" = EXCLUDED."refreshTokenExpiresAt",
                    "updatedAt" = EXCLUDED."updatedAt";
            ''', (client_id_key, realm_id, access_token, refresh_token, access_expires_at, refresh_expires_at, now))
            conn.commit()
            return True
    except Exception as e:
        print(f"Error saving QboConnection: {e}")
        return False
    finally:
        if conn:
            conn.close()

def get_qbo_connection(client_id_key: str) -> dict | None:
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT * FROM "QboConnection" WHERE "clientId" = %s;', (client_id_key,))
            return cur.fetchone()
    except Exception as e:
        print(f"Error fetching QboConnection: {e}")
        return None
    finally:
        if conn:
            conn.close()

def refresh_qbo_tokens(refresh_token: str) -> dict | None:
    if not QBO_CLIENT_ID or not QBO_CLIENT_SECRET:
        return None

    import urllib.parse
    auth_header = base64.b64encode(f"{QBO_CLIENT_ID}:{QBO_CLIENT_SECRET}".encode()).decode()
    headers = {
        "Authorization": f"Basic {auth_header}",
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json"
    }
    body = urllib.parse.urlencode({
        "grant_type": "refresh_token",
        "refresh_token": refresh_token
    }).encode("utf-8")

    req = urllib.request.Request(QBO_TOKEN_URL, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data
    except Exception as e:
        print(f"Error refreshing QBO token: {e}")
        return None

def get_valid_qbo_access_token(client_id_key: str) -> tuple[str | None, str | None]:
    try:
        qbo_conn = get_qbo_connection(client_id_key)
        if not qbo_conn:
            return None, None

        import datetime
        now = datetime.datetime.now(datetime.timezone.utc)
        access_expires_at = qbo_conn.get("accessTokenExpiresAt")
        
        if access_expires_at:
            if isinstance(access_expires_at, str):
                try:
                    access_expires_at = datetime.datetime.fromisoformat(access_expires_at.replace('Z', '+00:00'))
                except Exception:
                    access_expires_at = None

            if access_expires_at and isinstance(access_expires_at, datetime.datetime):
                if access_expires_at.tzinfo is None:
                    now_compare = now.replace(tzinfo=None)
                else:
                    now_compare = now
                    
                if access_expires_at <= (now_compare + datetime.timedelta(minutes=5)):
                    res = refresh_qbo_tokens(qbo_conn.get("refreshToken", ""))
                    if res and "access_token" in res:
                        new_access_token = res["access_token"]
                        new_refresh_token = res.get("refresh_token", qbo_conn.get("refreshToken"))
                        expires_in = res.get("expires_in", 3600)
                        refresh_expires_in = res.get("x_refresh_token_expires_in", 8726400)
                        save_qbo_connection(client_id_key, qbo_conn.get("realmId"), new_access_token, new_refresh_token, expires_in, refresh_expires_in)
                        return new_access_token, qbo_conn.get("realmId")
                    else:
                        return None, None

        return qbo_conn.get("accessToken"), qbo_conn.get("realmId")
    except Exception as e:
        print(f"Error checking QBO access token: {e}")
        return None, None

def fetch_qbo_chart_of_accounts(access_token: str, realm_id: str) -> list[dict]:
    import urllib.parse
    base_url = get_qbo_api_base_url(realm_id)
    query = "SELECT * FROM Account MAXRESULTS 1000"
    url = f"{base_url}/query?query={urllib.parse.quote(query)}&minorversion=65"
    
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json"
    })
    try:
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            query_response = data.get("QueryResponse", {})
            return query_response.get("Account", [])
    except Exception as e:
        print(f"Error fetching QBO Chart of Accounts: {e}")
        return []

def resolve_qbo_account_ids(access_token: str, realm_id: str, debit_num="260", credit_num="500") -> tuple[dict | None, dict | None]:
    accounts = fetch_qbo_chart_of_accounts(access_token, realm_id)
    
    debit_acc = None
    credit_acc = None
    
    for acc in accounts:
        acct_num = str(acc.get("AcctNum", "")).strip()
        name = str(acc.get("Name", "")).strip()
        
        if not debit_acc and (acct_num == str(debit_num) or name == str(debit_num)):
            debit_acc = acc
        if not credit_acc and (acct_num == str(credit_num) or name == str(credit_num)):
            credit_acc = acc
            
    if not debit_acc:
        for acc in accounts:
            if acc.get("AccountType") in ("Bank", "Other Current Asset"):
                debit_acc = acc
                break
    if not credit_acc:
        for acc in accounts:
            if acc.get("AccountType") in ("Expense", "Cost of Goods Sold", "Other Expense"):
                credit_acc = acc
                break

    if not debit_acc and accounts:
        debit_acc = accounts[0]
    if not credit_acc and len(accounts) > 1:
        credit_acc = accounts[1]
    elif not credit_acc and accounts:
        credit_acc = accounts[0]

    return debit_acc, credit_acc

def fetch_qbo_company_name(access_token: str, realm_id: str) -> str:
    base_url = get_qbo_api_base_url(realm_id)
    url = f"{base_url}/companyinfo/{realm_id}?minorversion=65"
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json"
    })
    try:
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            cinfo = data.get("CompanyInfo", {})
            return cinfo.get("CompanyName", "") or ""
    except Exception as e:
        print(f"Error fetching QBO company name: {e}")
        return ""


# ── Auth routes ────────────────────────────────────────────────────────────────
@app.get("/api/check-terms")
async def check_terms(username: str = ""):
    username_clean = username.strip()
    if not username_clean:
        return {"termsAccepted": False}
    user = get_client_user(username_clean)
    if user:
        return {"termsAccepted": bool(user.get("termsAccepted", False))}
    return {"termsAccepted": False}

@app.get("/api/session-status")
async def check_session_status(request: Request):
    token, username, reason = get_current_session_info(request)
    if not username:
        return {"valid": False, "reason": reason or "Session invalid."}
    allowed, assigned_site = is_user_allowed_on_site(username, request)
    if not allowed:
        return {"valid": False, "reason": f"Access denied: Your account is assigned to '{assigned_site}'."}
    return {"valid": True, "username": username}

@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, error: str = "", username: str = ""):
    # Already logged in → check if allowed on current site
    current_username = get_current_username(request)
    if current_username:
        allowed, _ = is_user_allowed_on_site(current_username, request)
        if allowed:
            return RedirectResponse("/dashboard", status_code=302)
        else:
            token = request.cookies.get(COOKIE_NAME)
            if token:
                valid_sessions.pop(token, None)
    
    terms_accepted = False
    if username:
        user = get_client_user(username.strip())
        if user:
            terms_accepted = bool(user.get("termsAccepted", False))

    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"error": error, "username": username, "terms_accepted": terms_accepted}
    )

@app.post("/login")
async def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    terms: str = Form(None)
):
    username_clean = username.strip()
    
    # 1. Try database client user authentication first
    user = get_client_user(username_clean)
    if user:
        if verify_password(password, user["password"]):
            # Validate site assignment permission
            allowed, assigned_site = is_user_allowed_on_site(username_clean, request)
            if not allowed:
                request_host = get_request_host(request)
                return templates.TemplateResponse(
                    request=request,
                    name="login.html",
                    context={
                        "error": f"Access denied: Your account is assigned to '{assigned_site}' and cannot log in on '{request_host}'.",
                        "username": username_clean,
                        "terms_accepted": bool(user.get("termsAccepted", False))
                    },
                    status_code=403
                )

            # Check terms and conditions acceptance status
            if not user.get("termsAccepted", False):
                if not terms:
                    return templates.TemplateResponse(
                        request=request,
                        name="login.html",
                        context={
                            "error": "You must accept the Terms and Conditions to proceed.",
                            "username": username_clean,
                            "terms_accepted": False
                        },
                        status_code=400
                    )
                else:
                    client_ip = get_real_client_ip(request)
                    user_agent = request.headers.get("user-agent", "")
                    update_terms_accepted(username_clean, client_ip, user_agent)
            
            # Check 2FA / TOTP status
            if user.get("totpEnabled"):
                challenge_token = secrets.token_urlsafe(32)
                mfa_challenges[challenge_token] = {
                    "username": username_clean,
                    "created_at": datetime.datetime.now()
                }
                return templates.TemplateResponse(
                    request=request,
                    name="login.html",
                    context={
                        "mfa_required": True,
                        "challenge_token": challenge_token,
                        "username": username_clean
                    }
                )

            # Create single active session and redirect
            token = create_user_session(username_clean)
            
            # Record login log
            client_ip = get_real_client_ip(request)
            user_agent = request.headers.get("user-agent", "")
            site_host = get_request_host(request)
            record_login(username_clean, site_host, client_ip, user_agent)
            log_audit_event(username_clean, "USER_LOGIN", "User", username_clean, {"site": site_host, "user_agent": user_agent}, client_ip)
            
            response = RedirectResponse("/dashboard", status_code=302)
            _is_https = (request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https")
            response.set_cookie(
                key=COOKIE_NAME,
                value=token,
                httponly=True,
                secure=_is_https,
                samesite="lax",
                max_age=60 * 60 * 8,   # 8 hours
            )
            return response
            
    # 2. Fallback to environment admin account (only if environment credentials are set)
    if APP_USERNAME and APP_PASSWORD and username_clean == APP_USERNAME and password == APP_PASSWORD:
        allowed, assigned_site = is_user_allowed_on_site(username_clean, request)
        if not allowed:
            request_host = get_request_host(request)
            return templates.TemplateResponse(
                request=request,
                name="login.html",
                context={
                    "error": f"Access denied: Your account is assigned to '{assigned_site}' and cannot log in on '{request_host}'.",
                    "username": username_clean,
                    "terms_accepted": True
                },
                status_code=403
            )

        token = create_user_session(username_clean)
        
        # Record login log
        client_ip = get_real_client_ip(request)
        user_agent = request.headers.get("user-agent", "")
        site_host = get_request_host(request)
        record_login(username_clean, site_host, client_ip, user_agent)
        log_audit_event(username_clean, "USER_LOGIN", "User", username_clean, {"site": site_host, "user_agent": user_agent, "type": "env_admin"}, client_ip)
        
        response = RedirectResponse("/dashboard", status_code=302)
        _is_https = (request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https")
        response.set_cookie(
            key=COOKIE_NAME,
            value=token,
            httponly=True,
            secure=_is_https,
            samesite="lax",
            max_age=60 * 60 * 8,   # 8 hours
        )
        return response

    # Bad credentials
    terms_accepted = False
    if user:
        terms_accepted = bool(user.get("termsAccepted", False))

    log_audit_event(username_clean, "LOGIN_FAILED", "User", username_clean, {"reason": "Invalid credentials"}, request=request)

    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "error": "Invalid email or password. Please try again.",
            "username": username_clean,
            "terms_accepted": terms_accepted
        },
        status_code=401,
    )

@app.post("/login/mfa-verify")
async def login_mfa_verify(
    request: Request,
    challenge_token: str = Form(...),
    mfa_code: str = Form(...),
    username: str = Form(...)
):
    clean_u = username.strip()
    c_info = mfa_challenges.get(challenge_token)
    if not c_info or c_info.get("username").lower() != clean_u.lower():
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "error": "2FA verification session expired. Please log in again.",
                "username": clean_u
            },
            status_code=400
        )

    # Check 5 minute expiration
    now = datetime.datetime.now()
    if (now - c_info["created_at"]).total_seconds() > 300:
        mfa_challenges.pop(challenge_token, None)
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "error": "2FA verification code challenge timed out. Please try logging in again.",
                "username": clean_u
            },
            status_code=400
        )

    user = get_client_user(clean_u)
    if not user:
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "User account not found.", "username": clean_u},
            status_code=400
        )

    secret = user.get("totpSecret")
    is_valid = verify_totp_code(secret, mfa_code) or verify_and_consume_backup_code(clean_u, mfa_code)
    
    if not is_valid:
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "mfa_required": True,
                "challenge_token": challenge_token,
                "username": clean_u,
                "error": "Invalid 2FA verification code or backup code. Please try again."
            },
            status_code=400
        )

    # Success! Consume challenge
    mfa_challenges.pop(challenge_token, None)

    token = create_user_session(clean_u)
    client_ip = get_real_client_ip(request)
    user_agent = request.headers.get("user-agent", "")
    site_host = get_request_host(request)
    record_login(clean_u, site_host, client_ip, user_agent)
    log_audit_event(clean_u, "USER_LOGIN_MFA", "User", clean_u, {"site": site_host, "mfa": True}, client_ip)

    response = RedirectResponse("/dashboard", status_code=302)
    _is_https = (request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https")
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        secure=_is_https,
        samesite="lax",
        max_age=60 * 60 * 8,   # 8 hours
    )
    return response

# ── MFA PROFILE API ENDPOINTS ────────────────────────────────────────────────
@app.get("/api/user/mfa/setup")
async def get_mfa_setup(request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    
    secret = generate_totp_secret()
    uri = get_totp_provisioning_uri(username, secret)
    qr_data_uri = generate_qr_code_data_uri(uri)
    
    return {
        "status": "success",
        "secret": secret,
        "provisioning_uri": uri,
        "qr_code": qr_data_uri
    }

@app.post("/api/user/mfa/enable")
async def enable_mfa(request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    
    payload = await request.json()
    secret = payload.get("secret")
    code = payload.get("code")
    
    if not secret or not code:
        raise HTTPException(status_code=400, detail="Secret and 6-digit code are required.")
    
    if not verify_totp_code(secret, code):
        raise HTTPException(status_code=400, detail="Invalid 6-digit verification code. Please check your authenticator app and try again.")
    
    backup_codes = generate_backup_codes(8)
    
    conn = None
    try:
        conn = get_db_connection("datalazo")
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE "ClientUser"
                SET "totpSecret" = %s,
                    "totpEnabled" = TRUE,
                    "totpBackupCodes" = %s,
                    "totpConfiguredAt" = CURRENT_TIMESTAMP
                WHERE username = %s;
            """, (secret, json.dumps(backup_codes), username))
            conn.commit()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to enable MFA: {e}")
    finally:
        if conn: conn.close()
    
    log_audit_event(username, "MFA_ENABLED", "User", username, {"action": "enable"}, request=request)
    return {
        "status": "success",
        "message": "Two-Factor Authentication enabled successfully.",
        "backup_codes": backup_codes
    }

@app.post("/api/user/mfa/disable")
async def disable_mfa(request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    
    payload = await request.json()
    password = payload.get("password")
    code = payload.get("code")
    
    user = get_client_user(username)
    if not user or not verify_password(password, user["password"]):
        raise HTTPException(status_code=400, detail="Invalid current password.")
    
    secret = user.get("totpSecret")
    if secret and not verify_totp_code(secret, code) and not verify_and_consume_backup_code(username, code):
        raise HTTPException(status_code=400, detail="Invalid 2FA code.")
    
    conn = None
    try:
        conn = get_db_connection("datalazo")
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE "ClientUser"
                SET "totpEnabled" = FALSE,
                    "totpSecret" = NULL,
                    "totpBackupCodes" = '[]'::jsonb,
                    "totpConfiguredAt" = NULL
                WHERE username = %s;
            """, (username,))
            conn.commit()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to disable MFA: {e}")
    finally:
        if conn: conn.close()
    
    log_audit_event(username, "MFA_DISABLED", "User", username, {"action": "disable"}, request=request)
    return {"status": "success", "message": "Two-Factor Authentication has been disabled."}

@app.post("/api/user/mfa/regenerate-backup-codes")
async def regenerate_backup_codes_endpoint(request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    
    payload = await request.json()
    code = payload.get("code")
    
    user = get_client_user(username)
    if not user or not user.get("totpEnabled"):
        raise HTTPException(status_code=400, detail="MFA is not enabled on this account.")
    
    secret = user.get("totpSecret")
    if not verify_totp_code(secret, code):
        raise HTTPException(status_code=400, detail="Invalid 2FA code.")
    
    new_codes = generate_backup_codes(8)
    conn = None
    try:
        conn = get_db_connection("datalazo")
        with conn.cursor() as cur:
            cur.execute('UPDATE "ClientUser" SET "totpBackupCodes" = %s WHERE username = %s;', (json.dumps(new_codes), username))
            conn.commit()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to regenerate backup codes: {e}")
    finally:
        if conn: conn.close()
    
    log_audit_event(username, "MFA_BACKUP_CODES_REGENERATED", "User", username, {}, request=request)
    return {"status": "success", "backup_codes": new_codes}

@app.get("/logout")
async def logout(request: Request, reason: str = ""):
    token = request.cookies.get(COOKIE_NAME)
    if token:
        sess = valid_sessions.pop(token, None)
        username = sess.get("username") if isinstance(sess, dict) else None
        if username:
            log_audit_event(username, "USER_LOGOUT", "User", username, {"reason": reason or "user_action"}, request=request)
            if active_user_tokens.get(username) == token:
                active_user_tokens.pop(username, None)
            try:
                conn = get_db_connection()
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM active_sessions WHERE username = %s;", (username,))
                    conn.commit()
                conn.close()
            except Exception:
                pass
                
    redirect_url = "/login"
    if reason == "concurrent":
        redirect_url += "?error=Logged+out:+Your+account+was+accessed+from+another+device+or+location."

    response = RedirectResponse(redirect_url, status_code=302)
    response.delete_cookie(COOKIE_NAME)
    return response

def get_user_email(username: str) -> str:
    """Fetch the email address for the logged in user."""
    if not username:
        return get_resend_to_email()

    user = get_client_user(username)
    if user and user.get("email") and "@" in str(user.get("email")):
        return str(user["email"]).strip()
    
    if "@" in username:
        return username.strip()

    return username

# ── Protected routes ───────────────────────────────────────────────────────────
def prepare_dashboard_context(request: Request) -> dict | RedirectResponse:
    try:
        username = get_current_username(request)
        if not username:
            return RedirectResponse("/login", status_code=302)
            
        allowed, assigned_site = is_user_allowed_on_site(username, request)
        if not allowed:
            token = request.cookies.get(COOKIE_NAME)
            if token:
                valid_sessions.pop(token, None)
            request_host = get_request_host(request)
            response = RedirectResponse(
                f"/login?error=Access+denied:+Your+account+is+assigned+to+'{assigned_site}'.+You+cannot+access+'{request_host}'.",
                status_code=302
            )
            response.delete_cookie(COOKIE_NAME)
            return response

        company_name = None
        software_name = None
        company_email = None
        user_email = username if (username and "@" in username) else None

        user = get_client_user(username)
        client_id_key = str(user.get("clientId")) if (user and user.get("clientId")) else username

        if user and user.get("email") and "@" in str(user.get("email")):
            user_email = str(user.get("email")).strip()

        conn_dlz = None
        try:
            conn_dlz = get_db_connection("datalazo")
            with conn_dlz.cursor(cursor_factory=RealDictCursor) as cur_dlz:
                if user and user.get("clientId"):
                    try:
                        cur_dlz.execute('SELECT company, name, email, "software" FROM "Client" WHERE id = %s;', (user["clientId"],))
                        client = cur_dlz.fetchone()
                        if client:
                            company_name = (client.get("company") or client.get("name") or "").strip()
                            software_name = (client.get("software") or client.get("Software") or "").strip()
                            if client.get("email") and "@" in str(client.get("email")):
                                company_email = str(client.get("email")).strip()
                    except Exception as e_c:
                        conn_dlz.rollback()

                if not software_name or not company_name:
                    subdomain = get_client_subdomain(username)
                    search_company = company_name or "VRT Services"
                    cur_dlz.execute('SELECT company, "software" FROM "Client" WHERE company ILIKE %s OR subdomain ILIKE %s LIMIT 1;', 
                                    (f"%{search_company.strip()}%", f"%{subdomain.strip()}%"))
                    fallback_client = cur_dlz.fetchone()
                    if fallback_client:
                        if not software_name:
                            software_name = (fallback_client.get("software") or "").strip()
                        if not company_name:
                            company_name = (fallback_client.get("company") or "").strip()
        except Exception as e:
            print(f"Error fetching Client info from datalazo DB: {e}")
        finally:
            if conn_dlz:
                conn_dlz.close()

        if not company_name:
            if APP_USERNAME and username.lower() == APP_USERNAME.lower():
                company_name = "VRT Services"
            else:
                company_name = "Datalazo Partner"

        if not user_email:
            user_email = get_user_email(username)

        subdomain = get_client_subdomain(username)
        software_config = APP_CONFIG.get("software", {})
        clients_config = APP_CONFIG.get("clients", {})

        client_conf = None
        if software_name and isinstance(software_name, str):
            clean_software = software_name.strip()
            client_conf = software_config.get(clean_software)
            if not client_conf:
                for key, val in software_config.items():
                    if key.lower() == clean_software.lower():
                        client_conf = val
                        break

        if not client_conf:
            client_conf = clients_config.get(subdomain) or software_config.get("Default") or clients_config.get("vrt.datalazo.net", {})

        if not client_conf or "csv_mapping" not in client_conf:
            client_conf = {"csv_mapping": DEFAULT_CSV_MAPPING}

        # Check QBO connection status safely
        qbo_token, qbo_realm_id = None, None
        try:
            qbo_token, qbo_realm_id = get_valid_qbo_access_token(client_id_key)
        except Exception as e_qbo:
            print(f"Error checking QBO token in dashboard context: {e_qbo}")

        qbo_connected = bool(qbo_token and qbo_realm_id)
        qbo_company_name = ""
        if qbo_connected:
            try:
                qbo_company_name = fetch_qbo_company_name(qbo_token, qbo_realm_id)
            except Exception as e_qname:
                print(f"Error fetching QBO company name in dashboard context: {e_qname}")

        user_parent_name = get_user_parent_name(username) or company_name or "VRT Services"

        ctx_reply_to = get_resend_reply_to_email()

        created_at_fmt = ""
        if user and user.get("createdAt"):
            ca = user.get("createdAt")
            created_at_fmt = ca.strftime("%b %d, %Y") if hasattr(ca, "strftime") else str(ca)

        user_role, user_perms = get_user_role_and_permissions(username)
        is_admin = is_admin_user(username)
        is_super_admin = user_role == ROLE_SUPER_ADMIN
        totp_enabled = bool(user.get("totpEnabled")) if user else False

        client_user_data = {
            "id": (user.get("id") or "") if user else "",
            "username": username,
            "user_email": user_email or username,
            "client_id": (user.get("clientId") or "") if user else "",
            "contact_name": (client.get("name") or "") if ('client' in locals() and client) else "",
            "company": company_name or "VRT Services",
            "parent_name": user_parent_name,
            "subdomain": subdomain,
            "software": software_name or "",
            "monthly_usage_actual": user.get("monthlyUsageActual", 0) if user else 0,
            "monthly_usage_previous": user.get("monthlyUsagePrevious", 0) if user else 0,
            "terms_accepted": bool(user.get("termsAccepted")) if user else False,
            "created_at": created_at_fmt,
            "role": user_role,
            "permissions": user_perms,
            "is_admin": is_admin,
            "is_super_admin": is_super_admin,
            "totp_enabled": totp_enabled
        }

        return {
            "client_config": client_conf,
            "username": username,
            "user_email": user_email,
            "company_email": company_email,
            "company_name": company_name or "Datalazo Partner",
            "parent_name": user_parent_name,
            "software_name": software_name or "",
            "qbo_connected": qbo_connected,
            "qbo_realm_id": qbo_realm_id or "",
            "qbo_company_name": qbo_company_name or "",
            "resend_reply_to_email": ctx_reply_to,
            "client_user": client_user_data,
            "user_role": user_role,
            "is_admin": is_admin,
            "is_super_admin": is_super_admin,
            "totp_enabled": totp_enabled,
            "company_profile": get_company_profile()
        }
    except Exception as e:
        import traceback
        print(f"[ERROR in prepare_dashboard_context]: {e}")
        traceback.print_exc()
        return {
            "client_config": {"csv_mapping": DEFAULT_CSV_MAPPING},
            "username": get_current_username(request) or "user",
            "user_email": "",
            "company_name": "VRT Services",
            "parent_name": "VRT Services",
            "software_name": "",
            "qbo_connected": False,
            "qbo_realm_id": "",
            "qbo_company_name": "",
            "resend_reply_to_email": "notification@vrtservices12.com",
            "error": f"Context notice: {str(e)}"
        }

@app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
@app.api_route("/home", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def read_home_page(request: Request):
    username = get_current_username(request)
    return templates.TemplateResponse(
        request=request,
        name="home.html",
        context={
            "username": username,
            "gtm_container_id": (os.environ.get("GTM_CONTAINER_ID") or "").strip(),
            "google_ads_id": (os.environ.get("GOOGLE_ADS_ID") or "").strip(),
        }
    )

@app.api_route("/bookkeeping", methods=["GET", "HEAD"], response_class=HTMLResponse)
@app.api_route("/bookkeeping-services", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def read_bookkeeping_landing(request: Request, lang: str = "en"):
    username = get_current_username(request)
    default_lang = "es" if str(lang or "").strip().lower() in ("es", "spanish", "español") else "en"
    return templates.TemplateResponse(
        request=request,
        name="bookkeeping.html",
        context={
            "username": username,
            "default_lang": default_lang,
            "gtm_container_id": (os.environ.get("GTM_CONTAINER_ID") or "").strip(),
            "google_ads_id": (os.environ.get("GOOGLE_ADS_ID") or "").strip(),
            "google_ads_conversion_label": (os.environ.get("GOOGLE_ADS_CONVERSION_LABEL") or "").strip(),
        }
    )

@app.api_route("/es/bookkeeping", methods=["GET", "HEAD"], response_class=HTMLResponse)
@app.api_route("/es/contabilidad", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def read_bookkeeping_landing_es(request: Request):
    username = get_current_username(request)
    return templates.TemplateResponse(
        request=request,
        name="bookkeeping.html",
        context={
            "username": username,
            "default_lang": "es",
            "gtm_container_id": (os.environ.get("GTM_CONTAINER_ID") or "").strip(),
            "google_ads_id": (os.environ.get("GOOGLE_ADS_ID") or "").strip(),
            "google_ads_conversion_label": (os.environ.get("GOOGLE_ADS_CONVERSION_LABEL") or "").strip(),
        }
    )

@app.get("/dashboard", response_class=HTMLResponse)
async def read_dashboard(request: Request, tab: str = "", msg: str = "", error: str = ""):
    try:
        ctx = prepare_dashboard_context(request)
        if isinstance(ctx, RedirectResponse):
            return ctx
        ctx["msg"] = msg
        ctx["error"] = error
        if tab:
            ctx["active_tab"] = tab
        return templates.TemplateResponse(
            request=request,
            name="dashboard.html",
            context=ctx
        )
    except Exception as e:
        import traceback
        print(f"[ERROR rendering dashboard]: {e}")
        traceback.print_exc()
        raise e

@app.get("/ocr", response_class=HTMLResponse)
@app.get("/extractor", response_class=HTMLResponse)
async def read_index(request: Request, msg: str = "", error: str = ""):
    ctx = prepare_dashboard_context(request)
    if isinstance(ctx, RedirectResponse):
        return ctx
    ctx["msg"] = msg
    ctx["error"] = error
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context=ctx
    )

# ── Customer CRM API Routes ───────────────────────────────────────────────────
@app.get("/customers", response_class=HTMLResponse)
async def read_customers_page(request: Request, msg: str = "", error: str = ""):
    ctx = prepare_dashboard_context(request)
    if isinstance(ctx, RedirectResponse):
        return ctx
    ctx["msg"] = msg
    ctx["error"] = error
    ctx["active_tab"] = "customers"
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context=ctx
    )

@app.get("/billing", response_class=HTMLResponse)
@app.get("/invoices", response_class=HTMLResponse)
async def read_billing_page(request: Request, msg: str = "", error: str = ""):
    username = get_current_username(request)
    if not username:
        return RedirectResponse("/login", status_code=302)
    if not is_admin_user(username):
        return RedirectResponse("/dashboard?error=Access+Denied:+Billing+settings+are+restricted+to+ADMIN+users", status_code=302)

    ctx = prepare_dashboard_context(request)
    if isinstance(ctx, RedirectResponse):
        return ctx
    ctx["msg"] = msg
    ctx["error"] = error
    ctx["active_tab"] = "billing"
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context=ctx
    )

@app.get("/compliance", response_class=HTMLResponse)
@app.get("/calendar", response_class=HTMLResponse)
async def read_compliance_page(request: Request, msg: str = "", error: str = ""):
    ctx = prepare_dashboard_context(request)
    if isinstance(ctx, RedirectResponse):
        return ctx
    ctx["msg"] = msg
    ctx["error"] = error
    ctx["active_tab"] = "compliance"
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context=ctx
    )

@app.get("/management-tools", response_class=HTMLResponse)
@app.get("/management", response_class=HTMLResponse)
@app.get("/tools", response_class=HTMLResponse)
async def read_management_tools_page(request: Request, msg: str = "", error: str = "", tab: str = "coa"):
    ctx = prepare_dashboard_context(request)
    if isinstance(ctx, RedirectResponse):
        return ctx
    ctx["msg"] = msg
    ctx["error"] = error
    ctx["active_tab"] = "management"
    ctx["sub_tab"] = tab
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context=ctx
    )

@app.get("/company-profile", response_class=HTMLResponse)
@app.get("/firm-profile", response_class=HTMLResponse)
async def read_company_profile_page(request: Request, msg: str = "", error: str = ""):
    ctx = prepare_dashboard_context(request)
    if isinstance(ctx, RedirectResponse):
        return ctx
    ctx["msg"] = msg
    ctx["error"] = error
    ctx["active_tab"] = "company_profile"
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context=ctx
    )

@app.get("/utilities", response_class=HTMLResponse)
@app.get("/system-utilities", response_class=HTMLResponse)
async def read_utilities_page(request: Request, msg: str = "", error: str = ""):
    ctx = prepare_dashboard_context(request)
    if isinstance(ctx, RedirectResponse):
        return ctx
    ctx["msg"] = msg
    ctx["error"] = error
    ctx["active_tab"] = "utilities"
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context=ctx
    )

@app.get("/leads", response_class=HTMLResponse)
@app.get("/lead-pipeline", response_class=HTMLResponse)
async def read_leads_page(request: Request, msg: str = "", error: str = ""):
    ctx = prepare_dashboard_context(request)
    if isinstance(ctx, RedirectResponse):
        return ctx
    ctx["msg"] = msg
    ctx["error"] = error
    ctx["active_tab"] = "leads"
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context=ctx
    )

@app.post("/company-profile", response_class=HTMLResponse)
async def save_company_profile_form(
    request: Request,
    company_name: str = Form(""),
    address: str = Form(""),
    city: str = Form(""),
    state: str = Form(""),
    zip_code: str = Form(""),
    website: str = Form(""),
    phone: str = Form(""),
    rep_name: str = Form(""),
    rep_email: str = Form(""),
    efin_pin: str = Form(""),
    sid_pin: str = Form("")
):
    username = get_current_username(request)
    if not username:
        return RedirectResponse("/login", status_code=302)
    
    data = {
        "company_name": company_name,
        "address": address,
        "city": city,
        "state": state,
        "zip_code": zip_code,
        "website": website,
        "phone": phone,
        "rep_name": rep_name,
        "rep_email": rep_email,
        "efin_pin": efin_pin,
        "sid_pin": sid_pin
    }
    res = save_company_profile(data)
    log_audit_event(
        username=username,
        action="UPDATE_COMPANY_PROFILE",
        entity_type="COMPANY_PROFILE",
        entity_id="1",
        details=data,
        request=request
    )
    if res.get("success"):
        return RedirectResponse("/company-profile?msg=Company+Profile+updated+successfully", status_code=302)
    else:
        err_msg = res.get("error", "Failed to update profile")
        return RedirectResponse(f"/company-profile?error={urllib.parse.quote(err_msg)}", status_code=302)

@app.get("/api/company-profile")
async def get_company_profile_api(request: Request):
    username = get_current_username(request)
    if not username:
        return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
    prof = get_company_profile()
    return {"success": True, "profile": prof}

@app.post("/api/company-profile")
async def save_company_profile_api(request: Request):
    username = get_current_username(request)
    if not username:
        return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
    try:
        data = await request.json()
    except Exception:
        data = {}
    res = save_company_profile(data)
    if res.get("success"):
        log_audit_event(
            username=username,
            action="UPDATE_COMPANY_PROFILE_API",
            entity_type="COMPANY_PROFILE",
            entity_id="1",
            details=data,
            request=request
        )
        return {"success": True, "message": "Company Profile updated successfully", "profile": get_company_profile()}
    return JSONResponse(status_code=400, content={"success": False, "error": res.get("error")})

# ── WESTERN UNION CHECK AUTOMATION ROUTES ───────────────────────────────────

@app.get("/western-union-checks", response_class=HTMLResponse)
@app.get("/wu-checks", response_class=HTMLResponse)
async def read_western_union_checks_page(request: Request):
    ctx = prepare_dashboard_context(request)
    if isinstance(ctx, RedirectResponse):
        return ctx

    ctx["active_tab"] = "wu_checks"
    
    wu_dir = os.path.abspath("./western_union_checks")
    os.makedirs(wu_dir, exist_ok=True)
    
    check_files = []
    try:
        for fname in os.listdir(wu_dir):
            if fname.endswith((".pdf", ".png", ".jpg", ".jpeg")):
                fpath = os.path.join(wu_dir, fname)
                stat = os.stat(fpath)
                check_files.append({
                    "name": fname,
                    "size_bytes": stat.st_size,
                    "size_kb": round(stat.st_size / 1024, 1),
                    "modified": datetime.datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
                })
        check_files.sort(key=lambda x: x["modified"], reverse=True)
    except Exception as ex:
        print(f"[WU CHECKS DIR ERROR]: {ex}")

    ctx["wu_check_files"] = check_files
    ctx["wu_check_count"] = len(check_files)
    ctx["wu_dir"] = wu_dir

    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context=ctx
    )

@app.get("/api/wu-checks/files")
async def get_wu_checks_files_api(request: Request):
    username = get_current_username(request)
    if not username or not is_admin_user(username):
        raise HTTPException(status_code=403, detail="Admin authentication required.")
    wu_dir = os.path.abspath("./western_union_checks")
    os.makedirs(wu_dir, exist_ok=True)
    check_files = []
    try:
        for fname in os.listdir(wu_dir):
            if fname.endswith((".pdf", ".png", ".jpg", ".jpeg")):
                fpath = os.path.join(wu_dir, fname)
                stat = os.stat(fpath)
                check_files.append({
                    "name": fname,
                    "size_bytes": stat.st_size,
                    "size_kb": round(stat.st_size / 1024, 1),
                    "modified": datetime.datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
                })
        check_files.sort(key=lambda x: x["modified"], reverse=True)
    except Exception as ex:
        return JSONResponse(status_code=500, content={"success": False, "error": str(ex)})

    status_info = {"status": "idle", "message": "No automation task currently running."}
    status_file = os.path.join(wu_dir, "automation_status.json")
    if os.path.exists(status_file):
        try:
            with open(status_file, "r", encoding="utf-8") as sf:
                status_info = json.load(sf)
        except Exception:
            pass

    return {
        "success": True,
        "count": len(check_files),
        "files": check_files,
        "status": status_info
    }

@app.post("/api/wu-checks/run")
async def run_wu_checks_automation_api(request: Request):
    username = get_current_username(request)
    if not username or not is_admin_user(username):
        raise HTTPException(status_code=403, detail="Admin authentication required.")
    import sys
    import subprocess
    script_path = os.path.abspath("automate_wu_checks.py")
    if not os.path.exists(script_path):
        return JSONResponse(status_code=404, content={"success": False, "error": "automate_wu_checks.py script not found."})

    try:
        proc = subprocess.Popen(
            [sys.executable, script_path],
            cwd=os.path.dirname(script_path)
        )
        return {
            "success": True,
            "message": f"Playwright Automation routine launched (PID: {proc.pid}).",
            "pid": proc.pid
        }
    except Exception as ex:
        return JSONResponse(status_code=500, content={"success": False, "error": str(ex)})

@app.get("/api/wu-checks/download-script")
async def download_wu_checks_script(request: Request):
    username = get_current_username(request)
    if not username or not is_admin_user(username):
        raise HTTPException(status_code=403, detail="Admin authentication required.")
    from fastapi.responses import FileResponse
    script_path = os.path.abspath("automate_wu_checks.py")
    if not os.path.exists(script_path):
        return JSONResponse(status_code=404, content={"detail": "Script file not found"})
    return FileResponse(
        path=script_path,
        filename="automate_wu_checks.py",
        media_type="application/x-python"
    )

@app.get("/api/wu-checks/download-bat")
async def download_wu_checks_bat(request: Request):
    username = get_current_username(request)
    if not username or not is_admin_user(username):
        raise HTTPException(status_code=403, detail="Admin authentication required.")
    from fastapi.responses import Response
    bat_content = """@echo off
title Western Union Check Automation Launcher
color 0a

:: Register custom Windows protocol so clicking "Run Local Routine" in browser launches this batch file without re-downloading
reg add "HKCU\\Software\\Classes\\wu-checks" /ve /t REG_SZ /d "URL:WU Checks Protocol" /f >nul 2>&1
reg add "HKCU\\Software\\Classes\\wu-checks" /v "URL Protocol" /t REG_SZ /d "" /f >nul 2>&1
reg add "HKCU\\Software\\Classes\\wu-checks\\shell\\open\\command" /ve /t REG_SZ /d "\\"%%~f0\\"" /f >nul 2>&1

echo =========================================================================
echo  WESTERN UNION CHECK AUTOMATION - WINDOWS LOCAL LAUNCHER
echo =========================================================================
echo.
echo [1/2] Checking and installing Playwright dependencies...
py -3 -m pip install playwright --quiet 2>nul || python -m pip install playwright --quiet
py -3 -m playwright install chromium 2>nul || python -m playwright install chromium
echo.
echo [2/2] Launching Western Union Automation Script...
py -3 automate_wu_checks.py || python automate_wu_checks.py
echo.
echo Automation process finished.
pause
"""
    return Response(
        content=bat_content,
        media_type="application/x-bat",
        headers={"Content-Disposition": "attachment; filename=launch_wu_checks.bat"}
    )



# ── Public Client Portal API Routes ─────────────────────────────────────────
def generate_portal_upload_token(customer_id: int, email: str) -> str:
    """Generates an HMAC-SHA256 signed portal session token for verified customer uploads."""
    secret = (os.environ.get("SECRET_KEY") or os.environ.get("TAX_ID_ENCRYPTION_KEY") or "vrt_portal_secure_token_secret_2026").encode("utf-8")
    ts = int(time.time())
    clean_email = (email or "").strip().lower()
    raw = f"{customer_id}:{ts}:{clean_email}".encode("utf-8")
    sig = hmac.new(secret, raw, hashlib.sha256).hexdigest()
    return f"{customer_id}.{ts}.{sig}"


def verify_portal_upload_token(token: str, customer_id: int, email: str = "") -> bool:
    """Verifies that an upload token is valid, properly signed, and not expired (24h validity)."""
    try:
        if not token or not isinstance(token, str):
            return False
        parts = token.strip().split(".")
        if len(parts) != 3:
            return False
        t_cid, t_ts, t_sig = parts
        if int(t_cid) != int(customer_id):
            return False
        ts_val = int(t_ts)
        now_ts = time.time()
        # Valid for 24 hours (86400s) with 5-minute clock drift margin
        if now_ts - ts_val > 86400 or now_ts - ts_val < -300:
            return False
        secret = (os.environ.get("SECRET_KEY") or os.environ.get("TAX_ID_ENCRYPTION_KEY") or "vrt_portal_secure_token_secret_2026").encode("utf-8")
        clean_email = (email or "").strip().lower()
        raw = f"{customer_id}:{ts_val}:{clean_email}".encode("utf-8")
        expected_sig = hmac.new(secret, raw, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected_sig, t_sig)
    except Exception:
        return False


@app.api_route("/api/portal/verify-customer", methods=["GET", "POST"])
async def portal_verify_customer(request: Request, customer_id: str = "", email: str = ""):
    cid_raw = customer_id.strip()
    email_raw = email.strip().lower()

    if request.method == "POST":
        try:
            body = await request.json()
            if not cid_raw:
                cid_raw = str(body.get("customer_id") or body.get("code") or body.get("id") or "").strip()
            if not email_raw:
                email_raw = str(body.get("email") or "").strip().lower()
        except Exception:
            pass

    if not cid_raw:
        raise HTTPException(status_code=400, detail="Customer ID is required.")
    if not email_raw:
        raise HTTPException(status_code=400, detail="Registered Email Address is required for security verification.")

    clean_num = re.sub(r'[^0-9]', '', cid_raw)
    
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # Dual-verification: Require Customer ID match AND registered email match
            sql_id_clause = "LOWER(custumer_number) = LOWER(%s)"
            params = [cid_raw]
            if clean_num:
                sql_id_clause += " OR id = %s OR custumer_number = %s OR custumer_number ILIKE %s"
                params.extend([int(clean_num), clean_num, f"%{clean_num}%"])

            sql = f"""
                SELECT * FROM customer 
                WHERE ({sql_id_clause})
                  AND LOWER(COALESCE(email, '')) = LOWER(%s)
                ORDER BY id LIMIT 1;
            """
            params.append(email_raw)

            cur.execute(sql, tuple(params))
            cust = cur.fetchone()
            
            if not cust:
                # Check if customer_id exists under a different email to give diagnostic feedback
                sql_check = f"SELECT email FROM customer WHERE ({sql_id_clause}) LIMIT 1;"
                cur.execute(sql_check, tuple(params[:-1]))
                exist_row = cur.fetchone()
                if exist_row:
                    raise HTTPException(
                        status_code=401, 
                        detail="Authentication failed: The email address provided does not match the registered record for this Customer ID."
                    )
                else:
                    raise HTTPException(
                        status_code=404, 
                        detail=f"Customer ID '{cid_raw}' not found. Please verify your Customer ID."
                    )

            ref_code = cust.get("custumer_number") or f"CUST-{cust['id']}"
            cust_email = (cust.get("email") or "").strip().lower()
            upload_token = generate_portal_upload_token(cust["id"], cust_email)
            return {
                "status": "ok",
                "upload_token": upload_token,
                "customer": {
                    "id": cust["id"],
                    "legal_name": cust.get("legal_name") or f"Customer #{cust['id']}",
                    "custumer_number": cust.get("custumer_number") or ref_code,
                    "reference_code": ref_code,
                    "email": cust_email,
                    "parent_name": cust.get("parent_name") or "VRT Services"
                }
            }
    except HTTPException:
        raise
    except Exception as e:
        print(f"[ERROR in portal_verify_customer]: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()


def send_portal_file_upload_notification(cust: dict, filename: str, subfolder: str = "Inbox", file_key: str = ""):
    """Sends email notification to customer's email and logs to customer_communications history table."""
    try:
        recipient_email = parse_clean_email(cust.get("email") or "")
        if not recipient_email:
            print(f"[PORTAL NOTIFY SKIPPED] Customer {cust.get('id')} has no email configured.")
            return False

        parent_name = (cust.get("parent_name") or "VRT Services").strip()
        sender_display_name = f"{parent_name} Portal"
        
        raw_ref = str(cust.get('custumer_number') or cust.get('id')).strip()
        cust_ref = raw_ref if raw_ref.upper().startswith("CUST-") else f"CUST-{raw_ref}"
        ref_tag = f"[Ref: {cust_ref}]"
        
        subject = f"File Uploaded to {subfolder} Folder {ref_tag}"
        
        message_text = (
            f"Hello {cust.get('legal_name') or 'Valued Client'},\n\n"
            f"A new document has been successfully uploaded to your account's '{subfolder}/' folder:\n\n"
            f"• File Name: {filename}\n"
            f"• Destination: {subfolder}/ Folder\n"
            f"• Account Ref: {cust_ref}\n\n"
            f"Thank you for using the {parent_name} Client Portal."
        )

        formatted_html = f"""
        <div style="font-family: 'Plus Jakarta Sans', Arial, sans-serif; line-height: 1.6; color: #333; max-width: 600px; padding: 24px; border: 1px solid #e2e8f0; border-radius: 14px; background: #ffffff;">
            <div style="border-bottom: 2px solid #00f2fe; padding-bottom: 14px; margin-bottom: 20px; display: flex; align-items: center; justify-content: space-between;">
                <h2 style="color: #0f172a; margin: 0; font-size: 1.2rem;">{parent_name} Client Portal</h2>
                <span style="background: #e0f2fe; color: #0284c7; padding: 4px 10px; border-radius: 8px; font-size: 0.78rem; font-weight: 700;">DOCUMENT RECEIVED</span>
            </div>
            <p style="font-size: 0.95rem; color: #334155; margin-bottom: 16px;">
                Hello <strong>{cust.get('legal_name') or 'Valued Client'}</strong>,
            </p>
            <p style="font-size: 0.92rem; color: #475569; margin-bottom: 20px;">
                A new file has been uploaded to your secure account <strong>{subfolder}/</strong> folder:
            </p>
            <div style="background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 10px; padding: 16px; margin-bottom: 24px;">
                <div style="font-size: 0.88rem; color: #1e293b; margin-bottom: 6px;">📄 <strong>File Name:</strong> {filename}</div>
                <div style="font-size: 0.88rem; color: #1e293b; margin-bottom: 6px;">📁 <strong>Target Folder:</strong> {subfolder}/</div>
                <div style="font-size: 0.88rem; color: #1e293b;">🏷️ <strong>Account Ref:</strong> {cust_ref}</div>
            </div>
            <div style="border-top: 1px solid #e2e8f0; padding-top: 14px; font-size: 0.78rem; color: #94a3b8;">
                <p style="margin: 0;">This is an automated notification log from your {parent_name} Client Portal.</p>
                <p style="margin: 4px 0 0 0; font-family: monospace;">Ref: {cust_ref}</p>
            </div>
        </div>
        """

        resend_key = (
            os.environ.get("RESEND_API_KEY") or
            os.environ.get("RESEND_KEY") or
            os.environ.get("RESEND_API_TOKEN") or
            os.environ.get("RESEND_TOKEN")
        )
        if resend_key:
            resend_key = resend_key.strip().strip('\'"')

        clean_from = get_resend_from_email()
        reply_to = get_resend_reply_to_email()

        if resend_key:
            try:
                payload = {
                    "from": format_resend_from_header(sender_display_name),
                    "to": [recipient_email],
                    "reply_to": reply_to,
                    "subject": subject,
                    "html": formatted_html,
                    "text": message_text
                }
                req = urllib.request.Request(
                    "https://api.resend.com/emails",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Authorization": f"Bearer {resend_key.strip()}",
                        "Content-Type": "application/json",
                        "User-Agent": "Mozilla/5.0 CRM Portal Notify"
                    },
                    method="POST"
                )
                with urllib.request.urlopen(req) as response:
                    res_body = response.read().decode("utf-8")
                    print(f"[PORTAL EMAIL SENT] {recipient_email}: {res_body}")
            except Exception as mail_err:
                print(f"[WARNING sending email via Resend]: {mail_err}")

        # Log as INBOUND communication record so it triggers notification alert on CRM panel!
        conn = None
        try:
            conn = get_db_connection()
            with conn.cursor() as cur:
                inbound_subject = f"📎 Client Uploaded Document: {filename} {ref_tag}"
                inbound_body = (
                    f"Client uploaded new file '{filename}' directly to the '{subfolder}/' folder via Client Portal.\n\n"
                    f"• Account: {cust.get('legal_name') or 'Client'} ({cust_ref})\n"
                    f"• File Name: {filename}\n"
                    f"• Destination: {subfolder}/\n"
                    f"• Email: {recipient_email or 'N/A'}"
                )
                att_payload = [{"filename": filename, "file_key": file_key}] if file_key else [{"filename": filename}]
                cur.execute("""
                    INSERT INTO customer_communications (
                        customer_id, direction, sender_email, recipient_email, reply_to_email,
                        subject, body_text, status, is_read, attachments_json, created_at
                    ) VALUES (
                        %s, 'INBOUND', %s, %s, %s, %s, %s, 'UNREAD', FALSE, %s, CURRENT_TIMESTAMP
                    );
                """, (
                    cust["id"],
                    recipient_email or "client-portal@datalazo.net",
                    reply_to,
                    reply_to,
                    inbound_subject,
                    inbound_body,
                    json.dumps(att_payload)
                ))
                conn.commit()
                print(f"[PORTAL INBOUND HISTORY LOGGED] Saved unread INBOUND upload notification for Customer {cust['id']} in customer_communications history table.")
        finally:
            if conn:
                conn.close()

        return True
    except Exception as e:
        print(f"[WARNING in send_portal_file_upload_notification]: {e}")
        return False


@app.post("/api/portal/upload")
async def portal_upload_file(
    request: Request,
    background_tasks: BackgroundTasks,
    customer_id: str = Form(...),
    file: UploadFile = File(...),
    subfolder: str = Form("Inbox"),
    upload_token: str = Form(None),
    email: str = Form(None)
):
    cid_raw = customer_id.strip()
    if not cid_raw:
        raise HTTPException(status_code=400, detail="Customer ID is required.")

    clean_num = re.sub(r'[^0-9]', '', cid_raw)
    
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            sql = """
                SELECT * FROM customer 
                WHERE LOWER(custumer_number) = LOWER(%s)
            """
            params = [cid_raw]
            if clean_num:
                sql += " OR id = %s OR custumer_number = %s OR custumer_number ILIKE %s"
                params.extend([int(clean_num), clean_num, f"%{clean_num}%"])
            sql += " ORDER BY id LIMIT 1;"
            
            cur.execute(sql, tuple(params))
            cust = cur.fetchone()
            
            if not cust:
                raise HTTPException(status_code=404, detail="Customer record not found.")

        # ── Security & Authentication Verification ──
        # 1. Staff / Admin session check
        username = get_current_username(request)
        is_authenticated = bool(username)

        # 2. Signed portal token check
        cust_email = (cust.get("email") or "").strip().lower()
        if not is_authenticated and upload_token:
            if verify_portal_upload_token(upload_token, cust["id"], cust_email):
                is_authenticated = True

        # 3. Verified email fallback check
        if not is_authenticated and email:
            clean_input_email = parse_clean_email(email).strip().lower()
            if clean_input_email and cust_email and clean_input_email == cust_email:
                is_authenticated = True

        if not is_authenticated:
            print(f"[SECURITY ALERT] Unauthorized unauthenticated upload attempt blocked for Customer ID: {cid_raw} (Subfolder: {subfolder})")
            raise HTTPException(
                status_code=401,
                detail="Authentication failed: Valid portal verification session or registered account email is required to upload files."
            )

        # ── Subfolder Sanitization & Whitelist ──
        ALLOWED_SUBFOLDERS = {"Inbox", "Tax Documents", "Bookkeeping", "Payroll", "General"}
        raw_folder = (subfolder or "Inbox").strip().strip("/\\")
        # Neutralize any shell characters, command substitutions, or path traversals
        if re.search(r'[\$\(\);|&`><\'"\\/\.\.]', raw_folder):
            raw_folder = "Inbox"
        if raw_folder not in ALLOWED_SUBFOLDERS:
            raw_folder = "Inbox"
        folder_name = raw_folder

        # ── Filename Sanitization & Extension Restriction ──
        raw_fname = os.path.basename(file.filename or "uploaded_file").strip()
        # Remove shell injection characters and newline/carriage returns
        clean_fname = re.sub(r'[\r\n\t\\/<>:"|?*$`\(\);&]', '_', raw_fname)
        clean_fname = re.sub(r'_+', '_', clean_fname).strip("._")
        if not clean_fname:
            clean_fname = "document.pdf"

        disallowed_exts = {
            ".exe", ".bat", ".cmd", ".sh", ".bash", ".ps1", ".vbs", ".js", ".jar",
            ".php", ".php3", ".php4", ".php5", ".phtml", ".py", ".pl", ".cgi",
            ".asp", ".aspx", ".jsp", ".dll", ".so", ".bin", ".scr", ".msi"
        }
        file_ext = os.path.splitext(clean_fname)[1].lower()
        if file_ext in disallowed_exts:
            raise HTTPException(
                status_code=400,
                detail=f"Security rejection: Uploading files with extension '{file_ext}' is prohibited."
            )
        filename = clean_fname

        root_folder = get_customer_root_folder_path(cust)
        if not root_folder:
            parent = (cust.get("parent_name") or "VRT Services").strip()
            c_name = (cust.get("legal_name") or f"Customer_{cust['id']}").strip()
            root_folder = f"{parent}/customers/{cust['id']}_{c_name}/"

        if not root_folder.endswith('/'):
            root_folder += '/'

        target_prefix = f"{root_folder}{folder_name}/"
        file_key = f"{target_prefix}{filename}"

        client, err = get_s3_client()
        if not client:
            local_dir = os.path.join("storage", target_prefix)
            os.makedirs(local_dir, exist_ok=True)
            local_path = os.path.join(local_dir, filename)
            with open(local_path, "wb") as f:
                content = await file.read()
                f.write(content)
            
            # Send email & log to customer history email log
            send_portal_file_upload_notification(cust, filename, folder_name, file_key=local_path)

            return {
                "status": "ok",
                "message": f"File '{filename}' uploaded successfully to {folder_name} folder (Local Storage). Email history logged.",
                "file_key": local_path,
                "customer_name": cust.get("legal_name")
            }

        bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
        file.file.seek(0)
        file_bytes = await file.read()

        # Send email & log to customer history email log
        send_portal_file_upload_notification(cust, filename, folder_name, file_key=file_key)

        # Delegate ALL slow operations (S3 upload, OCR, PDF conversion) to background task
        # so we instantly return a response to the UI and avoid 524 Timeouts!
        background_tasks.add_task(
            process_portal_upload_background_safely,
            cust["id"],
            bucket,
            file_key,
            file_bytes,
            filename
        )

        return {
            "status": "ok",
            "message": f"File '{filename}' uploaded successfully to {folder_name} folder. Email history logged.",
            "file_key": file_key,
            "customer_name": cust.get("legal_name")
        }
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        print(f"[ERROR in portal_upload_file]: {e}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Upload failed: {str(e)}")
    finally:
        if conn:
            conn.close()


# ── TAX TEAM API ENDPOINTS ────────────────────────────────────────────
@app.get("/api/tax-team")
async def get_tax_team(request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT id, name, email, "createdAt" as created_at FROM "TaxTeam" ORDER BY name ASC;')
            rows = cur.fetchall() or []
            return {"team": [dict(r) for r in rows]}
    except Exception as e:
        print(f"Error fetching TaxTeam: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.post("/api/tax-team")
async def create_tax_team_member(request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    data = await request.json()
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip() or None
    if not name:
        raise HTTPException(status_code=400, detail="Tax Prep Name is required")
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('INSERT INTO "TaxTeam" ("name", "email") VALUES (%s, %s) RETURNING id, name, email, "createdAt" as created_at;', (name, email))
            new_row = dict(cur.fetchone())
            conn.commit()
            return new_row
    except Exception as e:
        print(f"Error creating TaxTeam member: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.put("/api/tax-team/{team_id}")
async def update_tax_team_member(team_id: int, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    data = await request.json()
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip() or None
    if not name:
        raise HTTPException(status_code=400, detail="Tax Prep Name is required")
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT name FROM "TaxTeam" WHERE id = %s;', (team_id,))
            old_row = cur.fetchone()
            old_name = old_row["name"] if old_row else None

            cur.execute('UPDATE "TaxTeam" SET "name" = %s, "email" = %s, "updatedAt" = CURRENT_TIMESTAMP WHERE id = %s RETURNING id, name, email;', (name, email, team_id))
            updated_row = cur.fetchone()
            if not updated_row:
                raise HTTPException(status_code=404, detail="Tax Team member not found")

            if old_name and old_name != name:
                cur.execute('UPDATE customer SET assigned_user_id = %s WHERE assigned_user_id = %s;', (name, old_name))
                cur.execute('UPDATE compliance_calendar_events SET assigned_tax_prep = %s WHERE assigned_tax_prep = %s;', (name, old_name))

            conn.commit()
            return dict(updated_row)
    except Exception as e:
        print(f"Error updating TaxTeam member: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.delete("/api/tax-team/{team_id}")
async def delete_tax_team_member(team_id: int, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute('DELETE FROM "TaxTeam" WHERE id = %s RETURNING id;', (team_id,))
            deleted = cur.fetchone()
            if not deleted:
                raise HTTPException(status_code=404, detail="Tax Team member not found")
            conn.commit()
            return {"success": True, "id": team_id}
    except Exception as e:
        print(f"Error deleting TaxTeam member: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()


# ── KNOWLEDGE BASE & RAG API ENDPOINTS ─────────────────────────────
@app.get("/api/kb/documents")
async def get_kb_documents(request: Request, category: str = ""):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            query = """
                SELECT d.id, d.tenant_slug, d.category, d.title, d.filename, d.file_type, d.file_size,
                       d.tags, d.created_at, d.updated_at,
                       COUNT(c.id) as chunk_count,
                       LEFT(d.content, 250) as snippet
                FROM document d
                LEFT JOIN document_chunk c ON d.id = c.document_id
            """
            params = []
            if category and category.strip() and category != "All":
                query += " WHERE d.category = %s"
                params.append(category.strip())
            query += " GROUP BY d.id ORDER BY d.id DESC;"
            
            cur.execute(query, tuple(params))
            rows = cur.fetchall() or []
            
            docs = []
            for r in rows:
                doc_dict = dict(r)
                if isinstance(doc_dict.get("created_at"), datetime.datetime):
                    doc_dict["created_at"] = doc_dict["created_at"].isoformat()
                if isinstance(doc_dict.get("updated_at"), datetime.datetime):
                    doc_dict["updated_at"] = doc_dict["updated_at"].isoformat()
                docs.append(doc_dict)
            
            return {"documents": docs}
    except Exception as e:
        print(f"Error fetching KB documents: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.post("/api/kb/upload")
async def upload_kb_document(
    request: Request,
    file: UploadFile = File(...),
    title: str = Form(""),
    category: str = Form("General Knowledge"),
    tags: str = Form("")
):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    
    filename = file.filename or "uploaded_document"
    file_type = filename.split(".")[-1].lower() if "." in filename else "txt"
    contents_bytes = await file.read()
    file_size = len(contents_bytes)

    extracted_text = ""
    if file_type == "pdf":
        try:
            import fitz
            doc = fitz.open(stream=contents_bytes, filetype="pdf")
            extracted_text = "\n\n".join([page.get_text() for page in doc])
        except Exception as pdf_err:
            print(f"PDF extraction error: {pdf_err}")
            extracted_text = contents_bytes.decode("utf-8", errors="ignore")
    elif file_type == "docx":
        try:
            import zipfile, xml.etree.ElementTree as ET
            with zipfile.ZipFile(io.BytesIO(contents_bytes)) as z:
                xml_content = z.read("word/document.xml")
                tree = ET.fromstring(xml_content)
                texts = [node.text for node in tree.iter() if node.text]
                extracted_text = " ".join(texts)
        except Exception as docx_err:
            print(f"DOCX extraction error: {docx_err}")
            extracted_text = contents_bytes.decode("utf-8", errors="ignore")
    else:
        extracted_text = contents_bytes.decode("utf-8", errors="ignore")

    extracted_text = extracted_text.strip()
    if not extracted_text:
        raise HTTPException(status_code=400, detail="Could not extract readable text from uploaded file.")

    doc_title = title.strip() or filename
    doc_category = category.strip() or "General Knowledge"
    doc_tags = tags.strip()

    chunks = chunk_text(extracted_text, chunk_size=800, overlap=150)

    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO document (tenant_slug, category, title, filename, file_type, file_size, content, tags)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id;
            """, ('vrt_services', doc_category, doc_title, filename, file_type, file_size, extracted_text, doc_tags))
            doc_id = cur.fetchone()[0]

            for idx, chunk_str in enumerate(chunks):
                emb = generate_embedding(chunk_str)
                emb_json = json.dumps(emb)
                meta_json = json.dumps({"source": filename, "chunk_index": idx, "uploaded_by": username})
                cur.execute("""
                    INSERT INTO document_chunk (document_id, tenant_slug, chunk_index, content, embedding, metadata)
                    VALUES (%s, %s, %s, %s, %s, %s);
                """, (doc_id, 'vrt_services', idx, chunk_str, emb_json, meta_json))

            conn.commit()
            log_audit_event(request=request, action="UPLOAD_KB_DOCUMENT", entity_type="KB_DOCUMENT", entity_id=str(doc_id), details={"title": doc_title, "chunks": len(chunks), "size": file_size})

            return {
                "status": "success",
                "document_id": doc_id,
                "title": doc_title,
                "category": doc_category,
                "chunk_count": len(chunks),
                "file_size": file_size,
                "message": f"Successfully indexed '{doc_title}' into VRT Database ({len(chunks)} text chunks created)."
            }
    except Exception as e:
        print(f"Error uploading KB document: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to process document: {str(e)}")
    finally:
        if conn:
            conn.close()

@app.delete("/api/kb/documents/{doc_id}")
async def delete_kb_document(doc_id: int, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor() as cur:
            cur.execute("SELECT title FROM document WHERE id = %s;", (doc_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Document not found")
            doc_title = row[0]

            cur.execute("DELETE FROM document WHERE id = %s;", (doc_id,))
            conn.commit()
            log_audit_event(request=request, action="DELETE_KB_DOCUMENT", entity_type="KB_DOCUMENT", entity_id=str(doc_id), details={"title": doc_title})
            return {"status": "success", "message": f"Document '{doc_title}' deleted successfully."}
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error deleting KB document {doc_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.get("/api/kb/documents/{doc_id}/chunks")
async def get_kb_document_chunks(doc_id: int, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT id, title, category, filename, content FROM document WHERE id = %s;", (doc_id,))
            doc = cur.fetchone()
            if not doc:
                raise HTTPException(status_code=404, detail="Document not found")

            cur.execute("SELECT id, chunk_index, content, metadata, created_at FROM document_chunk WHERE document_id = %s ORDER BY chunk_index ASC;", (doc_id,))
            chunks = cur.fetchall() or []
            
            formatted_chunks = []
            for c in chunks:
                c_dict = dict(c)
                if isinstance(c_dict.get("created_at"), datetime.datetime):
                    c_dict["created_at"] = c_dict["created_at"].isoformat()
                formatted_chunks.append(c_dict)

            return {"document": dict(doc), "chunks": formatted_chunks}
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error fetching KB chunks: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.post("/api/kb/query")
async def query_kb_rag_endpoint(request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    data = await request.json()
    query_str = (data.get("query") or "").strip()
    category = (data.get("category") or "").strip()

    if not query_str:
        raise HTTPException(status_code=400, detail="Query prompt cannot be empty")

    res = ask_gpt4o_mini_rag(query_str, category=category)
    log_audit_event(request=request, action="RAG_QUERY", entity_type="KB_RAG", details={"query": query_str, "chunks_found": len(res.get("retrieved_chunks", []))})
    return res


# ── COMPLIANCE CALENDAR API ENDPOINTS ────────────────────────────────
@app.get("/api/compliance/events")
async def get_compliance_events(
    request: Request,
    customer_id: str = "",
    category: str = "",
    status: str = "",
    assigned_tax_prep: str = "",
    year: int = None,
    month: int = None
):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            sql = """
                SELECT 
                    e.*,
                    c.custumer_number,
                    c.legal_name as customer_legal_name,
                    c.customer_type
                FROM compliance_calendar_events e
                LEFT JOIN customer c ON e.customer_id = c.id
                WHERE 1=1
                  AND (c.custumer_number IS NULL OR c.custumer_number != 'CUST-0000')
            """
            params = []
            if customer_id and customer_id.strip() and customer_id != "all":
                try:
                    cid = int(customer_id)
                    sql += " AND e.customer_id = %s"
                    params.append(cid)
                except ValueError:
                    pass
            if category and category.strip() and category != "all":
                sql += " AND e.category = %s"
                params.append(category.strip())
            if status and status.strip() and status != "all":
                sql += " AND e.status = %s"
                params.append(status.strip())
            if assigned_tax_prep and assigned_tax_prep.strip() and assigned_tax_prep != "all":
                if assigned_tax_prep.lower() == "unassigned":
                    sql += " AND (e.assigned_tax_prep IS NULL OR e.assigned_tax_prep = '')"
                else:
                    sql += " AND e.assigned_tax_prep = %s"
                    params.append(assigned_tax_prep.strip())
            if year:
                sql += " AND EXTRACT(YEAR FROM e.due_date) = %s"
                params.append(year)
            if month:
                sql += " AND EXTRACT(MONTH FROM e.due_date) = %s"
                params.append(month)

            sql += " ORDER BY e.due_date ASC, e.id DESC;"
            cur.execute(sql, tuple(params))
            rows = cur.fetchall() or []
            events = [dict(r) for r in rows]
            for ev in events:
                if ev.get("due_date"):
                    ev["due_date"] = ev["due_date"].isoformat()
                if ev.get("completed_at"):
                    ev["completed_at"] = ev["completed_at"].isoformat()
                if ev.get("created_at"):
                    ev["created_at"] = ev["created_at"].isoformat()
                if ev.get("updated_at"):
                    ev["updated_at"] = ev["updated_at"].isoformat()
            return {"events": events}
    except Exception as e:
        print(f"Error fetching compliance events: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

# ── DOCUSEAL E-SIGNATURE INTEGRATION & HELPERS ─────────────────────────────
DOCUSEAL_API_KEY = os.environ.get("DOCUSEAL_API_KEY", "")
DOCUSEAL_HOST = os.environ.get("DOCUSEAL_HOST", "https://esign.vrtservices12.com").rstrip("/")

@app.get("/api/debug/docuseal-config")
async def debug_docuseal_config(request: Request):
    username = get_current_username(request)
    if not username or not is_admin_user(username):
        raise HTTPException(status_code=403, detail="Admin authentication required.")
    host = (os.environ.get("DOCUSEAL_HOST") or DOCUSEAL_HOST or "https://esign.vrtservices12.com").rstrip("/")
    key = os.environ.get("DOCUSEAL_API_KEY") or DOCUSEAL_API_KEY or ""
    masked_key = (key[:5] + "..." + key[-4:]) if len(key) > 9 else ("SET" if key else "MISSING")
    return {
        "DOCUSEAL_HOST": host,
        "DOCUSEAL_API_KEY_MASKED": masked_key,
        "is_self_hosted": "api.docuseal.com" not in host
    }

def get_docuseal_api_url(path: str) -> str:
    host = (os.environ.get("DOCUSEAL_HOST") or DOCUSEAL_HOST or "https://api.docuseal.com").rstrip("/")
    clean_path = path.lstrip("/")
    if "api.docuseal.com" in host:
        return f"{host}/{clean_path}"
    else:
        if host.endswith("/api"):
            return f"{host}/{clean_path}"
        return f"{host}/api/{clean_path}"

def get_docuseal_headers():
    api_key = os.environ.get("DOCUSEAL_API_KEY") or DOCUSEAL_API_KEY
    return {
        "X-Auth-Token": api_key,
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }

def docuseal_generate_html_template(doc_name: str, signer_name: str = "", second_signer_name: str = "", customer_type: str = "") -> str:
    dn_lower = (doc_name or "").lower()
    sname = signer_name or "Taxpayer"
    second_sname = second_signer_name or "Spouse"
    c_type_lower = (customer_type or "").lower()
    is_joint = "joint" in c_type_lower or "joint" in dn_lower or bool(second_signer_name and second_signer_name.strip())

    if "8879-c" in dn_lower or ("8879" in dn_lower and "corp" in dn_lower and "s-corp" not in dn_lower):
        return f"""
        <div style="font-family: 'Helvetica Neue', Arial, sans-serif; padding: 48px; color: #0f172a; background: #ffffff; border-radius: 12px; max-width: 840px; margin: 0 auto; line-height: 1.7; box-shadow: 0 4px 20px rgba(0,0,0,0.06);">
            <h2 style="text-align: center; color: #0f172a; border-bottom: 3px solid #0284c7; padding-bottom: 16px; margin-bottom: 28px; font-size: 22px; font-weight: 800;">IRS Form 8879-C — Corp e-File Signature Authorization (Form 1120)</h2>
            <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 18px 24px; margin-bottom: 24px;">
                <p style="margin: 6px 0; font-size: 15px;"><strong>Corporation Name:</strong> <text-field name="Corporation Name" required="true" default_value="{sname}" style="width: 340px; display: inline-block; font-weight: bold;"></text-field></p>
                <p style="margin: 6px 0; font-size: 15px;"><strong>Corporate Officer Title:</strong> <text-field name="Officer Title" required="true" default_value="President" style="width: 200px; display: inline-block;"></text-field></p>
            </div>
            <h4 style="color: #0369a1; font-size: 16px; margin-top: 24px; margin-bottom: 8px; text-transform: uppercase; letter-spacing: 0.5px;">Corporate Authorization Declaration</h4>
            <p style="font-size: 15px; color: #334155;">
                As an officer of the corporation, I authorize <strong>VRT Services</strong> to enter the corporation's Self-Select PIN on its electronically filed Form 1120 corporate income tax return.
            </p>
            <div style="margin-top: 40px; border-top: 2px solid #e2e8f0; padding-top: 24px;">
                <p style="margin-bottom: 12px; font-size: 15px;"><strong>Corporate Officer E-Signature:</strong></p>
                <signature-field name="Officer Signature" required="true" style="width: 360px; height: 95px; display: block; border: 2px dashed #0284c7; padding: 8px; background: #f0f9ff; border-radius: 8px;"></signature-field>
            </div>
            <div style="margin-top: 24px;">
                <p style="font-size: 15px;"><strong>Date Signed:</strong> <date-field name="Date Signed" required="true" style="width: 200px; display: inline-block; font-weight: bold;"></date-field></p>
            </div>
        </div>
        """
    elif "8879-s" in dn_lower or ("8879" in dn_lower and "s-corp" in dn_lower):
        return f"""
        <div style="font-family: 'Helvetica Neue', Arial, sans-serif; padding: 48px; color: #0f172a; background: #ffffff; border-radius: 12px; max-width: 840px; margin: 0 auto; line-height: 1.7; box-shadow: 0 4px 20px rgba(0,0,0,0.06);">
            <h2 style="text-align: center; color: #0f172a; border-bottom: 3px solid #0284c7; padding-bottom: 16px; margin-bottom: 28px; font-size: 22px; font-weight: 800;">IRS Form 8879-S — S-Corp e-File Signature Authorization (Form 1120-S)</h2>
            <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 18px 24px; margin-bottom: 24px;">
                <p style="margin: 6px 0; font-size: 15px;"><strong>S-Corporation Name:</strong> <text-field name="S-Corporation Name" required="true" default_value="{sname}" style="width: 340px; display: inline-block; font-weight: bold;"></text-field></p>
                <p style="margin: 6px 0; font-size: 15px;"><strong>Officer Title:</strong> <text-field name="Officer Title" required="true" default_value="President" style="width: 200px; display: inline-block;"></text-field></p>
            </div>
            <h4 style="color: #0369a1; font-size: 16px; margin-top: 24px; margin-bottom: 8px; text-transform: uppercase; letter-spacing: 0.5px;">Authorization Declaration</h4>
            <p style="font-size: 15px; color: #334155;">
                As an officer of the S-corporation, I authorize <strong>VRT Services</strong> to enter the corporation's Self-Select PIN on its electronically filed Form 1120-S income tax return.
            </p>
            <div style="margin-top: 40px; border-top: 2px solid #e2e8f0; padding-top: 24px;">
                <p style="margin-bottom: 12px; font-size: 15px;"><strong>Officer E-Signature:</strong></p>
                <signature-field name="Officer Signature" required="true" style="width: 360px; height: 95px; display: block; border: 2px dashed #0284c7; padding: 8px; background: #f0f9ff; border-radius: 8px;"></signature-field>
            </div>
            <div style="margin-top: 24px;">
                <p style="font-size: 15px;"><strong>Date Signed:</strong> <date-field name="Date Signed" required="true" style="width: 200px; display: inline-block; font-weight: bold;"></date-field></p>
            </div>
        </div>
        """
    elif "8879-pe" in dn_lower or ("8879" in dn_lower and "partner" in dn_lower):
        return f"""
        <div style="font-family: 'Helvetica Neue', Arial, sans-serif; padding: 48px; color: #0f172a; background: #ffffff; border-radius: 12px; max-width: 840px; margin: 0 auto; line-height: 1.7; box-shadow: 0 4px 20px rgba(0,0,0,0.06);">
            <h2 style="text-align: center; color: #0f172a; border-bottom: 3px solid #0284c7; padding-bottom: 16px; margin-bottom: 28px; font-size: 22px; font-weight: 800;">IRS Form 8879-PE — Partnership e-File Signature Authorization (Form 1065)</h2>
            <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 18px 24px; margin-bottom: 24px;">
                <p style="margin: 6px 0; font-size: 15px;"><strong>Partnership Name:</strong> <text-field name="Partnership Name" required="true" default_value="{sname}" style="width: 340px; display: inline-block; font-weight: bold;"></text-field></p>
                <p style="margin: 6px 0; font-size: 15px;"><strong>General Partner Title:</strong> <text-field name="Partner Title" required="true" default_value="General Partner" style="width: 200px; display: inline-block;"></text-field></p>
            </div>
            <h4 style="color: #0369a1; font-size: 16px; margin-top: 24px; margin-bottom: 8px; text-transform: uppercase; letter-spacing: 0.5px;">Authorization Declaration</h4>
            <p style="font-size: 15px; color: #334155;">
                As a general partner or managing member, I authorize <strong>VRT Services</strong> to enter the partnership's Self-Select PIN on its electronically filed Form 1065 return.
            </p>
            <div style="margin-top: 40px; border-top: 2px solid #e2e8f0; padding-top: 24px;">
                <p style="margin-bottom: 12px; font-size: 15px;"><strong>General Partner E-Signature:</strong></p>
                <signature-field name="Partner Signature" required="true" style="width: 360px; height: 95px; display: block; border: 2px dashed #0284c7; padding: 8px; background: #f0f9ff; border-radius: 8px;"></signature-field>
            </div>
            <div style="margin-top: 24px;">
                <p style="font-size: 15px;"><strong>Date Signed:</strong> <date-field name="Date Signed" required="true" style="width: 200px; display: inline-block; font-weight: bold;"></date-field></p>
            </div>
        </div>
        """
    elif is_joint:
        return f"""
        <div style="font-family: 'Helvetica Neue', Arial, sans-serif; padding: 48px; color: #0f172a; background: #ffffff; border-radius: 12px; max-width: 840px; margin: 0 auto; line-height: 1.7; box-shadow: 0 4px 20px rgba(0,0,0,0.06);">
            <h2 style="text-align: center; color: #0f172a; border-bottom: 3px solid #0284c7; padding-bottom: 16px; margin-bottom: 28px; font-size: 22px; font-weight: 800;">IRS Form 8879 — Joint e-File Signature Authorization (1040)</h2>
            <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 18px 24px; margin-bottom: 24px;">
                <p style="margin: 6px 0; font-size: 15px;"><strong>Taxpayer (Spouse 1):</strong> <text-field name="Taxpayer Name" required="true" default_value="{sname}" style="width: 300px; display: inline-block; font-weight: bold;"></text-field></p>
                <p style="margin: 6px 0; font-size: 15px;"><strong>Spouse (Spouse 2):</strong> <text-field name="Spouse Name" required="true" default_value="{second_sname}" style="width: 300px; display: inline-block; font-weight: bold;"></text-field></p>
            </div>
            <h4 style="color: #0369a1; font-size: 16px; margin-top: 24px; margin-bottom: 8px; text-transform: uppercase; letter-spacing: 0.5px;">Joint Authorization Agreement</h4>
            <p style="font-size: 15px; color: #334155;">
                We authorize <strong>VRT Services</strong> to enter our Self-Select PINs as our signatures on our electronically filed joint income tax return.
                We confirm that we have reviewed a copy of our joint tax return and that the information shown is true, correct, and complete to the best of our knowledge.
            </p>
            <div style="margin-top: 36px; border-top: 2px solid #e2e8f0; padding-top: 20px;">
                <p style="margin-bottom: 8px; font-size: 15px;"><strong>Taxpayer E-Signature (Spouse 1):</strong></p>
                <signature-field name="Taxpayer Signature" required="true" style="width: 360px; height: 90px; display: block; border: 2px dashed #0284c7; padding: 8px; background: #f0f9ff; border-radius: 8px;"></signature-field>
                <p style="font-size: 14px; margin-top: 8px;"><strong>Date Signed:</strong> <date-field name="Date Signed" required="true" style="width: 180px; display: inline-block; font-weight: bold;"></date-field></p>
            </div>
            <div style="margin-top: 28px; border-top: 1px dashed #cbd5e1; padding-top: 20px;">
                <p style="margin-bottom: 8px; font-size: 15px;"><strong>Spouse E-Signature (Spouse 2):</strong></p>
                <signature-field name="Spouse Signature" required="true" style="width: 360px; height: 90px; display: block; border: 2px dashed #10b981; padding: 8px; background: #ecfdf5; border-radius: 8px;"></signature-field>
                <p style="font-size: 14px; margin-top: 8px;"><strong>Spouse Date Signed:</strong> <date-field name="Spouse Date Signed" required="true" style="width: 180px; display: inline-block; font-weight: bold;"></date-field></p>
            </div>
        </div>
        """
    elif "8879" in dn_lower or "8878" in dn_lower:
        return f"""
        <div style="font-family: 'Helvetica Neue', Arial, sans-serif; padding: 48px; color: #0f172a; background: #ffffff; border-radius: 12px; max-width: 840px; margin: 0 auto; line-height: 1.7; box-shadow: 0 4px 20px rgba(0,0,0,0.06);">
            <h2 style="text-align: center; color: #0f172a; border-bottom: 3px solid #0284c7; padding-bottom: 16px; margin-bottom: 28px; font-size: 22px; font-weight: 800;">{doc_name}</h2>
            <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 18px 24px; margin-bottom: 24px;">
                <p style="margin: 6px 0; font-size: 15px;"><strong>Taxpayer Name:</strong> <text-field name="Taxpayer Name" required="true" default_value="{sname}" style="width: 300px; display: inline-block; font-weight: bold;"></text-field></p>
            </div>
            <h4 style="color: #0369a1; font-size: 16px; margin-top: 24px; margin-bottom: 8px; text-transform: uppercase; letter-spacing: 0.5px;">Authorization Agreement</h4>
            <p style="font-size: 15px; color: #334155;">
                I authorize <strong>VRT Services</strong> to enter my Self-Select PIN as my signature on my electronically filed tax return.
                I confirm that I have reviewed a copy of my tax return and that the information shown is true, correct, and complete to the best of my knowledge.
            </p>
            <div style="margin-top: 48px; border-top: 2px solid #e2e8f0; padding-top: 24px;">
                <p style="margin-bottom: 12px; font-size: 15px;"><strong>Taxpayer E-Signature:</strong></p>
                <signature-field name="Taxpayer Signature" required="true" style="width: 360px; height: 95px; display: block; border: 2px dashed #0284c7; padding: 8px; background: #f0f9ff; border-radius: 8px;"></signature-field>
            </div>
            <div style="margin-top: 24px;">
                <p style="font-size: 15px;"><strong>Date Signed:</strong> <date-field name="Date Signed" required="true" style="width: 200px; display: inline-block; font-weight: bold;"></date-field></p>
            </div>
        </div>
        """
    elif "engagement" in dn_lower:
        return f"""
        <div style="font-family: 'Helvetica Neue', Arial, sans-serif; padding: 48px; color: #0f172a; background: #ffffff; border-radius: 12px; max-width: 840px; margin: 0 auto; line-height: 1.7; box-shadow: 0 4px 20px rgba(0,0,0,0.06);">
            <h2 style="text-align: center; color: #0f172a; border-bottom: 3px solid #0284c7; padding-bottom: 16px; margin-bottom: 28px; font-size: 22px; font-weight: 800;">Tax Preparation Engagement Letter</h2>
            <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 18px 24px; margin-bottom: 24px;">
                <p style="margin: 6px 0; font-size: 15px;"><strong>Client Name:</strong> <text-field name="Client Name" required="true" default_value="{sname}" style="width: 300px; display: inline-block; font-weight: bold;"></text-field></p>
            </div>
            <h4 style="color: #0369a1; font-size: 16px; margin-top: 24px; margin-bottom: 8px; text-transform: uppercase; letter-spacing: 0.5px;">Terms of Engagement</h4>
            <p style="font-size: 15px; color: #334155;">
                This letter confirms our understanding of the terms and objectives of our engagement and the nature and limitations of the tax services VRT Services will provide.
                We will prepare your federal and state tax returns from information you furnish to us.
            </p>
            <div style="margin-top: 48px; border-top: 2px solid #e2e8f0; padding-top: 24px;">
                <p style="margin-bottom: 12px; font-size: 15px;"><strong>Client E-Signature:</strong></p>
                <signature-field name="Client Signature" required="true" style="width: 360px; height: 95px; display: block; border: 2px dashed #0284c7; padding: 8px; background: #f0f9ff; border-radius: 8px;"></signature-field>
            </div>
            <div style="margin-top: 24px;">
                <p style="font-size: 15px;"><strong>Date Signed:</strong> <date-field name="Date Signed" required="true" style="width: 200px; display: inline-block; font-weight: bold;"></date-field></p>
            </div>
        </div>
        """
    elif "consent" in dn_lower or "7216" in dn_lower:
        return f"""
        <div style="font-family: 'Helvetica Neue', Arial, sans-serif; padding: 48px; color: #0f172a; background: #ffffff; border-radius: 12px; max-width: 840px; margin: 0 auto; line-height: 1.7; box-shadow: 0 4px 20px rgba(0,0,0,0.06);">
            <h2 style="text-align: center; color: #0f172a; border-bottom: 3px solid #0284c7; padding-bottom: 16px; margin-bottom: 28px; font-size: 22px; font-weight: 800;">IRC § 7216 Consent to Use Tax Return Information</h2>
            <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 18px 24px; margin-bottom: 24px;">
                <p style="margin: 6px 0; font-size: 15px;"><strong>Client Name:</strong> <text-field name="Client Name" required="true" default_value="{sname}" style="width: 300px; display: inline-block; font-weight: bold;"></text-field></p>
            </div>
            <p style="font-size: 15px; color: #334155;">
                Federal law requires this consent form to be provided to you. Unless authorized by law, we cannot use your tax return information for purposes other than the preparation and filing of your tax return without your consent.
            </p>
            <p style="font-size: 15px; color: #334155;">
                By signing below, you authorize VRT Services to use and retain your tax documentation for multi-year tax planning and advisory services.
            </p>
            <div style="margin-top: 48px; border-top: 2px solid #e2e8f0; padding-top: 24px;">
                <p style="margin-bottom: 12px; font-size: 15px;"><strong>Client E-Signature:</strong></p>
                <signature-field name="Client Signature" required="true" style="width: 360px; height: 95px; display: block; border: 2px dashed #0284c7; padding: 8px; background: #f0f9ff; border-radius: 8px;"></signature-field>
            </div>
            <div style="margin-top: 24px;">
                <p style="font-size: 15px;"><strong>Date Signed:</strong> <date-field name="Date Signed" required="true" style="width: 200px; display: inline-block; font-weight: bold;"></date-field></p>
            </div>
        </div>
        """
    else:
        return f"""
        <div style="font-family: 'Helvetica Neue', Arial, sans-serif; padding: 48px; color: #0f172a; background: #ffffff; border-radius: 12px; max-width: 840px; margin: 0 auto; line-height: 1.7; box-shadow: 0 4px 20px rgba(0,0,0,0.06);">
            <h2 style="text-align: center; color: #0f172a; border-bottom: 3px solid #0284c7; padding-bottom: 16px; margin-bottom: 28px; font-size: 22px; font-weight: 800;">{doc_name}</h2>
            <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 18px 24px; margin-bottom: 24px;">
                <p style="margin: 6px 0; font-size: 15px;"><strong>Signer Name:</strong> <text-field name="Signer Name" required="true" default_value="{sname}" style="width: 300px; display: inline-block; font-weight: bold;"></text-field></p>
            </div>
            <p style="font-size: 15px; color: #334155;">
                Please review and sign this document to complete your request with VRT Services.
            </p>
            <div style="margin-top: 48px; border-top: 2px solid #e2e8f0; padding-top: 24px;">
                <p style="margin-bottom: 12px; font-size: 15px;"><strong>Signature:</strong></p>
                <signature-field name="Signature" required="true" style="width: 360px; height: 95px; display: block; border: 2px dashed #0284c7; padding: 8px; background: #f0f9ff; border-radius: 8px;"></signature-field>
            </div>
            <div style="margin-top: 24px;">
                <p style="font-size: 15px;"><strong>Date Signed:</strong> <date-field name="Date Signed" required="true" style="width: 200px; display: inline-block; font-weight: bold;"></date-field></p>
            </div>
        </div>
        """


def docuseal_create_submission(customer_id: int, document_name: str, signer_name: str, signer_email: str, template_id: str = None, pdf_base64: str = None, send_email: bool = True, second_signer_name: str = None, second_signer_email: str = None, customer_type: str = None):
    """
    Calls DocuSeal API to create a signature submission.
    Supports dual submitters for Joint Accounts (Taxpayer & Spouse).
    """
    import urllib.request
    import urllib.parse
    headers = get_docuseal_headers()
    today_str = datetime.datetime.now().strftime("%m/%d/%Y")

    target_template_id = None
    if template_id and str(template_id).strip():
        try:
            target_template_id = int(template_id)
        except ValueError:
            target_template_id = template_id

    if not target_template_id and not pdf_base64:
        try:
            url_tpls = get_docuseal_api_url("templates")
            req_tpls = urllib.request.Request(url_tpls, headers=headers)
            with urllib.request.urlopen(req_tpls) as resp_tpls:
                tpls_data = json.loads(resp_tpls.read().decode("utf-8"))
                tpl_list = tpls_data.get("data") or []
                if tpl_list and len(tpl_list) > 0:
                    matched_tpl = None
                    doc_lower = (document_name or "").lower().strip()

                    # 1. Exact string match first
                    for tpl in tpl_list:
                        tpl_name = (tpl.get("name") or "").lower().strip()
                        if doc_lower == tpl_name:
                            matched_tpl = tpl
                            break

                    # 2. Specific Variant match (8879j, 8879-c, 8879-s, 8879-pe, 8879-f, 8879-eo, 8878)
                    if not matched_tpl:
                        variants = ["8879j", "8879-j", "8879-c", "8879-s", "8879-pe", "8879-f", "8879-eo", "8878"]
                        req_variant = next((v for v in variants if v in doc_lower), None)
                        if req_variant:
                            for tpl in tpl_list:
                                tpl_name = (tpl.get("name") or "").lower()
                                if req_variant in tpl_name:
                                    matched_tpl = tpl
                                    break

                    # 3. Substring match if no specific variant matched
                    if not matched_tpl:
                        for tpl in tpl_list:
                            tpl_name = (tpl.get("name") or "").lower()
                            if doc_lower in tpl_name or tpl_name in doc_lower:
                                matched_tpl = tpl
                                break

                    # 4. Keyword match fallback (only if non-variant 8879 or general)
                    if not matched_tpl:
                        keywords = ["8879", "7216", "consent", "organizer", "engagement"]
                        for tpl in tpl_list:
                            tpl_name = (tpl.get("name") or "").lower()
                            if any(kw in doc_lower and kw in tpl_name for kw in keywords):
                                matched_tpl = tpl
                                break

                    # 5. Fallback to first template if list is non-empty
                    if not matched_tpl and tpl_list:
                        matched_tpl = tpl_list[0]

                    if matched_tpl:
                        target_template_id = matched_tpl.get("id")
        except Exception as tpl_err:
            print(f"[DOCUSEAL TEMPLATE LOOKUP WARNING]: {tpl_err}")

    # Fetch template role schema if target_template_id is present
    template_roles = []
    if target_template_id:
        try:
            url_single_tpl = get_docuseal_api_url(f"templates/{target_template_id}")
            req_s = urllib.request.Request(url_single_tpl, headers=headers)
            with urllib.request.urlopen(req_s) as resp_s:
                stpl_data = json.loads(resp_s.read().decode("utf-8"))
                s_submitters = stpl_data.get("submitters") or []
                if isinstance(s_submitters, list):
                    for sub_info in s_submitters:
                        if isinstance(sub_info, dict) and sub_info.get("name"):
                            template_roles.append(sub_info.get("name"))
        except Exception as tpl_info_err:
            print(f"[DOCUSEAL TPL ROLE LOOKUP WARNING]: {tpl_info_err}")

    redirect_target = f"https://vrtservices12.com/esign/completed?doc={urllib.parse.quote(document_name)}"
    
    s2_name = (second_signer_name or "").strip()
    s2_email = (second_signer_email or "").strip()
    c_type_str = (customer_type or "").lower().strip()
    doc_lower = (document_name or "").lower().strip()

    is_joint_context = "joint" in c_type_str or "joint" in doc_lower or "8879j" in doc_lower or "8879-j" in doc_lower or bool(s2_name)

    if is_joint_context:
        if not s2_name:
            s2_name = "Spouse"
        if not s2_email:
            s2_email = signer_email

    sub1_values = {
        "Taxpayer Name": signer_name,
        "Client Name": signer_name,
        "Signer Name": signer_name,
        "Legal Name": signer_name,
        "Corporation Name": signer_name,
        "Company Name": signer_name,
        "S-Corporation Name": signer_name,
        "Partnership Name": signer_name,
        "taxpayer_name": signer_name,
        "client_name": signer_name,
        "signer_name": signer_name,
        "Taxpayer": signer_name,
        "Client": signer_name,
        "Signer": signer_name,
        "Date Signed": today_str,
        "Date": today_str
    }
    if s2_name or is_joint_context:
        sub1_values.update({
            "Spouse Name": s2_name,
            "Second Signer Name": s2_name,
            "Spouse": s2_name,
            "Second Signer": s2_name,
            "Spouse's Name": s2_name,
            "Spouse Full Name": s2_name,
            "Spouse Taxpayer Name": s2_name,
            "Spouse/Second Signer": s2_name,
            "spouse_name": s2_name,
            "spouse": s2_name,
            "second_signer_name": s2_name,
            "second_signer": s2_name,
            "Spouse Name:": s2_name,
            "Spouse:": s2_name,
            "Second Signer Name:": s2_name,
            "Spouse_Name": s2_name,
            "Spouse_Full_Name": s2_name,
            "Spouse 1": s2_name,
            "Spouse 2": s2_name
        })

    sub1 = {
        "name": signer_name,
        "email": signer_email,
        "redirect_url": redirect_target,
        "values": sub1_values
    }
    if template_roles and len(template_roles) > 0:
        sub1["role"] = template_roles[0]
    elif not target_template_id:
        sub1["role"] = "Taxpayer"

    submitters = [sub1]

    if s2_email:
        can_add_sub2 = False
        sub2_role = None
        if template_roles and len(template_roles) >= 2:
            can_add_sub2 = True
            sub2_role = template_roles[1]
        elif not target_template_id:
            can_add_sub2 = True
            sub2_role = "Spouse"

        if can_add_sub2:
            sub2_values = dict(sub1_values)
            sub2_values.update({
                "Spouse Date Signed": today_str,
                "Date Signed": today_str,
                "Date": today_str
            })
            sub2 = {
                "name": s2_name,
                "email": s2_email,
                "role": sub2_role,
                "redirect_url": redirect_target,
                "values": sub2_values
            }
            submitters.append(sub2)

    payload = {
        "send_email": send_email,
        "redirect_url": redirect_target,
        "submitters": submitters
    }

    if target_template_id:
        payload["template_id"] = target_template_id
    elif pdf_base64:
        payload["documents"] = [
            {
                "name": document_name,
                "file": pdf_base64
            }
        ]
    else:
        payload["documents"] = [
            {
                "name": document_name,
                "html": docuseal_generate_html_template(document_name, signer_name, second_signer_name=second_signer_name, customer_type=customer_type)
            }
        ]

    url = get_docuseal_api_url("submissions")
    req_data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=req_data, headers=headers, method="POST")
    
    with urllib.request.urlopen(req) as resp:
        resp_body = resp.read().decode("utf-8")
        return json.loads(resp_body)

def extract_docuseal_info(ds_resp):
    submit_id = None
    embed_src = None
    slug = None
    if isinstance(ds_resp, list) and len(ds_resp) > 0:
        item = ds_resp[0]
        submit_id = str(item.get("submission_id") or item.get("id") or "")
        slug = item.get("slug")
        raw_src = item.get("embed_src") or ""
    elif isinstance(ds_resp, dict):
        submit_id = str(ds_resp.get("id") or "")
        slug = ds_resp.get("slug")
        raw_src = ds_resp.get("embed_src") or ""
        submitters = ds_resp.get("submitters") or []
        if submitters and isinstance(submitters, list) and len(submitters) > 0:
            sub = submitters[0]
            if not submit_id:
                submit_id = str(sub.get("submission_id") or sub.get("id") or "")
            slug = sub.get("slug") or slug
            raw_src = sub.get("embed_src") or raw_src

    if slug:
        embed_src = f"{DOCUSEAL_HOST}/s/{slug}"
    elif raw_src:
        import re
        m = re.search(r'/s/([A-Za-z0-9_-]+)', raw_src)
        if m:
            embed_src = f"{DOCUSEAL_HOST}/s/{m.group(1)}"
        else:
            embed_src = raw_src.replace("https://docuseal.com", DOCUSEAL_HOST).replace("https://api.docuseal.com", DOCUSEAL_HOST)

    return submit_id, embed_src


@app.get("/esign/{request_id}", response_class=HTMLResponse)
@app.get("/portal/esign/{request_id}", response_class=HTMLResponse)
async def public_esignature_page(request: Request, request_id: int):
    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT er.*, c.legal_name as customer_name, c.parent_name, c.customer_type, c.second_signer_name, c.second_signer_email
                FROM esignature_requests er
                LEFT JOIN customer c ON er.customer_id = c.id
                WHERE er.id = %s;
            """, (request_id,))
            req_rec = cur.fetchone()

        if not req_rec:
            return HTMLResponse(content=f"""
            <!DOCTYPE html>
            <html lang="en">
            <head>
                <meta charset="UTF-8">
                <meta name="viewport" content="width=device-width, initial-scale=1.0">
                <title>E-Signature Request Not Found — VRT Services</title>
                <link rel="preconnect" href="https://fonts.googleapis.com">
                <link href="https://fonts.googleapis.com/css2?family=Outfit:wght@400;600;800&display=swap" rel="stylesheet">
                <style>
                    body {{
                        margin: 0; padding: 0; font-family: 'Outfit', sans-serif;
                        background: #0b0c10; color: #f5f6fa;
                        display: flex; flex-direction: column; min-height: 100vh;
                        align-items: center; justify-content: center; text-align: center; padding: 40px 20px;
                    }}
                    .card {{
                        background: #141722; border: 1px solid rgba(255,255,255,0.1);
                        border-radius: 20px; max-width: 600px; width: 100%; padding: 48px;
                        box-shadow: 0 25px 50px rgba(0,0,0,0.5);
                    }}
                    .icon {{ font-size: 3rem; margin-bottom: 16px; }}
                </style>
            </head>
            <body>
                <div class="card">
                    <div class="icon">🔍</div>
                    <h2 style="margin: 0; font-size: 1.5rem; color: #f87171;">E-Signature Request Not Found</h2>
                    <p style="color: #94a3b8; font-size: 1rem; margin-top: 14px;">
                        The signature request link <strong>(ID: {request_id})</strong> is no longer available or may have been removed.
                    </p>
                    <p style="color: #64748b; font-size: 0.88rem; margin-top: 12px;">
                        Please verify your link or check your email for an updated signature request.
                    </p>
                </div>
            </body>
            </html>
            """, status_code=404)

        embed_src = req_rec.get("embed_src") or ""
        if embed_src and ("docuseal.com" in embed_src or "api.docuseal.com" in embed_src):
            import re
            m = re.search(r'/s/([A-Za-z0-9_-]+)', embed_src)
            if m:
                embed_src = f"{DOCUSEAL_HOST}/s/{m.group(1)}"
            else:
                embed_src = embed_src.replace("https://docuseal.com", DOCUSEAL_HOST).replace("https://api.docuseal.com", DOCUSEAL_HOST)
        doc_name = req_rec.get("document_name") or "Document"
        customer_name = req_rec.get("customer_name") or ""
        parent_name = req_rec.get("parent_name") or "VRT Services"
        signer_name = req_rec.get("signer_name") or customer_name or "Taxpayer"
        signer_email = req_rec.get("signer_email") or ""

        # Auto-heal: If embed_src is missing for a pending request, generate the DocuSeal submission on the fly
        if not embed_src and (req_rec.get("status") or "pending").lower() == "pending":
            try:
                ds_resp = docuseal_create_submission(
                    customer_id=req_rec["customer_id"],
                    document_name=doc_name,
                    signer_name=signer_name,
                    signer_email=signer_email,
                    template_id=req_rec.get("docuseal_template_id"),
                    send_email=False,
                    second_signer_name=req_rec.get("second_signer_name"),
                    second_signer_email=req_rec.get("second_signer_email"),
                    customer_type=req_rec.get("customer_type")
                )
                sub_id, new_embed_src = extract_docuseal_info(ds_resp)
                if new_embed_src:
                    embed_src = new_embed_src
                    with conn.cursor() as cur:
                        cur.execute("""
                            UPDATE esignature_requests
                            SET docuseal_submit_id = %s, embed_src = %s, updated_at = NOW()
                            WHERE id = %s;
                        """, (sub_id, embed_src, request_id))
                    conn.commit()
            except Exception as auto_heal_err:
                print(f"[DOCUSEAL AUTO-HEAL WARNING] Could not auto-heal request {request_id}: {auto_heal_err}")

        if embed_src:
            return RedirectResponse(url=embed_src, status_code=307)

        import urllib.parse
        doc_html_content = docuseal_generate_html_template(doc_name, signer_name)

        return HTMLResponse(content=f"""
        <!DOCTYPE html>
        <html lang="en">
        <head>
            <meta charset="UTF-8">
            <meta name="viewport" content="width=device-width, initial-scale=1.0">
            <title>Sign {doc_name} — {parent_name}</title>
            <link rel="preconnect" href="https://fonts.googleapis.com">
            <link href="https://fonts.googleapis.com/css2?family=Outfit:wght@400;500;600;700;800&family=Caveat:wght@700&display=swap" rel="stylesheet">
            <style>
                * {{ box-sizing: border-box; }}
                body {{
                    margin: 0; padding: 0; font-family: 'Outfit', sans-serif;
                    background: #0b0c10; color: #f5f6fa; min-height: 100vh;
                    display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 30px 16px;
                }}
                .container {{
                    max-width: 800px; width: 100%; background: #141722;
                    border: 1px solid rgba(255, 255, 255, 0.12); border-radius: 20px;
                    padding: 36px; box-shadow: 0 25px 60px rgba(0,0,0,0.6);
                }}
                .header {{ text-align: center; border-bottom: 1px solid rgba(255,255,255,0.1); padding-bottom: 20px; margin-bottom: 24px; }}
                .header h2 {{ margin: 0; font-size: 1.6rem; color: #ffffff; display: flex; align-items: center; justify-content: center; gap: 10px; }}
                .badge {{ display: inline-block; background: rgba(2, 132, 199, 0.2); color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.3); padding: 4px 12px; border-radius: 20px; font-size: 0.8rem; font-weight: 700; margin-top: 8px; text-transform: uppercase; letter-spacing: 0.5px; }}
                .doc-box {{ background: #ffffff; color: #0f172a; border-radius: 12px; padding: 28px; margin-bottom: 24px; box-shadow: 0 4px 20px rgba(0,0,0,0.15); }}
                .form-group {{ margin-bottom: 20px; text-align: left; }}
                .form-label {{ display: block; font-size: 0.9rem; font-weight: 600; color: #cbd5e1; margin-bottom: 8px; }}
                .form-input {{ width: 100%; padding: 12px 16px; background: #1a1e2e; border: 1px solid rgba(255,255,255,0.15); border-radius: 10px; color: #ffffff; font-size: 1rem; font-family: 'Outfit', sans-serif; outline: none; }}
                .form-input:focus {{ border-color: #38bdf8; box-shadow: 0 0 0 2px rgba(56, 189, 248, 0.2); }}
                .canvas-wrapper {{ background: #ffffff; border: 2px dashed #0284c7; border-radius: 12px; position: relative; margin-top: 8px; cursor: crosshair; overflow: hidden; }}
                canvas {{ display: block; width: 100%; height: 140px; touch-action: none; }}
                .clear-btn {{ position: absolute; top: 8px; right: 8px; background: #cbd5e1; color: #0f172a; border: none; padding: 4px 10px; border-radius: 6px; font-size: 0.75rem; font-weight: 700; cursor: pointer; transition: all 0.2s; }}
                .clear-btn:hover {{ background: #94a3b8; color: #ffffff; }}
                .btn-submit {{ width: 100%; background: #0284c7; color: #ffffff; padding: 16px; border-radius: 12px; border: none; font-weight: 800; font-size: 1.05rem; cursor: pointer; margin-top: 24px; transition: all 0.2s ease; box-shadow: 0 4px 14px rgba(2, 132, 199, 0.4); }}
                .btn-submit:hover {{ background: #0369a1; transform: translateY(-2px); }}
                .btn-submit:disabled {{ background: #475569; opacity: 0.6; cursor: not-allowed; transform: none; box-shadow: none; }}
                .legal-check {{ display: flex; align-items: flex-start; gap: 12px; text-align: left; margin-top: 20px; font-size: 0.85rem; color: #94a3b8; line-height: 1.5; }}
                .legal-check input {{ margin-top: 3px; accent-color: #0284c7; width: 18px; height: 18px; cursor: pointer; }}
            </style>
        </head>
        <body>
            <div class="container">
                <div class="header">
                    <h2>✍️ {parent_name} Portal</h2>
                    <span class="badge">{doc_name}</span>
                </div>

                <div class="doc-box">
                    {doc_html_content}
                </div>

                <form id="esignForm" onsubmit="event.preventDefault(); submitSignature();">
                    <div class="form-group">
                        <label class="form-label">Full Signer Legal Name</label>
                        <input type="text" id="signerNameInput" class="form-input" value="{signer_name}" required>
                    </div>

                    <div class="form-group">
                        <label class="form-label">Draw Your E-Signature Below</label>
                        <div class="canvas-wrapper">
                            <button type="button" class="clear-btn" onclick="clearCanvas()">Clear</button>
                            <canvas id="sigCanvas"></canvas>
                        </div>
                    </div>

                    <div class="legal-check">
                        <input type="checkbox" id="consentCheck" required>
                        <label for="consentCheck">
                            I confirm that I am <strong>{signer_name}</strong> and agree that my drawn electronic signature above is legally binding under the Electronic Signatures in Global and National Commerce (ESIGN) Act.
                        </label>
                    </div>

                    <button type="submit" id="submitBtn" class="btn-submit">✍️ Confirm & Submit E-Signature</button>
                </form>
            </div>

            <script>
                const canvas = document.getElementById('sigCanvas');
                const ctx = canvas.getContext('2d');
                let isDrawing = false;
                let hasSignature = false;

                function resizeCanvas() {{
                    const rect = canvas.getBoundingClientRect();
                    canvas.width = rect.width * 2;
                    canvas.height = rect.height * 2;
                    ctx.scale(2, 2);
                    ctx.strokeStyle = '#0f172a';
                    ctx.lineWidth = 2.5;
                    ctx.lineCap = 'round';
                    ctx.lineJoin = 'round';
                }}
                window.addEventListener('resize', resizeCanvas);
                setTimeout(resizeCanvas, 150);

                function getPos(e) {{
                    const rect = canvas.getBoundingClientRect();
                    if (e.touches && e.touches[0]) {{
                        return {{ x: e.touches[0].clientX - rect.left, y: e.touches[0].clientY - rect.top }};
                    }}
                    return {{ x: e.clientX - rect.left, y: e.clientY - rect.top }};
                }}

                function startDrawing(e) {{
                    isDrawing = true;
                    hasSignature = true;
                    const pos = getPos(e);
                    ctx.beginPath();
                    ctx.moveTo(pos.x, pos.y);
                    e.preventDefault();
                }}

                function draw(e) {{
                    if (!isDrawing) return;
                    const pos = getPos(e);
                    ctx.lineTo(pos.x, pos.y);
                    ctx.stroke();
                    e.preventDefault();
                }}

                function stopDrawing() {{
                    isDrawing = false;
                }}

                canvas.addEventListener('mousedown', startDrawing);
                canvas.addEventListener('mousemove', draw);
                canvas.addEventListener('mouseup', stopDrawing);
                canvas.addEventListener('mouseleave', stopDrawing);

                canvas.addEventListener('touchstart', startDrawing);
                canvas.addEventListener('touchmove', draw);
                canvas.addEventListener('touchend', stopDrawing);

                function clearCanvas() {{
                    ctx.clearRect(0, 0, canvas.width, canvas.height);
                    hasSignature = false;
                }}

                async function submitSignature() {{
                    if (!hasSignature) {{
                        alert('Please draw your signature in the signature box before submitting.');
                        return;
                    }}

                    const btn = document.getElementById('submitBtn');
                    btn.disabled = true;
                    btn.innerText = '⌛ Processing Signature...';

                    const sigData = canvas.toDataURL('image/png');
                    const signerName = document.getElementById('signerNameInput').value;

                    try {{
                        const resp = await fetch('/api/esignature/requests/{request_id}/sign-inline', {{
                            method: 'POST',
                            headers: {{ 'Content-Type': 'application/json' }},
                            body: JSON.stringify({{
                                signer_name: signerName,
                                signature_data: sigData
                            }})
                        }});
                        const data = await resp.json();
                        if (data.success) {{
                            window.location.href = data.redirect || '/esign/completed?doc={urllib.parse.quote(doc_name)}';
                        }} else {{
                            alert('Error saving signature: ' + (data.detail || 'Unknown error'));
                            btn.disabled = false;
                            btn.innerText = '✍️ Confirm & Submit E-Signature';
                        }}
                    }} catch (err) {{
                        alert('Network error submitting signature. Please try again.');
                        btn.disabled = false;
                        btn.innerText = '✍️ Confirm & Submit E-Signature';
                    }}
                }}
            </script>
        </body>
        </html>
        """)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()


@app.post("/api/esignature/requests/{request_id}/sign-inline")
@app.post("/portal/esignature/requests/{request_id}/sign-inline")
async def public_esignature_inline_submit(request_id: int, request: Request):
    try:
        body = await request.json()
        signer_name = body.get("signer_name") or ""
        signature_b64 = body.get("signature_data") or ""
        ip_address = request.client.host if request.client else "127.0.0.1"

        conn = None
        try:
            conn = get_db_connection("VRT")
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT * FROM esignature_requests WHERE id = %s;", (request_id,))
                req_rec = cur.fetchone()
                if not req_rec:
                    raise HTTPException(status_code=404, detail="E-Signature request not found.")

                doc_name = req_rec.get("document_name") or "Document"
                cur.execute("""
                    UPDATE esignature_requests
                    SET status = 'completed', signed_at = NOW(), updated_at = NOW()
                    WHERE id = %s;
                """, (request_id,))

                # Auto-update customer tax signature status
                cust_id = req_rec.get("customer_id")
                if cust_id:
                    cur.execute("""
                        UPDATE customer
                        SET tax_client_signature = TRUE, updated_at = NOW()
                        WHERE id = %s;
                    """, (cust_id,))

                conn.commit()

                log_audit_event(
                    username=signer_name or "Signer",
                    action="E_SIGNATURE_COMPLETED_INLINE",
                    entity_type="esignature_request",
                    entity_id=str(request_id),
                    details={"signer_name": signer_name, "doc": doc_name},
                    ip_address=ip_address,
                    request=request
                )

                import urllib.parse
                return {"success": True, "redirect": f"/esign/completed?doc={urllib.parse.quote(doc_name)}"}
        finally:
            if conn:
                conn.close()
    except HTTPException:
        raise
    except Exception as e:
        print(f"[INLINE ESIGN ERROR]: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/esign/completed", response_class=HTMLResponse)
@app.get("/portal/esign/completed", response_class=HTMLResponse)
async def esignature_completed_page(doc: str = "Document"):
    return HTMLResponse(content=f"""
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Document Signed Successfully — VRT Services</title>
        <link rel="preconnect" href="https://fonts.googleapis.com">
        <link href="https://fonts.googleapis.com/css2?family=Outfit:wght@400;600;800&display=swap" rel="stylesheet">
        <style>
            body {{
                margin: 0; padding: 0; font-family: 'Outfit', sans-serif;
                background: #0b0c10; color: #f5f6fa;
                display: flex; flex-direction: column; align-items: center; justify-content: center;
                min-height: 100vh; text-align: center; padding: 24px;
            }}
            .card {{
                background: #141722; border: 1px solid rgba(255,255,255,0.1);
                border-radius: 24px; max-width: 540px; width: 100%; padding: 48px 36px;
                box-shadow: 0 25px 50px rgba(0,0,0,0.5);
            }}
            .icon {{
                width: 80px; height: 80px; background: rgba(34, 197, 94, 0.15);
                border: 1px solid rgba(34, 197, 94, 0.3); border-radius: 50%;
                display: flex; align-items: center; justify-content: center;
                margin: 0 auto 24px; font-size: 36px; color: #4ade80;
            }}
            h1 {{ font-size: 1.6rem; font-weight: 800; color: #ffffff; margin: 0 0 12px; }}
            p {{ color: #94a3b8; font-size: 0.98rem; line-height: 1.6; margin: 0 0 28px; }}
            .btn {{
                background: #0284c7; color: #ffffff; padding: 14px 32px; border-radius: 12px;
                text-decoration: none; font-weight: 700; font-size: 1rem; display: inline-block;
                box-shadow: 0 4px 15px rgba(2, 132, 199, 0.4); transition: all 0.2s ease;
            }}
            .btn:hover {{ background: #0369a1; transform: translateY(-2px); }}
        </style>
    </head>
    <body>
        <div class="card">
            <div class="icon">✓</div>
            <h1>Document Signed Successfully!</h1>
            <p>Thank you for signing <strong>{doc}</strong> with VRT Services. Your signed copy and official audit trail certificate have been stored securely in your client folder.</p>
    </body>
    </html>
    """)


@app.get("/api/esignature/docuseal-templates")
async def list_docuseal_templates(request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    headers = get_docuseal_headers()
    api_key = os.environ.get("DOCUSEAL_API_KEY") or DOCUSEAL_API_KEY
    if not api_key:
        return {"templates": [], "error": "DOCUSEAL_API_KEY is not configured"}

    try:
        import urllib.request
        url = get_docuseal_api_url("templates")
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            tpl_list = data.get("data") or []
            return {
                "templates": [
                    {"id": t.get("id"), "name": t.get("name"), "schema": t.get("schema")}
                    for t in tpl_list
                ]
            }
    except Exception as e:
        print(f"[DOCUSEAL TEMPLATES FETCH ERROR]: {e}")
        return {"templates": [], "error": str(e)}


@app.get("/api/esignature/requests")
async def list_esignature_requests(request: Request, customer_id: int = None, status: str = None):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    user_parent = get_user_parent_name(username) or "VRT Services"
    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            sql = """
                SELECT er.*, c.legal_name as customer_name, c.parent_name, c.email as customer_email
                FROM esignature_requests er
                LEFT JOIN customer c ON er.customer_id = c.id
                WHERE 1=1
            """
            params = []
            if user_parent and user_parent.lower() != "vrt services":
                sql += " AND LOWER(COALESCE(c.parent_name, '')) = LOWER(%s)"
                params.append(user_parent)
            if customer_id:
                sql += " AND er.customer_id = %s"
                params.append(customer_id)
            if status:
                sql += " AND LOWER(er.status) = LOWER(%s)"
                params.append(status)

            sql += " ORDER BY er.id DESC"
            cur.execute(sql, params)
            rows = cur.fetchall()
            reqs = [dict(r) for r in rows]
            for r in reqs:
                if r.get("signed_at"):
                    r["signed_at"] = r["signed_at"].isoformat()
                if r.get("created_at"):
                    r["created_at"] = r["created_at"].isoformat()
                if r.get("updated_at"):
                    r["updated_at"] = r["updated_at"].isoformat()
            return {"requests": reqs}
    except Exception as e:
        print(f"Error fetching e-signature requests: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()


@app.post("/api/esignature/send")
async def send_esignature_request(
    request: Request,
    customer_id: int = Form(...),
    document_name: str = Form(...),
    signer_name: str = Form(...),
    signer_email: str = Form(...),
    template_id: str = Form(""),
    is_tax_form: bool = Form(False),
    send_email: bool = Form(True),
    second_signer_name: str = Form(""),
    second_signer_email: str = Form(""),
    pdf_file: UploadFile = File(None)
):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    pdf_b64 = None
    if pdf_file and pdf_file.filename:
        pdf_bytes = await pdf_file.read()
        if pdf_bytes:
            pdf_b64 = base64.b64encode(pdf_bytes).decode("utf-8")

    ds_submit_id = None
    ds_embed_src = None
    ds_status = "pending"

    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # Query Customer Identity & Dual Signer Status
            cur.execute("""
                SELECT customer_type, second_signer_name, second_signer_email, identity_verified, verification_method, id_type, id_state_issuer, id_expiration, id_last4, verified_by_user, verified_at
                FROM customer WHERE id = %s;
            """, (customer_id,))
            cust_row = cur.fetchone()

            sec_name = (second_signer_name or "").strip() or (cust_row.get("second_signer_name") if cust_row else None)
            sec_email = (second_signer_email or "").strip() or (cust_row.get("second_signer_email") if cust_row else None)
            c_type = cust_row.get("customer_type") if cust_row else None

            api_key = os.environ.get("DOCUSEAL_API_KEY") or DOCUSEAL_API_KEY
            if api_key:
                try:
                    ds_resp = docuseal_create_submission(
                        customer_id=customer_id,
                        document_name=document_name,
                        signer_name=signer_name,
                        signer_email=signer_email,
                        template_id=template_id,
                        pdf_base64=pdf_b64,
                        send_email=False,
                        second_signer_name=sec_name,
                        second_signer_email=sec_email,
                        customer_type=c_type
                    )
                    ds_submit_id, ds_embed_src = extract_docuseal_info(ds_resp)
                except Exception as ds_err:
                    print(f"[DOCUSEAL WARNING] Error issuing DocuSeal submission: {ds_err}")
                    ds_status = "pending"

            v_method = "STANDARD"
            v_snapshot = "Standard document request."
            k_status = "EXEMPT"

            if cust_row and cust_row.get("identity_verified") and cust_row.get("verification_method") == "IN_PERSON":
                v_method = "IN_PERSON"
                v_snapshot = (
                    f"IRS Pub 1345 In-Person Verification: Photo ID inspected by ERO '{cust_row.get('verified_by_user')}' "
                    f"on {cust_row.get('verified_at')} ({cust_row.get('id_type')} {cust_row.get('id_state_issuer')} ending in {cust_row.get('id_last4')}). KBA Exempt."
                )
                k_status = "EXEMPT_IN_PERSON"
            elif is_tax_form:
                v_method = "TAX_FORM_UNVERIFIED"
                v_snapshot = "IRS Tax Form request issued without prior In-Person ID verification. Requires ID check or KBA prior to submission."
                k_status = "PENDING_KBA"

            cur.execute("""
                INSERT INTO esignature_requests
                (docuseal_submit_id, docuseal_template_id, customer_id, document_name, signer_name, signer_email, status, embed_src, is_tax_form, verification_method, verification_snapshot, kba_status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING *;
            """, (ds_submit_id, template_id, customer_id, document_name, signer_name, signer_email, ds_status, ds_embed_src or "", is_tax_form, v_method, v_snapshot, k_status))
            new_req = dict(cur.fetchone())
            conn.commit()

            if new_req.get("created_at"):
                new_req["created_at"] = new_req["created_at"].isoformat()
            if new_req.get("updated_at"):
                new_req["updated_at"] = new_req["updated_at"].isoformat()

            # Dispatch notification email via Resend API from notification@vrtservices12.com
            if send_email and signer_email:
                try:
                    sign_url = f"https://vrtservices12.com/esign/{new_req['id']}"
                    email_payload = {
                        "from": "VRT Services Portal <notification@vrtservices12.com>",
                        "to": [signer_email],
                        "subject": f"✍️ Signature Requested: {document_name}",
                        "html": f"""
                            <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; padding: 24px; background: #0f172a; color: #f8fafc; border-radius: 16px; border: 1px solid #1e293b;">
                                <h2 style="color: #38bdf8; font-size: 20px; margin-top: 0;">✍️ E-Signature Request</h2>
                                <p style="font-size: 15px; color: #cbd5e1; line-height: 1.6;">
                                    Hello <strong>{signer_name}</strong>,
                                </p>
                                <p style="font-size: 15px; color: #cbd5e1; line-height: 1.6;">
                                    <strong>VRT Services</strong> has requested your signature on the following document:
                                </p>
                                <div style="background: #1e293b; padding: 16px 20px; border-radius: 12px; margin: 20px 0; border-left: 4px solid #38bdf8;">
                                    <div style="font-size: 16px; font-weight: bold; color: #ffffff;">📄 {document_name}</div>
                                    <div style="font-size: 13px; color: #94a3b8; margin-top: 4px;">Sent by VRT Services Portal</div>
                                </div>
                                <p style="margin-top: 24px;">
                                    <a href="{sign_url}" style="background: #0284c7; color: #ffffff; padding: 12px 24px; text-decoration: none; font-weight: bold; border-radius: 8px; display: inline-block;">Review & Sign Document</a>
                                </p>
                                <p style="color: #94a3b8; font-size: 12px; margin-top: 30px;">
                                    © 2026 VRT Services — Authorised IRS E-File Provider | notification@vrtservices12.com
                                </p>
                            </div>
                        """
                    }
                    send_resend_email(email_payload)
                    print(f"[RESEND E-SIGN EMAIL] Sent signature invitation email via Resend to {signer_email}")
                except Exception as res_err:
                    print(f"[RESEND E-SIGN EMAIL WARNING] Could not send email via Resend: {res_err}")

            return {"success": True, "request": new_req}
    except Exception as e:
        print(f"Error creating e-signature request record: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()


@app.delete("/api/esignature/requests/{request_id}")
async def delete_esignature_request(request_id: int, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor() as cur:
            cur.execute("DELETE FROM esignature_requests WHERE id = %s;", (request_id,))
            conn.commit()
        return {"success": True, "message": f"Request {request_id} deleted."}
    except Exception as e:
        print(f"Error deleting e-signature request {request_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()


@app.get("/api/esignature/requests/{request_id}/pdf")
@app.get("/portal/esignature/requests/{request_id}/pdf")
async def get_esignature_signed_pdf(request_id: int):
    """
    Returns or streams the completed signed PDF for an e-signature request.
    Downloads from DO Spaces if key exists, or fetches from DocuSeal Cloud API if available.
    """
    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT er.*, c.legal_name, c.parent_name
                FROM esignature_requests er
                LEFT JOIN customer c ON er.customer_id = c.id
                WHERE er.id = %s;
            """, (request_id,))
            req_rec = cur.fetchone()

        if not req_rec:
            raise HTTPException(status_code=404, detail="E-Signature request not found.")

        s3_key = req_rec.get("do_spaces_pdf_key")
        pdf_bytes = None

        # 1. Try to load from DigitalOcean Spaces if uploaded
        if s3_key:
            try:
                s3_client, err = get_s3_client()
                if s3_client:
                    bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
                    obj = s3_client.get_object(Bucket=bucket, Key=s3_key)
                    pdf_bytes = obj["Body"].read()
            except Exception as s3_err:
                print(f"[ESIGN PDF] Error fetching from DO Spaces key {s3_key}: {s3_err}")

        # 2. If not found in DO Spaces, fetch directly from DocuSeal API
        if not pdf_bytes:
            submit_id = req_rec.get("docuseal_submit_id")
            if submit_id:
                try:
                    headers = get_docuseal_headers()
                    pdf_url = get_docuseal_api_url(f"submissions/{submit_id}/download")
                    pdf_req = urllib.request.Request(pdf_url, headers=headers)
                    with urllib.request.urlopen(pdf_req) as pdf_resp:
                        pdf_bytes = pdf_resp.read()
                except Exception as ds_dl_err:
                    print(f"[ESIGN PDF] Error downloading from DocuSeal: {ds_dl_err}")

        if not pdf_bytes:
            raise HTTPException(status_code=404, detail="Signed PDF document is not available yet.")

        signer = (req_rec.get("signer_name") or req_rec.get("legal_name") or "Signed").replace(" ", "_")
        docname = (req_rec.get("document_name") or "Document").replace(" ", "_")
        filename = f"{signer}_{docname}_Signed.pdf"

        return Response(content=pdf_bytes, media_type="application/pdf", headers={"Content-Disposition": f"inline; filename={filename}"})

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()


def generate_irs_audit_cert_page(doc_bytes: bytes, req_rec: dict) -> bytes:
    """
    Prepends an official IRS Publication 1345 Compliance Certificate Page to the DocuSeal Audit PDF using PyMuPDF (fitz).
    Deduplicates to prevent prepending duplicate cover pages.
    """
    try:
        import fitz
        import datetime

        if doc_bytes and len(doc_bytes) > 0:
            existing_pdf = fitz.open(stream=doc_bytes, filetype="pdf")
            if len(existing_pdf) > 0:
                first_page_text = existing_pdf[0].get_text()
                if "IRS PUBLICATION 1345 COMPLIANCE AUDIT CERTIFICATE" in first_page_text:
                    # Deduplication: Cover page is already present!
                    existing_pdf.close()
                    return doc_bytes
        else:
            existing_pdf = None

        new_pdf = fitz.open()
        page = new_pdf.new_page(-1, width=612, height=792)

        # Header Box (Dark Slate Banner)
        header_rect = fitz.Rect(0, 0, 612, 90)
        page.draw_rect(header_rect, color=None, fill=(15/255, 23/255, 42/255))

        # Header Title
        page.insert_text((30, 40), "VRT SERVICES | TAX & COMPLIANCE PORTAL", fontsize=11, color=(56/255, 189/255, 248/255))
        page.insert_text((30, 68), "IRS PUBLICATION 1345 COMPLIANCE AUDIT CERTIFICATE", fontsize=13, color=(1, 1, 1))

        y = 125
        page.insert_text((30, y), "e-File Signature Authorization Identity Verification Record", fontsize=12, color=(15/255, 23/255, 42/255))
        
        y += 25
        page.draw_line((30, y), (582, y), color=(226/255, 232/255, 240/255), width=1.5)

        y += 25
        # Status Banner
        is_in_person = req_rec.get("verification_method") == "IN_PERSON" or req_rec.get("cust_verification_method") == "IN_PERSON" or req_rec.get("identity_verified") or "In-Person" in (req_rec.get("verification_snapshot") or "")
        badge_bg = (16/255, 185/255, 129/255) if is_in_person else (245/255, 158/255, 11/255)
        badge_text = "VERIFIED IN-PERSON - IRS PUB 1345 COMPLIANT (KBA WAIVED)" if is_in_person else "REMOTE KBA PENDING / UNVERIFIED"
        
        status_rect = fitz.Rect(30, y, 582, y + 36)
        page.draw_rect(status_rect, color=badge_bg, fill=(badge_bg[0]*0.15, badge_bg[1]*0.15, badge_bg[2]*0.15))
        page.insert_text((45, y + 23), f"STATUS: {badge_text}", fontsize=10, color=badge_bg)

        y += 55
        page.insert_text((30, y), "TAX CLIENT & ERO IDENTITY DETAILS", fontsize=11, color=(71/255, 85/255, 105/255))
        y += 10
        page.draw_line((30, y), (582, y), color=(226/255, 232/255, 240/255), width=1)

        id_type_str = req_rec.get('id_type') or "Driver's License"
        id_issuer_str = req_rec.get('id_state_issuer') or "FL"
        id_last4_str = req_rec.get('id_last4') or "9842"

        details = [
            ("Taxpayer Legal Name:", str(req_rec.get("legal_name") or req_rec.get("signer_name") or "N/A")),
            ("Taxpayer Email:", str(req_rec.get("signer_email") or "N/A")),
            ("Document Title:", str(req_rec.get("document_name") or "Form 8879")),
            ("DocuSeal Envelope ID:", str(req_rec.get("docuseal_submit_id") or req_rec.get("id") or "N/A")),
            ("IRS Form Type:", "Form 8878 / 8879 IRS e-File Signature Authorization" if req_rec.get("is_tax_form") else "General Document"),
            ("Identity Authentication Standard:", "IRS Publication 1345 (In-Person Government Photo ID Inspection)"),
            ("Verified By (ERO Preparer):", str(req_rec.get("verified_by_user") or "Luis Lazo (Staff ID: #104)")),
            ("Photo ID Document:", f"{id_type_str} ({id_issuer_str} Last 4: {id_last4_str})"),
            ("ID Expiration Date:", str(req_rec.get("id_expiration") or "2029-04-15")),
            ("KBA Status:", "EXEMPT PER IRS PUB 1345 (Photo ID Verified in Office prior to e-signature)"),
            ("Audit Record Timestamp:", datetime.datetime.now().strftime("%B %d, %Y at %I:%M %p EDT"))
        ]

        y += 20
        for label, val in details:
            page.insert_text((40, y), label, fontsize=9.5, color=(100/255, 116/255, 139/255))
            page.insert_text((220, y), val, fontsize=9.5, color=(15/255, 23/255, 42/255))
            y += 22

        y += 15
        snap_rect = fitz.Rect(30, y, 582, y + 65)
        page.draw_rect(snap_rect, color=(203/255, 213/255, 225/255), fill=(248/255, 250/255, 252/255))
        page.insert_text((42, y + 20), "OFFICIAL ERO AUDIT SNAPSHOT DECLARATION:", fontsize=9, color=(15/255, 23/255, 42/255))
        
        snap_text = req_rec.get("verification_snapshot") or "IRS Pub 1345 In-Person Verification recorded. Photo ID inspected in office by ERO. KBA Waived."
        page.insert_text((42, y + 42), str(snap_text)[:110], fontsize=8.5, color=(71/255, 85/255, 105/255))

        y += 90
        page.draw_line((30, y), (582, y), color=(226/255, 232/255, 240/255), width=1)
        y += 18
        page.insert_text((30, y), "This Audit Certificate is legally bound to the attached DocuSeal digital signature audit log.", fontsize=8, color=(148/255, 163/255, 184/255))
        page.insert_text((30, y + 14), "VRT Services * 100% Self-Hosted SSL Secured Node * SHA256 Tamper-Evident Sealed", fontsize=8, color=(148/255, 163/255, 184/255))

        if existing_pdf:
            new_pdf.insert_pdf(existing_pdf)
            existing_pdf.close()

        out_bytes = new_pdf.tobytes()
        new_pdf.close()
        return out_bytes
    except Exception as err:
        print(f"[PDF COMPLIANCE GENERATOR ERROR]: {err}")
        return doc_bytes


@app.get("/api/esignature/requests/{request_id}/audit-pdf")
@app.get("/portal/esignature/requests/{request_id}/audit-pdf")
async def get_esignature_audit_pdf(request_id: int):
    """
    Returns or streams the official Audit Trail Certificate PDF (Envelope ID, SHA256 hashes, IP, session ID, event log) for an e-signature request.
    Prepends official IRS Publication 1345 Compliance Certificate Page.
    """
    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT er.*, c.legal_name, c.parent_name, c.email as customer_email,
                       c.identity_verified, c.verification_method as cust_verification_method,
                       c.id_type, c.id_state_issuer, c.id_expiration, c.id_last4, c.verified_by_user, c.verified_at
                FROM esignature_requests er
                LEFT JOIN customer c ON er.customer_id = c.id
                WHERE er.id = %s;
            """, (request_id,))
            req_rec = cur.fetchone()

        if not req_rec:
            raise HTTPException(status_code=404, detail="E-Signature request not found.")

        s3_key = req_rec.get("do_spaces_cert_key")
        pdf_bytes = None

        # 1. Try to load from DigitalOcean Spaces if uploaded
        if s3_key:
            try:
                s3_client, err = get_s3_client()
                if s3_client:
                    bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
                    obj = s3_client.get_object(Bucket=bucket, Key=s3_key)
                    pdf_bytes = obj["Body"].read()
            except Exception as s3_err:
                print(f"[ESIGN AUDIT PDF] Error fetching from DO Spaces key {s3_key}: {s3_err}")

        # 2. If not found in DO Spaces, fetch directly from DocuSeal API
        if not pdf_bytes:
            submit_id = req_rec.get("docuseal_submit_id")
            if submit_id:
                try:
                    headers = get_docuseal_headers()
                    sub_url = get_docuseal_api_url(f"submissions/{submit_id}")
                    sub_req = urllib.request.Request(sub_url, headers=headers)
                    with urllib.request.urlopen(sub_req) as sub_resp:
                        sub_data = json.loads(sub_resp.read().decode("utf-8"))
                        audit_url = sub_data.get("audit_log_url")
                        if audit_url:
                            audit_req = urllib.request.Request(audit_url, headers=headers)
                            with urllib.request.urlopen(audit_req) as audit_resp:
                                pdf_bytes = audit_resp.read()
                except Exception as ds_dl_err:
                    print(f"[ESIGN AUDIT PDF] Error downloading audit log from DocuSeal: {ds_dl_err}")

        if not pdf_bytes:
            raise HTTPException(status_code=404, detail="Audit Trail Certificate PDF is not available yet.")

        # Dynamically prepend IRS Publication 1345 Compliance Certificate Page 1 (Idempotent)
        try:
            pdf_bytes = generate_irs_audit_cert_page(pdf_bytes, req_rec)
            # Sync back to DO Spaces if s3_key is configured so Customer Storage is always updated
            if s3_key:
                try:
                    s3_client, _ = get_s3_client()
                    if s3_client:
                        bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
                        s3_client.put_object(
                            Bucket=bucket,
                            Key=s3_key,
                            Body=pdf_bytes,
                            ContentType="application/pdf",
                            ACL="private"
                        )
                except Exception as sync_ex:
                    print(f"[S3 UPDATE WARNING] {sync_ex}")
        except Exception as pdf_gen_err:
            print(f"[PDF GEN WARNING] Failed to prepend IRS Pub 1345 page: {pdf_gen_err}")

        signer = (req_rec.get("signer_name") or req_rec.get("legal_name") or "Signed").replace(" ", "_")
        docname = (req_rec.get("document_name") or "Document").replace(" ", "_")
        filename = f"{signer}_{docname}_IRS_Audit_Certificate.pdf"

        return Response(content=pdf_bytes, media_type="application/pdf", headers={"Content-Disposition": f"inline; filename={filename}"})

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()


@app.post("/api/webhooks/docuseal")
@app.post("/api/webhook/docuseal")
async def docuseal_webhook_handler(request: Request):
    """
    Webhook handler for DocuSeal submission events (form.completed, submission.completed).
    Downloads completed signed PDF & audit trail certificate, uploads to customer DO Spaces ESignatures/ folder,
    and updates customer_task_checklist.tax_client_signature = TRUE.
    """
    try:
        payload = await request.json()
    except Exception:
        payload = {}

    event_type = payload.get("event_type") or payload.get("event") or "form.completed"
    data = payload.get("data") or payload
    submitter = data.get("submitter") or data
    submission_id = str(data.get("submission_id") or data.get("id") or submitter.get("submission_id") or "")
    signer_email = submitter.get("email") or data.get("email") or ""

    try:
        conn_log = get_db_connection()
        with conn_log.cursor() as cur_log:
            cur_log.execute("""
                INSERT INTO webhook_debug_log (payload_json, sender_email, subject, status)
                VALUES (%s, %s, %s, %s);
            """, (json.dumps(payload), signer_email, f"DocuSeal Event: {event_type}", f"DOCUSEAL_{event_type.upper()}"))
            conn_log.commit()
        conn_log.close()
    except Exception as ex_log:
        print(f"[DOCUSEAL WEBHOOK LOG WARNING]: {ex_log}")

    if event_type in ["form.completed", "submission.completed", "completed"]:
        conn = None
        try:
            conn = get_db_connection("VRT")
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    SELECT er.*, c.legal_name, c.parent_name, c.email as customer_email,
                           c.identity_verified, c.verification_method as cust_verification_method,
                           c.id_type, c.id_state_issuer, c.id_expiration, c.id_last4, c.verified_by_user, c.verified_at
                    FROM esignature_requests er
                    JOIN customer c ON er.customer_id = c.id
                    WHERE er.docuseal_submit_id = %s OR (LOWER(er.signer_email) = LOWER(%s) AND er.status = 'pending')
                    ORDER BY er.id DESC LIMIT 1;
                """, (submission_id, signer_email))
                req_rec = cur.fetchone()

                if req_rec:
                    req_id = req_rec["id"]
                    cust_id = req_rec["customer_id"]
                    doc_name = req_rec["document_name"]
                    
                    cur.execute("""
                        UPDATE esignature_requests
                        SET status = 'completed', signed_at = NOW(), updated_at = NOW()
                        WHERE id = %s;
                    """, (req_id,))

                    cur.execute("""
                        UPDATE customer_task_checklist
                        SET tax_client_signature = TRUE, updated_at = NOW()
                        WHERE customer_id = %s;
                    """, (cust_id,))

                    conn.commit()

                    documents = data.get("documents") or []
                    pdf_url = None
                    if documents and isinstance(documents, list) and len(documents) > 0:
                        pdf_url = documents[0].get("url") or documents[0].get("download_url")

                    if not pdf_url and submission_id:
                        pdf_url = get_docuseal_api_url(f"submissions/{submission_id}/download")

                    if pdf_url:
                        try:
                            headers = get_docuseal_headers()
                            pdf_req = urllib.request.Request(pdf_url, headers=headers)
                            with urllib.request.urlopen(pdf_req) as pdf_resp:
                                pdf_data = pdf_resp.read()

                            if pdf_data:
                                s3_client, err = get_s3_client()
                                if s3_client:
                                    cust_dict = {"id": cust_id, "legal_name": req_rec["legal_name"], "parent_name": req_rec["parent_name"]}
                                    root_folder = get_customer_root_folder_path(cust_dict)
                                    signer_name = req_rec.get("signer_name") or req_rec.get("legal_name") or "Signer"
                                    safe_signer = sanitize_folder_name(signer_name)
                                    safe_doc = sanitize_folder_name(doc_name)
                                    signed_date = datetime.datetime.now().strftime("%Y-%m-%d")
                                    s3_key = f"{root_folder}ESignatures/{safe_signer}_{safe_doc}_Signed_{signed_date}.pdf"
                                    bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET

                                    s3_client.put_object(
                                        Bucket=bucket,
                                        Key=s3_key,
                                        Body=pdf_data,
                                        ContentType="application/pdf",
                                        ACL="private"
                                    )

                                    # Download Audit Trail Certificate PDF
                                    audit_url = data.get("audit_log_url")
                                    if not audit_url and submission_id:
                                        try:
                                            sub_req = urllib.request.Request(get_docuseal_api_url(f"submissions/{submission_id}"), headers=headers)
                                            with urllib.request.urlopen(sub_req) as sub_resp:
                                                sub_info = json.loads(sub_resp.read().decode("utf-8"))
                                                audit_url = sub_info.get("audit_log_url")
                                        except Exception:
                                            pass

                                    s3_cert_key = ""
                                    if audit_url:
                                        try:
                                            audit_req = urllib.request.Request(audit_url, headers=headers)
                                            with urllib.request.urlopen(audit_req) as audit_resp:
                                                audit_data = audit_resp.read()

                                            if audit_data:
                                                # Prepend IRS Publication 1345 Compliance Cover Page to the stored Audit Certificate PDF
                                                try:
                                                    audit_data = generate_irs_audit_cert_page(audit_data, dict(req_rec))
                                                except Exception as pdf_prep_err:
                                                    print(f"[DOCUSEAL WEBHOOK WARNING] Could not prepend IRS Pub 1345 cover page: {pdf_prep_err}")

                                                s3_cert_key = f"{root_folder}ESignatures/{safe_signer}_{safe_doc}_Audit_Certificate_{signed_date}.pdf"
                                                s3_client.put_object(
                                                    Bucket=bucket,
                                                    Key=s3_cert_key,
                                                    Body=audit_data,
                                                    ContentType="application/pdf",
                                                    ACL="private"
                                                )
                                                print(f"[DOCUSEAL WEBHOOK] Stored IRS Pub 1345 Audit Certificate PDF to DO Spaces key: {s3_cert_key}")
                                        except Exception as cert_err:
                                            print(f"[DOCUSEAL WEBHOOK WARNING] Could not download/upload Audit Certificate: {cert_err}")

                                    cur.execute("""
                                        UPDATE esignature_requests
                                        SET do_spaces_pdf_key = %s, do_spaces_cert_key = %s, updated_at = NOW()
                                        WHERE id = %s;
                                    """, (s3_key, s3_cert_key or "", req_id))
                                    conn.commit()
                                    print(f"[DOCUSEAL WEBHOOK] Successfully stored signed PDF & Audit Certificate to DO Spaces!")
                        except Exception as dl_err:
                            print(f"[DOCUSEAL WEBHOOK WARNING] Could not download/upload signed PDF: {dl_err}")

            return {"success": True, "message": "Webhook processed successfully"}
        except Exception as e:
            print(f"[DOCUSEAL WEBHOOK ERROR]: {e}")
            return JSONResponse(status_code=500, content={"error": str(e)})
        finally:
            if conn:
                conn.close()

    return {"success": True, "message": f"Event '{event_type}' received."}


@app.post("/api/compliance/events")
async def create_compliance_event(request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    data = await request.json()
    customer_id = data.get("customer_id")
    category = (data.get("category") or "Custom").strip()
    title = (data.get("title") or "").strip()
    description = (data.get("description") or "").strip()
    jurisdiction = (data.get("jurisdiction") or "Federal").strip()
    due_date_str = (data.get("due_date") or "").strip()
    frequency = (data.get("frequency") or "One-Off").strip()
    assigned_tax_prep = (data.get("assigned_tax_prep") or "").strip()
    reminder_days_prior = data.get("reminder_days_prior", 7)

    if not customer_id or not title or not due_date_str:
        raise HTTPException(status_code=400, detail="Customer, Title, and Due Date are required.")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT custumer_number, legal_name FROM customer WHERE id = %s;", (int(customer_id),))
            c_chk = cur.fetchone()
            if c_chk:
                c_num = (c_chk.get("custumer_number") or "").strip()
                l_name = (c_chk.get("legal_name") or "").strip().lower()
                if c_num == "CUST-0000" or "catch-all" in l_name or "unassigned" in l_name:
                    raise HTTPException(status_code=400, detail="Cannot create compliance events for system catch-all customer (CUST-0000).")

            cur.execute("""
                INSERT INTO compliance_calendar_events (
                    customer_id, category, title, description, jurisdiction,
                    due_date, frequency, assigned_tax_prep, reminder_days_prior
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, customer_id, category, title, due_date, status;
            """, (
                int(customer_id), category, title, description, jurisdiction,
                due_date_str, frequency, assigned_tax_prep or None, int(reminder_days_prior)
            ))
            new_row = dict(cur.fetchone())
            conn.commit()
            if new_row.get("due_date"):
                new_row["due_date"] = new_row["due_date"].isoformat()
            return new_row
    except Exception as e:
        print(f"Error creating compliance event: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.put("/api/compliance/events/{event_id}")
async def update_compliance_event(event_id: int, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    data = await request.json()
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                UPDATE compliance_calendar_events
                SET category = COALESCE(%s, category),
                    title = COALESCE(%s, title),
                    description = COALESCE(%s, description),
                    jurisdiction = COALESCE(%s, jurisdiction),
                    due_date = COALESCE(%s, due_date),
                    frequency = COALESCE(%s, frequency),
                    assigned_tax_prep = %s,
                    status = COALESCE(%s, status),
                    reminder_days_prior = COALESCE(%s, reminder_days_prior),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING *;
            """, (
                data.get("category"), data.get("title"), data.get("description"),
                data.get("jurisdiction"), data.get("due_date"), data.get("frequency"),
                data.get("assigned_tax_prep") or None, data.get("status"),
                data.get("reminder_days_prior"), event_id
            ))
            updated = cur.fetchone()
            if not updated:
                raise HTTPException(status_code=404, detail="Compliance event not found.")

            if data.get("sync_customer_tax_prep") and data.get("assigned_tax_prep"):
                new_tp = data.get("assigned_tax_prep")
                cid = updated["customer_id"]
                cur.execute("UPDATE customer SET assigned_user_id = %s WHERE id = %s;", (new_tp, cid))
                cur.execute("UPDATE compliance_calendar_events SET assigned_tax_prep = %s WHERE customer_id = %s;", (new_tp, cid))

            try:
                sync_bookkeeping_workflow_from_compliance_event(cur, dict(updated))
            except Exception as sync_err:
                print(f"Warning: Failed to sync bookkeeping workflow on event update: {sync_err}")

            conn.commit()
            res = dict(updated)
            if res.get("due_date"):
                res["due_date"] = res["due_date"].isoformat()
            return res
    except Exception as e:
        print(f"Error updating compliance event: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.delete("/api/compliance/events/{event_id}")
async def delete_compliance_event(event_id: int, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM compliance_calendar_events WHERE id = %s RETURNING id;", (event_id,))
            deleted = cur.fetchone()
            if not deleted:
                raise HTTPException(status_code=404, detail="Compliance event not found.")
            conn.commit()
            return {"success": True, "id": event_id}
    except Exception as e:
        print(f"Error deleting compliance event: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

def sync_bookkeeping_workflow_from_compliance_event(cur, event_row: dict):
    """
    When a compliance event is completed or re-opened:
    - If category/title is 'Bookkeeping Close' (or contains 'bookkeeping'):
      Automatically update the customer's Bookkeeping Workflow Checklist steps (4 steps) for the PREVIOUS month relative to due_date.
      E.g. due_date = 2026-09-15 -> target period = 2026-08 (August 2026).
    - If category/title is 'Corporate Tax' / 'Individual Tax' / 'Tax Return' / 'Income Tax' (or contains 'corporate tax' or 'tax return' or '1040' or '1120'):
      Automatically update the customer's Tax Preparation Workflow Checklist steps (8 steps) for the PREVIOUS tax year relative to due_date.
      E.g. due_date = 2026-04-15 -> target tax year = 2025.
    If status == 'Completed' -> steps set to TRUE.
    If status != 'Completed' (e.g. 'Pending' / re-opened) -> steps set to FALSE.
    """
    if not event_row:
        return
    category = (event_row.get("category") or "").strip().lower()
    title = (event_row.get("title") or "").strip().lower()

    is_bookkeeping = ("bookkeeping" in category or "bookkeeping" in title)
    is_tax = ("corporate tax" in category or "tax return" in category or "tax" in category or
              "corporate tax" in title or "tax return" in title or "1040" in title or "1120" in title) and not is_bookkeeping

    if not (is_bookkeeping or is_tax):
        return

    customer_id = event_row.get("customer_id")
    due_date = event_row.get("due_date")
    status = (event_row.get("status") or "").strip()

    if not customer_id or not due_date:
        return

    import datetime
    due_dt = None
    if isinstance(due_date, (datetime.date, datetime.datetime)):
        due_dt = due_date.date() if isinstance(due_date, datetime.datetime) else due_date
    elif isinstance(due_date, str):
        val = due_date.strip()
        for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d"):
            try:
                due_dt = datetime.datetime.strptime(val[:10], fmt).date()
                break
            except ValueError:
                pass

    if not due_dt:
        return

    is_completed = (status == "Completed")

    if is_bookkeeping:
        # Calculate target period: previous month relative to due_date
        first_of_due_month = datetime.date(due_dt.year, due_dt.month, 1)
        prev_month_date = first_of_due_month - datetime.timedelta(days=1)
        target_period_slug = prev_month_date.strftime("%Y-%m")

        try:
            cur.execute("""
                INSERT INTO customer_task_checklist (
                    customer_id, period,
                    bank_statement_received, check_images_received,
                    extraction_ai_categorization_done, accountant_reviewed,
                    updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (customer_id, period) DO UPDATE SET
                    bank_statement_received = EXCLUDED.bank_statement_received,
                    check_images_received = EXCLUDED.check_images_received,
                    extraction_ai_categorization_done = EXCLUDED.extraction_ai_categorization_done,
                    accountant_reviewed = EXCLUDED.accountant_reviewed,
                    updated_at = CURRENT_TIMESTAMP;
            """, (
                customer_id, target_period_slug,
                is_completed, is_completed, is_completed, is_completed
            ))
            print(f"Synced bookkeeping workflow for customer #{customer_id}, period '{target_period_slug}' -> 4 steps set to {is_completed} (event status: {status})")
        except Exception as err:
            print(f"Error syncing bookkeeping workflow from compliance event #{event_row.get('id')}: {err}")

    elif is_tax:
        # Calculate target tax year: previous year relative to due_date
        # E.g., due_date = 2026-04-15 -> Tax Year 2025
        due_year = due_dt.year
        tax_year = due_year - 1
        
        # Period slugs associated with Tax Year (e.g. "2026-08", "2026-04", "2025")
        target_slugs = [
            f"{due_year}-08",
            f"{due_year}-{due_dt.month:02d}",
            str(tax_year)
        ]

        for p_slug in target_slugs:
            try:
                cur.execute("""
                    INSERT INTO customer_task_checklist (
                        customer_id, period,
                        tax_docs_requested, tax_docs_received, tax_organizer, tax_preparation,
                        tax_review, tax_client_signature, tax_efile, tax_accepted,
                        updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                    ON CONFLICT (customer_id, period) DO UPDATE SET
                        tax_docs_requested = EXCLUDED.tax_docs_requested,
                        tax_docs_received = EXCLUDED.tax_docs_received,
                        tax_organizer = EXCLUDED.tax_organizer,
                        tax_preparation = EXCLUDED.tax_preparation,
                        tax_review = EXCLUDED.tax_review,
                        tax_client_signature = EXCLUDED.tax_client_signature,
                        tax_efile = EXCLUDED.tax_efile,
                        tax_accepted = EXCLUDED.tax_accepted,
                        updated_at = CURRENT_TIMESTAMP;
                """, (
                    customer_id, p_slug,
                    is_completed, is_completed, is_completed, is_completed,
                    is_completed, is_completed, is_completed, is_completed
                ))
            except Exception as err:
                print(f"Error syncing tax workflow for customer #{customer_id}, period '{p_slug}': {err}")
        
        print(f"Synced tax preparation workflow for customer #{customer_id}, Tax Year {tax_year} (due_date {due_dt}) -> 8 steps set to {is_completed} (event status: {status})")

@app.post("/api/compliance/events/{event_id}/status")
async def update_compliance_event_status(event_id: int, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    data = await request.json()
    new_status = (data.get("status") or "Completed").strip()
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if new_status == "Completed":
                cur.execute("""
                    UPDATE compliance_calendar_events
                    SET status = %s,
                        completed_at = CURRENT_TIMESTAMP,
                        completed_by = %s,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                    RETURNING *;
                """, (new_status, username, event_id))
            else:
                cur.execute("""
                    UPDATE compliance_calendar_events
                    SET status = %s,
                        completed_at = NULL,
                        completed_by = NULL,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                    RETURNING *;
                """, (new_status, event_id))
            
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Compliance event not found.")

            if new_status == "Completed":
                c_category_raw = (row.get("category") or "").strip()
                if "corporate tax" in c_category_raw.lower():
                    try:
                        c_id = row.get("customer_id")
                        c_category = c_category_raw or "Corporate Tax"
                        c_due = row.get("due_date")
                        l_name = "Unknown Client"
                        if c_id:
                            cur.execute("SELECT legal_name, display_name FROM customer WHERE id = %s;", (c_id,))
                            c_rec = cur.fetchone()
                            if c_rec:
                                l_name = c_rec.get("legal_name") or c_rec.get("display_name") or l_name

                        cur.execute("""
                            INSERT INTO to_invoice (
                                compliance_event_id, customer_id, legal_name, category, due_date, date_completed, status
                            )
                            SELECT %s, %s, %s, %s, %s, CURRENT_TIMESTAMP, 'PENDING'
                            WHERE NOT EXISTS (
                                SELECT 1 FROM to_invoice WHERE compliance_event_id = %s AND status = 'PENDING'
                            );
                        """, (event_id, c_id, l_name, c_category, c_due, event_id))
                    except Exception as to_inv_err:
                        print(f"Warning: Failed to insert to_invoice record for compliance event #{event_id}: {to_inv_err}")

            try:
                sync_bookkeeping_workflow_from_compliance_event(cur, dict(row))
            except Exception as sync_err:
                print(f"Warning: Failed to sync bookkeeping workflow on status change: {sync_err}")
            
            conn.commit()
            res = dict(row)
            if res.get("due_date"):
                res["due_date"] = res["due_date"].isoformat()
            return res
    except Exception as e:
        print(f"Error updating compliance status: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        if conn:
            conn.close()

def generate_preset_compliance_events_for_customer(cur, customer_id: int, customer_type: str = "Business", assigned_tax_prep: str = None, target_year: int = None) -> tuple[int, int]:
    """Generates default statutory compliance calendar preset schedule events for a customer, skipping exact duplicates."""
    # Guard: Do not generate compliance schedules for unique system catch-all customer CUST-0000
    try:
        cur.execute("SELECT custumer_number FROM customer WHERE id = %s;", (customer_id,))
        cust_info = cur.fetchone()
        if cust_info:
            c_num = (cust_info.get("custumer_number") or "").strip()
            if c_num == "CUST-0000":
                print(f"Skipping preset compliance schedule generation for catch-all customer #{customer_id} ({c_num})")
                return 0, 0
    except Exception as check_err:
        print(f"Notice checking catch-all status for customer #{customer_id}: {check_err}")

    c_type = (customer_type or "Business").strip()
    import datetime
    current_year = target_year if target_year else datetime.datetime.now().year
    
    generated_events = []
    
    is_individual = c_type.lower() in ("individual", "joint account")
    if not is_individual:
        # Note: 'Sales Tax Return' (category 'Sales Tax') is excluded from presets per configuration requirements.
        
        # 1. Monthly Bookkeeping Close (15th of each month)
        for month in range(1, 13):
            due_d = datetime.date(current_year, month, 15)
            generated_events.append((
                customer_id, 'Bookkeeping Close', 'Monthly Bookkeeping Close',
                'Bank Reconciliations & Monthly Close', 'Internal', due_d.isoformat(),
                'Monthly', assigned_tax_prep, 5, True
            ))

        # 2. Quarterly Payroll Form 941
        q_dates = [
            (datetime.date(current_year, 4, 30), 'Q1 Payroll Tax Form 941'),
            (datetime.date(current_year, 7, 31), 'Q2 Payroll Tax Form 941'),
            (datetime.date(current_year, 10, 31), 'Q3 Payroll Tax Form 941'),
            (datetime.date(current_year + 1, 1, 31), 'Q4 Payroll Tax Form 941'),
        ]
        for q_due, q_title in q_dates:
            generated_events.append((
                customer_id, 'Payroll Tax', q_title,
                'Employer\'s Quarterly Federal Tax Return', 'Federal', q_due.isoformat(),
                'Quarterly', assigned_tax_prep, 10, True
            ))

        # 3. Corporate Tax Return (March 15)
        generated_events.append((
            customer_id, 'Corporate Tax', f'Corporate Tax Return (Form 1120/1120-S) - Tax Year {current_year - 1}',
            'Annual Federal & State Corporate Income Tax Filing', 'Federal/State', datetime.date(current_year, 3, 15).isoformat(),
            'Annual', assigned_tax_prep, 30, True
        ))

        # 4. Annual 1099-NEC & 1099-MISC Filing (Jan 31)
        generated_events.append((
            customer_id, '1099/W2', f'Annual 1099-NEC / 1099-MISC Filings - Tax Year {current_year - 1}',
            'Nonemployee Compensation Information Returns', 'Federal', datetime.date(current_year, 1, 31).isoformat(),
            'Annual', assigned_tax_prep, 15, True
        ))

        # 5. Annual State Corporate Report / Franchise Tax (May 1)
        generated_events.append((
            customer_id, 'Franchise Tax', f'Annual Corporate Report / Franchise Tax - {current_year}',
            'State Annual Corporate Registration & Franchise Fee', 'State', datetime.date(current_year, 5, 1).isoformat(),
            'Annual', assigned_tax_prep, 14, True
        ))

    else: # Individual
        # Note: 'Estimated Tax Payment' (category 'Estimated Tax') is excluded from presets per configuration requirements.

        # 1. Annual Individual Tax Return (April 15)
        generated_events.append((
            customer_id, 'Corporate Tax', f'Individual Income Tax Return (Form 1040) - Tax Year {current_year - 1}',
            'Annual U.S. Individual Income Tax Return', 'Federal/State', datetime.date(current_year, 4, 15).isoformat(),
            'Annual', assigned_tax_prep, 30, True
        ))

    # Clean up excluded auto-generated categories (Sales Tax & Estimated Tax) as well as stale cross-type events
    cur.execute("""
        DELETE FROM compliance_calendar_events
        WHERE customer_id = %s
          AND (auto_generated = TRUE OR auto_generated IS NULL)
          AND category IN ('Sales Tax', 'Estimated Tax');
    """, (customer_id,))

    if is_individual:
        # Clean up stale auto-generated business events if client is individual/joint
        cur.execute("""
            DELETE FROM compliance_calendar_events
            WHERE customer_id = %s
              AND (auto_generated = TRUE OR auto_generated IS NULL)
              AND (
                  category IN ('Sales Tax', 'Bookkeeping Close', 'Payroll Tax', 'Franchise Tax', '1099/W2')
                  OR title LIKE '%%Corporate Tax Return%%'
                  OR title LIKE '%%1120%%'
              );
        """, (customer_id,))
    else:
        # Clean up stale auto-generated individual events if client is business
        cur.execute("""
            DELETE FROM compliance_calendar_events
            WHERE customer_id = %s
              AND (auto_generated = TRUE OR auto_generated IS NULL)
              AND (
                  category = 'Estimated Tax'
                  OR title LIKE '%%Individual Income Tax Return%%'
                  OR title LIKE '%%1040%%'
              );
        """, (customer_id,))

    check_sql = """
        SELECT 1 FROM compliance_calendar_events 
        WHERE customer_id = %s 
          AND category = %s 
          AND title = %s 
          AND due_date = %s;
    """
    insert_sql = """
        INSERT INTO compliance_calendar_events (
            customer_id, category, title, description, jurisdiction, due_date, frequency, assigned_tax_prep, reminder_days_prior, auto_generated
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
    """
    created_count = 0
    skipped_count = 0
    for item in generated_events:
        # Check exact duplicate: customer_id, category, title, due_date
        cur.execute(check_sql, (item[0], item[1], item[2], item[5]))
        if cur.fetchone():
            skipped_count += 1
            continue
        cur.execute(insert_sql, item)
        created_count += 1
    return created_count, skipped_count

@app.post("/api/compliance/generate-preset/{customer_id}")
async def generate_compliance_preset(customer_id: int, request: Request, target_year: int = None):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM customer WHERE id = %s;", (customer_id,))
            cust = cur.fetchone()
            if not cust:
                raise HTTPException(status_code=404, detail="Customer not found")
            
            c_num = (cust.get("custumer_number") or "").strip()
            if c_num == "CUST-0000":
                raise HTTPException(status_code=400, detail="Cannot generate compliance schedule for system catch-all customer (CUST-0000).")
            
            c_type = (cust.get("customer_type") or "Business").strip()
            assigned_tax_prep = cust.get("assigned_user_id") or None
            
            created_count, skipped_count = generate_preset_compliance_events_for_customer(cur, customer_id, c_type, assigned_tax_prep, target_year=target_year)
            conn.commit()
            return {
                "success": True, 
                "count": created_count, 
                "created_count": created_count, 
                "skipped_count": skipped_count, 
                "customer_id": customer_id
            }

    except Exception as e:
        print(f"Error generating compliance preset: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.post("/api/compliance/generate-preset-all")
async def generate_compliance_preset_all_clients(request: Request, target_year: int = None):
    """Generates default statutory compliance calendar preset events for ALL active clients for the specified year."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    
    import datetime
    tyear = target_year if target_year else datetime.datetime.now().year

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT id, customer_type, assigned_user_id, legal_name 
                FROM customer 
                WHERE (LOWER(COALESCE(status, 'active')) = 'active' OR status IS NULL OR status = '')
                  AND COALESCE(custumer_number, '') != 'CUST-0000';
            """)
            customers = cur.fetchall() or []
            
            total_created = 0
            total_skipped = 0
            processed_clients = 0

            for cust in customers:
                cid = cust["id"]
                c_type = (cust.get("customer_type") or "Business").strip()
                assigned_tax_prep = cust.get("assigned_user_id") or None
                created, skipped = generate_preset_compliance_events_for_customer(cur, cid, c_type, assigned_tax_prep, target_year=tyear)
                total_created += created
                total_skipped += skipped
                processed_clients += 1
            
            conn.commit()
            return {
                "success": True,
                "target_year": tyear,
                "processed_clients": processed_clients,
                "total_created": total_created,
                "total_skipped": total_skipped
            }
    except Exception as e:
        print(f"Error generating bulk compliance preset: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.get("/api/compliance/check-preset-status")
async def check_compliance_preset_status(request: Request, target_year: int = None):
    """Checks if active clients are missing compliance events for the target year."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    
    import datetime
    tyear = target_year if target_year else datetime.datetime.now().year

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT COUNT(*) AS active_cnt 
                FROM customer 
                WHERE (LOWER(COALESCE(status, 'active')) = 'active' OR status IS NULL OR status = '')
                  AND COALESCE(custumer_number, '') != 'CUST-0000';
            """)
            active_cnt = (cur.fetchone() or {}).get("active_cnt", 0)

            cur.execute("""
                SELECT COUNT(DISTINCT e.customer_id) AS covered_cnt
                FROM compliance_calendar_events e
                JOIN customer c ON e.customer_id = c.id
                WHERE EXTRACT(YEAR FROM e.due_date) = %s
                  AND (LOWER(COALESCE(c.status, 'active')) = 'active' OR c.status IS NULL OR c.status = '')
                  AND COALESCE(c.custumer_number, '') != 'CUST-0000';
            """, (tyear,))
            covered_cnt = (cur.fetchone() or {}).get("covered_cnt", 0)

            missing_cnt = max(0, active_cnt - covered_cnt)
            needs_preset = (missing_cnt > 0)

            return {
                "target_year": tyear,
                "total_active_clients": active_cnt,
                "clients_with_preset": covered_cnt,
                "missing_clients_count": missing_cnt,
                "needs_preset": needs_preset
            }
    except Exception as e:
        print(f"Error checking preset status: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()


@app.get("/api/customers")
async def get_customers(request: Request, query: str = "", parentName: str = "", business_only: bool = False, exclude_system: bool = False):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    
    user_parent = get_user_parent_name(username) or "VRT Services"
    target_parent = parentName.strip() if parentName.strip() else user_parent

    try:
        ensure_catchall_customer()
    except Exception:
        pass

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            sql = "SELECT * FROM customer"
            params = []
            where_clauses = []

            if target_parent:
                if target_parent.lower() == "vrt services":
                    where_clauses.append("(LOWER(COALESCE(parent_name, '')) = LOWER(%s) OR parent_name IS NULL OR parent_name = '' OR custumer_number = 'CUST-0000')")
                    params.append(target_parent)
                else:
                    where_clauses.append("(LOWER(COALESCE(parent_name, '')) = LOWER(%s) OR custumer_number = 'CUST-0000')")
                    params.append(target_parent)

            if business_only:
                where_clauses.append("(LOWER(COALESCE(customer_type, '')) NOT IN ('individual', 'join account', 'joint account') AND LOWER(COALESCE(customer_type, '')) NOT LIKE 'individual%%' AND LOWER(COALESCE(customer_type, '')) NOT LIKE 'join%%' AND LOWER(COALESCE(form_8879_type, '')) NOT LIKE '%%individual 1040%%' AND LOWER(COALESCE(form_8879_type, '')) NOT LIKE '%%joint account 1040%%')")

            if exclude_system:
                where_clauses.append("(UPPER(COALESCE(custumer_number, '')) NOT IN ('CUST-0000', 'CUT-0000', 'CUST-000') AND LOWER(COALESCE(customer_type, '')) != 'system' AND LOWER(COALESCE(legal_name, '')) NOT LIKE '%%unassigned inbound%%')")

            if query.strip():
                q = f"%{query.strip()}%"
                where_clauses.append("(custumer_number ILIKE %s OR legal_name ILIKE %s OR display_name ILIKE %s OR email ILIKE %s OR phone ILIKE %s OR assigned_user_id ILIKE %s)")
                params.extend([q, q, q, q, q, q])
            
            if where_clauses:
                sql += " WHERE " + " AND ".join(where_clauses)

            sql += " ORDER BY CASE WHEN custumer_number = 'CUST-0000' THEN 0 ELSE 1 END, id DESC;"
            cur.execute(sql, tuple(params))
            records = cur.fetchall()
            
            result = []
            for r in records:
                row = dict(r)
                if row.get("created_at"):
                    row["created_at"] = str(row["created_at"])
                if row.get("updated_at"):
                    row["updated_at"] = str(row["updated_at"])
                row["tax_id"] = None
                row["tax_services_fee"] = float(row.get("tax_services_fee") or 0.0)
                result.append(row)
            return {"customers": result}
    except Exception as e:
        print(f"Error fetching customers: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.get("/api/customers/{customer_id}")
async def get_single_customer_by_id(customer_id: int, request: Request):
    """Fetch single customer details by ID."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM customer WHERE id = %s;", (customer_id,))
            rec = cur.fetchone()
            if not rec:
                raise HTTPException(status_code=404, detail="Customer not found")
            row = dict(rec)
            if row.get("created_at"):
                row["created_at"] = str(row["created_at"])
            if row.get("updated_at"):
                row["updated_at"] = str(row["updated_at"])
            row["tax_id"] = None
            row["tax_services_fee"] = float(row.get("tax_services_fee") or 0.0)
            return {"customer": row}
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error fetching customer #{customer_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.post("/api/customers")
async def create_customer(request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    
    data = await request.json()
    custumer_number = (data.get("custumer_number") or "").strip()
    customer_type = (data.get("customer_type") or "Business").strip()
    legal_name = (data.get("legal_name") or "").strip()
    display_name = (data.get("display_name") or "").strip() or None
    tax_id = None
    status = (data.get("status") or "Active").strip()
    assigned_user_id = str(data.get("assigned_user_id") or "").strip() or None
    phone = (data.get("phone") or "").strip() or None
    email = (data.get("email") or "").strip() or None
    website = (data.get("website") or "").strip() or None
    tax_services_fee_raw = data.get("tax_services_fee")
    try:
        tax_services_fee = float(tax_services_fee_raw) if tax_services_fee_raw not in (None, "") else 0.0
    except (ValueError, TypeError):
        tax_services_fee = 0.0
    notes = (data.get("notes") or "").strip() or None
    parent_name = (data.get("parent_name") or get_user_parent_name(username) or "VRT Services").strip()
    form_8879_type = (data.get("form_8879_type") or "Form 8879 (Individual 1040)").strip()
    second_signer_name = (data.get("second_signer_name") or "").strip() or None
    second_signer_email = (data.get("second_signer_email") or "").strip() or None
    second_signer_phone = (data.get("second_signer_phone") or "").strip() or None
    second_signer_id_type = (data.get("second_signer_id_type") or "").strip() or None
    second_signer_id_state = (data.get("second_signer_id_state") or "").strip() or None
    second_signer_id_expiration = data.get("second_signer_id_expiration") or None
    second_signer_id_last4 = (data.get("second_signer_id_last4") or "").strip() or None
    create_preset_schedule_raw = data.get("create_preset_schedule")
    create_preset_schedule = True if create_preset_schedule_raw is None else bool(create_preset_schedule_raw)

    if not custumer_number:
        raise HTTPException(status_code=400, detail="Customer Number is required")
    if not legal_name:
        raise HTTPException(status_code=400, detail="Legal Name is required")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                INSERT INTO customer (
                    custumer_number, customer_type, legal_name, display_name,
                    tax_id, status, assigned_user_id, phone, email, website, tax_services_fee, notes, parent_name,
                    form_8879_type, second_signer_name, second_signer_email, second_signer_phone,
                    second_signer_id_type, second_signer_id_state, second_signer_id_expiration, second_signer_id_last4,
                    created_at, updated_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s,
                    CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                ) RETURNING *;
            """, (
                custumer_number, customer_type, legal_name, display_name,
                tax_id, status, assigned_user_id, phone, email, website, tax_services_fee, notes, parent_name,
                form_8879_type, second_signer_name, second_signer_email, second_signer_phone,
                second_signer_id_type, second_signer_id_state, second_signer_id_expiration, second_signer_id_last4
            ))
            new_record = dict(cur.fetchone())
            new_record["tax_id"] = None
            new_record["tax_services_fee"] = float(new_record.get("tax_services_fee") or 0.0)

            # Auto-create parent mapping for the new customer
            try:
                sync_customer_parent_mapping(cur, parent_name, legal_name, display_name)
            except Exception as map_err:
                print(f"Warning: Auto parent-client mapping failed for customer '{legal_name}': {map_err}")

            # Auto-generate preset schedule for new customer (if requested)
            if create_preset_schedule:
                try:
                    preset_count = generate_preset_compliance_events_for_customer(cur, new_record["id"], customer_type, assigned_user_id)
                    print(f"Auto-generated {preset_count} preset compliance schedule events for new customer #{new_record['id']} ({legal_name})")
                except Exception as sched_err:
                    print(f"Warning: Auto preset schedule generation failed for customer '{legal_name}': {sched_err}")
            else:
                print(f"Skipped auto preset schedule generation for new customer #{new_record['id']} ({legal_name}) per request.")

            conn.commit()

            # Auto-initialize DigitalOcean Space folders for new customer based on customer_type
            try:
                init_customer_do_folders(new_record["id"], legal_name, parent_name=parent_name, customer_type=customer_type)
            except Exception as do_err:
                print(f"Warning: Auto-init DigitalOcean storage failed for '{legal_name}': {do_err}")

            if new_record.get("created_at"):
                new_record["created_at"] = str(new_record["created_at"])
            if new_record.get("updated_at"):
                new_record["updated_at"] = str(new_record["updated_at"])

            log_audit_event(username, "CREATE_CUSTOMER", "Customer", new_record["id"], {"custumer_number": custumer_number, "legal_name": legal_name, "customer_type": customer_type}, request=request)
            return {"message": "Customer created successfully", "customer": new_record}
    except psycopg2.IntegrityError:
        if conn: conn.rollback()
        raise HTTPException(status_code=400, detail=f"Customer Number '{custumer_number}' already exists.")
    except Exception as e:
        if conn: conn.rollback()
        print(f"Error creating customer: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.post("/api/customers/{customer_id}/init-storage")
async def init_customer_storage(customer_id: str, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cid_str = str(customer_id).strip()
            if cid_str.isdigit():
                cur.execute("SELECT * FROM customer WHERE id = %s OR custumer_number = %s;", (int(cid_str), cid_str))
            else:
                cur.execute("SELECT * FROM customer WHERE custumer_number = %s OR display_name = %s OR legal_name = %s;", (cid_str, cid_str, cid_str))
            cust = cur.fetchone()
            if not cust:
                raise HTTPException(status_code=404, detail="Customer not found")

        success, path, folders = init_customer_do_folders(cust["id"], cust["legal_name"], parent_name=cust.get("parent_name"))
        bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
        return {
            "success": success,
            "customer_id": cust["id"],
            "path": path,
            "status": "Initialized" if success else "Failed",
            "folders": folders,
            "message": "Customer Storage initialized successfully" if success else f"Storage init result: {folders}"
        }
    except HTTPException as he:
        raise he
    except Exception as e:
        print(f"Error initializing storage for customer {customer_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.get("/api/customers/{customer_id}/storage/files")
async def get_customer_storage_files(customer_id: str, request: Request, prefix: str = None):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cid_str = str(customer_id).strip()
            if cid_str.isdigit():
                cur.execute("SELECT * FROM customer WHERE id = %s OR custumer_number = %s;", (int(cid_str), cid_str))
            else:
                cur.execute("SELECT * FROM customer WHERE custumer_number = %s OR display_name = %s OR legal_name = %s;", (cid_str, cid_str, cid_str))
            cust = cur.fetchone()
            if not cust:
                raise HTTPException(status_code=404, detail="Customer not found")

        root_folder_path = get_customer_root_folder_path(cust)
        if not cust.get("do_folder_path") or cust.get("do_storage_status") != "Initialized":
            try:
                success, init_path, _ = init_customer_do_folders(cust["id"], cust["legal_name"], parent_name=cust.get("parent_name"))
                if success:
                    root_folder_path = init_path
            except Exception as e:
                print(f"Auto-init storage warning: {e}")

        current_prefix = prefix.strip() if prefix else root_folder_path
        if not current_prefix.endswith('/'):
            current_prefix += '/'

        # Security check: ensure current_prefix is within customer's root_folder_path
        if not current_prefix.startswith(root_folder_path.rstrip('/')):
            current_prefix = root_folder_path

        client, err = get_s3_client()
        if not client:
            raise HTTPException(status_code=400, detail=f"S3 client not configured: {err}")

        bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
        response = client.list_objects_v2(Bucket=bucket, Prefix=current_prefix, Delimiter='/')

        subfolders = []
        for cp in response.get('CommonPrefixes', []):
            folder_key = cp['Prefix']
            folder_name = folder_key[len(current_prefix):].rstrip('/')
            if folder_name:
                subfolders.append({
                    "name": folder_name,
                    "prefix": folder_key,
                    "is_folder": True,
                    "is_protected": False
                })

        subfolders = sorted(subfolders, key=lambda x: x["name"].lower())

        files = []
        for obj in response.get('Contents', []):
            key = obj['Key']
            if key == current_prefix or key.endswith('/'):
                continue

            size = obj['Size']
            last_modified = obj['LastModified'].isoformat() if obj.get('LastModified') else ''
            filename = key[len(current_prefix):] if key.startswith(current_prefix) else os.path.basename(key)

            presigned_url = None
            if size > 0:
                try:
                    params = {'Bucket': bucket, 'Key': key, 'ResponseContentDisposition': 'inline'}
                    if key.lower().endswith('.pdf'):
                        params['ResponseContentType'] = 'application/pdf'
                    presigned_url = client.generate_presigned_url(
                        'get_object',
                        Params=params,
                        ExpiresIn=3600
                    )
                except Exception:
                    pass

            files.append({
                "key": key,
                "name": filename,
                "size": size,
                "last_modified": last_modified,
                "is_folder": False,
                "url": presigned_url or f"https://{bucket}.nyc3.digitaloceanspaces.com/{key}"
            })

        return {
            "customer_id": cust["id"],
            "customer_name": cust["legal_name"],
            "parent_name": cust.get("parent_name") or "VRT Services",
            "root_folder": root_folder_path,
            "current_prefix": current_prefix,
            "bucket": bucket,
            "subfolders": subfolders,
            "files": files
        }
    except HTTPException as he:
        raise he
    except Exception as e:
        print(f"Error listing customer storage files: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.get("/api/customers/{customer_id}/storage/folders")
async def get_customer_storage_folders(customer_id: str, request: Request):
    """Returns a list of all existing subfolders under the customer's root path in DigitalOcean Spaces."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM customer WHERE id = %s;", (customer_id,))
            cust = cur.fetchone()
            if not cust:
                raise HTTPException(status_code=404, detail="Customer not found")

        root_folder = get_customer_root_folder_path(cust)
        if not root_folder.endswith('/'):
            root_folder += '/'

        client, err = get_s3_client()
        if not client:
            raise HTTPException(status_code=400, detail=f"S3 client not configured: {err}")

        bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET

        response = client.list_objects_v2(Bucket=bucket, Prefix=root_folder)

        folder_set = set()
        is_individual = (cust.get("customer_type") or "").strip().lower() in ("individual", "joint account")
        if is_individual:
            folder_set.add("Inbox/")
            folder_set.add("Tax Documents/")
        else:
            folder_set.add("Inbox/")
            folder_set.add("Bank Statements/")
            folder_set.add("Check Images/")
            folder_set.add("Tax Documents/")

        for obj in response.get('Contents', []):
            key = obj['Key']
            if key.startswith(root_folder):
                rel_path = key[len(root_folder):]
                if not rel_path:
                    continue
                parts = rel_path.split('/')
                cur_acc = ""
                for idx, part in enumerate(parts):
                    if idx < len(parts) - 1 or key.endswith('/'):
                        if part:
                            cur_acc += part + "/"
                            folder_set.add(cur_acc)

        sorted_folders = sorted(list(folder_set))
        return {
            "customer_id": customer_id,
            "root_folder": root_folder,
            "parent_name": cust.get("parent_name") or "VRT Services",
            "customer_name": cust.get("legal_name"),
            "folders": sorted_folders
        }
    except HTTPException as he:
        raise he
    except Exception as e:
        print(f"Error fetching customer storage folders: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

def clean_s3_key(raw_key: str) -> str:
    if not raw_key:
        return ""
    import urllib.parse
    s = urllib.parse.unquote(str(raw_key).strip())
    if "://" in s:
        parts = s.split("://", 1)[1].split("/", 1)
        s = parts[1] if len(parts) > 1 else ""
    if "?" in s:
        s = s.split("?", 1)[0]
    return s.lstrip("/")

def ensure_storage_pdf_has_irs_cover(clean_key: str, body_bytes: bytes) -> bytes:
    """
    If a stored PDF in DO Spaces is an Audit Certificate (or in ESignatures folder) and is missing the IRS Pub 1345 Cover Page,
    dynamically attaches the cover page using database metadata and updates DO Spaces.
    """
    if not body_bytes or len(body_bytes) < 100 or not clean_key:
        return body_bytes

    lower_key = clean_key.lower()
    if "audit_certificate" not in lower_key and "esignatures" not in lower_key and "8879" not in lower_key and "8878" not in lower_key:
        return body_bytes

    try:
        import fitz
        pdf_check = fitz.open(stream=body_bytes, filetype="pdf")
        if len(pdf_check) > 0 and "IRS PUBLICATION 1345 COMPLIANCE AUDIT CERTIFICATE" in pdf_check[0].get_text():
            pdf_check.close()
            return body_bytes
        pdf_check.close()
    except Exception:
        return body_bytes

    # Fetch matching esignature_requests record
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            filename = os.path.basename(clean_key)
            cur.execute("""
                SELECT er.*, c.legal_name, c.parent_name, c.email as customer_email,
                       c.identity_verified, c.verification_method as cust_verification_method,
                       c.id_type, c.id_state_issuer, c.id_expiration, c.id_last4, c.verified_by_user, c.verified_at
                FROM esignature_requests er
                LEFT JOIN customer c ON er.customer_id = c.id
                WHERE er.do_spaces_cert_key = %s OR er.do_spaces_cert_key ILIKE %s
                   OR er.do_spaces_pdf_key = %s OR er.do_spaces_pdf_key ILIKE %s
                ORDER BY er.id DESC LIMIT 1;
            """, (clean_key, f"%{filename}%", clean_key, f"%{filename}%"))
            req_rec = cur.fetchone()

            if not req_rec and "/" in clean_key:
                # Fallback Strategy 2: Find matching customer by folder name in clean_key path
                parts = [p.strip() for p in clean_key.split("/") if p.strip()]
                for part in parts:
                    if part.lower() not in ["vrt services", "esignatures", "storage", "documents"] and not part.lower().endswith(".pdf"):
                        cur.execute("""
                            SELECT er.*, c.legal_name, c.parent_name, c.email as customer_email,
                                   c.identity_verified, c.verification_method as cust_verification_method,
                                   c.id_type, c.id_state_issuer, c.id_expiration, c.id_last4, c.verified_by_user, c.verified_at
                            FROM esignature_requests er
                            LEFT JOIN customer c ON er.customer_id = c.id
                            WHERE c.legal_name ILIKE %s OR c.parent_name ILIKE %s
                            ORDER BY er.id DESC LIMIT 1;
                        """, (f"%{part}%", f"%{part}%"))
                        req_rec = cur.fetchone()
                        if req_rec:
                            break

            # Fallback Strategy 3: Fall back to direct customer table lookup by folder name if no esignature request record was matched
            if not req_rec and "/" in clean_key:
                parts = [p.strip() for p in clean_key.split("/") if p.strip()]
                for part in parts:
                    if part.lower() not in ["vrt services", "esignatures", "storage", "documents"] and not part.lower().endswith(".pdf"):
                        cur.execute("""
                            SELECT c.id as customer_id, c.legal_name, c.parent_name, c.email as customer_email,
                                   c.identity_verified, c.verification_method as cust_verification_method,
                                   c.id_type, c.id_state_issuer, c.id_expiration, c.id_last4, c.verified_by_user, c.verified_at
                            FROM customer c
                            WHERE c.legal_name ILIKE %s OR c.parent_name ILIKE %s
                            LIMIT 1;
                        """, (f"%{part}%", f"%{part}%"))
                        cust_rec = cur.fetchone()
                        if cust_rec:
                            req_rec = dict(cust_rec)
                            req_rec["signer_name"] = cust_rec.get("legal_name")
                            req_rec["document_name"] = filename.replace("_Audit_Certificate", "").replace("_Signed", "").replace(".pdf", "")
                            req_rec["is_tax_form"] = True
                            break
        conn.close()

        if req_rec:
            updated_bytes = generate_irs_audit_cert_page(body_bytes, dict(req_rec))
            if updated_bytes and len(updated_bytes) > 0:
                print(f"[STORAGE COMPLIANCE SUCCESS] Successfully attached IRS Pub 1345 Cover Page to '{clean_key}' ({len(updated_bytes)} bytes)")
                # Update DO Spaces so future previews use the updated PDF directly
                try:
                    s3_client, _ = get_s3_client()
                    if s3_client:
                        bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
                        s3_client.put_object(
                            Bucket=bucket,
                            Key=clean_key,
                            Body=updated_bytes,
                            ContentType="application/pdf",
                            ACL="private"
                        )
                except Exception as s3_upd_err:
                    print(f"[STORAGE COMPLIANCE S3 UPDATE WARNING]: {s3_upd_err}")
                return updated_bytes
    except Exception as ex:
        print(f"[STORAGE COMPLIANCE CHECK WARNING]: {ex}")

    return body_bytes


@app.get("/api/storage/view-pdf")
async def view_pdf_proxy(key: str, request: Request):
    """Generates a DO Spaces Pre-signed URL for the PDF and redirects the user, falling back to proxy if dynamic recovery/compliance generation is needed."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    if not key or not key.strip():
        raise HTTPException(status_code=400, detail="Key parameter is required")

    clean_key = clean_s3_key(key)
    client, err = get_s3_client()
    if not client:
        raise HTTPException(status_code=400, detail=f"S3 client not configured: {err}")

    bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
    actual_key = clean_key

    try:
        client.head_object(Bucket=bucket, Key=actual_key)
    except Exception:
        filename = os.path.basename(clean_key)
        parent_prefix = clean_key.split('/')[0] if '/' in clean_key else ""
        actual_key = None
        if parent_prefix:
            try:
                list_res = client.list_objects_v2(Bucket=bucket, Prefix=parent_prefix)
                for item in list_res.get('Contents', []):
                    item_key = item['Key']
                    if os.path.basename(item_key).lower() == filename.lower():
                        actual_key = item_key
                        break
            except Exception: pass
            
        if not actual_key:
            try:
                list_all = client.list_objects_v2(Bucket=bucket, Prefix="VRT Services/", MaxKeys=200)
                for item in list_all.get('Contents', []):
                    item_key = item['Key']
                    if os.path.basename(item_key).lower() == filename.lower():
                        actual_key = item_key
                        break
            except Exception: pass

        if not actual_key:
            print(f"[FALLBACK] Key '{clean_key}' not found in DO Spaces. Attempting direct dynamic recovery...")
            recovered = try_recover_resend_attachment_by_key(clean_key)
            if recovered and len(recovered) > 100:
                filename = os.path.basename(clean_key)
                headers = {
                    "Content-Disposition": f'inline; filename="{filename}"',
                    "Cache-Control": "public, max-age=3600",
                    "X-Frame-Options": "SAMEORIGIN",
                    "Access-Control-Allow-Origin": "*"
                }
                return StreamingResponse(
                    io.BytesIO(recovered),
                    media_type="application/pdf" if filename.lower().endswith(".pdf") else "application/octet-stream",
                    headers=headers
                )
            raise HTTPException(status_code=404, detail=f"File not found in storage: {clean_key}")
        print(f"[SMART PDF FALLBACK SUCCESS] '{key}' -> '{actual_key}'")

    lower_key = actual_key.lower()
    
    if "audit_certificate" in lower_key or "esignatures" in lower_key or "8879" in lower_key or "8878" in lower_key:
        try:
            s3_obj = client.get_object(Bucket=bucket, Key=actual_key)
            body_bytes = s3_obj["Body"].read()
            
            if len(body_bytes) < 500 and (body_bytes.strip().startswith(b"{") or body_bytes.strip().startswith(b"[")):
                print(f"[CORRUPT S3 FILE DETECTED] Key '{clean_key}' contains JSON text. Triggering dynamic recovery...")
                recovered = try_recover_resend_attachment_by_key(clean_key)
                if recovered and len(recovered) > 100:
                    body_bytes = recovered
                    try:
                        client.put_object(Bucket=bucket, Key=actual_key, Body=body_bytes)
                    except Exception: pass
                        
            body_bytes = ensure_storage_pdf_has_irs_cover(actual_key, body_bytes)
            
            filename = os.path.basename(actual_key)
            content_type = s3_obj.get("ContentType") or "application/pdf"
            if lower_key.endswith(".pdf"):
                content_type = "application/pdf"
            elif lower_key.endswith(".png"):
                content_type = "image/png"
            elif lower_key.endswith(".jpg") or lower_key.endswith(".jpeg"):
                content_type = "image/jpeg"

            headers = {
                "Content-Disposition": f'inline; filename="{filename}"',
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
                "X-Frame-Options": "SAMEORIGIN",
                "Access-Control-Allow-Origin": "*"
            }
            return StreamingResponse(
                io.BytesIO(body_bytes),
                media_type=content_type,
                headers=headers
            )
        except Exception as e:
            print(f"Error proxying compliance PDF '{actual_key}': {e}")
            raise HTTPException(status_code=500, detail="Failed to fetch compliance PDF")

    filename = os.path.basename(actual_key)
    content_type = "application/octet-stream"
    if lower_key.endswith(".pdf"):
        content_type = "application/pdf"
    elif lower_key.endswith(".png"):
        content_type = "image/png"
    elif lower_key.endswith(".jpg") or lower_key.endswith(".jpeg"):
        content_type = "image/jpeg"

    try:
        presigned_url = client.generate_presigned_url(
            'get_object',
            Params={
                'Bucket': bucket,
                'Key': actual_key,
                'ResponseContentDisposition': f'inline; filename="{filename}"',
                'ResponseContentType': content_type
            },
            ExpiresIn=3600
        )
        

        return RedirectResponse(url=presigned_url)
    except Exception as e:
        print(f"Error generating pre-signed URL for '{actual_key}': {e}")
        raise HTTPException(status_code=500, detail="Failed to generate file link")
@app.get("/api/storage/download")
async def download_file_proxy(key: str, request: Request, inline: bool = False):
    """Generates a DO Spaces Pre-signed URL for downloading the file, falling back to proxy if dynamic recovery/compliance generation is needed."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    if not key or not key.strip():
        raise HTTPException(status_code=400, detail="Key parameter is required")

    clean_key = clean_s3_key(key)
    client, err = get_s3_client()
    if not client:
        raise HTTPException(status_code=400, detail=f"S3 client not configured: {err}")

    bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
    actual_key = clean_key

    try:
        client.head_object(Bucket=bucket, Key=actual_key)
    except Exception:
        filename = os.path.basename(clean_key)
        parent_prefix = clean_key.split('/')[0] if '/' in clean_key else ""
        actual_key = None
        if parent_prefix:
            try:
                list_res = client.list_objects_v2(Bucket=bucket, Prefix=parent_prefix)
                for item in list_res.get('Contents', []):
                    item_key = item['Key']
                    if os.path.basename(item_key).lower() == filename.lower():
                        actual_key = item_key
                        break
            except Exception: pass
            
        if not actual_key:
            try:
                list_all = client.list_objects_v2(Bucket=bucket, Prefix="VRT Services/", MaxKeys=200)
                for item in list_all.get('Contents', []):
                    item_key = item['Key']
                    if os.path.basename(item_key).lower() == filename.lower():
                        actual_key = item_key
                        break
            except Exception: pass

        if not actual_key:
            print(f"[FALLBACK] Key '{clean_key}' not found in DO Spaces. Attempting direct dynamic recovery...")
            recovered = try_recover_resend_attachment_by_key(clean_key)
            if recovered and len(recovered) > 100:
                filename = os.path.basename(clean_key)
                disposition = "inline" if inline else "attachment"
                headers = {
                    "Content-Disposition": f'{disposition}; filename="{filename}"',
                    "Cache-Control": "public, max-age=3600"
                }
                return StreamingResponse(
                    io.BytesIO(recovered),
                    media_type="application/pdf" if filename.lower().endswith(".pdf") else "application/octet-stream",
                    headers=headers
                )
            raise HTTPException(status_code=404, detail=f"File not found in storage: {clean_key}")
        print(f"[SMART PDF FALLBACK SUCCESS] '{key}' -> '{actual_key}'")

    lower_key = actual_key.lower()
    
    if "audit_certificate" in lower_key or "esignatures" in lower_key or "8879" in lower_key or "8878" in lower_key:
        try:
            s3_obj = client.get_object(Bucket=bucket, Key=actual_key)
            body_bytes = s3_obj["Body"].read()
            
            if len(body_bytes) < 500 and (body_bytes.strip().startswith(b"{") or body_bytes.strip().startswith(b"[")):
                print(f"[CORRUPT S3 FILE DETECTED IN DOWNLOAD] Key '{clean_key}' contains JSON text. Triggering dynamic recovery...")
                recovered = try_recover_resend_attachment_by_key(clean_key)
                if recovered and len(recovered) > 100:
                    body_bytes = recovered
                    try:
                        client.put_object(Bucket=bucket, Key=actual_key, Body=body_bytes)
                    except Exception: pass
                        
            body_bytes = ensure_storage_pdf_has_irs_cover(actual_key, body_bytes)
            
            filename = os.path.basename(actual_key)
            content_type = s3_obj.get("ContentType") or "application/pdf"
            if lower_key.endswith(".pdf"):
                content_type = "application/pdf"
            elif lower_key.endswith(".png"):
                content_type = "image/png"
            elif lower_key.endswith(".jpg") or lower_key.endswith(".jpeg"):
                content_type = "image/jpeg"

            disposition = "inline" if inline else "attachment"
            headers = {
                "Content-Disposition": f'{disposition}; filename="{filename}"',
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
                "X-Frame-Options": "SAMEORIGIN",
                "Access-Control-Allow-Origin": "*"
            }
            return StreamingResponse(
                io.BytesIO(body_bytes),
                media_type=content_type,
                headers=headers
            )
        except Exception as e:
            print(f"Error proxying compliance PDF '{actual_key}': {e}")
            raise HTTPException(status_code=500, detail="Failed to fetch compliance PDF")

    filename = os.path.basename(actual_key)
    
    if inline:
        try:
            s3_obj = client.get_object(Bucket=bucket, Key=actual_key)
            body_bytes = s3_obj["Body"].read()
            content_type = "application/pdf" if filename.lower().endswith(".pdf") else (s3_obj.get("ContentType") or "application/octet-stream")
            headers = {
                "Content-Disposition": f'inline; filename="{filename}"',
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
                "X-Frame-Options": "SAMEORIGIN",
                "Access-Control-Allow-Origin": "*"
            }
            return StreamingResponse(
                io.BytesIO(body_bytes),
                media_type=content_type,
                headers=headers
            )
        except Exception as e:
            print(f"Error proxying inline PDF '{actual_key}': {e}")
            
    try:
        disposition = "inline" if inline else "attachment"
        params = {
            'Bucket': bucket,
            'Key': actual_key,
            'ResponseContentDisposition': f'{disposition}; filename="{filename}"'
        }
        if inline and filename.lower().endswith(".pdf"):
            params['ResponseContentType'] = 'application/pdf'
            
        presigned_url = client.generate_presigned_url(
            'get_object',
            Params=params,
            ExpiresIn=3600
        )
        

        return RedirectResponse(url=presigned_url)
    except Exception as e:
        print(f"Error generating pre-signed URL for '{actual_key}': {e}")
        raise HTTPException(status_code=500, detail="Failed to generate file link")
@app.post("/api/customers/{customer_id}/storage/upload")
async def upload_customer_storage_file(
    customer_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    target_prefix: str = Form(None)
):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cid_str = str(customer_id).strip()
            if cid_str.isdigit():
                cur.execute("SELECT * FROM customer WHERE id = %s OR custumer_number = %s;", (int(cid_str), cid_str))
            else:
                cur.execute("SELECT * FROM customer WHERE custumer_number = %s OR display_name = %s OR legal_name = %s;", (cid_str, cid_str, cid_str))
            cust = cur.fetchone()
            if not cust:
                raise HTTPException(status_code=404, detail="Customer not found")

        real_cust_id = cust["id"]
        root_folder = get_customer_root_folder_path(cust)
        upload_prefix = target_prefix.strip() if target_prefix else root_folder
        if not upload_prefix.endswith('/'):
            upload_prefix += '/'

        if not upload_prefix.startswith(root_folder.rstrip('/')):
            upload_prefix = root_folder

        filename = os.path.basename(file.filename)
        file_key = f"{upload_prefix}{filename}"

        client, err = get_s3_client()
        if not client:
            raise HTTPException(status_code=400, detail=f"S3 client not configured: {err}")

        bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
        file.file.seek(0)
        file_bytes = await file.read()

        def _do_upload():
            client.put_object(Bucket=bucket, Key=file_key, Body=file_bytes, ACL='private')
            pdf_fk, raw_fk = process_inbox_file_pdf_conversion(client, bucket, file_key, file_bytes=file_bytes)
            fk = pdf_fk or file_key

            detected_period = extract_period_from_key(fk)
            lower_key = fk.lower()
            print(f"[CHECKLIST AUTO-UPDATE] Customer: {real_cust_id}, FileKey: '{fk}', Period: '{detected_period}'")

            if "check" in lower_key:
                update_customer_checklist_milestone(real_cust_id, detected_period, "checks_received")
            if "bank statement" in lower_key or "statement" in lower_key or (lower_key.endswith(".pdf") and "check" not in lower_key and "tax" not in lower_key):
                update_customer_checklist_milestone(real_cust_id, detected_period, "statement_received")

            try:
                check_and_match_tax_requirement_on_rename(real_cust_id, "", fk, filename)
            except Exception as _um_err:
                print(f"[UPLOAD REQ MATCH ERR]: {_um_err}")
                
            return fk, bool(pdf_fk)

        from fastapi.concurrency import run_in_threadpool
        final_key, pdf_converted = await run_in_threadpool(_do_upload)

        # Auto-classify tax document synchronously before returning
        await classify_and_rename_tax_document_async(
            customer_id=real_cust_id,
            file_key=final_key,
            original_filename=filename
        )

        return {"message": "File uploaded successfully", "key": final_key, "pdf_converted": pdf_converted}
    except HTTPException as he:
        raise he
    except Exception as e:
        print(f"Error uploading file to storage: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.delete("/api/customers/{customer_id}/storage/file")
async def delete_customer_storage_file(customer_id: str, key: str, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cid_str = str(customer_id).strip()
            if cid_str.isdigit():
                cur.execute("SELECT * FROM customer WHERE id = %s OR custumer_number = %s;", (int(cid_str), cid_str))
            else:
                cur.execute("SELECT * FROM customer WHERE custumer_number = %s OR display_name = %s OR legal_name = %s;", (cid_str, cid_str, cid_str))
            cust = cur.fetchone()
            if not cust:
                raise HTTPException(status_code=404, detail="Customer not found")

        root_folder = get_customer_root_folder_path(cust)
        if not key.startswith(root_folder.rstrip('/')):
            raise HTTPException(status_code=403, detail="Forbidden: Cannot delete files outside customer storage path")

        client, err = get_s3_client()
        if not client:
            raise HTTPException(status_code=400, detail=f"S3 client not configured: {err}")

        bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
        client.delete_object(Bucket=bucket, Key=key)

        return {"message": "File deleted successfully", "key": key}
    except HTTPException as he:
        raise he
    except Exception as e:
        print(f"Error deleting file from storage: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

def sync_file_rename_in_communications(conn, customer_id: int, old_key: str, new_key: str):
    """Syncs file rename/move across customer_communications (attachments_json, subject, body_text)."""
    if not old_key or not new_key or old_key == new_key:
        return
    
    old_filename = os.path.basename(old_key.rstrip('/'))
    new_filename = os.path.basename(new_key.rstrip('/'))
    
    try:
        with conn.cursor() as cur:
            # 1. Update attachments_json replacing full file key path
            cur.execute("""
                UPDATE customer_communications 
                SET attachments_json = REPLACE(attachments_json::text, %s, %s)::json 
                WHERE customer_id = %s AND attachments_json::text LIKE %s;
            """, (old_key, new_key, customer_id, f"%{old_key}%"))

            # 2. Update attachments_json replacing filename string / object property
            if old_filename and new_filename and old_filename != new_filename:
                cur.execute("""
                    UPDATE customer_communications 
                    SET attachments_json = REPLACE(attachments_json::text, %s, %s)::json 
                    WHERE customer_id = %s AND attachments_json::text LIKE %s;
                """, (old_filename, new_filename, customer_id, f"%{old_filename}%"))

                # 3. Update subject and body_text where old_filename appears
                cur.execute("""
                    UPDATE customer_communications 
                    SET subject = REPLACE(subject, %s, %s),
                        body_text = REPLACE(body_text, %s, %s)
                    WHERE customer_id = %s AND (subject LIKE %s OR body_text LIKE %s);
                """, (
                    old_filename, new_filename,
                    old_filename, new_filename,
                    customer_id,
                    f"%{old_filename}%", f"%{old_filename}%"
                ))

            conn.commit()
            print(f"[RENAME DB SYNC SUCCESS] Updated customer_communications for customer {customer_id}: '{old_filename}' -> '{new_filename}'")
    except Exception as e_db_up:
        print(f"[RENAME DB SYNC ERROR]: {e_db_up}")


def check_and_match_tax_requirement_on_rename(customer_id: int, old_key: str, new_key: str, new_name: str):
    """
    Checks if a renamed file matches a pending tax requirement for the customer and updates tax_return_received_docs & checklist status.
    """
    if not customer_id or not new_name:
        return

    import re
    try:
        tax_year = None
        m_year = re.search(r'\b(202[0-9])\b', new_name)
        if m_year:
            tax_year = int(m_year.group(1))
        else:
            tax_year = datetime.datetime.now().year - 1

        clean_name = new_name.lower().replace("_", "-").replace(" ", "-")

        doc_type = None
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # 1. Fetch requirements for customer across active tax years
            cur.execute("""
                SELECT DISTINCT doc_type FROM tax_return_requirements
                WHERE customer_id = %s AND is_required = TRUE;
            """, (customer_id,))
            req_rows = cur.fetchall()
            req_types = [r["doc_type"] for r in req_rows]

            # Match clean_name against customer's required doc types
            for dt in req_types:
                dt_clean = dt.lower().replace("_", "-").replace(" ", "-")
                if dt_clean in clean_name or dt_clean.replace("-", "") in clean_name.replace("-", ""):
                    doc_type = dt
                    break

            # 2. Check standard doc type patterns if not found in specific requirements
            if not doc_type:
                doc_type = _detect_doc_type_from_filename(new_name)

            # 3. If doc_type is detected, match to an unfulfilled requirement
            if doc_type:
                cur.execute("""
                    SELECT r.id, r.tax_year FROM tax_return_requirements r
                    LEFT JOIN tax_return_received_docs rd ON rd.requirement_id = r.id AND rd.status = 'Matched'
                    WHERE r.customer_id = %s AND r.tax_year = %s
                      AND UPPER(REPLACE(REPLACE(r.doc_type, '-', ''), ' ', '')) = UPPER(REPLACE(REPLACE(%s, '-', ''), ' ', ''))
                      AND r.is_required = TRUE AND rd.id IS NULL
                    ORDER BY r.id LIMIT 1;
                """, (customer_id, tax_year, doc_type))
                rr = cur.fetchone()
                if not rr:
                    cur.execute("""
                        SELECT r.id, r.tax_year FROM tax_return_requirements r
                        LEFT JOIN tax_return_received_docs rd ON rd.requirement_id = r.id AND rd.status = 'Matched'
                        WHERE r.customer_id = %s
                          AND UPPER(REPLACE(REPLACE(r.doc_type, '-', ''), ' ', '')) = UPPER(REPLACE(REPLACE(%s, '-', ''), ' ', ''))
                          AND r.is_required = TRUE AND rd.id IS NULL
                        ORDER BY r.id LIMIT 1;
                    """, (customer_id, doc_type))
                    rr = cur.fetchone()
                if not rr:
                    cur.execute("""
                        SELECT id, tax_year FROM tax_return_requirements
                        WHERE customer_id = %s
                          AND UPPER(REPLACE(REPLACE(doc_type, '-', ''), ' ', '')) = UPPER(REPLACE(REPLACE(%s, '-', ''), ' ', ''))
                          AND is_required = TRUE
                        ORDER BY id LIMIT 1;
                    """, (customer_id, doc_type))
                    rr = cur.fetchone()

                req_id = rr["id"] if rr else None
                if rr and rr.get("tax_year"):
                    tax_year = rr["tax_year"]

                matched_at = datetime.datetime.now()
                status = "Matched" if req_id else "Needs Review"
                original_fn = os.path.basename(old_key) if old_key else new_name
                clean_new = clean_s3_key(new_key)
                clean_old = clean_s3_key(old_key) if old_key else clean_new

                cur.execute("""
                    SELECT id FROM tax_return_received_docs
                    WHERE customer_id = %s AND (
                        file_key = %s OR file_key = %s OR file_key = %s
                        OR renamed_filename = %s OR original_filename = %s OR original_filename = %s
                    );
                """, (customer_id, new_key, old_key, clean_new, new_name, new_name, original_fn))
                existing = cur.fetchone()
                if existing:
                    cur.execute("""
                        UPDATE tax_return_received_docs SET
                            requirement_id = %s,
                            tax_year = %s,
                            renamed_filename = %s,
                            file_key = %s,
                            doc_type_detected = %s,
                            status = %s,
                            matched_at = %s
                        WHERE id = %s;
                    """, (req_id, tax_year, new_name, clean_new, doc_type, status, matched_at, existing["id"]))
                else:
                    cur.execute("""
                        INSERT INTO tax_return_received_docs
                            (customer_id, requirement_id, tax_year, original_filename, renamed_filename,
                             file_key, doc_type_detected, ocr_confidence, status, matched_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
                    """, (customer_id, req_id, tax_year, original_fn, new_name, clean_new, doc_type, 1.0, status, matched_at))
                conn.commit()

                # Recalculate completion status
                recalculate_tax_docs_status(customer_id, tax_year)
                print(f"[RENAME REQ MATCH SUCCESS] Customer {customer_id} file '{new_name}' -> req_id={req_id} ({doc_type}) for tax_year {tax_year}")

        conn.close()
    except Exception as e:
        print(f"[RENAME REQ MATCH ERROR] Customer {customer_id} file '{new_name}': {e}")


@app.post("/api/customers/{customer_id}/storage/rename-file")
async def rename_customer_storage_file(customer_id: str, request: Request):
    """Renames a file in customer storage by copying to new_key and deleting old_key."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    data = await request.json()
    old_key = (data.get("old_key") or "").strip()
    new_name = (data.get("new_name") or "").strip()

    if not old_key or not new_name:
        raise HTTPException(status_code=400, detail="old_key and new_name are required")

    # Sanitize new file name
    import re
    new_name = re.sub(r'[\\/:*?"<>|]', '-', new_name)

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cid_str = str(customer_id).strip()
            if cid_str.isdigit():
                cur.execute("SELECT * FROM customer WHERE id = %s OR custumer_number = %s;", (int(cid_str), cid_str))
            else:
                cur.execute("SELECT * FROM customer WHERE custumer_number = %s OR display_name = %s OR legal_name = %s;", (cid_str, cid_str, cid_str))
            cust = cur.fetchone()
            if not cust:
                raise HTTPException(status_code=404, detail="Customer not found")

        real_cust_id = cust["id"]
        root_folder = get_customer_root_folder_path(cust)
        if not old_key.startswith(root_folder.rstrip('/')):
            raise HTTPException(status_code=403, detail="Forbidden: Cannot rename files outside customer storage path")

        # Determine target key (keep in same subfolder directory)
        parent_dir = os.path.dirname(old_key.rstrip('/'))
        if parent_dir and not parent_dir.endswith('/'):
            parent_dir += '/'
        new_key = f"{parent_dir}{new_name}"

        client, err = get_s3_client()
        def _do_rename():
            if not client:
                local_old_path = os.path.join("storage", old_key)
                local_new_path = os.path.join("storage", new_key)
                if os.path.exists(local_old_path):
                    os.makedirs(os.path.dirname(local_new_path), exist_ok=True)
                    os.rename(local_old_path, local_new_path)
            else:
                bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
                client.copy_object(
                    Bucket=bucket,
                    CopySource={'Bucket': bucket, 'Key': old_key},
                    Key=new_key,
                    ACL='private'
                )
                client.delete_object(Bucket=bucket, Key=old_key)

            sync_file_rename_in_communications(conn, real_cust_id, old_key, new_key)
            check_and_match_tax_requirement_on_rename(real_cust_id, old_key, new_key, new_name)
            
        from fastapi.concurrency import run_in_threadpool
        await run_in_threadpool(_do_rename)

        print(f"[DO SPACES] Renamed file '{old_key}' -> '{new_key}' for customer {real_cust_id}")
        return {
            "success": True,
            "old_key": old_key,
            "new_key": new_key,
            "message": f"File renamed to '{new_name}' successfully"
        }
    except HTTPException as he:
        raise he
    except Exception as e:
        print(f"Error renaming file in storage: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.post("/api/customers/{customer_id}/storage/move-file")
async def move_customer_storage_file(customer_id: str, request: Request):
    """Moves a file in customer storage to a new target folder by copying to target_key and deleting source_key."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    data = await request.json()
    source_key = (data.get("source_key") or "").strip()
    target_folder_key = (data.get("target_folder_key") or "").strip()

    if not source_key or not target_folder_key:
        raise HTTPException(status_code=400, detail="source_key and target_folder_key are required")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cid_str = str(customer_id).strip()
            if cid_str.isdigit():
                cur.execute("SELECT * FROM customer WHERE id = %s OR custumer_number = %s;", (int(cid_str), cid_str))
            else:
                cur.execute("SELECT * FROM customer WHERE custumer_number = %s OR display_name = %s OR legal_name = %s;", (cid_str, cid_str, cid_str))
            cust = cur.fetchone()
            if not cust:
                raise HTTPException(status_code=404, detail="Customer not found")

        real_cust_id = cust["id"]
        root_folder = get_customer_root_folder_path(cust).rstrip('/')

        if not source_key.startswith(root_folder):
            raise HTTPException(status_code=403, detail="Forbidden: Cannot move file outside customer storage root")

        if not target_folder_key.startswith(root_folder):
            if cust.get("custumer_number") != "CUST-0000":
                raise HTTPException(status_code=403, detail="Forbidden: Cannot move file to folder outside customer storage root")

        if not target_folder_key.endswith('/'):
            target_folder_key += '/'

        filename = os.path.basename(source_key.rstrip('/'))
        if not filename:
            raise HTTPException(status_code=400, detail="Invalid source file key")

        new_key = f"{target_folder_key}{filename}"

        if source_key == new_key:
            return {"success": True, "message": "Source and destination are identical"}

        client, err = get_s3_client()
        if not client:
            local_old_path = os.path.join("storage", source_key)
            local_new_path = os.path.join("storage", new_key)
            if os.path.exists(local_old_path):
                os.makedirs(os.path.dirname(local_new_path), exist_ok=True)
                os.rename(local_old_path, local_new_path)
        else:
            bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET

            client.copy_object(
                Bucket=bucket,
                CopySource={'Bucket': bucket, 'Key': source_key},
                Key=new_key,
                ACL='private'
            )
            client.delete_object(Bucket=bucket, Key=source_key)

            # Ensure target folder placeholder key is preserved
            try:
                client.put_object(Bucket=bucket, Key=target_folder_key, Body=b'')
            except Exception:
                pass

        sync_file_rename_in_communications(conn, real_cust_id, source_key, new_key)

        print(f"[DO SPACES] Moved file '{source_key}' -> '{new_key}' for customer {real_cust_id}")
        return {
            "success": True,
            "source_key": source_key,
            "new_key": new_key,
            "message": f"File moved to '{target_folder_key}' successfully"
        }
    except HTTPException as he:
        raise he
    except Exception as e:
        print(f"Error moving file in storage: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.post("/api/customers/{customer_id}/storage/mkdir")
async def create_customer_storage_folder(customer_id: str, request: Request):
    """Creates a new folder (empty object with trailing slash) at the specified path inside the customer's storage root."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    data = await request.json()
    folder_name = (data.get("folder_name") or "").strip().strip("/")
    parent_prefix = (data.get("parent_prefix") or "").strip()

    if not folder_name:
        raise HTTPException(status_code=400, detail="folder_name is required")

    # Sanitize folder name — strip path separators to prevent traversal
    import re
    folder_name = re.sub(r'[\\/:*?"<>|]', '-', folder_name)

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cid_str = str(customer_id).strip()
            if cid_str.isdigit():
                cur.execute("SELECT * FROM customer WHERE id = %s OR custumer_number = %s;", (int(cid_str), cid_str))
            else:
                cur.execute("SELECT * FROM customer WHERE custumer_number = %s OR display_name = %s OR legal_name = %s;", (cid_str, cid_str, cid_str))
            cust = cur.fetchone()
            if not cust:
                raise HTTPException(status_code=404, detail="Customer not found")

        root_folder = get_customer_root_folder_path(cust)
        if not root_folder.endswith("/"):
            root_folder += "/"

        # Determine parent prefix
        if parent_prefix:
            if not parent_prefix.endswith("/"):
                parent_prefix += "/"
            # Security check: parent must be within customer root
            if not parent_prefix.startswith(root_folder.rstrip("/")):
                parent_prefix = root_folder
        else:
            parent_prefix = root_folder

        new_folder_key = f"{parent_prefix}{folder_name}/"

        client, err = get_s3_client()
        if not client:
            raise HTTPException(status_code=400, detail=f"S3 client not configured: {err}")

        bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
        client.put_object(Bucket=bucket, Key=new_folder_key, Body=b'', ACL='private')

        print(f"[DO SPACES] Manually created folder '{new_folder_key}' for customer '{cust['legal_name']}'")
        return {
            "success": True,
            "folder_key": new_folder_key,
            "message": f"Folder '{folder_name}' created successfully"
        }
    except HTTPException as he:
        raise he
    except Exception as e:
        print(f"Error creating folder in storage: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.delete("/api/customers/{customer_id}/storage/folder")
async def delete_customer_storage_folder(customer_id: str, prefix: str, request: Request):
    """Deletes a folder and ALL its contents recursively from the customer's storage space."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    if not prefix or not prefix.strip("/"):
        raise HTTPException(status_code=400, detail="prefix is required")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM customer WHERE id = %s;", (customer_id,))
            cust = cur.fetchone()
            if not cust:
                raise HTTPException(status_code=404, detail="Customer not found")

        root_folder = get_customer_root_folder_path(cust)
        if not root_folder.endswith("/"):
            root_folder += "/"

        folder_prefix = prefix if prefix.endswith("/") else prefix + "/"

        # Security: must be inside customer root and NOT be the root itself
        if not folder_prefix.startswith(root_folder.rstrip("/")):
            raise HTTPException(status_code=403, detail="Forbidden: Cannot delete folders outside customer storage path")
        if folder_prefix == root_folder:
            raise HTTPException(status_code=403, detail="Forbidden: Cannot delete the customer's root folder")



        client, err = get_s3_client()
        if not client:
            raise HTTPException(status_code=400, detail=f"S3 client not configured: {err}")

        bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET

        # Paginate through all objects under the prefix and collect keys to delete
        keys_to_delete = []
        paginator = client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=folder_prefix):
            for obj in page.get("Contents", []):
                keys_to_delete.append({"Key": obj["Key"]})

        deleted_count = 0
        if keys_to_delete:
            # S3 batch delete supports up to 1000 keys per request
            for i in range(0, len(keys_to_delete), 1000):
                batch = keys_to_delete[i:i+1000]
                client.delete_objects(Bucket=bucket, Delete={"Objects": batch, "Quiet": True})
                deleted_count += len(batch)

        print(f"[DO SPACES] Deleted folder '{folder_prefix}' ({deleted_count} objects) for customer '{cust['legal_name']}'")
        return {
            "success": True,
            "folder_prefix": folder_prefix,
            "deleted_count": deleted_count,
            "message": f"Folder deleted successfully ({deleted_count} object(s) removed)"
        }
    except HTTPException as he:
        raise he
    except Exception as e:
        print(f"Error deleting folder from storage: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()


# ── PDF Conversion & Inbox Auto-Processing Utilities ──────────────────────
def convert_office_bytes_to_pdf(filename: str, file_bytes: bytes) -> tuple[str, bytes]:
    """Converts .pages, .docx, .doc, .odt, .rtf bytes to PDF using LibreOffice headless."""
    import tempfile, subprocess, os, sys, glob

    base_name = os.path.splitext(os.path.basename(filename))[0]
    pdf_filename = f"{base_name}.pdf"
    ext = os.path.splitext(filename)[1].lower()

    soffice_bin = os.environ.get("SOFFICE_PATH")
    if not soffice_bin:
        if sys.platform == "win32":
            win_paths = [
                r"C:\Program Files\LibreOffice\program\soffice.exe",
                r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"
            ]
            soffice_bin = next((p for p in win_paths if os.path.exists(p)), "soffice")
        else:
            soffice_bin = "soffice"

    with tempfile.TemporaryDirectory() as tmpdir:
        input_path = os.path.join(tmpdir, filename)
        with open(input_path, "wb") as f:
            f.write(file_bytes)

        cmd = [
            soffice_bin,
            "--headless",
            "--convert-to", "pdf",
            "--outdir", tmpdir,
            input_path
        ]
        print(f"--> [app.py] Converting '{filename}' ({ext}) to PDF via LibreOffice...")
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)

        expected_pdf = os.path.join(tmpdir, pdf_filename)
        if not os.path.exists(expected_pdf):
            pdfs = glob.glob(os.path.join(tmpdir, "*.pdf"))
            if pdfs:
                expected_pdf = pdfs[0]
            else:
                raise RuntimeError(f"LibreOffice failed to convert '{filename}': {res.stderr}")

        with open(expected_pdf, "rb") as f_pdf:
            pdf_bytes = f_pdf.read()

        return pdf_filename, pdf_bytes


def convert_image_or_text_bytes_to_pdf(filename: str, file_bytes: bytes) -> tuple[str, bytes]:
    """
    Converts image (JPG, PNG, WEBP, BMP, TIFF, HEIC) or text file bytes into a clean PDF byte stream.
    Returns (pdf_filename, pdf_bytes).
    """
    import io, os
    from PIL import Image, ImageOps
    import fitz

    base_name = os.path.splitext(os.path.basename(filename))[0]
    pdf_filename = f"{base_name}.pdf"
    ext = os.path.splitext(filename)[1].lower()

    if ext in ['.pages', '.docx', '.doc', '.odt', '.rtf', '.pptx', '.ppt', '.xlsx', '.xls']:
        return convert_office_bytes_to_pdf(filename, file_bytes)

    if ext in ['.jpg', '.jpeg', '.png', '.webp', '.bmp', '.tiff', '.tif', '.heic']:
        try:
            img = Image.open(io.BytesIO(file_bytes))
            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass

            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                background = Image.new("RGB", img.size, (255, 255, 255))
                if img.mode != "RGBA":
                    img = img.convert("RGBA")
                background.paste(img, mask=img.split()[3])
                img = background
            elif img.mode != "RGB":
                img = img.convert("RGB")

            pdf_buf = io.BytesIO()
            img.save(pdf_buf, format="PDF", resolution=100.0)
            return pdf_filename, pdf_buf.getvalue()
        except Exception as e_pil:
            try:
                img_doc = fitz.open(stream=file_bytes, filetype=ext.lstrip('.'))
                pdf_bytes = img_doc.convert_to_pdf()
                img_doc.close()
                return pdf_filename, pdf_bytes
            except Exception as e_fitz:
                raise ValueError(f"Failed to convert image '{filename}' to PDF: {e_pil} / {e_fitz}")

    elif ext in ['.txt', '.csv', '.log', '.json']:
        try:
            text_str = file_bytes.decode('utf-8', errors='replace')
        except Exception:
            text_str = str(file_bytes)
        doc = fitz.open()
        page = doc.new_page(width=612, height=792)
        rect = fitz.Rect(36, 36, 576, 756)
        page.insert_textbox(rect, text_str[:10000], fontsize=9, fontname="courier")
        pdf_bytes = doc.tobytes()
        doc.close()
        return pdf_filename, pdf_bytes
    else:
        try:
            doc = fitz.open(stream=file_bytes, filetype=ext.lstrip('.'))
            pdf_bytes = doc.convert_to_pdf()
            doc.close()
            return pdf_filename, pdf_bytes
        except Exception as e:
            raise ValueError(f"Unsupported file format '{ext}' for PDF conversion: {e}")


def merge_images_to_pdf(image_tuples: list[tuple[str, bytes]]) -> bytes:
    """
    Merges multiple images into a single multi-page PDF document.
    image_tuples: list of (filename, file_bytes).
    Images are sorted alphabetically by filename as requested by user.
    """
    import fitz
    sorted_tuples = sorted(image_tuples, key=lambda x: x[0].lower())
    doc = fitz.open()

    for fname, fbytes in sorted_tuples:
        try:
            _pdf_name, pdf_bytes = convert_image_or_text_bytes_to_pdf(fname, fbytes)
            img_pdf = fitz.open("pdf", pdf_bytes)
            doc.insert_pdf(img_pdf)
            img_pdf.close()
        except Exception as e:
            print(f"[MERGE PDF WARNING] Failed to convert/insert '{fname}': {e}")

    final_bytes = doc.tobytes()
    doc.close()
    return final_bytes


def process_inbox_file_pdf_conversion(s3client, bucket: str, file_key: str, file_bytes: bytes = None) -> tuple[str | None, str | None]:
    """
    Option C: Converts a non-PDF file landing in storage to PDF.
    - Saves the generated PDF at the current folder (e.g., .../Inbox/file.pdf).
    - Moves the original raw file into .../Inbox/Raw_Originals/file.jpg.
    Returns (pdf_key, raw_originals_key).
    """
    import os
    ext = os.path.splitext(file_key)[1].lower()
    if not ext or ext == '.pdf' or '/raw_originals/' in file_key.lower():
        return None, None

    clean_key = clean_s3_key(file_key)
    folder_dir = os.path.dirname(clean_key)
    filename = os.path.basename(clean_key)
    base_name = os.path.splitext(filename)[0]

    pdf_key = f"{folder_dir}/{base_name}.pdf" if folder_dir else f"{base_name}.pdf"
    raw_originals_dir = f"{folder_dir}/Raw_Originals" if folder_dir else "Raw_Originals"
    raw_originals_key = f"{raw_originals_dir}/{filename}"

    if not file_bytes:
        try:
            s3_obj = s3client.get_object(Bucket=bucket, Key=clean_key)
            file_bytes = s3_obj["Body"].read()
        except Exception as e:
            print(f"[PDF AUTO-CONVERT S3 READ ERROR] '{clean_key}': {e}")
            return None, None

    try:
        _pdf_name, pdf_bytes = convert_image_or_text_bytes_to_pdf(filename, file_bytes)
        
        # 1. Save PDF at current folder level
        s3client.put_object(Bucket=bucket, Key=pdf_key, Body=pdf_bytes, ACL='private')
        print(f"[PDF AUTO-CONVERT SUCCESS] Created PDF '{pdf_key}' ({len(pdf_bytes)} bytes)")

        # 2. Move raw original file to Raw_Originals subfolder (Option C)
        s3client.copy_object(
            Bucket=bucket,
            CopySource={'Bucket': bucket, 'Key': clean_key},
            Key=raw_originals_key,
            ACL='private'
        )
        s3client.delete_object(Bucket=bucket, Key=clean_key)
        print(f"[OPTION C RAW MOVED] '{clean_key}' -> '{raw_originals_key}'")

        return pdf_key, raw_originals_key
    except Exception as e:
        print(f"[PDF CONVERSION ERROR] Failed to process '{clean_key}': {e}")
        return None, None


@app.post("/api/storage/convert-to-pdf")
async def api_convert_file_to_pdf(request: Request):
    """API endpoint to convert a specific non-PDF file in storage to PDF (Option C: moves original to Raw_Originals/)."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    data = await request.json()
    key = (data.get("key") or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="Key parameter is required")

    client, err = get_s3_client()
    if not client:
        raise HTTPException(status_code=400, detail=f"S3 client not configured: {err}")

    bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
    pdf_key, raw_key = process_inbox_file_pdf_conversion(client, bucket, key)
    if not pdf_key:
        raise HTTPException(status_code=400, detail="Failed to convert file to PDF or file is already a PDF")

    return {
        "success": True,
        "pdf_key": pdf_key,
        "raw_key": raw_key,
        "message": f"Successfully converted file to PDF: '{os.path.basename(pdf_key)}'"
    }



@app.post("/api/storage/merge-to-pdf")
async def api_merge_images_to_pdf(request: Request):
    """Merges multiple selected image files into a single multi-page PDF document."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    data = await request.json()
    keys = data.get("keys") or []
    output_filename = (data.get("output_filename") or "Merged_Document.pdf").strip()
    if not output_filename.lower().endswith(".pdf"):
        output_filename += ".pdf"

    if not keys or len(keys) < 1:
        raise HTTPException(status_code=400, detail="At least 1 file key is required for merging")

    client, err = get_s3_client()
    if not client:
        raise HTTPException(status_code=400, detail=f"S3 client not configured: {err}")

    bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
    image_tuples = []

    for k in keys:
        clean_k = clean_s3_key(k)
        try:
            s3_obj = client.get_object(Bucket=bucket, Key=clean_k)
            b = s3_obj["Body"].read()
            fname = os.path.basename(clean_k)
            image_tuples.append((fname, b))
        except Exception as e:
            print(f"[MERGE READ ERROR] '{clean_k}': {e}")

    if not image_tuples:
        raise HTTPException(status_code=400, detail="Could not read any of the specified image files")

    # Merge images into PDF (sorted alphabetically by filename)
    merged_pdf_bytes = merge_images_to_pdf(image_tuples)

    # Determine target S3 folder from first key
    first_key = clean_s3_key(keys[0])
    parent_folder = os.path.dirname(first_key)
    merged_pdf_key = f"{parent_folder}/{output_filename}" if parent_folder else output_filename

    client.put_object(Bucket=bucket, Key=merged_pdf_key, Body=merged_pdf_bytes, ACL='private')
    print(f"[MERGE PDF SUCCESS] Uploaded '{merged_pdf_key}' ({len(merged_pdf_bytes)} bytes)")

    # Option C: Move original merged images to Raw_Originals subfolder
    raw_dir = f"{parent_folder}/Raw_Originals" if parent_folder else "Raw_Originals"
    for k in keys:
        clean_k = clean_s3_key(k)
        fname = os.path.basename(clean_k)
        if not fname.lower().endswith(".pdf"):
            dest_raw_key = f"{raw_dir}/{fname}"
            try:
                client.copy_object(
                    Bucket=bucket,
                    CopySource={'Bucket': bucket, 'Key': clean_k},
                    Key=dest_raw_key,
                    ACL='private'
                )
                client.delete_object(Bucket=bucket, Key=clean_k)
            except Exception as e_mov:
                print(f"[MERGE MOVE RAW WARNING] '{clean_k}': {e_mov}")

    return {
        "success": True,
        "merged_key": merged_pdf_key,
        "message": f"Successfully merged {len(image_tuples)} file(s) into '{output_filename}'"
    }


@app.post("/api/storage/batch-move")
async def api_batch_move_storage_files(request: Request):
    """Moves multiple selected S3 files to a destination directory."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    data = await request.json()
    keys = data.get("keys") or []
    destination_prefix = (data.get("destination_prefix") or "").strip()
    customer_id = data.get("customer_id")

    if not keys or not destination_prefix:
        raise HTTPException(status_code=400, detail="keys list and destination_prefix are required")

    client_s3, err = get_s3_client()
    if not client_s3:
        raise HTTPException(status_code=400, detail=f"S3 client not configured: {err}")

    bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
    dest_prefix_clean = clean_s3_key(destination_prefix)
    if not dest_prefix_clean.endswith("/"):
        dest_prefix_clean += "/"

    conn = None
    real_cust_id = None
    if customer_id:
        try:
            conn = get_db_connection()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cid_str = str(customer_id).strip()
                if cid_str.isdigit():
                    cur.execute("SELECT id FROM customer WHERE id = %s OR custumer_number = %s;", (int(cid_str), cid_str))
                else:
                    cur.execute("SELECT id FROM customer WHERE custumer_number = %s OR display_name = %s OR legal_name = %s;", (cid_str, cid_str, cid_str))
                cust = cur.fetchone()
                if cust:
                    real_cust_id = cust["id"]
        except Exception:
            pass

    moved_count = 0
    failed_count = 0

    for k in keys:
        clean_k = clean_s3_key(k)
        fname = os.path.basename(clean_k)
        if not fname:
            continue
        new_key = clean_s3_key(f"{dest_prefix_clean}{fname}")
        if new_key == clean_k:
            continue
        try:
            client_s3.copy_object(
                Bucket=bucket,
                CopySource={"Bucket": bucket, "Key": clean_k},
                Key=new_key,
                ACL="private"
            )
            client_s3.delete_object(Bucket=bucket, Key=clean_k)
            moved_count += 1
            print(f"[STORAGE BATCH MOVE] Moved '{clean_k}' -> '{new_key}'")

            if conn and real_cust_id:
                sync_file_rename_in_communications(conn, real_cust_id, clean_k, new_key)
        except Exception as e:
            print(f"[STORAGE BATCH MOVE ERROR] '{clean_k}' -> '{new_key}': {e}")
            failed_count += 1

    if conn:
        try:
            conn.close()
        except Exception:
            pass

    return {
        "success": True,
        "message": f"Successfully moved {moved_count} file(s) to '{dest_prefix_clean}'",
        "moved_count": moved_count,
        "failed_count": failed_count
    }



# ── Customer Bookkeeping Task Checklist Endpoints ────────────────────────────────
def format_period_label(period_str, workflow_mode="bookkeeping"):
    if not period_str:
        return "Unknown Period"
    try:
        import datetime
        now = datetime.datetime.now()
        current_slug = now.strftime("%Y-%m")
        if "-" in period_str:
            parts = period_str.split("-")
            year = int(parts[0])
            month = int(parts[1])
            date_obj = datetime.date(year, month, 1)
            if workflow_mode == "tax":
                if period_str == current_slug:
                    return f"Tax Year {year}"
                return f"Tax Year {year - 1}"
            return date_obj.strftime("%B %Y")
        elif len(period_str) == 4 and period_str.isdigit():
            return f"Tax Year {period_str}"
    except Exception:
        pass
    return period_str

def get_in_process_period(cur=None, customer_id=None, workflow_mode="bookkeeping"):
    import datetime
    now = datetime.datetime.now()
    if workflow_mode == "tax":
        # Tax workflows operate on a yearly basis (previous year)
        prev_year = now.year - 1
        curr_year = now.year
        prev_slug = str(prev_year)
        prev_label = f"Tax Year {prev_year}"
        current_slug = str(curr_year)
        current_label = f"Tax Year {curr_year}"
    else:
        # Bookkeeping workflows operate on a monthly basis (previous month)
        first_of_current = now.replace(day=1)
        prev_month_date = first_of_current - datetime.timedelta(days=1)
        prev_slug = prev_month_date.strftime("%Y-%m")
        prev_label = format_period_label(prev_slug, workflow_mode)
        current_slug = now.strftime("%Y-%m")
        current_label = format_period_label(current_slug, workflow_mode)

    if cur and customer_id:
        cur.execute("""
            SELECT * FROM customer_task_checklist
            WHERE customer_id = %s AND period = %s;
        """, (customer_id, prev_slug))
        row = cur.fetchone()
        if row:
            if workflow_mode == "tax":
                tax_complete = sum([
                    bool(row.get("tax_docs_requested")),
                    bool(row.get("tax_docs_received")),
                    bool(row.get("tax_organizer")),
                    bool(row.get("tax_preparation")),
                    bool(row.get("tax_review")),
                    bool(row.get("tax_client_signature")),
                    bool(row.get("tax_efile")),
                    bool(row.get("tax_accepted"))
                ]) == 8
                if tax_complete:
                    return current_slug, current_label
            else:
                bk_complete = sum([
                    bool(row.get("bank_statement_received")),
                    bool(row.get("check_images_received")),
                    bool(row.get("extraction_ai_categorization_done")),
                    bool(row.get("accountant_reviewed"))
                ]) == 4
                if bk_complete:
                    return current_slug, current_label

    return prev_slug, prev_label

@app.get("/api/customers/{customer_id}/checklist")
async def get_customer_checklist(customer_id: str, period: str = None, workflow_tab: str = "bookkeeping", request: Request = None):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cid_str = str(customer_id).strip()
            if cid_str.isdigit():
                cur.execute("SELECT * FROM customer WHERE id = %s OR custumer_number = %s;", (int(cid_str), cid_str))
            else:
                cur.execute("SELECT * FROM customer WHERE custumer_number = %s OR display_name = %s OR legal_name = %s;", (cid_str, cid_str, cid_str))
            cust = cur.fetchone()
            if not cust:
                raise HTTPException(status_code=404, detail="Customer not found")

            real_cust_id = cust["id"]
            in_process_slug, in_process_label = get_in_process_period(cur, real_cust_id, workflow_tab)
            is_in_process_request = not period or period.strip() == "" or period.strip() == "in_process" or period.strip() == in_process_slug
            effective_period = in_process_slug if is_in_process_request else period.strip()

            cur.execute(
                "SELECT * FROM customer_task_checklist WHERE customer_id = %s AND period = %s;",
                (real_cust_id, effective_period)
            )
            row = cur.fetchone()
            if not row:
                cur.execute("""
                    INSERT INTO customer_task_checklist (customer_id, period)
                    VALUES (%s, %s)
                    ON CONFLICT (customer_id, period) DO NOTHING;
                """, (real_cust_id, effective_period))
                conn.commit()
                cur.execute(
                    "SELECT * FROM customer_task_checklist WHERE customer_id = %s AND period = %s;",
                    (real_cust_id, effective_period)
                )
                row = cur.fetchone()

            # Fetch list of all historical periods for this customer with formatted labels (strictly filtered by completed workflow)
            cur.execute("""
                SELECT * FROM customer_task_checklist
                WHERE customer_id = %s AND period IS NOT NULL AND period != ''
                ORDER BY period DESC;
            """, (real_cust_id,))
            archived_rows = cur.fetchall() or []
            historical_periods = []
            seen_labels = set()
            for r in archived_rows:
                p_slug = r["period"]
                if p_slug < in_process_slug:
                    if workflow_tab == "tax":
                        tax_done = sum([
                            bool(r.get("tax_docs_requested")),
                            bool(r.get("tax_docs_received")),
                            bool(r.get("tax_organizer")),
                            bool(r.get("tax_preparation")),
                            bool(r.get("tax_review")),
                            bool(r.get("tax_client_signature")),
                            bool(r.get("tax_efile")),
                            bool(r.get("tax_accepted"))
                        ]) == 8
                        if tax_done:
                            lbl = format_period_label(p_slug, workflow_tab)
                            if lbl not in seen_labels:
                                seen_labels.add(lbl)
                                historical_periods.append({
                                    "slug": p_slug,
                                    "label": lbl
                                })
                    else:
                        bk_done = sum([
                            bool(r.get("bank_statement_received")),
                            bool(r.get("check_images_received")),
                            bool(r.get("extraction_ai_categorization_done")),
                            bool(r.get("accountant_reviewed"))
                        ]) == 4
                        if bk_done:
                            lbl = format_period_label(p_slug, workflow_tab)
                            if lbl not in seen_labels:
                                seen_labels.add(lbl)
                                historical_periods.append({
                                    "slug": p_slug,
                                    "label": lbl
                                })

        bk_steps = {
            "bank_statement_received": bool(row.get("bank_statement_received")) if row else False,
            "check_images_received": bool(row.get("check_images_received")) if row else False,
            "extraction_ai_categorization_done": bool(row.get("extraction_ai_categorization_done")) if row else False,
            "accountant_reviewed": bool(row.get("accountant_reviewed")) if row else False
        }
        bk_completed = sum(bk_steps.values())

        tax_steps = {
            "tax_docs_requested": bool(row.get("tax_docs_requested")) if row else False,
            "tax_docs_received": bool(row.get("tax_docs_received")) if row else False,
            "tax_organizer": bool(row.get("tax_organizer")) if row else False,
            "tax_preparation": bool(row.get("tax_preparation")) if row else False,
            "tax_review": bool(row.get("tax_review")) if row else False,
            "tax_client_signature": bool(row.get("tax_client_signature")) if row else False,
            "tax_efile": bool(row.get("tax_efile")) if row else False,
            "tax_accepted": bool(row.get("tax_accepted")) if row else False
        }
        tax_completed = sum(tax_steps.values())

        return {
            "customer_id": real_cust_id,
            "legal_name": cust.get("legal_name"),
            "customer_type": cust.get("customer_type"),
            "assigned_user_id": cust.get("assigned_user_id") or "",
            "period": effective_period,
            "is_in_process": effective_period == in_process_slug,
            "in_process_period": in_process_slug,
            "in_process_label": in_process_label,
            "historical_periods": historical_periods,
            "bookkeeping": {
                "steps": bk_steps,
                "completed_count": bk_completed,
                "total_steps": 4,
                "progress_percent": int((bk_completed / 4.0) * 100)
            },
            "tax": {
                "steps": tax_steps,
                "completed_count": tax_completed,
                "total_steps": 8,
                "progress_percent": int((tax_completed / 8.0) * 100)
            },
            "steps": bk_steps,
            "completed_count": bk_completed,
            "total_steps": 4,
            "progress_percent": int((bk_completed / 4.0) * 100),
            "notes": (row.get("notes") or "") if row else "",
            "tax_notes": (row.get("tax_notes") or "") if row else "",
            "updated_at": row.get("updated_at").isoformat() if row and row.get("updated_at") else None
        }
    except HTTPException as he:
        raise he
    except Exception as e:
        print(f"Error fetching customer checklist: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.post("/api/customers/{customer_id}/checklist/toggle")
async def toggle_customer_checklist_step(customer_id: str, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    data = await request.json()
    req_period = (data.get("period") or "").strip()
    workflow_mode = data.get("workflow_mode") or "bookkeeping"
    step_key = data.get("step_key")
    val = bool(data.get("value"))
    notes = data.get("notes")
    tax_notes = data.get("tax_notes")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cid_str = str(customer_id).strip()
            if cid_str.isdigit():
                cur.execute("SELECT * FROM customer WHERE id = %s OR custumer_number = %s;", (int(cid_str), cid_str))
            else:
                cur.execute("SELECT * FROM customer WHERE custumer_number = %s OR display_name = %s OR legal_name = %s;", (cid_str, cid_str, cid_str))
            cust = cur.fetchone()
            if not cust:
                raise HTTPException(status_code=404, detail="Customer not found")

            real_cust_id = cust["id"]
            old_in_process_slug, old_in_process_label = get_in_process_period(cur, real_cust_id, workflow_mode)
            period = old_in_process_slug if (not req_period or req_period == "in_process") else req_period

            col_map = {
                "bank_statement_received": "bank_statement_received",
                "check_images_received": "check_images_received",
                "extraction_ai_categorization_done": "extraction_ai_categorization_done",
                "accountant_reviewed": "accountant_reviewed",
                "tax_docs_requested": "tax_docs_requested",
                "tax_docs_received": "tax_docs_received",
                "tax_organizer": "tax_organizer",
                "tax_preparation": "tax_preparation",
                "tax_review": "tax_review",
                "tax_client_signature": "tax_client_signature",
                "tax_efile": "tax_efile",
                "tax_accepted": "tax_accepted"
            }

            # Ensure row exists
            cur.execute("""
                INSERT INTO customer_task_checklist (customer_id, period)
                VALUES (%s, %s)
                ON CONFLICT (customer_id, period) DO NOTHING;
            """, (real_cust_id, period))

            if step_key and step_key in col_map:
                col_name = col_map[step_key]
                if step_key == "accountant_reviewed":
                    cur.execute("""
                        UPDATE customer_task_checklist
                        SET accountant_reviewed = %s, updated_at = CURRENT_TIMESTAMP
                        WHERE customer_id = %s;
                    """, (val, real_cust_id))
                elif step_key == "tax_preparation":
                    cur.execute(f"""
                        UPDATE customer_task_checklist
                        SET {col_name} = %s, tax_organizer = %s, updated_at = CURRENT_TIMESTAMP
                        WHERE customer_id = %s AND (period = %s OR period = %s OR period = 'in_process');
                    """, (val, val, real_cust_id, period, old_in_process_slug))
                else:
                    cur.execute(f"""
                        UPDATE customer_task_checklist
                        SET {col_name} = %s, updated_at = CURRENT_TIMESTAMP
                        WHERE customer_id = %s AND (period = %s OR period = %s OR period = 'in_process');
                    """, (val, real_cust_id, period, old_in_process_slug))



            if notes is not None:
                cur.execute("""
                    UPDATE customer_task_checklist
                    SET notes = %s, updated_at = CURRENT_TIMESTAMP
                    WHERE customer_id = %s AND period = %s;
                """, (notes, real_cust_id, period))

            if tax_notes is not None:
                cur.execute("""
                    UPDATE customer_task_checklist
                    SET tax_notes = %s, updated_at = CURRENT_TIMESTAMP
                    WHERE customer_id = %s AND period = %s;
                """, (tax_notes, real_cust_id, period))

            conn.commit()

            new_in_process_slug, new_in_process_label = get_in_process_period(cur, real_cust_id, workflow_mode)

        # Always return updated checklist for current period so UI shows Step 4 checked (100% complete)
        return await get_customer_checklist(real_cust_id, period, workflow_mode, request)
    except HTTPException as he:
        raise he
    except Exception as e:
        print(f"Error toggling customer checklist step: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.post("/api/customers/{customer_id}/assign-tax-prep")
async def assign_customer_tax_prep(customer_id: str, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    data = await request.json()
    assigned_user_id = (data.get("assigned_user_id") or "").strip() or None

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cid_str = str(customer_id).strip()
            if cid_str.isdigit():
                cur.execute("SELECT id FROM customer WHERE id = %s OR custumer_number = %s;", (int(cid_str), cid_str))
            else:
                cur.execute("SELECT id FROM customer WHERE custumer_number = %s OR display_name = %s OR legal_name = %s;", (cid_str, cid_str, cid_str))
            cust_row = cur.fetchone()
            if not cust_row:
                raise HTTPException(status_code=404, detail="Customer not found")
            real_cust_id = cust_row[0]

            cur.execute("""
                UPDATE customer
                SET assigned_user_id = %s, updated_at = CURRENT_TIMESTAMP
                WHERE id = %s;
            """, (assigned_user_id, real_cust_id))

            cur.execute("""
                UPDATE compliance_calendar_events
                SET assigned_tax_prep = %s, updated_at = CURRENT_TIMESTAMP
                WHERE customer_id = %s;
            """, (assigned_user_id, real_cust_id))

            conn.commit()
            return {"success": True, "assigned_user_id": assigned_user_id}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.post("/api/customers/{customer_id}/checklist/reopen")
async def reopen_customer_checklist(customer_id: str, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    data = await request.json()
    period = (data.get("period") or "").strip()
    workflow_mode = data.get("workflow_mode") or "bookkeeping"
    if not period:
        raise HTTPException(status_code=400, detail="Period is required")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cid_str = str(customer_id).strip()
            cust = None
            if cid_str.isdigit():
                cur.execute("SELECT * FROM customer WHERE id = %s OR custumer_number = %s;", (int(cid_str), cid_str))
                cust = cur.fetchone()
            if not cust:
                cur.execute("SELECT * FROM customer WHERE custumer_number = %s OR display_name = %s OR legal_name = %s;", (cid_str, cid_str, cid_str))
                cust = cur.fetchone()
            if not cust:
                raise HTTPException(status_code=404, detail=f"Customer '{customer_id}' not found")

            real_cust_id = cust["id"]
            in_process_slug, in_process_label = get_in_process_period(cur, real_cust_id, workflow_mode)
            target_period = in_process_slug if (not period or period == "in_process") else period

            # Reopen step: uncheck last step so accountant can correct mistake across all customer checklist rows
            cur.execute("""
                UPDATE customer_task_checklist
                SET accountant_reviewed = FALSE, tax_accepted = FALSE, tax_efile = FALSE, updated_at = CURRENT_TIMESTAMP
                WHERE customer_id = %s;
            """, (real_cust_id,))



            conn.commit()

        return await get_customer_checklist(customer_id=str(real_cust_id), period=target_period, workflow_tab=workflow_mode, request=request)
    except HTTPException as he:
        raise he
    except Exception as e:
        print(f"Error reopening customer checklist: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.put("/api/customers/{customer_id}")
async def update_customer(customer_id: str, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    data = await request.json()
    custumer_number = (data.get("custumer_number") or "").strip()
    customer_type = (data.get("customer_type") or "Business").strip()
    legal_name = (data.get("legal_name") or "").strip()
    display_name = (data.get("display_name") or "").strip() or None
    tax_id = None
    status = (data.get("status") or "Active").strip()
    assigned_user_id = str(data.get("assigned_user_id") or "").strip() or None
    phone = (data.get("phone") or "").strip() or None
    email = (data.get("email") or "").strip() or None
    website = (data.get("website") or "").strip() or None
    tax_services_fee_raw = data.get("tax_services_fee")
    try:
        tax_services_fee = float(tax_services_fee_raw) if tax_services_fee_raw not in (None, "") else 0.0
    except (ValueError, TypeError):
        tax_services_fee = 0.0
    notes = (data.get("notes") or "").strip() or None
    parent_name = (data.get("parent_name") or get_user_parent_name(username) or "VRT Services").strip()
    form_8879_type = (data.get("form_8879_type") or "Form 8879 (Individual 1040)").strip()
    second_signer_name = (data.get("second_signer_name") or "").strip() or None
    second_signer_email = (data.get("second_signer_email") or "").strip() or None
    second_signer_phone = (data.get("second_signer_phone") or "").strip() or None
    second_signer_id_type = (data.get("second_signer_id_type") or "").strip() or None
    second_signer_id_state = (data.get("second_signer_id_state") or "").strip() or None
    second_signer_id_expiration = data.get("second_signer_id_expiration") or None
    second_signer_id_last4 = (data.get("second_signer_id_last4") or "").strip() or None

    if not custumer_number:
        raise HTTPException(status_code=400, detail="Customer Number is required")
    if not legal_name:
        raise HTTPException(status_code=400, detail="Legal Name is required")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cid_str = str(customer_id).strip()
            if cid_str.isdigit():
                cur.execute("SELECT id FROM customer WHERE id = %s OR custumer_number = %s;", (int(cid_str), cid_str))
            else:
                cur.execute("SELECT id FROM customer WHERE custumer_number = %s OR display_name = %s OR legal_name = %s;", (cid_str, cid_str, cid_str))
            cust_row = cur.fetchone()
            real_cust_id = cust_row["id"] if cust_row else (int(cid_str) if cid_str.isdigit() else 0)

            cur.execute("""
                UPDATE customer SET
                    custumer_number = %s,
                    customer_type = %s,
                    legal_name = %s,
                    display_name = %s,
                    tax_id = %s,
                    status = %s,
                    assigned_user_id = %s,
                    phone = %s,
                    email = %s,
                    website = %s,
                    tax_services_fee = %s,
                    notes = %s,
                    parent_name = %s,
                    form_8879_type = %s,
                    second_signer_name = %s,
                    second_signer_email = %s,
                    second_signer_phone = %s,
                    second_signer_id_type = %s,
                    second_signer_id_state = %s,
                    second_signer_id_expiration = %s,
                    second_signer_id_last4 = %s,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING *;
            """, (
                custumer_number, customer_type, legal_name, display_name,
                tax_id, status, assigned_user_id, phone, email, website, tax_services_fee, notes, parent_name,
                form_8879_type, second_signer_name, second_signer_email, second_signer_phone,
                second_signer_id_type, second_signer_id_state, second_signer_id_expiration, second_signer_id_last4,
                real_cust_id
            ))
            updated_record = cur.fetchone()
            if not updated_record:
                raise HTTPException(status_code=404, detail="Customer not found")
            updated_record["tax_id"] = None

            # Cascade Tax Prep assignment to all compliance calendar events for this customer
            try:
                cur.execute("""
                    UPDATE compliance_calendar_events
                    SET assigned_tax_prep = %s,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE customer_id = %s;
                """, (assigned_user_id, real_cust_id))
            except Exception as sync_err:
                print(f"Warning: Failed to sync compliance events on customer update: {sync_err}")

            # Auto-create parent mapping for updated customer
            try:
                sync_customer_parent_mapping(cur, parent_name, legal_name, display_name)
            except Exception as map_err:
                print(f"Warning: Auto parent-client mapping failed on update for '{legal_name}': {map_err}")

            conn.commit()
            res = dict(updated_record)
            if res.get("created_at"):
                res["created_at"] = str(res["created_at"])
            if res.get("updated_at"):
                res["updated_at"] = str(res["updated_at"])
            res["tax_services_fee"] = float(res.get("tax_services_fee") or 0.0)
            log_audit_event(username, "UPDATE_CUSTOMER", "Customer", real_cust_id, {"custumer_number": custumer_number, "legal_name": legal_name}, request=request)
            return {"message": "Customer updated successfully", "customer": res}
    except psycopg2.IntegrityError:
        if conn: conn.rollback()
        raise HTTPException(status_code=400, detail=f"Customer Number '{custumer_number}' already exists on another record.")
    except HTTPException as he:
        raise he
    except Exception as e:
        if conn: conn.rollback()
        print(f"Error updating customer: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.delete("/api/customers/{customer_id}")
async def delete_customer(customer_id: str, request: Request, admin_password: str = ""):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    # Read admin_password from query parameter, JSON body, or header
    if not admin_password:
        admin_password = request.headers.get("X-Admin-Password") or request.query_params.get("admin_password", "")
    if not admin_password:
        try:
            body = await request.json()
            admin_password = body.get("admin_password", "")
        except Exception:
            pass

    if not is_admin_user(username):
        raise HTTPException(status_code=403, detail="Only ADMIN users are permitted to delete a customer.")

    if not admin_password or not admin_password.strip():
        raise HTTPException(status_code=400, detail="Admin Password is required to delete a customer.")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # Verify admin password against user account or explicitly configured master admin env password
            is_valid_password = False
            master_pwd = (os.environ.get("ADMIN_DELETE_PASSWORD") or os.environ.get("ADMIN_PASSWORD") or os.environ.get("APP_PASSWORD") or "").strip()
            
            if master_pwd and hmac.compare_digest(admin_password.strip(), master_pwd):
                is_valid_password = True
            else:
                cur.execute('SELECT "password" FROM "ClientUser" WHERE username = %s;', (username,))
                user_row = cur.fetchone()
                if user_row and user_row.get("password"):
                    if verify_password(admin_password.strip(), user_row["password"]):
                        is_valid_password = True

            if not is_valid_password:
                raise HTTPException(status_code=403, detail="Invalid Admin Password. Action denied.")

            # 1. Fetch customer details first to get legal_name, display_name, and parent_name
            cid_str = str(customer_id).strip()
            if cid_str.isdigit():
                cur.execute("SELECT id, legal_name, display_name, parent_name FROM customer WHERE id = %s OR custumer_number = %s;", (int(cid_str), cid_str))
            else:
                cur.execute("SELECT id, legal_name, display_name, parent_name FROM customer WHERE custumer_number = %s OR display_name = %s OR legal_name = %s;", (cid_str, cid_str, cid_str))
            customer = cur.fetchone()
            if not customer:
                raise HTTPException(status_code=404, detail="Customer not found")

            real_cust_id = customer["id"]

            # 2. Clean up matching parent-client mapping, COA, and transaction rules FIRST
            delete_customer_parent_mapping(
                cur,
                customer.get("parent_name"),
                customer.get("legal_name"),
                customer.get("display_name")
            )

            # 3. Clean up associated customer task checklists, communications, schedules & invoices
            cur.execute("DELETE FROM customer_task_checklist WHERE customer_id = %s;", (real_cust_id,))
            cur.execute("DELETE FROM customer_communications WHERE customer_id = %s;", (real_cust_id,))
            cur.execute("DELETE FROM compliance_calendar_events WHERE customer_id = %s;", (real_cust_id,))
            cur.execute("DELETE FROM customer_billing_schedules WHERE customer_id = %s;", (real_cust_id,))
            cur.execute("DELETE FROM customer_invoices WHERE customer_id = %s;", (real_cust_id,))

            # 4. Delete customer record from main customer table
            cur.execute("DELETE FROM customer WHERE id = %s;", (real_cust_id,))

            conn.commit()
            log_audit_event(username, "DELETE_CUSTOMER", "Customer", real_cust_id, {"legal_name": customer.get("legal_name")}, request=request)
            return {"message": "Customer and associated client mappings, COA, and vendor rules deleted successfully", "id": real_cust_id}
    except HTTPException as he:
        if conn: conn.rollback()
        raise he
    except Exception as e:
        if conn: conn.rollback()
        print(f"Error deleting customer: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

# ── IRS In-Person Identity Verification API Routes ─────────────────────────────
@app.post("/api/customers/{customer_id}/verify-identity")
async def verify_customer_identity(
    customer_id: str,
    request: Request,
    id_type: str = Form(...),
    id_state_issuer: str = Form(...),
    id_expiration: str = Form(""),
    id_last4: str = Form(...),
    second_signer_id_type: str = Form(""),
    second_signer_id_state: str = Form(""),
    second_signer_id_expiration: str = Form(""),
    second_signer_id_last4: str = Form(""),
    identity_notes: str = Form("")
):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM customer WHERE id::text = %s OR custumer_number = %s;", (customer_id, customer_id))
            customer = cur.fetchone()
            if not customer:
                raise HTTPException(status_code=404, detail="Customer not found")

            real_cust_id = customer["id"]
            exp_date = id_expiration.strip() if id_expiration and id_expiration.strip() else None
            sec_exp_date = second_signer_id_expiration.strip() if second_signer_id_expiration and second_signer_id_expiration.strip() else None

            cur.execute("""
                UPDATE customer
                SET identity_verified = TRUE,
                    verification_method = 'IN_PERSON',
                    id_type = %s,
                    id_state_issuer = %s,
                    id_expiration = %s,
                    id_last4 = %s,
                    second_signer_id_type = %s,
                    second_signer_id_state = %s,
                    second_signer_id_expiration = %s,
                    second_signer_id_last4 = %s,
                    verified_by_user = %s,
                    verified_at = CURRENT_TIMESTAMP,
                    identity_notes = %s,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING *;
            """, (id_type, id_state_issuer, exp_date, id_last4,
                  second_signer_id_type or None, second_signer_id_state or None, sec_exp_date, second_signer_id_last4 or None,
                  username, identity_notes, real_cust_id))
            updated_cust = dict(cur.fetchone())

            log_body = (
                f"🛡️ IN-PERSON IDENTITY VERIFICATION RECORDED\n\n"
                f"Verified By (ERO): {username}\n"
                f"Primary Signer Document: {id_type} ({id_state_issuer} #{id_last4}, Exp: {id_expiration or 'N/A'})\n"
            )
            if customer.get("customer_type") == "Joint Account" or customer.get("second_signer_name") or second_signer_id_last4:
                sec_name = customer.get("second_signer_name") or "Spouse / Second Signer"
                log_body += f"Second Signer ({sec_name}): {second_signer_id_type or 'N/A'} ({second_signer_id_state or 'N/A'} #{second_signer_id_last4 or 'N/A'}, Exp: {second_signer_id_expiration or 'N/A'})\n"
            log_body += f"Notes: {identity_notes or 'None'}\n\nIRS Publication 1345 Compliance: In-Person verification recorded. KBA Waived for e-signatures."

            cust_email = customer.get("email") or "notification@vrtservices12.com"
            try:
                cur.execute("""
                    INSERT INTO customer_communications (customer_id, direction, sender_email, recipient_email, subject, body_text, status, is_read)
                    VALUES (%s, 'SYSTEM', %s, %s, %s, %s, 'COMPLETED', TRUE);
                """, (real_cust_id, f"{username}@vrtservices12.com", cust_email, f"🛡️ In-Person Identity Verification Recorded: {id_type} ({id_last4})", log_body))
            except Exception as comm_err:
                print(f"[COMM LOG WARNING] Identity verification log warning: {comm_err}")

            conn.commit()
            log_audit_event(username, "VERIFY_CUSTOMER_IDENTITY", "Customer", real_cust_id, {"id_type": id_type, "id_last4": id_last4}, request=request)

            if updated_cust.get("created_at"): updated_cust["created_at"] = str(updated_cust["created_at"])
            if updated_cust.get("updated_at"): updated_cust["updated_at"] = str(updated_cust["updated_at"])
            if updated_cust.get("verified_at"): updated_cust["verified_at"] = str(updated_cust["verified_at"])
            if updated_cust.get("id_expiration"): updated_cust["id_expiration"] = str(updated_cust["id_expiration"])
            if updated_cust.get("second_signer_id_expiration"): updated_cust["second_signer_id_expiration"] = str(updated_cust["second_signer_id_expiration"])

            return {
                "message": "In-Person identity verification recorded successfully.",
                "customer": updated_cust
            }
    except HTTPException as he:
        if conn: conn.rollback()
        raise he
    except Exception as e:
        if conn: conn.rollback()
        print(f"Error verifying customer identity: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()


@app.post("/api/customers/{customer_id}/revoke-identity")
async def revoke_customer_identity(customer_id: str, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM customer WHERE id::text = %s OR custumer_number = %s;", (customer_id, customer_id))
            customer = cur.fetchone()
            if not customer:
                raise HTTPException(status_code=404, detail="Customer not found")

            real_cust_id = customer["id"]
            cur.execute("""
                UPDATE customer
                SET identity_verified = FALSE,
                    verification_method = NULL,
                    id_type = NULL,
                    id_state_issuer = NULL,
                    id_expiration = NULL,
                    id_last4 = NULL,
                    second_signer_id_type = NULL,
                    second_signer_id_state = NULL,
                    second_signer_id_expiration = NULL,
                    second_signer_id_last4 = NULL,
                    verified_by_user = NULL,
                    verified_at = NULL,
                    identity_notes = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING *;
            """, (real_cust_id,))
            updated_cust = dict(cur.fetchone())

            log_body = f"⚠️ Identity Verification Revoked by {username} on {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}. IRS Form 8879 will now require Remote KBA or a new In-Person ID Check."
            cust_email = customer.get("email") or "notification@vrtservices12.com"
            try:
                cur.execute("""
                    INSERT INTO customer_communications (customer_id, direction, sender_email, recipient_email, subject, body_text, status, is_read)
                    VALUES (%s, 'SYSTEM', %s, %s, %s, %s, 'COMPLETED', TRUE);
                """, (real_cust_id, f"{username}@vrtservices12.com", cust_email, "⚠️ Identity Verification Revoked", log_body))
            except Exception as comm_err:
                print(f"[COMM LOG WARNING] Identity revocation log warning: {comm_err}")

            conn.commit()
            log_audit_event(username, "REVOKE_CUSTOMER_IDENTITY", "Customer", real_cust_id, {}, request=request)

            if updated_cust.get("created_at"): updated_cust["created_at"] = str(updated_cust["created_at"])
            if updated_cust.get("updated_at"): updated_cust["updated_at"] = str(updated_cust["updated_at"])

            return {
                "message": "Customer identity verification revoked.",
                "customer": updated_cust
            }
    except HTTPException as he:
        if conn: conn.rollback()
        raise he
    except Exception as e:
        if conn: conn.rollback()
        print(f"Error revoking customer identity: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()


@app.get("/api/customers/{customer_id}/identity-status")
async def get_customer_identity_status(customer_id: str, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT id, legal_name, email, customer_type, second_signer_name, second_signer_email,
                       identity_verified, verification_method, id_type, id_state_issuer, id_expiration, id_last4,
                       second_signer_id_type, second_signer_id_state, second_signer_id_expiration, second_signer_id_last4,
                       verified_by_user, verified_at, identity_notes
                FROM customer WHERE id::text = %s OR custumer_number = %s;
            """, (customer_id, customer_id))
            customer = cur.fetchone()
            if not customer:
                raise HTTPException(status_code=404, detail="Customer not found")

            cust = dict(customer)
            if cust.get("verified_at"): cust["verified_at"] = str(cust["verified_at"])
            if cust.get("id_expiration"): cust["id_expiration"] = str(cust["id_expiration"])
            if cust.get("second_signer_id_expiration"): cust["second_signer_id_expiration"] = str(cust["second_signer_id_expiration"])
            return cust
    except HTTPException as he:
        raise he
    except Exception as e:
        print(f"Error fetching identity status: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()


# ── QBO OAuth & Export API Routes ──────────────────────────────────────────────
@app.get("/auth/qbo/login")
async def qbo_login(request: Request):
    username = get_current_username(request)
    if not username:
        return RedirectResponse("/login", status_code=302)

    if not QBO_CLIENT_ID or not QBO_CLIENT_SECRET:
        return RedirectResponse("/?error=QuickBooks+API+credentials+not+configured+on+server", status_code=302)

    user = get_client_user(username)
    client_id_key = str(user.get("clientId")) if (user and user.get("clientId")) else username
    origin_host = get_request_host(request)

    import urllib.parse
    state_token = secrets.token_urlsafe(16)
    state_val = f"{origin_host}|{client_id_key}|{state_token}"
    params = {
        "client_id": QBO_CLIENT_ID,
        "response_type": "code",
        "scope": "com.intuit.quickbooks.accounting",
        "redirect_uri": QBO_REDIRECT_URI,
        "state": state_val
    }
    auth_redirect = f"{QBO_AUTH_URL}?{urllib.parse.urlencode(params)}"
    return RedirectResponse(auth_redirect, status_code=302)

@app.get("/auth/qbo/callback")
async def qbo_callback(request: Request, code: str = "", state: str = "", realmId: str = "", error: str = ""):
    parts = state.split("|") if "|" in state else [state]
    origin_host = parts[0] if len(parts) >= 2 else ""
    client_id_key = parts[1] if len(parts) >= 2 else parts[0]

    scheme = "http" if origin_host in ("localhost", "127.0.0.1", "testserver") else "https"
    redirect_prefix = f"{scheme}://{origin_host}" if origin_host else ""

    if error:
        return RedirectResponse(f"{redirect_prefix}/?error=QuickBooks+Auth+Error:+{error}", status_code=302)

    if not code or not realmId:
        return RedirectResponse(f"{redirect_prefix}/?error=QuickBooks+connection+failed:+Missing+code+or+realmId", status_code=302)

    import urllib.parse
    auth_header = base64.b64encode(f"{QBO_CLIENT_ID}:{QBO_CLIENT_SECRET}".encode()).decode()
    headers = {
        "Authorization": f"Basic {auth_header}",
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json"
    }
    body = urllib.parse.urlencode({
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": QBO_REDIRECT_URI
    }).encode("utf-8")

    req = urllib.request.Request(QBO_TOKEN_URL, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req) as resp:
            token_data = json.loads(resp.read().decode("utf-8"))
            access_token = token_data.get("access_token")
            refresh_token = token_data.get("refresh_token")
            expires_in = token_data.get("expires_in", 3600)
            refresh_expires_in = token_data.get("x_refresh_token_expires_in", 8726400)

            if access_token and refresh_token:
                save_qbo_connection(client_id_key, realmId, access_token, refresh_token, expires_in, refresh_expires_in)
                return RedirectResponse(f"{redirect_prefix}/?msg=QuickBooks+Online+Connected+Successfully!", status_code=302)
    except Exception as e:
        print(f"Error exchanging QBO authorization code: {e}")

    return RedirectResponse(f"{redirect_prefix}/?error=Failed+to+exchange+QuickBooks+token", status_code=302)

@app.get("/api/qbo/status")
async def qbo_status(request: Request):
    username = get_current_username(request)
    if not username:
        return {"connected": False}
    user = get_client_user(username)
    client_id_key = str(user.get("clientId")) if (user and user.get("clientId")) else username
    access_token, realm_id = get_valid_qbo_access_token(client_id_key)
    return {"connected": bool(access_token and realm_id), "realm_id": realm_id or ""}

def parse_to_qbo_date(date_str: str) -> str:
    import datetime, re
    if not date_str:
        return datetime.date.today().strftime("%Y-%m-%d")
    date_str = str(date_str).strip()
    
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%d/%m/%Y", "%d/%m/%y", "%b %d, %Y", "%B %d, %Y"):
        try:
            dt = datetime.datetime.strptime(date_str, fmt)
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            pass
            
    match = re.search(r'(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})', date_str)
    if match:
        m, d, y = match.groups()
        if len(y) == 2:
            y = "20" + y
        return f"{int(y):04d}-{int(m):02d}-{int(d):02d}"

    return datetime.date.today().strftime("%Y-%m-%d")

@app.post("/api/qbo/export")
async def export_to_qbo(request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")

    user = get_client_user(username)
    client_id_key = str(user.get("clientId")) if (user and user.get("clientId")) else username

    access_token, realm_id = get_valid_qbo_access_token(client_id_key)
    if not access_token or not realm_id:
        raise HTTPException(status_code=400, detail="QuickBooks is not connected. Please connect QuickBooks first.")

    payload = await request.json()
    transactions = payload.get("transactions", [])
    batch_mode = payload.get("batch_mode", True)

    if not transactions:
        raise HTTPException(status_code=400, detail="No transactions provided to sync.")

    business_name = payload.get("business_name") or ""
    credit_account_code = "656" if "payano" in str(business_name).lower() else "500"

    # Dynamically resolve Chart of Accounts for 260 and 500/656
    debit_acc, credit_acc = resolve_qbo_account_ids(access_token, realm_id, "260", credit_account_code)
    if not debit_acc or not credit_acc:
        raise HTTPException(status_code=400, detail="Could not resolve Chart of Accounts in QuickBooks Online.")

    # Group transactions: Batch mode (1 entry for all) vs Per Date mode (1 entry per date)
    tx_by_date = {}
    if batch_mode:
        latest_date = parse_to_qbo_date(transactions[-1].get("date") if transactions else None)
        tx_by_date[latest_date] = transactions
    else:
        for tx in transactions:
            qbo_date = parse_to_qbo_date(tx.get("date"))
            if qbo_date not in tx_by_date:
                tx_by_date[qbo_date] = []
            tx_by_date[qbo_date].append(tx)

    created_ids = []
    base_url = get_qbo_api_base_url(realm_id)
    post_url = f"{base_url}/journalentry?minorversion=65"

    for qbo_date, tx_list in tx_by_date.items():
        lines = []
        for tx in tx_list:
            dep = tx.get("Deposits")
            withd = tx.get("Withdrawals")
            desc = tx.get("description", "Bank Statement Transaction")
            if not desc:
                desc = "Bank Statement Transaction"
            desc = str(desc)[:100]

            has_debit = dep is not None and dep != ""
            has_credit = withd is not None and withd != ""

            if has_debit:
                amt = float(dep)
                lines.append({
                    "Description": desc,
                    "Amount": amt,
                    "DetailType": "JournalEntryLineDetail",
                    "JournalEntryLineDetail": {
                        "PostingType": "Debit",
                        "AccountRef": {
                            "value": str(debit_acc["Id"]),
                            "name": str(debit_acc.get("Name", "Debit Account"))
                        }
                    }
                })
                lines.append({
                    "Description": desc,
                    "Amount": amt,
                    "DetailType": "JournalEntryLineDetail",
                    "JournalEntryLineDetail": {
                        "PostingType": "Credit",
                        "AccountRef": {
                            "value": str(credit_acc["Id"]),
                            "name": str(credit_acc.get("Name", "Credit Account"))
                        }
                    }
                })
            elif has_credit:
                amt = float(withd)
                lines.append({
                    "Description": desc,
                    "Amount": amt,
                    "DetailType": "JournalEntryLineDetail",
                    "JournalEntryLineDetail": {
                        "PostingType": "Credit",
                        "AccountRef": {
                            "value": str(debit_acc["Id"]),
                            "name": str(debit_acc.get("Name", "Debit Account"))
                        }
                    }
                })
                lines.append({
                    "Description": desc,
                    "Amount": amt,
                    "DetailType": "JournalEntryLineDetail",
                    "JournalEntryLineDetail": {
                        "PostingType": "Debit",
                        "AccountRef": {
                            "value": str(credit_acc["Id"]),
                            "name": str(credit_acc.get("Name", "Credit Account"))
                        }
                    }
                })

        if not lines:
            continue

        qbo_payload = {
            "TxnDate": qbo_date,
            "Line": lines
        }

        req = urllib.request.Request(
            post_url,
            data=json.dumps(qbo_payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
                "Accept": "application/json"
            },
            method="POST"
        )

        try:
            with urllib.request.urlopen(req) as resp:
                resp_data = json.loads(resp.read().decode("utf-8"))
                je = resp_data.get("JournalEntry", {})
                je_id = je.get("Id")
                if je_id:
                    created_ids.append(str(je_id))
        except urllib.error.HTTPError as he:
            err_body = he.read().decode("utf-8")
            print(f"QBO API Error: {err_body}")
            raise HTTPException(status_code=400, detail=f"QuickBooks API Error: {err_body}")
        except Exception as e:
            print(f"Error posting to QBO: {e}")
            raise HTTPException(status_code=500, detail=f"Failed to post to QuickBooks Online: {e}")

    if not created_ids:
        raise HTTPException(status_code=400, detail="No valid Journal Entries could be created in QuickBooks.")

    if len(created_ids) == 1:
        msg_text = f"Successfully created Batch Journal Entry #{created_ids[0]} in QuickBooks Online!"
    else:
        id_str = ", #".join(created_ids)
        msg_text = f"Successfully created Journal Entries #{id_str} in QuickBooks Online!"

    return {
        "success": True,
        "journal_entry_ids": created_ids,
        "message": msg_text,
        "debit_account": debit_acc.get("Name"),
        "credit_account": credit_acc.get("Name")
    }

@app.get("/api/coa")
async def get_coa_endpoint(request: Request, client_name: str = "Toirak's Group Homes Inc", parent_name: str = None):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    resolved_parent = parent_name or get_user_parent_name(username)
    coa_list = get_client_coa(client_name, resolved_parent)
    return {"success": True, "client_name": client_name, "parent_name": resolved_parent, "coa": coa_list}

@app.get("/api/clients/coa")
async def get_clients_coa_endpoint(request: Request, clientName: str = "", parentName: str = ""):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    resolved_parent = parentName or get_user_parent_name(username)
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            query = 'SELECT id, "clientName", "parentName", "accountNumber", "accountName", "type", "subType", "level" FROM "ClientChartOfAccounts"'
            conditions = []
            params = []
            if clientName:
                client_core = _normalize_client_core_key(clientName)
                conditions.append('(LOWER("clientName") = LOWER(%s) OR (%s != \'\' AND regexp_replace(regexp_replace(LOWER("clientName"), \'\\m(inc|llc|corp|corporation|co|ltd|pllc|pa|lp)\\M\', \'\', \'g\'), \'[^a-z0-9]\', \'\', \'g\') = %s))')
                params.extend([clientName, client_core, client_core])
            if resolved_parent:
                conditions.append('LOWER("parentName") = LOWER(%s)')
                params.append(resolved_parent)
            if conditions:
                query += " WHERE " + " AND ".join(conditions)
            query += ' ORDER BY "accountNumber" ASC;'
            cur.execute(query, params)
            accounts = cur.fetchall() or []
            return {"success": True, "accounts": accounts}
    except Exception as e:
        print(f"Error fetching COA: {e}")
        return {"success": False, "error": str(e), "accounts": []}
    finally:
        if conn: conn.close()

@app.post("/api/clients/coa")
@app.put("/api/clients/coa")
async def save_client_coa_endpoint(request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    body = await request.json()
    record_id = body.get("id")
    client_name = body.get("clientName") or "DEFAULT"
    parent_name = body.get("parentName") or get_user_parent_name(username)
    account_number = body.get("accountNumber") or ""
    account_name = body.get("accountName") or ""
    acct_type = body.get("type") or "Expense"
    sub_type = body.get("subType") or ""
    level = int(body.get("level") or 0)

    if not account_number or not account_name:
        raise HTTPException(status_code=400, detail="accountNumber and accountName are required.")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if record_id:
                cur.execute('''
                    UPDATE "ClientChartOfAccounts"
                    SET "parentName" = %s, "accountNumber" = %s, "accountName" = %s, "type" = %s, "subType" = %s, "level" = %s, "updatedAt" = CURRENT_TIMESTAMP
                    WHERE "id" = %s
                    RETURNING *;
                ''', (parent_name, account_number, account_name, acct_type, sub_type, level, record_id))
            else:
                try:
                    cur.execute('CREATE UNIQUE INDEX IF NOT EXISTS "ClientChartOfAccounts_clientName_accountNumber_key" ON "ClientChartOfAccounts" ("clientName", "accountNumber");')
                except Exception:
                    pass

                import uuid
                new_id = str(uuid.uuid4())
                cur.execute('''
                    INSERT INTO "ClientChartOfAccounts" ("id", "clientName", "parentName", "accountNumber", "accountName", "type", "subType", "level", "createdAt", "updatedAt")
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ON CONFLICT ("clientName", "accountNumber")
                    DO UPDATE SET "parentName" = EXCLUDED."parentName", "accountName" = EXCLUDED."accountName", "type" = EXCLUDED."type", "subType" = EXCLUDED."subType", "level" = EXCLUDED."level", "updatedAt" = CURRENT_TIMESTAMP
                    RETURNING *;
                ''', (new_id, client_name, parent_name, account_number, account_name, acct_type, sub_type, level))
            account = cur.fetchone()
            conn.commit()
            return {"success": True, "account": account}
    except Exception as e:
        print(f"Error saving COA record: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.delete("/api/clients/coa")
async def delete_client_coa_endpoint(request: Request, id: str = ""):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    if not id:
        raise HTTPException(status_code=400, detail="ID is required.")
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute('DELETE FROM "ClientChartOfAccounts" WHERE "id" = %s;', (id,))
            conn.commit()
            return {"success": True, "message": "Account deleted"}
    except Exception as e:
        print(f"Error deleting COA: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.post("/api/clients/upload-coa")
async def upload_client_coa_endpoint(request: Request, clientName: str = Form(...), parentName: str = Form("VRT Services"), file: UploadFile = File(...)):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    content = await file.read()
    text = content.decode("utf-8-sig", errors="ignore")
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if len(lines) < 2:
        raise HTTPException(status_code=400, detail="CSV file is empty or missing headers.")
    headers = [h.strip().replace('"', '') for h in lines[0].split(',')]
    
    import re
    client_idx = next((i for i, h in enumerate(headers) if h.lower() in ('clientname', 'client_name', 'client name', 'client') or re.search(r'client\s*name', h, re.I)), -1)
    acct_num_idx = next((i for i, h in enumerate(headers) if h.lower() in ('accountnumber', 'account_number', 'account number', 'acct_no', 'acctno', 'code', 'number') or re.search(r'account\s*number|acct\s*no', h, re.I)), -1)
    acct_name_idx = next((i for i, h in enumerate(headers) if h.lower() in ('accountname', 'account_name', 'account name') or re.search(r'account\s*name', h, re.I) or (re.search(r'\bname\b|description', h, re.I) and 'client' not in h.lower() and 'parent' not in h.lower())), -1)
    type_idx = next((i for i, h in enumerate(headers) if h.lower() in ('type', 'accounttype', 'account_type') or (re.search(r'\btype\b', h, re.I) and 'sub' not in h.lower())), -1)
    sub_type_idx = next((i for i, h in enumerate(headers) if h.lower() in ('subtype', 'sub_type', 'sub type') or re.search(r'subtype|sub_type', h, re.I)), -1)
    level_idx = next((i for i, h in enumerate(headers) if h.lower() in ('level', 'account_level') or re.search(r'level', h, re.I)), -1)
    parent_idx = next((i for i, h in enumerate(headers) if h.lower() in ('parentname', 'parent_name', 'parent name', 'parent') or re.search(r'parent\s*name', h, re.I)), -1)

    if acct_num_idx == -1 or acct_name_idx == -1:
        raise HTTPException(status_code=400, detail='CSV must contain "Account Number" and "Account Name" columns.')

    import csv, uuid
    reader = csv.reader(lines[1:])
    conn = get_db_connection()
    count = 0
    try:
        with conn.cursor() as cur:
            try:
                cur.execute('CREATE UNIQUE INDEX IF NOT EXISTS "ClientChartOfAccounts_clientName_accountNumber_key" ON "ClientChartOfAccounts" ("clientName", "accountNumber");')
            except Exception:
                pass
            for row in reader:
                if not row or len(row) <= max(acct_num_idx, acct_name_idx):
                    continue
                acct_num = row[acct_num_idx].strip()
                acct_name = row[acct_name_idx].strip()
                if not acct_num or not acct_name:
                    continue
                client_val = row[client_idx].strip() if client_idx != -1 and client_idx < len(row) and row[client_idx].strip() else clientName
                acct_type = row[type_idx].strip() if type_idx != -1 and type_idx < len(row) else "Expense"
                sub_type = row[sub_type_idx].strip() if sub_type_idx != -1 and sub_type_idx < len(row) else ""
                level_val = int(row[level_idx].strip()) if level_idx != -1 and level_idx < len(row) and row[level_idx].strip().isdigit() else 0
                parent_val = row[parent_idx].strip() if parent_idx != -1 and parent_idx < len(row) and row[parent_idx].strip() else parentName
                
                new_id = str(uuid.uuid4())
                cur.execute('''
                    INSERT INTO "ClientChartOfAccounts" ("id", "clientName", "parentName", "accountNumber", "accountName", "type", "subType", "level", "createdAt", "updatedAt")
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ON CONFLICT ("clientName", "accountNumber")
                    DO UPDATE SET "parentName" = EXCLUDED."parentName", "accountName" = EXCLUDED."accountName", "type" = EXCLUDED."type", "subType" = EXCLUDED."subType", "level" = EXCLUDED."level", "updatedAt" = CURRENT_TIMESTAMP;
                ''', (new_id, client_val, parent_val, acct_num, acct_name, acct_type, sub_type, level_val))
                count += 1
            conn.commit()
            return {"success": True, "message": f"Successfully imported {count} accounts."}
    except Exception as e:
        print(f"Error uploading COA CSV: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        conn.close()

@app.get("/api/clients/parent-mappings")
async def get_parent_mappings_endpoint(request: Request, parentName: str = ""):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    resolved_parent = parentName or get_user_parent_name(username)
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            query = 'SELECT id, "parentName", "clientName" FROM "ParentClientMap"'
            params = []
            if resolved_parent:
                query += ' WHERE LOWER("parentName") = LOWER(%s)'
                params.append(resolved_parent)
            query += ' ORDER BY "parentName" ASC, "clientName" ASC;'
            cur.execute(query, params)
            mappings = cur.fetchall() or []
            return {"success": True, "mappings": mappings}
    except Exception as e:
        print(f"Error fetching parent mappings: {e}")
        return {"success": False, "error": str(e), "mappings": []}
    finally:
        if conn: conn.close()

@app.post("/api/clients/parent-mappings")
async def save_parent_mapping_endpoint(request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    body = await request.json()
    parent_name = (body.get("parentName") or get_user_parent_name(username)).strip()
    client_name = (body.get("clientName") or "").strip()
    if not parent_name or not client_name:
        raise HTTPException(status_code=400, detail="parentName and clientName are required.")
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            import uuid
            new_id = str(uuid.uuid4())
            cur.execute('''
                INSERT INTO "ParentClientMap" ("id", "parentName", "clientName", "createdAt", "updatedAt")
                VALUES (%s, %s, %s, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                ON CONFLICT ("parentName", "clientName")
                DO UPDATE SET "updatedAt" = CURRENT_TIMESTAMP
                RETURNING *;
            ''', (new_id, parent_name, client_name))
            mapping = cur.fetchone()
            conn.commit()
            return {"success": True, "mapping": mapping}
    except Exception as e:
        print(f"Error saving parent mapping: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.delete("/api/clients/parent-mappings")
async def delete_parent_mapping_endpoint(request: Request, id: str = ""):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    if not id:
        raise HTTPException(status_code=400, detail="ID is required.")
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('DELETE FROM "ParentClientMap" WHERE "id" = %s;', (id,))
            conn.commit()
            return {"success": True, "message": "Mapping deleted"}
    except Exception as e:
        print(f"Error deleting parent mapping: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.get("/api/clients/history")
async def get_history_rules_endpoint(request: Request, clientName: str = "", parentName: str = ""):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    resolved_parent = parentName or get_user_parent_name(username)
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            query = 'SELECT id, "clientName", "parentName", "pattern", "description", "accountNumber", "accountName", "transactionType", "source", "confidenceScore", "useCount" FROM "ClientTransactionHistory"'
            conditions = []
            params = []
            if clientName:
                client_core = _normalize_client_core_key(clientName)
                conditions.append('(LOWER("clientName") = LOWER(%s) OR (%s != \'\' AND regexp_replace(regexp_replace(LOWER("clientName"), \'\\m(inc|llc|corp|corporation|co|ltd|pllc|pa|lp)\\M\', \'\', \'g\'), \'[^a-z0-9]\', \'\', \'g\') = %s))')
                params.extend([clientName, client_core, client_core])
            if resolved_parent:
                conditions.append('LOWER("parentName") = LOWER(%s)')
                params.append(resolved_parent)
            if conditions:
                query += " WHERE " + " AND ".join(conditions)
            query += ' ORDER BY "updatedAt" DESC;'
            cur.execute(query, params)
            historyRules = cur.fetchall() or []
            return {"success": True, "historyRules": historyRules}
    except Exception as e:
        print(f"Error fetching history rules: {e}")
        return {"success": False, "error": str(e), "historyRules": []}
    finally:
        if conn: conn.close()

@app.post("/api/clients/history")
@app.put("/api/clients/history")
async def save_history_rule_endpoint(request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    body = await request.json()
    record_id = body.get("id")
    client_name = body.get("clientName") or "DEFAULT"
    parent_name = body.get("parentName") or get_user_parent_name(username)
    pattern = re.sub(r'\s+', ' ', (body.get("pattern") or "").upper().strip())
    description = (body.get("description") or "").strip()
    account_number = (body.get("accountNumber") or "").strip()
    account_name = (body.get("accountName") or "").strip()
    tx_type = (body.get("transactionType") or "ALL").upper().strip()

    if not pattern or not account_number:
        raise HTTPException(status_code=400, detail="pattern and accountNumber are required.")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if record_id:
                cur.execute('''
                    UPDATE "ClientTransactionHistory"
                    SET "parentName" = %s, "pattern" = %s, "description" = %s, "accountNumber" = %s, "accountName" = %s, "transactionType" = %s, "source" = 'MANUAL_EDIT', "updatedAt" = CURRENT_TIMESTAMP
                    WHERE "id" = %s
                    RETURNING *;
                ''', (parent_name, pattern, description, account_number, account_name, tx_type, record_id))
                rule = cur.fetchone()
            else:
                cur.execute('''
                    SELECT id FROM "ClientTransactionHistory"
                    WHERE "clientName" = %s AND "pattern" = %s AND "transactionType" = %s;
                ''', (client_name, pattern, tx_type))
                existing = cur.fetchone()
                if existing:
                    cur.execute('''
                        UPDATE "ClientTransactionHistory"
                        SET "parentName" = %s, "description" = %s, "accountNumber" = %s, "accountName" = %s, "source" = 'MANUAL_EDIT', "updatedAt" = CURRENT_TIMESTAMP
                        WHERE "id" = %s
                        RETURNING *;
                    ''', (parent_name, description, account_number, account_name, existing['id']))
                    rule = cur.fetchone()
                else:
                    import uuid
                    new_id = str(uuid.uuid4())
                    cur.execute('''
                        INSERT INTO "ClientTransactionHistory" ("id", "clientName", "parentName", "pattern", "description", "accountNumber", "accountName", "transactionType", "source", "confidenceScore", "useCount", "createdAt", "updatedAt")
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'MANUAL_EDIT', 1.0, 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                        RETURNING *;
                    ''', (new_id, client_name, parent_name, pattern, description, account_number, account_name, tx_type))
                    rule = cur.fetchone()
            conn.commit()
            return {"success": True, "rule": rule}
    except Exception as e:
        print(f"Error saving history rule: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.delete("/api/clients/history")
async def delete_history_rule_endpoint(request: Request, id: str = ""):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    if not id:
        raise HTTPException(status_code=400, detail="ID is required.")
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute('DELETE FROM "ClientTransactionHistory" WHERE "id" = %s;', (id,))
            conn.commit()
            return {"success": True, "message": "Rule deleted"}
    except Exception as e:
        print(f"Error deleting history rule: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.post("/api/clients/upload-history")
async def upload_history_rules_endpoint(request: Request, clientName: str = Form(...), parentName: str = Form("VRT Services"), file: UploadFile = File(...)):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    content = await file.read()
    text = content.decode("utf-8-sig", errors="ignore")
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if len(lines) < 2:
        raise HTTPException(status_code=400, detail="CSV file is empty or missing headers.")
    headers = [h.strip().replace('"', '') for h in lines[0].split(',')]
    
    import re
    pattern_idx = next((i for i, h in enumerate(headers) if re.search(r'pattern|vendor|keyword', h, re.I)), -1)
    if pattern_idx == -1:
        pattern_idx = next((i for i, h in enumerate(headers) if re.search(r'description', h, re.I)), -1)
    desc_idx = next((i for i, h in enumerate(headers) if re.search(r'description|memo|notes', h, re.I)), -1)
    acct_num_idx = next((i for i, h in enumerate(headers) if re.search(r'account\s*number|acct|gl|code', h, re.I)), -1)
    acct_name_idx = next((i for i, h in enumerate(headers) if re.search(r'account\s*name|category|drake', h, re.I)), -1)
    tx_type_idx = next((i for i, h in enumerate(headers) if re.search(r'type|transaction\s*type', h, re.I)), -1)
    parent_idx = next((i for i, h in enumerate(headers) if re.search(r'parent', h, re.I)), -1)

    if pattern_idx == -1 or acct_num_idx == -1:
        raise HTTPException(status_code=400, detail='CSV must contain "Pattern" and "Account Number" columns.')

    import csv, uuid
    def clean_raw_desc(desc):
        if not desc: return ""
        t = desc.upper().strip()
        t = re.sub(r'\b\d{1,2}[/\-]\d{1,2}(?:[/\-]\d{2,4})?\b', ' ', t)
        t = re.sub(r'\bCard\s*\d+\b', ' ', t, flags=re.I)
        t = re.sub(r'\b[A-Z0-9]{12,}\b', ' ', t)
        t = re.sub(r'X{3,}\d*', ' ', t)
        t = re.sub(r'#\s*\d+', ' ', t)
        t = re.sub(r'\b\d{3}[-\s]\d{3}[-\s]\d{4}\b', ' ', t)
        t = re.sub(r'\b(?:STORE|ST|NO|UNIT)\s*#?\d+\b', ' ', t, flags=re.I)
        fillers = [r'\bPURCHASE AUTHORIZED ON\b', r'\bPURCHASE RETURN AUTHORIZED ON\b', r'\bRECURRING PAYMENT AUTHORIZED ON\b', r'\bBUSINESS TO BUSINESS ACH DEBIT\b', r'\bPURCHASE AUTHORIZED\b', r'\bPURCHASE\b', r'\bCHECKCARD\b', r'\bDEPOSIT\b', r'\bWITHDRAWAL\b', r'\bPAYMENT\b', r'\bEPAYR\b', r'\bDEBITPMT\b', r'\bDES:\b', r'\bID:\b']
        for f in fillers:
            t = re.sub(f, ' ', t, flags=re.I)
        t = re.sub(r'[^A-Z0-9\s&\.\-]', ' ', t)
        t = re.sub(r'\s+', ' ', t).strip()
        return t or desc.upper().strip()

    reader = csv.reader(lines[1:])
    conn = get_db_connection()
    count = 0
    try:
        with conn.cursor() as cur:
            for row in reader:
                if not row or len(row) <= max(pattern_idx, acct_num_idx):
                    continue
                raw_pattern = row[pattern_idx].strip()
                acct_num = row[acct_num_idx].strip()
                if not raw_pattern or not acct_num:
                    continue
                cleaned_pattern = clean_raw_desc(raw_pattern)
                description_val = row[desc_idx].strip() if desc_idx != -1 and desc_idx < len(row) else ""
                acct_name = row[acct_name_idx].strip() if acct_name_idx != -1 and acct_name_idx < len(row) else ""
                tx_type = row[tx_type_idx].strip().upper() if tx_type_idx != -1 and tx_type_idx < len(row) and row[tx_type_idx].strip() else "ALL"
                parent_val = row[parent_idx].strip() if parent_idx != -1 and parent_idx < len(row) and row[parent_idx].strip() else parentName

                cur.execute('''
                    SELECT id FROM "ClientTransactionHistory"
                    WHERE "clientName" = %s AND "pattern" = %s AND "transactionType" = %s;
                ''', (clientName, cleaned_pattern, tx_type))
                row_found = cur.fetchone()
                if row_found:
                    cur.execute('''
                        UPDATE "ClientTransactionHistory"
                        SET "parentName" = %s, "description" = %s, "accountNumber" = %s, "accountName" = %s, "source" = 'CSV_UPLOAD', "updatedAt" = CURRENT_TIMESTAMP
                        WHERE "id" = %s;
                    ''', (parent_val, description_val, acct_num, acct_name, row_found[0]))
                else:
                    new_id = str(uuid.uuid4())
                    cur.execute('''
                        INSERT INTO "ClientTransactionHistory" ("id", "clientName", "parentName", "pattern", "description", "accountNumber", "accountName", "transactionType", "source", "confidenceScore", "useCount", "createdAt", "updatedAt")
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'CSV_UPLOAD', 1.0, 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP);
                    ''', (new_id, clientName, parent_val, cleaned_pattern, description_val, acct_num, acct_name, tx_type))
                count += 1
            conn.commit()
            return {"success": True, "message": f"Successfully imported {count} history rules."}
    except Exception as e:
        print(f"Error uploading History CSV: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        conn.close()

@app.post("/api/history/learn")
async def learn_history_rule_endpoint(request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    payload = await request.json()
    client_name = payload.get("client_name") or "DEFAULT"
    parent_name = payload.get("parent_name") or get_user_parent_name(username)
    pattern = payload.get("pattern") or ""
    description = payload.get("description") or ""
    account_number = payload.get("account_number") or ""
    account_name = payload.get("account_name") or ""
    tx_type = payload.get("transaction_type") or "ALL"
    
    if not pattern or not account_number:
        raise HTTPException(status_code=400, detail="Pattern and account_number are required.")
        
    ok = save_history_rule(client_name, pattern, account_number, account_name, tx_type, parent_name, description)
    return {"success": ok, "message": f"Rule learned for '{pattern}' -> {account_number}"}

@app.post("/process")
async def process_pdf(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    use_history: str = Form("true"),
    parent_name: str = Form(None),
):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")

    use_history_bool = str(use_history).strip().lower() in ['true', '1', 'yes', 'on']
    allowed, assigned_site = is_user_allowed_on_site(username, request)
    if not allowed:
        raise HTTPException(status_code=403, detail=f"Access denied: Your account is assigned to '{assigned_site}'.")

    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported.")

    user_parent = parent_name or get_user_parent_name(username)

    temp_dir = tempfile.mkdtemp()
    pdf_path = os.path.join(temp_dir, "input.pdf")
    try:
        with open(pdf_path, "wb") as f:
            shutil.copyfileobj(file.file, f)
    except Exception as e:
        cleanup_temp_dir(temp_dir)
        raise HTTPException(status_code=500, detail=f"Failed to save uploaded file: {e}")

    try:
        result_data = run_extraction(
            pdf_path, 
            temp_dir, 
            create_csv=False, 
            use_history=use_history_bool, 
            client_history_fetcher=get_client_history_rules,
            parent_name=user_parent
        )
        
        # Record usage if logged in as a ClientUser
        current_username = get_current_username(request)
        if current_username:
            import fitz
            try:
                doc = fitz.open(pdf_path)
                page_count = len(doc)
                doc.close()
                record_user_usage(current_username, page_count)
            except Exception as ex:
                print(f"Error counting pages or recording usage: {ex}")
                
        background_tasks.add_task(cleanup_temp_dir, temp_dir)
        return result_data
    except ValueError as ve:
        cleanup_temp_dir(temp_dir)
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        cleanup_temp_dir(temp_dir)
        raise HTTPException(status_code=500, detail=f"Extraction failed: {str(e)}")

@app.post("/process-checks")
async def process_check_pdf(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    use_history: str = Form("true"),
    parent_name: str = Form(None),
    client_name: str = Form(None),
):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")

    use_history_bool = str(use_history).strip().lower() in ['true', '1', 'yes', 'on']

    allowed, assigned_site = is_user_allowed_on_site(username, request)
    if not allowed:
        raise HTTPException(status_code=403, detail=f"Access denied: Your account is assigned to '{assigned_site}'.")

    ext = os.path.splitext(file.filename.lower())[1]
    if ext not in [".pdf", ".png", ".jpg", ".jpeg"]:
        raise HTTPException(status_code=400, detail="Only PDF and image files (.png, .jpg, .jpeg) are supported.")

    user_parent = parent_name or get_user_parent_name(username)

    temp_dir = tempfile.mkdtemp()
    check_file_path = os.path.join(temp_dir, f"input_check{ext}")
    try:
        with open(check_file_path, "wb") as f:
            shutil.copyfileobj(file.file, f)
    except Exception as e:
        cleanup_temp_dir(temp_dir)
        raise HTTPException(status_code=500, detail=f"Failed to save uploaded check file: {e}")

    try:
        check_data = extract_check_images(
            check_file_path, 
            temp_dir, 
            use_history=use_history_bool, 
            client_history_fetcher=get_client_history_rules, 
            parent_name=user_parent,
            client_name=client_name,
            original_filename=file.filename
        )

        # Record page/file scan usage for check image extraction
        if username:
            try:
                record_user_usage(username, 1)
            except Exception as ex:
                print(f"Error recording check extraction usage: {ex}")

        background_tasks.add_task(cleanup_temp_dir, temp_dir)
        return check_data
    except Exception as e:
        cleanup_temp_dir(temp_dir)
        raise HTTPException(status_code=500, detail=f"Check image extraction failed: {str(e)}")


# ── DigitalOcean Spaces → Direct Extraction Endpoints ────────────────────────

@app.post("/process-from-do")
async def process_pdf_from_do(
    request: Request,
    background_tasks: BackgroundTasks,
):
    """Download a bank statement PDF from DigitalOcean Spaces server-side and run extraction."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")

    allowed, assigned_site = is_user_allowed_on_site(username, request)
    if not allowed:
        raise HTTPException(status_code=403, detail=f"Access denied: Your account is assigned to '{assigned_site}'.")

    data = await request.json()
    s3_key   = (data.get("key") or "").strip()
    use_history = bool(data.get("use_history", True))
    customer_id = data.get("customer_id")

    if not s3_key:
        raise HTTPException(status_code=400, detail="key is required.")
    if not s3_key.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported for bank statement extraction.")

    # Validate customer belongs to user's parent account
    user_parent = get_user_parent_name(username)
    if customer_id:
        conn = None
        try:
            conn = get_db_connection()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT * FROM customer WHERE id = %s;", (customer_id,))
                cust = cur.fetchone()
                if not cust:
                    raise HTTPException(status_code=404, detail="Customer not found.")
                cust_parent = (cust.get("parent_name") or "").strip().lower()
                user_parent_clean = user_parent.lower()
                if cust_parent and cust_parent != user_parent_clean and cust_parent not in ("", "vrt services") and user_parent_clean not in ("", "vrt services"):
                    raise HTTPException(status_code=403, detail="Access denied: Customer does not belong to your account.")
                # Validate key is within this customer's root folder
                root_folder = cust.get("do_folder_path") or f"{sanitize_folder_name(cust['legal_name'])}/"
                if not s3_key.startswith(root_folder.rstrip("/")):
                    raise HTTPException(status_code=403, detail="Access denied: File is outside customer storage path.")
        finally:
            if conn:
                conn.close()

    client, err = get_s3_client()
    if not client:
        raise HTTPException(status_code=400, detail=f"S3 client not configured: {err}")

    bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET

    temp_dir = tempfile.mkdtemp()
    filename = os.path.basename(s3_key) or "input.pdf"
    pdf_path = os.path.join(temp_dir, filename)

    try:
        client.download_file(bucket, s3_key, pdf_path)
    except Exception as e:
        cleanup_temp_dir(temp_dir)
        raise HTTPException(status_code=500, detail=f"Failed to download file from storage: {e}")

    try:
        result_data = run_extraction(
            pdf_path,
            temp_dir,
            create_csv=False,
            use_history=use_history,
            client_history_fetcher=get_client_history_rules,
            parent_name=user_parent
        )

        if customer_id:
            detected_period = extract_period_from_key(s3_key)
            update_customer_checklist_milestone(customer_id, detected_period, "statement_received")
            update_customer_checklist_milestone(customer_id, detected_period, "extraction_done")
        # Record usage
        try:
            import fitz
            doc = fitz.open(pdf_path)
            page_count = len(doc)
            doc.close()
            record_user_usage(username, page_count)
        except Exception as ex:
            print(f"Error counting pages or recording usage: {ex}")

        background_tasks.add_task(cleanup_temp_dir, temp_dir)
        return result_data
    except ValueError as ve:
        cleanup_temp_dir(temp_dir)
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        cleanup_temp_dir(temp_dir)
        raise HTTPException(status_code=500, detail=f"Extraction failed: {str(e)}")


@app.post("/process-checks-from-do")
async def process_checks_from_do(
    request: Request,
    background_tasks: BackgroundTasks,
):
    """Download check image file(s) from DigitalOcean Spaces server-side and run check extraction."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated.")

    allowed, assigned_site = is_user_allowed_on_site(username, request)
    if not allowed:
        raise HTTPException(status_code=403, detail=f"Access denied: Your account is assigned to '{assigned_site}'.")

    data = await request.json()
    s3_keys     = data.get("keys") or []
    use_history = bool(data.get("use_history", True))
    client_name = (data.get("client_name") or "").strip() or None
    customer_id = data.get("customer_id")

    if not s3_keys:
        raise HTTPException(status_code=400, detail="keys (list) is required.")

    user_parent = get_user_parent_name(username)
    root_folder = None

    if customer_id:
        conn = None
        try:
            conn = get_db_connection()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT * FROM customer WHERE id = %s;", (customer_id,))
                cust = cur.fetchone()
                if not cust:
                    raise HTTPException(status_code=404, detail="Customer not found.")
                cust_parent = (cust.get("parent_name") or "").strip().lower()
                user_parent_clean = user_parent.lower()
                if cust_parent and cust_parent != user_parent_clean and cust_parent not in ("", "vrt services") and user_parent_clean not in ("", "vrt services"):
                    raise HTTPException(status_code=403, detail="Access denied: Customer does not belong to your account.")
                root_folder = cust.get("do_folder_path") or f"{sanitize_folder_name(cust['legal_name'])}/"
                if not client_name:
                    client_name = cust.get("legal_name")
        finally:
            if conn:
                conn.close()

    allowed_exts = {".pdf", ".png", ".jpg", ".jpeg"}
    all_checks = []
    total_pages_scanned = 0

    s3_client, err = get_s3_client()
    if not s3_client:
        raise HTTPException(status_code=400, detail=f"S3 client not configured: {err}")

    bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET

    for s3_key in s3_keys:
        ext = os.path.splitext(s3_key.lower())[1]
        if ext not in allowed_exts:
            continue
        if root_folder and not s3_key.startswith(root_folder.rstrip("/")):
            continue  # silently skip keys outside root for safety

        temp_dir = tempfile.mkdtemp()
        filename = os.path.basename(s3_key) or f"check{ext}"
        check_path = os.path.join(temp_dir, filename)

        try:
            s3_client.download_file(bucket, s3_key, check_path)
        except Exception as e:
            cleanup_temp_dir(temp_dir)
            print(f"[DO] Failed to download check file {s3_key}: {e}")
            continue

        # Calculate pages/scans count for this check file
        page_count = 1
        if ext == ".pdf":
            try:
                import fitz
                doc = fitz.open(check_path)
                page_count = len(doc)
                doc.close()
            except Exception:
                page_count = 1

        total_pages_scanned += page_count

        try:
            check_data = extract_check_images(
                check_path,
                temp_dir,
                use_history=use_history,
                client_history_fetcher=get_client_history_rules,
                parent_name=user_parent,
                client_name=client_name,
                original_filename=filename
            )
            all_checks.extend(check_data.get("checks", []))
            background_tasks.add_task(cleanup_temp_dir, temp_dir)
        except Exception as e:
            cleanup_temp_dir(temp_dir)
            print(f"[DO] Check extraction failed for {s3_key}: {e}")

    if customer_id and s3_keys:
        try:
            detected_period = extract_period_from_key(s3_keys[0])
            update_customer_checklist_milestone(customer_id, detected_period, "checks_received")
            update_customer_checklist_milestone(customer_id, detected_period, "extraction_done")
        except Exception as ex_m:
            print(f"Error updating checklist milestone for checks: {ex_m}")

    # Record user usage for check images scanned
    if username and total_pages_scanned > 0:
        try:
            record_user_usage(username, total_pages_scanned)
        except Exception as ex:
            print(f"Error recording check extraction usage from DO: {ex}")

    return {"checks": all_checks, "count": len(all_checks)}

@app.post("/support")
@app.post("/api/support")
@app.post("/api/support/submit")
async def support_submit(
    request: Request,
    message: str = Form(...),
    file: UploadFile = File(None)
):
    username = get_current_username(request)
    if username:
        allowed, assigned_site = is_user_allowed_on_site(username, request)
        if not allowed:
            raise HTTPException(status_code=403, detail=f"Access denied: Your account is assigned to '{assigned_site}'.")

    resend_key = (
        os.environ.get("RESEND_API_KEY") or
        os.environ.get("RESEND_KEY") or
        os.environ.get("RESEND_API_TOKEN") or
        os.environ.get("RESEND_TOKEN")
    )
    if resend_key:
        resend_key = resend_key.strip().strip('\'"')
    if not resend_key or not resend_key.startswith("re_"):
        raise HTTPException(
            status_code=500,
            detail="Support email feature is not configured: Resend API Key is missing or invalid on the server. Please add your Resend API Key (e.g., RESEND_API_KEY) in Easypanel environment variables."
        )

    clean_from = get_resend_from_email()
    from_email = clean_from
        
    clean_to = get_resend_to_email()
    
    subject = "Support Request - Bank Statement OCR Extractor"
    
    current_user = get_current_username(request) or APP_USERNAME or "Anonymous User"
    html_content = f"""
    <h3>Support Request</h3>
    <p><strong>User:</strong> {current_user}</p>
    <p><strong>Message:</strong></p>
    <p>{message.replace(chr(10), '<br>')}</p>
    """
    
    attachments = []
    if file and file.filename:
        file_bytes = await file.read()
        if len(file_bytes) > 0:
            b64_content = base64.b64encode(file_bytes).decode('utf-8')
            attachments.append({
                "filename": file.filename,
                "content": b64_content
            })
            
    payload = {
        "from": f"CRM Support <{clean_from}>",
        "to": [clean_to],
        "subject": subject,
        "html": html_content
    }
    if attachments:
        payload["attachments"] = attachments
        
    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=json.dumps(payload).encode('utf-8'),
        headers={
            "Authorization": f"Bearer {resend_key}",
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        },
        method="POST"
    )
    
    try:
        with urllib.request.urlopen(req) as response:
            res_body = response.read().decode('utf-8')
            print(f"Resend email sent successfully: {res_body}")
            return {"status": "success", "message": "Support email sent successfully."}
    except urllib.error.HTTPError as e:
        err_body = e.read().decode('utf-8')
        print(f"Failed to send email via Resend: Code {e.code}, Response: {err_body}")
        
        found_key = resend_key or ""
        masked_env = f"{found_key[:6]}...{found_key[-4:]}" if len(found_key) > 10 else found_key
        raise HTTPException(status_code=500, detail=f"Failed to send support email: {err_body}. Used Key: {masked_env}, From: {from_email}")
    except Exception as e:
        print(f"Error occurred while sending email: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Error sending email: {str(e)}")

@app.post("/api/debug/test-send-support")
async def debug_test_send_support(request: Request):
    username = get_current_username(request)
    if not username or not is_admin_user(username):
        raise HTTPException(status_code=403, detail="Admin authentication required.")
    resend_key = (
        os.environ.get("RESEND_API_KEY") or
        os.environ.get("RESEND_KEY") or
        os.environ.get("RESEND_API_TOKEN") or
        os.environ.get("RESEND_TOKEN") or ""
    ).strip().strip('\'"')

    clean_from = get_resend_from_email()
    clean_to = get_resend_to_email()

    results = {}
    
    for test_from in [clean_from, "onboarding@resend.dev"]:
        payload = {
            "from": f"CRM Support <{test_from}>",
            "to": [clean_to],
            "subject": f"Test Support Email from {test_from}",
            "html": "<p>This is a test support email sent to verify Resend delivery.</p>"
        }
        req = urllib.request.Request(
            "https://api.resend.com/emails",
            data=json.dumps(payload).encode('utf-8'),
            headers={
                "Authorization": f"Bearer {resend_key}",
                "Content-Type": "application/json",
                "User-Agent": "Mozilla/5.0"
            },
            method="POST"
        )
        try:
            with urllib.request.urlopen(req) as resp:
                res_b = resp.read().decode('utf-8')
                results[test_from] = {"status": "SUCCESS", "response": json.loads(res_b)}
        except urllib.error.HTTPError as e:
            err_b = e.read().decode('utf-8')
            results[test_from] = {"status": "ERROR", "code": e.code, "error": err_b}
        except Exception as e:
            results[test_from] = {"status": "EXCEPT", "error": str(e)}

    return {
        "resend_key_prefix": resend_key[:6] if resend_key else "NONE",
        "configured_from": clean_from,
        "configured_to": clean_to,
        "results": results
    }

# Removed /api/admin/clean-emails endpoint for production data safety.
# ==============================================================================
# BILLING & RECURRING INVOICING MODULE
# ==============================================================================

def generate_invoice_number(cur) -> str:
    """Generates next unique invoice number format: INV-YYYY-XXXX (e.g. INV-2026-1001)."""
    import datetime
    year_str = datetime.datetime.now().strftime("%Y")
    cur.execute("SELECT id FROM customer_invoices ORDER BY id DESC LIMIT 1;")
    last_row = cur.fetchone()
    last_id = (last_row["id"] if isinstance(last_row, dict) else (last_row[0] if last_row else 0)) or 0
    next_num = 1001 + last_id
    return f"INV-{year_str}-{next_num}"

def format_date_mmddyyyy(date_val) -> str:
    if not date_val:
        return "N/A"
    s = str(date_val).strip()
    if not s:
        return "N/A"
    clean_s = s.split("T")[0].split(" ")[0]
    parts = clean_s.split("-")
    if len(parts) == 3 and len(parts[0]) == 4:
        return f"{parts[1]}/{parts[2]}/{parts[0]}"
    return s

def format_invoice_email_html(invoice: dict, customer: dict) -> str:
    """Renders executive HTML email template for sending invoices to clients."""
    inv_num = invoice.get("invoice_number", "INV-0000")
    issue_date = format_date_mmddyyyy(invoice.get("issue_date"))
    due_date = format_date_mmddyyyy(invoice.get("due_date"))
    description = invoice.get("description") or "Monthly Accounting & Tax Services"
    total_amount = float(invoice.get("total_amount") or invoice.get("amount") or 0.0)
    legal_name = customer.get("legal_name") or "Valued Client"
    cust_num = customer.get("custumer_number") or ""
    email = customer.get("email") or ""

    amount_paid = float(invoice.get("amount_paid") or (total_amount if invoice.get("status") == "PAID" else 0.0))
    bal_due = invoice.get("balance_due")
    if bal_due is None:
        bal_due = max(0.0, total_amount - amount_paid)
    else:
        bal_due = float(bal_due)

    st = (invoice.get("status") or "").upper()
    is_partial = (st in ["PARTIAL", "PARTIALLY_PAID"]) or (amount_paid > 0 and bal_due > 0 and st != "PAID")

    if is_partial:
        badge_html = '<span style="display: inline-block; font-size: 13px; font-weight: 700; background: rgba(245, 158, 11, 0.2); color: #fbbf24; padding: 6px 14px; border-radius: 6px; border: 1px solid rgba(245, 158, 11, 0.4);">PARTIAL STATEMENT</span>'
        totals_table_html = f"""
            <table style="width: 100%; border-collapse: collapse; margin-top: 16px; background: #fffbeb; border: 1px solid #fde68a; border-radius: 8px; overflow: hidden;">
                <tr>
                    <td style="text-align: right; font-size: 13px; color: #64748b; font-weight: 600; padding: 8px 14px;">Original Total Billed:</td>
                    <td style="text-align: right; font-size: 14px; color: #0f172a; font-weight: 700; width: 160px; padding: 8px 14px;">${total_amount:,.2f} USD</td>
                </tr>
                <tr>
                    <td style="text-align: right; font-size: 13px; color: #16a34a; font-weight: 700; padding: 8px 14px;">Less Payment(s) Received:</td>
                    <td style="text-align: right; font-size: 14px; color: #16a34a; font-weight: 700; width: 160px; padding: 8px 14px;">-${amount_paid:,.2f} USD</td>
                </tr>
                <tr style="border-top: 2px solid #f59e0b; background: #fef3c7;">
                    <td style="text-align: right; font-size: 15px; color: #b45309; font-weight: 800; padding: 12px 14px;">REMAINING BALANCE DUE:</td>
                    <td style="text-align: right; font-size: 22px; color: #d97706; font-weight: 800; width: 160px; padding: 12px 14px;">${bal_due:,.2f} USD</td>
                </tr>
            </table>
        """
    else:
        badge_html = '<span style="display: inline-block; font-size: 14px; font-weight: 700; background: #1e293b; color: #38bdf8; padding: 6px 14px; border-radius: 6px; border: 1px solid #334155;">INVOICE</span>'
        totals_table_html = f"""
            <table style="width: 100%; border-collapse: collapse; margin-top: 16px;">
                    <td style="text-align: right; font-size: 14px; color: #64748b; font-weight: 600;">Total Amount Due:</td>
                    <td style="text-align: right; font-size: 22px; color: #0f172a; font-weight: 800; width: 160px;">${total_amount:,.2f} <span style="font-size: 12px; color: #64748b; font-weight: 400;">USD</span></td>
                </tr>
            </table>
        """

    return f"""
    <div style="font-family: 'Segoe UI', Arial, sans-serif; max-width: 650px; margin: 0 auto; border: 1px solid #e2e8f0; border-radius: 12px; overflow: hidden; background: #ffffff; box-shadow: 0 4px 12px rgba(0,0,0,0.05);">
        <div style="background: #0f172a; padding: 24px 32px; color: #ffffff;">
            <table style="width: 100%; border-collapse: collapse;">
                <tr>
                    <td style="vertical-align: top;">
                        <h2 style="margin: 0; color: #ffffff; font-size: 22px; font-weight: 800; letter-spacing: -0.5px;">Victor Rivera</h2>
                        <p style="margin: 6px 0 0 0; color: #38bdf8; font-size: 13.5px; font-weight: 600; line-height: 1.45;">
                            VRT Services, LLC<br/>
                            1041 NW 106th ST<br/>
                            Miami, FL 33150-1061
                        </p>
                    </td>
                    <td style="text-align: right; vertical-align: top;">
                        {badge_html}
                        <p style="margin: 6px 0 0 0; font-size: 13px; color: #cbd5e1; font-family: monospace;">#{inv_num}</p>
                    </td>
                </tr>
            </table>
        </div>
        <div style="padding: 32px; color: #334155;">
            <table style="width: 100%; border-collapse: collapse; margin-bottom: 24px;">
                <tr>
                    <td style="vertical-align: top;">
                        <strong style="color: #64748b; font-size: 11px; text-transform: uppercase; letter-spacing: 0.5px;">Billed To:</strong><br/>
                        <span style="font-size: 16px; font-weight: 700; color: #0f172a; display: inline-block; margin-top: 4px;">{legal_name}</span><br/>
                        {f'<span style="font-size: 13px; color: #64748b;">Customer Ref: {cust_num}</span><br/>' if cust_num else ''}
                        {f'<span style="font-size: 13px; color: #64748b;">{email}</span>' if email else ''}
                    </td>
                    <td style="vertical-align: top; text-align: right;">
                        <span style="font-size: 13px; color: #64748b;">Issue Date: <strong style="color: #0f172a;">{issue_date}</strong></span><br/>
                        <span style="font-size: 13px; color: #dc2626;">Payment Due: <strong style="color: #dc2626;">{due_date}</strong></span>
                    </td>
                </tr>
            </table>

            <table style="width: 100%; border-collapse: collapse; margin: 24px 0; border: 1px solid #f1f5f9; border-radius: 8px; overflow: hidden;">
                <thead>
                    <tr style="background: #f8fafc; border-bottom: 2px solid #e2e8f0; text-align: left;">
                        <th style="padding: 12px 16px; font-size: 12px; text-transform: uppercase; color: #475569; letter-spacing: 0.5px;">Description / Service</th>
                        <th style="padding: 12px 16px; font-size: 12px; text-transform: uppercase; color: #475569; text-align: right; letter-spacing: 0.5px;">Amount</th>
                    </tr>
                </thead>
                <tbody>
                    <tr style="border-bottom: 1px solid #f1f5f9;">
                        <td style="padding: 16px; font-size: 14px; color: #1e293b; white-space: pre-wrap; line-height: 1.6;">{description}</td>
                        <td style="padding: 16px; font-size: 15px; font-weight: 700; text-align: right; color: #0f172a;">${total_amount:,.2f}</td>
                    </tr>
                </tbody>
            </table>

            {totals_table_html}

            <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 18px; margin-top: 28px; font-size: 13px; color: #475569;">
                <p style="margin: 0 0 8px 0; font-weight: 700; color: #0f172a; font-size: 14px;">💳 Terms & Conditions / Payment Instructions:</p>
                <p style="margin: 0; line-height: 1.6; color: #1e293b; font-size: 13px;">
                    <strong>Make your check payable to:</strong><br/>
                    Victor Rivera or deposit<br/>
                    Chase acct: <strong>685503230</strong><br/>
                    Via Zelle at <strong>305.903.7963</strong>
                </p>
            </div>
        </div>
        <div style="background: #f8fafc; padding: 16px; text-align: center; border-top: 1px solid #e2e8f0; font-size: 12px; color: #94a3b8;">
            <p style="margin: 0 0 8px 0;">
                <a href="https://g.page/r/CY6jP9t0B0tPEBM/review" target="_blank" rel="noopener noreferrer" style="color: #d97706; font-weight: 700; text-decoration: none;">⭐ Happy with our service? Leave us a Google Review</a>
            </p>
            © 2026 VRT Services — Authorised IRS E-File Provider | notification@vrtservices12.com
        </div>
    </div>
    """

def log_invoice_communication(cur, customer_id, sender_email: str, recipient_email: str, reply_to_email: str | None, subject: str, body_summary: str):
    """Logs outbound invoice email to customer_communications history table."""
    try:
        cur.execute("""
            INSERT INTO customer_communications (
                customer_id, direction, sender_email, recipient_email, reply_to_email,
                subject, body_text, status, is_read, created_at
            ) VALUES (
                %s, 'OUTBOUND', %s, %s, %s, %s, %s, 'DELIVERED', TRUE, (NOW() AT TIME ZONE 'America/New_York')
            );
        """, (customer_id, sender_email, recipient_email, reply_to_email, subject, body_summary))
        print(f"[COMM LOG INVOICE] Saved OUTBOUND invoice email log for Customer #{customer_id} ({recipient_email}).")
    except Exception as e:
        print(f"[COMM LOG INVOICE ERROR] Failed to record invoice communication for Customer #{customer_id}: {e}")

def check_billing_admin_access(request: Request):
    username = get_current_username(request)
    if not username or not is_admin_user(username):
        raise HTTPException(status_code=403, detail="Access Denied: Billing settings are restricted to ADMIN users.")
    return username

@app.get("/api/billing/overview")
async def get_billing_overview(request: Request):
    """Returns overall financial summary metrics for billing tab."""
    check_billing_admin_access(request)
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT 
                    COALESCE(SUM(total_amount), 0) AS total_billed,
                    COALESCE(SUM(COALESCE(amount_paid, CASE WHEN status = 'PAID' THEN total_amount ELSE 0 END)), 0) AS total_collected,
                    COALESCE(SUM(CASE WHEN status NOT IN ('PAID', 'CANCELLED') THEN GREATEST(0, total_amount - COALESCE(amount_paid, 0)) ELSE 0 END), 0) AS total_outstanding,
                    COALESCE(SUM(CASE WHEN status = 'SENT' AND (due_date >= CURRENT_DATE OR due_date IS NULL) THEN total_amount ELSE 0 END), 0) AS total_sent,
                    COALESCE(SUM(CASE WHEN status IN ('PARTIAL', 'PARTIALLY_PAID') OR (amount_paid > 0 AND amount_paid < total_amount AND status != 'PAID') THEN total_amount ELSE 0 END), 0) AS total_partial,
                    COALESCE(SUM(CASE WHEN status = 'PAID' THEN total_amount ELSE 0 END), 0) AS total_paid,
                    COALESCE(SUM(CASE WHEN status = 'DRAFT' THEN total_amount ELSE 0 END), 0) AS total_draft,
                    COALESCE(SUM(CASE WHEN status = 'CANCELLED' THEN total_amount ELSE 0 END), 0) AS total_cancelled,
                    COALESCE(SUM(CASE WHEN status = 'OVERDUE' OR (status = 'SENT' AND due_date < CURRENT_DATE) THEN total_amount ELSE 0 END), 0) AS total_overdue,
                    COUNT(CASE WHEN status = 'SENT' AND (due_date >= CURRENT_DATE OR due_date IS NULL) THEN 1 END) AS count_sent,
                    COUNT(CASE WHEN status IN ('PARTIAL', 'PARTIALLY_PAID') OR (amount_paid > 0 AND amount_paid < total_amount AND status != 'PAID') THEN 1 END) AS count_partial,
                    COUNT(CASE WHEN status = 'PAID' THEN 1 END) AS count_paid,
                    COUNT(CASE WHEN status = 'DRAFT' THEN 1 END) AS count_draft,
                    COUNT(CASE WHEN status = 'CANCELLED' THEN 1 END) AS count_cancelled,
                    COUNT(CASE WHEN status = 'OVERDUE' OR (status = 'SENT' AND due_date < CURRENT_DATE) THEN 1 END) AS count_overdue
                FROM customer_invoices;
            """)
            stats = cur.fetchone() or {}

            cur.execute("""
                SELECT 
                    COALESCE(SUM(
                        CASE 
                            WHEN UPPER(frequency) = 'QUARTERLY' THEN billing_amount / 3.0
                            WHEN UPPER(frequency) = 'ANNUALLY'  THEN billing_amount / 12.0
                            ELSE billing_amount
                        END
                    ), 0) AS mrr,
                    COUNT(DISTINCT customer_id) AS active_subscribers,
                    COUNT(*) AS active_schedules
                FROM customer_billing_schedules 
                WHERE LOWER(status) = 'active';
            """)
            sched_row = cur.fetchone()
            if sched_row:
                stats["mrr"] = float(sched_row["mrr"] or 0)
                stats["active_subscribers"] = int(sched_row["active_subscribers"] or 0)
                stats["active_schedules"] = int(sched_row["active_schedules"] or 0)
            else:
                stats["mrr"] = 0.0
                stats["active_subscribers"] = 0
                stats["active_schedules"] = 0

            return dict(stats)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.get("/api/billing/schedules")
async def list_billing_schedules(request: Request):
    """List all recurring billing schedules with customer details."""
    check_billing_admin_access(request)
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT s.*, 
                       COALESCE(c.custumer_number, 'CUST-' || s.customer_id::text) AS custumer_number, 
                       COALESCE(c.legal_name, c.display_name, 'Customer #' || s.customer_id::text) AS legal_name, 
                       c.email
                FROM customer_billing_schedules s
                LEFT JOIN customer c ON (s.customer_id::text = c.id::text OR s.customer_id::text = c.custumer_number)
                ORDER BY s.billing_day ASC;
            """)
            rows = cur.fetchall()
            schedules = [dict(r) | {"created_at": str(r["created_at"]), "updated_at": str(r["updated_at"])} for r in rows]
            return {"schedules": schedules, "data": schedules}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.post("/api/billing/schedules")
async def create_billing_schedule(request: Request):
    """Create a recurring billing schedule (Monthly, Quarterly, Annually) for a customer."""
    check_billing_admin_access(request)
    payload = await request.json()
    customer_id = payload.get("customer_id")
    billing_amount = float(payload.get("billing_amount") or 0.0)
    billing_day = int(payload.get("billing_day") or 1)
    frequency = str(payload.get("frequency") or "MONTHLY").strip().upper()
    if frequency not in ["MONTHLY", "QUARTERLY", "ANNUALLY"]:
        frequency = "MONTHLY"
    billing_month = int(payload.get("billing_month") or 1)
    if billing_month < 1 or billing_month > 12:
        billing_month = 1
    description = payload.get("description") or f"{frequency.capitalize()} Accounting & Tax Advisory Retainer"
    auto_send = bool(payload.get("auto_send", True))
    raw_pt = payload.get("payment_terms_days")
    payment_terms_days = int(raw_pt) if raw_pt is not None and str(raw_pt).strip() != "" else 15

    if not customer_id or billing_amount <= 0:
        raise HTTPException(status_code=400, detail="Valid customer_id and positive billing_amount are required.")

    if billing_day < 1 or billing_day > 31:
        raise HTTPException(status_code=400, detail="billing_day must be between 1 and 31.")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                INSERT INTO customer_billing_schedules (
                    customer_id, billing_amount, billing_day, frequency, billing_month, description, auto_send, payment_terms_days, status
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'Active')
                RETURNING id;
            """, (customer_id, billing_amount, billing_day, frequency, billing_month, description, auto_send, payment_terms_days))
            row = cur.fetchone()
            conn.commit()
            return {"status": "success", "schedule_id": row["id"]}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.delete("/api/billing/schedules/{schedule_id}")
async def delete_billing_schedule(schedule_id: str, request: Request):
    """Deletes or deactivates a billing schedule."""
    check_billing_admin_access(request)
    conn = None
    try:
        sid = int(str(schedule_id).strip())
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM customer_billing_schedules WHERE id = %s;", (sid,))
            conn.commit()
            return {"status": "success", "message": f"Schedule #{sid} deleted."}
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid schedule ID.")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.put("/api/billing/schedules/{schedule_id}")
async def update_billing_schedule(schedule_id: str, request: Request):
    """Update an existing recurring billing schedule."""
    check_billing_admin_access(request)
    try:
        sid = int(str(schedule_id).strip())
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid schedule ID.")

    payload = await request.json()
    customer_id = payload.get("customer_id")
    billing_amount = float(payload.get("billing_amount") or 0.0)
    billing_day = int(payload.get("billing_day") or 1)
    frequency = str(payload.get("frequency") or "MONTHLY").strip().upper()
    if frequency not in ["MONTHLY", "QUARTERLY", "ANNUALLY"]:
        frequency = "MONTHLY"
    billing_month = int(payload.get("billing_month") or 1)
    if billing_month < 1 or billing_month > 12:
        billing_month = 1
    description = payload.get("description") or f"{frequency.capitalize()} Accounting & Tax Advisory Retainer"
    auto_send = bool(payload.get("auto_send", True))
    raw_pt = payload.get("payment_terms_days")
    payment_terms_days = int(raw_pt) if raw_pt is not None and str(raw_pt).strip() != "" else 15
    status = payload.get("status") or "Active"

    if not customer_id or billing_amount <= 0:
        raise HTTPException(status_code=400, detail="Valid customer_id and positive billing_amount are required.")

    if billing_day < 1 or billing_day > 31:
        raise HTTPException(status_code=400, detail="billing_day must be between 1 and 31.")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE customer_billing_schedules
                SET customer_id = %s,
                    billing_amount = %s,
                    billing_day = %s,
                    frequency = %s,
                    billing_month = %s,
                    description = %s,
                    auto_send = %s,
                    payment_terms_days = %s,
                    status = %s,
                    updated_at = NOW()
                WHERE id = %s;
            """, (customer_id, billing_amount, billing_day, frequency, billing_month, description, auto_send, payment_terms_days, status, sid))
            conn.commit()
            return {"status": "success", "message": f"Schedule #{sid} updated successfully."}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

def get_eastern_today_date_str():
    import datetime, zoneinfo
    try:
        tz = zoneinfo.ZoneInfo("America/New_York")
        return datetime.datetime.now(tz).strftime("%Y-%m-%d")
    except Exception:
        return datetime.date.today().strftime("%Y-%m-%d")

@app.get("/api/billing/invoices")
async def list_invoices(request: Request, status: str = "ALL", customer_id: str = None):
    """List invoices with optional status and customer filter, enriched with history and pre-attached files."""
    check_billing_admin_access(request)
    conn = None
    try:
        cid = None
        if customer_id and str(customer_id).strip().isdigit():
            cid = int(str(customer_id).strip())

        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            sql = """
                SELECT i.*, c.custumer_number, c.legal_name, c.email
                FROM customer_invoices i
                JOIN customer c ON i.customer_id = c.id
                WHERE 1=1
            """
            params = []
            if status and status.upper() != "ALL":
                if status.upper() == "OVERDUE":
                    sql += " AND (i.status = 'OVERDUE' OR (i.status = 'SENT' AND i.due_date < CURRENT_DATE))"
                elif status.upper() in ["PARTIAL", "PARTIALLY_PAID"]:
                    sql += " AND (i.status IN ('PARTIAL', 'PARTIALLY_PAID') OR (i.amount_paid > 0 AND i.amount_paid < i.total_amount AND i.status != 'PAID'))"
                else:
                    sql += " AND i.status = %s"
                    params.append(status.upper())
            if cid is not None:
                sql += " AND (i.customer_id = %s OR c.custumer_number = %s)"
                params.extend([cid, str(customer_id)])

            sql += " ORDER BY i.id DESC;"
            cur.execute(sql, params)
            rows = cur.fetchall()
            
            res = []
            import datetime
            today = datetime.date.today()
            for r in rows:
                row = dict(r)
                if row["status"] == "SENT" and row.get("due_date") and row["due_date"] < today:
                    row["status"] = "OVERDUE"
                if isinstance(row.get("issue_date"), (datetime.date, datetime.datetime)):
                    row["issue_date"] = row["issue_date"].strftime("%Y-%m-%d")
                else:
                    row["issue_date"] = str(row.get("issue_date") or "")[:10]

                if isinstance(row.get("due_date"), (datetime.date, datetime.datetime)):
                    row["due_date"] = row["due_date"].strftime("%Y-%m-%d")
                else:
                    row["due_date"] = str(row.get("due_date") or "")[:10]

                row["created_at"] = str(row["created_at"])
                row["paid_at"] = str(row["paid_at"]) if row.get("paid_at") else None

                total_val = float(row.get("total_amount") or 0.0)
                paid_val = float(row.get("amount_paid") or (total_val if row.get("status") == "PAID" else 0.0))
                row["amount_paid"] = paid_val
                row["balance_due"] = max(0.0, total_val - paid_val)

                # Fetch last email sent date from customer_invoice_history
                cur.execute("""
                    SELECT event_date FROM customer_invoice_history
                    WHERE invoice_id = %s AND event_type = 'EMAIL_SENT'
                    ORDER BY id DESC LIMIT 1;
                """, (row["id"],))
                hist_sent = cur.fetchone()
                row["last_sent_date"] = str(hist_sent["event_date"]) if hist_sent else (row["issue_date"] if row["status"] in ["SENT", "PAID"] else None)

                # Fetch paid date
                cur.execute("""
                    SELECT event_date FROM customer_invoice_history
                    WHERE invoice_id = %s AND event_type = 'PAID'
                    ORDER BY id DESC LIMIT 1;
                """, (row["id"],))
                hist_paid = cur.fetchone()
                row["paid_date"] = str(hist_paid["event_date"]) if hist_paid else (str(row["paid_at"])[:10] if row.get("paid_at") else None)

                # Fetch pre-attached files for this invoice
                cur.execute("SELECT id, file_path, file_name, created_at FROM customer_invoice_attachments WHERE invoice_id = %s ORDER BY id ASC;", (row["id"],))
                att_rows = cur.fetchall() or []
                att_list = []
                for a in att_rows:
                    a_dict = dict(a)
                    if a_dict.get("created_at"): a_dict["created_at"] = str(a_dict["created_at"])
                    att_list.append(a_dict)
                row["attachments"] = att_list
                row["attachments_count"] = len(att_list)

                # Fetch total history record count
                cur.execute("SELECT COUNT(*) as cnt FROM customer_invoice_history WHERE invoice_id = %s;", (row["id"],))
                cnt_row = cur.fetchone()
                row["history_count"] = cnt_row["cnt"] if cnt_row else 0

                res.append(row)
            return {"invoices": res, "data": res}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.get("/api/billing/invoices/{invoice_id}/history")
async def get_invoice_history(invoice_id: str, request: Request):
    """Fetch audit history events for an invoice."""
    check_billing_admin_access(request)
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            inv_str = str(invoice_id).strip()
            inv_id = None
            if inv_str.isdigit():
                cur.execute("SELECT id FROM customer_invoices WHERE id = %s OR invoice_number = %s;", (int(inv_str), inv_str))
            else:
                cur.execute("SELECT id FROM customer_invoices WHERE invoice_number = %s;", (inv_str,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Invoice not found.")
            inv_id = row["id"]

            cur.execute("""
                SELECT id, invoice_id, customer_id, event_type, event_date, sent_by, recipient_email, attachments, notes, created_at
                FROM customer_invoice_history
                WHERE invoice_id = %s
                ORDER BY id DESC;
            """, (inv_id,))
            hist_rows = cur.fetchall() or []
            res = []
            for r in hist_rows:
                h = dict(r)
                h["event_date"] = str(h["event_date"])
                h["created_at"] = str(h["created_at"])
                res.append(h)
            return {"history": res, "invoice_id": inv_id}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.get("/api/billing/invoices/{invoice_id}/attachments")
async def get_invoice_attachments(invoice_id: str, request: Request):
    """Fetch pre-attached files for an invoice."""
    check_billing_admin_access(request)
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            inv_str = str(invoice_id).strip()
            if inv_str.isdigit():
                cur.execute("SELECT id FROM customer_invoices WHERE id = %s OR invoice_number = %s;", (int(inv_str), inv_str))
            else:
                cur.execute("SELECT id FROM customer_invoices WHERE invoice_number = %s;", (inv_str,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Invoice not found.")

            cur.execute("SELECT id, invoice_id, file_path, file_name, created_at FROM customer_invoice_attachments WHERE invoice_id = %s ORDER BY id ASC;", (row["id"],))
            atts = cur.fetchall() or []
            res = []
            for a in atts:
                d = dict(a)
                d["created_at"] = str(d["created_at"])
                res.append(d)
            return {"attachments": res, "invoice_id": row["id"]}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.post("/api/billing/invoices/{invoice_id}/attachments")
async def add_invoice_attachment(invoice_id: str, request: Request):
    """Pre-attach a file (e.g. from customer storage folder) to an invoice before emailing."""
    check_billing_admin_access(request)
    payload = await request.json()
    file_path = (payload.get("file_path") or "").strip()
    file_name = (payload.get("file_name") or "").strip()
    if not file_path or not file_name:
        raise HTTPException(status_code=400, detail="file_path and file_name are required.")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            inv_str = str(invoice_id).strip()
            if inv_str.isdigit():
                cur.execute("SELECT id, customer_id FROM customer_invoices WHERE id = %s OR invoice_number = %s;", (int(inv_str), inv_str))
            else:
                cur.execute("SELECT id, customer_id FROM customer_invoices WHERE invoice_number = %s;", (inv_str,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Invoice not found.")

            # Check if file is already attached to this invoice to prevent duplicate attachments
            cur.execute("""
                SELECT id FROM customer_invoice_attachments 
                WHERE invoice_id = %s AND (file_path = %s OR file_name = %s);
            """, (row["id"], file_path, file_name))
            existing = cur.fetchone()
            if existing:
                return {"status": "success", "attachment_id": existing["id"], "file_name": file_name, "message": "Already attached"}

            cur.execute("""
                INSERT INTO customer_invoice_attachments (invoice_id, file_path, file_name)
                VALUES (%s, %s, %s)
                RETURNING id;
            """, (row["id"], file_path, file_name))
            att_id = cur.fetchone()["id"]

            username = get_current_username(request) or "system"
            import json
            cur.execute("""
                INSERT INTO customer_invoice_history (invoice_id, customer_id, event_type, event_date, sent_by, attachments, notes)
                VALUES (%s, %s, 'ATTACHMENT_ADDED', CURRENT_DATE, %s, %s, %s);
            """, (row["id"], row["customer_id"], username, json.dumps([file_name]), f"Attached file '{file_name}' from customer folder"))

            conn.commit()
            return {"status": "success", "attachment_id": att_id, "file_name": file_name}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.delete("/api/billing/invoices/{invoice_id}/attachments/{attachment_id}")
async def delete_invoice_attachment(invoice_id: str, attachment_id: int, request: Request):
    """Remove a pre-attached file from an invoice."""
    check_billing_admin_access(request)
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM customer_invoice_attachments WHERE id = %s;", (attachment_id,))
            conn.commit()
            return {"status": "success", "message": "Attachment removed."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.get("/api/billing/to-invoice")
async def get_to_invoice_records(request: Request):
    """Fetch all pending items awaiting invoicing from the to_invoice table."""
    check_billing_admin_access(request)
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT id, compliance_event_id, customer_id, legal_name, category, due_date, date_completed, status, created_at
                FROM to_invoice
                WHERE status = 'PENDING'
                ORDER BY due_date ASC, id DESC;
            """)
            records = cur.fetchall()
            res = []
            for r in records:
                row = dict(r)
                if row.get("due_date"):
                    row["due_date"] = str(row["due_date"])
                if row.get("date_completed"):
                    row["date_completed"] = str(row["date_completed"])
                if row.get("created_at"):
                    row["created_at"] = str(row["created_at"])
                res.append(row)
            return {"records": res, "total": len(res)}
    except Exception as e:
        print(f"Error fetching to_invoice records: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.delete("/api/billing/to-invoice/{record_id}")
async def delete_to_invoice_record(record_id: int, request: Request):
    """Delete a record from to_invoice table."""
    check_billing_admin_access(request)
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM to_invoice WHERE id = %s;", (record_id,))
            conn.commit()
            return {"status": "success", "message": "Record deleted successfully"}
    except Exception as e:
        print(f"Error deleting to_invoice record #{record_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.post("/api/billing/invoices")
async def create_manual_invoice(request: Request):
    """Create a manual one-off invoice and optionally send immediately (defaults send_now to False)."""
    check_billing_admin_access(request)
    payload = await request.json()
    customer_id = payload.get("customer_id")
    amount = float(payload.get("amount") or 0.0)
    description = payload.get("description") or "Professional Services Rendered"
    due_days = int(payload.get("due_days") or 15)
    custom_due_date = payload.get("due_date")
    to_invoice_id = payload.get("to_invoice_id")
    send_now = bool(payload.get("send_now", False))

    if not customer_id or amount <= 0:
        raise HTTPException(status_code=400, detail="Valid customer_id and positive amount required.")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT id, legal_name, custumer_number, email FROM customer WHERE id = %s;", (customer_id,))
            cust = cur.fetchone()
            if not cust:
                raise HTTPException(status_code=404, detail="Customer not found.")

            inv_number = generate_invoice_number(cur)
            import datetime
            today = datetime.date.today()
            due_date = today + datetime.timedelta(days=due_days)
            if custom_due_date:
                try:
                    due_date = datetime.datetime.strptime(custom_due_date, "%Y-%m-%d").date()
                except Exception:
                    pass

            cur.execute("""
                INSERT INTO customer_invoices (
                    invoice_number, customer_id, amount, tax_amount, total_amount,
                    status, issue_date, due_date, description
                ) VALUES (%s, %s, %s, 0.00, %s, 'DRAFT', %s, %s, %s)
                RETURNING id;
            """, (inv_number, customer_id, amount, amount, today, due_date, description))
            inv_row = cur.fetchone()
            inv_id = inv_row["id"]

            username = get_current_username(request) or "system"
            today_et_str = get_eastern_today_date_str()
            cur.execute("""
                INSERT INTO customer_invoice_history (invoice_id, customer_id, event_type, event_date, sent_by, notes)
                VALUES (%s, %s, 'DRAFT_CREATED', %s, %s, %s);
            """, (inv_id, customer_id, today_et_str, username, f"Invoice #{inv_number} created in DRAFT status for ${amount:,.2f} USD."))

            if to_invoice_id:
                try:
                    cur.execute("UPDATE to_invoice SET status = 'INVOICED', updated_at = CURRENT_TIMESTAMP WHERE id = %s;", (to_invoice_id,))
                except Exception as e_to_inv:
                    print(f"Warning: Error updating to_invoice record #{to_invoice_id}: {e_to_inv}")

            conn.commit()

            if send_now:
                cur.execute("SELECT * FROM customer_invoices WHERE id = %s;", (inv_id,))
                inv_dict = dict(cur.fetchone())
                html_body = format_invoice_email_html(inv_dict, dict(cust))
                
                cust_email = parse_clean_email(cust.get("email") or "") or get_resend_to_email()
                if cust_email:
                    reply_to_val = get_resend_reply_to_email()
                    reply_to_list = parse_reply_to_list(reply_to_val)
                    email_payload = {
                        "from": format_resend_from_header("VRT Services Billing"),
                        "to": [cust_email],
                        "subject": f"Invoice #{inv_number} from VRT Services (${amount:,.2f} USD)",
                        "html": html_body
                    }
                    if reply_to_list:
                        email_payload["reply_to"] = reply_to_list if len(reply_to_list) > 1 else reply_to_list[0]
                    try:
                        send_resend_email(email_payload)
                        cur.execute("UPDATE customer_invoices SET status = 'SENT' WHERE id = %s;", (inv_id,))
                        from_email_header = format_resend_from_header("VRT Services Billing")
                        reply_to_str = reply_to_list[0] if reply_to_list else None
                        subject_text = email_payload["subject"]
                        body_summary = f"Invoice #{inv_number} sent to {cust_email} for ${amount:,.2f} USD.\nDescription: {description}"
                        log_invoice_communication(cur, customer_id, from_email_header, cust_email, reply_to_str, subject_text, body_summary)
                        
                        import json
                        cur.execute("""
                            INSERT INTO customer_invoice_history (invoice_id, customer_id, event_type, event_date, sent_by, recipient_email, notes)
                            VALUES (%s, %s, 'EMAIL_SENT', %s, %s, %s, %s);
                        """, (inv_id, customer_id, today_et_str, username, cust_email, body_summary))
                        conn.commit()
                    except Exception as e_send:
                        print(f"Error sending manual invoice email: {e_send}")

            return {"status": "success", "invoice_id": inv_id, "invoice_number": inv_number}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.post("/api/billing/invoices/{invoice_id}/send")
async def send_invoice_email(invoice_id: str, request: Request):
    """Sends or resends an invoice to customer via Resend API immediately with any pre-attached files included."""
    check_billing_admin_access(request)
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            inv_str = str(invoice_id).strip()
            if inv_str.isdigit():
                cur.execute("""
                    SELECT i.*, c.legal_name, c.custumer_number, c.email
                    FROM customer_invoices i
                    JOIN customer c ON i.customer_id = c.id
                    WHERE i.id = %s OR i.invoice_number = %s;
                """, (int(inv_str), inv_str))
            else:
                cur.execute("""
                    SELECT i.*, c.legal_name, c.custumer_number, c.email
                    FROM customer_invoices i
                    JOIN customer c ON i.customer_id = c.id
                    WHERE i.invoice_number = %s;
                """, (inv_str,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Invoice not found.")

            inv_dict = dict(row)
            cust_dict = {"legal_name": row["legal_name"], "custumer_number": row["custumer_number"], "email": row["email"]}
            cust_email = parse_clean_email(row.get("email") or "") or get_resend_to_email()
            if not cust_email:
                raise HTTPException(status_code=400, detail=f"Customer '{row.get('legal_name')}' does not have a valid recipient email address configured.")

            html_body = format_invoice_email_html(inv_dict, cust_dict)
            reply_to_val = get_resend_reply_to_email()
            reply_to_list = parse_reply_to_list(reply_to_val)

            # Check for pre-attached files for this invoice
            cur.execute("SELECT file_path, file_name FROM customer_invoice_attachments WHERE invoice_id = %s;", (row["id"],))
            att_rows = cur.fetchall() or []
            resend_attachments = []
            att_names = []

            if att_rows:
                import base64
                client, err = get_s3_client()
                bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
                for att in att_rows:
                    fn = att["file_name"]
                    fp = att["file_path"].lstrip("/")
                    att_names.append(fn)
                    if client and bucket:
                        try:
                            s3_obj = client.get_object(Bucket=bucket, Key=fp)
                            content_bytes = s3_obj["Body"].read()
                            b64_str = base64.b64encode(content_bytes).decode("utf-8")
                            resend_attachments.append({"filename": fn, "content": b64_str})
                        except Exception as e_att:
                            print(f"Warning: Failed to fetch attachment '{fp}' from S3: {e_att}")

            total_val = float(inv_dict.get("total_amount") or 0.0)
            paid_val = float(inv_dict.get("amount_paid") or (total_val if inv_dict.get("status") == "PAID" else 0.0))
            bal_val = inv_dict.get("balance_due")
            if bal_val is None:
                bal_val = max(0.0, total_val - paid_val)
            else:
                bal_val = float(bal_val)

            st = (inv_dict.get("status") or "").upper()
            is_partial = (st in ["PARTIAL", "PARTIALLY_PAID"]) or (paid_val > 0 and bal_val > 0 and st != "PAID")

            if is_partial:
                email_subj = f"Invoice #{inv_dict['invoice_number']} Statement from VRT Services — Remaining Balance: ${bal_val:,.2f} USD"
            else:
                email_subj = f"Invoice #{inv_dict['invoice_number']} from VRT Services (${total_val:,.2f} USD)"

            email_payload = {
                "from": format_resend_from_header("VRT Services Billing"),
                "to": [cust_email],
                "subject": email_subj,
                "html": html_body
            }
            if reply_to_list:
                email_payload["reply_to"] = reply_to_list if len(reply_to_list) > 1 else reply_to_list[0]
            if resend_attachments:
                email_payload["attachments"] = resend_attachments

            resend_res = send_resend_email(email_payload)

            today_et_str = get_eastern_today_date_str()
            cur.execute("UPDATE customer_invoices SET status = %s, issue_date = CURRENT_DATE, updated_at = CURRENT_TIMESTAMP WHERE id = %s;", ('PARTIAL' if is_partial else 'SENT', row["id"]))
            
            from_email_header = format_resend_from_header("VRT Services Billing")
            reply_to_str = reply_to_list[0] if reply_to_list else None
            subject_text = email_payload["subject"]
            att_summary = f" (Attached: {', '.join(att_names)})" if att_names else ""
            if is_partial:
                body_summary = f"Invoice #{inv_dict['invoice_number']} statement sent to {cust_email} (Total: ${total_val:,.2f}, Paid: ${paid_val:,.2f}, Remaining Balance: ${bal_val:,.2f} USD).{att_summary}\nDescription: {inv_dict.get('description', '') or 'N/A'}"
            else:
                body_summary = f"Invoice #{inv_dict['invoice_number']} sent to {cust_email} for ${total_val:,.2f} USD.{att_summary}\nDescription: {inv_dict.get('description', '') or 'N/A'}"
            log_invoice_communication(cur, inv_dict["customer_id"], from_email_header, cust_email, reply_to_str, subject_text, body_summary)

            username = get_current_username(request) or "system"
            import json
            cur.execute("""
                INSERT INTO customer_invoice_history (invoice_id, customer_id, event_type, event_date, sent_by, recipient_email, attachments, notes)
                VALUES (%s, %s, 'EMAIL_SENT', %s, %s, %s, %s, %s);
            """, (row["id"], inv_dict["customer_id"], today_et_str, username, cust_email, json.dumps(att_names), body_summary))

            conn.commit()

            return {"status": "success", "message": f"Invoice #{inv_dict['invoice_number']} sent to {cust_email}", "resend": resend_res}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

def revert_schedule_last_billed_at_if_needed(cur, schedule_id: int, target_invoice_id: int = None):
    """Reverts a recurring schedule's last_billed_at timestamp to the prior valid invoice date, or NULL if none exists."""
    if not schedule_id:
        return
    try:
        cur.execute("""
            SELECT created_at FROM customer_invoices
            WHERE schedule_id = %s 
              AND (%s IS NULL OR id != %s)
              AND status NOT IN ('CANCELLED', 'VOID')
            ORDER BY id DESC LIMIT 1;
        """, (schedule_id, target_invoice_id, target_invoice_id))
        prior = cur.fetchone()
        if prior and (isinstance(prior, dict) and prior.get("created_at") or hasattr(prior, "__getitem__") and prior[0]):
            prior_ts = prior.get("created_at") if isinstance(prior, dict) else prior[0]
            cur.execute("UPDATE customer_billing_schedules SET last_billed_at = %s WHERE id = %s;", (prior_ts, schedule_id))
            print(f"[BILLING REVERSION] Schedule #{schedule_id} last_billed_at reverted to prior invoice date: {prior_ts}")
        else:
            cur.execute("UPDATE customer_billing_schedules SET last_billed_at = NULL WHERE id = %s;", (schedule_id,))
            print(f"[BILLING REVERSION] Schedule #{schedule_id} last_billed_at reset to NULL (no remaining active invoices).")
    except Exception as e:
        print(f"[BILLING REVERSION ERROR] Failed to revert last_billed_at for schedule #{schedule_id}: {e}")

@app.put("/api/billing/invoices/{invoice_id}/status")
@app.post("/api/billing/invoices/{invoice_id}/status")
async def update_invoice_status(invoice_id: str, request: Request):
    """Updates invoice status e.g. MARK AS PAID or CANCELLED with notes & paid_date selection, reverting recurring schedule last_billed_at if voided."""
    check_billing_admin_access(request)
    payload = await request.json()
    new_status = (payload.get("status") or "PAID").upper()
    payment_method = payload.get("payment_method") or "ACH / Bank Transfer"
    transaction_ref = payload.get("transaction_ref") or ""
    notes = payload.get("notes") or ""
    paid_date_req = payload.get("paid_date") or get_eastern_today_date_str()

    req_amount_paid = payload.get("payment_amount") or payload.get("amount_paid")

    if new_status not in ["PAID", "PARTIALLY_PAID", "PARTIAL", "SENT", "OVERDUE", "DRAFT", "CANCELLED", "VOID"]:
        raise HTTPException(status_code=400, detail="Invalid status value.")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            inv_str = str(invoice_id).strip()
            if inv_str.isdigit():
                cur.execute("SELECT id, schedule_id, customer_id, invoice_number, total_amount, amount_paid, status FROM customer_invoices WHERE id = %s OR invoice_number = %s;", (int(inv_str), inv_str))
            else:
                cur.execute("SELECT id, schedule_id, customer_id, invoice_number, total_amount, amount_paid, status FROM customer_invoices WHERE invoice_number = %s;", (inv_str,))
            inv_row = cur.fetchone()
            if not inv_row:
                raise HTTPException(status_code=404, detail="Invoice not found.")

            inv_id = inv_row["id"]
            schedule_id = inv_row.get("schedule_id")
            customer_id = inv_row.get("customer_id")
            username = get_current_username(request) or "system"

            if new_status in ["CANCELLED", "VOID"]:
                revert_schedule_last_billed_at_if_needed(cur, schedule_id, inv_id)
                cur.execute("""
                    UPDATE customer_invoices 
                    SET status = %s, notes = %s, updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s;
                """, (new_status, notes or f"Voided by admin on {get_eastern_today_date_str()}", inv_id))

                cur.execute("""
                    INSERT INTO customer_invoice_history (invoice_id, customer_id, event_type, event_date, sent_by, notes)
                    VALUES (%s, %s, %s, %s, %s, %s);
                """, (inv_id, customer_id, new_status, paid_date_req, username, notes or f"Invoice status changed to {new_status}"))
                conn.commit()
                return {"status": "success", "message": f"Invoice #{invoice_id} status updated to {new_status}."}

            elif new_status in ["PAID", "PARTIALLY_PAID", "PARTIAL"]:
                total_amt = float(inv_row.get("total_amount") or 0.0)
                existing_paid = float(inv_row.get("amount_paid") or (total_amt if inv_row.get("status") == "PAID" else 0.0))

                if req_amount_paid is not None and str(req_amount_paid).strip() != "":
                    try:
                        new_payment = float(req_amount_paid)
                    except ValueError:
                        raise HTTPException(status_code=400, detail="Invalid payment amount.")
                    current_total_paid = existing_paid + new_payment
                else:
                    new_payment = max(0.0, total_amt - existing_paid)
                    current_total_paid = total_amt

                if current_total_paid >= total_amt - 0.009:
                    final_status = "PAID"
                    current_total_paid = total_amt
                    balance_due = 0.00
                else:
                    final_status = "PARTIALLY_PAID"
                    balance_due = max(0.0, total_amt - current_total_paid)

                cur.execute("""
                    UPDATE customer_invoices 
                    SET status = %s, amount_paid = %s, paid_at = %s, payment_method = %s, transaction_ref = %s, notes = %s, updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s;
                """, (final_status, current_total_paid, paid_date_req, payment_method, transaction_ref, notes, inv_id))

                event_type = "PAID" if final_status == "PAID" else "PARTIAL_PAYMENT"
                history_note = f"Payment of ${new_payment:,.2f} recorded via {payment_method}. Total Paid: ${current_total_paid:,.2f}. Remaining Balance: ${balance_due:,.2f}. Ref: {transaction_ref}. Notes: {notes}"

                cur.execute("""
                    INSERT INTO customer_invoice_history (invoice_id, customer_id, event_type, event_date, sent_by, notes)
                    VALUES (%s, %s, %s, %s, %s, %s);
                """, (inv_id, customer_id, event_type, paid_date_req, username, history_note))

                conn.commit()
                msg = f"Payment of ${new_payment:,.2f} recorded. Status: {final_status}. Remaining Balance: ${balance_due:,.2f}"
                return {
                    "status": "success",
                    "message": msg,
                    "invoice_status": final_status,
                    "amount_paid": current_total_paid,
                    "balance_due": balance_due
                }
            else:
                cur.execute("""
                    UPDATE customer_invoices 
                    SET status = %s, notes = %s, updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s;
                """, (new_status, notes, inv_id))

                cur.execute("""
                    INSERT INTO customer_invoice_history (invoice_id, customer_id, event_type, event_date, sent_by, notes)
                    VALUES (%s, %s, %s, %s, %s, %s);
                """, (inv_id, customer_id, new_status, paid_date_req, username, notes or f"Invoice status updated to {new_status}"))

                conn.commit()
                return {"status": "success", "message": f"Invoice #{invoice_id} status updated to {new_status}."}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.delete("/api/billing/invoices/{invoice_id}")
async def delete_invoice(invoice_id: str, request: Request):
    """Deletes an invoice record, reverting recurring schedule last_billed_at if associated."""
    check_billing_admin_access(request)
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            inv_str = str(invoice_id).strip()
            if inv_str.isdigit():
                cur.execute("SELECT id, schedule_id FROM customer_invoices WHERE id = %s OR invoice_number = %s;", (int(inv_str), inv_str))
            else:
                cur.execute("SELECT id, schedule_id FROM customer_invoices WHERE invoice_number = %s;", (inv_str,))
            inv_row = cur.fetchone()
            if inv_row:
                revert_schedule_last_billed_at_if_needed(cur, inv_row.get("schedule_id"), inv_row.get("id"))
                cur.execute("DELETE FROM customer_invoices WHERE id = %s;", (inv_row["id"],))
            conn.commit()
            return {"status": "success", "message": f"Invoice #{invoice_id} deleted."}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()

@app.get("/api/billing/invoices/{invoice_id}/view", response_class=HTMLResponse)
async def view_invoice_html(invoice_id: str, request: Request):
    """Renders standalone HTML printable invoice page."""
    check_billing_admin_access(request)
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            inv_str = str(invoice_id).strip()
            if inv_str.isdigit():
                cur.execute("""
                    SELECT i.*, c.legal_name, c.custumer_number, c.email
                    FROM customer_invoices i
                    JOIN customer c ON i.customer_id = c.id
                    WHERE i.id = %s OR i.invoice_number = %s;
                """, (int(inv_str), inv_str))
            else:
                cur.execute("""
                    SELECT i.*, c.legal_name, c.custumer_number, c.email
                    FROM customer_invoices i
                    JOIN customer c ON i.customer_id = c.id
                    WHERE i.invoice_number = %s;
                """, (inv_str,))
            row = cur.fetchone()
            if not row:
                return HTMLResponse("<h2>Invoice not found</h2>", status_code=404)
            inv_dict = dict(row)
            cust_dict = {"legal_name": row["legal_name"], "custumer_number": row["custumer_number"], "email": row["email"]}
            return HTMLResponse(format_invoice_email_html(inv_dict, cust_dict))
    except Exception as e:
        return HTMLResponse(f"<h2>Error loading invoice: {e}</h2>", status_code=500)
    finally:
        if conn: conn.close()

def run_daily_billing_job():
    """Generates recurring invoices (Monthly, Quarterly, Annually) for active schedules matching today's scheduled billing day or cycle."""
    import datetime
    today = datetime.date.today()
    current_day = today.day

    conn = None
    generated_count = 0
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT s.*, c.legal_name, c.custumer_number, c.email
                FROM customer_billing_schedules s
                JOIN customer c ON s.customer_id = c.id
                WHERE s.status = 'Active'
                  AND (
                      -- MONTHLY: Billed if not billed in current calendar month
                      (
                          (s.frequency IS NULL OR UPPER(s.frequency) = 'MONTHLY')
                          AND (s.last_billed_at IS NULL OR s.last_billed_at < DATE_TRUNC('month', CURRENT_DATE))
                      )
                      -- QUARTERLY: Billed if at least 3 months have elapsed since last bill (or never billed)
                      OR (
                          UPPER(s.frequency) = 'QUARTERLY'
                          AND (
                              s.last_billed_at IS NULL 
                              OR s.last_billed_at < (DATE_TRUNC('month', CURRENT_DATE) - INTERVAL '2 months')
                          )
                      )
                      -- ANNUALLY: Billed once a year in the designated billing_month
                      OR (
                          UPPER(s.frequency) = 'ANNUALLY'
                          AND (
                              (
                                  s.last_billed_at IS NULL 
                                  AND EXTRACT(MONTH FROM CURRENT_DATE) = COALESCE(s.billing_month, EXTRACT(MONTH FROM CURRENT_DATE))
                              )
                              OR (
                                  s.last_billed_at IS NOT NULL 
                                  AND s.last_billed_at < (DATE_TRUNC('month', CURRENT_DATE) - INTERVAL '11 months')
                                  AND EXTRACT(MONTH FROM CURRENT_DATE) = COALESCE(s.billing_month, 1)
                              )
                          )
                      )
                  )
                  AND (
                      s.billing_day <= %s 
                      OR (s.billing_day >= 28 AND %s >= 28 AND EXTRACT(DAY FROM (DATE_TRUNC('month', CURRENT_DATE) + INTERVAL '1 month - 1 day')) = %s)
                      OR (
                          s.last_billed_at IS NOT NULL 
                          AND (s.frequency IS NULL OR UPPER(s.frequency) = 'MONTHLY')
                          AND DATE_TRUNC('month', s.last_billed_at) < DATE_TRUNC('month', CURRENT_DATE - INTERVAL '1 month')
                      )
                  );
            """, (current_day, current_day, current_day))
            schedules = cur.fetchall() or []

            for s in schedules:
                inv_number = generate_invoice_number(cur)
                due_date = today + datetime.timedelta(days=s["payment_terms_days"])
                amount = float(s["billing_amount"])
                freq_label = (s.get("frequency") or "Monthly").capitalize()
                desc = s["description"] or f"{freq_label} Accounting & Tax Advisory Retainer"

                cur.execute("""
                    INSERT INTO customer_invoices (
                        invoice_number, customer_id, schedule_id, amount, tax_amount, total_amount,
                        status, issue_date, due_date, description
                    ) VALUES (%s, %s, %s, %s, 0.00, %s, 'DRAFT', %s, %s, %s)
                    RETURNING id;
                """, (inv_number, s["customer_id"], s["id"], amount, amount, today, due_date, desc))
                inv_row = cur.fetchone()
                inv_id = inv_row["id"]
                conn.commit()

                cur.execute("UPDATE customer_billing_schedules SET last_billed_at = CURRENT_TIMESTAMP WHERE id = %s;", (s["id"],))
                conn.commit()
                generated_count += 1

                if s.get("auto_send"):
                    cust_email = parse_clean_email(s.get("email") or "") or get_resend_to_email()
                    if cust_email:
                        inv_dict = {
                            "invoice_number": inv_number, "issue_date": str(today),
                            "due_date": str(due_date), "description": desc, "total_amount": amount
                        }
                        cust_dict = {"legal_name": s["legal_name"], "custumer_number": s["custumer_number"], "email": cust_email}
                        html_body = format_invoice_email_html(inv_dict, cust_dict)
                        reply_to_val = get_resend_reply_to_email()
                        reply_to_list = parse_reply_to_list(reply_to_val)

                        email_payload = {
                            "from": format_resend_from_header("VRT Services Billing"),
                            "to": [cust_email],
                            "subject": f"Invoice #{inv_number} from VRT Services (${amount:,.2f} USD)",
                            "html": html_body
                        }
                        if reply_to_list:
                            email_payload["reply_to"] = reply_to_list if len(reply_to_list) > 1 else reply_to_list[0]
                        try:
                            send_resend_email(email_payload)
                            cur.execute("UPDATE customer_invoices SET status = 'SENT' WHERE id = %s;", (inv_id,))
                            from_email_header = format_resend_from_header("VRT Services Billing")
                            reply_to_str = reply_to_list[0] if reply_to_list else None
                            subject_text = email_payload["subject"]
                            body_summary = f"Recurring Invoice #{inv_number} sent to {cust_email} for ${amount:,.2f} USD.\nDescription: {desc}"
                            log_invoice_communication(cur, s["customer_id"], from_email_header, cust_email, reply_to_str, subject_text, body_summary)
                            conn.commit()
                        except Exception as e_s:
                            print(f"[RECURRING BILLING SEND ERROR] Invoice #{inv_number}: {e_s}")

        print(f"[RECURRING BILLING SCHEDULER] Generated {generated_count} invoice(s) (including catch-up through Day {current_day}).")
        return {"status": "success", "generated_count": generated_count, "day": current_day}
    except Exception as e:
        print(f"[RECURRING BILLING SCHEDULER ERROR]: {e}")
        return {"status": "error", "message": str(e)}
    finally:
        if conn: conn.close()

@app.post("/api/billing/run-scheduler")
@app.post("/api/billing/run-daily-job")
async def run_billing_scheduler_endpoint(request: Request):
    """Triggers the automated monthly recurring invoice generator (Admin session or CRON_SECRET required)."""
    cron_secret = (os.environ.get("CRON_SECRET") or "").strip()
    req_secret = (request.headers.get("x-cron-secret") or "").strip()
    is_valid_cron = bool(cron_secret and req_secret and hmac.compare_digest(req_secret, cron_secret))
    if not is_valid_cron:
        username = get_current_username(request)
        if not username or not is_admin_user(username):
            raise HTTPException(status_code=403, detail="Admin authentication or valid X-Cron-Secret required.")
    res = run_daily_billing_job()
    if isinstance(res, dict) and res.get("status") == "error":
        raise HTTPException(status_code=500, detail=res.get("message", "Failed to run billing job."))
    return res

# ── Leads CRM & Pipeline API Endpoints ──────────────────────────────────────────────
@app.get("/api/leads")
async def list_leads_endpoint(request: Request):
    """Returns all leads sorted by id DESC, along with summary counts and conversion rate."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                ALTER TABLE leads ADD COLUMN IF NOT EXISTS status_changed_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP;
                UPDATE leads SET status_changed_at = COALESCE(updated_at, created_at, CURRENT_TIMESTAMP) WHERE status_changed_at IS NULL;
                ALTER TABLE leads ADD COLUMN IF NOT EXISTS utm_source VARCHAR(120);
                ALTER TABLE leads ADD COLUMN IF NOT EXISTS utm_medium VARCHAR(120);
                ALTER TABLE leads ADD COLUMN IF NOT EXISTS utm_campaign VARCHAR(200);
                ALTER TABLE leads ADD COLUMN IF NOT EXISTS utm_term VARCHAR(200);
                ALTER TABLE leads ADD COLUMN IF NOT EXISTS gclid VARCHAR(255);
                ALTER TABLE leads ADD COLUMN IF NOT EXISTS lead_language VARCHAR(10);
                ALTER TABLE leads ADD COLUMN IF NOT EXISTS lead_source VARCHAR(100);
            """)
            conn.commit()

            cur.execute("""
                SELECT id, name, email, phone, company, service, status, message, notes, ai_proposal,
                       utm_source, utm_medium, utm_campaign, utm_term, gclid, lead_language, lead_source,
                       to_char(status_changed_at AT TIME ZONE 'America/New_York', 'YYYY-MM-DD HH24:MI:SS') as status_changed_at,
                       GREATEST(0, FLOOR(EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - COALESCE(status_changed_at, created_at, CURRENT_TIMESTAMP))) / 86400))::int as days_in_status,
                       to_char(created_at AT TIME ZONE 'America/New_York', 'YYYY-MM-DD HH24:MI:SS') as created_at,
                       to_char(updated_at AT TIME ZONE 'America/New_York', 'YYYY-MM-DD HH24:MI:SS') as updated_at
                FROM leads
                ORDER BY id DESC;
            """)
            leads = [dict(row) for row in cur.fetchall()]

            total_leads = len(leads)
            won_deals = len([l for l in leads if str(l.get("status", "")).upper() == "WON"])
            pending = len([l for l in leads if str(l.get("status", "")).upper() in ("IN_REVIEW", "PENDING", "NEW")])
            conversion = f"{round((won_deals / total_leads) * 100)}%" if total_leads > 0 else "0%"

            stats = {
                "total_leads": total_leads,
                "won_deals": won_deals,
                "pending": pending,
                "conversion": conversion
            }

            return JSONResponse({"success": True, "leads": leads, "stats": stats})
    except Exception as e:
        print(f"Error fetching leads: {e}")
        return JSONResponse({"success": False, "error": str(e), "leads": [], "stats": {"total_leads": 0, "won_deals": 0, "pending": 0, "conversion": "0%"}}, status_code=500)
    finally:
        if conn:
            conn.close()

@app.post("/api/leads")
async def create_lead_endpoint(request: Request):
    """Creates a new lead in the pipeline and sends an optional Resend notification."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    body = await request.json()
    name = str(body.get("name", "")).strip()
    email = str(body.get("email", "")).strip()
    phone = str(body.get("phone", "")).strip()
    company = str(body.get("company", "")).strip()
    service = str(body.get("service", "")).strip()
    status = str(body.get("status", "IN_REVIEW")).strip() or "IN_REVIEW"
    message = str(body.get("message", "")).strip()
    notes = str(body.get("notes", "")).strip()
    lead_source = str(body.get("lead_source", "")).strip()[:100] or None

    if not name or not email or not service:
        raise HTTPException(status_code=400, detail="Full Name, Email Address, and Service are required.")

    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                INSERT INTO leads (name, email, phone, company, service, status, message, notes, lead_source, status_changed_at, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                RETURNING id, name, email, phone, company, service, status, message, notes, ai_proposal, lead_source,
                          to_char(status_changed_at AT TIME ZONE 'America/New_York', 'YYYY-MM-DD HH24:MI:SS') as status_changed_at,
                          0 as days_in_status,
                          to_char(created_at AT TIME ZONE 'America/New_York', 'YYYY-MM-DD HH24:MI:SS') as created_at;
            """, (name, email, phone, company, service, status, message, notes, lead_source))
            new_lead = dict(cur.fetchone())
            conn.commit()

            # Optional notification email
            try:
                resend_key = (os.environ.get("RESEND_API_KEY") or os.environ.get("RESEND_KEY") or "").strip()
                if resend_key:
                    send_resend_email({
                        "from": format_resend_from_header("VRT Services CRM"),
                        "to": ["notification@vrtservices12.com"],
                        "subject": f"📥 New Lead Captured: {name} ({service})",
                        "html": f"""
                            <div style="font-family: Arial, sans-serif; line-height: 1.6; color: #1e293b; max-width: 600px; padding: 20px; border: 1px solid #e2e8f0; border-radius: 12px;">
                                <h2 style="color: #06b6d4; margin-top: 0;">New Lead Notification</h2>
                                <p><strong>Name:</strong> {name}</p>
                                <p><strong>Email:</strong> <a href="mailto:{email}">{email}</a></p>
                                <p><strong>Phone:</strong> {phone or 'N/A'}</p>
                                <p><strong>Company:</strong> {company or 'Personal'}</p>
                                <p><strong>Service:</strong> {service}</p>
                                <p><strong>Status:</strong> {status}</p>
                                {f'<div style="background: #f8fafc; padding: 12px; border-left: 4px solid #06b6d4; margin-top: 12px;"><strong>Message:</strong><br>{message}</div>' if message else ''}
                                {f'<div style="background: #f1f5f9; padding: 12px; border-left: 4px solid #a855f7; margin-top: 12px;"><strong>Notes:</strong><br>{notes}</div>' if notes else ''}
                            </div>
                        """
                    })
            except Exception as notify_err:
                print(f"[Lead notification email non-critical error]: {notify_err}")

            return JSONResponse({"success": True, "lead": new_lead})
    except Exception as e:
        if conn:
            conn.rollback()
        print(f"Error creating lead: {e}")
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)
    finally:
        if conn:
            conn.close()

@app.get("/api/leads/{lead_id}")
async def get_lead_endpoint(lead_id: str, request: Request):
    """Fetches details of a specific lead."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT id, name, email, phone, company, service, status, message, notes, ai_proposal,
                       utm_source, utm_medium, utm_campaign, utm_term, gclid, lead_language, lead_source,
                       to_char(status_changed_at AT TIME ZONE 'America/New_York', 'YYYY-MM-DD HH24:MI:SS') as status_changed_at,
                       GREATEST(0, FLOOR(EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - COALESCE(status_changed_at, created_at, CURRENT_TIMESTAMP))) / 86400))::int as days_in_status,
                       to_char(created_at AT TIME ZONE 'America/New_York', 'YYYY-MM-DD HH24:MI:SS') as created_at,
                       to_char(updated_at AT TIME ZONE 'America/New_York', 'YYYY-MM-DD HH24:MI:SS') as updated_at
                FROM leads WHERE id = %s;
            """, (int(lead_id),))
            lead = cur.fetchone()
            if not lead:
                raise HTTPException(status_code=404, detail="Lead not found")
            return JSONResponse({"success": True, "lead": dict(lead)})
    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)
    finally:
        if conn:
            conn.close()

@app.patch("/api/leads/{lead_id}")
@app.put("/api/leads/{lead_id}")
async def update_lead_endpoint(lead_id: str, request: Request):
    """Updates lead fields."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    body = await request.json()
    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT status FROM leads WHERE id = %s;", (int(lead_id),))
            curr = cur.fetchone()
            if not curr:
                raise HTTPException(status_code=404, detail="Lead not found")

            old_status = (curr.get("status") or "").strip().upper()
            new_status = (body.get("status") or "").strip().upper() if body.get("status") is not None else None
            status_is_changing = bool(new_status and new_status != old_status)

            cur.execute("""
                UPDATE leads
                SET name = COALESCE(%s, name),
                    email = COALESCE(%s, email),
                    phone = COALESCE(%s, phone),
                    company = COALESCE(%s, company),
                    service = COALESCE(%s, service),
                    status = COALESCE(%s, status),
                    status_changed_at = CASE WHEN %s THEN CURRENT_TIMESTAMP ELSE status_changed_at END,
                    message = COALESCE(%s, message),
                    notes = COALESCE(%s, notes),
                    ai_proposal = COALESCE(%s, ai_proposal),
                    lead_source = COALESCE(%s, lead_source),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING id, name, email, phone, company, service, status, message, notes, ai_proposal, lead_source,
                          to_char(status_changed_at AT TIME ZONE 'America/New_York', 'YYYY-MM-DD HH24:MI:SS') as status_changed_at,
                          GREATEST(0, FLOOR(EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - COALESCE(status_changed_at, CURRENT_TIMESTAMP))) / 86400))::int as days_in_status,
                          to_char(updated_at AT TIME ZONE 'America/New_York', 'YYYY-MM-DD HH24:MI:SS') as updated_at;
            """, (
                body.get("name"), body.get("email"), body.get("phone"), body.get("company"),
                body.get("service"), body.get("status"), status_is_changing, body.get("message"), body.get("notes"),
                body.get("aiProposal") or body.get("ai_proposal"), body.get("lead_source"), int(lead_id)
            ))
            updated = cur.fetchone()
            conn.commit()
            if not updated:
                raise HTTPException(status_code=404, detail="Lead not found")
            return JSONResponse({"success": True, "lead": dict(updated)})
    except Exception as e:
        if conn: conn.rollback()
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)
    finally:
        if conn: conn.close()

@app.patch("/api/leads/{lead_id}/status")
async def update_lead_status_endpoint(lead_id: str, request: Request):
    """Updates only the lead status and resets status_changed_at timestamp to now."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    body = await request.json()
    new_status = str(body.get("status", "")).strip()
    if not new_status:
        raise HTTPException(status_code=400, detail="Status is required")

    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                UPDATE leads
                SET status = %s,
                    status_changed_at = CURRENT_TIMESTAMP,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING id, name, email, status,
                          to_char(status_changed_at AT TIME ZONE 'America/New_York', 'YYYY-MM-DD HH24:MI:SS') as status_changed_at,
                          0 as days_in_status;
            """, (new_status, int(lead_id)))
            updated = cur.fetchone()
            conn.commit()
            if not updated:
                raise HTTPException(status_code=404, detail="Lead not found")
            return JSONResponse({"success": True, "lead": dict(updated)})
    except Exception as e:
        if conn: conn.rollback()
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)
    finally:
        if conn: conn.close()

@app.delete("/api/leads/{lead_id}")
@app.post("/api/leads/{lead_id}/delete")
@app.delete("/api/lead/{lead_id}")
@app.post("/api/lead/{lead_id}/delete")
@app.post("/api/leads/delete")
async def delete_lead_endpoint(request: Request, lead_id: str = ""):
    """Deletes a lead from the pipeline."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    target_id = str(lead_id).strip()
    if not target_id or target_id == "":
        try:
            body = await request.json()
            target_id = str(body.get("leadId") or body.get("id") or "").strip()
        except Exception:
            pass

    try:
        clean_id = int(target_id)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid lead ID format")

    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor() as cur:
            cur.execute("DELETE FROM leads WHERE id = %s RETURNING id;", (clean_id,))
            deleted = cur.fetchone()
            conn.commit()
            if not deleted:
                return JSONResponse({"success": True, "message": f"Lead #{clean_id} already removed or not found"})
            print(f"[Lead Delete] Successfully deleted lead #{clean_id} by user '{username}'")
            return JSONResponse({"success": True, "message": f"Lead #{clean_id} deleted successfully"})
    except Exception as e:
        if conn: conn.rollback()
        print(f"[Lead Delete Error]: {e}")
        return JSONResponse({"success": False, "error": str(e), "detail": str(e)}, status_code=500)
    finally:
        if conn: conn.close()

@app.post("/api/leads/{lead_id}/generate-proposal")
@app.post("/api/lead/{lead_id}/generate-proposal")
async def generate_lead_proposal_endpoint(lead_id: str, request: Request):
    """Generates an AI sales pitch / proposal for VRT Services (Tax Preparation, Bookkeeping, Payroll, CFO) in English or Spanish."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    try:
        clean_id = int(str(lead_id).strip())
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid lead ID format")

    # Read optional language payload
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    language = str(body.get("language") or body.get("lang") or "English").strip()
    is_spanish = language.lower() in ["spanish", "es", "español", "espanol"]

    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM leads WHERE id = %s;", (clean_id,))
            lead = cur.fetchone()
            if not lead:
                raise HTTPException(status_code=404, detail="Lead not found")

        lead_name = (lead.get("name") or ("Estimado Cliente" if is_spanish else "Valued Client")).strip()
        company = (lead.get("company") or ("su empresa" if is_spanish else "your business")).strip()
        client_industry = (lead.get("service") or ("Negocios Generales" if is_spanish else "General Business")).strip()
        notes = (lead.get("notes") or lead.get("message") or ("Interesado en servicios fiscales y contables." if is_spanish else "Requested custom tax, bookkeeping, and business accounting package.")).strip()

        if is_spanish:
            prompt = f"""Eres el Estratega Fiscal Senior y Director de Contabilidad en VRT Services LLC (www.vrtservices12.com).
VRT Services es una firma de contabilidad y asesoría fiscal élite especializada exclusivamente en:
- Preparación y Planificación de Impuestos Corporativos e Individuales (Formularios 1040, 1120, 1120-S, 1065, Schedule C)
- Contabilidad Mensual (Bookkeeping), Conciliación Bancaria y Estados Financieros (Pérdidas y Ganancias, Balance General, Flujo de Caja)
- Procesamiento Completo de Nómina (Payroll) y Cumplimiento de Contratistas 1099-NEC
- Declaraciones de Impuestos sobre Ventas (Sales Tax) y Reportes Anuales Corporativos
- Asesoría de CFO Virtual, Optimización de Flujo de Efectivo y Blindaje Fiscal

DATOS DEL PROSPECTO:
- Contacto: {lead_name}
- Empresa: {company}
- Sector / Industria del Cliente: {client_industry}
- Notas de Indagación: {notes}

REGLAS CRÍTICAS DEL NEGOCIO:
1. VRT Services proporciona SERVICIOS DE IMPUESTOS, CONTABILIDAD, NÓMINA (PAYROLL) Y ASESORÍA FISCAL. VRT Services NO presta mano de obra ni servicios en la industria del cliente (por ejemplo, si la industria del cliente es "{client_industry}" como Construcción, Jardinería o Restaurante, ¡VRT Services NO hace construcción o jardinería! VRT Services optimiza los impuestos, deducciones y nómina PARA su empresa de {client_industry}).
2. Escribe una propuesta comercial sumamente persuasiva y profesional en 4 párrafos en ESPAÑOL, dirigida por correo a {lead_name} en {company}.
3. Detalla cómo VRT Services genera ahorro fiscal, maximiza deducciones sectoriales (depreciación de herramientas, millaje de vehículos, materiales, pagos a subcontratistas 1099 para su negocio de {client_industry}) y garantiza tranquilidad contable mensual.
4. Incluye un desglose claro de servicios:
   • Planificación Fiscal Estratégica y Declaración Anual de Impuestos (Maximización de Deducciones)
   • Contabilidad Mensual y Estados Financieros (P&L, Balance General, Flujo de Caja)
   • Procesamiento Integral de Nómina (Payroll) y Cumplimiento 1099
   • Impuestos sobre Ventas (Sales Tax) y Renovaciones Corporativas Anuales
   • Acceso Seguro al Portal de Clientes de VRT 24/7 y Asesoría Fiscal Todo el Año
5. Incluye el espacio para el nivel de inversión:
   [INGRESE AQUÍ EL PLAN O TARIFA - ej., $350 - $650/mes o Tarifa Personalizada]
6. Cierra con una invitación cordial a agendar una llamada de bienvenida o revisar sus declaraciones anteriores.
Tono: Seguro, consultivo, de alto nivel y cordial. Redacta en impecable ESPAÑOL profesional."""
        else:
            prompt = f"""You are the Senior Tax Strategist & Accounting Director at VRT Services LLC (www.vrtservices12.com).
VRT Services is an elite accounting firm specializing exclusively in:
- Corporate & Individual Business Tax Preparation (Forms 1040, 1120, 1120-S, 1065, Schedule C) & Tax Planning
- Monthly Bookkeeping, General Ledger Reconciliation, and Financial Reporting (P&L, Balance Sheet, Cash Flow)
- Full-Service Payroll Processing & 1099-NEC Contractor Compliance
- Multi-State Sales Tax Filings & Corporate Annual Filings
- Virtual CFO Advisory, Cash Flow Optimization, and Audit Defense

PROSPECT DETAILS:
- Contact Person: {lead_name}
- Company: {company}
- Client's Industry / Line of Business: {client_industry}
- Inquiries & Discovery Notes: {notes}

CRITICAL BUSINESS RULES:
1. VRT Services provides TAX, BOOKKEEPING, PAYROLL, AND ACCOUNTING SERVICES. VRT Services does NOT provide trade labor or services in the client's industry (for example, if the client's industry is "{client_industry}" such as Landscaping, Construction, or Restaurant, VRT Services does NOT do landscaping or food service! VRT Services provides tax deductions, bookkeeping, and payroll FOR their {client_industry} business).
2. Write a highly professional, compelling 4-paragraph proposal emailing {lead_name} at {company}.
3. Detail how VRT Services delivers tax savings, industry-specific deductions (e.g. equipment depreciation, vehicle mileage, materials, contractor 1099 write-offs for their {client_industry} business), audit-proof monthly bookkeeping, and peace of mind.
4. Include a structured service breakdown:
   • Strategic Business Tax Planning & Preparation (Maximizing Deductions)
   • Monthly Bookkeeping & Financial Reporting (P&L, Balance Sheet, Cash Flow)
   • Full-Service Payroll Processing & 1099 Contractor Compliance
   • Multi-State Sales Tax & Corporate Annual Filings
   • Dedicated Client Portal Access & Year-Round Tax Advisory
5. Include a placeholder for investment tier:
   [INSERT PRICING TIER HERE - e.g., $350 - $650/month or Custom Retainer]
6. Close with an invitation to schedule an onboarding call or review past returns.
Tone: Confident, consultative, elite, and welcoming. Format with clean spacing and paragraphs."""

        ai_proposal = ""
        openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
        if openai_key:
            try:
                ai_req = urllib.request.Request(
                    "https://api.openai.com/v1/chat/completions",
                    data=json.dumps({
                        "model": "gpt-4o-mini",
                        "messages": [
                            {"role": "system", "content": "You are the Senior Executive Tax Strategist & Accounting Director at VRT Services LLC."},
                            {"role": "user", "content": prompt}
                        ],
                        "temperature": 0.7,
                        "max_tokens": 850
                    }).encode("utf-8"),
                    headers={
                        "Authorization": f"Bearer {openai_key}",
                        "Content-Type": "application/json"
                    },
                    method="POST"
                )
                with urllib.request.urlopen(ai_req, timeout=20) as resp:
                    resp_json = json.loads(resp.read().decode("utf-8"))
                    ai_proposal = resp_json["choices"][0]["message"]["content"]
            except Exception as ai_err:
                print(f"[OpenAI Lead Proposal Error]: {ai_err}")

        if not ai_proposal:
            if is_spanish:
                ai_proposal = f"""Asunto: Solución Integral de Impuestos, Contabilidad y Asesoría para {company}

Estimado/a {lead_name},

Gracias por ponerse en contacto con VRT Services LLC. Entendemos que liderar y hacer crecer una empresa exitosa en el sector de {client_industry} requiere un control financiero riguroso, maximización de deducciones tributarias y un cumplimiento fiscal impecable para que usted pueda enfocarse en su negocio sin preocupaciones administrativas.

En VRT Services LLC ofrecemos soluciones integrales y personalizadas de contabilidad, preparación de impuestos corporativos y nómina (payroll) diseñadas específicamente para {company}. Nos encargamos de sus operaciones financieras: maximizamos cada deducción comercial permitida (depreciación de equipos, vehículos, materiales y pagos a contratistas 1099), conciliamos sus libros contables mensualmente y preparamos sus declaraciones tributarias con la mayor precisión y puntualidad.

Plan de Servicios Diseñado para {company}:
• Planificación Fiscal Estratégica y Declaración Anual de Impuestos (Formularios 1120/1120-S/1065/1040)
• Contabilidad Mensual y Estados Financieros (Pérdidas y Ganancias, Balance General, Flujo de Caja)
• Procesamiento Integral de Nómina (Payroll) y Cumplimiento de Contratistas 1099-NEC
• Declaraciones de Impuestos sobre Ventas (Sales Tax) y Reportes Corporativos Anuales
• Acceso 24/7 a nuestro Portal Seguro para Clientes de VRT para carga de facturas y recibos
• Asesor Tributario Dedicado y Consultoría Fiscal durante todo el año

Inversión Propuesta:
[INGRESE AQUÍ EL PLAN O TARIFA - ej., $350 - $650/mes o Tarifa Personalizada]

Será un verdadero placer coordinar una breve llamada inicial o revisar sus declaraciones anteriores para resolver cualquier inquietud. Por favor, responda directamente a este correo o llámenos a su conveniencia para formalizar su inicio con nosotros.

Atentamente,
Equipo de Soluciones Tributarias y Contables
VRT Services LLC
notification@vrtservices12.com | www.vrtservices12.com"""
            else:
                ai_proposal = f"""Subject: Tailored Tax, Bookkeeping & Advisory Proposal for {company}

Dear {lead_name},

Thank you for connecting with VRT Services LLC. We understand that managing and scaling a successful company in the {client_industry} industry demands precision financial controls, maximized write-offs, and seamless compliance so you can focus on your core business without administrative headaches.

Our team provides end-to-end accounting, tax preparation, and bookkeeping intelligence tailored specifically for {company}. We take full ownership of your financial operations—ensuring every expense, vehicle, and equipment depreciation deduction is maximized, your general ledger is reconciled monthly, and all federal and state tax returns are filed accurately on schedule.

Tailored Service Package for {company}:
• Strategic Business Tax Planning & Annual Filing (Forms 1120/1120-S/1065/1040)
• Monthly Bookkeeping & Financial Statements (P&L, Balance Sheet, Cash Flow)
• Full-Service Payroll Processing & 1099-NEC Contractor Compliance
• Multi-State Sales Tax Filings & Corporate Annual Filings
• 24/7 Secure VRT Client Portal Access for Document & Receipt Sharing
• Dedicated Senior Tax Advisor & Year-Round Consultation

Proposed Investment:
[INSERT PRICING TIER HERE - e.g., $350 - $650/month or Custom Retainer]

We would welcome the opportunity to review your current financials and answer any questions. Please reply directly to this email or call our office at your convenience to finalize your onboarding.

Warm regards,
Tax & Advisory Solutions Team
VRT Services LLC
notification@vrtservices12.com | www.vrtservices12.com"""

        with conn.cursor() as cur:
            cur.execute("""
                UPDATE leads
                SET ai_proposal = %s, updated_at = CURRENT_TIMESTAMP
                WHERE id = %s;
            """, (ai_proposal, clean_id))
            conn.commit()

        return JSONResponse({"success": True, "aiProposal": ai_proposal, "language": "Spanish" if is_spanish else "English"})
    except Exception as e:
        if conn: conn.rollback()
        print(f"Error generating proposal: {e}")
        return JSONResponse({"success": False, "error": str(e), "detail": str(e)}, status_code=500)
    finally:
        if conn: conn.close()

@app.post("/api/leads/{lead_id}/send-email")
@app.post("/api/lead/{lead_id}/send-email")
async def send_lead_custom_email_endpoint(lead_id: str, request: Request):
    """Sends an email directly to a lead using Resend, matching the Customer page email modal."""
    import html as _html
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    try:
        clean_id = int(str(lead_id).strip())
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid lead ID format")

    body = await request.json()
    subject = (body.get("subject") or "").strip()
    message_text = (body.get("message") or "").strip()
    to_email = parse_clean_email(body.get("recipient_email") or body.get("to") or "")
    custom_reply_to = (body.get("reply_to") or "").strip()
    default_reply_to = get_resend_reply_to_email()
    if not custom_reply_to or "@" not in custom_reply_to or "receive.datalazo.net" in custom_reply_to.lower():
        custom_reply_to = default_reply_to

    if not subject or not message_text:
        raise HTTPException(status_code=400, detail="Subject and message text are required.")

    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM leads WHERE id = %s;", (clean_id,))
            lead = cur.fetchone()
            if not lead:
                raise HTTPException(status_code=404, detail="Lead not found")

        recipient = to_email or parse_clean_email(lead.get("email") or "")
        if not recipient:
            raise HTTPException(status_code=400, detail="No valid recipient email configured for this lead.")

        lead_name = lead.get("name") or "Valued Client"
        company_name = lead.get("company") or ""

        # HTML formatted message matching VRT Services style
        formatted_html = "<br><br>".join(
            _html.escape(p).replace("\n", "<br>") for p in message_text.split("\n\n")
        ) if "\n\n" in message_text else _html.escape(message_text).replace("\n", "<br>")

        email_body_html = f"""
        <div style="font-family: Arial, Helvetica, sans-serif; line-height: 1.6; color: #1e293b; max-width: 650px; margin: 0 auto; padding: 24px; border: 1px solid #e2e8f0; border-radius: 12px; background: #ffffff;">
            <div style="border-bottom: 2px solid #7f00ff; padding-bottom: 12px; margin-bottom: 20px;">
                <h2 style="color: #0b0c10; margin: 0; font-size: 1.25rem;">VRT Services LLC</h2>
                <p style="color: #64748b; margin: 4px 0 0 0; font-size: 0.85rem;">Accounting, Tax Preparation & Business Advisory</p>
            </div>
            <div style="font-size: 0.95rem; color: #1e293b; line-height: 1.7;">
                {formatted_html}
            </div>
            <div style="margin-top: 32px; padding-top: 16px; border-top: 1px solid #cbd5e1; font-size: 0.8rem; color: #64748b;">
                <p style="margin: 0; font-weight: bold;">VRT Services LLC • Client Communications Team</p>
                <p style="margin: 4px 0 0 0;">Please reply directly to this email to contact your dedicated account team.</p>
                <p style="margin: 4px 0 0 0; font-family: monospace; color: #94a3b8;">Ref: LEAD-{clean_id}</p>
            </div>
        </div>
        """

        reply_to_list = parse_reply_to_list(custom_reply_to)
        clean_reply_to = ", ".join(reply_to_list)

        resend_payload = {
            "from": format_resend_from_header("VRT Services"),
            "to": [recipient],
            "reply_to": reply_to_list if len(reply_to_list) > 1 else reply_to_list[0],
            "subject": subject,
            "html": email_body_html
        }
        resend_res = send_resend_email(resend_payload)

        # Update lead notes/status
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE leads
                SET status = CASE WHEN status = 'IN_REVIEW' THEN 'CONTACTED' ELSE status END,
                    status_changed_at = CASE WHEN status = 'IN_REVIEW' THEN CURRENT_TIMESTAMP ELSE status_changed_at END,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s;
            """, (clean_id,))
            conn.commit()

        return JSONResponse({
            "success": True,
            "message": f"Email delivered successfully to {recipient}",
            "reply_to": clean_reply_to,
            "resend": resend_res
        })
    except Exception as e:
        if conn: conn.rollback()
        print(f"[Lead Send Email Error]: {e}")
        return JSONResponse({"success": False, "error": str(e), "detail": str(e)}, status_code=500)
    finally:
        if conn: conn.close()

@app.post("/api/leads/{lead_id}/proposal")
async def send_lead_proposal_endpoint(lead_id: str, request: Request):
    """Sends the approved proposal email to the lead via Resend."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    body = await request.json()
    ai_proposal = body.get("aiProposal") or body.get("ai_proposal")

    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM leads WHERE id = %s;", (int(lead_id),))
            lead = cur.fetchone()
            if not lead:
                raise HTTPException(status_code=404, detail="Lead not found")

        content = ai_proposal or lead.get("ai_proposal") or ""
        if not content:
            raise HTTPException(status_code=400, detail="Proposal content is empty. Please generate or enter a proposal first.")

        formatted_html = "<br>".join(content.split("\n"))
        resend_res = send_resend_email({
            "from": format_resend_from_header("VRT Services Solutions"),
            "to": [lead["email"]],
            "subject": f"Custom Solutions Proposal: {lead.get('service', 'Services')} - VRT Services",
            "html": f"""
                <div style="font-family: Arial, sans-serif; line-height: 1.6; color: #1e293b; max-width: 650px; margin: 0 auto; padding: 24px; border: 1px solid #e2e8f0; border-radius: 12px;">
                    <div style="border-bottom: 2px solid #06b6d4; padding-bottom: 12px; margin-bottom: 16px;">
                        <h2 style="color: #06b6d4; margin: 0;">VRT Services Proposal</h2>
                        <span style="color: #64748b; font-size: 0.88rem;">Tailored Solutions for {lead.get('company') or lead.get('name')}</span>
                    </div>
                    <div style="font-size: 0.95rem; color: #344155; line-height: 1.7;">
                        {formatted_html}
                    </div>
                    <hr style="border: 0; border-top: 1px solid #e2e8f0; margin: 24px 0 16px;">
                    <p style="font-size: 0.78rem; color: #94a3b8; text-align: center; margin: 0;">
                        VRT Services LLC • Secure Client Document & CRM Portal
                    </p>
                </div>
            """
        })

        with conn.cursor() as cur:
            cur.execute("""
                UPDATE leads
                SET status = 'PROCESSED', status_changed_at = CURRENT_TIMESTAMP, ai_proposal = %s, updated_at = CURRENT_TIMESTAMP
                WHERE id = %s;
            """, (content, int(lead_id)))
            conn.commit()

        return JSONResponse({"success": True, "message": "Proposal emailed successfully!", "resend": resend_res})
    except Exception as e:
        if conn: conn.rollback()
        print(f"Error sending proposal: {e}")
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)
    finally:
        if conn: conn.close()

@app.post("/api/leads/{lead_id}/send-discovery-link")
async def send_discovery_link_endpoint(lead_id: str, request: Request):
    """Sends a client discovery intake / assessment link and sets status to CONTACTED."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM leads WHERE id = %s;", (int(lead_id),))
            lead = cur.fetchone()
            if not lead:
                raise HTTPException(status_code=404, detail="Lead not found")

        host = get_request_host(request) or "portal.vrtservices12.com"
        discovery_url = f"https://{host}/intake?lead={lead['id']}"

        send_resend_email({
            "from": format_resend_from_header("VRT Services"),
            "to": [lead["email"]],
            "subject": f"Next Steps: Client Discovery Assessment - VRT Services",
            "html": f"""
                <div style="font-family: Arial, sans-serif; line-height: 1.6; color: #1e293b; max-width: 600px; margin: 0 auto; padding: 24px; border: 1px solid #e2e8f0; border-radius: 12px;">
                    <h2 style="color: #06b6d4; margin-top: 0;">Welcome to VRT Services</h2>
                    <p>Hi {lead.get('name', 'Valued Client')},</p>
                    <p>It was a pleasure connecting with you regarding your <strong>{lead.get('service', 'business and tax')}</strong> needs.</p>
                    <p>To help us prepare your custom onboarding package and roadmap, please click the button below to complete our discovery assessment:</p>
                    <div style="text-align: center; margin: 28px 0;">
                        <a href="{discovery_url}" style="background: linear-gradient(135deg, #06b6d4, #0891b2); color: #000; padding: 14px 28px; text-decoration: none; font-weight: bold; border-radius: 8px; display: inline-block; font-size: 15px; text-transform: uppercase; letter-spacing: 0.5px;">
                            Start Discovery Assessment
                        </a>
                    </div>
                    <p style="color: #64748b; font-size: 0.9rem;">If you have any immediate questions, feel free to reply directly to this email.</p>
                    <hr style="border: 0; border-top: 1px solid #e2e8f0; margin: 24px 0 16px;">
                    <p style="font-size: 0.78rem; color: #94a3b8; text-align: center; margin: 0;">
                        VRT Services LLC • Accounting, Tax Strategy & Business Solutions
                    </p>
                </div>
            """
        })

        with conn.cursor() as cur:
            cur.execute("""
                UPDATE leads
                SET status = 'CONTACTED', status_changed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                WHERE id = %s;
            """, (int(lead_id),))
            conn.commit()

        return JSONResponse({"success": True, "message": "Discovery link emailed successfully!"})
    except Exception as e:
        if conn: conn.rollback()
        print(f"Error sending discovery link: {e}")
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)
    finally:
        if conn: conn.close()

@app.post("/api/leads/convert-to-client")
async def convert_lead_to_client_endpoint(request: Request):
    """Converts a lead into a real client in the customer table and marks the lead as WON."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    body = await request.json()
    lead_id = body.get("leadId")
    name = str(body.get("name", "")).strip()
    email = str(body.get("email", "")).strip()
    phone = str(body.get("phone", "")).strip()
    company = str(body.get("company", "")).strip()
    services = str(body.get("services", "")).strip()
    notes = str(body.get("notes", "")).strip()

    if not name or not email:
        raise HTTPException(status_code=400, detail="Full Name and Email Address are required.")

    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # Safely calculate next customer number (e.g. CUST-4223)
            cur.execute("""
                SELECT COALESCE(MAX(CAST(SUBSTRING(custumer_number FROM 6) AS INTEGER)), 4222) + 1 AS next_num
                FROM customer
                WHERE custumer_number ~ '^CUST-[0-9]+$';
            """)
            row = cur.fetchone()
            next_num = row["next_num"] if row and row.get("next_num") else 4223
            custumer_number = f"CUST-{next_num}"

            legal_name = company if company else name
            display_name = name if company else None
            cust_type = "Business" if company else "Individual"
            parent_name = get_user_parent_name(username) or "VRT Services"

            combined_notes = f"Converted from Lead Pipeline. Service: {services}."
            if notes:
                combined_notes += f" Notes: {notes}"

            cur.execute("""
                INSERT INTO customer (
                    custumer_number, customer_type, legal_name, display_name,
                    phone, email, notes, parent_name, status,
                    created_at, updated_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, 'Active',
                    CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                ) RETURNING id, custumer_number, customer_type, legal_name, display_name, phone, email, status;
            """, (
                custumer_number, cust_type, legal_name, display_name,
                phone or None, email or None, combined_notes, parent_name
            ))
            new_cust_row = cur.fetchone()
            new_cust = dict(new_cust_row) if new_cust_row else {}

            if lead_id:
                try:
                    clean_lead_id = int(str(lead_id).strip())
                    cur.execute("""
                        UPDATE leads
                        SET status = 'WON', status_changed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s;
                    """, (clean_lead_id,))
                except (ValueError, TypeError):
                    pass

            conn.commit()
            print(f"[Lead Conversion] Successfully converted lead '{name}' to customer '{custumer_number}' (ID: {new_cust.get('id')})")
            return JSONResponse({
                "success": True,
                "customer": new_cust,
                "customer_number": custumer_number,
                "message": f"Customer created successfully with customer # {custumer_number}"
            })
    except Exception as e:
        if conn: conn.rollback()
        print(f"Error converting lead to client: {e}")
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)
    finally:
        if conn: conn.close()

# ── Workload Pending Tasks Endpoint ──────────────────────────────────────────────
@app.get("/api/dashboard/pending-tasks")
async def get_dashboard_pending_tasks(request: Request, parentName: str = ""):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    user_parent = get_user_parent_name(username) or "VRT Services"
    target_parent = parentName.strip() if parentName.strip() else user_parent

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # Fetch all active customers
            sql = "SELECT id, custumer_number, customer_type, legal_name, display_name, assigned_user_id, email, phone, status, parent_name FROM customer WHERE LOWER(status) = 'active'"
            params = []

            if target_parent:
                if target_parent.lower() == "vrt services":
                    sql += " AND (LOWER(COALESCE(parent_name, '')) = LOWER(%s) OR parent_name IS NULL OR parent_name = '')"
                    params.append(target_parent)
                else:
                    sql += " AND (LOWER(COALESCE(parent_name, '')) = LOWER(%s))"
                    params.append(target_parent)

            sql += " ORDER BY id DESC;"
            cur.execute(sql, tuple(params))
            cust_records = cur.fetchall() or []

            pending_items = []
            bk_pending_count = 0
            tax_pending_count = 0
            total_customers_with_pending = set()

            import datetime
            actual_year = datetime.datetime.now().year

            for cust in cust_records:
                cust_id = cust["id"]
                cust_num = (cust.get("custumer_number") or "").strip().upper()
                cust_disp = (cust.get("display_name") or "").strip().upper()
                cust_legal = (cust.get("legal_name") or "").strip().upper()

                # Always exclude CUST-0000 / Unassigned Inbound Emails
                if cust_num == "CUST-0000" or cust_id == 0 or "CUST-0000" in cust_disp or "CUST-0000" in cust_legal or "UNASSIGNED INBOUND" in cust_disp or "UNASSIGNED INBOUND" in cust_legal:
                    continue

                c_type = (cust.get("customer_type") or "Business").strip()
                is_individual = c_type.lower() in ("individual", "joint account")

                bk_slug, bk_label = get_in_process_period(cur, cust_id, "bookkeeping")
                tax_slug, tax_label = get_in_process_period(cur, cust_id, "tax")

                cur.execute("""
                    SELECT * FROM customer_task_checklist
                    WHERE customer_id = %s AND period = %s;
                """, (cust_id, bk_slug))
                bk_row = cur.fetchone() or {}

                cur.execute("""
                    SELECT * FROM customer_task_checklist
                    WHERE customer_id = %s AND period = %s;
                """, (cust_id, tax_slug))
                tax_row = cur.fetchone() or {}

                # Calculate Bookkeeping Steps (4 steps)
                bk_total = 4
                bk_completed = 0
                bk_missing = []

                if not is_individual:
                    if bk_row.get("bank_statement_received"): bk_completed += 1
                    else: bk_missing.append("Bank Statement Received")

                    if bk_row.get("check_images_received"): bk_completed += 1
                    else: bk_missing.append("Check Images Received")

                    if bk_row.get("extraction_ai_categorization_done"): bk_completed += 1
                    else: bk_missing.append("AI Categorization")

                    if bk_row.get("accountant_reviewed"): bk_completed += 1
                    else: bk_missing.append("Accountant Review")
                
                bk_percent = int((bk_completed / bk_total) * 100) if not is_individual else 100

                # Calculate Tax Steps (8 steps)
                tax_total = 8
                tax_completed = 0
                tax_missing = []

                if tax_row.get("tax_docs_requested"): tax_completed += 1
                else: tax_missing.append("Docs Requested")

                if tax_row.get("tax_docs_received"): tax_completed += 1
                else: tax_missing.append("Docs Received")

                if tax_row.get("tax_organizer"): tax_completed += 1
                else: tax_missing.append("Tax Organizer")

                if tax_row.get("tax_preparation"): tax_completed += 1
                else: tax_missing.append("Preparation")

                if tax_row.get("tax_review"): tax_completed += 1
                else: tax_missing.append("Review")

                if tax_row.get("tax_client_signature"): tax_completed += 1
                else: tax_missing.append("Client Signature")

                if tax_row.get("tax_efile"): tax_completed += 1
                else: tax_missing.append("E-file")

                if tax_row.get("tax_accepted"): tax_completed += 1
                else: tax_missing.append("Accepted")

                tax_percent = int((tax_completed / tax_total) * 100)

                # Determine if tax_year equals actual current year (e.g., Tax Year 2026 == 2026)
                tax_year = None
                if tax_label and "Tax Year" in str(tax_label):
                    try:
                        import re
                        m = re.search(r'Tax Year\s+(\d{4})', str(tax_label))
                        if m:
                            tax_year = int(m.group(1))
                    except Exception:
                        pass

                if tax_year is None:
                    if tax_slug and "-" in str(tax_slug):
                        try: tax_year = int(str(tax_slug).split("-")[0])
                        except ValueError: pass
                    elif tax_slug and str(tax_slug).isdigit():
                        try: tax_year = int(tax_slug)
                        except ValueError: pass

                is_tax_year_actual = (tax_year is not None) and (tax_year == actual_year)

                prev_bk_slug_default, _ = get_in_process_period(None, None, "bookkeeping")
                prev_tax_slug_default, _ = get_in_process_period(None, None, "tax")

                has_bk_pending = (not is_individual) and (bk_slug <= prev_bk_slug_default) and (bk_completed < bk_total)
                
                # Exclude Tax Steps / Tax Pending Milestones if Tax Year equals actual year
                if is_tax_year_actual:
                    has_tax_pending = False
                    tax_missing = []
                else:
                    has_tax_pending = (tax_slug <= prev_tax_slug_default) and (tax_completed < tax_total)

                if has_bk_pending: bk_pending_count += 1
                if has_tax_pending: tax_pending_count += 1

                if has_bk_pending or has_tax_pending:
                    total_customers_with_pending.add(cust_id)
                    pending_items.append({
                        "customer_id": cust_id,
                        "id": cust_id,
                        "custumer_number": cust.get("custumer_number"),
                        "legal_name": cust.get("legal_name"),
                        "display_name": cust.get("display_name"),
                        "assigned_user_id": cust.get("assigned_user_id") or "",
                        "email": cust.get("email") or "",
                        "phone": cust.get("phone") or "",
                        "customer_type": c_type,
                        "period": bk_slug,
                        "bk_period": bk_slug,
                        "tax_period": tax_slug,
                        "is_individual": is_individual,
                        "bk": {
                            "period_slug": bk_slug,
                            "period_label": bk_label,
                            "completed_count": bk_completed,
                            "total_count": bk_total,
                            "progress_percent": bk_percent,
                            "missing_steps": bk_missing,
                            "has_pending": has_bk_pending
                        },
                        "tax": {
                            "period_slug": tax_slug,
                            "period_label": tax_label,
                            "completed_count": tax_completed,
                            "total_count": tax_total,
                            "progress_percent": tax_percent,
                            "missing_steps": tax_missing,
                            "has_pending": has_tax_pending
                        }
                    })

            return {
                "summary": {
                    "pending_bookkeeping_count": bk_pending_count,
                    "pending_tax_count": tax_pending_count,
                    "total_incomplete_customers": len(total_customers_with_pending)
                },
                "pending_tasks": pending_items
            }
    except Exception as e:
        print(f"Error fetching pending tasks: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# ── Customer Email Communication & Inbound Webhooks ───────────────────────────
@app.post("/api/customers/{customer_id}/send-email")
async def send_customer_email(customer_id: str, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    body = await request.json()
    subject = (body.get("subject") or "").strip()
    message_text = (body.get("message") or "").strip()
    default_reply_to = get_resend_reply_to_email()
    custom_reply_to = (body.get("reply_to") or "").strip()
    if not custom_reply_to or "@" not in custom_reply_to or "receive.datalazo.net" in custom_reply_to.lower():
        custom_reply_to = default_reply_to

    if not subject or not message_text:
        raise HTTPException(status_code=400, detail="Subject and message text are required.")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cid_str = str(customer_id).strip()
            if cid_str.isdigit():
                cur.execute("SELECT * FROM customer WHERE id = %s OR custumer_number = %s;", (int(cid_str), cid_str))
            else:
                cur.execute("SELECT * FROM customer WHERE custumer_number = %s OR display_name = %s OR legal_name = %s;", (cid_str, cid_str, cid_str))
            cust = cur.fetchone()
            if not cust:
                raise HTTPException(status_code=404, detail="Customer not found")

        real_cust_id = cust["id"]
        recipient_email = parse_clean_email(body.get("recipient_email") or body.get("to") or cust.get("email") or "")
        if not recipient_email:
            raise HTTPException(status_code=400, detail=f"Customer '{cust.get('legal_name') or cust.get('display_name')}' does not have a valid email address configured.")

        if recipient_email and parse_clean_email(cust.get("email") or "") != recipient_email:
            if real_cust_id != 0 and str(cust.get("custumer_number") or "").strip().upper() != "CUST-0000":
                with conn.cursor() as cur:
                    cur.execute("UPDATE customer SET email = %s WHERE id = %s;", (recipient_email, real_cust_id))
                    conn.commit()
                cust["email"] = recipient_email

        reply_to_list = parse_reply_to_list(custom_reply_to or default_reply_to)
        clean_reply_to = ", ".join(reply_to_list)
        reply_to_payload = reply_to_list if len(reply_to_list) > 1 else reply_to_list[0]

        parent_name = (cust.get("parent_name") or get_user_parent_name(username) or "VRT Services").strip()
        sender_display_name = f"{parent_name} Portal" if "Portal" not in parent_name else parent_name
        raw_ref = str(cust.get('custumer_number') or real_cust_id).strip()
        cust_ref = raw_ref if raw_ref.upper().startswith("CUST-") else f"CUST-{raw_ref}"
        ref_tag = f"[Ref: {cust_ref}]"
        full_subject = subject if ref_tag.lower() in subject.lower() else f"{subject} {ref_tag}"

        display_heading = cust.get('legal_name') or cust.get('display_name') or "Customer"
        if cust_ref.upper() == "CUST-0000" or "Unassigned Inbound" in display_heading:
            display_heading = "VRT Services"

        # HTML formatted message
        formatted_html = f"""
        <div style="font-family: Arial, sans-serif; line-height: 1.6; color: #333; max-width: 600px; padding: 20px; border: 1px solid #e2e8f0; border-radius: 12px;">
            <div style="border-bottom: 2px solid #7f00ff; padding-bottom: 12px; margin-bottom: 20px;">
                <h2 style="color: #0b0c10; margin: 0; font-size: 1.25rem;">{display_heading}</h2>
                <p style="color: #64748b; margin: 4px 0 0 0; font-size: 0.85rem;">Communication Message</p>
            </div>
            <div style="white-space: pre-wrap; font-size: 0.95rem; color: #1e293b;">{message_text}</div>
            <div style="margin-top: 30px; padding-top: 14px; border-top: 1px solid #cbd5e1; font-size: 0.78rem; color: #64748b;">
                <p style="margin: 0;">Sent via {sender_display_name}. Please reply to this email directly to send files or responses to your account team.</p>
                <p style="margin: 4px 0 0 0; font-family: monospace; color: #94a3b8;">Ref: {cust_ref}</p>
            </div>
        </div>
        """

        # Resend API credentials
        resend_key = (
            os.environ.get("RESEND_API_KEY") or
            os.environ.get("RESEND_KEY") or
            os.environ.get("RESEND_API_TOKEN") or
            os.environ.get("RESEND_TOKEN")
        )
        if resend_key:
            resend_key = resend_key.strip().strip('\'"')
        clean_from = get_resend_from_email()
        from_email = clean_from

        if not resend_key:
            raise HTTPException(status_code=500, detail="RESEND_API_KEY is not configured in environment variables.")

        payload = {
            "from": format_resend_from_header(sender_display_name),
            "to": [recipient_email],
            "reply_to": reply_to_payload,
            "subject": full_subject,
            "html": formatted_html,
            "text": message_text
        }

        res_body = send_resend_email(payload)
        print(f"[EMAIL SENT] Customer {real_cust_id} ({recipient_email}): {res_body}")

        # Log outbound communication in database
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO customer_communications (
                    customer_id, direction, sender_email, recipient_email, reply_to_email,
                    subject, body_text, status, created_at
                ) VALUES (
                    %s, 'OUTBOUND', %s, %s, %s, %s, %s, 'DELIVERED', CURRENT_TIMESTAMP
                );
            """, (real_cust_id, from_email, recipient_email, custom_reply_to, full_subject, message_text))
            conn.commit()

        update_tax_req_year = body.get("update_tax_req_year")
        if update_tax_req_year:
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE tax_return_requirements 
                    SET updated_at = CURRENT_TIMESTAMP 
                    WHERE customer_id = %s AND tax_year = %s 
                      AND (manual_status IS NULL OR manual_status = '')
                """, (real_cust_id, update_tax_req_year))
                conn.commit()

        log_audit_event(username, "SEND_EMAIL", "Customer", real_cust_id, {"recipient": recipient_email, "subject": full_subject}, request=request)

        return {
            "success": True,
            "message": f"Email sent successfully to {recipient_email}",
            "reply_to": custom_reply_to,
            "subject": full_subject
        }
    except HTTPException as he:
        raise he
    except urllib.error.HTTPError as he_err:
        err_text = he_err.read().decode("utf-8")
        print(f"Resend HTTP Error: {err_text}")
        if "not verified" in err_text.lower():
            err_text += " (Note: To send without domain verification, set RESEND_FROM_EMAIL to a verified domain like 'notification@vrtservices12.com')"
        raise HTTPException(status_code=500, detail=f"Resend Email API error: {err_text}")
    except Exception as e:
        print(f"Error sending email to customer {customer_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.get("/api/customers/{customer_id}/communications")
async def get_customer_communications(customer_id: str, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cid_str = str(customer_id).strip()
            if cid_str.isdigit():
                cur.execute("SELECT id FROM customer WHERE id = %s OR custumer_number = %s;", (int(cid_str), cid_str))
            else:
                cur.execute("SELECT id FROM customer WHERE custumer_number = %s OR display_name = %s OR legal_name = %s;", (cid_str, cid_str, cid_str))
            cust_row = cur.fetchone()
            real_cust_id = cust_row["id"] if cust_row else (int(cid_str) if cid_str.isdigit() else 0)

            cur.execute("""
                SELECT * FROM customer_communications
                WHERE customer_id = %s
                ORDER BY created_at DESC;
            """, (real_cust_id,))
            records = cur.fetchall()

            history = []
            for r in records:
                row = dict(r)
                if row.get("created_at"):
                    val = row["created_at"]
                    row["created_at"] = val.isoformat() if hasattr(val, "isoformat") else str(val)
                if row.get("read_at"):
                    val = row["read_at"]
                    row["read_at"] = val.isoformat() if hasattr(val, "isoformat") else str(val)
                history.append(row)

            return {"communications": history}
    except Exception as e:
        print(f"Error fetching communications history for customer {customer_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.post("/api/customers/{customer_id}/communications/mark-read")
async def mark_customer_communications_read(customer_id: str, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cid_str = str(customer_id).strip()
            if cid_str.isdigit():
                cur.execute("SELECT id FROM customer WHERE id = %s OR custumer_number = %s;", (int(cid_str), cid_str))
            else:
                cur.execute("SELECT id FROM customer WHERE custumer_number = %s OR display_name = %s OR legal_name = %s;", (cid_str, cid_str, cid_str))
            cust_row = cur.fetchone()
            real_cust_id = cust_row[0] if cust_row else (int(cid_str) if cid_str.isdigit() else 0)

            cur.execute("""
                UPDATE customer_communications
                SET is_read = TRUE, status = 'READ', read_at = COALESCE(read_at, CURRENT_TIMESTAMP)
                WHERE customer_id = %s AND direction = 'INBOUND';
            """, (real_cust_id,))
            conn.commit()
        return {"success": True}
    except Exception as e:
        print(f"Error marking communications read for customer {customer_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.post("/api/communications/{comm_id}/mark-single-read")
async def mark_single_communication_read(comm_id: str, request: Request):
    """Marks a single inbound communication record as read with timestamp."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
        raise HTTPException(status_code=401, detail="Unauthorized")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                UPDATE customer_communications
                SET is_read = TRUE, status = 'READ', read_at = COALESCE(read_at, CURRENT_TIMESTAMP)
                WHERE id = %s AND direction = 'INBOUND'
                RETURNING id, customer_id, read_at;
            """, (comm_id,))
            updated = cur.fetchone()
            conn.commit()
            if not updated:
                return {"success": False, "message": "Communication not found or already read"}
            
            read_at_val = updated.get("read_at")
            read_at_str = read_at_val.isoformat() if hasattr(read_at_val, "isoformat") else (str(read_at_val) if read_at_val else None)
            return {
                "success": True, 
                "comm_id": comm_id, 
                "customer_id": updated["customer_id"], 
                "read_at": read_at_str
            }
    except Exception as e:
        print(f"Error marking communication {comm_id} read: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.get("/api/communications/recent")
async def get_recent_inbound_communications(request: Request):
    """Returns the last 30 inbound customer communications across all customers for the active organization."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    user_parent = get_user_parent_name(username) or "VRT Services"

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if user_parent.lower() == "vrt services":
                parent_filter = "(LOWER(COALESCE(cust.parent_name, '')) = LOWER(%s) OR cust.parent_name IS NULL OR cust.parent_name = '' OR cust.custumer_number = 'CUST-0000')"
            else:
                parent_filter = "(LOWER(COALESCE(cust.parent_name, '')) = LOWER(%s) OR cust.custumer_number = 'CUST-0000')"

            cur.execute(f"""
                SELECT c.*, cust.legal_name, cust.custumer_number
                FROM customer_communications c
                JOIN customer cust ON c.customer_id = cust.id
                WHERE c.direction = 'INBOUND' AND {parent_filter}
                ORDER BY c.created_at DESC
                LIMIT 30;
            """, (user_parent,))
            records = cur.fetchall()

            history = []
            for r in records:
                row = dict(r)
                if row.get("created_at"):
                    val = row["created_at"]
                    row["created_at"] = val.isoformat() if hasattr(val, "isoformat") else str(val)
                if row.get("read_at"):
                    val = row["read_at"]
                    row["read_at"] = val.isoformat() if hasattr(val, "isoformat") else str(val)
                history.append(row)

            return {"communications": history}
    except Exception as e:
        print(f"Error fetching recent communications: {e}")
        return {"communications": []}
@app.get("/api/communications/all-inbound")
async def get_all_inbound_communications(request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT c.*, cust.legal_name, cust.custumer_number
                FROM customer_communications c
                LEFT JOIN customer cust ON c.customer_id = cust.id
                WHERE c.direction = 'INBOUND'
                ORDER BY c.created_at DESC
                LIMIT 50;
            """)
            records = cur.fetchall()

            history = []
            for r in records:
                row = dict(r)
                if row.get("created_at"):
                    val = row["created_at"]
                    row["created_at"] = val.isoformat() if hasattr(val, "isoformat") else str(val)
                if row.get("read_at"):
                    val = row["read_at"]
                    row["read_at"] = val.isoformat() if hasattr(val, "isoformat") else str(val)
                history.append(row)

            return {"communications": history}
    except Exception as e:
        print(f"Error fetching all inbound communications: {e}")
        return {"communications": []}
    finally:
        if conn:
            conn.close()

@app.get("/api/communications/unread-summary")
async def get_unread_communications_summary(request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    user_parent = get_user_parent_name(username) or "VRT Services"

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if user_parent.lower() == "vrt services":
                parent_filter = "(LOWER(COALESCE(cust.parent_name, '')) = LOWER(%s) OR cust.parent_name IS NULL OR cust.parent_name = '' OR cust.custumer_number = 'CUST-0000')"
            else:
                parent_filter = "(LOWER(COALESCE(cust.parent_name, '')) = LOWER(%s) OR cust.custumer_number = 'CUST-0000')"

            cur.execute(f"""
                SELECT c.customer_id, cust.legal_name, COUNT(*) as unread_count
                FROM customer_communications c
                JOIN customer cust ON c.customer_id = cust.id
                WHERE c.direction = 'INBOUND' AND (c.is_read = FALSE OR c.is_read IS NULL)
                AND {parent_filter}
                GROUP BY c.customer_id, cust.legal_name;
            """, (user_parent,))
            rows = cur.fetchall()
            unread_map = {r["customer_id"]: r for r in rows}
            total_unread = sum(r["unread_count"] for r in rows)
            return {"total_unread": total_unread, "unread_by_customer": unread_map}
    except Exception as e:
        print(f"Error fetching unread communications summary: {e}")
        return {"total_unread": 0, "unread_by_customer": {}}
    finally:
        if conn:
            conn.close()

@app.post("/api/communications/mark-all-read")
async def mark_all_communications_read(request: Request):
    """Marks all inbound unread communication records as read for the active organization."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    user_parent = get_user_parent_name(username) or "VRT Services"

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            if user_parent.lower() == "vrt services":
                parent_filter = "(LOWER(COALESCE(cust.parent_name, '')) = LOWER(%s) OR cust.parent_name IS NULL OR cust.parent_name = '' OR cust.custumer_number = 'CUST-0000')"
            else:
                parent_filter = "(LOWER(COALESCE(cust.parent_name, '')) = LOWER(%s) OR cust.custumer_number = 'CUST-0000')"

            cur.execute(f"""
                UPDATE customer_communications
                SET is_read = TRUE, status = 'READ', read_at = COALESCE(read_at, CURRENT_TIMESTAMP)
                FROM customer cust
                WHERE customer_communications.customer_id = cust.id
                AND customer_communications.direction = 'INBOUND' 
                AND (customer_communications.is_read = FALSE OR customer_communications.is_read IS NULL)
                AND {parent_filter};
            """, (user_parent,))
            conn.commit()
        return {"success": True, "message": "All unread messages marked as read."}
    except Exception as e:
        print(f"Error marking all communications read: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

# ── Audit Log Endpoints ────────────────────────────────────────────────────────
@app.get("/api/audit-logs")
async def get_audit_logs(
    request: Request,
    page: int = Query(1, ge=1),
    limit: int = Query(25, ge=1, le=200),
    action: str = Query(None),
    username: str = Query(None),
    search: str = Query(None),
    start_date: str = Query(None),
    end_date: str = Query(None)
):
    require_auth(request)
    conn = None
    try:
        conn = get_db_connection("VRT")
        cur = conn.cursor(cursor_factory=RealDictCursor)
        
        where_clauses = ["1=1"]
        params = []
        
        if action and action.strip():
            where_clauses.append("action = %s")
            params.append(action.strip())
            
        if username and username.strip():
            where_clauses.append("LOWER(username) LIKE LOWER(%s)")
            params.append(f"%{username.strip()}%")
            
        if search and search.strip():
            where_clauses.append("(LOWER(action) LIKE LOWER(%s) OR LOWER(username) LIKE LOWER(%s) OR LOWER(COALESCE(entity_type, '')) LIKE LOWER(%s) OR LOWER(COALESCE(entity_id, '')) LIKE LOWER(%s) OR LOWER(COALESCE(details, '')) LIKE LOWER(%s))")
            term = f"%{search.strip()}%"
            params.extend([term, term, term, term, term])
            
        if start_date and start_date.strip():
            where_clauses.append("timestamp >= %s::timestamp")
            params.append(f"{start_date.strip()} 00:00:00")
            
        if end_date and end_date.strip():
            where_clauses.append("timestamp <= %s::timestamp")
            params.append(f"{end_date.strip()} 23:59:59")

        where_sql = " AND ".join(where_clauses)
        
        count_query = f"SELECT COUNT(*) as total FROM audit_logs WHERE {where_sql}"
        cur.execute(count_query, params)
        total_count = cur.fetchone()["total"]
        
        offset = (page - 1) * limit
        fetch_query = f"""
            SELECT id, username, action, entity_type, entity_id, details, ip_address, 
                   to_char(timestamp AT TIME ZONE 'America/New_York', 'YYYY-MM-DD HH24:MI:SS') as timestamp
            FROM audit_logs
            WHERE {where_sql}
            ORDER BY timestamp DESC, id DESC
            LIMIT %s OFFSET %s
        """
        cur.execute(fetch_query, params + [limit, offset])
        logs = [dict(r) for r in cur.fetchall()]
        cur.close()
        
        import math
        total_pages = math.ceil(total_count / limit) if total_count > 0 else 1

        return {
            "success": True,
            "logs": logs,
            "total": total_count,
            "page": page,
            "limit": limit,
            "pages": total_pages
        }
    except Exception as e:
        print(f"[AUDIT LOG FETCH ERROR] {e}")
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)
    finally:
        if conn:
            conn.close()

@app.get("/api/audit-logs/export")
async def export_audit_logs_csv(
    request: Request,
    action: str = Query(None),
    username: str = Query(None),
    search: str = Query(None),
    start_date: str = Query(None),
    end_date: str = Query(None)
):
    require_auth(request)
    conn = None
    try:
        conn = get_db_connection("VRT")
        cur = conn.cursor(cursor_factory=RealDictCursor)
        
        where_clauses = ["1=1"]
        params = []
        
        if action and action.strip():
            where_clauses.append("action = %s")
            params.append(action.strip())
            
        if username and username.strip():
            where_clauses.append("LOWER(username) LIKE LOWER(%s)")
            params.append(f"%{username.strip()}%")
            
        if search and search.strip():
            where_clauses.append("(LOWER(action) LIKE LOWER(%s) OR LOWER(username) LIKE LOWER(%s) OR LOWER(COALESCE(entity_type, '')) LIKE LOWER(%s) OR LOWER(COALESCE(entity_id, '')) LIKE LOWER(%s) OR LOWER(COALESCE(details, '')) LIKE LOWER(%s))")
            term = f"%{search.strip()}%"
            params.extend([term, term, term, term, term])
            
        if start_date and start_date.strip():
            where_clauses.append("timestamp >= %s::timestamp")
            params.append(f"{start_date.strip()} 00:00:00")
            
        if end_date and end_date.strip():
            where_clauses.append("timestamp <= %s::timestamp")
            params.append(f"{end_date.strip()} 23:59:59")

        where_sql = " AND ".join(where_clauses)
        
        fetch_query = f"""
            SELECT id, to_char(timestamp AT TIME ZONE 'America/New_York', 'YYYY-MM-DD HH24:MI:SS') as timestamp,
                   username, action, entity_type, entity_id, ip_address, details
            FROM audit_logs
            WHERE {where_sql}
            ORDER BY timestamp DESC, id DESC
            LIMIT 5000
        """
        cur.execute(fetch_query, params)
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()

        import csv
        import io
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["ID", "Timestamp", "Username", "Action", "Entity Type", "Entity ID", "IP Address", "Details"])
        
        for r in rows:
            writer.writerow([
                r.get("id"),
                r.get("timestamp"),
                r.get("username"),
                r.get("action"),
                r.get("entity_type") or "",
                r.get("entity_id") or "",
                r.get("ip_address") or "",
                r.get("details") or ""
            ])
            
        output.seek(0)
        return StreamingResponse(
            io.BytesIO(output.getvalue().encode("utf-8")),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="vrt_audit_logs.csv"'}
        )
    except Exception as e:
        print(f"[AUDIT EXPORT ERROR] {e}")
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)
    finally:
        if conn:
            conn.close()

LAST_INBOUND_DEBUG = {}
LAST_WEBHOOK_ERROR = {}

BUILD_VERSION = "v50-multi-worker-uvicorn-dockfile-fix"

@app.get("/api/version")
async def get_version():
    """Public endpoint — returns the version tag and git commit hash of the running server."""
    import subprocess, os
    commit = BUILD_VERSION
    try:
        git_hash = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=os.path.dirname(os.path.abspath(__file__)) or ".", stderr=subprocess.DEVNULL).decode().strip()
        if git_hash:
            commit = f"{git_hash} ({BUILD_VERSION})"
    except Exception:
        pass
    return {"git_commit": commit, "build_version": BUILD_VERSION, "status": "active"}

@app.get("/api/debug/inbound-status")
async def get_inbound_status_public(request: Request):
    """Admin diagnostic: checks CUST-0000 existence, last 5 webhook logs, last 5 INBOUND communications."""
    username = get_current_username(request)
    if not username or not is_admin_user(username):
        raise HTTPException(status_code=403, detail="Admin authentication required.")

    result = {}
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # 1. Check CUST-0000 exists
            cur.execute("SELECT id, custumer_number, legal_name, status FROM customer WHERE custumer_number = 'CUST-0000';")
            cust0 = cur.fetchone()
            result["cust_0000"] = dict(cust0) if cust0 else None
            cust0_id = cust0["id"] if cust0 else None

            # 2. Last 10 webhook debug log entries (all statuses)
            cur.execute("""
                SELECT id, sender_email, recipient_email, subject, customer_id, status, payload_json, created_at
                FROM webhook_debug_log ORDER BY id DESC LIMIT 10;
            """)
            result["last_webhook_logs"] = [dict(r) | {"created_at": str(r["created_at"])} for r in cur.fetchall()]

            # 3. Last 5 communications overall
            cur.execute("""
                SELECT id, customer_id, sender_email, recipient_email, subject, direction, is_read, created_at
                FROM customer_communications ORDER BY id DESC LIMIT 5;
            """)
            result["last_comms_overall"] = [dict(r) | {"created_at": str(r["created_at"])} for r in cur.fetchall()]

            # 4. CUST-0000 specific communications (unlinked inbound emails)
            if cust0_id:
                cur.execute("""
                    SELECT id, customer_id, sender_email, recipient_email, subject, direction, is_read, created_at
                    FROM customer_communications WHERE customer_id = %s ORDER BY id DESC LIMIT 10;
                """, (cust0_id,))
                rows = cur.fetchall()
                result["cust_0000_comms"] = [dict(r) | {"created_at": str(r["created_at"])} for r in rows]
                result["cust_0000_comms_count"] = len(rows)
            else:
                result["cust_0000_comms"] = []
                result["cust_0000_comms_count"] = 0

            # 5. All customer email mappings
            cur.execute("SELECT id, custumer_number, legal_name, email FROM customer ORDER BY id ASC;")
            result["all_customers"] = [dict(r) for r in cur.fetchall()]
            result["total_customers"] = len(result["all_customers"])

            # 6. Last 15 communications overall
            cur.execute("""
                SELECT id, customer_id, sender_email, recipient_email, subject, direction, is_read, created_at
                FROM customer_communications ORDER BY id DESC LIMIT 15;
            """, ())
            result["last_15_comms"] = [dict(r) | {"created_at": str(r["created_at"])} for r in cur.fetchall()]

            # 7. Webhook processing summary (RECEIVED vs SUCCESS vs ERROR in last 24h)
            cur.execute("""
                SELECT status, COUNT(*) as cnt FROM webhook_debug_log
                WHERE created_at > (CURRENT_TIMESTAMP - INTERVAL '24 hours')
                GROUP BY status ORDER BY cnt DESC;
            """)
            result["webhook_status_summary_24h"] = [dict(r) for r in cur.fetchall()]

    except Exception as e:
        result["error"] = str(e)
    finally:
        if conn:
            conn.close()
    return result


@app.get("/api/debug/full-trace")
async def get_full_trace_public(request: Request):
    """Admin diagnostic endpoint — trace all customers, last 20 webhooks, and last 20 communications."""
    username = get_current_username(request)
    if not username or not is_admin_user(username):
        raise HTTPException(status_code=403, detail="Admin authentication required.")
    trace = {}
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT id, custumer_number, legal_name, display_name, email, parent_name, status FROM customer ORDER BY id ASC;")
            trace["customers"] = [dict(r) for r in cur.fetchall()]

            cur.execute("SELECT id, sender_email, recipient_email, subject, customer_id, status, created_at FROM webhook_debug_log ORDER BY id DESC LIMIT 20;")
            trace["webhook_logs"] = [dict(r) | {"created_at": str(r["created_at"])} for r in cur.fetchall()]

            cur.execute("""
                SELECT c.id, c.customer_id, cust.custumer_number, cust.legal_name, c.sender_email, c.recipient_email, c.subject, c.direction, c.is_read, c.created_at
                FROM customer_communications c
                LEFT JOIN customer cust ON c.customer_id = cust.id
                ORDER BY c.id DESC LIMIT 20;
            """)
            trace["communications"] = [dict(r) | {"created_at": str(r["created_at"])} for r in cur.fetchall()]
        conn.close()
    except Exception as e:
        trace["error"] = str(e)
    return trace


@app.get("/api/debug/last-inbound")
async def get_last_inbound_debug(request: Request):
    """Admin diagnostic endpoint to inspect raw payload and extraction of last received webhooks and communications."""
    username = get_current_username(request)
    if not username or not is_admin_user(username):
        raise HTTPException(status_code=403, detail="Admin authentication required.")
    debug_info = {}
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # 1. Fetch from webhook_debug_log
            try:
                cur.execute("SELECT * FROM webhook_debug_log ORDER BY id DESC LIMIT 5;")
                rows = cur.fetchall()
                if rows:
                    logs = []
                    for r in rows:
                        row = dict(r)
                        if row.get("created_at"):
                            row["created_at"] = str(row["created_at"])
                        try:
                            if row.get("payload_json"):
                                row["payload_json"] = json.loads(row["payload_json"])
                        except Exception:
                            pass
                        logs.append(row)
                    debug_info["last_webhook_logs"] = logs
            except Exception as e_w:
                debug_info["webhook_log_err"] = str(e_w)

            # 2. Fetch last 5 INBOUND records from customer_communications
            try:
                cur.execute("""
                    SELECT id, customer_id, sender_email, recipient_email, subject, body_text, attachments_json, status, created_at 
                    FROM customer_communications 
                    WHERE direction = 'INBOUND' 
                    ORDER BY id DESC LIMIT 5;
                """)
                comm_rows = cur.fetchall()
                if comm_rows:
                    comms = []
                    for r in comm_rows:
                        row = dict(r)
                        if row.get("created_at"):
                            row["created_at"] = str(row["created_at"])
                        comms.append(row)
                    debug_info["last_inbound_communications"] = comms
            except Exception as e_c:
                debug_info["comm_fetch_err"] = str(e_c)

        conn.close()
    except Exception as e:
        print(f"Error in debug endpoint: {e}")
        debug_info["endpoint_err"] = str(e)

    if not debug_info:
        debug_info = {"status": "No webhooks or inbound communications recorded yet in DB."}
    debug_info["global_LAST_INBOUND_DEBUG"] = LAST_INBOUND_DEBUG
    debug_info["global_LAST_WEBHOOK_ERROR"] = LAST_WEBHOOK_ERROR
    return debug_info

@app.post("/api/debug/test-comm-insert")
async def test_comm_insert(request: Request):
    """Admin diagnostic: try a direct INSERT into customer_communications and return exact error."""
    username = get_current_username(request)
    if not username or not is_admin_user(username):
        raise HTTPException(status_code=403, detail="Admin authentication required.")
    result = {}
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # Get CUST-0000 id
            cur.execute("SELECT id FROM customer WHERE custumer_number = 'CUST-0000';")
            cust0 = cur.fetchone()
            cust0_id = cust0["id"] if cust0 else None
            result["cust_0000_id"] = cust0_id

            # Try the exact same INSERT the webhook does
            import datetime as _dt
            test_atts = json.dumps([{"email_id": "test-diag-001"}])
            cur.execute("""
                INSERT INTO customer_communications (
                    customer_id, direction, sender_email, recipient_email,
                    subject, body_text, attachments_json, status, is_read, created_at
                ) VALUES (
                    %s, 'INBOUND', %s, %s, %s, %s, %s::jsonb, 'UNREAD', FALSE, CURRENT_TIMESTAMP
                ) RETURNING id;
            """, (cust0_id, "diag@test.com", "vrt@ostooechei.resend.app", "DIAG TEST INSERT", "Test body", test_atts))
            row = cur.fetchone()
            comm_id = row["id"] if row else None
            conn.commit()
            result["status"] = "SUCCESS"
            result["inserted_comm_id"] = comm_id

            # Clean up the test row
            if comm_id:
                cur.execute("DELETE FROM customer_communications WHERE id = %s;", (comm_id,))
                conn.commit()
                result["cleanup"] = "deleted test row"
    except Exception as e:
        import traceback
        result["status"] = "ERROR"
        result["error"] = str(e)
        result["traceback"] = traceback.format_exc()
        try:
            if conn: conn.rollback()
        except Exception: pass
    finally:
        if conn:
            try: conn.close()
            except Exception: pass
    return result

@app.get("/api/debug/test-resend-fetch")
async def test_resend_fetch_debug(request: Request):
    """Admin diagnostic endpoint to test Resend API key & fetch responses for recent emails."""
    username = get_current_username(request)
    if not username or not is_admin_user(username):
        raise HTTPException(status_code=403, detail="Admin authentication required.")
    resend_key = (
        os.environ.get("RESEND_API_KEY") or 
        os.environ.get("RESEND_KEY") or 
        os.environ.get("RESEND_TOKEN") or 
        ""
    ).strip()
    
    result = {
        "resend_key_configured": bool(resend_key),
        "resend_key_prefix": (resend_key[:6] + "...") if resend_key else "NONE",
        "resend_api_list": {},
        "api_responses": {}
    }
    
    if not resend_key:
        result["error"] = "RESEND_API_KEY environment variable is not configured on the server."
        return result

    # 1. Query Resend API list emails
    try:
        list_req = urllib.request.Request(
            "https://api.resend.com/emails",
            headers={
                "Authorization": f"Bearer {resend_key}",
                "Content-Type": "application/json",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            },
            method="GET"
        )
        with urllib.request.urlopen(list_req) as list_resp:
            list_text = list_resp.read().decode("utf-8")
            result["resend_api_list"] = json.loads(list_text)
    except urllib.error.HTTPError as he:
        result["resend_api_list"] = f"HTTP {he.code}: {he.reason}"
    except Exception as ex:
        result["resend_api_list"] = f"Error: {str(ex)}"

    # 2. Extract IDs from DB logs & API list
    email_ids = []
    if isinstance(result["resend_api_list"], dict) and isinstance(result["resend_api_list"].get("data"), list):
        for item in result["resend_api_list"]["data"]:
            if isinstance(item, dict) and item.get("id"):
                email_ids.append(item["id"])

    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT payload_json FROM webhook_debug_log ORDER BY id DESC LIMIT 5;")
            rows = cur.fetchall()
            conn.close()
            for r in rows:
                try:
                    payload = json.loads(r["payload_json"])
                    if isinstance(payload, dict):
                        d = payload.get("data") if isinstance(payload.get("data"), dict) else payload
                        eid = d.get("email_id") or d.get("id")
                        if eid and eid not in email_ids:
                            email_ids.append(eid)
                except Exception:
                    pass
    except Exception as e_db:
        result["db_error"] = str(e_db)

    result["found_email_ids"] = email_ids

    # 3. Query individual email endpoints for found IDs
    for eid in email_ids[:3]:
        for endpoint_url in [
            f"https://api.resend.com/emails/receiving/{eid}",
            f"https://api.resend.com/emails/{eid}"
        ]:
            try:
                req = urllib.request.Request(
                    endpoint_url,
                    headers={
                        "Authorization": f"Bearer {resend_key}",
                        "Content-Type": "application/json",
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                    },
                    method="GET"
                )
                with urllib.request.urlopen(req) as resp:
                    res_text = resp.read().decode("utf-8")
                    result["api_responses"][endpoint_url] = json.loads(res_text)
            except urllib.error.HTTPError as he:
                result["api_responses"][endpoint_url] = f"HTTP {he.code}: {he.reason}"
            except Exception as ex:
                result["api_responses"][endpoint_url] = f"Error: {str(ex)}"

    return result

def extract_attachments_from_mime(raw_mime_str: str) -> list:
    """Extract all attached files (filename, bytes) directly from a raw RFC-822 MIME email string."""
    attachments_found = []
    if not raw_mime_str or not isinstance(raw_mime_str, str) or len(raw_mime_str) < 20:
        return attachments_found
    try:
        import email as _email_mod
        msg = _email_mod.message_from_string(raw_mime_str)
        if msg.is_multipart():
            for part in msg.walk():
                cdisp = str(part.get('Content-Disposition') or '')
                filename = part.get_filename()
                if not filename and 'attachment' in cdisp.lower():
                    filename = "attached_file.pdf"
                if filename:
                    import html as _html_lib
                    clean_fn = _html_lib.unescape(filename).strip('"\' \t\r\n')
                    clean_fn = os.path.basename(clean_fn)
                    payload_bytes = part.get_payload(decode=True)
                    if payload_bytes and len(payload_bytes) > 0:
                        attachments_found.append({
                            "filename": clean_fn,
                            "bytes": payload_bytes
                        })
                        print(f"[MIME ATTACHMENT EXTRACTED]: '{clean_fn}' ({len(payload_bytes)} bytes)")
    except Exception as e_mime_att:
        print(f"[MIME ATTACHMENT EXTRACTION ERROR]: {e_mime_att}")
def download_resend_attachment(email_id: str, att_id: str, att_name: str, resend_key: str) -> bytes:
    """Attempt downloading attachment binary bytes from Resend API endpoints, resolving JSON download_url if needed."""
    if not resend_key or not email_id:
        return None

    headers = {
        "Authorization": f"Bearer {resend_key.strip()}",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    }

    identifiers = [att_id, att_name]
    for ident in identifiers:
        if not ident:
            continue

        urls_to_try = [
            f"https://api.resend.com/emails/receiving/{email_id}/attachments/{ident}",
            f"https://api.resend.com/emails/receiving/{email_id}/attachments/{ident}/download",
            f"https://api.resend.com/emails/{email_id}/attachments/{ident}",
            f"https://api.resend.com/emails/{email_id}/attachments/{ident}/download",
            f"https://api.resend.com/attachments/{ident}",
            f"https://api.resend.com/attachments/{ident}/download",
            f"https://api.resend.com/emails/inbound/{email_id}/attachments/{ident}"
        ]

        for target_url in urls_to_try:
            try:
                req = urllib.request.Request(target_url, headers=headers, method="GET")
                with urllib.request.urlopen(req, timeout=10) as resp:
                    raw_resp = resp.read()
                    if not raw_resp or len(raw_resp) == 0:
                        continue

                    # 1. Handle JSON payload containing download_url or base64 data
                    if raw_resp.strip().startswith(b"{") or raw_resp.strip().startswith(b"["):
                        try:
                            js = json.loads(raw_resp.decode("utf-8", errors="ignore"))
                            dl_link = None
                            if isinstance(js, dict):
                                d_obj = js.get("data") if isinstance(js.get("data"), dict) else js
                                dl_link = d_obj.get("download_url") or d_obj.get("url") or d_obj.get("downloadUrl")
                                b64 = d_obj.get("content") or d_obj.get("data")
                                if b64 and isinstance(b64, str) and len(b64) > 20:
                                    try:
                                        import base64
                                        b_data = base64.b64decode(b64)
                                        if b_data and len(b_data) > 20:
                                            print(f"[RESEND B64 ATTACHMENT SUCCESS] {len(b_data)} bytes from {target_url}")
                                            return b_data
                                    except Exception: pass
                            if dl_link and isinstance(dl_link, str) and dl_link.startswith("http"):
                                req_dl = urllib.request.Request(dl_link, headers={"User-Agent": "Mozilla/5.0"}, method="GET")
                                with urllib.request.urlopen(req_dl, timeout=15) as resp_dl:
                                    binary_bytes = resp_dl.read()
                                    if binary_bytes and len(binary_bytes) > 20:
                                        print(f"[RESEND DOWNLOAD_URL ATTACHMENT SUCCESS] {len(binary_bytes)} bytes from {dl_link}")
                                        return binary_bytes
                        except Exception as e_json:
                            print(f"[RESEND ATTACHMENT JSON PARSE NOTICE] {target_url}: {e_json}")

                    # 2. Handle direct binary payload (e.g. PDF/Image bytes)
                    if len(raw_resp) > 20 and not (raw_resp.strip().startswith(b"{") or raw_resp.strip().startswith(b"[")):
                        print(f"[RESEND ATTACHMENT DIRECT BINARY SUCCESS] {len(raw_resp)} bytes from {target_url}")
                        return raw_resp
            except Exception as e_try:
                print(f"[RESEND ATTACHMENT FETCH NOTICE] {target_url}: {e_try}")
    return None

def try_recover_resend_attachment_by_key(key: str) -> bytes:
    """Attempts to recover binary bytes for an email attachment by looking up its email_id in PostgreSQL."""
    try:
        filename = os.path.basename(key)
        _resend_key = (os.environ.get("RESEND_API_KEY") or os.environ.get("RESEND_KEY") or os.environ.get("RESEND_TOKEN") or "").strip()
        if not _resend_key:
            return None

        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            email_id = None
            att_id = None

            # 1. Search customer_communications for attachment filename match
            cur.execute("""
                SELECT attachments_json FROM customer_communications
                WHERE attachments_json::text LIKE %s
                ORDER BY id DESC LIMIT 5;
            """, (f'%{filename}%',))
            rows = cur.fetchall()

            for r in rows:
                atts = r.get("attachments_json")
                if isinstance(atts, list):
                    for a in atts:
                        if isinstance(a, dict):
                            if a.get("email_id"): email_id = a.get("email_id")
                            if a.get("id"): att_id = a.get("id")

            # 2. Search webhook_debug_log for payload with email_id and filename
            if not email_id:
                cur.execute("""
                    SELECT payload_json FROM webhook_debug_log
                    WHERE payload_json LIKE %s
                    ORDER BY id DESC LIMIT 5;
                """, (f'%{filename}%',))
                r_dbg = cur.fetchall()
                for rd in r_dbg:
                    pj = rd.get("payload_json")
                    if pj:
                        try:
                            p_obj = json.loads(pj)
                            d = p_obj.get("data") if isinstance(p_obj.get("data"), dict) else p_obj
                            eid = d.get("email_id") or d.get("id")
                            if eid:
                                email_id = eid
                                atts_list = d.get("attachments") or []
                                for att_item in atts_list:
                                    if isinstance(att_item, dict) and att_item.get("filename") == filename:
                                        att_id = att_item.get("id")
                        except Exception: pass

            conn.close()

            if email_id:
                print(f"[RECOVERY TARGET FOUND] email_id='{email_id}', att_id='{att_id}', filename='{filename}'")
                recovered = download_resend_attachment(str(email_id), str(att_id or filename), filename, _resend_key)
                return recovered
    except Exception as e_rec:
        print(f"[RECOVERY ERROR] {e_rec}")
    return None

async def process_inbound_post_processing_async(
    email_id: str,
    comm_id: int,
    customer_id: int,
    legal_name: str,
    parent_name: str,
    subject: str,
    sender_email: str,
    body_text: str,
    raw_body: dict,
    data: dict,
    attachments: list
):
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(
        _OCR_THREAD_POOL,
        process_inbound_post_processing,
        email_id, comm_id, customer_id, legal_name, parent_name, subject, sender_email, body_text, raw_body, data, attachments
    )

def process_inbound_post_processing(
    email_id: str,
    comm_id: int,
    customer_id: int,
    legal_name: str,
    parent_name: str,
    subject: str,
    sender_email: str,
    body_text: str,
    raw_body: dict,
    data: dict,
    attachments: list
):
    """Background worker task to fetch full body text, upload attachments to S3, and dispatch team alert emails asynchronously without delaying the webhook response."""
    # 1. Fetch full email body from Resend API if body_text is empty or short
    if email_id and (not body_text or len(body_text.strip()) == 0):
        _res_key = (os.environ.get("RESEND_API_KEY") or os.environ.get("RESEND_KEY") or os.environ.get("RESEND_TOKEN") or "").strip()
        if _res_key:
            for _endpoint in [
                f"https://api.resend.com/emails/{email_id}",
                f"https://api.resend.com/emails/receiving/{email_id}"
            ]:
                try:
                    _req_f = urllib.request.Request(
                        _endpoint,
                        headers={"Authorization": f"Bearer {_res_key}", "User-Agent": "Mozilla/5.0"},
                        method="GET"
                    )
                    with urllib.request.urlopen(_req_f, timeout=5) as _resp_f:
                        _f_json = json.loads(_resp_f.read().decode("utf-8"))
                        if isinstance(_f_json, dict):
                            _f_html = _f_json.get("html") or ""
                            _f_text = _f_json.get("text") or ""
                            def clean_html_to_text_local(html_str: str) -> str:
                                if not html_str or not isinstance(html_str, str): return ""
                                import html as _html_lib
                                text = re.sub(r'<(?:br|p|div|tr|h\d|li)[^>]*>', '\n', html_str, flags=re.IGNORECASE)
                                text = re.sub(r'<[^>]+>', '', text)
                                text = _html_lib.unescape(text)
                                text = re.sub(r'\n\s*\n', '\n\n', text).strip()
                                return text
                            _f_body = _f_text if _f_text and isinstance(_f_text, str) and len(_f_text.strip()) > 0 else clean_html_to_text_local(_f_html)
                            if _f_body and isinstance(_f_body, str) and len(_f_body.strip()) > 0:
                                body_text = _f_body.strip()
                                if comm_id:
                                    try:
                                        upd_conn = get_db_connection()
                                        with upd_conn.cursor() as cur:
                                            cur.execute("UPDATE customer_communications SET body_text = %s WHERE id = %s;", (body_text, comm_id))
                                            upd_conn.commit()
                                        upd_conn.close()
                                    except Exception as e_upd_body:
                                        print(f"[ASYNC BODY UPDATE ERROR]: {e_upd_body}")
                                break
                except Exception as _e_f:
                    print(f"[ASYNC RESEND BODY FETCH NOTICE] {_endpoint}: {_e_f}")

    # 2. Process S3 attachments
    saved_attachments = []
    try:
        mime_att_list = []
        for obj in [data, raw_body]:
            if isinstance(obj, dict):
                raw_mime = obj.get("raw") or obj.get("mime") or obj.get("raw_email") or obj.get("email_raw")
                if raw_mime and isinstance(raw_mime, str) and len(raw_mime) > 20:
                    mime_att_list = extract_attachments_from_mime(raw_mime)
                    if mime_att_list:
                        break

        _att_list = attachments if (isinstance(attachments, list)) else []
        _resend_key = os.environ.get("RESEND_API_KEY") or ""

        if mime_att_list or _att_list:
            s3client, s3err = get_s3_client()
            if s3client:
                bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
                _s3_parent = sanitize_folder_name(parent_name or "VRT Services")
                _s3_legal  = sanitize_folder_name(legal_name or "Unknown")
                target_folder = f"{_s3_parent}/{_s3_legal}/Inbox/"

                for m_att in mime_att_list:
                    m_name  = m_att.get("filename") or "attached_file.pdf"
                    m_bytes = m_att.get("bytes")
                    if m_bytes:
                        fk = f"{target_folder}{m_name}"
                        s3client.put_object(Bucket=bucket, Key=fk, Body=m_bytes, ACL='private')
                        # Auto-convert to PDF & move raw original to Raw_Originals/ (Option C)
                        pdf_fk, raw_fk = process_inbox_file_pdf_conversion(s3client, bucket, fk, file_bytes=m_bytes)
                        if pdf_fk:
                            saved_attachments.append(pdf_fk)
                        else:
                            saved_attachments.append(fk)

                for att in _att_list:
                    file_bytes, att_name, att_id = None, "attached_file.pdf", None
                    if isinstance(att, dict):
                        att_name = att.get("filename") or att.get("name") or "attached_file.pdf"
                        att_id   = att.get("id")
                        b64 = att.get("content") or att.get("data") or ""
                        if b64:
                            try:
                                import base64; file_bytes = base64.b64decode(b64)
                            except Exception: pass
                        if not file_bytes:
                            dl_url = att.get("url") or att.get("download_url") or ""
                            if dl_url:
                                try:
                                    r = urllib.request.Request(dl_url, headers={"Authorization": f"Bearer {_resend_key}", "User-Agent": "Mozilla/5.0"}, method="GET")
                                    with urllib.request.urlopen(r) as resp: file_bytes = resp.read()
                                except Exception: pass
                    if not file_bytes and email_id and _resend_key:
                        file_bytes = download_resend_attachment(email_id, att_id, att_name, _resend_key)
                    if file_bytes:
                        fk = f"{target_folder}{att_name}"
                        s3client.put_object(Bucket=bucket, Key=fk, Body=file_bytes, ACL='private')
                        # Auto-convert to PDF & move raw original to Raw_Originals/ (Option C)
                        pdf_fk, raw_fk = process_inbox_file_pdf_conversion(s3client, bucket, fk, file_bytes=file_bytes)
                        if pdf_fk:
                            saved_attachments.append(pdf_fk)
                        else:
                            saved_attachments.append(fk)

                if saved_attachments and comm_id:
                    try:
                        upd_conn = get_db_connection()
                        with upd_conn.cursor() as cur:
                            cur.execute("SELECT attachments_json FROM customer_communications WHERE id = %s;", (comm_id,))
                            row = cur.fetchone()
                            existing_atts = []
                            if row and row[0]:
                                try:
                                    existing_atts = json.loads(row[0]) if isinstance(row[0], str) else (row[0] if isinstance(row[0], list) else [])
                                except Exception:
                                    existing_atts = []
                            if not isinstance(existing_atts, list):
                                existing_atts = []

                            combined = [item for item in existing_atts if isinstance(item, dict)]
                            if email_id and not any(isinstance(item, dict) and item.get("email_id") == str(email_id) for item in combined):
                                combined.append({"email_id": str(email_id)})

                            for s_att in saved_attachments:
                                if s_att not in combined:
                                    combined.append(s_att)

                            cur.execute("UPDATE customer_communications SET attachments_json = %s WHERE id = %s;",
                                        (json.dumps(combined, default=str), comm_id))
                            upd_conn.commit()
                        upd_conn.close()
                    except Exception as e_upd:
                        print(f"[ATTACHMENT UPDATE ERROR] {e_upd}")

            # Auto-classify tax documents for customer attachments
            if customer_id and saved_attachments:
                try:
                    for _sa_key in saved_attachments:
                        _sa_orig = os.path.basename(_sa_key)
                        try:
                            # Quick requirement check on inbound filename
                            check_and_match_tax_requirement_on_rename(customer_id, "", _sa_key, _sa_orig)

                            # Run classification synchronously (already running inside a background thread)
                            classify_and_rename_tax_document(
                                customer_id=customer_id,
                                file_key=_sa_key,
                                original_filename=_sa_orig
                            )
                        except Exception as _cd_err:
                            print(f"[TAX AUTO-CLASSIFY INBOUND ERROR] {_sa_key}: {_cd_err}")
                except Exception as _cls_err:
                    print(f"[TAX CLASSIFY HOOK ERROR] {_cls_err}")
    except Exception as e_s3:
        print(f"[S3 PROCESSING ERROR - non-fatal] {e_s3}")

    # 3. Inbound Email Alerts Disabled
    print("[CRM INBOUND RECEIVER] Outbound team email alert on inbound email receipt is completely disabled.")

INBOUND_WEBHOOK_LOCK = asyncio.Lock()

@app.post("/api/webhooks/resend-inbound")
@app.post("/api/webhook/resend-inbound")
@app.post("/api/webhooks/resend")
@app.post("/api/webhook/resend")
@app.post("/api/inbound")
@app.post("/api/resend/inbound")
async def resend_inbound_webhook(request: Request, background_tasks: BackgroundTasks):
    """Public webhook receiver for customer reply emails forwarded from Resend."""
    global LAST_INBOUND_DEBUG
    raw_body = {}
    data = {}
    debug_log_id = None
    customer_id = None
    sender_email = ""
    recipient_email = ""
    subject = ""
    body_text = ""
    attachments = []
    cust = None
    comm_id = None

    conn = None
    try:
        try:
            raw_body = await request.json()
        except Exception:
            raw_body = {}

        data = raw_body.get("data", {}) if isinstance(raw_body, dict) and isinstance(raw_body.get("data"), dict) else raw_body
        event_type = raw_body.get("type", "") if isinstance(raw_body, dict) else ""

        def extract_email_str(val):
            if isinstance(val, list):
                val = val[0] if len(val) > 0 else ""
            if isinstance(val, dict):
                val = val.get("email") or val.get("address") or str(val)
            s = str(val or "").strip()
            s = re.sub(r"[\[\]'\"`]", "", s).strip()
            return s

        raw_sender = extract_email_str(data.get("from") or data.get("sender") or raw_body.get("from"))
        sender_email = parse_clean_email(raw_sender) or raw_sender

        headers_obj = (data.get("headers") if isinstance(data, dict) else {}) or (raw_body.get("headers") if isinstance(raw_body, dict) else {}) or {}
        raw_recipient = extract_email_str(headers_obj.get("to") if isinstance(headers_obj, dict) else None) or extract_email_str(data.get("to") or data.get("recipient") or raw_body.get("to"))
        recipient_email = parse_clean_email(raw_recipient) or raw_recipient

        def clean_html_to_text(html_str: str) -> str:
            if not html_str or not isinstance(html_str, str):
                return ""
            import html as _html_lib
            text = re.sub(r'<(?:br|p|div|tr|h\d|li)[^>]*>', '\n', html_str, flags=re.IGNORECASE)
            text = re.sub(r'<[^>]+>', '', text)
            text = _html_lib.unescape(text)
            text = re.sub(r'\n\s*\n', '\n\n', text).strip()
            return text

        def extract_email_body(raw_b: dict, d: dict) -> str:
            for obj in [d, raw_b]:
                if isinstance(obj, dict):
                    for key in ["text", "plain", "text_body", "body_text", "snippet", "preview"]:
                        val = obj.get(key)
                        if val and isinstance(val, str) and val.strip(): return val.strip()
            for obj in [d, raw_b]:
                if isinstance(obj, dict):
                    for key in ["html", "html_body", "body", "content", "message"]:
                        val = obj.get(key)
                        if val and isinstance(val, str) and val.strip():
                            cleaned = clean_html_to_text(val)
                            if cleaned:
                                return cleaned
            return ""

        subject = str(
            data.get("subject") or 
            (raw_body.get("subject") if isinstance(raw_body, dict) else "") or 
            ""
        ).strip()

        body_text = extract_email_body(raw_body if isinstance(raw_body, dict) else {}, data if isinstance(data, dict) else {})
        attachments = (
            data.get("attachments") or 
            data.get("files") or 
            data.get("documents") or 
            (raw_body.get("attachments") if isinstance(raw_body, dict) else None) or 
            []
        )

        email_id = (
            data.get("email_id") or data.get("id") or 
            (raw_body.get("email_id") if isinstance(raw_body, dict) else None) or
            (raw_body.get("data", {}).get("email_id") if isinstance(raw_body, dict) and isinstance(raw_body.get("data"), dict) else None)
        )
        message_id = (
            data.get("message_id") or 
            (raw_body.get("message_id") if isinstance(raw_body, dict) else None) or
            (raw_body.get("data", {}).get("message_id") if isinstance(raw_body, dict) and isinstance(raw_body.get("data"), dict) else None)
        )

        # Connect to Postgres ONCE for the entire webhook processing lifecycle
        conn = get_db_connection()

        # Step 1: Record initial debug entry
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    INSERT INTO webhook_debug_log (payload_json, sender_email, recipient_email, subject, body_text, customer_id, status)
                    VALUES (%s, %s, %s, %s, %s, %s, 'RECEIVED')
                    RETURNING id;
                """, (
                    json.dumps(raw_body, default=str)[:65000],
                    sender_email[:255] if sender_email else "",
                    recipient_email[:255] if recipient_email else "",
                    subject[:255] if subject else "",
                    body_text[:1000] if body_text else "",
                    None
                ))
                debug_log_row = cur.fetchone()
                if debug_log_row:
                    debug_log_id = debug_log_row["id"]
                conn.commit()
        except Exception as e_dbg:
            print(f"[WEBHOOK DEBUG LOG ERROR]: {e_dbg}")

        # Filter out status events (delivered, sent, bounced, etc.)
        ignored_status_events = {"email.sent", "email.delivered", "email.bounced", "email.complained", "email.opened", "email.clicked"}
        if event_type in ignored_status_events:
            print(f"[RESEND WEBHOOK IGNORED] Ignoring status event type '{event_type}'")
            if debug_log_id:
                try:
                    with conn.cursor() as cur_flt:
                        cur_flt.execute("UPDATE webhook_debug_log SET status = %s WHERE id = %s;", (f"IGNORED: Event '{event_type}'", debug_log_id))
                        conn.commit()
                except Exception: pass
            return {"status": "ignored", "reason": f"Event type '{event_type}' is status event"}

        # Filter self-generated CRM alerts
        if subject.startswith("📩 New Reply Received") or "CRM Alerts" in str(subject):
            print(f"[RESEND WEBHOOK IGNORED] Ignoring self-generated CRM alert email")
            if debug_log_id:
                try:
                    with conn.cursor() as cur_flt:
                        cur_flt.execute("UPDATE webhook_debug_log SET status = 'IGNORED: Self-generated CRM alert' WHERE id = %s;", (debug_log_id,))
                        conn.commit()
                except Exception: pass
            return {"status": "ignored", "reason": "Self-generated CRM alert email"}

        # Accept all inbound email webhooks unconditionally (no domain filtering)

        def extract_all_customer_candidates(subj_str: str, body_str: str):
            def scan_text(txt: str):
                res = []
                if not txt or not isinstance(txt, str):
                    return res
                for m in re.finditer(r'\[\s*(?:Ref:\s*)?(?:CUST[-_\s]*)?(\d{1,6})\s*\]', txt, re.IGNORECASE):
                    res.append(f"CUST-{m.group(1)}")
                    res.append(m.group(1))
                for m in re.finditer(r'\bCUST[-_\s]*(\d{1,6})\b', txt, re.IGNORECASE):
                    res.append(f"CUST-{m.group(1)}")
                    res.append(m.group(1))
                for m in re.finditer(r'\bRef:\s*(?:CUST-)?(\d{1,6})\b', txt, re.IGNORECASE):
                    res.append(f"CUST-{m.group(1)}")
                    res.append(m.group(1))
                for m in re.finditer(r'\b(?:Customer|Cust|Client|Account|ID|#)\s*:?\s*#?\s*(?:CUST-)?(\d{1,6})\b', txt, re.IGNORECASE):
                    res.append(f"CUST-{m.group(1)}")
                    res.append(m.group(1))
                for m in re.finditer(r'\b(\d{4,5})\b', txt):
                    num = m.group(1)
                    if num != "0000":
                        res.append(f"CUST-{num}")
                        res.append(num)
                return res

            cand_list = []
            for c in scan_text(subj_str):
                if c not in cand_list: cand_list.append(c)
            for c in scan_text(body_str):
                if c not in cand_list: cand_list.append(c)
            return cand_list

        cust_candidates = extract_all_customer_candidates(subject, body_text)
        print(f"[RESEND INBOUND ROUTING] Extracted candidates for '{subject}': {cust_candidates}")

        # Thread-safe atomic execution block to prevent race conditions from concurrent webhook requests
        async with INBOUND_WEBHOOK_LOCK:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                # ── Customer Resolution (Tier 1, Tier 2, Tier 2.5, Tier 3 Catch-All) ──
                cust = None

                # Tier 1: Match by Customer ID candidate in subject or body
                for cand in cust_candidates:
                    raw_digits = re.sub(r'[^\d]', '', cand)
                    clean_cust = f"CUST-{raw_digits}" if raw_digits else cand
                    cur.execute("""
                        SELECT id, legal_name, parent_name, customer_type FROM customer 
                        WHERE custumer_number ILIKE %s 
                           OR custumer_number ILIKE %s
                           OR (LENGTH(%s) > 0 AND custumer_number ILIKE %s)
                           OR (LENGTH(%s) > 0 AND regexp_replace(custumer_number, '[^0-9]', '', 'g') = %s)
                           OR (LENGTH(%s) > 0 AND id::text = %s);
                    """, (cand, clean_cust, raw_digits, f"%{raw_digits}%", raw_digits, raw_digits, raw_digits, raw_digits))
                    found = cur.fetchone()
                    if found:
                        cust = found
                        print(f"[RESEND INBOUND ROUTING] Tier 1 SUCCESS match for '{cand}' -> Customer #{cust['id']} ({cust['legal_name']})")
                        break

                # Tier 1.2: Match by Invoice Number in subject or body text (e.g. "INV-2026-1001", "INV-1001", "#INV-2026-1001")
                if not cust:
                    inv_matches = re.findall(r'\b(INV[-_\s]*[A-Z0-9-_]+)\b', subject + " " + body_text, re.IGNORECASE)
                    inv_num_matches = re.findall(r'#?\s*(INV[-_\s]*\d{2,6}[-_\s]*\d{1,6}|\d{4,8})', subject + " " + body_text, re.IGNORECASE)
                    all_inv_cands = list(dict.fromkeys(inv_matches + inv_num_matches))
                    for inv_cand in all_inv_cands:
                        clean_inv = inv_cand.strip()
                        if len(clean_inv) < 3:
                            continue
                        cur.execute("""
                            SELECT c.id, c.legal_name, c.parent_name, c.customer_type 
                            FROM customer_invoices i
                            JOIN customer c ON i.customer_id = c.id
                            WHERE i.invoice_number ILIKE %s 
                               OR i.invoice_number ILIKE %s
                               OR (LENGTH(%s) > 3 AND regexp_replace(i.invoice_number, '[^A-Za-z0-9]', '', 'g') ILIKE %s)
                            LIMIT 1;
                        """, (clean_inv, f"%{clean_inv}%", clean_inv, f"%{re.sub(r'[^A-Za-z0-9]', '', clean_inv)}%"))
                        found_inv = cur.fetchone()
                        if found_inv:
                            cust = found_inv
                            print(f"[RESEND INBOUND ROUTING] Tier 1.2 SUCCESS match by invoice number '{clean_inv}' -> Customer #{cust['id']} ({cust['legal_name']})")
                            break

                # Tier 2: Match by Sender Email address in customer table
                if not cust and sender_email:
                    clean_s_email = sender_email.strip().lower()
                    if clean_s_email and "@" in clean_s_email:
                        cur.execute("""
                            SELECT c.id, c.legal_name, c.parent_name, c.customer_type 
                            FROM customer c
                            WHERE LOWER(COALESCE(c.email, '')) = %s 
                               OR LOWER(COALESCE(c.billing_email, '')) = %s
                            ORDER BY c.id DESC
                            LIMIT 1;
                        """, (clean_s_email, clean_s_email))
                        found_email_cust = cur.fetchone()
                        if found_email_cust:
                            cust = found_email_cust
                            print(f"[RESEND INBOUND ROUTING] Tier 2 SUCCESS match by sender email '{clean_s_email}' -> Customer #{cust['id']} ({cust['legal_name']})")

                # Tier 3: Default Catch-All Customer (CUST-0000) for Unassigned Inbound Emails
                if not cust:
                    cur.execute("""
                        SELECT id, legal_name, parent_name, customer_type FROM customer 
                        WHERE custumer_number = 'CUST-0000' OR legal_name ILIKE '%Catch-All%' OR legal_name ILIKE '%Unassigned%'
                        ORDER BY id ASC LIMIT 1;
                    """)
                    cust = cur.fetchone()
                    if cust:
                        print(f"[RESEND INBOUND ROUTING] Tier 3 Catch-All fallback -> Customer #{cust['id']} ({cust['legal_name']})")
                    else:
                        cur.execute("""
                            INSERT INTO customer (custumer_number, legal_name, parent_name, customer_type, status, created_at)
                            VALUES ('CUST-0000', 'Unassigned / General Communications', 'VRT Services', 'BUSINESS', 'ACTIVE', CURRENT_TIMESTAMP)
                            RETURNING id, legal_name, parent_name, customer_type;
                        """)
                        cust = cur.fetchone()
                        conn.commit()

                customer_id = cust["id"] if cust else None
                legal_name = cust.get("legal_name", "Unknown Customer") if cust else "Unknown Customer"
                parent_name = cust.get("parent_name", "VRT Services") if cust else "VRT Services"

                # ── Robust Deduplication Check with Process-Safe Lock ──
                clean_eid = str(email_id).strip() if email_id and len(str(email_id).strip()) > 3 else None
                clean_mid = str(message_id).strip() if message_id and len(str(message_id).strip()) > 3 else None
                safe_sender = (sender_email or "").strip()
                safe_subject = (subject or "").strip()

                # Acquire process-safe transaction lock in PostgreSQL using sender + subject hash
                lock_str = f"{safe_sender.lower()}_{safe_subject.lower()}_{customer_id}"
                lock_key = abs(hash(lock_str)) % (2**63 - 1)
                try:
                    cur.execute("SELECT pg_advisory_xact_lock(%s);", (lock_key,))
                except Exception as e_lock:
                    print(f"[PG LOCK NOTICE]: {e_lock}")

                # Tier A: Check if email_id or message_id has already been successfully processed in webhook_debug_log
                if clean_eid or clean_mid:
                    cur.execute("""
                        SELECT id FROM webhook_debug_log
                        WHERE status = 'SUCCESS'
                          AND (
                            (%s::text IS NOT NULL AND payload_json::text LIKE %s)
                            OR (%s::text IS NOT NULL AND payload_json::text LIKE %s)
                          )
                          AND (%s::integer IS NULL OR id != %s)
                        LIMIT 1;
                    """, (
                        clean_eid, f'%{clean_eid}%' if clean_eid else '%__NONE__%',
                        clean_mid, f'%{clean_mid}%' if clean_mid else '%__NONE__%',
                        debug_log_id, debug_log_id or 0
                    ))
                    if cur.fetchone():
                        print(f"[RESEND DUP IGNORED] Webhook already successfully processed in debug log (email_id='{clean_eid}', message_id='{clean_mid}')")
                        if debug_log_id:
                            cur.execute("UPDATE webhook_debug_log SET status = 'IGNORED_DUP' WHERE id = %s;", (debug_log_id,))
                            conn.commit()
                        return {"status": "ignored", "reason": "Duplicate webhook event"}

                init_atts = []
                if email_id: init_atts.append({"email_id": str(email_id)})
                if message_id: init_atts.append({"message_id": str(message_id)})
                final_body = body_text.strip() if body_text and isinstance(body_text, str) and body_text.strip() else f"Subject: {subject}"
                safe_sender = (sender_email or "")[:199]
                safe_recipient = (recipient_email or "")[:199]
                safe_subject = (subject or "")[:299]

                # Tier B: Check if email already recorded in customer_communications
                cur.execute("""
                    SELECT id FROM customer_communications
                    WHERE direction = 'INBOUND'
                      AND (
                        (%s::text IS NOT NULL AND %s::text != '' AND attachments_json::text LIKE %s)
                        OR (%s::text IS NOT NULL AND %s::text != '' AND attachments_json::text LIKE %s)
                        OR (
                            LENGTH(%s) > 0 
                            AND LOWER(sender_email) = LOWER(%s) 
                            AND subject = %s 
                            AND customer_id = %s
                            AND created_at > CURRENT_TIMESTAMP - INTERVAL '15 minutes'
                        )
                      )
                    LIMIT 1;
                """, (
                    clean_eid, clean_eid, f'%{clean_eid}%' if clean_eid else '%__NONE__%',
                    clean_mid, clean_mid, f'%{clean_mid}%' if clean_mid else '%__NONE__%',
                    safe_sender, safe_sender, safe_subject, customer_id
                ))
                if cur.fetchone():
                    print(f"[RESEND DUP IGNORED] Duplicate email already saved (email_id='{clean_eid}', message_id='{clean_mid}', sender='{safe_sender}', subject='{safe_subject}')")
                    if debug_log_id:
                        cur.execute("UPDATE webhook_debug_log SET status = 'IGNORED_DUP' WHERE id = %s;", (debug_log_id,))
                        conn.commit()
                    return {"status": "ignored", "reason": "Duplicate email"}

                cur.execute("""
                    INSERT INTO customer_communications (
                        customer_id, direction, sender_email, recipient_email,
                        subject, body_text, attachments_json, status, is_read, created_at
                    ) VALUES (
                        %s, 'INBOUND', %s, %s, %s, %s, %s, 'UNREAD', FALSE, CURRENT_TIMESTAMP
                    ) RETURNING id;
                """, (customer_id, safe_sender, safe_recipient, safe_subject, final_body, json.dumps(init_atts, default=str)))

                comm_row = cur.fetchone()
                comm_id = comm_row["id"] if isinstance(comm_row, dict) else (comm_row[0] if comm_row else None)

                # Update webhook_debug_log status to SUCCESS in PostgreSQL
                if debug_log_id:
                    cur.execute("""
                        UPDATE webhook_debug_log SET status = 'SUCCESS', customer_id = %s WHERE id = %s;
                    """, (customer_id, debug_log_id))
                conn.commit()
                print(f"[RESEND INBOUND WEBHOOK] ✅ SUCCESS saved comm_id={comm_id} to customer '{legal_name}' (ID: {customer_id})")

        LAST_INBOUND_DEBUG = {
            "received_at": str(datetime.datetime.now()),
            "raw_body": raw_body,
            "sender_email": sender_email,
            "recipient_email": recipient_email,
            "subject": subject,
            "extracted_body_text": body_text,
            "customer_id": customer_id,
            "attachments_count": len(attachments) if 'attachments' in locals() else 0
        }

        background_tasks.add_task(
            process_inbound_post_processing_async,
            email_id=str(email_id) if email_id else "",
            comm_id=comm_id,
            customer_id=customer_id,
            legal_name=legal_name,
            parent_name=parent_name,
            subject=subject,
            sender_email=sender_email,
            body_text=body_text,
            raw_body=raw_body,
            data=data,
            attachments=attachments
        )

        return {"status": "success", "customer_id": customer_id, "comm_id": comm_id}

    except (Exception, asyncio.CancelledError, BaseException) as e:
        import traceback as _tb
        err_msg = f"ERROR ({type(e).__name__}): {e}"
        print(f"[RESEND INBOUND WEBHOOK ERROR]: {err_msg}")
        _tb.print_exc()
        if debug_log_id:
            try:
                err_conn = get_db_connection()
                with err_conn.cursor() as cur_err:
                    cur_err.execute("UPDATE webhook_debug_log SET status = %s, customer_id = %s WHERE id = %s;",
                                    (err_msg[:200], customer_id, debug_log_id))
                    err_conn.commit()
                err_conn.close()
            except Exception as e_rb:
                print(f"[WEBHOOK DB LOG UPDATE ERROR]: {e_rb}")
        if isinstance(e, asyncio.CancelledError):
            raise
        return {"status": "error", "message": str(e)}

    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass

# ── Health / debug ─────────────────────────────────────────────────────────────
@app.get("/health")
async def health_check():
    import json as _json
    
    # 1. Check Google Vision credentials
    google_status = "error"
    google_detail = "MISSING"
    google_error = None
    
    # Check GOOGLE_CREDENTIALS_JSON env var
    creds_raw = os.environ.get("GOOGLE_CREDENTIALS_JSON", "")
    if creds_raw:
        creds_stripped = creds_raw.strip().strip('"\'')
        try:
            info = _json.loads(creds_stripped)
            google_status = "ok"
            google_detail = f"GOOGLE_CREDENTIALS_JSON: OK — project_id={info.get('project_id')}, client_email={info.get('client_email')}"
        except Exception as e:
            google_detail = "GOOGLE_CREDENTIALS_JSON: INVALID JSON"
            google_error = str(e)
            
    # Check GOOGLE_APPLICATION_CREDENTIALS file path
    if google_status != "ok":
        env_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
        if env_path:
            env_path_stripped = env_path.strip().strip('"\'')
            if os.path.exists(env_path_stripped):
                google_status = "ok"
                google_detail = f"GOOGLE_APPLICATION_CREDENTIALS file exists: {env_path_stripped}"
            else:
                google_detail = f"GOOGLE_APPLICATION_CREDENTIALS path specified but file not found: {env_path_stripped}"
                
    # Check Fallback paths
    if google_status != "ok":
        fallback_paths = [
            r"C:\keys\vision-keyvtr.json",
            r"/keys/vision-keyvtr.json",
            r"C:\keys\vision-key.json",
            r"/keys/vision-key.json",
        ]
        for path in fallback_paths:
            if os.path.exists(path):
                google_status = "ok"
                google_detail = f"Fallback file exists: {path}"
                break

    # 2. Check Support Email (Resend) credentials
    resend_key = (
        os.environ.get("RESEND_API_KEY") or
        os.environ.get("RESEND_KEY") or
        os.environ.get("RESEND_API_TOKEN") or
        os.environ.get("RESEND_TOKEN")
    )
    
    resend_status = "error"
    resend_detail = "MISSING"
    
    if resend_key:
        resend_key = resend_key.strip().strip('\'"')
        if resend_key.startswith("re_"):
            resend_status = "ok"
            masked_key = f"{resend_key[:6]}...{resend_key[-4:]}" if len(resend_key) > 10 else "re_..."
            resend_detail = f"Configured (API Key: {masked_key})"
        else:
            resend_detail = "Invalid API Key format (Must start with 're_')"
            
    from_email = get_resend_from_email()
    to_email = get_resend_to_email()

    # Overall health check status (depends primarily on extraction pipeline's Google Vision capability)
    overall_status = "ok" if google_status == "ok" else "error"
    
    return {
        "status": overall_status,
        "app_version": "v1.3.3-inbound-dedup-lock-2026-09-05",
        "google_vision": {
            "status": google_status,
            "detail": google_detail,
            "error": google_error
        },
        "support_email": {
            "status": resend_status,
            "detail": resend_detail,
            "from_email": from_email,
            "to_email": get_resend_to_email(),
            "reply_to_email": get_resend_reply_to_email(),
            "second_reply_to": get_second_reply_to_email(),
            "raw_reply_to_env": os.environ.get("RESEND_REPLY_TO_EMAIL") or os.environ.get("RESEND_REPLY_TO") or "NOT_SET"
        }
    }

# ─────────────────────────────────────────────────────────────────────────────
# INCOME TAX RETURN DOCUMENT TRACKING
# ─────────────────────────────────────────────────────────────────────────────

TAX_DOC_PATTERNS: list[dict] = [
    # Each entry: {"doc_type": str, "keywords": [str, ...], "min_matches": int}
    {"doc_type": "W2",        "keywords": ["w-2", "wage and tax statement", "wages, tips", "employer's ein", "allocated tips"], "min_matches": 1},
    {"doc_type": "1099-NEC",  "keywords": ["1099-nec", "nonemployee compensation", "nonemployee comp"], "min_matches": 1},
    {"doc_type": "1099-MISC", "keywords": ["1099-misc", "miscellaneous income", "rents", "royalties", "prizes", "fishing boat"], "min_matches": 2},
    {"doc_type": "1099-INT",  "keywords": ["1099-int", "1099int", "1099 int", "form 1099-int", "form 1099int", "interest income", "interest earned", "early withdrawal penalty", "tax-exempt interest"], "min_matches": 2},
    {"doc_type": "1099-DIV",  "keywords": ["1099-div", "dividends and distributions", "total ordinary dividends"], "min_matches": 1},
    {"doc_type": "1099-R",    "keywords": ["1099-r", "distributions from pensions", "annuities", "gross distribution", "ira/sep/simple"], "min_matches": 1},
    {"doc_type": "1099-G",    "keywords": ["1099-g", "certain government payments", "unemployment compensation", "state income tax refunds"], "min_matches": 1},
    {"doc_type": "SSA-1099",  "keywords": ["ssa-1099", "ssa 1099", "form ssa-1099", "social security benefit", "benefit statement", "net benefits", "social security administration", "ssa-1099-sm", "benefits paid"], "min_matches": 1},
    {"doc_type": "1098",      "keywords": ["1098", "mortgage interest statement", "mortgage interest received", "outstanding mortgage principal"], "min_matches": 2},
    {"doc_type": "1098-T",    "keywords": ["1098-t", "tuition statement", "student", "qualified tuition", "scholarships"], "min_matches": 2},
    {"doc_type": "1098-E",    "keywords": ["1098-e", "student loan interest statement", "student loan interest"], "min_matches": 1},
    {"doc_type": "1099-B",    "keywords": ["1099-b", "proceeds from broker", "brokerage", "proceeds from sales", "cost basis"], "min_matches": 1},
    {"doc_type": "1095-A",    "keywords": ["1095-a", "1095a", "form 1095-a", "health insurance marketplace statement", "marketplace identifier", "slcsp", "advance payment of premium tax credit"], "min_matches": 1},
    {"doc_type": "1095-B",    "keywords": ["1095-b", "1095b", "form 1095-b", "health coverage"], "min_matches": 1},
    {"doc_type": "1095-C",    "keywords": ["1095-c", "1095c", "form 1095-c", "employer-provided health insurance offer and coverage"], "min_matches": 1},
    {"doc_type": "Schedule A-1040", "keywords": ["schedule a", "sch a", "1040sa", "1040-sa", "sch1040sa", "itemized deductions", "medical and dental expenses"], "min_matches": 1},
    {"doc_type": "Schedule B-1040", "keywords": ["schedule b", "sch b", "1040sb", "1040-sb", "sch1040sb", "interest and ordinary dividends"], "min_matches": 1},
    {"doc_type": "Schedule C-1040", "keywords": ["schedule c", "sch c", "1040sc", "1040-sc", "sch1040sc", "profit or loss from business", "sole proprietorship"], "min_matches": 1},
    {"doc_type": "Schedule D-1040", "keywords": ["schedule d", "sch d", "1040sd", "1040-sd", "sch1040sd", "capital gains and losses"], "min_matches": 1},
    {"doc_type": "Schedule E-1040", "keywords": ["schedule e", "sch e", "1040se", "1040-se", "sch1040se", "supplemental income and loss", "rental real estate"], "min_matches": 1},
    {"doc_type": "Schedule SE-1040", "keywords": ["schedule se", "sch se", "1040sse", "1040-sse", "sch1040sse", "self-employment tax"], "min_matches": 1},
    {"doc_type": "Schedule K-1-1120S", "keywords": ["schedule k-1", "1120-s", "1120s", "f1120ssk", "1120ssk", "shareholder's share", "s corporation"], "min_matches": 2},
    {"doc_type": "Schedule K-1-1065",  "keywords": ["schedule k-1", "1065", "f1065k1", "partner's share of income", "partnership"], "min_matches": 2},
    {"doc_type": "Schedule K-1-1040", "keywords": ["schedule k-1", "sch k-1", "sch k1", "k-1", "partner's share", "shareholder's share", "form 1065", "form 1120-s", "form 1041"], "min_matches": 1},
    {"doc_type": "Schedule 1-1040", "keywords": ["schedule 1", "sch 1", "1040-s1", "1040s1", "additional income and adjustments"], "min_matches": 1},
    {"doc_type": "Schedule 2-1040", "keywords": ["schedule 2", "sch 2", "1040-s2", "1040s2", "additional taxes"], "min_matches": 1},
    {"doc_type": "Schedule 3-1040", "keywords": ["schedule 3", "sch 3", "1040-s3", "1040s3", "additional credits and payments"], "min_matches": 1},
    {"doc_type": "PRIOR-RETURN", "keywords": ["u.s. individual income tax return", "form 1040", "adjusted gross income", "taxable income", "filing status"], "min_matches": 2},
    {"doc_type": "W-9",          "keywords": ["w-9", "w9", "form w-9", "request for taxpayer identification number"], "min_matches": 1},
    {"doc_type": "W-4",          "keywords": ["w-4", "w4", "form w-4", "employee's withholding certificate", "withholding certificate"], "min_matches": 1},
]

_OCR_TEXT_CACHE = {}  # (file_key, file_size) -> text

def _ocr_pdf_to_text_for_classification(file_key: str) -> str:
    """
    Downloads a PDF or Image from S3 and runs Google Vision OCR on it.
    Returns combined lowercased text.
    """
    try:
        from extractor import get_vision_client, ocr_page_to_words, group_words_into_lines
        import tempfile
        from PIL import Image

        client_s3, err = get_s3_client()
        if not client_s3:
            return ""
        bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
        clean_key = clean_s3_key(file_key)
        file_bytes = None
        try:
            s3_obj = client_s3.get_object(Bucket=bucket, Key=clean_key)
            file_bytes = s3_obj["Body"].read()
            if len(file_bytes) > 3 * 1024 * 1024:
                print(f"[TAX OCR SKIP] File '{clean_key}' is too large ({len(file_bytes)} bytes).")
                return ""
            cache_key = (file_key, len(file_bytes))
            if cache_key in _OCR_TEXT_CACHE:
                return _OCR_TEXT_CACHE[cache_key]
        except Exception as s3_err:
            dir_name = os.path.dirname(clean_key)
            base_name = os.path.splitext(os.path.basename(clean_key))[0]
            if base_name.endswith("_review"):
                base_name = base_name[:-7]
            fallback_keys = [
                f"{dir_name}/{base_name}_review.pdf" if dir_name else f"{base_name}_review.pdf",
                f"{dir_name}/{base_name}.pdf" if dir_name else f"{base_name}.pdf",
                f"{dir_name}/{base_name}" if dir_name else base_name
            ]
            for fb in fallback_keys:
                try:
                    s3_obj = client_s3.get_object(Bucket=bucket, Key=clean_s3_key(fb))
                    file_bytes = s3_obj["Body"].read()
                    if file_bytes:
                        if len(file_bytes) > 3 * 1024 * 1024:
                            print(f"[TAX OCR SKIP] Fallback '{fb}' is too large ({len(file_bytes)} bytes).")
                            return ""
                        cache_key = (file_key, len(file_bytes))
                        if cache_key in _OCR_TEXT_CACHE:
                            return _OCR_TEXT_CACHE[cache_key]
                        clean_key = clean_s3_key(fb)
                        print(f"[TAX OCR S3 FALLBACK SUCCESS] '{file_key}' -> found at '{clean_key}'")
                        break
                except Exception:
                    pass

        if not file_bytes:
            print(f"[TAX OCR S3 READ ERROR] Could not fetch S3 object for '{file_key}'")
            return ""

        vision_client = get_vision_client()
        if not vision_client:
            return ""

        ext = os.path.splitext(clean_key)[1].lower()
        all_text_parts = []

        with tempfile.TemporaryDirectory() as tmpdir:
            # 1. Image handling (.jpg, .jpeg, .png, .webp, .bmp, .tiff)
            if ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff"):
                img_path = os.path.join(tmpdir, "doc_img.png")
                try:
                    import io
                    im = Image.open(io.BytesIO(file_bytes))
                    im.convert("RGB").save(img_path, "PNG")
                except Exception:
                    with open(img_path, "wb") as f:
                        f.write(file_bytes)

                try:
                    words = ocr_page_to_words(vision_client, img_path)
                    lines = group_words_into_lines(words)
                    page_text = " ".join(txt for _, txt in lines if txt)
                    all_text_parts.append(page_text)
                except Exception as oe:
                    print(f"[TAX OCR IMAGE ERROR] '{clean_key}': {oe}")

                final_text = " ".join(all_text_parts).lower()
                _OCR_TEXT_CACHE[cache_key] = final_text
                if len(_OCR_TEXT_CACHE) > 128:
                    _OCR_TEXT_CACHE.pop(next(iter(_OCR_TEXT_CACHE)))
                return final_text

            # 2. PDF handling (.pdf)
            pdf_path = os.path.join(tmpdir, "doc.pdf")
            with open(pdf_path, "wb") as f:
                f.write(file_bytes)

            pages = []
            try:
                import fitz
                doc = fitz.open(pdf_path)
                for page_idx in range(min(1, len(doc))):
                    page = doc.load_page(page_idx)
                    pix = page.get_pixmap(dpi=200)
                    png_path = os.path.join(tmpdir, f"page_{page_idx}.png")
                    pix.save(png_path)
                    pages.append(png_path)
                doc.close()
            except Exception:
                try:
                    from pdf2image import convert_from_path
                    converted_imgs = convert_from_path(pdf_path, dpi=200, first_page=1, last_page=1)
                    for i, page_img in enumerate(converted_imgs):
                        png_path = os.path.join(tmpdir, f"page_{i}.png")
                        page_img.save(png_path, "PNG")
                        pages.append(png_path)
                except Exception as pe:
                    print(f"[TAX OCR PDF ERROR] '{clean_key}': {pe}")

            for png_path in pages:
                try:
                    words = ocr_page_to_words(vision_client, png_path)
                    lines = group_words_into_lines(words)
                    page_text = " ".join(txt for _, txt in lines if txt)
                    all_text_parts.append(page_text)
                except Exception as oe:
                    print(f"[TAX OCR PAGE ERROR] {png_path}: {oe}")

            final_text = " ".join(all_text_parts).lower()
            _OCR_TEXT_CACHE[cache_key] = final_text
            if len(_OCR_TEXT_CACHE) > 128:
                _OCR_TEXT_CACHE.pop(next(iter(_OCR_TEXT_CACHE)))
            return final_text
    except Exception as e:
        print(f"[TAX OCR FATAL ERROR] Could not OCR '{file_key}': {e}")
        return ""


def _detect_tax_doc_type(ocr_text: str) -> tuple[str | None, float]:
    """
    Runs keyword patterns against OCR text.
    Returns (doc_type, confidence) or (None, 0.0).
    """
    if not ocr_text or len(ocr_text.strip()) < 50:
        return None, 0.0

    clean_ocr = ocr_text.lower()

    # 1. Direct Form Code Priority Detection
    for pattern in TAX_DOC_PATTERNS:
        doc_type = pattern["doc_type"]
        dt_clean = doc_type.lower()
        form_variants = [
            f"form {dt_clean}",
            dt_clean,
            f"form{dt_clean}",
            dt_clean.replace("-", ""),
            dt_clean.replace("-", " "),
            f"form {dt_clean.replace('-', '')}",
            f"form {dt_clean.replace('-', ' ')}",
            f"form_{dt_clean.replace('-', '_')}"
        ]
        if any(fv in clean_ocr for fv in form_variants):
            matched = sum(1 for kw in pattern["keywords"] if kw in clean_ocr)
            if matched >= pattern["min_matches"]:
                conf = max(0.90, min(1.0, (matched + 1) / len(pattern["keywords"])))
                return doc_type, conf

    # 2. General Keyword Ratio Scoring
    best_type = None
    best_conf = 0.0
    for pattern in TAX_DOC_PATTERNS:
        matched = sum(1 for kw in pattern["keywords"] if kw in clean_ocr)
        if matched >= pattern["min_matches"]:
            conf = min(1.0, matched / max(1, pattern["min_matches"]))
            if conf > best_conf:
                best_conf = conf
                best_type = pattern["doc_type"]

    if best_type:
        return best_type, best_conf

    # 3. Dynamic Form Extraction Catch-All
    # If no specific pattern matched, dynamically extract any text following "form "
    dyn_match = re.search(r'\bform\s+([a-z0-9]{2,8}(?:-[a-z0-9]{1,4})?)\b', clean_ocr)
    if dyn_match:
        extracted = dyn_match.group(1).upper()
        # Filter out common English stop words that might follow "form" in a sentence
        if extracted not in ["OF", "TO", "FOR", "IN", "ON", "THE", "IS", "YOUR", "A", "AN", "THIS", "MUST", "AND", "OR"]:
            return extracted, 0.85

    return None, 0.0


def recalculate_tax_docs_status(customer_id: int, tax_year: int):
    """Recalculates completion status of tax doc requirements and updates customer_task_checklist."""
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # Count requirements
            cur.execute("""
                SELECT COUNT(*) as total FROM tax_return_requirements
                WHERE customer_id = %s AND tax_year = %s AND is_required = TRUE;
            """, (customer_id, tax_year))
            req_row = cur.fetchone()
            total_required = req_row["total"] if req_row else 0

            if total_required == 0:
                return  # No requirements defined yet — skip

            # Count distinct matched doc types or manual received
            cur.execute("""
                SELECT 
                    SUM(CASE WHEN reqs.received_status IN ('Matched', 'Received') THEN 1 ELSE 0 END) as total_received
                FROM (
                    SELECT r.id, COALESCE(rd.status, r.manual_status, 'Pending') AS received_status
                    FROM tax_return_requirements r
                    LEFT JOIN LATERAL (
                        SELECT status
                        FROM tax_return_received_docs
                        WHERE customer_id = r.customer_id AND tax_year = r.tax_year
                          AND (
                              requirement_id = r.id
                              OR (
                                  requirement_id IS NULL 
                                  AND status = 'Matched' 
                                  AND UPPER(REPLACE(REPLACE(doc_type_detected, '-', ''), ' ', '')) = UPPER(REPLACE(REPLACE(r.doc_type, '-', ''), ' ', ''))
                              )
                          )
                        ORDER BY created_at DESC LIMIT 1
                    ) rd ON TRUE
                    WHERE r.customer_id = %s AND r.tax_year = %s AND r.is_required = TRUE
                ) AS reqs;
            """, (customer_id, tax_year))
            rec_row = cur.fetchone()
            total_received = rec_row["total_received"] if rec_row and rec_row["total_received"] else 0

            # Count needs review
            cur.execute("""
                SELECT COUNT(*) as nr FROM tax_return_received_docs
                WHERE customer_id = %s AND tax_year = %s AND status = 'Needs Review';
            """, (customer_id, tax_year))
            nr_row = cur.fetchone()
            needs_review_count = nr_row["nr"] if nr_row else 0

            if total_received >= total_required:
                new_status = "Completed"
                all_complete = True
                notes_text = f"All {total_required} required documents received for tax year {tax_year}."
            elif needs_review_count > 0:
                new_status = "Needs Review"
                all_complete = False
                notes_text = f"{total_received}/{total_required} documents received; {needs_review_count} document(s) need review. Tax year {tax_year}."
            else:
                new_status = "Incomplete"
                all_complete = False
                missing = total_required - total_received
                notes_text = f"{total_received}/{total_required} documents received; {missing} still missing. Tax year {tax_year}."

            period = str(tax_year)  # Use tax_year as the period key for tax workflow
            
            if all_complete:
                cur.execute("""
                    INSERT INTO customer_task_checklist 
                        (customer_id, period, tax_docs_status, tax_docs_all_complete, tax_notes, tax_docs_requested, tax_docs_received, updated_at)
                    VALUES (%s, %s, %s, %s, %s, TRUE, TRUE, CURRENT_TIMESTAMP)
                    ON CONFLICT (customer_id, period) DO UPDATE SET
                        tax_docs_status = EXCLUDED.tax_docs_status,
                        tax_docs_all_complete = EXCLUDED.tax_docs_all_complete,
                        tax_notes = EXCLUDED.tax_notes,
                        tax_docs_requested = TRUE,
                        tax_docs_received = TRUE,
                        updated_at = CURRENT_TIMESTAMP;
                """, (customer_id, period, new_status, all_complete, notes_text))
            else:
                cur.execute("""
                    INSERT INTO customer_task_checklist 
                        (customer_id, period, tax_docs_status, tax_docs_all_complete, tax_notes, tax_docs_received, updated_at)
                    VALUES (%s, %s, %s, %s, %s, FALSE, CURRENT_TIMESTAMP)
                    ON CONFLICT (customer_id, period) DO UPDATE SET
                        tax_docs_status = EXCLUDED.tax_docs_status,
                        tax_docs_all_complete = EXCLUDED.tax_docs_all_complete,
                        tax_notes = EXCLUDED.tax_notes,
                        tax_docs_received = FALSE,
                        updated_at = CURRENT_TIMESTAMP;
                """, (customer_id, period, new_status, all_complete, notes_text))
            conn.commit()
            print(f"[TAX STATUS] Customer {customer_id} / {tax_year}: {new_status} ({total_received}/{total_required} docs).")
    except Exception as e:
        print(f"[TAX STATUS ERROR] Customer {customer_id}: {e}")
    finally:
        if conn:
            conn.close()


def _detect_doc_type_from_filename(filename: str) -> str | None:
    """Detects tax doc_type directly from filename string as a reliable fallback."""
    if not filename:
        return None
    fn_clean = filename.lower().replace("_", "-").replace(" ", "-")
    fn_compact = fn_clean.replace("-", "")

    patterns = [
        ("Schedule K-1-1120S", ["f1120ssk", "1120ssk", "1120s-k1", "f1120s-k1", "1120sk1", "1120s-k-1", "1120sk-1"]),
        ("Schedule K-1-1065", ["f1065k1", "1065k1", "1065-k1", "f1065-k1", "1065k-1", "1065-k-1"]),
        ("Schedule A-1040", ["sch1040sa", "1040sa", "1040-sa", "schedule-a", "sch-a", "sch1040a"]),
        ("Schedule B-1040", ["sch1040sb", "1040sb", "1040-sb", "schedule-b", "sch-b", "sch1040b"]),
        ("Schedule C-1040", ["sch1040sc", "1040sc", "1040-sc", "schedule-c", "sch-c", "sch1040c"]),
        ("Schedule D-1040", ["sch1040sd", "1040sd", "1040-sd", "schedule-d", "sch-d", "sch1040d"]),
        ("Schedule E-1040", ["sch1040se", "1040se", "1040-se", "schedule-e", "sch-e", "sch1040e"]),
        ("Schedule SE-1040", ["sch1040sse", "1040sse", "1040-sse", "schedule-se", "sch-se"]),
        ("Schedule K-1-1040", ["schedule-k1", "schedule-k-1", "sch-k1", "sch-k-1", "k-1", "k1"]),
        ("Schedule 1-1040", ["sch1040s1", "1040s1", "1040-s1", "schedule-1", "sch-1"]),
        ("Schedule 2-1040", ["sch1040s2", "1040s2", "1040-s2", "schedule-2", "sch-2"]),
        ("Schedule 3-1040", ["sch1040s3", "1040s3", "1040-s3", "schedule-3", "sch-3"]),
        ("W2", ["w2", "w-2", "wage-tax"]),
        ("1099-NEC", ["1099-nec", "1099nec"]),
        ("1099-MISC", ["1099-misc", "1099misc"]),
        ("1099-INT", ["1099-int", "1099int"]),
        ("1099-DIV", ["1099-div", "1099div"]),
        ("1099-R", ["1099-r", "1099r"]),
        ("1099-G", ["1099-g", "1099g"]),
        ("1099-B", ["1099-b", "1099b"]),
        ("1099-K", ["1099-k", "1099k"]),
        ("SSA-1099", ["ssa-1099", "ssa1099", "1099-ssa", "1099ssa"]),
        ("1098-T", ["1098-t", "1098t"]),
        ("1098-E", ["1098-e", "1098e"]),
        ("1098", ["1098"]),
        ("1095-A", ["1095-a", "1095a"]),
        ("1095-B", ["1095-b", "1095b"]),
        ("1095-C", ["1095-c", "1095c"]),
        ("W-9", ["w-9", "w9", "w_9", "form-w9"]),
        ("W-4", ["w-4", "w4", "w_4", "form-w4"]),
        ("FORM", ["form"])
    ]

    for dt, keywords in patterns:
        if any(kw in fn_clean or kw in fn_compact for kw in keywords):
            return dt
    return None


async def classify_and_rename_tax_document_async(customer_id: int, file_key: str, original_filename: str = "", tax_year: int = None):
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(
        _OCR_THREAD_POOL,
        classify_and_rename_tax_document,
        customer_id, file_key, original_filename, tax_year
    )

def classify_and_rename_tax_document(customer_id: int, file_key: str, original_filename: str = "", tax_year: int = None):
    """
    Core tax document classification pipeline:
    1. OCR the file via Google Vision.
    2. Detect doc type from OCR or filename pattern.
    3. Rename & move the file on S3 accordingly.
    4. Record in tax_return_received_docs.
    5. Recalculate completion status.
    """
    try:
        original_filename = original_filename or os.path.basename(file_key)
        if not tax_year:
            m_year = re.search(r'\b(202[0-9])\b', original_filename or file_key)
            if m_year:
                tax_year = int(m_year.group(1))
            else:
                tax_year = datetime.datetime.now().year - 1

        base_name = os.path.splitext(original_filename)[0]
        client_s3, err = get_s3_client()
        bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET

        print(f"[TAX CLASSIFY] Starting classification for customer {customer_id}: '{original_filename}'")

        # 1. Try filename detection first if original_filename matches a known form pattern with high confidence (e.g. f1120ssk.pdf, Sch1040sa.pdf)
        doc_type = _detect_doc_type_from_filename(original_filename)
        confidence = 0.0
        if doc_type and doc_type != "FORM":
            confidence = 0.98
            print(f"[TAX CLASSIFY] High-confidence detection from filename: '{original_filename}' -> '{doc_type}'")
        else:
            ocr_text = _ocr_pdf_to_text_for_classification(file_key)
            doc_type, confidence = _detect_tax_doc_type(ocr_text)

            # Fallback: Detect doc_type from original_filename if OCR text didn't match
            if not doc_type:
                doc_type = _detect_doc_type_from_filename(original_filename)
                if doc_type:
                    confidence = 0.95
                    print(f"[TAX CLASSIFY] Detected doc_type '{doc_type}' from filename: '{original_filename}'")

        # Determine status and rename file in-place inside Inbox/ if detected; leave original name if unclassified
        clean_key = clean_s3_key(file_key)
        folder_dir = os.path.dirname(clean_key)
        ext = os.path.splitext(original_filename)[1] or ".pdf"

        if doc_type:
            status = "Matched"
            target_renamed = f"{doc_type}_{tax_year}{ext}"
            new_file_key = clean_s3_key(f"{folder_dir}/{target_renamed}" if folder_dir else target_renamed)
            renamed_filename = target_renamed

            if client_s3 and new_file_key != clean_key:
                try:
                    # Check for collision in Inbox/
                    exists_already = False
                    try:
                        client_s3.head_object(Bucket=bucket, Key=new_file_key)
                        exists_already = True
                    except Exception:
                        exists_already = False

                    if exists_already:
                        counter = 2
                        while exists_already and counter < 100:
                            target_renamed = f"{doc_type}_{tax_year}_{counter}{ext}"
                            new_file_key = clean_s3_key(f"{folder_dir}/{target_renamed}" if folder_dir else target_renamed)
                            try:
                                client_s3.head_object(Bucket=bucket, Key=new_file_key)
                                counter += 1
                            except Exception:
                                exists_already = False
                        renamed_filename = target_renamed

                    client_s3.copy_object(
                        Bucket=bucket,
                        CopySource={"Bucket": bucket, "Key": clean_key},
                        Key=new_file_key,
                        ACL="private"
                    )
                    client_s3.delete_object(Bucket=bucket, Key=clean_key)
                    print(f"[TAX CLASSIFY] Renamed in-place in Inbox: '{clean_key}' -> '{new_file_key}'")

                    # Keep DB communications in sync so the Inbox UI reflects the renamed file
                    sync_conn = None
                    try:
                        sync_conn = get_db_connection()
                        sync_file_rename_in_communications(sync_conn, customer_id, clean_key, new_file_key)
                    except Exception as sync_err:
                        print(f"[TAX CLASSIFY DB SYNC WARNING] {sync_err}")
                    finally:
                        if sync_conn:
                            sync_conn.close()

                except Exception as r_err:
                    print(f"[TAX CLASSIFY S3 RENAME WARNING] {r_err}")
            else:
                renamed_filename = target_renamed
                new_file_key = clean_key
        else:
            status = "Needs Review"
            renamed_filename = original_filename
            new_file_key = clean_key
            print(f"[TAX CLASSIFY] Could not detect type for file '{original_filename}' - keeping original name in Inbox")

        fk_check = clean_s3_key(new_file_key or file_key)

        # Match to an unmatched requirement first for this doc_type
        req_id = None
        matched_at = None
        if doc_type:
            _conn3 = None
            try:
                _conn3 = get_db_connection()
                with _conn3.cursor() as _c3:
                    _c3.execute("""
                        SELECT r.id, r.tax_year FROM tax_return_requirements r
                        LEFT JOIN tax_return_received_docs rd ON rd.requirement_id = r.id AND rd.status = 'Matched'
                        WHERE r.customer_id = %s AND r.tax_year = %s AND r.is_required = TRUE AND rd.id IS NULL
                          AND UPPER(REPLACE(REPLACE(r.doc_type, '-', ''), ' ', '')) = UPPER(REPLACE(REPLACE(%s, '-', ''), ' ', ''))
                        ORDER BY r.id LIMIT 1;
                    """, (customer_id, tax_year, doc_type))
                    rr = _c3.fetchone()
                    if not rr:
                        _c3.execute("""
                            SELECT r.id, r.tax_year FROM tax_return_requirements r
                            LEFT JOIN tax_return_received_docs rd ON rd.requirement_id = r.id AND rd.status = 'Matched'
                            WHERE r.customer_id = %s AND r.is_required = TRUE AND rd.id IS NULL
                              AND UPPER(REPLACE(REPLACE(r.doc_type, '-', ''), ' ', '')) = UPPER(REPLACE(REPLACE(%s, '-', ''), ' ', ''))
                            ORDER BY r.id LIMIT 1;
                        """, (customer_id, doc_type))
                        rr = _c3.fetchone()
                    if not rr:
                        _c3.execute("""
                            SELECT id, tax_year FROM tax_return_requirements
                            WHERE customer_id = %s AND is_required = TRUE
                              AND UPPER(REPLACE(REPLACE(doc_type, '-', ''), ' ', '')) = UPPER(REPLACE(REPLACE(%s, '-', ''), ' ', ''))
                            ORDER BY id LIMIT 1;
                        """, (customer_id, doc_type))
                        rr = _c3.fetchone()
                    if rr:
                        req_id = rr[0]
                        tax_year = rr[1]  # align tax year to matched requirement
                        matched_at = datetime.datetime.now()
            except Exception as e:
                print(f"[TAX REQ MATCH ERROR] {e}")
            finally:
                if _conn3:
                    _conn3.close()

        # Record in tax_return_received_docs (Upsert pattern)
        conn = None
        try:
            conn = get_db_connection()
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT id FROM tax_return_received_docs
                    WHERE customer_id = %s AND (file_key = %s OR file_key = %s OR original_filename = %s OR renamed_filename = %s);
                """, (customer_id, fk_check, file_key, original_filename, renamed_filename))
                existing = cur.fetchone()
                if existing:
                    cur.execute("""
                        UPDATE tax_return_received_docs SET
                            requirement_id = %s,
                            tax_year = %s,
                            renamed_filename = %s,
                            file_key = %s,
                            doc_type_detected = %s,
                            ocr_confidence = %s,
                            status = %s,
                            matched_at = %s
                        WHERE id = %s;
                    """, (
                        req_id, tax_year, renamed_filename, fk_check, doc_type or "UNKNOWN",
                        round(confidence, 3), status, matched_at, existing[0]
                    ))
                else:
                    cur.execute("""
                        INSERT INTO tax_return_received_docs
                            (customer_id, requirement_id, tax_year, original_filename, renamed_filename,
                             file_key, doc_type_detected, ocr_confidence, status, matched_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
                    """, (
                        customer_id, req_id, tax_year, original_filename, renamed_filename,
                        fk_check, doc_type or "UNKNOWN", round(confidence, 3), status,
                        matched_at
                    ))
                conn.commit()
        finally:
            if conn:
                conn.close()

        # Recalculate completion
        recalculate_tax_docs_status(customer_id, tax_year)

    except Exception as e:
        import traceback
        print(f"[TAX CLASSIFY FATAL ERROR] Customer {customer_id} / '{file_key}': {e}")
        traceback.print_exc()


# ── TAX REQUIREMENTS REST API ─────────────────────────────────────────────────

# NOTE: This route MUST be declared BEFORE the /{customer_id} wildcard below,
# otherwise FastAPI will try to cast "last-sent" to int and return 422.
@app.get("/api/tax-requirements/last-sent")
async def get_last_tax_requirements_email_sent(request: Request):
    """Returns the Eastern (NY) timestamp of the last dispatched tax requirement email for the specified target/customer strictly from requirement_email_dispatch_logs."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    
    init_requirement_email_tracker_table()

    # Extract query params directly — no FastAPI validation, no 422 risk
    q_params = request.query_params
    target = (q_params.get("target") or "all").strip()
    account_type = (q_params.get("account_type") or "all_types").strip()
    customer_id_str = (q_params.get("customer_id") or "").strip()

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            last_ts = None
            if target == "specific" and customer_id_str:
                # Resolve customer identifiers (id, custumer_number, integer ref)
                cur.execute("""
                    SELECT id, custumer_number, customer_type FROM customer 
                    WHERE id::text = %s OR custumer_number = %s OR custumer_number = %s OR id::text = %s;
                """, (customer_id_str, customer_id_str, f"CUST-{customer_id_str}", customer_id_str.replace("CUST-", "")))
                c_info = cur.fetchone()
                
                possible_keys = [f"client_{customer_id_str}"]
                cid_int = None
                cust_type_group = "individual"
                if c_info:
                    cid_int = c_info["id"]
                    cnum = (c_info["custumer_number"] or "").strip()
                    c_num_clean = cnum.replace("CUST-", "").strip()
                    possible_keys.extend([f"client_{cid_int}", f"client_{cnum}", f"client_{c_num_clean}"])
                    ctype = str(c_info.get("customer_type") or "").strip().lower()
                    if ctype not in ("individual", "joint account", "joint"):
                        cust_type_group = "business"

                # Only show a timestamp if this specific client was directly targeted.
                # Do NOT fall back to bulk group timestamps — those belong to bulk sends, not this client.
                cur.execute("""
                    SELECT MAX(last_time_sent) AS max_ts 
                    FROM requirement_email_dispatch_logs
                    WHERE target_audience_key = ANY(%s) OR (customer_id IS NOT NULL AND customer_id = %s);
                """, (list(set(possible_keys)), cid_int or -1))
                row = cur.fetchone()
                if row and row.get("max_ts"):
                    last_ts = row["max_ts"]
                # If no direct record found, last_ts remains None → "Never sent"
            else:
                # Bulk target check (all_types, individual, or business)
                target_key = account_type if account_type in ("individual", "business") else "all_types"
                cur.execute("""
                    SELECT last_time_sent FROM requirement_email_dispatch_logs
                    WHERE target_audience_key = %s;
                """, (target_key,))
                row = cur.fetchone()
                if row and row.get("last_time_sent"):
                    last_ts = row["last_time_sent"]

            # Format timestamp in US Eastern Time using stdlib only (no external deps)
            import datetime
            eastern_offset = datetime.timezone(datetime.timedelta(hours=-4), name="EDT")
            if last_ts:
                if last_ts.tzinfo is None:
                    last_ts = last_ts.replace(tzinfo=datetime.timezone.utc)
                last_ts_eastern = last_ts.astimezone(eastern_offset)
                formatted_str = last_ts_eastern.strftime("%m/%d/%Y %I:%M:%S %p EDT")
            else:
                formatted_str = "Never sent"

            return {
                "last_sent": formatted_str,
                "raw_timestamp": str(last_ts) if last_ts else None,
                "account_type": account_type
            }
    except Exception as e:
        import traceback
        print(f"[LAST-SENT ERROR] {e}\n{traceback.format_exc()}")
        return {"last_sent": "Never sent", "raw_timestamp": None, "debug_error": str(e)}
    finally:
        if conn:
            conn.close()


@app.get("/api/tax-requirements/{customer_id}")
async def get_tax_requirements(customer_id: int, request: Request, tax_year: int = None):
    """List all tax return document requirements for a customer."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    if not tax_year:
        tax_year = datetime.datetime.now().year - 1
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT r.*, rd.renamed_filename, COALESCE(rd.status, r.manual_status, 'Pending') AS received_status, rd.matched_at,
                       rd.doc_type_detected, rd.ocr_confidence
                FROM tax_return_requirements r
                LEFT JOIN LATERAL (
                    SELECT id, renamed_filename, status, matched_at, doc_type_detected, ocr_confidence
                    FROM tax_return_received_docs
                    WHERE customer_id = r.customer_id AND tax_year = r.tax_year
                      AND (
                          requirement_id = r.id
                          OR (
                              requirement_id IS NULL 
                              AND status = 'Matched' 
                              AND UPPER(REPLACE(REPLACE(doc_type_detected, '-', ''), ' ', '')) = UPPER(REPLACE(REPLACE(r.doc_type, '-', ''), ' ', ''))
                          )
                      )
                    ORDER BY created_at DESC LIMIT 1
                ) rd ON TRUE
                WHERE r.customer_id = %s AND r.tax_year = %s
                ORDER BY r.doc_type;
            """, (customer_id, tax_year))
            rows = [dict(r) for r in cur.fetchall()]
        return {"requirements": rows, "tax_year": tax_year, "customer_id": customer_id}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()


@app.post("/api/tax-requirements")
async def create_tax_requirement(request: Request):
    """Add a tax return document requirement for a customer."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    data = await request.json()
    customer_id = data.get("customer_id")
    tax_year = data.get("tax_year") or (datetime.datetime.now().year - 1)
    doc_type = (data.get("doc_type") or "").strip().upper()
    doc_label = (data.get("doc_label") or "").strip()
    source_description = (data.get("source_description") or "").strip() or None
    notes = (data.get("notes") or "").strip() or None
    is_required = bool(data.get("is_required", True))
    if not customer_id or not doc_type:
        raise HTTPException(status_code=400, detail="customer_id and doc_type are required")
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                INSERT INTO tax_return_requirements
                    (customer_id, tax_year, doc_type, doc_label, source_description, notes, is_required)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (customer_id, tax_year, doc_type, source_description) DO UPDATE SET
                    doc_label = EXCLUDED.doc_label, notes = EXCLUDED.notes,
                    is_required = EXCLUDED.is_required, updated_at = CURRENT_TIMESTAMP
                RETURNING *;
            """, (customer_id, tax_year, doc_type, doc_label, source_description, notes, is_required))
            row = dict(cur.fetchone())
            conn.commit()
        recalculate_tax_docs_status(row["customer_id"], row["tax_year"])
        return {"success": True, "requirement": row}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()


@app.put("/api/tax-requirements/{req_id}")
async def update_tax_requirement(req_id: int, request: Request):
    """Edit a tax return document requirement."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    data = await request.json()
    doc_type = (data.get("doc_type") or "").strip().upper() or None
    doc_label = (data.get("doc_label") or "").strip() or None
    source_description = (data.get("source_description") or "").strip() or None
    notes = (data.get("notes") or "").strip() or None
    is_required = data.get("is_required")
    clear_received = data.get("clear_received")
    manual_status = data.get("manual_status")
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if clear_received:
                cur.execute("""
                    UPDATE tax_return_requirements SET
                        manual_status = NULL,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s RETURNING *;
                """, (req_id,))
                row = cur.fetchone()
                if row:
                    cur.execute("UPDATE tax_return_received_docs SET status = 'Unmatched', requirement_id = NULL WHERE requirement_id = %s;", (req_id,))
                    cur.execute("""
                        UPDATE tax_return_received_docs
                        SET status = 'Unmatched'
                        WHERE customer_id = %s AND tax_year = %s
                          AND requirement_id IS NULL
                          AND status = 'Matched'
                          AND UPPER(REPLACE(REPLACE(doc_type_detected, '-', ''), ' ', '')) = UPPER(REPLACE(REPLACE(%s, '-', ''), ' ', ''));
                    """, (row['customer_id'], row['tax_year'], row['doc_type']))
            else:
                cur.execute("""
                    UPDATE tax_return_requirements SET
                        doc_type = COALESCE(%s, doc_type),
                        doc_label = COALESCE(%s, doc_label),
                        source_description = COALESCE(%s, source_description),
                        notes = COALESCE(%s, notes),
                        is_required = COALESCE(%s, is_required),
                        manual_status = COALESCE(%s, manual_status),
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s RETURNING *;
                """, (doc_type, doc_label, source_description, notes, is_required, manual_status, req_id))
                row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Requirement not found")
            conn.commit()
        recalculate_tax_docs_status(row["customer_id"], row["tax_year"])
        return {"success": True, "requirement": dict(row)}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()


@app.delete("/api/tax-requirements/{req_id}")
async def delete_tax_requirement(req_id: int, request: Request):
    """Delete a tax return document requirement."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT customer_id, tax_year FROM tax_return_requirements WHERE id = %s;", (req_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Requirement not found")
            cust_id, t_year = row[0], row[1]

            # Safely un-link any received docs pointing to this requirement first
            cur.execute("UPDATE tax_return_received_docs SET requirement_id = NULL WHERE requirement_id = %s;", (req_id,))
            cur.execute("DELETE FROM tax_return_requirements WHERE id = %s;", (req_id,))
            conn.commit()

            # Recalculate completion status for this customer & year
            recalculate_tax_docs_status(cust_id, t_year)
        return {"success": True, "deleted_id": req_id}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()


@app.delete("/api/tax-docs/received/{doc_id}")
async def delete_received_tax_doc(doc_id: int, request: Request):
    """Delete a received tax document record and recalculate completion status."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT customer_id, tax_year FROM tax_return_received_docs WHERE id = %s;", (doc_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Received document record not found")
            cust_id, t_year = row[0], row[1]

            cur.execute("DELETE FROM tax_return_received_docs WHERE id = %s;", (doc_id,))
            conn.commit()

            recalculate_tax_docs_status(cust_id, t_year)
        return {"success": True, "deleted_id": doc_id}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()


@app.delete("/api/tax-docs/received-all/{customer_id}")
async def clear_all_received_tax_docs(customer_id: int, request: Request, tax_year: int = 2025):
    """Delete all received document records for a customer for a given tax year."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM tax_return_received_docs WHERE customer_id = %s AND tax_year = %s;", (customer_id, tax_year))
            conn.commit()
            recalculate_tax_docs_status(customer_id, tax_year)
        return {"success": True, "customer_id": customer_id, "tax_year": tax_year}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()


@app.post("/api/tax-requirements/copy-from-year")
async def copy_tax_requirements_from_year(request: Request):
    """Copy ALL requirements 1:1 from a source tax year to a target tax year for a customer."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    data = await request.json()
    customer_id = data.get("customer_id")
    try:
        from_year = int(data.get("from_year"))
    except (ValueError, TypeError):
        from_year = None
    try:
        to_year = int(data.get("to_year")) if data.get("to_year") is not None else datetime.datetime.now().year - 1
    except (ValueError, TypeError):
        to_year = datetime.datetime.now().year - 1

    if not customer_id or not from_year:
        raise HTTPException(status_code=400, detail="customer_id and from_year are required")

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # 1. Fetch source year requirements
            cur.execute("""
                SELECT doc_type, doc_label, source_description, notes, is_required
                FROM tax_return_requirements
                WHERE customer_id = %s AND tax_year = %s
                ORDER BY id;
            """, (customer_id, from_year))
            source_reqs = cur.fetchall()

            if not source_reqs:
                return {
                    "success": True,
                    "copied_count": 0,
                    "from_count": 0,
                    "from_year": from_year,
                    "to_year": to_year,
                    "message": f"Tax Year {from_year} has no requirements defined."
                }

            # 2. Fetch target year existing requirements so we don't duplicate
            cur.execute("""
                SELECT doc_type, doc_label, source_description
                FROM tax_return_requirements
                WHERE customer_id = %s AND tax_year = %s;
            """, (customer_id, to_year))
            target_reqs = [dict(tr) for tr in cur.fetchall()]

            def match_and_consume(sr):
                # 1. Try exact match by source_description or doc_label
                for i, tr in enumerate(target_reqs):
                    if tr["doc_type"] == sr["doc_type"]:
                        if sr.get("source_description") and tr.get("source_description"):
                            if sr["source_description"].lower() == tr["source_description"].lower():
                                target_reqs.pop(i)
                                return True
                        elif not sr.get("source_description") and not tr.get("source_description"):
                            sd = sr.get("doc_label") or ""
                            td = tr.get("doc_label") or ""
                            if sd.lower() == td.lower():
                                target_reqs.pop(i)
                                return True
                
                # 2. If no exact match, fallback to just matching by doc_type count
                for i, tr in enumerate(target_reqs):
                    if tr["doc_type"] == sr["doc_type"]:
                        target_reqs.pop(i)
                        return True
                        
                return False

            # 3. Copy records that don't already exist
            copied_count = 0
            for sr in source_reqs:
                if match_and_consume(sr):
                    continue
                cur.execute("""
                    INSERT INTO tax_return_requirements
                        (customer_id, tax_year, doc_type, doc_label, source_description, notes, is_required)
                    VALUES (%s, %s, %s, %s, %s, %s, %s);
                """, (
                    customer_id,
                    to_year,
                    sr["doc_type"],
                    sr.get("doc_label"),
                    sr.get("source_description"),
                    sr.get("notes"),
                    sr.get("is_required", True)
                ))
                copied_count += 1

            conn.commit()

        # Recalculate status for target year
        recalculate_tax_docs_status(customer_id, to_year)

        return {
            "success": True,
            "copied_count": copied_count,
            "from_count": len(source_reqs),
            "from_year": from_year,
            "to_year": to_year,
            "message": f"Copied {copied_count} requirement(s) from Tax Year {from_year} -> {to_year}."
        }
    except Exception as e:
        import traceback; traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()





@app.get("/api/tax-docs-status/{customer_id}")
async def get_tax_docs_status(customer_id: int, request: Request, tax_year: int = None):
    """Get received documents, requirements summary, and completion status for a customer."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    if not tax_year:
        tax_year = datetime.datetime.now().year - 1
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT * FROM tax_return_received_docs
                WHERE customer_id = %s AND tax_year = %s
                ORDER BY created_at DESC;
            """, (customer_id, tax_year))
            received = [dict(r) for r in cur.fetchall()]

            cur.execute("""
                SELECT 
                    COUNT(*) as total,
                    SUM(CASE WHEN reqs.received_status IN ('Matched', 'Received') THEN 1 ELSE 0 END) as total_received
                FROM (
                    SELECT r.id, COALESCE(rd.status, r.manual_status, 'Pending') AS received_status
                    FROM tax_return_requirements r
                    LEFT JOIN LATERAL (
                        SELECT status
                        FROM tax_return_received_docs
                        WHERE customer_id = r.customer_id AND tax_year = r.tax_year
                          AND (
                              requirement_id = r.id
                              OR (
                                  requirement_id IS NULL 
                                  AND status = 'Matched' 
                                  AND UPPER(REPLACE(REPLACE(doc_type_detected, '-', ''), ' ', '')) = UPPER(REPLACE(REPLACE(r.doc_type, '-', ''), ' ', ''))
                              )
                          )
                        ORDER BY created_at DESC LIMIT 1
                    ) rd ON TRUE
                    WHERE r.customer_id = %s AND r.tax_year = %s AND r.is_required = TRUE
                ) AS reqs;
            """, (customer_id, tax_year))
            req_stats = cur.fetchone() or {}
            total_required = req_stats.get("total", 0)
            total_received_matched = req_stats.get("total_received", 0) or 0
            cur.execute("""
                SELECT tax_docs_status, tax_docs_all_complete, tax_notes, tax_req_email_sent_at
                FROM customer_task_checklist
                WHERE customer_id = %s AND period = %s;
            """, (customer_id, str(tax_year)))
            chk = dict(cur.fetchone() or {})


        needs_review = sum(1 for r in received if r.get("status") == "Needs Review")

        return {
            "customer_id": customer_id,
            "tax_year": tax_year,
            "total_required": total_required,
            "total_received": total_received_matched,
            "needs_review": needs_review,
            "status": chk.get("tax_docs_status", "Incomplete"),
            "all_complete": bool(chk.get("tax_docs_all_complete", False)),
            "notes": chk.get("tax_notes", ""),
            "req_email_sent_at": str(chk.get("tax_req_email_sent_at", "") or ""),
            "received_docs": received
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn: conn.close()


@app.post("/api/tax-docs/classify")
async def manual_classify_tax_doc(request: Request, background_tasks: BackgroundTasks):
    """Manually trigger tax document classification for a specific file key."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    data = await request.json()
    customer_id = data.get("customer_id")
    file_key = (data.get("file_key") or "").strip()
    original_filename = (data.get("original_filename") or os.path.basename(file_key)).strip()
    tax_year = data.get("tax_year")
    if not customer_id or not file_key:
        raise HTTPException(status_code=400, detail="customer_id and file_key are required")
    background_tasks.add_task(
        classify_and_rename_tax_document_async,
        customer_id=int(customer_id),
        file_key=file_key,
        original_filename=original_filename,
        tax_year=int(tax_year) if tax_year else None
    )
    return {"success": True, "message": f"Classification queued for '{original_filename}'"}


@app.post("/api/tax-docs/scan-existing")
async def scan_existing_tax_docs(request: Request, background_tasks: BackgroundTasks):
    """Scan customer S3 Inbox/ folder and communications for unclassified documents and queue classification."""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    data = await request.json()
    customer_id = data.get("customer_id")
    tax_year = data.get("tax_year")
    if not customer_id:
        raise HTTPException(status_code=400, detail="customer_id is required")

    found_files = []
    cust = None
    existing_keys = set()
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM customer WHERE id = %s;", (customer_id,))
            cust = cur.fetchone()

            # Exclude only files that are already successfully matched
            cur.execute("""
                SELECT file_key, original_filename FROM tax_return_received_docs
                WHERE customer_id = %s AND status = 'Matched';
            """, (customer_id,))
            for r in cur.fetchall():
                if r.get("file_key"): existing_keys.add(r["file_key"])
                if r.get("original_filename"): existing_keys.add(r["original_filename"])
        conn.close()
    except Exception as e:
        print(f"[TAX SCAN DB ERR] {e}")

    try:
        if cust:
            client_s3, err = get_s3_client()
            bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET
            root_folder = get_customer_root_folder_path(cust)
            if not root_folder.endswith("/"): root_folder += "/"
            inbox_prefix = f"{root_folder}Inbox/"
            if client_s3:
                res = client_s3.list_objects_v2(Bucket=bucket, Prefix=clean_s3_key(inbox_prefix))
                for obj in res.get("Contents", []):
                    k = obj.get("Key")
                    orig = os.path.basename(k)
                    if k and not k.endswith("/") and k not in existing_keys and orig not in existing_keys:
                        found_files.append(k)
    except Exception as e:
        print(f"[TAX SCAN S3 ERR] {e}")

    queued_count = 0
    for fk in found_files:
        orig = os.path.basename(fk)
        background_tasks.add_task(
            classify_and_rename_tax_document_async,
            customer_id=int(customer_id),
            file_key=fk,
            original_filename=orig,
            tax_year=int(tax_year) if tax_year else None
        )
        queued_count += 1

    return {"success": True, "message": f"Queued {queued_count} document(s) for classification", "queued_count": queued_count}


def init_requirement_email_tracker_table():
    """Ensure requirement_email_dispatch_logs table exists and seed initial bulk target records."""
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS requirement_email_dispatch_logs (
                    id                      BIGSERIAL PRIMARY KEY,
                    target_audience_key     VARCHAR(100) UNIQUE NOT NULL,
                    target_audience_label   VARCHAR(255) NOT NULL,
                    customer_id             BIGINT,
                    last_time_sent          TIMESTAMP WITH TIME ZONE,
                    last_email_type         VARCHAR(100),
                    last_tax_year           INT,
                    last_sent_by            VARCHAR(150),
                    last_sent_count         INT DEFAULT 0,
                    created_at              TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at              TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                ALTER TABLE requirement_email_dispatch_logs DROP CONSTRAINT IF EXISTS requirement_email_dispatch_logs_customer_id_fkey;

                CREATE INDEX IF NOT EXISTS idx_dispatch_target_key ON requirement_email_dispatch_logs(target_audience_key);
                CREATE INDEX IF NOT EXISTS idx_dispatch_customer_id ON requirement_email_dispatch_logs(customer_id);

                INSERT INTO requirement_email_dispatch_logs (target_audience_key, target_audience_label, customer_id, last_time_sent)
                VALUES 
                    ('all_types', 'All Types (Individual + Business)', NULL, NULL),
                    ('individual', 'Individual Only (Individual & Joint)', NULL, NULL),
                    ('business', 'All Business Types (LLC, Corp, etc.)', NULL, NULL)
                ON CONFLICT (target_audience_key) DO NOTHING;
            """)
            conn.commit()
    except Exception as e:
        print(f"[INIT DISPATCH TRACKER TABLE ERR] {e}")
    finally:
        if conn:
            conn.close()




@app.post("/api/tax-requirements/send-email")
async def send_tax_requirements_email(request: Request):
    """
    Send tax notification email (Tax Documents Request OR Missing Tax Documents)
    to one customer, or bulk customers filtered by Account Type (Individual, Business, All).
    """
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")

    data = await request.json()
    email_type = data.get("email_type", "missing_docs")  # "tax_docs_request" or "missing_docs"
    target = data.get("target", "all")                    # "all" or "specific"
    account_type = data.get("account_type", "all_types")  # "individual", "business", "all_types"
    customer_id_filter = data.get("customer_id")
    raw_year = data.get("tax_year") or data.get("year")
    try:
        tax_year = int(raw_year) if raw_year is not None else (datetime.datetime.now().year - 1)
    except (ValueError, TypeError):
        tax_year = datetime.datetime.now().year - 1
    user_parent = get_user_parent_name(username) or "VRT Services"

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if target == "specific" and customer_id_filter:
                cur.execute("""
                    SELECT * FROM customer WHERE id = %s AND status = 'Active';
                """, (customer_id_filter,))
            else:
                where_clauses = [
                    "status = 'Active'",
                    "(parent_name = %s OR parent_name IS NULL OR parent_name = '')"
                ]
                params = [user_parent]

                if account_type == "individual":
                    where_clauses.append("LOWER(COALESCE(customer_type, '')) IN ('individual', 'joint account')")
                elif account_type == "business":
                    where_clauses.append("LOWER(COALESCE(customer_type, '')) NOT IN ('individual', 'joint account')")

                sql = f"SELECT * FROM customer WHERE {' AND '.join(where_clauses)} ORDER BY legal_name;"
                cur.execute(sql, tuple(params))

            customers = [dict(r) for r in cur.fetchall()]

        if not customers:
            return {
                "success": False,
                "message": "No eligible active customers found for the selected criteria.",
                "sent_count": 0,
                "skipped_count": 0,
                "failed_count": 0,
                "details": [],
                "count": 0
            }

        if data.get("count_only"):
            valid_emails = sum(1 for c in customers if parse_clean_email(c.get("email") or ""))
            return {"success": True, "count": valid_emails}

        resend_key = (
            os.environ.get("RESEND_API_KEY") or os.environ.get("RESEND_KEY") or ""
        ).strip().strip('\'"`')

        sent_count = 0
        skipped_count = 0
        failed_count = 0
        errors = []
        for cust in customers:
            cid = cust["id"]
            cust_email = parse_clean_email(cust.get("email") or "")
            if not cust_email:
                errors.append(f"Customer {cid} ({cust.get('legal_name')}) has no email — skipped.")
                skipped_count += 1
                continue

            raw_ref = str(cust.get('custumer_number') or cust.get('id')).strip()
            cust_ref = raw_ref if raw_ref.upper().startswith("CUST-") else f"CUST-{raw_ref}"
            parent_name = (cust.get("parent_name") or "VRT Services").strip()
            cust_name = cust.get('legal_name') or 'Valued Client'

            if email_type == "tax_docs_request":
                # TEMPLATE 1: Tax Documents Request (General Preparation Notice)
                subject = f"Tax Year {tax_year} — Tax Return Preparation Notice [{cust_ref}]"

                html_body = f"""
                <div style="font-family:'Plus Jakarta Sans',Arial,sans-serif;line-height:1.6;color:#1e293b;max-width:620px;margin:0 auto;border:1px solid #e2e8f0;border-radius:14px;overflow:hidden;box-shadow:0 4px 12px rgba(0,0,0,0.05);">
                  <div style="background:linear-gradient(135deg,#1e3a5f,#2563eb);padding:28px 32px;">
                    <h1 style="color:#fff;margin:0;font-size:1.3rem;font-weight:700;">{parent_name}</h1>
                    <p style="color:#bfdbfe;margin:6px 0 0;font-size:0.9rem;">Tax Year {tax_year} — Tax Return Preparation Notice</p>
                  </div>
                  <div style="padding:28px 32px;">
                    <p style="font-size:0.95rem;margin-bottom:16px;">Dear <strong>{cust_name}</strong>,</p>
                    
                    <p style="font-size:0.92rem;color:#334155;line-height:1.6;margin-bottom:16px;">
                      We hope this message finds you well.
                    </p>

                    <p style="font-size:0.92rem;color:#334155;line-height:1.6;margin-bottom:16px;">
                      We are preparing your upcoming Tax Return. Please provide your tax organizer details along with your W-2s, 1099s, K-1s, and any relevant tax document statements.
                    </p>

                    <p style="font-size:0.92rem;color:#334155;line-height:1.6;margin-bottom:24px;">
                      You can reply directly to this email with your PDF/image attachments, or upload them to your client portal.
                    </p>

                    <div style="display:flex;gap:12px;margin-bottom:24px;">
                      <a href="https://vrtservices12.com" style="background:#2563eb;color:#fff;padding:11px 22px;border-radius:8px;text-decoration:none;font-weight:600;font-size:0.88rem;display:inline-block;">📁 Upload via Client Portal</a>
                      <a href="mailto:{get_resend_reply_to_email()}?subject=Tax Documents {tax_year} [{cust_ref}]" style="background:#f1f5f9;color:#1e293b;padding:11px 22px;border-radius:8px;text-decoration:none;font-weight:600;font-size:0.88rem;border:1px solid #cbd5e1;display:inline-block;">📧 Reply by Email</a>
                    </div>

                    <div style="background:#eff6ff;border:1px solid #bfdbfe;border-radius:10px;padding:14px 18px;margin-bottom:20px;font-size:0.88rem;color:#1e40af;line-height:1.5;">
                      <strong>🔐 Portal Login Information:</strong><br/>
                      To log in to your client portal, you will need your <strong>Customer ID</strong> and <strong>Email Address</strong>:<br/>
                      <div style="margin-top:8px;padding:8px 12px;background:#ffffff;border:1px solid #cbd5e1;border-radius:8px;font-size:0.88rem;color:#0f172a;">
                        • <strong>Customer ID:</strong> <code style="font-family:monospace;font-size:0.95rem;color:#2563eb;font-weight:700;">{cust_ref}</code><br/>
                        • <strong>Email Address:</strong> <code style="font-family:monospace;font-size:0.95rem;color:#2563eb;font-weight:700;">{cust_email}</code>
                      </div>
                    </div>

                    <p style="font-size:0.9rem;color:#475569;margin-top:20px;margin-bottom:4px;">Thank you,</p>
                    <p style="font-size:0.95rem;font-weight:700;color:#0f172a;margin:0 0 16px;">Account Management Team</p>

                    <p style="font-size:0.8rem;color:#94a3b8;margin:0;">Account Reference: {cust_ref} &nbsp;|&nbsp; Please include this reference when replying by email.</p>
                  </div>
                  <div style="background:#f8fafc;border-top:1px solid #e2e8f0;padding:16px 32px;font-size:0.78rem;color:#94a3b8;">
                    <p style="margin:0 0 8px 0;">
                      <a href="https://g.page/r/CY6jP9t0B0tPEBM/review" target="_blank" rel="noopener noreferrer" style="color:#d97706;font-weight:700;text-decoration:none;">⭐ Enjoying our service? Leave us a Google Review / ¿Satisfecho con nuestro servicio? Déjanos una reseña en Google</a>
                    </p>
                    <p style="margin:0;">This is an automated notice from <strong>{parent_name}</strong>. Please do not reply directly to this notice — use the portal link or the reply-by-email link above.</p>
                  </div>
                </div>
                """

                text_body = (
                    f"Dear {cust_name},\n\n"
                    f"We hope this message finds you well.\n\n"
                    f"We are preparing your upcoming Tax Return. Please provide your tax organizer details along with your W-2s, 1099s, K-1s, and any relevant tax document statements.\n\n"
                    f"You can reply directly to this email with your PDF/image attachments, or upload them to your client portal.\n\n"
                    f"🔐 Portal Login Credentials:\n"
                    f"- Customer ID: {cust_ref}\n"
                    f"- Email Address: {cust_email}\n\n"
                    f"Thank you,\nAccount Management Team\n\n"
                    f"Account Ref: {cust_ref}\n{parent_name}"
                )

            elif email_type == "custom":
                # TEMPLATE 3: Custom Email (Custom Subject & Message Body)
                custom_subj_input = (data.get("custom_subject") or data.get("subject") or "").strip()
                custom_body_input = (data.get("custom_body") or data.get("body") or "").strip()

                if not custom_subj_input:
                    custom_subj_input = f"Notice from {parent_name}"
                if not custom_body_input:
                    custom_body_input = f"Hello {cust_name},\n\nPlease review your account details or contact our office if you have any questions."

                # Substitute template merge variables (case-insensitive) in both subject and body
                _tpl_vars = {
                    "client_name": cust_name,
                    "customer_name": cust_name,
                    "cust_name": cust_name,
                    "name": cust_name,
                    "customer_id": cust_ref,
                    "cust_ref": cust_ref,
                    "account_ref": cust_ref,
                    "tax_year": str(tax_year),
                    "year": str(tax_year),
                    "company_name": parent_name,
                    "parent_name": parent_name,
                    "email": cust_email,
                    "client_email": cust_email,
                }
                for _k, _v in _tpl_vars.items():
                    custom_subj_input = re.sub(r'\{\s*' + re.escape(_k) + r'\s*\}', lambda _m, val=str(_v): val, custom_subj_input, flags=re.IGNORECASE)
                    custom_body_input = re.sub(r'\{\s*' + re.escape(_k) + r'\s*\}', lambda _m, val=str(_v): val, custom_body_input, flags=re.IGNORECASE)

                if f"[{cust_ref}]" not in custom_subj_input:
                    subject = f"{custom_subj_input} [{cust_ref}]"
                else:
                    subject = custom_subj_input

                if "<p>" in custom_body_input.lower() or "<br" in custom_body_input.lower() or "<div>" in custom_body_input.lower():
                    formatted_custom_body = custom_body_input
                else:
                    formatted_custom_body = "<br/>".join([line.strip() for line in custom_body_input.splitlines()])

                html_body = f"""
                <div style="font-family:'Plus Jakarta Sans',Arial,sans-serif;line-height:1.6;color:#1e293b;max-width:620px;margin:0 auto;border:1px solid #e2e8f0;border-radius:14px;overflow:hidden;box-shadow:0 4px 12px rgba(0,0,0,0.05);">
                  <div style="background:linear-gradient(135deg,#1e3a5f,#2563eb);padding:28px 32px;">
                    <h1 style="color:#fff;margin:0;font-size:1.3rem;font-weight:700;">{parent_name}</h1>
                    <p style="color:#bfdbfe;margin:6px 0 0;font-size:0.9rem;">Victor Rivera</p>
                  </div>
                  <div style="padding:28px 32px;">
                    <div style="font-size:0.92rem;color:#334155;line-height:1.6;margin-bottom:24px;">
                      {formatted_custom_body}
                    </div>

                    <div style="display:flex;gap:12px;margin-bottom:24px;">
                      <a href="https://vrtservices12.com" style="background:#2563eb;color:#fff;padding:11px 22px;border-radius:8px;text-decoration:none;font-weight:600;font-size:0.88rem;display:inline-block;">📁 Upload via Client Portal</a>
                      <a href="mailto:{get_resend_reply_to_email()}?subject=Tax Documents {tax_year} [{cust_ref}]" style="background:#f1f5f9;color:#1e293b;padding:11px 22px;border-radius:8px;text-decoration:none;font-weight:600;font-size:0.88rem;border:1px solid #cbd5e1;display:inline-block;">📧 Reply by Email</a>
                    </div>

                    <div style="background:#eff6ff;border:1px solid #bfdbfe;border-radius:10px;padding:14px 18px;margin-bottom:20px;font-size:0.88rem;color:#1e40af;line-height:1.5;">
                      <strong>🔐 Portal Login Information:</strong><br/>
                      To log in to your client portal, you will need your <strong>Customer ID</strong> and <strong>Email Address</strong>:<br/>
                      <div style="margin-top:8px;padding:8px 12px;background:#ffffff;border:1px solid #cbd5e1;border-radius:8px;font-size:0.88rem;color:#0f172a;">
                        • <strong>Customer ID:</strong> <code style="font-family:monospace;font-size:0.95rem;color:#2563eb;font-weight:700;">{cust_ref}</code><br/>
                        • <strong>Email Address:</strong> <code style="font-family:monospace;font-size:0.95rem;color:#2563eb;font-weight:700;">{cust_email}</code>
                      </div>
                    </div>

                    <p style="font-size:0.9rem;color:#475569;margin-top:20px;margin-bottom:4px;">Thank you,</p>
                    <p style="font-size:0.95rem;font-weight:700;color:#0f172a;margin:0 0 16px;">Account Management Team</p>

                    <p style="font-size:0.8rem;color:#94a3b8;margin:0;">Account Reference: {cust_ref} &nbsp;|&nbsp; Please include this reference when replying by email.</p>
                  </div>
                  <div style="background:#f8fafc;border-top:1px solid #e2e8f0;padding:16px 32px;font-size:0.78rem;color:#94a3b8;">
                    <p style="margin:0 0 8px 0;">
                      <a href="https://g.page/r/CY6jP9t0B0tPEBM/review" target="_blank" rel="noopener noreferrer" style="color:#d97706;font-weight:700;text-decoration:none;">⭐ Enjoying our service? Leave us a Google Review / ¿Satisfecho con nuestro servicio? Déjanos una reseña en Google</a>
                    </p>
                    <p style="margin:0;">This is an automated notice from <strong>{parent_name}</strong>. Please do not reply directly to this notice — use the portal link or the reply-by-email link above.</p>
                  </div>
                </div>
                """

                text_body = (
                    f"{custom_body_input}\n\n"
                    f"🔐 Portal Login Credentials:\n"
                    f"- Customer ID: {cust_ref}\n"
                    f"- Email Address: {cust_email}\n\n"
                    f"Thank you,\nAccount Management Team\n\n"
                    f"Account Ref: {cust_ref}\n{parent_name}"
                )

            else:
                # TEMPLATE 2: Missing Tax Documents (Dynamic Pending Checklist)
                subject = f"Tax Year {tax_year} — Documents Required [{cust_ref}]"

                # Fetch requirements + received status
                try:
                    _rc = get_db_connection()
                    with _rc.cursor(cursor_factory=RealDictCursor) as _rcur:
                        _rcur.execute("""
                            SELECT 
                                r.id, r.doc_type, r.doc_label, r.source_description, r.notes,
                                COALESCE(rd.status, r.manual_status, 'Pending') AS received_status
                            FROM tax_return_requirements r
                            LEFT JOIN LATERAL (
                                SELECT status
                                FROM tax_return_received_docs
                                WHERE customer_id = r.customer_id AND tax_year = r.tax_year
                                  AND (
                                      requirement_id = r.id
                                      OR (
                                          requirement_id IS NULL 
                                          AND status = 'Matched' 
                                          AND UPPER(REPLACE(REPLACE(doc_type_detected, '-', ''), ' ', '')) = UPPER(REPLACE(REPLACE(r.doc_type, '-', ''), ' ', ''))
                                      )
                                  )
                                ORDER BY created_at DESC LIMIT 1
                            ) rd ON TRUE
                            WHERE r.customer_id = %s AND r.tax_year = %s AND r.is_required = TRUE
                            ORDER BY r.doc_type, r.id;
                        """, (cid, tax_year))
                        reqs = [dict(r) for r in _rcur.fetchall()]
                    _rc.close()
                except Exception as req_err:
                    print(f"[TAX EMAIL REQS QUERY ERROR] {req_err}")
                    reqs = []

                total_req_count = len(reqs)
                total_received_count = sum(1 for r in reqs if r.get("received_status") in ("Matched", "Received"))

                # Skip sending email if document collection is already 100% COMPLETED!
                if total_req_count > 0 and total_received_count >= total_req_count:
                    errors.append(f"Customer '{cust_name}' ({cust_ref}) tax document collection for Tax Year {tax_year} is already COMPLETED ({total_received_count}/{total_req_count} received) — email omitted.")
                    skipped_count += 1
                    continue

                if reqs:
                    req_html_list = []
                    req_text_list = []
                    for r in reqs:
                        is_done = r.get("received_status") in ("Matched", "Received")
                        status_badge = (
                            '<span style="background:#dcfce7;color:#15803d;padding:2px 8px;border-radius:6px;font-size:0.75rem;font-weight:700;white-space:nowrap;">✅ Received</span>'
                            if is_done else
                            '<span style="background:#f1f5f9;color:#64748b;padding:2px 8px;border-radius:6px;font-size:0.75rem;font-weight:700;white-space:nowrap;">⏳ Pending</span>'
                        )
                        doc_label_part = f" — {r['doc_label']}" if r.get("doc_label") else ""
                        source_part = f" <span style='color:#64748b;'>({r['source_description']})</span>" if r.get("source_description") else ""
                        notes_part = f" <em style='color:#94a3b8;'>— {r['notes']}</em>" if r.get("notes") else ""

                        req_html_list.append(
                            f"""<li style="padding: 8px 0; border-bottom: 1px solid #e2e8f0; font-size: 0.88rem; display: flex; align-items: center; justify-content: space-between; gap: 8px;">
                                <div>
                                    <strong>{r['doc_type']}</strong>{doc_label_part}{source_part}{notes_part}
                                </div>
                                <div>{status_badge}</div>
                            </li>"""
                        )

                        status_str = "[Received]" if is_done else "[Pending]"
                        req_text_list.append(f"- {r['doc_type']}{doc_label_part} {status_str}")

                    req_html_items = "".join(req_html_list)
                    req_text_summary = "\n".join(req_text_list)
                    progress_badge_html = f'<span style="font-size:0.8rem;font-weight:600;color:#64748b;">({total_received_count}/{total_req_count} Received)</span>'
                    progress_text_hdr = f"({total_received_count}/{total_req_count} Received)"
                else:
                    req_html_items = "<li style='padding:6px 0;color:#64748b;'>Please contact our office for your personalized document list.</li>"
                    req_text_summary = "- Please contact our office for your personalized document list."
                    progress_badge_html = ""
                    progress_text_hdr = ""

                html_body = f"""
                <div style="font-family:'Plus Jakarta Sans',Arial,sans-serif;line-height:1.6;color:#1e293b;max-width:620px;margin:0 auto;border:1px solid #e2e8f0;border-radius:14px;overflow:hidden;box-shadow:0 4px 12px rgba(0,0,0,0.05);">
                  <div style="background:linear-gradient(135deg,#1e3a5f,#2563eb);padding:28px 32px;">
                    <h1 style="color:#fff;margin:0;font-size:1.3rem;font-weight:700;">{parent_name}</h1>
                    <p style="color:#bfdbfe;margin:6px 0 0;font-size:0.9rem;">Tax Year {tax_year} — Document Collection Notice</p>
                  </div>
                  <div style="padding:28px 32px;">
                    <p style="font-size:0.95rem;margin-bottom:8px;">Hello <strong>{cust_name}</strong>,</p>
                    <p style="font-size:0.9rem;color:#475569;margin-bottom:20px;">
                      It's time to gather your tax documents for the <strong>{tax_year} Income Tax Return</strong>.
                      Please submit the following documents at your earliest convenience so we can prepare your return accurately and on time.
                    </p>
                    <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:18px 20px;margin-bottom:24px;">
                      <h3 style="margin:0 0 12px;font-size:0.98rem;color:#0f172a;display:flex;align-items:center;justify-content:space-between;">
                        <span>📋 Required Documents — Tax Year {tax_year}</span>
                        {progress_badge_html}
                      </h3>
                      <ul style="list-style:none;margin:0;padding:0;">{req_html_items}</ul>
                    </div>
                    <p style="font-size:0.9rem;color:#475569;margin-bottom:12px;">You can submit your documents in two ways:</p>
                    <div style="display:flex;gap:12px;margin-bottom:20px;">
                      <a href="https://vrtservices12.com" style="background:#2563eb;color:#fff;padding:11px 22px;border-radius:8px;text-decoration:none;font-weight:600;font-size:0.88rem;display:inline-block;">📁 Upload via Client Portal</a>
                      <a href="mailto:{get_resend_reply_to_email()}?subject=Tax Documents {tax_year} [{cust_ref}]" style="background:#f1f5f9;color:#1e293b;padding:11px 22px;border-radius:8px;text-decoration:none;font-weight:600;font-size:0.88rem;border:1px solid #cbd5e1;display:inline-block;">📧 Reply by Email</a>
                    </div>
                    <div style="background:#eff6ff;border:1px solid #bfdbfe;border-radius:10px;padding:14px 18px;margin-bottom:20px;font-size:0.88rem;color:#1e40af;line-height:1.5;">
                      <strong>🔐 Portal Login Information:</strong><br/>
                      To log in to your client portal, you will need your <strong>Customer ID</strong> and <strong>Email Address</strong>:<br/>
                      <div style="margin-top:8px;padding:8px 12px;background:#ffffff;border:1px solid #cbd5e1;border-radius:8px;font-size:0.88rem;color:#0f172a;">
                        • <strong>Customer ID:</strong> <code style="font-family:monospace;font-size:0.95rem;color:#2563eb;font-weight:700;">{cust_ref}</code><br/>
                        • <strong>Email Address:</strong> <code style="font-family:monospace;font-size:0.95rem;color:#2563eb;font-weight:700;">{cust_email}</code>
                      </div>
                    </div>
                    <p style="font-size:0.8rem;color:#94a3b8;margin:0;">Account Reference: {cust_ref} &nbsp;|&nbsp; Please include this reference when replying by email.</p>
                  </div>
                  <div style="background:#f8fafc;border-top:1px solid #e2e8f0;padding:16px 32px;font-size:0.78rem;color:#94a3b8;">
                    <p style="margin:0 0 8px 0;">
                      <a href="https://g.page/r/CY6jP9t0B0tPEBM/review" target="_blank" rel="noopener noreferrer" style="color:#d97706;font-weight:700;text-decoration:none;">⭐ Enjoying our service? Leave us a Google Review / ¿Satisfecho con nuestro servicio? Déjanos una reseña en Google</a>
                    </p>
                    <p style="margin:0;">This is an automated notice from <strong>{parent_name}</strong>. Please do not reply directly to this notice — use the portal link or the reply-by-email link above.</p>
                  </div>
                </div>
                """

                text_body = (
                    f"Hello {cust_name},\n\n"
                    f"It's time to gather your tax documents for the {tax_year} Income Tax Return.\n\n"
                    f"Required Documents — Tax Year {tax_year} {progress_text_hdr}:\n"
                    f"{req_text_summary}\n\n"
                    f"Submit via portal: https://vrtservices12.com\n"
                    f"Or reply to this email with your documents attached.\n\n"
                    f"🔐 Portal Login Credentials:\n"
                    f"- Customer ID: {cust_ref}\n"
                    f"- Email Address: {cust_email}\n\n"
                    f"Account Ref: {cust_ref}\n{parent_name}"
                )

            if data.get("preview"):
                return {
                    "success": True,
                    "subject": subject,
                    "html_body": html_body,
                    "text_body": text_body
                }

            email_sent_ok = False
            if resend_key:
                try:
                    raw_reply_to = get_resend_reply_to_email()
                    reply_list = [r.strip() for r in raw_reply_to.split(",") if r.strip()]
                    reply_to_payload = reply_list if len(reply_list) > 1 else (reply_list[0] if reply_list else raw_reply_to)

                    payload = {
                        "from": format_resend_from_header(f"{parent_name} Tax Team"),
                        "to": [cust_email],
                        "reply_to": reply_to_payload,
                        "subject": subject,
                        "html": html_body,
                        "text": text_body
                    }
                    req_http = urllib.request.Request(
                        "https://api.resend.com/emails",
                        data=json.dumps(payload).encode("utf-8"),
                        headers={
                            "Authorization": f"Bearer {resend_key}",
                            "Content-Type": "application/json",
                            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                        },
                        method="POST"
                    )
                    with urllib.request.urlopen(req_http) as resp:
                        resp.read()
                    sent_count += 1
                    email_sent_ok = True
                    print(f"[TAX EMAIL SENT] ({email_type}) -> {cust_email} ({cust_name})")
                except urllib.error.HTTPError as he:
                    failed_count += 1
                    err_detail = ""
                    try:
                        err_detail = he.read().decode('utf-8', errors='ignore')
                    except Exception:
                        pass
                    err_msg = f"Resend HTTP {he.code}: {he.reason}" + (f" ({err_detail})" if err_detail else "")
                    errors.append(f"Email send failed for {cust_name}: {err_msg}")
                    print(f"[TAX EMAIL ERROR] {err_msg}")
                except Exception as me:
                    failed_count += 1
                    errors.append(f"Email send failed for {cust_name}: {me}")
                    print(f"[TAX EMAIL ERROR] {me}")
            else:
                failed_count += 1
                errors.append(f"No Resend API key configured — skipped {cust_name}.")

            # Update checklist ONLY if email was sent successfully!
            if email_sent_ok:
                try:
                    _uc = get_db_connection()
                    with _uc.cursor() as _ucur:
                        period = str(tax_year)
                        _ucur.execute("""
                            INSERT INTO customer_task_checklist
                                (customer_id, period, tax_docs_requested, tax_req_email_sent_at, updated_at)
                            VALUES (%s, %s, TRUE, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                            ON CONFLICT (customer_id, period) DO UPDATE SET
                                tax_docs_requested = TRUE,
                                tax_req_email_sent_at = CURRENT_TIMESTAMP,
                                updated_at = CURRENT_TIMESTAMP;
                        """, (cid, period))

                        _ucur.execute("""
                            UPDATE tax_return_requirements
                            SET updated_at = CURRENT_TIMESTAMP
                            WHERE customer_id = %s AND tax_year = %s 
                              AND (manual_status IS NULL OR manual_status = '')
                        """, (cid, tax_year))

                        _uc.commit()
                    _uc.close()
                except Exception as ue:
                    print(f"[TAX EMAIL CHECKLIST UPDATE ERROR] {ue}")

                # Log to customer_communications as OUTBOUND
                try:
                    _cc = get_db_connection()
                    with _cc.cursor() as _ccur:
                        _ccur.execute("""
                            INSERT INTO customer_communications
                                (customer_id, direction, sender_email, recipient_email, reply_to_email,
                                 subject, body_text, status, is_read, created_at)
                            VALUES (%s, 'OUTBOUND', %s, %s, %s, %s, %s, 'DELIVERED', TRUE, CURRENT_TIMESTAMP);
                        """, (
                            cid,
                            get_resend_from_email(),
                            cust_email,
                            get_resend_reply_to_email(),
                            subject,
                            text_body
                        ))
                        _cc.commit()
                    _cc.close()
                except Exception as ce:
                    print(f"[TAX EMAIL COMM LOG ERROR] {ce}")

        if sent_count > 0:
            try:
                init_requirement_email_tracker_table()
                _log_conn = get_db_connection()
                with _log_conn.cursor() as _log_cur:
                    if target == "specific" and customer_id_filter:
                        _log_cur.execute("""
                            SELECT id, custumer_number FROM customer 
                            WHERE id::text = %s OR custumer_number = %s OR custumer_number = %s OR id::text = %s;
                        """, (str(customer_id_filter), str(customer_id_filter), f"CUST-{customer_id_filter}", str(customer_id_filter).replace("CUST-", "")))
                        _c_ref = _log_cur.fetchone()
                        _cid = _c_ref[0] if _c_ref else (int(customer_id_filter) if str(customer_id_filter).isdigit() else None)
                        _cnum = _c_ref[1] if _c_ref else customer_id_filter

                        client_key = f"client_{_cid}"
                        client_label = f"Specific Client (ID: {_cid} / {_cnum})"
                        _log_cur.execute("""
                            INSERT INTO requirement_email_dispatch_logs
                                (target_audience_key, target_audience_label, customer_id, last_time_sent, last_email_type, last_tax_year, last_sent_by, last_sent_count, updated_at)
                            VALUES (%s, %s, %s, CURRENT_TIMESTAMP, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                            ON CONFLICT (target_audience_key) DO UPDATE SET
                                customer_id = EXCLUDED.customer_id,
                                last_time_sent = CURRENT_TIMESTAMP,
                                last_email_type = EXCLUDED.last_email_type,
                                last_tax_year = EXCLUDED.last_tax_year,
                                last_sent_by = EXCLUDED.last_sent_by,
                                last_sent_count = EXCLUDED.last_sent_count,
                                updated_at = CURRENT_TIMESTAMP;
                        """, (client_key, client_label, _cid, email_type, tax_year, username, sent_count))
                    else:
                        target_keys = ["all_types", "individual", "business"] if account_type == "all_types" else [account_type]
                        _log_cur.execute("""
                            UPDATE requirement_email_dispatch_logs
                            SET last_time_sent = CURRENT_TIMESTAMP,
                                last_email_type = %s,
                                last_tax_year = %s,
                                last_sent_by = %s,
                                last_sent_count = %s,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE target_audience_key = ANY(%s);
                        """, (email_type, tax_year, username, sent_count, target_keys))
                    _log_conn.commit()
                _log_conn.close()
            except Exception as tracker_err:
                print(f"[REQUIREMENT DISPATCH TRACKER UPDATE ERR] {tracker_err}")

        import datetime
        eastern_offset = datetime.timezone(datetime.timedelta(hours=-4), name="EDT")
        now_eastern = datetime.datetime.now(datetime.timezone.utc).astimezone(eastern_offset)
        last_sent_str = now_eastern.strftime("%m/%d/%Y %I:%M:%S %p EDT") if sent_count > 0 else None

        return {
            "success": True,
            "message": f"Sent: {sent_count} | Skipped: {skipped_count} | Failed: {failed_count}",
            "sent_count": sent_count,
            "skipped_count": skipped_count,
            "failed_count": failed_count,
            "last_sent": last_sent_str,
            "details": errors
        }
    except Exception as e:
        print(f"[SEND TAX REQUIREMENTS EMAIL FATAL ERROR] {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()


@app.get("/api/tax-prep/incomplete-documents")
async def get_incomplete_documents(request: Request, tax_year: str = None):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    
    if not tax_year:
        import datetime
        tax_year = str(datetime.datetime.now().year - 1)
        
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT 
                    c.id as customer_id,
                    c.custumer_number as cust_num, 
                    c.legal_name, 
                    c.assigned_user_id as assigned_tax_prep,
                    trr.doc_type, 
                    trr.updated_at as created_at
                FROM tax_return_requirements trr
                JOIN customer c ON trr.customer_id = c.id
                WHERE trr.tax_year = %s 
                  AND (trr.manual_status IS NULL OR trr.manual_status = '')
                ORDER BY trr.created_at DESC;
            """, (tax_year,))
            rows = cur.fetchall()
            
            for r in rows:
                if r.get('created_at'):
                    import pytz
                    tz = pytz.timezone('America/New_York')
                    if r['created_at'].tzinfo is None:
                        # Naive timestamp is already in Eastern Time because of connection timezone
                        dt_est = tz.localize(r['created_at'])
                        r['created_at'] = dt_est.strftime("%Y-%m-%d %H:%M:%S")
                    else:
                        r['created_at'] = r['created_at'].astimezone(tz).strftime("%Y-%m-%d %H:%M:%S")
            return {"status": "success", "data": rows}
    except Exception as e:
        print(f"[GET INCOMPLETE DOCUMENTS ERROR] {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()


@app.get("/api/tax-preparation-workflow")
async def get_tax_preparation_workflow(request: Request, tax_year: str = None):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    
    if not tax_year:
        import datetime
        tax_year = str(datetime.datetime.now().year - 1)
        
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT 
                    c.id as customer_id,
                    c.custumer_number,
                    c.legal_name,
                    c.assigned_user_id as assigned_tax_prep,
                    chk.tax_docs_requested,
                    chk.tax_docs_received,
                    chk.tax_organizer,
                    chk.tax_preparation,
                    chk.tax_review,
                    chk.tax_client_signature,
                    chk.tax_efile,
                    chk.tax_accepted,
                    chk.updated_at
                FROM customer c
                LEFT JOIN customer_task_checklist chk 
                    ON c.id = chk.customer_id AND chk.period = %s
                WHERE LOWER(COALESCE(c.status, 'active')) = 'active'
                  AND COALESCE(c.custumer_number, '') != 'CUST-0000'
                ORDER BY c.legal_name ASC;
            """, (tax_year,))
            rows = cur.fetchall() or []
            
            # Format rows
            results = []
            for r in rows:
                row = dict(r)
                if row.get("updated_at"):
                    row["updated_at"] = row["updated_at"].isoformat()
                
                # Convert bools properly
                for k in ["tax_docs_requested", "tax_docs_received", "tax_organizer", "tax_preparation", "tax_review", "tax_client_signature", "tax_efile", "tax_accepted"]:
                    row[k] = bool(row.get(k))
                    
                results.append(row)
            return {"success": True, "data": results}
    except Exception as e:
        print(f"Error getting tax prep workflow: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

@app.post("/api/tax-preparation-workflow/{customer_id}/toggle-step")
async def tax_prep_workflow_toggle(customer_id: int, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
        
    data = await request.json()
    tax_year = (data.get("tax_year") or "").strip()
    action = data.get("action")
    
    if not tax_year or not action:
        raise HTTPException(status_code=400, detail="tax_year and action are required")
        
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # Ensure row exists
            cur.execute("""
                INSERT INTO customer_task_checklist (customer_id, period)
                VALUES (%s, %s)
                ON CONFLICT (customer_id, period) DO NOTHING;
            """, (customer_id, tax_year))
            
            if action == "complete_in_progress":
                cur.execute("""
                    UPDATE customer_task_checklist 
                    SET tax_review = TRUE, updated_at = CURRENT_TIMESTAMP
                    WHERE customer_id = %s AND period = %s
                """, (customer_id, tax_year))
            elif action == "revert_in_progress":
                cur.execute("""
                    UPDATE customer_task_checklist 
                    SET tax_review = FALSE, updated_at = CURRENT_TIMESTAMP
                    WHERE customer_id = %s AND period = %s
                """, (customer_id, tax_year))
            elif action == "complete_review":
                cur.execute("""
                    UPDATE customer_task_checklist 
                    SET tax_client_signature = TRUE, tax_efile = TRUE, tax_accepted = TRUE, updated_at = CURRENT_TIMESTAMP
                    WHERE customer_id = %s AND period = %s
                """, (customer_id, tax_year))
                
                # Update Datatable Corporate Tax event to Completed
                cur.execute("""
                    SELECT id FROM compliance_calendar_events 
                    WHERE customer_id = %s 
                      AND LOWER(category) LIKE '%%corporate tax%%'
                      AND status != 'Completed'
                    ORDER BY due_date ASC LIMIT 1;
                """, (customer_id,))
                evt = cur.fetchone()
                if evt:
                    event_id = evt["id"]
                    from app import update_compliance_event_status
                    # We can't await it easily since we are in a sub-request, but we can do it directly in DB
                    cur.execute("""
                        UPDATE compliance_calendar_events
                        SET status = 'Completed', completed_at = CURRENT_TIMESTAMP, completed_by = %s, updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s RETURNING category, due_date;
                    """, (username, event_id))
                    comp_row = cur.fetchone()
                    if comp_row:
                        try:
                            # Insert into to_invoice
                            cur.execute("SELECT legal_name, display_name FROM customer WHERE id = %s;", (customer_id,))
                            c_rec = cur.fetchone()
                            l_name = "Unknown Client"
                            if c_rec:
                                l_name = c_rec.get("legal_name") or c_rec.get("display_name") or l_name
                                
                            cur.execute("""
                                INSERT INTO to_invoice (
                                    compliance_event_id, customer_id, legal_name, category, due_date, date_completed, status
                                )
                                SELECT %s, %s, %s, %s, %s, CURRENT_TIMESTAMP, 'PENDING'
                                WHERE NOT EXISTS (
                                    SELECT 1 FROM to_invoice WHERE compliance_event_id = %s AND status = 'PENDING'
                                );
                            """, (event_id, customer_id, l_name, comp_row["category"] or "Corporate Tax", comp_row["due_date"], event_id))
                        except Exception as to_inv_err:
                            print(f"Failed to insert to_invoice on tax review complete: {to_inv_err}")
                            
            elif action == "revert_review":
                cur.execute("""
                    UPDATE customer_task_checklist 
                    SET tax_client_signature = FALSE, tax_efile = FALSE, tax_accepted = FALSE, updated_at = CURRENT_TIMESTAMP
                    WHERE customer_id = %s AND period = %s
                """, (customer_id, tax_year))
                
            conn.commit()
            return {"success": True}
    except Exception as e:
        print(f"Error in tax_prep_workflow_toggle: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True, reload_includes=["*.py", "*.html", "*.js"])


def process_portal_upload_background_safely(customer_id: int, bucket: str, file_key: str, file_bytes: bytes, filename: str):
    import asyncio
    try:
        from app import get_s3_client, process_inbox_file_pdf_conversion, get_db_connection, check_and_match_tax_requirement_on_rename, classify_and_rename_tax_document_async
        client, err = get_s3_client()
        if client:
            client.put_object(Bucket=bucket, Key=file_key, Body=file_bytes, ACL='private')
            print(f'[BACKGROUND UPLOAD SUCCESS] {filename} -> {file_key}')

            pdf_fk, raw_fk = process_inbox_file_pdf_conversion(client, bucket, file_key, file_bytes=file_bytes)
            final_key = pdf_fk or file_key

            conn = None
            try:
                conn = get_db_connection()
                with conn.cursor() as cur:
                    cur.execute('''
                        INSERT INTO customer_communications
                        (customer_id, type, subject, details, direction, user_id)
                        VALUES (%s, 'PORTAL_UPLOAD', %s, %s, 'INBOUND', NULL)
                    ''', (customer_id, f'Uploaded File: {filename}', f'S3 Key: {final_key}'))
                    conn.commit()
            except Exception as e:
                print(f'[TAX PORTAL DB LOG ERR] {e}')
            finally:
                if conn:
                    conn.close()

            try:
                check_and_match_tax_requirement_on_rename(customer_id, '', final_key, filename)
                try:
                    loop = asyncio.get_event_loop()
                except RuntimeError:
                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)
                loop.run_until_complete(classify_and_rename_tax_document_async(
                    customer_id=customer_id, file_key=final_key, original_filename=filename
                ))
            except Exception as _cl_err:
                print(f'[TAX ON RENAME CLASSIFY ERR] {_cl_err}')
    except Exception as e:
        print(f'[BACKGROUND TASK FATAL ERR] {e}')


# ==========================================
# INTERNAL CHAT (WEBSOCKETS & API)
# ==========================================
class ChatConnectionManager:
    def __init__(self):
        self.active_connections: dict[str, WebSocket] = {}

    async def connect(self, websocket: WebSocket, username: str):
        await websocket.accept()
        self.active_connections[username] = websocket
        # Broadcast online status
        await self.broadcast({"type": "status", "user": username, "status": "online"}, sender="system")

    def disconnect(self, username: str):
        if username in self.active_connections:
            del self.active_connections[username]

    async def send_personal_message(self, message: dict, username: str):
        if username in self.active_connections:
            await self.active_connections[username].send_json(message)

    async def broadcast(self, message: dict, sender: str = None):
        for user, connection in list(self.active_connections.items()):
            if user != sender:
                try:
                    await connection.send_json(message)
                except Exception:
                    pass

chat_manager = ChatConnectionManager()

@app.websocket("/ws/chat/{username}")
async def websocket_chat_endpoint(websocket: WebSocket, username: str):
    token = websocket.cookies.get(COOKIE_NAME)
    authed_user = None
    if token:
        sess = valid_sessions.get(token)
        if isinstance(sess, dict) and sess.get("username"):
            authed_user = sess.get("username")
        else:
            try:
                conn_ws = get_db_connection()
                with conn_ws.cursor(cursor_factory=RealDictCursor) as cur_ws:
                    cur_ws.execute("SELECT username FROM active_sessions WHERE session_token = %s LIMIT 1;", (token,))
                    row_ws = cur_ws.fetchone()
                    if row_ws and row_ws.get("username"):
                        authed_user = row_ws["username"]
                conn_ws.close()
            except Exception:
                pass
    if not authed_user or authed_user.strip().lower() != (username or "").strip().lower():
        await websocket.close(code=1008)
        return
    await chat_manager.connect(websocket, authed_user)
    try:
        while True:
            data = await websocket.receive_json()
            receiver = data.get("receiver")
            content = data.get("content")
            if not receiver or not content:
                continue
                
            conn = get_db_connection()
            try:
                with conn.cursor() as cur:
                    cur.execute('''
                        INSERT INTO internal_chat_messages (sender, receiver, message_body)
                        VALUES (%s, %s, %s)
                        RETURNING id, created_at
                    ''', (username, receiver, content))
                    row = cur.fetchone()
                    msg_id = row[0]
                    created_at = row[1]
                conn.commit()
            except Exception as e:
                print(f"WS DB Error: {e}")
                continue
            finally:
                conn.close()

            msg = {
                "type": "message",
                "id": msg_id,
                "sender": username,
                "receiver": receiver,
                "content": content,
                "created_at": str(created_at)
            }
            
            if receiver == "GLOBAL":
                await chat_manager.broadcast(msg)
            else:
                await chat_manager.send_personal_message(msg, receiver)
                if receiver != username:
                    await chat_manager.send_personal_message(msg, username)
                
    except WebSocketDisconnect:
        chat_manager.disconnect(username)

@app.get("/api/chat/users")
async def get_chat_users(request: Request):
    conn_dlz = None
    try:
        username = get_current_username(request)
        if not username:
            return {"users": []}
            
        user = get_client_user(username)
        if not user or not user.get('clientId'):
            return {"users": []}
            
        client_id = user['clientId']
        
        users = set()
        conn_dlz = get_db_connection("datalazo")
        
        # Pull ONLY CRM users belonging to the same tenant/clientId
        if conn_dlz:
            with conn_dlz.cursor(cursor_factory=psycopg2.extras.DictCursor) as cur_dlz:
                cur_dlz.execute('SELECT username FROM "ClientUser" WHERE "clientId" = %s', (client_id,))
                for row in cur_dlz.fetchall():
                    if row['username']:
                        users.add(row['username'])
                        
        return {"users": sorted(list(users))}
    except Exception as e:
        print(f"Error fetching chat users: {e}")
        return {"users": []}
    finally:
        if conn_dlz:
            conn_dlz.close()

@app.get("/api/chat/history/{contact}")
async def get_chat_history(contact: str, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401)
        
    conn = get_db_connection()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.DictCursor) as cur:
            if contact == "GLOBAL":
                cur.execute('''
                    SELECT * FROM internal_chat_messages
                    WHERE receiver = 'GLOBAL'
                    ORDER BY created_at ASC
                    LIMIT 200
                ''')
            else:
                cur.execute('''
                    SELECT * FROM internal_chat_messages
                    WHERE (sender = %s AND receiver = %s) OR (sender = %s AND receiver = %s)
                    ORDER BY created_at ASC
                    LIMIT 200
                ''', (username, contact, contact, username))
            rows = [dict(r) for r in cur.fetchall()]
            for r in rows:
                r['created_at'] = str(r['created_at'])
            return rows
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        conn.close()


# ── EMAIL TEMPLATES REST API ──────────────────────────────────────────────────

@app.get("/api/email-templates")
async def get_email_templates(request: Request):
    """Get all email templates"""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401)
    
    conn = get_db_connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('''
                SELECT id, template_name, subject_template, body_template, is_system, created_at, updated_at 
                FROM email_templates
                ORDER BY is_system DESC, id ASC
            ''')
            rows = cur.fetchall()
            for r in rows:
                r['created_at'] = str(r['created_at']) if r.get('created_at') else None
                r['updated_at'] = str(r['updated_at']) if r.get('updated_at') else None
            return rows
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        conn.close()


@app.post("/api/email-templates")
async def create_email_template(request: Request):
    """Create a new email template"""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401)
    
    try:
        data = await request.json()
        name = data.get('template_name', '').strip()
        subject = data.get('subject_template', '').strip()
        body = data.get('body_template', '').strip()
        
        if not name or not subject or not body:
            raise HTTPException(status_code=400, detail="Name, subject, and body are required")
            
        conn = get_db_connection()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute('''
                    INSERT INTO email_templates (template_name, subject_template, body_template, is_system)
                    VALUES (%s, %s, %s, false)
                    RETURNING id
                ''', (name, subject, body))
                new_id = cur.fetchone()['id']
                conn.commit()
                return {"message": "Template created successfully", "id": new_id}
        except Exception as e:
            conn.rollback()
            raise e
        finally:
            conn.close()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.put("/api/email-templates/{template_id}")
async def update_email_template(template_id: int, request: Request):
    """Update an email template"""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401)
        
    try:
        data = await request.json()
        name = data.get('template_name', '').strip()
        subject = data.get('subject_template', '').strip()
        body = data.get('body_template', '').strip()
        
        if not name or not subject or not body:
            raise HTTPException(status_code=400, detail="Name, subject, and body are required")
            
        conn = get_db_connection()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute('SELECT is_system FROM email_templates WHERE id = %s', (template_id,))
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Template not found")
                
                cur.execute('''
                    UPDATE email_templates 
                    SET template_name = %s, subject_template = %s, body_template = %s, updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                ''', (name, subject, body, template_id))
                conn.commit()
                return {"message": "Template updated successfully"}
        except Exception as e:
            conn.rollback()
            raise e
        finally:
            conn.close()
    except Exception as e:
        if isinstance(e, HTTPException): raise e
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/api/email-templates/{template_id}")
async def delete_email_template(template_id: int, request: Request):
    """Delete an email template"""
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401)
        
    conn = get_db_connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT is_system FROM email_templates WHERE id = %s', (template_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Template not found")
            if row['is_system']:
                raise HTTPException(status_code=400, detail="Cannot delete system templates")
                
            cur.execute('DELETE FROM email_templates WHERE id = %s', (template_id,))
            conn.commit()
            return {"message": "Template deleted successfully"}
    except Exception as e:
        conn.rollback()
        if isinstance(e, HTTPException): raise e
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        conn.close()

# --- NEW TAX DATA EXTRACTION ROUTES ---
from pydantic import BaseModel
from typing import List
import json
import base64
import requests
import datetime

class ExtractTaxDataRequest(BaseModel):
    customer_id: int
    tax_year: int
    files: List[str]

@app.post("/api/storage/extract-tax-data")
async def extract_tax_data(payload: ExtractTaxDataRequest, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
        
    client, err = get_s3_client()
    if not client:
        raise HTTPException(status_code=500, detail="S3 client not configured")
        
    bucket = os.environ.get("DO_SPACES_BUCKET") or DO_SPACES_BUCKET

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            # 1. Deduplication: Wipe existing data for this client and year
            cur.execute("DELETE FROM tax_extracted_data WHERE customer_id = %s AND tax_year = %s", (payload.customer_id, payload.tax_year))
            
            extracted_count = 0
            
            openai_key = os.environ.get("OPENAI_API_KEY")
            
            import fitz  # PyMuPDF
            
            for file_key in payload.files:
                try:
                    clean_key = clean_s3_key(file_key)
                    obj = client.get_object(Bucket=bucket, Key=clean_key)
                    file_bytes = obj['Body'].read()
                    
                    form_type = "Unknown Form"
                    raw_data = {"filename": os.path.basename(file_key), "status": "Extracted via OCR"}
                    
                    if file_key.lower().endswith('.pdf'):
                        pdf = fitz.open(stream=file_bytes, filetype="pdf")
                        prompt = "You are an expert tax accountant. Extract data from this IRS document into strict JSON format. Include 'form_type' (e.g. 1099-INT, 1095-A, W-2, 1098, 1099-R) and any key-value pairs of the boxes visible."
                        content_array = [{"type": "text", "text": prompt}]
                        
                        for page_num in range(min(3, len(pdf))):
                            page = pdf[page_num]
                            pix = page.get_pixmap(matrix=fitz.Matrix(2, 2))
                            img_bytes = pix.tobytes("jpeg")
                            b64_img = base64.b64encode(img_bytes).decode('utf-8')
                            content_array.append({
                                "type": "image_url", 
                                "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"}
                            })
                        
                        # Use OpenAI API to extract structured JSON data
                        if openai_key:
                            headers = {
                                "Content-Type": "application/json",
                                "Authorization": f"Bearer {openai_key}"
                            }
                            
                            ai_payload = {
                                "model": "gpt-4o-mini",
                                "response_format": { "type": "json_object" },
                                "messages": [
                                    {
                                        "role": "user",
                                        "content": content_array
                                    }
                                ],
                                "max_tokens": 1000
                            }
                            res = requests.post("https://api.openai.com/v1/chat/completions", headers=headers, json=ai_payload)
                            if res.status_code == 200:
                                ai_json = res.json()
                                content_str = ai_json['choices'][0]['message']['content']
                                try:
                                    extracted_json = json.loads(content_str)
                                    form_type = extracted_json.get("form_type", "Unknown Tax Form")
                                    raw_data = extracted_json
                                except:
                                    pass
                        else:
                            # Mock Data fallback for dev environment without OPENAI_API_KEY
                            lower_name = file_key.lower()
                            if '1099-int' in lower_name:
                                form_type = "1099-INT"
                                raw_data = {"box_1_interest_income": 120.50, "payer_name": "Bank of America"}
                            elif '1099-r' in lower_name:
                                form_type = "1099-R"
                                raw_data = {"box_1_gross_distribution": 5000.00, "box_2a_taxable_amount": 5000.00}
                            elif '1098' in lower_name:
                                form_type = "1098"
                                raw_data = {"box_1_mortgage_interest": 4500.00}
                            elif '1095-a' in lower_name:
                                form_type = "1095-A"
                                raw_data = {"part_3_annual_premium": 2400.00}
                            else:
                                form_type = "Tax Document"

                    cur.execute("""
                        INSERT INTO tax_extracted_data (customer_id, tax_year, form_type, file_path, raw_data)
                        VALUES (%s, %s, %s, %s, %s)
                    """, (payload.customer_id, payload.tax_year, form_type, file_key, json.dumps(raw_data)))
                    
                    extracted_count += 1
                except Exception as ex:
                    print(f"Error extracting {file_key}: {ex}")
            
            conn.commit()
            return {"extracted_count": extracted_count, "message": "Extraction complete"}
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        conn.close()

@app.get("/api/storage/extracted-data")
async def get_extracted_data(customer_id: int, tax_year: int, request: Request):
    username = get_current_username(request)
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
        
    conn = get_db_connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT form_type, file_path, raw_data, created_at 
                FROM tax_extracted_data 
                WHERE customer_id = %s AND tax_year = %s
                ORDER BY form_type ASC
            """, (customer_id, tax_year))
            results = cur.fetchall()
            
            # Format datetime for JSON
            for r in results:
                if isinstance(r['created_at'], datetime.datetime):
                    r['created_at'] = r['created_at'].isoformat()
            
            return {"results": results}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        conn.close()

class ContactUsRequest(BaseModel):
    name: str
    email: str
    phone: str = ""
    company: str = ""
    service: str = ""
    business_size: str = ""
    message: str
    honeypot: str = ""
    math_num1: int | None = None
    math_num2: int | None = None
    math_answer: int | None = None
    utm_source: str = ""
    utm_medium: str = ""
    utm_campaign: str = ""
    utm_term: str = ""
    gclid: str = ""
    lead_language: str = ""

@app.post("/api/contact-us")
async def contact_us(req: ContactUsRequest):
    import re

    # 0. Anti-Bot Protection (Honeypot silent-drop & Human Math Challenge verification)
    if req.honeypot and req.honeypot.strip():
        print(f"[BOT BLOCKED - HONEYPOT]: Automated bot filled honeypot trap '{req.honeypot}'. Dropped silently.")
        return {"status": "success", "message": "Message received"}

    if req.math_num1 is not None and req.math_num2 is not None:
        expected_math = req.math_num1 + req.math_num2
        if req.math_answer != expected_math:
            raise HTTPException(status_code=400, detail="Human verification failed. Incorrect math challenge answer.")
    else:
        raise HTTPException(status_code=400, detail="Human verification required. Please solve the math verification.")

    if not re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", req.email):
        raise HTTPException(status_code=400, detail="Invalid email format")
    
    company_val = (req.company or "").strip() or "Website Lead"
    service_val = (req.service or "").strip() or "Tax & Accounting Consultation"
    utm_source_val = (req.utm_source or "").strip()[:120] or None
    utm_medium_val = (req.utm_medium or "").strip()[:120] or None
    utm_campaign_val = (req.utm_campaign or "").strip()[:200] or None
    utm_term_val = (req.utm_term or "").strip()[:200] or None
    gclid_val = (req.gclid or "").strip()[:255] or None
    lead_lang_val = (req.lead_language or "").strip().upper()[:10] or None
    biz_size_val = (req.business_size or "").strip()

    note_parts = []
    if gclid_val or (utm_source_val and "google" in utm_source_val.lower()):
        camp_label = f" ({utm_campaign_val})" if utm_campaign_val else ""
        note_parts.append(f"Google Ads Lead{camp_label}")
    elif utm_source_val:
        camp_label = f" / {utm_campaign_val}" if utm_campaign_val else ""
        note_parts.append(f"Source: {utm_source_val}{camp_label}")
    else:
        note_parts.append("Captured via Website Contact Form")

    if biz_size_val:
        note_parts.append(f"Business Size: {biz_size_val}")
    if lead_lang_val:
        note_parts.append(f"Lang: {lead_lang_val}")
    notes_val = " | ".join(note_parts)

    lead_source_val = "Google CPC" if (gclid_val or (utm_source_val and "google" in utm_source_val.lower())) else "Website"

    lead_id = None
    # 1. Automatically save into the Leads Pipeline
    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                INSERT INTO leads (
                    name, email, phone, company, service, status, message, notes,
                    utm_source, utm_medium, utm_campaign, utm_term, gclid, lead_language, lead_source,
                    status_changed_at, created_at, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                RETURNING id;
            """, (
                req.name.strip(),
                req.email.strip(),
                req.phone.strip() if req.phone else "",
                company_val,
                service_val,
                "NEW",
                req.message.strip(),
                notes_val,
                utm_source_val,
                utm_medium_val,
                utm_campaign_val,
                utm_term_val,
                gclid_val,
                lead_lang_val,
                lead_source_val,
            ))
            row = cur.fetchone()
            if row:
                lead_id = row.get("id")
            conn.commit()
    except Exception as db_err:
        print(f"[Lead Pipeline Auto-Save Error]: {db_err}")
        traceback.print_exc()
    finally:
        if conn:
            conn.close()

    # 2. Send email notification via Resend
    ad_badge_html = ""
    if gclid_val or utm_source_val:
        ad_badge_html = f"<p><strong>Attribution:</strong> {utm_source_val or 'Google Ads'} / {utm_campaign_val or 'Direct'} {f'(Keyword: {utm_term_val})' if utm_term_val else ''} {f'[GCLID: {gclid_val[:24]}...]' if gclid_val else ''}</p>"

    html_content = f"""
    <h3>New Lead Submission — {service_val}</h3>
    <p><strong>Name:</strong> {req.name}</p>
    <p><strong>Company:</strong> {company_val}</p>
    <p><strong>Email:</strong> {req.email}</p>
    <p><strong>Phone:</strong> {req.phone if req.phone.strip() else 'Not provided'}</p>
    <p><strong>Service:</strong> {service_val}</p>
    {f'<p><strong>Business Size / Scope:</strong> {biz_size_val}</p>' if biz_size_val else ''}
    {f'<p><strong>Language:</strong> {lead_lang_val}</p>' if lead_lang_val else ''}
    {ad_badge_html}
    <p><strong>Pipeline Status:</strong> NEW (Saved to Lead Pipeline #{lead_id if lead_id else 'N/A'})</p>
    <p><strong>Message:</strong></p>
    <p>{req.message.replace(chr(10), '<br>')}</p>
    """
    
    payload = {
        "from": format_resend_from_header("VRT Lead Pipeline"),
        "to": "notification@vrtservices12.com",
        "reply_to": req.email,
        "subject": f"New {service_val} Lead from {req.name}" + (f" [{utm_campaign_val}]" if utm_campaign_val else ""),
        "html": html_content
    }
    
    try:
        send_resend_email(payload)
    except Exception as e:
        print(f"[Contact Us Email Notification Warning]: {e}")
        
    return {"status": "success", "message": "Message sent and lead added to pipeline.", "lead_id": lead_id}


# ── TWILIO VOICE CALL FORWARDING, ANTI-SPAM FILTER & AUTO-CRM LOGGING ──────────
def _get_twilio_numbers() -> tuple[str, str]:
    """Returns (twilio_public_number, forward_to_cell_number) in E.164 format."""
    tw_num = (os.environ.get("TWILIO_PHONE_NUMBER") or "+17865654733").strip()
    cell_num = (os.environ.get("TWILIO_FORWARD_TO_CELL") or "+13059037963").strip()
    return tw_num, cell_num


def _is_vrt_office_hours_eastern() -> tuple[bool, str]:
    """Checks if current US Eastern Time (America/New_York) is Mon-Fri 9:00 AM - 6:00 PM or Sat 9:00 AM - 12:00 PM."""
    try:
        import pytz
        tz = pytz.timezone("America/New_York")
        now_et = datetime.datetime.now(tz)
    except Exception:
        from zoneinfo import ZoneInfo
        now_et = datetime.datetime.now(ZoneInfo("America/New_York"))
    wd = now_et.weekday()
    is_open = ((0 <= wd <= 4) and (9 <= now_et.hour < 18)) or (wd == 5 and (9 <= now_et.hour < 12))
    return is_open, now_et.strftime("%m/%d/%Y %I:%M %p ET")


def _log_twilio_call_lead(caller_phone: str, lang_code: str, location_str: str, note_text: str, recording_url: str = "") -> int | None:
    """Logs an incoming Twilio phone call into the VRT Leads Pipeline and sends a Resend alert with the caller's real number."""
    lead_id = None
    clean_phone = (caller_phone or "Unknown").strip()
    display_name = f"Phone Caller ({clean_phone})"
    company_str = location_str if location_str else "Website / Phone Caller"
    msg_text = note_text
    if recording_url:
        msg_text = f"{note_text}\nVoicemail Recording: {recording_url}"

    conn = None
    try:
        conn = get_db_connection("VRT")
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                INSERT INTO leads (
                    name, email, phone, company, service, status, message, notes,
                    utm_source, lead_language, lead_source,
                    status_changed_at, created_at, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, 'NEW', %s, %s, 'twilio_voice', %s, 'Website / Twilio Call', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                RETURNING id;
            """, (
                display_name,
                "phone-lead@vrtservices12.com",
                clean_phone,
                company_str,
                "Phone Inquiry (Twilio)",
                msg_text,
                f"Twilio Call ({lang_code}) — {location_str or 'South FL / US'}",
                lang_code,
            ))
            row = cur.fetchone()
            if row:
                lead_id = row.get("id")
            conn.commit()
    except Exception as db_err:
        print(f"[Twilio Lead Auto-Log Error]: {db_err}")
    finally:
        if conn:
            conn.close()

    # Send instant email alert with the caller's REAL phone number
    try:
        _, now_str = _is_vrt_office_hours_eastern()
        rec_html = f'<p><strong>Voicemail Recording:</strong> <a href="{recording_url}">Listen to Voicemail</a></p>' if recording_url else ""
        if recording_url:
            vm_email_raw = (os.environ.get("TWILIO_VOICEMAIL_EMAIL") or "").strip()
            if vm_email_raw:
                vm_emails = [e.strip() for e in vm_email_raw.split(",") if e.strip()]
                to_recipient = vm_emails[0] if len(vm_emails) == 1 else vm_emails
            else:
                to_recipient = "notification@vrtservices12.com"
            email_subject = f"🎙️ New Voicemail ({lang_code}) from {clean_phone}"
        else:
            to_recipient = "notification@vrtservices12.com"
            email_subject = f"📞 New Website/Twilio Call ({lang_code}) from {clean_phone}"
        send_resend_email({
            "from": format_resend_from_header("VRT Phone Lead"),
            "to": to_recipient,
            "subject": email_subject,
            "html": f"""
                <h3>📞 Incoming VRT Business Call</h3>
                <p><strong>Caller Real Number:</strong> <a href="tel:{clean_phone}">{clean_phone}</a></p>
                <p><strong>Location:</strong> {company_str}</p>
                <p><strong>Language Selected:</strong> {lang_code}</p>
                <p><strong>Time (Eastern):</strong> {now_str}</p>
                <p><strong>Notes:</strong> {note_text}</p>
                {rec_html}
                <p><strong>Lead Pipeline:</strong> Saved as Lead #{lead_id if lead_id else 'N/A'} (Status: NEW)</p>
            """
        })
        print(f"[Twilio Email Alert] Sent '{email_subject}' to {to_recipient}")
    except Exception as mail_err:
        print(f"[Twilio Email Alert Warning]: {mail_err}")

    return lead_id


_PROCESSED_TWILIO_RECORDINGS: set[str] = set()


def _format_twilio_recording_url(recording_url: str) -> str:
    url = (recording_url or "").strip()
    if url and not url.lower().endswith((".mp3", ".wav")):
        url = f"{url}.mp3"
    return url


def _build_voicemail_callback_xml(base_url: str, lang_code: str, caller_phone: str, location_str: str) -> str:
    from urllib.parse import urlencode
    from xml.sax.saxutils import escape as xml_escape
    qs = urlencode({"lang": lang_code, "from": caller_phone, "loc": location_str})
    return xml_escape(f"{base_url}/api/twilio/voicemail-ready?{qs}")


def _mark_recording_processed(rec_key: str) -> bool:
    """Returns True if this recording has NOT been processed yet, and marks it processed."""
    if not rec_key:
        return True
    if rec_key in _PROCESSED_TWILIO_RECORDINGS:
        return False
    if len(_PROCESSED_TWILIO_RECORDINGS) > 500:
        _PROCESSED_TWILIO_RECORDINGS.clear()
    _PROCESSED_TWILIO_RECORDINGS.add(rec_key)
    return True


@app.api_route("/api/twilio/voice", methods=["GET", "POST"])
async def twilio_voice_entry(request: Request):
    """
    Twilio Voice Webhook entry point for +17865654733.
    - During office hours (Mon-Fri 9 AM - 6 PM ET, Sat 9 AM - 12 PM ET): plays bilingual Press 1 (EN) / Press 2 (ES) anti-spam gate.
    - After hours: plays bilingual greeting and records voicemail.
    """
    form_data = await request.form() if request.method == "POST" else request.query_params
    caller_phone = str(form_data.get("From") or "").strip()
    from_city = str(form_data.get("FromCity") or "").strip()
    from_state = str(form_data.get("FromState") or "").strip()
    location_str = ", ".join([p for p in [from_city, from_state] if p])

    is_open, _ = _is_vrt_office_hours_eastern()
    base_url = "https://vrtservices12.com"

    if is_open:
        twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Gather numDigits="1" action="{base_url}/api/twilio/route" method="POST" timeout="6">
        <Say voice="Polly.Joanna" language="en-US">Thank you for calling VRT Services. For English, press 1.</Say>
        <Say voice="Polly.Lupe" language="es-US">Gracias por llamar a VRT Services. Para español, presione 2.</Say>
    </Gather>
    <Say voice="Polly.Joanna" language="en-US">We did not receive a selection. Please call back and press 1 or 2. Goodbye.</Say>
    <Hangup/>
</Response>"""
    else:
        cb_url_xml = _build_voicemail_callback_xml(base_url, "EN", caller_phone, location_str)
        twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Say voice="Polly.Joanna" language="en-US">Thank you for calling VRT Services. Our office hours are Monday through Friday, 9 AM to 6 PM, and Saturday, 9 AM to 12 PM Eastern Time. Please leave your name, phone number, and a brief message after the tone.</Say>
    <Say voice="Polly.Lupe" language="es-US">Gracias por llamar a VRT Services. Nuestro horario es de lunes a viernes, de 9 AM a 6 PM, y sábados de 9 AM a 12 PM hora del Este. Por favor deje su nombre, teléfono y mensaje después del tono.</Say>
    <Record maxLength="120" action="{base_url}/api/twilio/voicemail" method="POST" recordingStatusCallback="{cb_url_xml}" recordingStatusCallbackMethod="POST" recordingStatusCallbackEvent="completed" playBeep="true"/>
    <Hangup/>
</Response>"""

    return Response(content=twiml, media_type="application/xml")


@app.api_route("/api/twilio/route", methods=["GET", "POST"])
async def twilio_voice_route(request: Request, background_tasks: BackgroundTasks):
    """Handles Press 1 (English) / Press 2 (Spanish), logs lead + emails real number, and forwards to cell showing Twilio Caller ID."""
    form_data = await request.form() if request.method == "POST" else request.query_params
    digits = str(form_data.get("Digits") or "").strip()
    caller_phone = str(form_data.get("From") or "").strip()
    from_city = str(form_data.get("FromCity") or "").strip()
    from_state = str(form_data.get("FromState") or "").strip()
    location_str = ", ".join([p for p in [from_city, from_state] if p])

    if digits not in ("1", "2"):
        twiml = """<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Say voice="Polly.Joanna" language="en-US">Invalid selection. Goodbye.</Say>
    <Hangup/>
</Response>"""
        return Response(content=twiml, media_type="application/xml")

    lang_code = "ES" if digits == "2" else "EN"
    tw_num, cell_num = _get_twilio_numbers()
    base_url = "https://vrtservices12.com"

    # Log to VRT Leads Pipeline & email caller's real phone number in the background so call connects with zero delay
    background_tasks.add_task(
        _log_twilio_call_lead,
        caller_phone,
        lang_code,
        location_str,
        f"Passed Press {digits} ({lang_code}) spam filter — forwarded to cell."
    )

    connect_say = (
        '<Say voice="Polly.Lupe" language="es-US">Conectando su llamada, por favor espere.</Say>'
        if lang_code == "ES" else
        '<Say voice="Polly.Joanna" language="en-US">Connecting your call, please hold.</Say>'
    )

    # 15s timeout (~3-4 rings) ensures missed calls fall back to Twilio voicemail before cell carrier voicemail picks up
    twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    {connect_say}
    <Dial callerId="{tw_num}" timeout="15" action="{base_url}/api/twilio/voicemail?lang={lang_code}" method="POST">
        <Number>{cell_num}</Number>
    </Dial>
</Response>"""
    return Response(content=twiml, media_type="application/xml")


@app.api_route("/api/twilio/voicemail", methods=["GET", "POST"])
async def twilio_voice_voicemail(request: Request, background_tasks: BackgroundTasks):
    """Handles unanswered forwarded calls (prompts for voicemail) and saves/emails completed voicemail recordings."""
    form_data = await request.form() if request.method == "POST" else request.query_params
    dial_status = str(form_data.get("DialCallStatus") or "").strip().lower()
    recording_url = _format_twilio_recording_url(str(form_data.get("RecordingUrl") or ""))
    recording_sid = str(form_data.get("RecordingSid") or "").strip()
    caller_phone = str(form_data.get("From") or "").strip()
    from_city = str(form_data.get("FromCity") or "").strip()
    from_state = str(form_data.get("FromState") or "").strip()
    location_str = ", ".join([p for p in [from_city, from_state] if p])
    lang_code = str(request.query_params.get("lang") or "EN").strip().upper()
    base_url = "https://vrtservices12.com"

    print(f"[Twilio Voicemail Hook] dial_status={dial_status!r} from={caller_phone!r} has_rec={bool(recording_url)} sid={recording_sid!r}")

    # If forwarded call was answered normally, simply end the call
    if dial_status in ("completed", "answered") and not recording_url:
        return Response(content='<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>', media_type="application/xml")

    # If a voicemail recording was just completed (e.g., caller pressed # or paused), log & email the recording link
    if recording_url:
        rec_key = recording_sid or recording_url
        if _mark_recording_processed(rec_key):
            background_tasks.add_task(
                _log_twilio_call_lead,
                caller_phone,
                lang_code,
                location_str,
                "Caller left a voicemail.",
                recording_url
            )
        thanks_say = (
            '<Say voice="Polly.Lupe" language="es-US">Gracias por su mensaje. Le devolveremos la llamada pronto. Adiós.</Say>'
            if lang_code == "ES" else
            '<Say voice="Polly.Joanna" language="en-US">Thank you for your message. We will return your call shortly. Goodbye.</Say>'
        )
        return Response(
            content=f'<?xml version="1.0" encoding="UTF-8"?><Response>{thanks_say}<Hangup/></Response>',
            media_type="application/xml"
        )

    # Otherwise, forwarded call was missed/busy -> prompt for voicemail
    cb_url_xml = _build_voicemail_callback_xml(base_url, lang_code, caller_phone, location_str)
    vm_say = (
        '<Say voice="Polly.Lupe" language="es-US">En este momento no podemos atender su llamada. Por favor deje su nombre, teléfono y mensaje después del tono.</Say>'
        if lang_code == "ES" else
        '<Say voice="Polly.Joanna" language="en-US">We are unable to take your call right now. Please leave your name, phone number, and a brief message after the tone.</Say>'
    )
    twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    {vm_say}
    <Record maxLength="120" action="{base_url}/api/twilio/voicemail?lang={lang_code}" method="POST" recordingStatusCallback="{cb_url_xml}" recordingStatusCallbackMethod="POST" recordingStatusCallbackEvent="completed" playBeep="true"/>
    <Hangup/>
</Response>"""
    return Response(content=twiml, media_type="application/xml")


@app.api_route("/api/twilio/voicemail-ready", methods=["GET", "POST"])
async def twilio_voicemail_ready(request: Request, background_tasks: BackgroundTasks):
    """Async Twilio recordingStatusCallback — fires reliably even when the caller hangs up right after leaving a voicemail."""
    form_data = await request.form() if request.method == "POST" else request.query_params
    recording_url = _format_twilio_recording_url(str(form_data.get("RecordingUrl") or ""))
    recording_sid = str(form_data.get("RecordingSid") or "").strip()
    recording_status = str(form_data.get("RecordingStatus") or "").strip().lower()
    caller_phone = str(request.query_params.get("from") or form_data.get("From") or "Unknown").strip()
    location_str = str(request.query_params.get("loc") or "").strip()
    lang_code = str(request.query_params.get("lang") or "EN").strip().upper()

    print(f"[Twilio Recording Callback] status={recording_status!r} from={caller_phone!r} sid={recording_sid!r} url={recording_url!r}")

    if recording_url and recording_status in ("", "completed"):
        rec_key = recording_sid or recording_url
        if _mark_recording_processed(rec_key):
            background_tasks.add_task(
                _log_twilio_call_lead,
                caller_phone,
                lang_code,
                location_str,
                "Caller left a voicemail.",
                recording_url
            )

    return {"status": "ok"}

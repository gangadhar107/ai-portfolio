"""
Everything that decides who gets in: login, sessions, rate limits, and the checks and
headers applied to every request.

There is one account, the owner's. Every private route calls is_logged_in();
tests/test_security.py fails if a new route is added without it.
"""

import hashlib
import hmac
import os
import re
import secrets
import smtplib
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from email.mime.text import MIMEText
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from dotenv import load_dotenv
from fastapi import Request
from fastapi.responses import PlainTextResponse, RedirectResponse

from database import get_cursor

load_dotenv()

SESSION_SECRET_KEY = os.getenv("SESSION_SECRET_KEY", "")
if not SESSION_SECRET_KEY:
    raise RuntimeError(
        "SESSION_SECRET_KEY is not set. "
        "Generate one with: python -c \"import secrets; print(secrets.token_hex(32))\" "
        "and add it to your .env file."
    )

# An Argon2 hash made by set_password.py. Without one, nobody can log in.
PASSWORD_HASH = os.getenv("DASHBOARD_PASSWORD_HASH", "").strip()

SESSION_SECONDS = 12 * 3600
OWNER_COOKIE_MAX_AGE = 400 * 24 * 3600  # the longest browsers allow
MAX_LOGIN_FAILURES = 5
LOGIN_WINDOW_MINUTES = 15
MAX_REQUESTS_PER_MINUTE = 300
MAX_BODY_BYTES = 1_000_000
PRIVATE_PATHS = ("/admin", "/dashboard", "/visitors", "/insights", "/generate-ref")


# ─── About the request ───

def get_client_ip(request: Request) -> str:
    # Vercel overwrites X-Forwarded-For, so visitors can't choose their own value there.
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def is_https(request: Request) -> bool:
    return request.headers.get("x-forwarded-proto", request.url.scheme) == "https"


# ─── Rate limits (in this server's memory) ───

RATE_LIMIT_WINDOW = timedelta(seconds=60)
rate_limit_store: dict[tuple[str, str], list[datetime]] = {}


def is_rate_limited(ip: str, what: str, limit: int) -> bool:
    """True once this IP has done this more than `limit` times in the last minute."""
    now = datetime.now()
    window_start = now - RATE_LIMIT_WINDOW
    if len(rate_limit_store) > 10_000:
        for key in [k for k, times in rate_limit_store.items() if times[-1] < window_start]:
            del rate_limit_store[key]
    times = [t for t in rate_limit_store.get((ip, what), []) if t >= window_start]
    limited = len(times) >= limit
    if not limited:
        times.append(now)
    rate_limit_store[(ip, what)] = times
    return limited


# ─── Password and session ───

def check_password(password: str) -> bool:
    try:
        return bool(PASSWORD_HASH) and PasswordHasher().verify(PASSWORD_HASH, password)
    except InvalidHashError:
        print("[Security] DASHBOARD_PASSWORD_HASH isn't a valid Argon2 hash. Run set_password.py.")
        return False
    except VerificationError:
        return False


def _sign_session(expires: str) -> str:
    # The password hash is part of the signature, so changing the password ends every session.
    message = f"session|{expires}|{PASSWORD_HASH}"
    return hmac.new(SESSION_SECRET_KEY.encode(), message.encode(), hashlib.sha256).hexdigest()


def make_session() -> str:
    expires = str(int(time.time()) + SESSION_SECONDS)
    return f"{expires}.{_sign_session(expires)}"


def is_logged_in(request: Request) -> bool:
    expires, _, signature = request.cookies.get("auth", "").partition(".")
    if not PASSWORD_HASH or not hmac.compare_digest(signature.encode(), _sign_session(expires).encode()):
        return False
    return int(expires) > time.time()


def set_session_cookie(response, request: Request):
    response.set_cookie("auth", make_session(), max_age=SESSION_SECONDS,
                        httponly=True, samesite="strict", secure=is_https(request))


def set_owner_cookie(response, request: Request):
    """
    Stop tracking this browser. Gives no access to anything. Lax, not strict, so the
    cookie is also sent when the owner arrives from an email or LinkedIn link.
    """
    response.set_cookie("portfolio_owner", "true", max_age=OWNER_COOKIE_MAX_AGE,
                        httponly=True, samesite="lax", secure=is_https(request))


# ─── Login attempts ───

def _caller(request: Request) -> str:
    """Stand-in for the caller's IP address, so the address itself isn't stored."""
    return hmac.new(SESSION_SECRET_KEY.encode(), get_client_ip(request).encode(), hashlib.sha256).hexdigest()


def start_login(request: Request) -> tuple[int | None, bool]:
    """Record an attempt before checking the password. Returns (attempt id, blocked)."""
    caller = _caller(request)
    try:
        with get_cursor() as cur:
            # One attempt at a time per caller, so parallel guesses can't slip past the count.
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (caller,))
            cur.execute("DELETE FROM login_attempts WHERE attempted_at < NOW() - INTERVAL '90 days'")
            cur.execute(
                """
                SELECT COUNT(*) FILTER (WHERE outcome = 'failed') AS failed,
                       COUNT(*) FILTER (WHERE outcome = 'blocked') AS blocked
                FROM login_attempts
                WHERE caller = %(caller)s
                  AND attempted_at > NOW() - make_interval(mins => %(window)s)
                  AND id > COALESCE((SELECT MAX(id) FROM login_attempts
                                     WHERE caller = %(caller)s AND outcome = 'success'), 0)
                """,
                {"caller": caller, "window": LOGIN_WINDOW_MINUTES},
            )
            recent = cur.fetchone()
            blocked = recent["failed"] >= MAX_LOGIN_FAILURES
            cur.execute(
                """
                INSERT INTO login_attempts (caller, outcome, country, user_agent)
                VALUES (%s, %s, %s, %s) RETURNING id
                """,
                (
                    caller,
                    "blocked" if blocked else "failed",
                    request.headers.get("x-vercel-ip-country", "")[:2] or None,
                    request.headers.get("user-agent", "")[:200],
                ),
            )
            attempt_id = cur.fetchone()["id"]
    except Exception as e:
        # A database problem shouldn't lock the owner out, so fall back to this server's memory.
        print(f"[Security] login_attempts unavailable: {type(e).__name__}: {e}")
        return None, is_rate_limited(get_client_ip(request), "login", MAX_LOGIN_FAILURES)

    if blocked and recent["blocked"] == 0:
        _alert("Repeated wrong passwords on your portfolio admin",
               f"Someone entered {MAX_LOGIN_FAILURES} wrong passwords and is blocked for now.", request)
    return attempt_id, blocked


def finish_login(request: Request, attempt_id: int | None):
    """Mark an attempt as successful, with an alert if it came from a new network."""
    rate_limit_store.pop((get_client_ip(request), "login"), None)
    if attempt_id is None:
        return
    try:
        with get_cursor() as cur:
            cur.execute(
                "SELECT 1 FROM login_attempts WHERE caller = %s AND outcome = 'success' LIMIT 1",
                (_caller(request),),
            )
            known = cur.fetchone() is not None
            cur.execute("UPDATE login_attempts SET outcome = 'success' WHERE id = %s", (attempt_id,))
    except Exception as e:
        print(f"[Security] could not record login: {type(e).__name__}: {e}")
        return
    if not known:
        _alert("New login to your portfolio admin",
               "Someone logged in from a network not seen in the last 90 days. If it wasn't you, "
               "run set_password.py and change DASHBOARD_PASSWORD_HASH. That ends every session.", request)


def recent_logins(limit: int = 10) -> list[dict]:
    with get_cursor() as cur:
        cur.execute(
            "SELECT outcome, country, user_agent, attempted_at FROM login_attempts ORDER BY id DESC LIMIT %s",
            (limit,),
        )
        return cur.fetchall()


def _alert(subject: str, body: str, request: Request):
    country = request.headers.get("x-vercel-ip-country", "unknown")
    browser = request.headers.get("user-agent", "unknown")[:200]
    print(f"[Security] ALERT: {subject}")
    send_owner_email(subject, f"{body}\n\nCountry: {country}\nBrowser: {browser}\n")


def send_owner_email(subject: str, body: str):
    """Email the owner. Does nothing if email isn't set up."""
    address = os.getenv("NOTIFICATION_EMAIL", "")
    password = os.getenv("NOTIFICATION_EMAIL_PASSWORD", "")
    if not address or not password:
        print("[Notification] email not configured, skipping")
        return
    try:
        msg = MIMEText(body)
        msg["Subject"] = re.sub(r"[\r\n]+", " ", subject)
        msg["From"] = msg["To"] = address
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=10) as server:
            server.login(address, password)
            server.send_message(msg)
    except Exception as e:
        print(f"[Notification] Failed to send email: {type(e).__name__}")


# ─── Every request ───

def _is_cross_site(request: Request) -> bool:
    """True if a browser says another website sent this request."""
    origin = request.headers.get("origin")
    if origin:
        return urlsplit(origin).netloc != request.headers.get("host")
    return request.headers.get("sec-fetch-site", "none") not in {"same-origin", "none"}


def _refuse(request: Request) -> PlainTextResponse | None:
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        if _is_cross_site(request):
            return PlainTextResponse("Request from another site refused", 403)
        length = request.headers.get("content-length", "")
        if "transfer-encoding" in request.headers or (length and not length.isdigit()):
            return PlainTextResponse("Content-Length required", 411)
        if int(length or 0) > MAX_BODY_BYTES:
            return PlainTextResponse("Request too large", 413)
    if not request.url.path.startswith("/static/") and is_rate_limited(
        get_client_ip(request), "request", MAX_REQUESTS_PER_MINUTE
    ):
        return PlainTextResponse("Too many requests", 429, headers={"Retry-After": "60"})
    return None


def _content_security_policy(nonce: str) -> str:
    # Scripts run only from this site, Google Analytics, or tags carrying this response's nonce.
    google = "https://*.google-analytics.com https://*.analytics.google.com https://*.googletagmanager.com"
    return "; ".join([
        "default-src 'self'",
        f"script-src 'self' 'nonce-{nonce}' https://www.googletagmanager.com",
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "font-src https://fonts.gstatic.com",
        f"img-src 'self' data: {google}",
        f"connect-src 'self' {google}",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ])


async def protect(request: Request, call_next: Callable):
    if request.headers.get("x-forwarded-proto") == "http":
        return RedirectResponse(request.url.replace(scheme="https"), status_code=308)

    request.state.csp_nonce = secrets.token_urlsafe(16)
    response = _refuse(request) or await call_next(request)

    response.headers["Content-Security-Policy"] = _content_security_policy(request.state.csp_nonce)
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if is_https(request):
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    if request.url.path.startswith(PRIVATE_PATHS):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Robots-Tag"] = "noindex"
    return response

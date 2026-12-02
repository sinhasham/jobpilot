"""Security helpers: anonymous sessions, rate limiting, spend cap, headers, origin checks."""
import hashlib
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import date
from urllib.parse import urlparse

from fastapi import HTTPException, Request, Response

COOKIE_NAME = "jp_session"
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")  # token_urlsafe(32) is 43 chars
SESSION_DAYS = 30
MAX_BODY_BYTES = 8 * 1024

TRUST_PROXY = os.getenv("TRUST_PROXY") == "1"
COOKIE_SECURE = os.getenv("COOKIE_SECURE") == "1"
DAILY_CHAT_LIMIT = int(os.getenv("DAILY_CHAT_LIMIT", "300"))
ALLOWED_HOSTS = [h.strip() for h in os.getenv("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]
ALLOWED_ORIGINS = {o.strip() for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()}


# ---------------- request info ----------------
def client_ip(request: Request) -> str:
    """Only trust X-Forwarded-For when explicitly told we're behind a proxy (it is spoofable otherwise)."""
    if TRUST_PROXY:
        xff = request.headers.get("x-forwarded-for")
        if xff:
            return xff.split(",")[-1].strip()  # the entry appended by our own proxy
    return request.client.host if request.client else "unknown"


def is_https(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    return TRUST_PROXY and request.headers.get("x-forwarded-proto") == "https"


# ---------------- sessions ----------------
def user_id_for(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:32]


def get_session(request: Request, response: Response) -> str:
    """Return the server-derived user id. The client never chooses it, so it can't impersonate others."""
    token = request.cookies.get(COOKIE_NAME, "")
    if not TOKEN_RE.match(token):
        token = secrets.token_urlsafe(32)
        response.set_cookie(
            COOKIE_NAME,
            token,
            max_age=SESSION_DAYS * 86400,
            httponly=True,
            samesite="lax",
            secure=COOKIE_SECURE or is_https(request),
            path="/",
        )
    return user_id_for(token)


# ---------------- rate limiting ----------------
class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, limit: int, window: int) -> int:
        """Return 0 if allowed, else seconds until the caller may retry."""
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] > window:
                q.popleft()
            if len(q) >= limit:
                return int(window - (now - q[0])) + 1
            q.append(now)
            if len(self._hits) > 20000:  # keep memory bounded
                for k in [k for k, v in self._hits.items() if not v or now - v[-1] > 3600]:
                    del self._hits[k]
            return 0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()


def enforce(request: Request, user_id: str, scope: str, per_user: int, per_ip: int, window: int = 60) -> None:
    ip = client_ip(request)
    for key, limit in ((f"{scope}:ip:{ip}", per_ip), (f"{scope}:user:{user_id}", per_user)):
        retry = limiter.check(key, limit, window)
        if retry:
            raise HTTPException(429, "Too many requests. Please slow down.", headers={"Retry-After": str(retry)})


_budget = {"day": None, "n": 0}
_budget_lock = threading.Lock()


def spend_daily_budget() -> None:
    """Hard cap on LLM-backed requests per day, so a flood can't run up your API bill."""
    today = date.today()
    with _budget_lock:
        if _budget["day"] != today:
            _budget["day"], _budget["n"] = today, 0
        if _budget["n"] >= DAILY_CHAT_LIMIT:
            raise HTTPException(429, "Daily demo limit reached. Please try again tomorrow.")
        _budget["n"] += 1


def reset_budget() -> None:
    with _budget_lock:
        _budget["day"], _budget["n"] = None, 0


# ---------------- origin / CSRF ----------------
def origin_allowed(request: Request) -> bool:
    origin = request.headers.get("origin")
    if origin is None:
        return True  # non-browser client (curl etc.); browsers always send Origin on POST
    if origin in ALLOWED_ORIGINS:
        return True
    return urlparse(origin).netloc == request.headers.get("host", "")


# ---------------- headers ----------------
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


def add_security_headers(request: Request, response: Response) -> None:
    h = response.headers
    h["X-Content-Type-Options"] = "nosniff"
    h["X-Frame-Options"] = "DENY"
    h["Referrer-Policy"] = "no-referrer"
    h["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    h["Cross-Origin-Opener-Policy"] = "same-origin"
    h["Cross-Origin-Resource-Policy"] = "same-origin"
    if not request.url.path.startswith("/docs"):  # Swagger UI needs CDN scripts (only when ENABLE_DOCS=1)
        h["Content-Security-Policy"] = CSP
    if not request.url.path.startswith("/static"):
        h["Cache-Control"] = "no-store"
    if is_https(request):
        h["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

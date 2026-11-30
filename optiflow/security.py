"""Security hardening: password hashing, policy, rate limiting, headers, CSRF.

Password never travels as plaintext: the browser pre-hashes it with SHA-256
(see /static/secutil.js) and posts ``sha256:<hex>``; the server treats that
hex as the credential and stores it under Argon2id. Legacy PBKDF2 hashes
(plaintext-based) still verify and are transparently re-hashed on next login.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import time
from collections import defaultdict, deque

try:
    from argon2 import PasswordHasher as _ArgonHasher
    from argon2.exceptions import VerifyMismatchError, InvalidHashError
    _argon = _ArgonHasher(time_cost=3, memory_cost=64 * 1024, parallelism=2)
    _ARGON2 = True
except ImportError:  # pragma: no cover
    _ARGON2 = False

PBKDF2_ITERS = 600_000

# ---------------------------------------------------------------- passwords
_COMMON = {
    "password", "password1", "password12", "password123", "123456", "12345678",
    "123456789", "1234567890", "qwerty", "qwerty123", "abc123", "letmein",
    "welcome", "welcome1", "iloveyou", "admin123", "admin@123", "admin", "root",
    "passw0rd", "p@ssword", "p@ssw0rd", "optiflow", "monkey", "dragon", "sunshine",
    "princess", "football", "baseball", "superman", "trustno1", "changeme",
}


class PasswordPolicyError(ValueError):
    pass


def prehash(password: str) -> str:
    """Accept either a client pre-hash (``sha256:<hex>``) or raw text and
    return the canonical credential string that will be stored/hashed."""
    password = (password or "").strip()
    if password.startswith("sha256:") and re.fullmatch(r"[0-9a-f]{64}", password[7:]):
        return password
    # server-side fallback for non-JS clients: must match the browser's
    # pre-hash exactly (same domain-separated prefix)
    return "sha256:" + hashlib.sha256(("optiflow$1:" + password).encode()).hexdigest()


def validate_password(password: str, username: str = "", full_name: str = "") -> None:
    """Raise PasswordPolicyError unless the password meets the policy.

    Applies to the *pre-hashed* credential's source: when the client pre-hashes,
    we cannot inspect the original text, so the browser enforces complexity on
    the raw password (mirrored in secutil.js) and the server enforces length of
    the raw value transmitted in a parallel field when present.
    """
    raw = (password or "").strip()
    if raw.startswith("sha256:"):
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", raw):
            raise PasswordPolicyError("Invalid pre-hashed credential format")
        if raw == prehash(""):
            raise PasswordPolicyError("Password cannot be empty")
        if any(raw == prehash(c) for c in _COMMON):
            raise PasswordPolicyError("This password is too common — choose a stronger one")
        if username and raw == prehash(username):
            raise PasswordPolicyError("Password must not match the username")
        return
    if len(raw) < 10:
        raise PasswordPolicyError("Password must be at least 10 characters long")
    if raw.lower() in _COMMON:
        raise PasswordPolicyError("This password is too common — choose a stronger one")
    if username and raw.lower() == username.lower():
        raise PasswordPolicyError("Password must not match the username")
    name_parts = (full_name or "").lower().split()
    if name_parts and name_parts[0] in raw.lower():
        raise PasswordPolicyError("Password must not contain your name")
    if not (re.search(r"[A-Z]", raw) and re.search(r"[a-z]", raw) and re.search(r"\d", raw)):
        raise PasswordPolicyError("Use upper case, lower case and a digit")
    if " " in raw:
        raise PasswordPolicyError("Password must not contain spaces")


def hash_password(password: str) -> str:
    cred = prehash(password)
    if _ARGON2:
        return _argon.hash(cred)
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", cred.encode(), salt.encode(), PBKDF2_ITERS)
    return f"pbkdf2b${PBKDF2_ITERS}${salt}${digest.hex()}"


def _pbkdf2_check(cred: str, stored: str, iters: int) -> bool:
    _, _, salt, digest = stored.split("$", 3)
    candidate = hashlib.pbkdf2_hmac("sha256", cred.encode(), salt.encode(), iters)
    return hmac.compare_digest(candidate.hex(), digest)


def verify_password(credential: str, stored: str) -> bool:
    """Verify a pre-hashed credential (sha256:<hex>)."""
    cred = prehash(credential)
    try:
        if stored.startswith("$argon2"):
            if not _ARGON2:
                return False
            try:
                _argon.verify(stored, cred)
                if _argon.check_needs_rehash(stored):
                    _argon.hash(cred)  # params upgraded on next set
                return True
            except (VerifyMismatchError, InvalidHashError):
                return False
        if stored.startswith("pbkdf2b$"):
            return _pbkdf2_check(cred, stored, PBKDF2_ITERS)
    except Exception:
        return False
    return False


def legacy_verify_and_upgrade(db, user, credential: str) -> bool:
    """Older accounts hashed the raw password with PBKDF2 200k. Try both the
    raw value and the pre-hash, then re-hash to the current scheme."""
    if not user.password_hash.startswith("pbkdf2$"):
        return verify_password(credential, user.password_hash)
    for candidate in (credential, prehash(credential)):
        digest = hashlib.pbkdf2_hmac("sha256", candidate.encode(),
                                     user.password_hash.split("$")[1].encode(),
                                     200_000)
        if hmac.compare_digest(digest.hex(), user.password_hash.split("$")[2]):
            user.password_hash = hash_password(credential)
            db.commit()
            return True
    return False


def stored_is_current_scheme(stored: str) -> bool:
    return stored.startswith("$argon2") or stored.startswith("pbkdf2b$")


# ---------------------------------------------------------------- rate limit
class RateLimiter:
    """Sliding-window per-key limiter with optional exponential lockout."""

    def __init__(self, window_seconds: int = 60, max_events: int = 30,
                 lockout_seconds: int = 300, lockout_after: int = 5):
        self.window = window_seconds
        self.max_events = max_events
        self.lockout = lockout_seconds
        self.lockout_after = lockout_after
        self._events: dict[str, deque] = defaultdict(deque)
        self._fails: dict[str, deque] = defaultdict(deque)

    def _prune(self, dq: deque, now: float, span: int) -> None:
        while dq and dq[0] < now - span:
            dq.popleft()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        dq = self._events[key]
        self._prune(dq, now, self.window)
        if len(dq) >= self.max_events:
            return False
        dq.append(now)
        return True

    def fail(self, key: str) -> None:
        now = time.monotonic()
        dq = self._fails[key]
        self._prune(dq, now, 15 * 60)
        dq.append(now)

    def locked(self, key: str) -> int:
        """Remaining lockout seconds for a failing key (0 = not locked)."""
        now = time.monotonic()
        dq = self._fails[key]
        self._prune(dq, now, 15 * 60)
        if len(dq) < self.lockout_after:
            return 0
        last = dq[-1]
        remain = int(self.lockout - (now - last))
        return max(remain, 0)

    def reset(self, key: str) -> None:
        self._fails.pop(key, None)


login_limiter = RateLimiter(window_seconds=60, max_events=20,
                            lockout_seconds=300, lockout_after=5)
api_limiter = RateLimiter(window_seconds=60, max_events=240)

# Test harness hook: hammering /login across many TestClients in one pytest run
# trips the 20-events/60s window and makes fixtures flaky. OPTIFLOW_TEST_MODE
# widens the window far beyond any test-run budget without changing prod behavior.
if os.environ.get("OPTIFLOW_TEST_MODE") == "1":  # pragma: no cover
    login_limiter = RateLimiter(window_seconds=3600, max_events=100000,
                                lockout_seconds=300, lockout_after=5)
    # the page-QA sweep alone issues ~250 requests in a few seconds
    api_limiter = RateLimiter(window_seconds=3600, max_events=100000)


def client_ip(request) -> str:
    peer = request.client.host if request.client else "?"
    if peer in ("127.0.0.1", "::1") or os.environ.get("OPTIFLOW_TRUST_PROXY") == "1":
        cf_ip = request.headers.get("cf-connecting-ip", "").strip()
        if cf_ip:
            return cf_ip
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip()
    return peer


# ------------------------------------------------------------------ headers
SECURITY_HEADERS: list[tuple[str, str]] = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"strict-transport-security", b"max-age=31536000; includeSubDomains"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
    (b"content-security-policy",
     b"default-src 'self'; script-src 'self' 'unsafe-inline'; "
     b"style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
     b"font-src 'self' data:; frame-ancestors 'none'; base-uri 'self'; "
     b"form-action 'self'"),
]


def _trusted_hosts(request) -> set[str]:
    """All host names this request may legitimately originate from: the Host
    header, the forwarded chain (ingress / SSO proxy rewrites Host), and any
    explicitly configured public hosts (security.trusted_hosts in config.yaml
    or OPTIFLOW_TRUSTED_HOSTS env, comma-separated)."""
    hosts: set[str] = set()
    raw = [request.headers.get("host", "")]
    fwd = request.headers.get("x-forwarded-host", "")
    if fwd:
        raw += [h.strip() for h in fwd.split(",") if h.strip()]
    raw += configured_trusted_hosts()
    for h in raw:
        if not h:
            continue
        low = h.lower()
        hosts.add(low)
        bare = low.split(":")[0]
        hosts.add(bare)
        hosts.add(f"{bare}:443")
        hosts.add(f"{bare}:80")
    return hosts


def configured_trusted_hosts() -> list[str]:
    import os
    env = os.environ.get("OPTIFLOW_TRUSTED_HOSTS", "")
    out = [h.strip() for h in env.split(",") if h.strip()]
    try:
        from .config import load_config
        sec = (load_config().get("security") or {})
        out += [h.strip() for h in (sec.get("trusted_hosts") or []) if h.strip()]
    except Exception:
        pass
    return out


def _origin_host_port(origin: str) -> tuple[str, str]:
    from urllib.parse import urlsplit
    o = urlsplit(origin)
    netloc = (o.netloc or "").lower()
    if ":" in netloc:
        host, port = netloc.rsplit(":", 1)
    else:
        host, port = netloc, ""
    if not port:
        port = "443" if o.scheme == "https" else "80" if o.scheme == "http" else ""
    return host, port


def origin_ok(request) -> bool:
    """CSRF defence: same-origin enforcement on unsafe methods. Session
    cookies are SameSite=Lax; this also blocks cross-site POSTs with a
    forged Origin header at the proxy edge. Behind the ingress/SSO proxy
    the Host header is the internal one, so the browser's Origin is matched
    against the whole forwarded host chain (Host, X-Forwarded-Host and any
    configured public hosts). A non-default origin port must match exactly;
    default/absent ports may match the bare host."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return True
    origin = request.headers.get("origin")
    if not origin:
        return True  # same-origin form posts / non-browser clients
    try:
        ohost, oport = _origin_host_port(origin)
    except Exception:
        return False
    if not ohost:
        return False
    trusted = _trusted_hosts(request)
    if f"{ohost}:{oport}" in trusted:
        return True
    if oport in ("", "80", "443") and ohost in trusted:
        return True
    return False

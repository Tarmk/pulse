"""Dashboard login: one password (PBKDF2-SHA256), stateless signed session cookies, and a small
per-IP lockout so the login form can't be brute-forced. Agents never use this; they use per-host tokens.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time

ITERATIONS = 310_000
SESSION_S = 30 * 86400
COOKIE = "pulse_session"


def hash_password(password: str, iterations: int = ITERATIONS) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iters))
        return hmac.compare_digest(dk.hex(), digest)
    except (ValueError, TypeError):
        return False


def sign(secret: str, now: float | None = None, ttl: int = SESSION_S) -> str:
    exp = str(int((now or time.time()) + ttl))
    mac = hmac.new(secret.encode(), exp.encode(), hashlib.sha256).digest()
    return exp + "." + base64.urlsafe_b64encode(mac).decode().rstrip("=")


def check(secret: str, token: str | None, now: float | None = None) -> bool:
    if not token or "." not in token:
        return False
    exp, _, mac = token.partition(".")
    if not exp.isdigit() or int(exp) < (now or time.time()):
        return False
    want = base64.urlsafe_b64encode(hmac.new(secret.encode(), exp.encode(), hashlib.sha256).digest())
    return hmac.compare_digest(want.decode().rstrip("="), mac)


class Throttle:
    """After 5 failures from one address, each further attempt doubles the wait (up to 15 minutes)."""

    def __init__(self, free: int = 5, cap_s: int = 900):
        self.free, self.cap_s = free, cap_s
        self.fails: dict[str, tuple[int, float]] = {}
        self.lock = threading.Lock()

    def wait_s(self, ip: str, now: float | None = None) -> float:
        now = now or time.time()
        with self.lock:
            n, last = self.fails.get(ip, (0, 0.0))
        if n < self.free:
            return 0.0
        return max(0.0, last + min(self.cap_s, 2 ** (n - self.free)) - now)

    def fail(self, ip: str, now: float | None = None) -> None:
        with self.lock:
            n, _ = self.fails.get(ip, (0, 0.0))
            self.fails[ip] = (n + 1, now or time.time())
            if len(self.fails) > 10_000:  # don't let a scan grow this forever
                self.fails.clear()

    def ok(self, ip: str) -> None:
        with self.lock:
            self.fails.pop(ip, None)

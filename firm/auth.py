"""Single-owner login: password + TOTP (Google Authenticator / Authy / 2FAS ...). Standard library only.

    python -m firm.auth            # prompts for a password, prints the .env lines and the authenticator key

* AUTH_PASSWORD_HASH (scrypt) and AUTH_TOTP_SECRET live only in .env. With no AUTH_PASSWORD_HASH the API is open
  (local development only) and LIVE trading cannot be armed.
* Sessions are random tokens kept in memory (an HttpOnly, SameSite=Lax cookie). Restarting the API logs you out.
* Failed logins are rate-limited per client and globally; a TOTP code can be used only once.
* The middleware protects every /api route and the /api/ws WebSocket except health, login and auth status."""
from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import secrets
import struct
import threading
import time
import urllib.parse
from collections import defaultdict, deque
from typing import Any

COOKIE = "firm_session"
OPEN = ("/api/health", "/api/auth/login", "/api/auth/status", "/api/auth/logout")


# ---------------------------------------------------------------------------------------------- password
def hash_password(pw: str, n: int = 2**15, r: int = 8, p: int = 1) -> str:
    if len(pw) < 10:
        raise ValueError("use at least 10 characters")
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=n, r=r, p=p, maxmem=128 * 1024 * 1024, dklen=32)
    return f"scrypt:{n}:{r}:{p}:{base64.b64encode(salt).decode()}:{base64.b64encode(h).decode()}"   # no "$": compose would expand it


def verify_password(pw: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, h = stored.split(":")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             maxmem=128 * 1024 * 1024, dklen=32)
        return hmac.compare_digest(got, base64.b64decode(h))
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------------------------------------- TOTP (RFC 6238)
def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def totp(secret: str, counter: int, digits: int = 6) -> str:
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[o:o + 4])[0] & 0x7FFFFFFF) % 10**digits
    return str(code).zfill(digits)


def totp_uri(secret: str, account: str = "owner", issuer: str = "AI Firm") -> str:
    label = urllib.parse.quote(f"{issuer}:{account}")
    return f"otpauth://totp/{label}?" + urllib.parse.urlencode({"secret": secret, "issuer": issuer, "digits": 6, "period": 30})


# ---------------------------------------------------------------------------------------------- sessions
class Auth:
    def __init__(self, password_hash: str = "", totp_secret: str = "", session_hours: float = 12,
                 clock=time.time, max_fails: int = 5, window_s: float = 300):
        self.password_hash, self.totp_secret = password_hash, totp_secret
        self.ttl = session_hours * 3600
        self.clock = clock
        self.sessions: dict[str, float] = {}
        self.fails: dict[str, deque[float]] = defaultdict(deque)
        self.max_fails, self.window = max_fails, window_s
        self.last_counter = -1
        self.lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.password_hash)

    def _blocked(self, client: str) -> bool:
        now = self.clock()
        for key in (client, "*"):
            q = self.fails[key]
            while q and now - q[0] > self.window:
                q.popleft()
        return len(self.fails[client]) >= self.max_fails or len(self.fails["*"]) >= self.max_fails * 4

    def login(self, password: str, code: str, client: str = "?") -> str:
        """Returns a session token or raises PermissionError (wrong / rate-limited)."""
        with self.lock:
            if not self.enabled:
                raise PermissionError("login is not configured (AUTH_PASSWORD_HASH)")
            if self._blocked(client):
                raise PermissionError("too many failed attempts: wait a few minutes")
            ok = verify_password(password, self.password_hash)
            counter = None
            if ok and self.totp_secret:
                now = int(self.clock() // 30)
                counter = next((c for c in (now - 1, now, now + 1)
                                if c > self.last_counter and hmac.compare_digest(totp(self.totp_secret, c), str(code).strip())), None)
                ok = counter is not None
            if not ok:
                t = self.clock()
                self.fails[client].append(t)
                self.fails["*"].append(t)
                raise PermissionError("wrong password or code")
            if counter is not None:
                self.last_counter = counter                     # a code works once
            token = secrets.token_urlsafe(32)
            self.sessions[token] = self.clock() + self.ttl
            return token

    def check(self, token: str | None) -> bool:
        if not self.enabled:
            return True
        if not token:
            return False
        with self.lock:
            exp = self.sessions.get(token)
            if exp is None:
                return False
            if exp < self.clock():
                self.sessions.pop(token, None)
                return False
            return True

    def logout(self, token: str | None) -> None:
        with self.lock:
            self.sessions.pop(token or "", None)


def _cookie(headers: list[tuple[bytes, bytes]]) -> str | None:
    for k, v in headers:
        if k == b"cookie":
            for part in v.decode("latin-1").split(";"):
                name, _, val = part.strip().partition("=")
                if name == COOKIE:
                    return val
    return None


class AuthMiddleware:
    """Pure ASGI, so it guards HTTP and WebSocket alike."""

    def __init__(self, app: Any, auth_getter):
        self.app, self.get = app, auth_getter

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket") or not scope["path"].startswith("/api"):
            return await self.app(scope, receive, send)
        auth: Auth | None = self.get(scope)
        if auth is None or not auth.enabled or scope["path"] in OPEN or auth.check(_cookie(scope.get("headers", []))):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4401})
            return
        body = b'{"detail":"login required"}'
        await send({"type": "http.response.start", "status": 401,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


def main() -> None:                                              # pragma: no cover - interactive
    print("AI Firm owner login setup. Nothing is sent anywhere.")
    pw = getpass.getpass("New dashboard password (10+ chars): ")
    if pw != getpass.getpass("Repeat: "):
        raise SystemExit("passwords differ")
    secret = new_totp_secret()
    print("\nAdd these lines to .env (never commit .env):\n")
    print(f"AUTH_PASSWORD_HASH={hash_password(pw)}")
    print(f"AUTH_TOTP_SECRET={secret}")
    print("\nIn your authenticator app choose 'enter a setup key' and type the AUTH_TOTP_SECRET above,")
    print("or open this link on the phone:\n" + totp_uri(secret))
    print(f"\nCode right now (check it matches the app): {totp(secret, int(time.time() // 30))}")


if __name__ == "__main__":                                       # pragma: no cover
    main()

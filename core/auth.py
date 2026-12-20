"""Autentikasi operator web untuk satu proses FastAPI."""
from collections import deque
from math import ceil
import secrets
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from argon2 import PasswordHasher, Type, extract_parameters
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, SecretStr

from core.config import settings

SESSION_COOKIE_NAME = "smartpot_session"
SESSION_SECONDS = 8 * 3600
RATE_LIMIT_WINDOW_S = 15 * 60
MAX_FAILURES = 5
LOGIN_PATH = "/api/v1/auth/login"
router = APIRouter(prefix="/api/v1/auth", tags=["Auth"])


class Credentials(BaseModel):
    username: str
    password: SecretStr


class AdminSessions:
    def __init__(self) -> None:
        self.username = settings.admin_username.strip()
        self._hash = settings.admin_password_hash.get_secret_value()
        self._hasher = PasswordHasher()
        try:
            if not self.username or extract_parameters(self._hash).type != Type.ID:
                raise ValueError
            # Verifikasi struktur lengkap termasuk base64 salt dan digest.
            self._hasher.verify(self._hash, secrets.token_bytes(32))
        except VerifyMismatchError:
            pass
        except (InvalidHashError, ValueError, VerificationError):
            raise RuntimeError("Kredensial admin tidak valid. Jalankan python setup_admin.py.") from None
        self._sessions: dict[str, float] = {}
        self._failures: dict[str, deque[float]] = {}
        self._login_lock = Lock()
        self._session_lock = Lock()

    def login(self, address: str, credentials: Credentials, previous: str | None) -> str:
        # Serialisasi verifikasi Argon2 agar permintaan paralel tidak melewati batas.
        with self._login_lock:
            now = monotonic()
            for ip, failures in list(self._failures.items()):
                while failures and failures[0] <= now - RATE_LIMIT_WINDOW_S:
                    failures.popleft()
                if not failures:
                    del self._failures[ip]
            attempts = self._failures.setdefault(address, deque())
            if len(attempts) >= MAX_FAILURES:
                wait = max(1, ceil(attempts[0] + RATE_LIMIT_WINDOW_S - now))
                raise HTTPException(429, "Terlalu banyak percobaan.", headers={"Retry-After": str(wait)})
            try:
                self._hasher.verify(self._hash, credentials.password.get_secret_value())
                valid = credentials.username == self.username
            except VerificationError:
                valid = False
            if not valid:
                attempts.append(now)
                raise HTTPException(401, "Nama pengguna atau kata sandi salah.")
            del self._failures[address]
            token = secrets.token_urlsafe(32)
            with self._session_lock:
                self._sessions = {k: v for k, v in self._sessions.items() if v > now and k != previous}
                self._sessions[token] = monotonic() + SESSION_SECONDS
            return token

    def require(self, token: str | None) -> None:
        with self._session_lock:
            if not token or self._sessions.get(token, 0) <= monotonic():
                self._sessions.pop(token or "", None)
                raise HTTPException(401, "Silakan masuk kembali.")

    def revoke(self, token: str) -> None:
        with self._session_lock:
            self._sessions.pop(token, None)


def require_admin(request: Request) -> None:
    request.app.state.admin.require(request.cookies.get(SESSION_COOKIE_NAME))


def secure_cookie(request: Request) -> bool:
    origin = urlsplit(request.headers["origin"])
    return not (settings.development and origin.scheme == "http"
                and origin.hostname in {"localhost", "127.0.0.1", "::1"})


@router.post("/login")
def login(credentials: Credentials, request: Request, response: Response) -> dict[str, str]:
    admin: AdminSessions = request.app.state.admin
    address = request.client.host if request.client else "unknown"
    token = admin.login(address, credentials, request.cookies.get(SESSION_COOKIE_NAME))
    response.set_cookie(SESSION_COOKIE_NAME, token, max_age=SESSION_SECONDS, path="/",
                        secure=secure_cookie(request), httponly=True, samesite="strict")
    return {"username": admin.username}


@router.get("/me")
def me(request: Request) -> dict[str, str]:
    require_admin(request)
    return {"username": request.app.state.admin.username}


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response) -> None:
    require_admin(request)
    request.app.state.admin.revoke(request.cookies[SESSION_COOKIE_NAME])
    response.delete_cookie(SESSION_COOKIE_NAME, path="/", secure=secure_cookie(request), httponly=True, samesite="strict")

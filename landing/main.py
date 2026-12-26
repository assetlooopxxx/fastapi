"""Mitaka Work & Life Circular Ecosystem — landing page app.

Run with:  uvicorn landing.main:app --host 0.0.0.0 --port 3000 --reload --reload-dir landing
"""

import hashlib
import hmac
import secrets
import sqlite3
import time
from pathlib import Path

from fastapi import Cookie, FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"
DATA_DIR = BASE_DIR / "data"
DB_FILE = DATA_DIR / "app.db"

SESSION_COOKIE = "session"
SESSION_MAX_AGE = 7 * 24 * 60 * 60  # 7 days

app = FastAPI(title="ミタカ・ワーク＆ライフ循環エコシステム")


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------
def db() -> sqlite3.Connection:
    DATA_DIR.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                login_id TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                expires_at INTEGER NOT NULL
            )
            """
        )


init_db()


# --------------------------------------------------------------------------
# Password hashing (stdlib pbkdf2-sha256)
# --------------------------------------------------------------------------
def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000)
    return f"{salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    salt, digest = stored.split("$", 1)
    candidate = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000)
    return hmac.compare_digest(candidate.hex(), digest)


# --------------------------------------------------------------------------
# Schemas
# --------------------------------------------------------------------------
class MemberRegistration(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    line_or_phone: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8, max_length=100)


class LoginRequest(BaseModel):
    line_or_phone: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=100)


# --------------------------------------------------------------------------
# API
# --------------------------------------------------------------------------
@app.post("/api/register")
def register_member(payload: MemberRegistration) -> dict:
    login_id = payload.line_or_phone.strip()
    with db() as conn:
        exists = conn.execute(
            "SELECT 1 FROM users WHERE login_id = ?", (login_id,)
        ).fetchone()
        if exists:
            raise HTTPException(
                status_code=409,
                detail="このLINE ID・電話番号はすでに登録されています。",
            )
        conn.execute(
            "INSERT INTO users (name, login_id, password_hash, created_at) VALUES (?, ?, ?, ?)",
            (
                payload.name.strip(),
                login_id,
                hash_password(payload.password),
                time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            ),
        )
    return {"ok": True}


def _create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    expires_at = int(time.time()) + SESSION_MAX_AGE
    with db() as conn:
        conn.execute(
            "INSERT INTO sessions (token, user_id, expires_at) VALUES (?, ?, ?)",
            (token, user_id, expires_at),
        )
    return token


def _current_user(token: str | None) -> sqlite3.Row | None:
    if not token:
        return None
    with db() as conn:
        return conn.execute(
            """
            SELECT users.id, users.name, users.login_id
            FROM sessions JOIN users ON users.id = sessions.user_id
            WHERE sessions.token = ? AND sessions.expires_at > ?
            """,
            (token, int(time.time())),
        ).fetchone()


@app.post("/api/login")
def login(payload: LoginRequest, response: Response) -> dict:
    login_id = payload.line_or_phone.strip()
    with db() as conn:
        user = conn.execute(
            "SELECT id, name, password_hash FROM users WHERE login_id = ?",
            (login_id,),
        ).fetchone()
    if not user or not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(
            status_code=401, detail="LINE ID・電話番号またはパスワードが違います。"
        )
    token = _create_session(user["id"])
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return {"ok": True, "name": user["name"]}


@app.get("/api/me")
def me(session: str | None = Cookie(default=None)) -> dict:
    user = _current_user(session)
    if not user:
        raise HTTPException(status_code=401, detail="ログインが必要です。")
    return {"name": user["name"], "line_or_phone": user["login_id"]}


@app.post("/api/logout")
def logout(
    response: Response, session: str | None = Cookie(default=None)
) -> dict:
    if session:
        with db() as conn:
            conn.execute("DELETE FROM sessions WHERE token = ?", (session,))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


# --------------------------------------------------------------------------
# Pages
# --------------------------------------------------------------------------
@app.get("/login", include_in_schema=False)
def login_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "login.html")


@app.get("/mypage", include_in_schema=False)
def mypage() -> FileResponse:
    return FileResponse(STATIC_DIR / "mypage.html")


# Serves index.html at "/" plus the assets under static/ (css, js, img).
app.frontend("/", directory=STATIC_DIR)

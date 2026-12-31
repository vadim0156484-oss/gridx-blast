# ... existing code ...
import json
import os
import sqlite3
from contextlib import contextmanager
from urllib.parse import parse_qsl

from fastapi import FastAPI, HTTPException

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
except ImportError:  # pragma: no cover
    psycopg2 = None
    RealDictCursor = None

from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DB_PATH = os.getenv("DB_PATH", "gridx_blast.db")
ALLOWED_ORIGINS = [
# ... existing code ...
    if "id" not in user:
        raise HTTPException(status_code=400, detail="Missing user id")
    return user


def _pg_dsn(url: str) -> str:
    """Normalize PostgreSQL URL and ensure SSL is enabled when needed."""
    normalized = url.replace("postgres://", "postgresql://", 1)
    if "sslmode=" not in normalized and "render.com" not in normalized and ".internal" not in normalized:
        sep = "&" if "?" in normalized else "?"
        normalized = f"{normalized}{sep}sslmode=require"
    return normalized


class DBConnection:
    """Thin compatibility wrapper for SQLite and PostgreSQL queries."""

    def __init__(self, conn, is_postgres: bool):
        self._conn = conn
        self.is_postgres = is_postgres

    def execute(self, sql: str, params: tuple = ()):
        query = sql.replace("?", "%s") if self.is_postgres else sql
        if self.is_postgres:
            cur = self._conn.cursor(cursor_factory=RealDictCursor)
            cur.execute(query, params)
            return cur
        self._conn.row_factory = sqlite3.Row
        return self._conn.execute(query, params)

    def commit(self) -> None:
        self._conn.commit()


@contextmanager
def get_db():
    """Yield a DBConnection for PostgreSQL (if DATABASE_URL set) or SQLite fallback."""
    if DATABASE_URL:
        if psycopg2 is None:
            raise HTTPException(status_code=500, detail="psycopg2-binary is not installed")
        conn = psycopg2.connect(_pg_dsn(DATABASE_URL))
        try:
            yield DBConnection(conn, is_postgres=True)
        finally:
            conn.close()
    else:
        conn = sqlite3.connect(DB_PATH)
        try:
            yield DBConnection(conn, is_postgres=False)
        finally:
            conn.close()


def ensure_table() -> None:
    """Ensure players table exists if API starts before bot.py."""
    with get_db() as db:
        if db.is_postgres:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS players (
                    user_id BIGINT PRIMARY KEY,
                    username TEXT,
                    first_name TEXT,
                    balance DOUBLE PRECISION DEFAULT 0.010,
                    best_score INTEGER DEFAULT 0,
                    streak INTEGER DEFAULT 0,
                    invites INTEGER DEFAULT 0,
                    referrer_id BIGINT,
                    last_bonus_ts BIGINT DEFAULT 0,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        else:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS players (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    first_name TEXT,
                    balance REAL DEFAULT 0.010,
                    best_score INTEGER DEFAULT 0,
                    streak INTEGER DEFAULT 0,
                    invites INTEGER DEFAULT 0,
                    referrer_id INTEGER,
                    last_bonus_ts INTEGER DEFAULT 0,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        db.commit()


@app.on_event("startup")
def on_startup() -> None:
    ensure_table()


@app.post("/api/sync")
def sync_progress(payload: SyncRequest) -> dict:
    """Verify Telegram Mini App auth and sync best_score + GRID balance delta."""
    user = verify_telegram_init_data(payload.init_data, BOT_TOKEN)
    user_id = int(user["id"])
    username = user.get("username") or ""
    first_name = user.get("first_name") or "Player"
    delta = round(float(payload.balance_delta), 3)

    with get_db() as db:
        row = db.execute("SELECT balance, best_score FROM players WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            db.execute(
                """
                INSERT INTO players (user_id, username, first_name, balance, best_score)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, username, first_name, round(0.010 + delta, 3), payload.score),
            )
        else:
            new_best = max(int(row["best_score"] or 0), payload.score)
            new_balance = round(float(row["balance"] or 0.0) + delta, 3)
            db.execute(
                """
                UPDATE players
                SET username = ?, first_name = ?, best_score = ?, balance = ?, updated_at = CURRENT_TIMESTAMP
                WHERE user_id = ?
                """,
                (username, first_name, new_best, new_balance, user_id),
            )
        db.commit()

        updated = db.execute(
            "SELECT user_id, balance, best_score FROM players WHERE user_id = ?", (user_id,)
        ).fetchone()

    return {
        "ok": True,
        "user_id": updated["user_id"],
        "balance": round(float(updated["balance"]), 3),
        "best_score": int(updated["best_score"]),
    }

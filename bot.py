# ... existing code ...
import logging
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
except ImportError:  # pragma: no cover
    psycopg2 = None
    RealDictCursor = None

logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.getenv("BOT_TOKEN", "PUT_YOUR_BOT_TOKEN_HERE")
WEBAPP_URL = os.getenv("WEBAPP_URL", "https://vadim0156484-oss.github.io/gridx-blast/")
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/GridX_News")
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DB_PATH = os.getenv("DB_PATH", "gridx_blast.db")
BONUS_COOLDOWN_SECONDS = 24 * 60 * 60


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
            raise RuntimeError("psycopg2-binary is not installed")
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


def init_db() -> None:
    """Initialize PostgreSQL or SQLite tables for player progress and referrals."""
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
            db.execute("ALTER TABLE players ADD COLUMN IF NOT EXISTS last_bonus_ts BIGINT DEFAULT 0")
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
            cols = [r[1] for r in db.execute("PRAGMA table_info(players)").fetchall()]
            if "last_bonus_ts" not in cols:
                db.execute("ALTER TABLE players ADD COLUMN last_bonus_ts INTEGER DEFAULT 0")
        db.commit()


def get_or_create_player(
    user_id: int,
    username: str | None,
    first_name: str | None,
    referrer_id: int | None = None,
) -> tuple[dict, bool]:
    """Fetch existing player row or create a new one; returns (player_dict, is_new)."""
    with get_db() as db:
        row = db.execute("SELECT * FROM players WHERE user_id = ?", (user_id,)).fetchone()
        if row:
            db.execute(
                "UPDATE players SET username = ?, first_name = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
                (username or row["username"], first_name or row["first_name"], user_id),
            )
            db.commit()
            return dict(row), False

        valid_ref = referrer_id if (referrer_id and referrer_id != user_id) else None
        db.execute(
            """
            INSERT INTO players (user_id, username, first_name, balance, best_score, streak, invites, referrer_id)
            VALUES (?, ?, ?, 0.010, 0, 0, 0, ?)
            """,
            (user_id, username or "", first_name or "Player", valid_ref),
        )
        if valid_ref:
            db.execute(
                "UPDATE players SET invites = invites + 1, balance = ROUND((balance + 0.025)::numeric, 3)::double precision WHERE user_id = ?"
                if db.is_postgres
                else "UPDATE players SET invites = invites + 1, balance = ROUND(balance + 0.025, 3) WHERE user_id = ?",
                (valid_ref,),
            )
        db.commit()
        created = db.execute("SELECT * FROM players WHERE user_id = ?", (user_id,)).fetchone()
        return dict(created), True


def get_rank(user_id: int) -> int:
    """Compute player's rank by balance."""
    with get_db() as db:
        row = db.execute("SELECT balance FROM players WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            return 1
        bal = row["balance"]
        cnt_row = db.execute("SELECT COUNT(*) AS cnt FROM players WHERE balance > ?", (bal,)).fetchone()
        higher = cnt_row["cnt"] if isinstance(cnt_row, dict) else cnt_row[0]
        return int(higher) + 1


def get_top_players(limit: int = 10) -> list[dict]:
    """Return top players ordered by balance and best score."""
    with get_db() as db:
        rows = db.execute(
            "SELECT user_id, first_name, balance, best_score FROM players ORDER BY balance DESC, best_score DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def claim_daily_bonus(user_id: int) -> tuple[bool, str, float]:
    """Claim a 24h daily GRID bonus."""
    now_ts = int(datetime.now(timezone.utc).timestamp())
    with get_db() as db:
        row = db.execute("SELECT balance, streak, last_bonus_ts FROM players WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            return False, "Player not found.", 0.0
        elapsed = now_ts - (row["last_bonus_ts"] or 0)
        if elapsed < BONUS_COOLDOWN_SECONDS:
            left = BONUS_COOLDOWN_SECONDS - elapsed
            hours = left // 3600
            mins = (left % 3600) // 60
            return False, f"⏳ Next daily bonus available in <b>{hours}h {mins}m</b>.", 0.0

        new_streak = (row["streak"] or 0) + 1
        reward = 0.025 if new_streak % 7 == 0 else 0.005
        sql = (
            """
            UPDATE players
            SET balance = ROUND((balance + ?)::numeric, 3)::double precision,
                streak = ?,
                last_bonus_ts = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE user_id = ?
            """
            if db.is_postgres
            else """
            UPDATE players
            SET balance = ROUND(balance + ?, 3),
                streak = ?,
                last_bonus_ts = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE user_id = ?
            """
        )
        db.execute(sql, (reward, new_streak, now_ts, user_id))
        db.commit()
        return True, f"🎁 Daily bonus claimed: <b>+{reward:.3f} GRID</b> (streak: <b>{new_streak} days</b>)!", reward


def build_main_keyboard(invite_link: str) -> InlineKeyboardMarkup:

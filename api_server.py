import hashlib
import hmac
import json
import os
import sqlite3
from urllib.parse import parse_qsl

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
DB_PATH = os.getenv("DB_PATH", "gridx_blast.db")
ALLOWED_ORIGINS = [
    o.strip()
    for o in os.getenv(
        "ALLOWED_ORIGINS",
        "https://vadim0156484-oss.github.io,https://web.telegram.org",
    ).split(",")
    if o.strip()
]

app = FastAPI(title="GridX Blast Sync API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["POST", "OPTIONS"],
    allow_headers=["*"],
)


class SyncRequest(BaseModel):
    init_data: str = Field(..., min_length=1)
    score: int = Field(0, ge=0, le=5_000_000)
    balance_delta: float = Field(0.0, ge=0.0, le=1.0)


def verify_telegram_init_data(init_data: str, bot_token: str) -> dict:
    """Validate Telegram Mini App initData HMAC-SHA256 signature and return user dict."""
    if not bot_token:
        raise HTTPException(status_code=500, detail="BOT_TOKEN is not configured")

    parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", None)
    if not received_hash:
        raise HTTPException(status_code=401, detail="Missing initData hash")

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    computed_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(computed_hash, received_hash):
        raise HTTPException(status_code=401, detail="Invalid initData signature")

    raw_user = parsed.get("user")
    if not raw_user:
        raise HTTPException(status_code=400, detail="Missing user in initData")

    try:
        user = json.loads(raw_user)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="Invalid user JSON") from exc

    if "id" not in user:
        raise HTTPException(status_code=400, detail="Missing user id")
    return user


def ensure_table() -> None:
    """Ensure players table exists if API starts before bot.py."""
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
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
        conn.commit()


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

    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT balance, best_score FROM players WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            conn.execute(
                """
                INSERT INTO players (user_id, username, first_name, balance, best_score)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, username, first_name, round(0.010 + delta, 3), payload.score),
            )
        else:
            new_best = max(int(row["best_score"] or 0), payload.score)
            new_balance = round(float(row["balance"] or 0.0) + delta, 3)
            conn.execute(
                """
                UPDATE players
                SET username = ?, first_name = ?, best_score = ?, balance = ?, updated_at = CURRENT_TIMESTAMP
                WHERE user_id = ?
                """,
                (username, first_name, new_best, new_balance, user_id),
            )
        conn.commit()

        updated = conn.execute(
            "SELECT user_id, balance, best_score FROM players WHERE user_id = ?", (user_id,)
        ).fetchone()

    return {
        "ok": True,
        "user_id": updated["user_id"],
        "balance": round(float(updated["balance"]), 3),
        "best_score": int(updated["best_score"]),
    }

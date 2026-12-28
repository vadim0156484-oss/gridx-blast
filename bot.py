import logging
import os
import sqlite3
from datetime import datetime, timezone
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes

logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.getenv("BOT_TOKEN", "PUT_YOUR_BOT_TOKEN_HERE")
WEBAPP_URL = os.getenv("WEBAPP_URL", "https://vadim0156484-oss.github.io/gridx-blast/")
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/GridX_News")
DB_PATH = os.getenv("DB_PATH", "gridx_blast.db")
BONUS_COOLDOWN_SECONDS = 24 * 60 * 60


def init_db() -> None:
    """Initialize SQLite tables for player progress and referrals."""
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
        cols = [r[1] for r in conn.execute("PRAGMA table_info(players)").fetchall()]
        if "last_bonus_ts" not in cols:
            conn.execute("ALTER TABLE players ADD COLUMN last_bonus_ts INTEGER DEFAULT 0")
        conn.commit()


def get_or_create_player(
    user_id: int,
    username: str | None,
    first_name: str | None,
    referrer_id: int | None = None,
) -> tuple[dict, bool]:
    """Fetch existing player row or create a new one; returns (player_dict, is_new)."""
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM players WHERE user_id = ?", (user_id,)).fetchone()
        if row:
            conn.execute(
                "UPDATE players SET username = ?, first_name = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
                (username or row["username"], first_name or row["first_name"], user_id),
            )
            conn.commit()
            return dict(row), False

        valid_ref = referrer_id if (referrer_id and referrer_id != user_id) else None
        conn.execute(
            """
            INSERT INTO players (user_id, username, first_name, balance, best_score, streak, invites, referrer_id)
            VALUES (?, ?, ?, 0.010, 0, 0, 0, ?)
            """,
            (user_id, username or "", first_name or "Player", valid_ref),
        )
        if valid_ref:
            conn.execute(
                "UPDATE players SET invites = invites + 1, balance = ROUND(balance + 0.025, 3) WHERE user_id = ?",
                (valid_ref,),
            )
        conn.commit()
        created = conn.execute("SELECT * FROM players WHERE user_id = ?", (user_id,)).fetchone()
        return dict(created), True


def get_rank(user_id: int) -> int:
    """Compute player's rank by balance in SQLite."""
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute("SELECT balance FROM players WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            return 1
        bal = row[0]
        higher = conn.execute("SELECT COUNT(*) FROM players WHERE balance > ?", (bal,)).fetchone()[0]
        return higher + 1


def get_top_players(limit: int = 10) -> list[dict]:
    """Return top players ordered by balance and best score."""
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT user_id, first_name, balance, best_score FROM players ORDER BY balance DESC, best_score DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def claim_daily_bonus(user_id: int) -> tuple[bool, str, float]:
    """Claim a 24h daily GRID bonus in SQLite."""
    now_ts = int(datetime.now(timezone.utc).timestamp())
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT balance, streak, last_bonus_ts FROM players WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            return False, "Player not found.", 0.0
        elapsed = now_ts - (row["last_bonus_ts"] or 0)
        if elapsed < BONUS_COOLDOWN_SECONDS:
            left = BONUS_COOLDOWN_SECONDS - elapsed
            hours = left // 3600
            mins = (left % 3600) // 60
            return False, f"⏳ Бонус буде доступний через <b>{hours}г {mins}хв</b>.", 0.0

        new_streak = (row["streak"] or 0) + 1
        reward = 0.025 if new_streak % 7 == 0 else 0.005
        conn.execute(
            """
            UPDATE players
            SET balance = ROUND(balance + ?, 3),
                streak = ?,
                last_bonus_ts = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE user_id = ?
            """,
            (reward, new_streak, now_ts, user_id),
        )
        conn.commit()
        return True, f"🎁 Отримано щоденний бонус: <b>+{reward:.3f} GRID</b> (серія: <b>{new_streak} дн.</b>)!", reward


def build_main_keyboard(invite_link: str) -> InlineKeyboardMarkup:
    """Build primary inline keyboard for GridX Blast."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎮 Play GridX Blast", web_app=WebAppInfo(url=WEBAPP_URL))],
        [
            InlineKeyboardButton("📊 Мій прогрес", callback_data="stats"),
            InlineKeyboardButton("🏆 Топ 10", callback_data="top"),
        ],
        [
            InlineKeyboardButton("🎁 Бонус 24h", callback_data="bonus"),
            InlineKeyboardButton(
                "👥 Запросити",
                url=f"https://t.me/share/url?url={invite_link}&text=Play%20GridX%20Blast%20and%20earn%20GRID!",
            ),
        ],
        [InlineKeyboardButton("📢 Канал", url=CHANNEL_URL)],
    ])


def format_stats_text(user_id: int, first_name: str, username: str | None) -> str:
    player, _ = get_or_create_player(user_id, username, first_name)
    rank = get_rank(user_id)
    return (
        f"📊 <b>{first_name} — Прогрес гравця</b>\n"
        f"• Баланс: <b>{player['balance']:.3f} GRID</b>\n"
        f"• Рекорд: <b>{player['best_score']}</b>\n"
        f"• Серія входів: <b>{player['streak']} дн.</b>\n"
        f"• Запрошено друзів: <b>{player['invites']}</b>\n"
        f"• Позиція в рейтингу: <b>#{rank}</b>"
    )


def format_top_text() -> str:
    leaders = get_top_players(10)
    if not leaders:
        return "🏆 Поки що немає гравців у базі. Заходь першим!"
    lines = ["🏆 <b>Топ-10 гравців GridX Blast</b>\n"]
    for idx, p in enumerate(leaders, start=1):
        medal = "🥇" if idx == 1 else "🥈" if idx == 2 else "🥉" if idx == 3 else f"{idx}."
        lines.append(f"{medal} <b>{p['first_name']}</b> — {p['balance']:.3f} GRID (Рекорд: {p['best_score']})")
    return "\n".join(lines)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.message:
        return

    referrer_id = None
    if context.args:
        arg = context.args[0]
        if arg.startswith("ref_"):
            raw_id = arg.replace("ref_", "", 1)
            if raw_id.isdigit():
                referrer_id = int(raw_id)

    player, is_new = get_or_create_player(user.id, user.username, user.first_name, referrer_id)
    rank = get_rank(user.id)
    invite_link = f"https://t.me/{context.bot.username}?start=ref_{user.id}"

    if is_new and referrer_id and referrer_id != user.id:
        try:
            await context.bot.send_message(
                chat_id=referrer_id,
                text=(
                    f"🎉 New friend joined via your invite: <b>{user.first_name}</b>!\n"
                    f"Bonus: <b>+0.025 GRID</b>."
                ),
                parse_mode="HTML",
            )
        except Exception as exc:
            logging.warning("Could not notify referrer %s: %s", referrer_id, exc)

    progress_card = (
        f"⚡ <b>GridX Blast</b> — Welcome, <b>{user.first_name}</b>!\n\n"
        f"<b>Your Progress Card:</b>\n"
        f"• Balance: <b>{player['balance']:.3f} GRID</b>\n"
        f"• Best Score: <b>{player['best_score']}</b>\n"
        f"• Daily Streak: <b>{player['streak']} days</b>\n"
        f"• Friends Invited: <b>{player['invites']}</b>\n"
        f"• Rank: <b>#{rank}</b>\n\n"
        f"Invite link:\n<code>{invite_link}</code>"
    )

    await update.message.reply_text(
        progress_card,
        reply_markup=build_main_keyboard(invite_link),
        parse_mode="HTML",
    )


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.message:
        return
    invite_link = f"https://t.me/{context.bot.username}?start=ref_{user.id}"
    await update.message.reply_text(
        format_stats_text(user.id, user.first_name, user.username),
        reply_markup=build_main_keyboard(invite_link),
        parse_mode="HTML",
    )


async def top_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    await update.message.reply_text(format_top_text(), parse_mode="HTML")


async def bonus_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.message:
        return
    get_or_create_player(user.id, user.username, user.first_name)
    _, msg, _ = claim_daily_bonus(user.id)
    await update.message.reply_text(msg, parse_mode="HTML")


async def invite_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.message:
        return
    invite_link = f"https://t.me/{context.bot.username}?start=ref_{user.id}"
    await update.message.reply_text(
        f"👥 Твоє реферальне посилання (+0.025 GRID за друга):\n<code>{invite_link}</code>",
        parse_mode="HTML",
    )


async def callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = update.effective_user
    if not query or not user:
        return
    await query.answer()

    if query.data == "stats":
        invite_link = f"https://t.me/{context.bot.username}?start=ref_{user.id}"
        await query.message.reply_text(
            format_stats_text(user.id, user.first_name, user.username),
            reply_markup=build_main_keyboard(invite_link),
            parse_mode="HTML",
        )
    elif query.data == "top":
        await query.message.reply_text(format_top_text(), parse_mode="HTML")
    elif query.data == "bonus":
        get_or_create_player(user.id, user.username, user.first_name)
        _, msg, _ = claim_daily_bonus(user.id)
        await query.message.reply_text(msg, parse_mode="HTML")


def main() -> None:
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("stats", stats_cmd))
    app.add_handler(CommandHandler("top", top_cmd))
    app.add_handler(CommandHandler("bonus", bonus_cmd))
    app.add_handler(CommandHandler("invite", invite_cmd))
    app.add_handler(CallbackQueryHandler(callback_router))
    app.run_polling()


if __name__ == "__main__":
    main()

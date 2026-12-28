# -*- coding: utf-8 -*-
"""
FunBoX - single-file Bale bot
Install: pip install -U baleropy
Environment (.env or system environment):
  BALE_TOKEN=...
  ADMIN_IDS=12345678,87654321
  REQUIRED_CHANNEL=@your_channel   # optional; bot must be admin there
"""

import asyncio
import json
import os
import random
import re
import sqlite3
import time
from datetime import date, datetime
from pathlib import Path

from baleropy import Bot, Button, Dispatcher, F

# -------------------- Configuration --------------------

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "funbox.sqlite3"
ENV_PATH = BASE_DIR / ".env"


def load_env_file():
    """Load simple KEY=VALUE entries without requiring python-dotenv."""
    if not ENV_PATH.exists():
        return
    for raw in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env_file()
TOKEN = os.getenv("BALE_TOKEN", "").strip()
ADMIN_IDS = {
    int(item.strip())
    for item in os.getenv("ADMIN_IDS", "").split(",")
    if item.strip().isdigit()
}
REQUIRED_CHANNEL = os.getenv("REQUIRED_CHANNEL", "").strip()

if not TOKEN:
    raise RuntimeError(
        "BALE_TOKEN is missing. Put BALE_TOKEN=YOUR_TOKEN in the .env file."
    )

bot = Bot(TOKEN)
dp = Dispatcher()

# -------------------- Database --------------------

db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row
db_lock = asyncio.Lock()


def init_db():
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            username TEXT NOT NULL DEFAULT '',
            xp INTEGER NOT NULL DEFAULT 0,
            games INTEGER NOT NULL DEFAULT 0,
            wins INTEGER NOT NULL DEFAULT 0,
            joined_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS user_state (
            user_id INTEGER PRIMARY KEY,
            state TEXT NOT NULL DEFAULT '',
            payload TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE IF NOT EXISTS bans (
            user_id INTEGER PRIMARY KEY,
            reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS daily_claims (
            user_id INTEGER NOT NULL,
            claim_date TEXT NOT NULL,
            PRIMARY KEY (user_id, claim_date)
        );
        """
    )
    db.commit()


def get_user(user_id):
    return db.execute(
        "SELECT * FROM users WHERE user_id = ?", (user_id,)
    ).fetchone()


def save_user(user_id, name, username):
    db.execute(
        """
        INSERT INTO users(user_id, name, username, joined_at)
        VALUES(?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
          name=excluded.name, username=excluded.username
        """,
        (user_id, name or "بازیکن", username or "", datetime.now().isoformat(timespec="seconds")),
    )
    db.commit()


def set_state(user_id, state, payload=None):
    db.execute(
        """
        INSERT INTO user_state(user_id, state, payload) VALUES(?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET state=excluded.state, payload=excluded.payload
        """,
        (user_id, state, json.dumps(payload or {}, ensure_ascii=False)),
    )
    db.commit()


def get_state(user_id):
    row = db.execute(
        "SELECT state, payload FROM user_state WHERE user_id = ?", (user_id,)
    ).fetchone()
    if not row:
        return "", {}
    try:
        return row["state"], json.loads(row["payload"])
    except (TypeError, json.JSONDecodeError):
        return "", {}


def clear_state(user_id):
    db.execute("DELETE FROM user_state WHERE user_id = ?", (user_id,))
    db.commit()


def add_xp(user_id, amount, won=False):
    db.execute(
        "UPDATE users SET xp=MAX(0, xp + ?), games=games+1, wins=wins+? WHERE user_id=?",
        (amount, 1 if won else 0, user_id),
    )
    db.commit()


def is_banned(user_id):
    return db.execute(
        "SELECT 1 FROM bans WHERE user_id=?", (user_id,)
    ).fetchone() is not None


# -------------------- Keyboards and helpers --------------------

def main_keyboard(user_id):
    rows = [
        [Button.text("🎮 بازی‌ها"), Button.text("👤 پروفایل")],
        [Button.text("🏆 رتبه‌بندی"), Button.text("🎯 چالش روزانه")],
        [Button.text("ℹ️ راهنما")],
    ]
    if user_id in ADMIN_IDS:
        rows.append([Button.text("🛠 پنل مدیریت")])
    return rows


def games_keyboard():
    return [
        [Button.text("🧠 مسابقه اطلاعات"), Button.text("➗ چالش ریاضی")],
        [Button.text("🔤 حدس کلمه"), Button.text("⬅️ منوی اصلی")],
    ]


def admin_keyboard():
    return [
        [Button.text("📊 آمار ربات"), Button.text("📢 پیام همگانی")],
        [Button.text("➕ افزودن امتیاز"), Button.text("🚫 مسدودسازی کاربر")],
        [Button.text("✅ رفع مسدودی"), Button.text("⬅️ منوی اصلی")],
    ]


async def say(message, text, keyboard=True):
    await message.answer(
        text,
        buttons=main_keyboard(message.from_user.id) if keyboard else None,
    )


async def membership_ok(user_id):
    if not REQUIRED_CHANNEL:
        return True
    channel = REQUIRED_CHANNEL
    try:
        member = await bot.get_chat_member(chat_id=channel, user_id=user_id)
        status = getattr(member, "status", "")
        if not status and isinstance(member, dict):
            status = member.get("status", "")
        return status in ("member", "administrator", "creator", "owner")
    except Exception as exc:
        print(f"[join-check] Could not verify membership: {exc}")
        return False


async def gate_message(message):
    if await membership_ok(message.from_user.id):
        return True
    channel_name = REQUIRED_CHANNEL.lstrip("@")
    await message.answer(
        "برای استفاده از FunBoX ابتدا عضو کانال زیر شو و بعد دوباره /start را بزن.\n\n"
        f"https://ble.ir/{channel_name}"
    )
    return False


def safe_name(user):
    return (getattr(user, "first_name", None) or "بازیکن").replace("<", "").replace(">", "")[:50]


async def show_profile(message):
    user = get_user(message.from_user.id)
    if not user:
        await message.answer("هنوز پروفایلی نداری. /start را بزن.")
        return
    rank = db.execute(
        "SELECT COUNT(*) + 1 AS rank FROM users WHERE xp > ?", (user["xp"],)
    ).fetchone()["rank"]
    win_rate = round((user["wins"] / user["games"]) * 100) if user["games"] else 0
    await message.answer(
        f"👤 *پروفایل FunBoX*\n\n"
        f"نام: {user['name']}\n"
        f"امتیاز: *{user['xp']}* ⭐\n"
        f"رتبه: *#{rank}* 🏆\n"
        f"بازی‌ها: {user['games']}\n"
        f"بردها: {user['wins']}\n"
        f"نرخ موفقیت: {win_rate}%"
    )


async def show_leaderboard(message):
    rows = db.execute(
        "SELECT name, xp, wins FROM users ORDER BY xp DESC, wins DESC LIMIT 10"
    ).fetchall()
    if not rows:
        await message.answer("هنوز کسی در جدول رتبه‌بندی نیست.")
        return
    medals = ["🥇", "🥈", "🥉"]
    lines = ["🏆 *۱۰ بازیکن برتر FunBoX*\n"]
    for index, row in enumerate(rows, 1):
        medal = medals[index - 1] if index <= 3 else f"{index}."
        lines.append(f"{medal} {row['name']} — *{row['xp']}* امتیاز")
    await message.answer("\n".join(lines))


# -------------------- Games --------------------

QUIZ = [
    ("بزرگ‌ترین سیاره منظومه شمسی کدام است؟", ["مریخ", "مشتری", "زحل", "زمین"], "مشتری"),
    ("کدام زبان برای ساخت این ربات استفاده شده؟", ["Python", "Java", "C++", "HTML"], "Python"),
    ("پایتخت ژاپن کدام شهر است؟", ["کیوتو", "توکیو", "اوساکا", "ناگویا"], "توکیو"),
    ("عدد بعدی در دنباله ۲، ۴، ۸، ۱۶ چیست؟", ["۱۸", "۲۴", "۳۲", "۳۶"], "۳۲"),
    ("کدام سیاره به سیاره سرخ معروف است؟", ["زهره", "مریخ", "نپتون", "عطارد"], "مریخ"),
]
WORDS = ["برنامه", "ستاره", "کامپیوتر", "دانش", "بازی", "ربات", "پایتون"]


async def start_quiz(message):
    question, choices, answer = random.choice(QUIZ)
    set_state(message.from_user.id, "quiz", {"answer": answer})
    options = "   |   ".join(choices)
    await message.answer(
        f"🧠 *مسابقه اطلاعات*\n\n{question}\n\nگزینه‌ها:\n{options}\n\n"
        "پاسخت را دقیقاً به صورت متن بفرست."
    )


async def start_math(message):
    a = random.randint(7, 45)
    b = random.randint(3, 25)
    operation = random.choice(["+", "-", "×"])
    answer = a + b if operation == "+" else a - b if operation == "-" else a * b
    symbol = "×" if operation == "×" else operation
    set_state(message.from_user.id, "math", {"answer": str(answer)})
    await message.answer(
        f"➗ *چالش ریاضی*\n\nحاصل را حساب کن:\n\n*{a} {symbol} {b} = ?*\n\n"
        "جوابت را به صورت عدد بفرست."
    )


async def start_word(message):
    word = random.choice(WORDS)
    scrambled = "".join(random.sample(list(word), len(word)))
    while scrambled == word and len(word) > 1:
        scrambled = "".join(random.sample(list(word), len(word)))
    set_state(message.from_user.id, "word", {"answer": word})
    await message.answer(
        f"🔤 *حدس کلمه*\n\nحروف به‌هم‌ریخته:\n
*{'  '.join(scrambled)}*\n\n"
        "کلمه درست را بنویس."
    )


async def check_game_answer(message, state, payload):
    answer = str(payload.get("answer", "")).strip().casefold()
    guess = (message.text or "").strip().casefold()
    clear_state(message.from_user.id)
    if guess == answer:
        add_xp(message.from_user.id, 10, won=True)
        await message.answer("🎉 آفرین! پاسخ درست بود و *۱۰ امتیاز* گرفتی.")
    else:
        add_xp(message.from_user.id, 0, won=False)
        await message.answer(f"این بار درست نبود. پاسخ صحیح: *{payload.get('answer')}*")
    await message.answer("برای بازی دوباره از منوی «🎮 بازی‌ها» استفاده کن.")


# -------------------- Admin panel --------------------

async def admin_panel(message):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("⛔ دسترسی مجاز نیست.")
        return
    await message.answer(
        "🛠 *پنل مدیریت FunBoX*\n\n"
        "از گزینه‌ها برای مدیریت کاربران و پیام‌ها استفاده کن.",
        buttons=admin_keyboard(),
    )


async def admin_stats(message):
    total = db.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
    xp = db.execute("SELECT COALESCE(SUM(xp),0) AS n FROM users").fetchone()["n"]
    games = db.execute("SELECT COALESCE(SUM(games),0) AS n FROM users").fetchone()["n"]
    banned = db.execute("SELECT COUNT(*) AS n FROM bans").fetchone()["n"]
    await message.answer(
        f"📊 *آمار FunBoX*\n\nکاربران: {total}\nمجموع امتیازها: {xp}\n"
        f"بازی‌های انجام‌شده: {games}\nکاربران مسدود: {banned}"
    )


async def process_admin_input(message, state, payload):
    uid = message.from_user.id
    text = (message.text or "").strip()

    if state == "broadcast":
        clear_state(uid)
        users = db.execute("SELECT user_id FROM users").fetchall()
        sent = failed = 0
        await message.answer(f"📢 ارسال پیام برای {len(users)} کاربر شروع شد...")
        for row in users:
            try:
                await bot.send_message(chat_id=row["user_id"], text=text)
                sent += 1
                await asyncio.sleep(0.04)
            except Exception:
                failed += 1
        await message.answer(f"✅ ارسال تمام شد.\nموفق: {sent}\nناموفق: {failed}")
        return True

    if state == "add_xp":
        match = re.fullmatch(r"(\d+)\s+(\d+)", text)
        if not match:
            await message.answer("فرمت نادرست است. به شکل «شناسه مقدار» بفرست؛ مثلاً 123456 50")
            return True
        target, amount = map(int, match.groups())
        if not get_user(target):
            await message.answer("این کاربر هنوز ربات را /start نکرده است.")
        else:
            db.execute("UPDATE users SET xp=MAX(0, xp+?) WHERE user_id=?", (amount, target))
            db.commit()
            await message.answer(f"✅ {amount} امتیاز برای کاربر {target} ثبت شد.")
        clear_state(uid)
        return True

    if state in ("ban", "unban"):
        if not text.isdigit():
            await message.answer("فقط شناسه عددی کاربر را بفرست.")
            return True
        target = int(text)
        if state == "ban":
            db.execute(
                "INSERT OR REPLACE INTO bans(user_id, reason, created_at) VALUES(?, ?, ?)",
                (target, "مسدودسازی توسط مدیر", datetime.now().isoformat(timespec="seconds")),
            )
            db.commit()
            await message.answer(f"🚫 کاربر {target} مسدود شد.")
        else:
            db.execute("DELETE FROM bans WHERE user_id=?", (target,))
            db.commit()
            await message.answer(f"✅ مسدودیت کاربر {target} برداشته شد.")
        clear_state(uid)
        return True

    return False


# -------------------- Main message router --------------------

@dp.message(F.text)
async def all_text_messages(message):
    if not getattr(message, "from_user", None):
        return

    uid = message.from_user.id
    text = (message.text or "").strip()
    name = safe_name(message.from_user)
    username = getattr(message.from_user, "username", "") or ""
    save_user(uid, name, username)

    if is_banned(uid):
        await message.answer("⛔ دسترسی این حساب به FunBoX محدود شده است.")
        return

    # Admin input flows are private to admins and take priority over menu text.
    state, payload = get_state(uid)
    if uid in ADMIN_IDS and state in ("broadcast", "add_xp", "ban", "unban"):
        if await process_admin_input(message, state, payload):
            return

    if text in ("/start", "شروع"):
        if not await gate_message(message):
            return
        clear_state(uid)
        await message.answer(
            f"سلام {name}! 👋\n\n"
            "*به FunBoX خوش اومدی!* 🎮\n"
            "اینجا می‌تونی بازی کنی، امتیاز بگیری و در جدول برترین‌ها رقابت کنی.\n\n"
            "از منوی پایین یک بخش رو انتخاب کن.",
            buttons=main_keyboard(uid),
        )
        return

    if not await gate_message(message):
        return

    if text in ("/help", "ℹ️ راهنما"):
        await message.answer(
            "ℹ️ *راهنمای FunBoX*\n\n"
            "/start — شروع ربات\n"
            "/profile — پروفایل\n"
            "/leaderboard — رتبه‌بندی\n"
            "/games — بازی‌ها\n"
            "/daily — چالش روزانه\n"
            "/cancel — لغو عملیات جاری\n\n"
            "در بازی‌های دانستنی، ریاضی و حدس کلمه امتیاز می‌گیری."
        )
        return

    if text in ("/profile", "👤 پروفایل"):
        await show_profile(message)
        return

    if text in ("/leaderboard", "🏆 رتبه‌بندی"):
        await show_leaderboard(message)
        return

    if text in ("/games", "🎮 بازی‌ها"):
        clear_state(uid)
        await message.answer("🎮 *مرکز بازی‌ها*\nیکی از بازی‌ها رو انتخاب کن:", buttons=games_keyboard())
        return

    if text in ("/daily", "🎯 چالش روزانه"):
        today = date.today().isoformat()
        already = db.execute(
            "SELECT 1 FROM daily_claims WHERE user_id=? AND claim_date=?",
            (uid, today),
        ).fetchone()
        if already:
            await message.answer("چالش امروزت رو قبلاً انجام دادی. فردا دوباره سر بزن! 🌟")
        else:
            a, b = random.randint(10, 30), random.randint(2, 9)
            answer = a * b
            set_state(uid, "daily", {"answer": str(answer), "claim_date": today})
            await message.answer(f"🎯 *چالش روزانه*\n\nحاصل *{a} × {b}* چند می‌شود؟")
        return

    if text == "/cancel":
        clear_state(uid)
        await message.answer("عملیات لغو شد.", buttons=main_keyboard(uid))
        return

    if text == "🧠 مسابقه اطلاعات":
        await start_quiz(message)
        return

    if text == "➗ چالش ریاضی":
        await start_math(message)
        return

    if text == "🔤 حدس کلمه":
        await start_word(message)
        return

    if text == "⬅️ منوی اصلی":
        clear_state(uid)
        await message.answer("به منوی اصلی برگشتی.", buttons=main_keyboard(uid))
        return

    if text == "🛠 پنل مدیریت" or text == "/admin":
        await admin_panel(message)
        return

    if uid in ADMIN_IDS:
        if text == "📊 آمار ربات":
            await admin_stats(message)
            return
        if text == "📢 پیام همگانی":
            set_state(uid, "broadcast")
            await message.answer("متن پیام همگانی را بفرست. برای لغو /cancel را ارسال کن.")
            return
        if text == "➕ افزودن امتیاز":
            set_state(uid, "add_xp")
            await message.answer("شناسه کاربر و مقدار امتیاز را با فاصله بفرست؛ مثال: 123456 50")
            return
        if text == "🚫 مسدودسازی کاربر":
            set_state(uid, "ban")
            await message.answer("شناسه عددی کاربر را برای مسدودسازی بفرست.")
            return
        if text == "✅ رفع مسدودی":
            set_state(uid, "unban")
            await message.answer("شناسه عددی کاربر را برای رفع مسدودی بفرست.")
            return

    if state in ("quiz", "math", "word"):
        await check_game_answer(message, state, payload)
        return

    if state == "daily":
        if text == payload.get("answer"):
            db.execute(
                "INSERT OR IGNORE INTO daily_claims(user_id, claim_date) VALUES(?, ?)",
                (uid, payload["claim_date"]),
            )
            db.commit()
            add_xp(uid, 20, won=True)
            clear_state(uid)
            await message.answer("🏅 عالی بود! چالش روزانه رو حل کردی و *۲۰ امتیاز* گرفتی.")
        else:
            clear_state(uid)
            await message.answer("پاسخ درست نبود؛ چالش روزانه بعدی فردا در دسترسه.")
        return

    await message.answer(
        "متوجه نشدم! از دکمه‌های منو استفاده کن یا /help رو بزن.",
        buttons=main_keyboard(uid),
    )


# -------------------- Startup --------------------

def main():
    init_db()
    print("FunBoX is starting...")
    if not ADMIN_IDS:
        print("WARNING: ADMIN_IDS is empty; admin panel is disabled.")
    if REQUIRED_CHANNEL:
        print(f"Required channel check enabled: {REQUIRED_CHANNEL}")
    dp.run_polling(bot, skip_updates=True)


if __name__ == "__main__":
    main()

import asyncio
import os
import sqlite3
import re
from datetime import datetime, timedelta, timezone

from aiogram import Bot, Dispatcher
from aiogram.types import Message, ChatPermissions

TOKEN = os.getenv("BOT_TOKEN")
MAIN_ADMIN_ID = 5887489602

dp = Dispatcher()
DB = "goldbot.db"

DEFAULT_TRIGGERS = [
    ("коч братан", "бан"),
    ("сердцеед", "бан"),
    ("голдаа", "бан"),
    ("голдааа", "бан"),
    ("голдаааа", "бан"),
    ("голдааааа", "бан"),
    ("голдаааааа", "бан"),
    ("эль патрон", "бан"),
]


def normalize_trigger(value):
    return re.sub(r"[^а-яёa-z0-9]+", "", value.casefold())


def ensure_trigger_defaults(chat_id):
    with sqlite3.connect(DB) as con:
        cur = con.execute(
            "INSERT OR IGNORE INTO trigger_chats (chat_id) VALUES (?)",
            (chat_id,)
        )
        if cur.rowcount:
            con.executemany(
                "INSERT OR IGNORE INTO triggers (chat_id, phrase, punishment) "
                "VALUES (?, ?, ?)",
                [(chat_id, phrase, punishment)
                 for phrase, punishment in DEFAULT_TRIGGERS]
            )


def get_triggers(chat_id):
    with sqlite3.connect(DB) as con:
        return con.execute(
            "SELECT phrase, punishment FROM triggers "
            "WHERE chat_id=? ORDER BY phrase",
            (chat_id,)
        ).fetchall()


def clean_phrase(value):
    return " ".join(value.casefold().split())


def find_trigger(chat_id, message_text):
    text = message_text.casefold()
    for phrase, punishment in get_triggers(chat_id):
        words = re.findall(r"\w+", phrase.casefold())
        if not words:
            continue
        # Слово должно стоять отдельно: «бан» не сработает на «банк».
        # Между словами фразы допускаются пробелы и знаки препинания.
        pattern = (
            r"(?<!\w)"
            + r"[\W_]*".join(re.escape(w) for w in words)
            + r"(?!\w)"
        )
        if re.search(pattern, text):
            return phrase, punishment
    return None

DEFAULT_WARN_DAYS = 7
MAX_WARNS = 4
MAX_DURATION = 366 * 86400  # больше Telegram всё равно считает «навсегда»

RANKS = {
    "главный админ": 1,
    "админ": 2,
    "модератор": 3,
    "младший модератор": 4
}

RANK_NAMES = {
    1: "Главный админ",
    2: "Админ",
    3: "Модератор",
    4: "Младший модератор",
    0: "Пользователь"
}

PERMISSIONS = {
    "варн": 4,
    "разварн": 4,
    "мут": 3,
    "размут": 3,
    "бан": 2,
    "разбан": 2
}


def init_db():
    with sqlite3.connect(DB) as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS warns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER,
                user_id INTEGER,
                reason TEXT,
                created_at TEXT,
                expires_at TEXT,
                duration_text TEXT
            )
        """)
        columns = [
            row[1] for row in con.execute(
                "PRAGMA table_info(warns)"
            ).fetchall()
        ]
        if "duration_text" not in columns:
            con.execute(
                "ALTER TABLE warns ADD COLUMN duration_text TEXT"
            )
        con.execute("""
            UPDATE warns SET duration_text='7 дней'
            WHERE duration_text IS NULL
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS ranks (
                chat_id INTEGER,
                user_id INTEGER,
                rank INTEGER,
                PRIMARY KEY (chat_id, user_id)
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS known_chats (
                chat_id INTEGER PRIMARY KEY
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS triggers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                phrase TEXT NOT NULL,
                punishment TEXT NOT NULL,
                UNIQUE(chat_id, phrase)
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS trigger_chats (
                chat_id INTEGER PRIMARY KEY
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS usernames (
                username TEXT PRIMARY KEY,
                user_id INTEGER
            )
        """)
        # Старые триггеры приводим к нижнему регистру (SQLite NOCASE
        # не умеет в кириллицу), дубликаты удаляем.
        for trigger_id, phrase in con.execute(
            "SELECT id, phrase FROM triggers"
        ).fetchall():
            fixed = clean_phrase(phrase)
            if fixed != phrase:
                try:
                    con.execute(
                        "UPDATE triggers SET phrase=? WHERE id=?",
                        (fixed, trigger_id)
                    )
                except sqlite3.IntegrityError:
                    con.execute(
                        "DELETE FROM triggers WHERE id=?", (trigger_id,)
                    )


def get_rank(chat_id, user_id):
    if user_id == MAIN_ADMIN_ID and MAIN_ADMIN_ID != 0:
        return 1
    with sqlite3.connect(DB) as con:
        row = con.execute("""
            SELECT rank FROM ranks
            WHERE chat_id=? AND user_id=?
        """, (chat_id, user_id)).fetchone()
    return row[0] if row else 0


def set_rank(chat_id, user_id, rank):
    with sqlite3.connect(DB) as con:
        con.execute("""
            INSERT INTO ranks (chat_id, user_id, rank)
            VALUES (?, ?, ?)
            ON CONFLICT(chat_id, user_id)
            DO UPDATE SET rank=excluded.rank
        """, (chat_id, user_id, rank))


def remove_rank(chat_id, user_id):
    if user_id == MAIN_ADMIN_ID:
        return False
    with sqlite3.connect(DB) as con:
        con.execute("""
            DELETE FROM ranks
            WHERE chat_id=? AND user_id=?
        """, (chat_id, user_id))
    return True


def clear_all_ranks(chat_id):
    with sqlite3.connect(DB) as con:
        rows = con.execute(
            "SELECT user_id FROM ranks WHERE chat_id=?", (chat_id,)
        ).fetchall()
        con.execute("DELETE FROM ranks WHERE chat_id=?", (chat_id,))
    return [row[0] for row in rows]


def has_permission(chat_id, user_id, command):
    rank = get_rank(chat_id, user_id)
    if command in ("выдать ранг", "снять ранг"):
        return rank == 1
    if command == "снять полномочия":
        return rank in (1, 2, 3, 4)
    required = PERMISSIONS.get(command)
    if required is None:
        return False
    return rank != 0 and rank <= required


def display_user(user):
    return "@" + user.username if user.username else user.full_name


def parse_duration(text):
    match = re.match(
        r"^(\d+)\s*"
        r"(дней|день|дня|д|часов|часа|час|ч|"
        r"минут|минута|минуты|мин)"
        r"(?=\s|$)",
        text.lower()
    )
    if not match:
        return None, None, text
    amount = int(match.group(1))
    unit = match.group(2)
    if amount < 1:
        return None, None, text
    if unit in ("дней", "день", "дня", "д"):
        seconds = amount * 86400
    elif unit in ("часов", "часа", "час", "ч"):
        seconds = amount * 3600
    else:
        seconds = amount * 60
    if seconds > MAX_DURATION:
        return -1, None, text
    return seconds, match.group(0).strip(), text[match.end():].strip()


def add_warn(chat_id, user_id, reason, duration_seconds, duration_text):
    now = datetime.now(timezone.utc)
    expires = now + timedelta(seconds=duration_seconds)
    with sqlite3.connect(DB) as con:
        con.execute("""
            INSERT INTO warns
            (chat_id, user_id, reason, created_at, expires_at, duration_text)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            chat_id, user_id, reason, now.isoformat(),
            expires.isoformat(), duration_text
        ))
        count = con.execute("""
            SELECT COUNT(*) FROM warns
            WHERE chat_id=? AND user_id=? AND expires_at>?
        """, (chat_id, user_id, now.isoformat())).fetchone()[0]
    return count


def get_warns(chat_id, user_id):
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(DB) as con:
        return con.execute("""
            SELECT reason, duration_text, created_at
            FROM warns
            WHERE chat_id=? AND user_id=? AND expires_at>?
            ORDER BY id
        """, (chat_id, user_id, now)).fetchall()


def remove_warn(chat_id, user_id):
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(DB) as con:
        row = con.execute("""
            SELECT id FROM warns
            WHERE chat_id=? AND user_id=? AND expires_at>?
            ORDER BY id DESC LIMIT 1
        """, (chat_id, user_id, now)).fetchone()
        if row:
            con.execute("DELETE FROM warns WHERE id=?", (row[0],))
    return row is not None


def clear_warns(chat_id, user_id):
    with sqlite3.connect(DB) as con:
        con.execute(
            "DELETE FROM warns WHERE chat_id=? AND user_id=?",
            (chat_id, user_id)
        )


async def issue_warn(bot, chat_id, user_id, reason,
                     duration_seconds, duration_text, name="Пользователь"):
    """Выдаёт варн. Возвращает True, если из-за него участника забанили."""
    count = add_warn(
        chat_id, user_id, reason, duration_seconds, duration_text
    )
    if count >= MAX_WARNS:
        try:
            await bot.ban_chat_member(chat_id, user_id)
            clear_warns(chat_id, user_id)
            remove_rank(chat_id, user_id)  # забанили — ранг снимаем
            await bot.send_message(
                chat_id,
                f"⛔ {name} получил {MAX_WARNS} варна и был забанен.\n"
                "Господь, прими его грешную душу."
            )
            return True
        except Exception as e:
            print("Ошибка автоматического бана:", e)
            await bot.send_message(
                chat_id, f"Не удалось выполнить автоматический бан: {e}"
            )
            return False
    await bot.send_message(
        chat_id,
        f"⚠️ ВЫДАН ВАРН\n"
        f"Пользователь: {name}\n"
        f"Варны: {count}/{MAX_WARNS}\n"
        f"Причина: {reason}\n"
        f"Срок: {duration_text}"
    )
    return False


async def is_telegram_admin(message, user_id):
    member = await message.bot.get_chat_member(message.chat.id, user_id)
    return member.status in ("administrator", "creator")


async def get_target(message):
    if not message.reply_to_message:
        await message.answer("Ответь командой на сообщение пользователя.")
        return None
    user = message.reply_to_message.from_user
    if not user or user.is_bot:
        await message.answer("Не удалось определить пользователя.")
        return None
    return user


def find_user_id(arg):
    """ID по числу или по @username (если человек уже писал в чат)."""
    arg = arg.strip().lstrip("@")
    if not arg:
        return None
    if arg.isdigit():
        return int(arg)
    with sqlite3.connect(DB) as con:
        row = con.execute(
            "SELECT user_id FROM usernames WHERE username=?",
            (arg.lower(),)
        ).fetchone()
    return row[0] if row else None


async def strip_user(bot, chat_id, user_id):
    remove_rank(chat_id, user_id)
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        if member.status == "administrator":
            await bot.promote_chat_member(
                chat_id=chat_id,
                user_id=user_id,
                can_manage_chat=False,
                can_delete_messages=False,
                can_manage_video_chats=False,
                can_restrict_members=False,
                can_promote_members=False,
                can_change_info=False,
                can_invite_users=False,
                can_pin_messages=False,
                can_post_messages=False,
                can_edit_messages=False,
                can_manage_topics=False,
                can_post_stories=False,
                can_edit_stories=False,
                can_delete_stories=False,
            )
    except Exception as e:
        print(f"Не удалось снять Telegram-админку у {user_id}: {e}")


async def apply_trigger(message, text):
    """Проверяет текст на триггеры. True — сообщение нарушило правило."""
    chat_id = message.chat.id
    user_id = message.from_user.id
    matched = find_trigger(chat_id, text)
    if not matched:
        return False
    # Администрация бота и админы Telegram под триггеры не попадают.
    if get_rank(chat_id, user_id) != 0:
        return False
    try:
        if await is_telegram_admin(message, user_id):
            return False
    except Exception as e:
        print("Не удалось проверить статус участника:", e)
        return False

    phrase, punishment = matched
    name = display_user(message.from_user)
    try:
        await message.delete()
    except Exception as e:
        print("Не удалось удалить сообщение:", e)

    try:
        result = None
        if punishment == "бан":
            await message.bot.ban_chat_member(chat_id, user_id)
            clear_warns(chat_id, user_id)
            result = f"⛔ {name} забанен за триггер «{phrase}»."
        elif punishment == "мут":
            until = datetime.now(timezone.utc) + timedelta(minutes=30)
            await message.bot.restrict_chat_member(
                chat_id, user_id,
                permissions=ChatPermissions(can_send_messages=False),
                until_date=until
            )
            result = f"🔇 {name} получил мут на 30 минут за триггер «{phrase}»."
        else:
            # issue_warn сам пишет в чат про варн или про автобан
            await issue_warn(
                message.bot, chat_id, user_id,
                f"Триггер: {phrase}",
                DEFAULT_WARN_DAYS * 86400,
                "7 дней",
                name
            )
        if result:
            await message.bot.send_message(chat_id, result)
    except Exception as e:
        print("Не удалось выполнить наказание за триггер:", e)
        await message.bot.send_message(
            chat_id, f"Не удалось выполнить наказание за триггер: {e}"
        )
    return True


async def rank_allows_target(message, target):
    issuer_rank = get_rank(message.chat.id, message.from_user.id)
    target_rank = get_rank(message.chat.id, target.id)
    if target_rank != 0 and target_rank <= issuer_rank:
        await message.answer(
            "⛔ Нельзя выдавать наказания участникам с равным или более высоким рангом."
        )
        return False
    return True


@dp.edited_message()
async def edited_moderation(message: Message):
    # Отредактированное сообщение тоже проверяем на триггеры.
    if not message.from_user or message.from_user.is_bot:
        return
    if message.chat.type not in ("group", "supergroup"):
        return
    raw = message.text or message.caption
    if not raw:
        return
    ensure_trigger_defaults(message.chat.id)
    await apply_trigger(message, raw.strip())


@dp.message()
async def moderation(message: Message):
    if not message.from_user or message.from_user.is_bot:
        return
    if message.chat.type not in ("group", "supergroup"):
        return
    raw = message.text or message.caption  # подпись к фото/видео тоже проверяем
    if not raw:
        return

    text = raw.strip()
    lower = text.lower()
    user_id = message.from_user.id
    chat_id = message.chat.id

    # Запоминаем группы, в которых бот уже видел сообщения,
    # чтобы сообщать о запуске и штатной остановке.
    with sqlite3.connect(DB) as con:
        con.execute(
            "INSERT OR IGNORE INTO known_chats (chat_id) VALUES (?)",
            (chat_id,)
        )
        if message.from_user.username:
            con.execute(
                "INSERT OR REPLACE INTO usernames (username, user_id) "
                "VALUES (?, ?)",
                (message.from_user.username.lower(), user_id)
            )

    # Триггеры проверяются ПЕРВЫМИ, до любых команд.
    ensure_trigger_defaults(chat_id)
    if await apply_trigger(message, text):
        return

    # Дальше работают только текстовые сообщения.
    if not message.text:
        return

    # Справка доступна главному админу и админу.
    if lower == "команды":
        if get_rank(chat_id, user_id) not in (1, 2):
            await message.answer(
                "⛔ Команда «команды» доступна главному админу и админу."
            )
            return
        await message.answer(
            "📜 КОМАНДЫ TDS BOT\n\n"
            "⚠️ НАКАЗАНИЯ:\n"
            "варн — выдать предупреждение (ответом на сообщение)\n"
            "варны — посмотреть свои варны или варны участника (ответом)\n"
            "разварн — снять последний варн (ответом)\n"
            "мут 30 минут — ограничить отправку сообщений (ответом)\n"
            "размут — снять мут (ответом)\n"
            "бан — заблокировать участника (ответом)\n"
            "разбан — снять бан (ответом на сообщение или «разбан @username» / «разбан ID»)\n\n"
            "👑 УПРАВЛЕНИЕ РАНГАМИ:\n"
            "мой ранг — посмотреть свой ранг\n"
            "кто админ — список администрации\n"
            "выдать ранг [название] — выдать ранг (ответом)\n"
            "снять ранг — снять ранг (ответом)\n"
            "снять полномочия — снять свои полномочия (главный админ: «снять полномочия @username» или ответом — у другого)\n\n"
            "📋 СПРАВКА:\n"
            "команды — показать этот список\n"
            "триггеры — показать весь список триггеров и наказаний\n"
            "+триггер фраза\nбан/мут/варн — добавить триггер (вторая строка — наказание)\n"
            "-триггер фраза — удалить триггер"
        )
        return

    if lower == "триггеры":
        rows = get_triggers(chat_id)
        if not rows:
            await message.answer("🚫 Список триггеров пуст.")
        else:
            result = "🚫 СПИСОК ТРИГГЕРОВ\n\n"
            result += "\n".join(
                f"• {phrase} — {punishment}" for phrase, punishment in rows
            )
            await message.answer(result)
        return

    if lower.startswith("+триггер"):
        if get_rank(chat_id, user_id) not in (1, 2):
            await message.answer("⛔ Добавлять триггеры может только главный админ или админ.")
            return

        lines = text.splitlines()
        first_parts = lines[0].split(maxsplit=1)
        phrase = first_parts[1].strip() if len(first_parts) > 1 else ""
        punishment = lines[1].strip().lower() if len(lines) > 1 else ""
        # Also accept the compact form: +триггер фраза бан
        if not punishment and phrase:
            bits = phrase.rsplit(maxsplit=1)
            if len(bits) == 2 and bits[1].lower() in ("бан", "мут", "варн"):
                phrase, punishment = bits[0], bits[1].lower()

        if not phrase or not punishment:
            await message.answer(
                "Формат:\n+триггер слово или фраза\nбан / мут / варн"
            )
            return
        if punishment not in ("бан", "мут", "варн"):
            await message.answer("Наказание должно быть: бан, мут или варн.")
            return
        if len(phrase) > 100 or not normalize_trigger(phrase):
            await message.answer("Укажи корректное слово или фразу (до 100 символов).")
            return
        phrase = clean_phrase(phrase)

        try:
            with sqlite3.connect(DB) as con:
                con.execute(
                    "INSERT INTO triggers (chat_id, phrase, punishment) VALUES (?, ?, ?)",
                    (chat_id, phrase, punishment)
                )
            await message.answer(f"✅ Триггер «{phrase}» добавлен. Наказание: {punishment}.")
        except sqlite3.IntegrityError:
            await message.answer("Такой триггер уже есть в списке.")
        return

    if lower.startswith("-триггер"):
        if get_rank(chat_id, user_id) not in (1, 2):
            await message.answer("⛔ Удалять триггеры может только главный админ или админ.")
            return
        phrase = clean_phrase(text[len("-триггер"):])
        if not phrase:
            await message.answer("Формат: -триггер слово или фраза")
            return
        with sqlite3.connect(DB) as con:
            cur = con.execute(
                "DELETE FROM triggers WHERE chat_id=? AND phrase=?",
                (chat_id, phrase)
            )
        if cur.rowcount:
            await message.answer(f"✅ Триггер «{phrase}» удалён.")
        else:
            await message.answer("Такого триггера нет в списке.")
        return

    # ---------- КОМАНДЫ РАНГОВ ----------
    if lower == "мой ранг":
        rank = get_rank(chat_id, user_id)
        await message.answer(f"Твой ранг: {RANK_NAMES[rank]}.")
        return

    if lower == "кто админ":
        with sqlite3.connect(DB) as con:
            rows = con.execute("""
                SELECT user_id, rank FROM ranks
                WHERE chat_id=?
                ORDER BY rank, user_id
            """, (chat_id,)).fetchall()

        members = {1: [], 2: [], 3: [], 4: []}
        if MAIN_ADMIN_ID != 0:
            members[1].append(str(MAIN_ADMIN_ID))
        for uid, rank in rows:
            if rank in members and uid != MAIN_ADMIN_ID:
                members[rank].append(str(uid))

        labels = {
            1: ("👑 Главный админ", "👑 Главные админы"),
            2: ("🛡 Админ", "🛡 Админы"),
            3: ("🔨 Модератор", "🔨 Модераторы"),
            4: ("🔰 Младший модератор", "🔰 Младшие модераторы")
        }
        result = "📋 АДМИНИСТРАЦИЯ\n\n"
        for rank in (1, 2, 3, 4):
            ids = members[rank]
            title = labels[rank][0] if len(ids) == 1 else labels[rank][1]
            names = []
            for uid in ids:
                try:
                    member = await message.bot.get_chat_member(chat_id, int(uid))
                    names.append(display_user(member.user))
                except Exception:
                    names.append(f"ID {uid}")
            result += title + " — "
            result += ", ".join(names) if names else "нет"
            result += "\n"
        await message.answer(result)
        return

    if lower.startswith("выдать ранг"):
        if get_rank(chat_id, user_id) != 1:
            await message.answer(
                "⛔ Только главный админ может выдавать ранги."
            )
            return
        rank_name = lower[len("выдать ранг"):].strip()
        if rank_name not in RANKS:
            await message.answer(
                "Укажи ранг:\nглавный админ\nадмин\nмодератор\n"
                "младший модератор"
            )
            return
        target = await get_target(message)
        if not target:
            return
        if target.id == MAIN_ADMIN_ID:
            await message.answer("Это основной главный админ.")
            return
        rank = RANKS[rank_name]
        set_rank(chat_id, target.id, rank)
        await message.answer(
            f"✅ {display_user(target)} получил ранг {RANK_NAMES[rank]}."
        )
        return

    if lower == "снять ранг":
        if get_rank(chat_id, user_id) != 1:
            await message.answer(
                "⛔ Только главный админ может снимать ранги."
            )
            return
        target = await get_target(message)
        if not target:
            return
        if not remove_rank(chat_id, target.id):
            await message.answer(
                "Нельзя снять основной ранг главного админа."
            )
            return
        await message.answer(f"✅ Ранг снят с {display_user(target)}.")
        return

    if lower.startswith("снять полномочия"):
        rank = get_rank(chat_id, user_id)
        if rank == 0:
            await message.answer(
                "Только участники администрации могут снимать полномочия."
            )
            return
        rest = text[len("снять полномочия"):].strip()

        if message.reply_to_message or rest:
            # У другого человека полномочия снимает только главный админ.
            if rank != 1:
                await message.answer(
                    "⛔ Снимать полномочия у других может только главный админ."
                )
                return
            if message.reply_to_message:
                replied = message.reply_to_message.from_user
                target_id = replied.id if replied else None
            else:
                target_id = find_user_id(rest.split()[0])
            if not target_id:
                await message.answer(
                    "Не нашёл такого пользователя. Ответь командой на его "
                    "сообщение или укажи ID."
                )
                return
        else:
            target_id = user_id  # без указания — снимаем с себя

        if target_id == MAIN_ADMIN_ID:
            await message.answer(
                "У основного главного админа полномочия снять нельзя."
            )
            return
        await strip_user(message.bot, chat_id, target_id)
        await message.answer("✅ Полномочия сняты.")
        return

    # ---------- ВАРНЫ ДОСТУПНЫ ВСЕМ ----------
    parts = text.split(maxsplit=1)
    command = parts[0].lower()
    args = parts[1] if len(parts) > 1 else ""

    if command == "варны":
        target = (
            await get_target(message)
            if message.reply_to_message else message.from_user
        )
        if not target:
            return
        warns = get_warns(chat_id, target.id)
        if not warns:
            await message.answer("У пользователя нет действующих варнов.")
            return
        result = f"📋 ВАРНЫ: {display_user(target)}\n\n"
        for i, warn in enumerate(warns, 1):
            reason, duration, created = warn
            date = datetime.fromisoformat(created).strftime("%d.%m.%y")
            result += f"{i}. {reason} — {duration}\n   Выдан: {date}\n\n"
        result += f"Всего: {len(warns)}/{MAX_WARNS}"
        await message.answer(result)
        return

    # ---------- КОМАНДЫ МОДЕРАЦИИ ----------
    moderation_commands = {
        "варн", "разварн", "мут", "размут", "бан", "разбан"
    }
    if command not in moderation_commands:
        return
    # Обычным участникам на слова «бан», «мут» и т.п. бот не отвечает.
    if get_rank(chat_id, user_id) == 0:
        return

    # ---------- ПРОВЕРКА ПРАВ ----------
    if not has_permission(chat_id, user_id, command):
        await message.answer(
            "⛔ У тебя недостаточно прав для этой команды."
        )
        return

    if command == "варн":
        target = await get_target(message)
        if not target:
            return
        if not await rank_allows_target(message, target):
            return
        seconds, duration_text, reason = parse_duration(args)
        if seconds == -1:
            await message.answer("⛔ Максимальный срок — 366 дней.")
            return
        if seconds is None:
            seconds = DEFAULT_WARN_DAYS * 86400
            duration_text = "7 дней"
            reason = args or "Нарушение правил"
        reason = reason or "Нарушение правил"
        await issue_warn(
            message.bot, chat_id, target.id,
            reason, seconds, duration_text, display_user(target)
        )

    elif command == "разварн":
        target = await get_target(message)
        if not target:
            return
        if remove_warn(chat_id, target.id):
            await message.answer("✅ Варн снят.")
        else:
            await message.answer("У пользователя нет действующих варнов.")

    elif command == "мут":
        target = await get_target(message)
        if not target:
            return
        if not await rank_allows_target(message, target):
            return
        seconds, duration_text, rest = parse_duration(args)
        if seconds == -1:
            await message.answer("⛔ Максимальный срок — 366 дней.")
            return
        if seconds is None:
            await message.answer(
                "Укажи срок: мут 30 минут, мут 2 часа или мут 3 дня."
            )
            return
        until = datetime.now(timezone.utc) + timedelta(seconds=seconds)
        try:
            await message.bot.restrict_chat_member(
                chat_id, target.id,
                permissions=ChatPermissions(can_send_messages=False),
                until_date=until
            )
            await message.answer(
                f"🔇 {display_user(target)} получил мут на {duration_text}."
            )
        except Exception as e:
            await message.answer(f"Ошибка: {e}")

    elif command == "размут":
        target = await get_target(message)
        if not target:
            return
        try:
            member = await message.bot.get_chat_member(chat_id, target.id)
            if member.status != "restricted" or getattr(
                member, "can_send_messages", True
            ):
                await message.answer("Пользователь не замучен.")
                return
            # Возвращаем права, которые в этой группе стоят по умолчанию.
            chat = await message.bot.get_chat(chat_id)
            permissions = chat.permissions
            if permissions is None or not permissions.can_send_messages:
                permissions = ChatPermissions(
                    can_send_messages=True,
                    can_send_audios=True,
                    can_send_documents=True,
                    can_send_photos=True,
                    can_send_videos=True,
                    can_send_video_notes=True,
                    can_send_voice_notes=True,
                    can_send_polls=True,
                    can_send_other_messages=True,
                    can_add_web_page_previews=True
                )
            await message.bot.restrict_chat_member(
                chat_id, target.id, permissions=permissions
            )
            await message.answer(f"🔊 Мут снят с {display_user(target)}.")
        except Exception as e:
            await message.answer(f"Ошибка: {e}")

    elif command == "бан":
        target = await get_target(message)
        if not target:
            return
        if not await rank_allows_target(message, target):
            return
        try:
            await message.bot.ban_chat_member(chat_id, target.id)
            clear_warns(chat_id, target.id)
            remove_rank(chat_id, target.id)  # забанили — ранг снимаем
            await message.answer(
                f"⛔ {display_user(target)} забанен.\nТак ему и надо."
            )
        except Exception as e:
            await message.answer(f"Ошибка: {e}")

    elif command == "разбан":
        if message.reply_to_message:
            replied = message.reply_to_message.from_user
            target_id = replied.id if replied else None
        else:
            target_id = find_user_id(args.split()[0]) if args else None
        if not target_id:
            await message.answer(
                "Ответь командой на сообщение пользователя или укажи "
                "его ID / @username: разбан @username"
            )
            return
        try:
            # only_if_banned: не выкидывать из чата того, кто не в бане
            await message.bot.unban_chat_member(
                chat_id, target_id, only_if_banned=True
            )
            await message.answer("✅ Пользователь разбанен.")
        except Exception as e:
            await message.answer(f"Ошибка: {e}")


async def notify_known_chats(bot: Bot, text: str):
    with sqlite3.connect(DB) as con:
        chat_ids = [row[0] for row in con.execute(
            "SELECT chat_id FROM known_chats"
        ).fetchall()]

    for chat_id in chat_ids:
        try:
            await bot.send_message(chat_id, text)
        except Exception as e:
            print(f"Не удалось отправить статус в чат {chat_id}: {e}")


async def handle_health_check(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
):
    try:
        request = await asyncio.wait_for(reader.readline(), timeout=5)
        parts = request.decode("latin-1").split()
        if len(parts) == 3:
            method, path, _ = parts
            healthy = method == "GET" and path.split("?", 1)[0] in ("/", "/health")
        else:
            healthy = False
    except TimeoutError:
        healthy = False

    status = "200 OK" if healthy else "404 Not Found"
    body = b"OK" if healthy else b"Not Found"
    response = (
        f"HTTP/1.1 {status}\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode("ascii") + body
    writer.write(response)
    await writer.drain()
    writer.close()
    await writer.wait_closed()


async def main():
    if not TOKEN:
        raise RuntimeError("Укажи токен Telegram в переменной окружения BOT_TOKEN.")
    if MAIN_ADMIN_ID == 0:
        raise RuntimeError("Сначала укажи свой Telegram ID в MAIN_ADMIN_ID.")
    init_db()
    bot = Bot(token=TOKEN)
    port = int(os.getenv("PORT", "10000"))
    server = await asyncio.start_server(handle_health_check, "0.0.0.0", port)
    try:
        print(f"HTTP health check доступен на порту {port}")
        async with server:
            await bot.delete_webhook(drop_pending_updates=True)
            await notify_known_chats(bot, "🟢 GoldBot активен!")
            print("GoldBot запущен!")
            await dp.start_polling(bot)
    finally:
        # Срабатывает при штатной остановке, например Ctrl+C.
        await notify_known_chats(bot, "🔴 GoldBot неактивен!")
        await bot.session.close()


def run():
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("GoldBot остановлен.")


if __name__ == "__main__":
    run()


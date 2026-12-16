
import os
import sqlite3
import requests
import json
import html
import base64
import copy
import difflib
import queue
import random
import re
import threading
import time
from contextlib import closing
from zoneinfo import ZoneInfo
import mimetypes
import io
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime
try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None
import telebot
import telebot.apihelper as apihelper

from telebot.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButton,
    InputMediaDocument,
    InputMediaPhoto,
    InputMediaVideo,
    InputMediaAudio
)

from uase_telegram_bridge import (
    handle_start,
    handle_file,
    handle_cancel
)


# ==================================================
# 1. BOT SETTINGS
# ==================================================

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "1153829962"))

if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN is missing!")

if ADMIN_ID == 0:
    raise ValueError("Invalid ADMIN_ID!")


# ==================================================
# 2. CLOUDFLARE TELEGRAM CONNECTION
# ==================================================

WORKER_URL = "https://aliak-telegram-proxy.aaa062066.workers.dev"
ACCESS_KEY = os.getenv("CF_ACCESS_KEY")

if not ACCESS_KEY:
    raise ValueError("CF_ACCESS_KEY is missing!")

# Route Telegram Bot API requests through the Cloudflare Worker.
apihelper.API_URL = WORKER_URL + "/" + ACCESS_KEY + "/bot{0}/{1}"
apihelper.FILE_URL = WORKER_URL + "/" + ACCESS_KEY + "/file/bot{0}/{1}"
apihelper.proxy = None

bot = telebot.TeleBot(
    BOT_TOKEN,
    threaded=False
)

print("Cloudflare connection configured.")
print(f"PDF text extraction: {'enabled' if PdfReader is not None else 'DISABLED (pypdf missing)'}")


# ==================================================
# 3. SUBJECTS
# ==================================================

# Keep these exact names unchanged because they are also used as database keys.
# Their order controls the two-column subject menu.
SUBJECTS = [
    "الهوائيات وانتشار الموجات 〰️📡",
    "أنظمة الطائرة 🛩️⚙️",
    "التحليلات العددية 🔢",
    "الاتصالات التماثلية 〰️📻",
    "مختبر الاتصالات التماثلية 〰️📻",
    "الاهتزازات والضوضاء 📳🔊",
    "مختبر اهتزازات 📳🔊",
    "نظرية السيطرة 🕹️",
    "ديناميك الطائرة 🌀🛩️"
]


# ==================================================
# 4. DATABASE
# ==================================================

DATA_DIR = "/data"

os.makedirs(DATA_DIR, exist_ok=True)

DB_PATH = os.path.join(DATA_DIR, "lectures.db")

conn = sqlite3.connect(
    DB_PATH,
    timeout=30
)

conn.execute("PRAGMA busy_timeout = 30000")

conn.execute("""
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject TEXT NOT NULL,
    file_id TEXT NOT NULL,
    file_type TEXT NOT NULL,
    file_name TEXT
)
""")

conn.commit()

# Additional platform tables. Existing tables and user records are preserved; no reset/drop operations are used.
conn.executescript("""
CREATE TABLE IF NOT EXISTS students (
    user_id INTEGER PRIMARY KEY,
    full_name TEXT,
    username TEXT,
    stage INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS favorites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    file_row_id INTEGER NOT NULL,
    UNIQUE(user_id, file_row_id)
);
CREATE TABLE IF NOT EXISTS schedule_board (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    file_id TEXT NOT NULL,
    file_type TEXT NOT NULL,
    file_name TEXT,
    updated_at TEXT NOT NULL,
    updated_by INTEGER NOT NULL
);
""")
conn.commit()

# AI usage and settings are additive tables. Existing lecture/file data is untouched.
conn.executescript("""
CREATE TABLE IF NOT EXISTS ai_usage (
    usage_date TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    successful_requests INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (usage_date, user_id)
);
CREATE TABLE IF NOT EXISTS ai_settings (
    setting_key TEXT PRIMARY KEY,
    setting_value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_provider_state (
    provider TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    blocked_until REAL NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
""")
conn.commit()

# Hard Study Quiz tables. These are additive and never modify existing student/file tables.
conn.executescript("""
CREATE TABLE IF NOT EXISTS quiz_questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject TEXT NOT NULL,
    file_row_id INTEGER,
    question_type TEXT NOT NULL CHECK(question_type IN ('mcq','tf','fill')) ,
    question_text TEXT NOT NULL,
    explanation TEXT NOT NULL DEFAULT '',
    points REAL NOT NULL DEFAULT 1,
    created_by INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS quiz_options (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question_id INTEGER NOT NULL,
    option_text TEXT NOT NULL,
    is_correct INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(question_id) REFERENCES quiz_questions(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS quiz_accepted_answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question_id INTEGER NOT NULL,
    answer_text TEXT NOT NULL,
    FOREIGN KEY(question_id) REFERENCES quiz_questions(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS quiz_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    subject TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'in_progress',
    total_questions INTEGER NOT NULL,
    score REAL NOT NULL DEFAULT 0,
    reveal_mode TEXT NOT NULL DEFAULT 'end',
    question_ids TEXT NOT NULL,
    current_index INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS quiz_answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    attempt_id INTEGER NOT NULL,
    question_id INTEGER NOT NULL,
    answer_text TEXT NOT NULL DEFAULT '',
    is_correct INTEGER NOT NULL DEFAULT 0,
    points_awarded REAL NOT NULL DEFAULT 0,
    answered_at TEXT NOT NULL,
    UNIQUE(attempt_id, question_id),
    FOREIGN KEY(attempt_id) REFERENCES quiz_attempts(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS quiz_public_ids (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL UNIQUE,
    public_alias TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS quiz_import_staging (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_by INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS quiz_ai_jobs (
    job_id TEXT PRIMARY KEY,
    subject TEXT NOT NULL,
    admin_id INTEGER NOT NULL,
    requested_count INTEGER NOT NULL,
    chunks_json TEXT NOT NULL,
    next_chunk INTEGER NOT NULL DEFAULT 0,
    generated_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    last_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
""")
conn.commit()

# Backward-compatible, additive migrations for databases created by older
# Hard Study versions. Never drop/recreate user data tables.
def _quiz_ensure_columns(table_name, required_columns):
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}
    for column_name, column_definition in required_columns.items():
        if column_name not in existing:
            conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_definition}")
            existing.add(column_name)
    return existing

quiz_question_columns = _quiz_ensure_columns("quiz_questions", {
    "subject": "TEXT NOT NULL DEFAULT ''",
    "file_row_id": "INTEGER",
    "question_type": "TEXT NOT NULL DEFAULT 'mcq'",
    "question_text": "TEXT NOT NULL DEFAULT ''",
    "explanation": "TEXT NOT NULL DEFAULT ''",
    "points": "REAL NOT NULL DEFAULT 1",
    "created_by": "INTEGER NOT NULL DEFAULT 0",
    "created_at": "TEXT NOT NULL DEFAULT ''",
    "is_active": "INTEGER NOT NULL DEFAULT 1",
    "difficulty": "TEXT NOT NULL DEFAULT 'medium'",
    "source_page": "INTEGER",
    "source_evidence": "TEXT NOT NULL DEFAULT ''",
    "generation_source": "TEXT NOT NULL DEFAULT 'manual'",
})
# Recover the subject for older lecture-linked questions where possible.
if "subject" in quiz_question_columns and "file_row_id" in quiz_question_columns:
    conn.execute("""
        UPDATE quiz_questions
        SET subject = COALESCE((
            SELECT files.subject FROM files
            WHERE files.id = quiz_questions.file_row_id
        ), '')
        WHERE subject = '' AND file_row_id IS NOT NULL
    """)

# Older quiz_attempts tables may predate created_at (or other later fields).
_quiz_ensure_columns("quiz_attempts", {
    "user_id": "INTEGER NOT NULL DEFAULT 0",
    "subject": "TEXT NOT NULL DEFAULT ''",
    "status": "TEXT NOT NULL DEFAULT 'finished'",
    "total_questions": "INTEGER NOT NULL DEFAULT 0",
    "score": "REAL NOT NULL DEFAULT 0",
    "reveal_mode": "TEXT NOT NULL DEFAULT 'end'",
    "question_ids": "TEXT NOT NULL DEFAULT '[]'",
    "current_index": "INTEGER NOT NULL DEFAULT 0",
    "created_at": "TEXT NOT NULL DEFAULT ''",
    "finished_at": "TEXT",
})

_quiz_ensure_columns("quiz_import_staging", {
    "batch_id": "TEXT NOT NULL DEFAULT ''",
    "subject": "TEXT NOT NULL DEFAULT ''",
    "payload_json": "TEXT NOT NULL DEFAULT '{}'",
    "created_by": "INTEGER NOT NULL DEFAULT 0",
    "status": "TEXT NOT NULL DEFAULT 'pending'",
    "created_at": "TEXT NOT NULL DEFAULT ''",
    "file_row_id": "INTEGER",
})

conn.commit()

# Indexes are intentionally created only after every legacy column is present.
conn.execute("CREATE INDEX IF NOT EXISTS idx_quiz_questions_subject ON quiz_questions(subject, is_active)")
conn.execute("CREATE INDEX IF NOT EXISTS idx_quiz_questions_file ON quiz_questions(file_row_id, is_active)")
conn.execute("CREATE INDEX IF NOT EXISTS idx_quiz_attempts_user ON quiz_attempts(user_id, created_at)")
conn.execute("CREATE INDEX IF NOT EXISTS idx_quiz_import_batch ON quiz_import_staging(batch_id, status, id)")
conn.commit()

print("Database initialized:", DB_PATH)


# ==================================================
# 5. STATES
# ==================================================

add_mode = {}
current_screen = {}
bot_messages = {}
selected_files = {}
delete_ui_message = {}

registration_mode = {}
search_mode = {}
ai_mode = {}
schedule_upload_mode = {}
quiz_admin_state = {}
quiz_admin_scope = {}
quiz_pdf_import_mode = {}
quiz_ai_setup_state = {}
quiz_setup_state = {}
quiz_runtime = {}
quiz_fill_mode = {}
ai_history = {}
ai_context = {}
ai_pending_users = set()
ai_pending_lock = threading.Lock()
ai_last_request_at = {}
index_setup_state = {}
ai_job_queue = queue.Queue()
AI_WORKER_COUNT = 2
AI_BAGHDAD_TZ = ZoneInfo("Asia/Baghdad")


# ==================================================
# 6. ADMIN CHECK
# ==================================================

def is_admin(user_id):
    return user_id == ADMIN_ID


# ==================================================
# 7. MESSAGE MANAGEMENT
# ==================================================

def send_tracked(chat_id, text, reply_markup=None):

    message = bot.send_message(
        chat_id,
        text,
        reply_markup=reply_markup
    )

    bot_messages.setdefault(chat_id, []).append(
        message.message_id
    )

    return message


def track_message(chat_id, message):

    bot_messages.setdefault(chat_id, []).append(
        message.message_id
    )


# Telegram Rich Messages are sent through the existing Cloudflare proxy.
# This avoids waiting for pyTelegramBotAPI to add wrappers for new Bot API methods.
RICH_MESSAGES_ENABLED = os.getenv("RICH_MESSAGES_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
RICH_MESSAGES_DISABLED = not RICH_MESSAGES_ENABLED
RICH_MESSAGES_LOCK = threading.Lock()


def _prepare_rich_markdown(text):
    """Convert common LaTeX delimiters to Telegram Rich Markdown math syntax."""
    source = (text or "").strip()
    protected = []

    def protect_code(match):
        token = f"RICHCODEBLOCK{len(protected)}TOKEN"
        protected.append(match.group(0))
        return token

    # Never rewrite math-looking text inside fenced code blocks.
    source = re.sub(r"```[\s\S]*?```", protect_code, source)

    source = re.sub(
        r"\\\[(.*?)\\\]",
        lambda match: "$$\n" + match.group(1).strip() + "\n$$",
        source,
        flags=re.DOTALL
    )
    source = re.sub(
        r"\\\((.*?)\\\)",
        lambda match: "$" + match.group(1).strip() + "$",
        source,
        flags=re.DOTALL
    )

    # Telegram Rich Markdown tables accept inline math in cells. Convert any
    # accidental display-math delimiters inside a pipe-table row to inline math.
    fixed_lines = []
    for line in source.splitlines():
        if line.lstrip().startswith("|") and line.rstrip().endswith("|"):
            line = re.sub(r"\$\$\s*(.+?)\s*\$\$", r"$\1$", line)
        fixed_lines.append(line)
    source = "\n".join(fixed_lines)

    for index, block in enumerate(protected):
        source = source.replace(f"RICHCODEBLOCK{index}TOKEN", block)
    return source


def _plain_ai_fallback(text, provider=None):
    """Readable fallback for Telegram clients/proxies that reject Rich Messages."""
    value = (text or "").strip()
    value = re.sub(r"```(?:[a-zA-Z0-9_+-]+)?\s*([\s\S]*?)```", r"\1", value)
    value = re.sub(r"\\\[(.*?)\\\]", r"\1", value, flags=re.DOTALL)
    value = re.sub(r"\\\((.*?)\\\)", r"\1", value, flags=re.DOTALL)
    value = re.sub(r"^#{1,6}\s*", "", value, flags=re.MULTILINE)
    value = re.sub(r"\*\*(.*?)\*\*", r"\1", value, flags=re.DOTALL)
    value = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"\1", value)
    value = re.sub(r"(?<!_)_([^_]+)_(?!_)", r"\1", value)
    value = re.sub(r"^\s*[-*+]\s+", "• ", value, flags=re.MULTILINE)
    value = re.sub(r"^\s*\d+[.)]\s+", "• ", value, flags=re.MULTILINE)
    value = re.sub(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$", "", value, flags=re.MULTILINE)
    value = value.replace("\\[", "").replace("\\]", "").replace("\\(", "").replace("\\)", "")
    if provider:
        value += f"\n\n🤖 بواسطة {provider}"
    return value[:3900]


def _edit_message_with_rich_content(chat_id, message_id, markdown, reply_markup=None):
    """Call editMessageText with rich_message through the configured Worker."""
    global RICH_MESSAGES_DISABLED
    if RICH_MESSAGES_DISABLED:
        return False

    rich_message = {
        "markdown": markdown,
        "is_rtl": True
    }
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "rich_message": rich_message
    }
    if reply_markup is not None:
        try:
            payload["reply_markup"] = json.loads(reply_markup.to_json())
        except Exception:
            pass

    endpoint = f"{WORKER_URL}/{ACCESS_KEY}/bot{BOT_TOKEN}/editMessageText"
    try:
        response = requests.post(endpoint, json=payload, timeout=(8, 25))
        try:
            data = response.json()
        except ValueError:
            data = {}

        if response.ok and data.get("ok"):
            return True

        description = str(data.get("description") or response.text or "Unknown Telegram API error")[:350]
        lowered = description.lower()
        if response.status_code in (404, 405) or "method not found" in lowered or "unknown method" in lowered:
            with RICH_MESSAGES_LOCK:
                RICH_MESSAGES_DISABLED = True
            print("Telegram Rich Messages unavailable through current proxy; using standard messages.")
        else:
            print(f"Rich Message rejected; using fallback: HTTP {response.status_code}: {description}")
        return False
    except requests.exceptions.RequestException as error:
        print(f"Rich Message transport error; using fallback: {error}")
        return False


def send_ai_answer_message(chat_id, message_id, answer, provider):
    """Prefer native Telegram Rich Messages; preserve the old message as fallback."""
    keyboard = back_keyboard()
    if not provider:
        bot.edit_message_text(
            _plain_ai_fallback(answer),
            chat_id,
            message_id,
            reply_markup=keyboard
        )
        return False

    markdown = _prepare_rich_markdown(answer)
    if provider:
        markdown += f"\n\n---\n\n🤖 **بواسطة {provider}**"

    if _edit_message_with_rich_content(chat_id, message_id, markdown, keyboard):
        return True

    fallback = _plain_ai_fallback(answer, provider)
    bot.edit_message_text(
        fallback,
        chat_id,
        message_id,
        reply_markup=keyboard
    )
    # The plain-text fallback was delivered successfully.
    return True


def clean_messages(chat_id):

    messages = bot_messages.get(chat_id, [])

    for message_id in messages:

        try:
            bot.delete_message(chat_id, message_id)

        except Exception:
            pass

    bot_messages[chat_id] = []


# ==================================================
# 8. KEYBOARDS
# ==================================================

MAIN_MENU_BUTTON_TEXT = "🏠 القائمة الرئيسية"
BACK_BUTTON_TEXT = "↩️ رجوع"
reply_keyboard_shown = set()


def persistent_navigation_keyboard():
    """The only two persistent buttons shown in Telegram's bottom keyboard."""
    keyboard = ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=False)
    keyboard.row(KeyboardButton(MAIN_MENU_BUTTON_TEXT))
    keyboard.row(KeyboardButton(BACK_BUTTON_TEXT))
    return keyboard


def ensure_persistent_navigation_keyboard(chat_id, force=False):
    if force or chat_id not in reply_keyboard_shown:
        try:
            bot.send_message(
                chat_id,
                "لوحة التنقل جاهزة. استخدم القائمة الرئيسية أو الرجوع في أي وقت.",
                reply_markup=persistent_navigation_keyboard()
            )
            reply_keyboard_shown.add(chat_id)
        except Exception as error:
            print("Persistent navigation keyboard error:", error)


def return_to_main_menu(chat_id, user_id):
    _quiz_clear_chat_state(chat_id)
    add_mode.pop(chat_id, None)
    selected_files.pop(chat_id, None)
    delete_ui_message.pop(chat_id, None)
    search_mode.pop(chat_id, None)
    ai_mode.pop(chat_id, None)
    ai_context.pop(chat_id, None)
    ai_history.pop(chat_id, None)
    schedule_upload_mode.pop(chat_id, None)
    clean_messages(chat_id)
    show_main(chat_id, user_id)

def add_home_button(keyboard):

    keyboard.add(
        InlineKeyboardButton(
            "🏠 القائمة الرئيسية",
            callback_data="main_menu"
        )
    )

    return keyboard


def back_keyboard():

    keyboard = InlineKeyboardMarkup()

    keyboard.add(
        InlineKeyboardButton(
            "↩️ رجوع",
            callback_data="back"
        )
    )

    add_home_button(keyboard)

    return keyboard


def main_keyboard(user_id):

    keyboard = InlineKeyboardMarkup(row_width=2)
    keyboard.row(
        InlineKeyboardButton("📚 مكتبة المحاضرات", callback_data="subjects"),
        InlineKeyboardButton("🔎 البحث عن ملف", callback_data="search")
    )
    keyboard.row(
        InlineKeyboardButton("📅 الجدول الدراسي", callback_data="schedule"),
        InlineKeyboardButton("⭐ ملفاتي المفضلة", callback_data="favorites")
    )
    keyboard.row(
        InlineKeyboardButton("👤 ملفي الدراسي", callback_data="profile"),
        InlineKeyboardButton("📝 الاختبارات", callback_data="quiz_home")
    )

    if is_admin(user_id):
        keyboard.row(
            InlineKeyboardButton("➕ إضافة محاضرات", callback_data="add_subjects"),
            InlineKeyboardButton("🗑️ حذف محاضرات", callback_data="delete_subjects")
        )
        keyboard.add(
            InlineKeyboardButton("🛠️ لوحة الإدارة", callback_data="admin_dashboard")
        )
        keyboard.add(InlineKeyboardButton("📝 إدارة بنك الأسئلة", callback_data="quiz_admin"))
    return keyboard

def subjects_keyboard(action):

    keyboard = InlineKeyboardMarkup(row_width=2)
    buttons = []

    for index, subject in enumerate(SUBJECTS):

        # Preserve the original database subject name, while improving
        # the visible spelling of the laboratory button.
        button_text = subject
        if subject == "مختبر اهتزازات 📳🔊":
            button_text = "مختبر الاهتزازات 📳🔊"

        buttons.append(
            InlineKeyboardButton(
                button_text,
                callback_data=f"{action}:{index}"
            )
        )

    # Each row contains exactly two adjacent buttons.
    for position in range(0, len(buttons), 2):
        keyboard.row(*buttons[position:position + 2])

    keyboard.add(
        InlineKeyboardButton(
            "↩️ رجوع",
            callback_data="back"
        )
    )

    add_home_button(keyboard)

    return keyboard


# ==================================================
# 9. MAIN SCREEN
# ==================================================

def show_main(chat_id, user_id):

    current_screen[chat_id] = "main"

    add_mode.pop(chat_id, None)
    selected_files.pop(chat_id, None)
    delete_ui_message.pop(chat_id, None)
    ai_mode.pop(chat_id, None)
    ai_context.pop(chat_id, None)
    ai_history.pop(chat_id, None)

    send_tracked(
        chat_id,

        "🛩️ مرحباً بك في المنصة التعليمية لهندسة الطائرات بدون طيار\n\n"
        "🎓 منصة تعليمية لطلبة جميع مراحل قسم هندسة الطائرات بدون طيار.\n\n"
        "📚 تصفح المحاضرات، استخدم الجدول الدراسي، وتدرّب عبر الاختبارات التفاعلية.\n\n"
        "اختر ما تريد من القائمة:",

        main_keyboard(user_id)
    )


# ==================================================
# 10. SHOW SUBJECT FILES
# ==================================================

def send_subject_files(chat_id, index):

    if not 0 <= index < len(SUBJECTS):
        send_tracked(chat_id, "⚠️ المادة غير موجودة.")
        return

    subject = SUBJECTS[index]
    files = conn.execute("""
        SELECT file_id, file_type, file_name
        FROM files
        WHERE subject = ?
        ORDER BY id
    """, (subject,)).fetchall()
    file_rows = conn.execute("""
        SELECT id, file_name
        FROM files
        WHERE subject = ?
        ORDER BY id
    """, (subject,)).fetchall()

    current_screen[chat_id] = "subject_files"

    subject_keyboard = InlineKeyboardMarkup()
    subject_keyboard.add(InlineKeyboardButton(
        "📝 اختبارات هذه المادة",
        callback_data=f"quiz_subject:{index}"
    ))
    subject_keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="back"))
    add_home_button(subject_keyboard)

    send_tracked(
        chat_id,
        f"📖 المادة المختارة:\n{subject}\n\n📚 عدد الملفات: {len(files)}\n\n"
        "يمكنك بدء اختبار من أسئلة المادة أو اختيار محاضرة محددة للتدرب عليها.",
        subject_keyboard
    )

    if not files:
        send_tracked(chat_id, "⚠️ لا توجد ملفات مضافة لهذه المادة حالياً.", back_keyboard())
        return

    album_classes = {
        "document": InputMediaDocument,
        "photo": InputMediaPhoto,
        "video": InputMediaVideo,
        "audio": InputMediaAudio
    }

    def send_single(file_id, file_type, file_name):
        sender = getattr(bot, "send_" + file_type, None)
        if sender is None:
            raise ValueError(f"Unsupported stored file type: {file_type}")
        if file_type == "voice":
            sent_message = sender(chat_id, file_id)
        else:
            caption = f"📄 {file_name or 'محاضرة'}"
            sent_message = sender(chat_id, file_id, caption=caption[:1000])
        track_message(chat_id, sent_message)

    position = 0
    while position < len(files):
        file_id, file_type, file_name = files[position]

        if file_type not in album_classes:
            try:
                send_single(file_id, file_type, file_name)
            except Exception as error:
                print("File sending error:", error)
                send_tracked(chat_id, f"❌ تعذر إرسال الملف:\n{file_name or 'ملف بدون اسم'}")
            position += 1
            continue

        run_end = position
        while run_end < len(files) and files[run_end][1] == file_type:
            run_end += 1
        same_type_files = files[position:run_end]

        for chunk_start in range(0, len(same_type_files), 10):
            chunk = same_type_files[chunk_start:chunk_start + 10]
            try:
                if len(chunk) == 1:
                    send_single(chunk[0][0], chunk[0][1], chunk[0][2])
                else:
                    media = []
                    for item_file_id, item_type, item_name in chunk:
                        caption = f"📄 {item_name or 'محاضرة'}"
                        media.append(album_classes[item_type](media=item_file_id, caption=caption[:1000]))
                    for sent_message in bot.send_media_group(chat_id, media):
                        track_message(chat_id, sent_message)
            except Exception as error:
                print("Media group sending error:", error)
                for item_file_id, item_type, item_name in chunk:
                    try:
                        send_single(item_file_id, item_type, item_name)
                    except Exception as single_error:
                        print("Fallback file sending error:", single_error)
                        send_tracked(chat_id, f"❌ تعذر إرسال الملف:\n{item_name or 'ملف بدون اسم'}")
        position = run_end

    # Individual AI entry points for every lecture in this subject.
    for chunk_start in range(0, len(file_rows), 80):
        chunk = file_rows[chunk_start:chunk_start + 80]
        keyboard = InlineKeyboardMarkup(row_width=1)
        for row_id, file_name in chunk:
            label = (file_name or f"محاضرة {row_id}")
            if len(label) > 55:
                label = label[:52] + "..."
            keyboard.add(InlineKeyboardButton(
                f"📝 اختبار: {label}", callback_data=f"quiz_file:{row_id}"
            ))
        keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="back"))
        add_home_button(keyboard)
        send_tracked(
            chat_id,
            "📝 اختر المحاضرة التي تريد إجراء اختبار تدريبي عنها:",
            keyboard
        )

    send_tracked(
        chat_id,
        "✅ انتهى إرسال جميع ملفات المادة. يمكنك اختيار محاضرة لبدء اختبار تدريبي عنها.",
        back_keyboard()
    )

# ==================================================
# 11. START COMMAND
# ==================================================

@bot.message_handler(commands=["start"])
def start(message):

    if message.chat.type != "private":
        return

    # Handle UASE Telegram upload deep-links before normal /start flow.
    if handle_start(message, bot, is_admin):
        return

    chat_id = message.chat.id
    user_id = message.from_user.id

    add_mode.pop(chat_id, None)
    selected_files.pop(chat_id, None)
    ai_mode.pop(chat_id, None)
    ai_history.pop(chat_id, None)
    ai_context.pop(chat_id, None)
    clean_messages(chat_id)
    ensure_student(message.from_user)
    ensure_persistent_navigation_keyboard(chat_id)

    student = conn.execute(
        "SELECT stage FROM students WHERE user_id = ?",
        (user_id,)
    ).fetchone()

    if not student or student[0] not in (1, 2, 3, 4):
        show_registration(chat_id)
    else:
        show_main(chat_id, user_id)


# ==================================================
# 12. MY ID
# ==================================================

@bot.message_handler(commands=["myid"])
def my_id(message):

    bot.reply_to(
        message,
        f"🆔 رقم حسابك:\n{message.from_user.id}"
    )


# ==================================================
# 13. ADD SUBJECTS
# ==================================================

def show_add_subjects(chat_id):

    current_screen[chat_id] = "add_subjects"

    send_tracked(
        chat_id,
        "➕ إضافة محاضرات\n\n"
        "اختر المادة التي تريد إضافة ملفات إليها:",
        subjects_keyboard("add")
    )


def start_adding(chat_id, index):

    if not 0 <= index < len(SUBJECTS):
        return

    subject = SUBJECTS[index]

    add_mode[chat_id] = subject

    current_screen[chat_id] = "add_wait"

    send_tracked(
        chat_id,

        f"📖 المادة المختارة:\n{subject}\n\n"
        "📤 أرسل الملفات التي تريد إضافتها.\n\n"
        "يمكنك إرسال أكثر من ملف.\n"
        "عند الانتهاء أرسل /done\n"
        "للإلغاء أرسل /cancel",

        back_keyboard()
    )


# ==================================================
# 14. SAVE FILE
# ==================================================

def save_file(message):

    chat_id = message.chat.id

    if chat_id not in add_mode:
        return

    if not is_admin(message.from_user.id):
        return

    file_type = None
    file_id = None
    file_name = None

    if message.document:

        file_type = "document"
        file_id = message.document.file_id
        file_name = message.document.file_name or "Document"

    elif message.photo:

        file_type = "photo"
        file_id = message.photo[-1].file_id
        file_name = message.caption or "Photo"

    elif message.video:

        file_type = "video"
        file_id = message.video.file_id
        file_name = message.video.file_name or "Video"

    elif message.audio:

        file_type = "audio"
        file_id = message.audio.file_id
        file_name = message.audio.file_name or "Audio"

    elif message.voice:

        file_type = "voice"
        file_id = message.voice.file_id
        file_name = "Voice"

    elif message.animation:

        file_type = "animation"
        file_id = message.animation.file_id
        file_name = message.animation.file_name or "Animation"

    else:

        bot.reply_to(
            message,
            "⚠️ نوع الملف غير مدعوم."
        )

        return

    subject = add_mode[chat_id]

    try:

        conn.execute("""
            INSERT INTO files
            (subject, file_id, file_type, file_name)
            VALUES (?, ?, ?, ?)
        """, (
            subject,
            file_id,
            file_type,
            file_name
        ))

        conn.commit()

        bot.reply_to(
            message,
            f"✅ تمت إضافة الملف بنجاح.\n"
            f"📖 المادة: {subject}\n"
            f"📄 الملف: {file_name}"
        )

    except sqlite3.Error as error:

        bot.reply_to(
            message,
            f"❌ حدث خطأ أثناء حفظ الملف:\n{error}"
        )


@bot.message_handler(
    content_types=[
        "document",
        "photo",
        "video",
        "audio",
        "voice",
        "animation"
    ]
)
def receive_files(message):

    if message.chat.type != "private":
        return

    if not is_admin(message.from_user.id):
        return

    # Handle files belonging to an active UASE upload session first.
    if handle_file(message, bot, is_admin):
        return

    if _quiz_ai_handle_source_upload(message):
        return

    if save_schedule_attachment(message):
        return

    if _quiz_handle_pdf_upload(message):
        return

    save_file(message)


# ==================================================
# 15. FINISH ADDING
# ==================================================

@bot.message_handler(commands=["done"])
def finish_add(message):

    chat_id = message.chat.id

    if not is_admin(message.from_user.id):
        return

    if chat_id not in add_mode:

        bot.reply_to(
            message,
            "⚠️ لا توجد عملية إضافة نشطة."
        )

        return

    subject = add_mode.pop(chat_id)

    count = conn.execute("""
        SELECT COUNT(*)
        FROM files
        WHERE subject = ?
    """, (subject,)).fetchone()[0]

    clean_messages(chat_id)

    current_screen[chat_id] = "main"

    send_tracked(
        chat_id,

        f"✅ انتهت عملية الإضافة.\n"
        f"📖 المادة: {subject}\n"
        f"📚 مجموع ملفات المادة: {count}\n\n"
        "يمكنك العودة إلى القائمة الرئيسية:",

        main_keyboard(message.from_user.id)
    )


# ==================================================
# 16. CANCEL ADDING
# ==================================================

@bot.message_handler(commands=["cancel"])
def cancel_add(message):

    # Cancel an active UASE upload session first.
    if handle_cancel(message, bot):
        return

    chat_id = message.chat.id

    if not is_admin(message.from_user.id):
        return

    if chat_id not in add_mode:
        return

    add_mode.pop(chat_id, None)

    clean_messages(chat_id)

    show_main(chat_id, message.from_user.id)


# ==================================================
# 17. DELETE SUBJECTS
# ==================================================

def show_delete_subjects(chat_id):

    current_screen[chat_id] = "delete_subjects"

    selected_files.pop(chat_id, None)

    send_tracked(
        chat_id,
        "🗑️ حذف المحاضرات\n\n"
        "اختر المادة التي تريد حذف ملفات منها:",
        subjects_keyboard("delete")
    )


# ==================================================
# 18. SHOW DELETE FILES
# ==================================================

def show_delete_files(chat_id, index, page=0, notice=None):

    if not 0 <= index < len(SUBJECTS):
        return

    subject = SUBJECTS[index]

    files = conn.execute("""
        SELECT id, file_name
        FROM files
        WHERE subject = ?
        ORDER BY id
    """, (subject,)).fetchall()

    if chat_id not in selected_files:
        selected_files[chat_id] = set()

    if not files:
        selected_files.pop(chat_id, None)
        text = f"📖 {subject}\n\n⚠️ لا توجد ملفات لحذفها."
        if notice:
            text = notice + "\n\n" + text
        keyboard = back_keyboard()
        current_screen[chat_id] = ("delete_files", index, 0)
        message_id = delete_ui_message.get(chat_id)
        if message_id:
            try:
                bot.edit_message_text(text, chat_id, message_id, reply_markup=keyboard)
                return
            except Exception:
                pass
        message = send_tracked(chat_id, text, keyboard)
        delete_ui_message[chat_id] = message.message_id
        return

    total_pages = (len(files) + 7) // 8
    page = max(0, min(page, total_pages - 1))
    current_screen[chat_id] = ("delete_files", index, page)

    start = page * 8
    selected_page = files[start:start + 8]
    keyboard = InlineKeyboardMarkup()
    selected_count = len(selected_files[chat_id])

    for file_id, file_name in selected_page:
        name = file_name or "ملف بدون اسم"
        if len(name) > 40:
            name = name[:37] + "..."
        mark = "🔘" if file_id in selected_files[chat_id] else "⚪"
        keyboard.add(InlineKeyboardButton(
            f"{mark} {name}",
            callback_data=f"toggle:{file_id}:{index}:{page}"
        ))

    if selected_count > 0:
        keyboard.add(InlineKeyboardButton(
            f"🗑️ حذف المحدد مباشرة ({selected_count})",
            callback_data=f"bulkdel:{index}:{page}"
        ))

    navigation = []
    if page > 0:
        navigation.append(InlineKeyboardButton(
            "⬅️ السابق", callback_data=f"delpage:{index}:{page - 1}"
        ))
    if page < total_pages - 1:
        navigation.append(InlineKeyboardButton(
            "التالي ➡️", callback_data=f"delpage:{index}:{page + 1}"
        ))
    if navigation:
        keyboard.row(*navigation)

    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="back"))
    add_home_button(keyboard)

    text = (
        f"🗑️ ملفات المادة:\n{subject}\n\n"
        f"📚 عدد الملفات: {len(files)}\n"
        f"📄 الصفحة: {page + 1} من {total_pages}\n"
        f"🔘 الملفات المحددة: {selected_count}\n\n"
        "اضغط على الدوائر لتحديد عدة ملفات أو إلغاء تحديدها، "
        "ثم اضغط حذف المحدد."
    )
    if notice:
        text = notice + "\n\n" + text

    message_id = delete_ui_message.get(chat_id)
    if message_id:
        try:
            bot.edit_message_text(
                text, chat_id, message_id, reply_markup=keyboard
            )
            return
        except Exception as error:
            print("Delete menu edit error:", error)

    message = send_tracked(chat_id, text, keyboard)
    delete_ui_message[chat_id] = message.message_id


# ==================================================
# 19. TOGGLE FILE SELECTION
# ==================================================

def toggle_file(chat_id, file_id, index, page):

    if not 0 <= index < len(SUBJECTS):
        return

    if chat_id not in selected_files:
        selected_files[chat_id] = set()

    subject = SUBJECTS[index]

    result = conn.execute("""
        SELECT id
        FROM files
        WHERE id = ? AND subject = ?
    """, (file_id, subject)).fetchone()

    if not result:
        return

    if file_id in selected_files[chat_id]:
        selected_files[chat_id].remove(file_id)
    else:
        selected_files[chat_id].add(file_id)

    show_delete_files(
        chat_id,
        index,
        page
    )


# ==================================================
# 21. EXECUTE BULK DELETE
# ==================================================

def execute_bulk_delete(chat_id, index, page):

    if not 0 <= index < len(SUBJECTS):
        return

    subject = SUBJECTS[index]

    ids = list(selected_files.get(chat_id, set()))

    if not ids:

        show_delete_files(
            chat_id,
            index,
            page,
            "⚠️ لم يتم تحديد ملفات للحذف."
        )

        return

    try:

        deleted_count = 0

        for file_id in ids:

            cursor = conn.execute("""
                DELETE FROM files
                WHERE id = ? AND subject = ?
            """, (file_id, subject))

            deleted_count += cursor.rowcount

        conn.commit()

        selected_files.pop(chat_id, None)

        show_delete_files(
            chat_id,
            index,
            page,
            f"✅ تم حذف {deleted_count} ملف بنجاح."
        )

    except sqlite3.Error as error:

        conn.rollback()

        show_delete_files(
            chat_id,
            index,
            page,
            f"❌ حدث خطأ أثناء الحذف:\n{error}"
        )


# ==================================================
# 22. BACK NAVIGATION
# ==================================================

def go_back(chat_id, user_id):

    _quiz_clear_chat_state(chat_id)
    screen = current_screen.get(chat_id, "main")

    search_mode.pop(chat_id, None)
    ai_mode.pop(chat_id, None)
    ai_context.pop(chat_id, None)
    ai_history.pop(chat_id, None)

    clean_messages(chat_id)

    if screen in ("main", "subjects"):

        show_main(chat_id, user_id)

    elif screen == "subject_files":

        current_screen[chat_id] = "subjects"

        send_tracked(
            chat_id,
            "📚 اختر المادة:",
            subjects_keyboard("subject")
        )

    elif screen == "add_subjects":

        show_main(chat_id, user_id)

    elif screen == "add_wait":

        add_mode.pop(chat_id, None)

        show_add_subjects(chat_id)

    elif screen == "delete_subjects":

        show_main(chat_id, user_id)

    elif isinstance(screen, tuple) and screen[0] == "delete_files":

        selected_files.pop(chat_id, None)
        delete_ui_message.pop(chat_id, None)

        show_delete_subjects(chat_id)

    elif isinstance(screen, tuple) and screen[0] == "bulk_confirm":

        show_delete_files(
            chat_id,
            screen[1],
            screen[2]
        )

    elif isinstance(screen, tuple) and screen[0] == "quiz_subject":

        show_quiz_home(chat_id)

    else:

        show_main(chat_id, user_id)



# ==================================================
# 22A. STUDENT REGISTRATION AND PLATFORM UTILITIES
# ==================================================

def ensure_student(user):
    conn.execute("""
        INSERT INTO students (user_id, full_name, username, stage, created_at)
        VALUES (?, ?, ?, NULL, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            full_name = excluded.full_name,
            username = excluded.username
    """, (
        user.id, user.first_name or "طالب", user.username or "",
        datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ))
    conn.commit()


def show_registration(chat_id):
    keyboard = InlineKeyboardMarkup(row_width=2)
    keyboard.row(
        InlineKeyboardButton("المرحلة الأولى", callback_data="stage:1"),
        InlineKeyboardButton("المرحلة الثانية", callback_data="stage:2")
    )
    keyboard.row(
        InlineKeyboardButton("المرحلة الثالثة", callback_data="stage:3"),
        InlineKeyboardButton("المرحلة الرابعة", callback_data="stage:4")
    )
    send_tracked(
        chat_id,
        "🎓 أهلاً بك في المنصة التعليمية لقسم هندسة الطائرات بدون طيار.\n\n"
        "اختر مرحلتك الدراسية حتى نعرض لك الخدمات والمواد المناسبة:",
        keyboard
    )


def student_stage(user_id):
    row = conn.execute(
        "SELECT stage FROM students WHERE user_id = ?", (user_id,)
    ).fetchone()
    return row[0] if row else None


def stage_label(stage):
    return {
        1: "المرحلة الأولى", 2: "المرحلة الثانية",
        3: "المرحلة الثالثة", 4: "المرحلة الرابعة"
    }.get(stage, "غير محددة")


def show_profile(chat_id, user_id):
    row = conn.execute("""
        SELECT full_name, username, stage, created_at
        FROM students WHERE user_id = ?
    """, (user_id,)).fetchone()
    if not row:
        send_tracked(chat_id, "لم يتم العثور على ملفك الدراسي.", back_keyboard())
        return

    favorites = conn.execute(
        "SELECT COUNT(*) FROM favorites WHERE user_id = ?", (user_id,)
    ).fetchone()[0]
    name, username, stage, created_at = row
    send_tracked(
        chat_id,
        "👤 ملفك الدراسي\n\n"
        f"الاسم: {name or 'غير متوفر'}\n"
        f"اسم المستخدم: @{username or 'غير محدد'}\n"
        f"🎓 المرحلة: {stage_label(stage)}\n"
        f"⭐ الملفات المفضلة: {favorites}\n"
        f"📅 تاريخ التسجيل: {created_at or 'غير متوفر'}",
        back_keyboard()
    )


def show_admin_dashboard(chat_id):
    students = conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
    files_count = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    schedule_row = conn.execute("SELECT file_name, updated_at FROM schedule_board WHERE id = 1").fetchone()
    schedule_status = schedule_row[0] if schedule_row else "لم يُرفع بعد"
    keyboard = InlineKeyboardMarkup()
    keyboard.add(InlineKeyboardButton("📅 رفع / تحديث جدول المحاضرات", callback_data="set_schedule"))
    keyboard.add(InlineKeyboardButton("📝 إدارة بنك الأسئلة والاختبارات", callback_data="quiz_admin"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="back"))
    add_home_button(keyboard)
    send_tracked(
        chat_id,
        "🛠️ لوحة الإدارة\n\n"
        f"👨‍🎓 الطلاب المسجلون: {students}\n"
        f"📚 ملفات المكتبة: {files_count}\n"
        f"📅 جدول المحاضرات: {schedule_status}\n\n"
        "جدول المحاضرات مستقل تماماً عن ملفات المواد. يمكنك رفع صورة واحدة أو ملف PDF/مستند، وسيظهر للطلاب في قسم الجدول الدراسي.\n\nنظام الاختبارات يعمل محلياً دون خدمات الذكاء الاصطناعي.",
        keyboard
    )


# ==================================================
# 22B. LIBRARY SEARCH AND FAVORITES
# ==================================================

def begin_search(chat_id):
    search_mode[chat_id] = True
    send_tracked(
        chat_id,
        "🔎 أرسل اسم الملف أو جزءاً منه أو اسم المادة للبحث في المكتبة:",
        back_keyboard()
    )


def perform_search(chat_id, user_id, query):
    pattern = f"%{query.strip()}%"
    rows = conn.execute("""
        SELECT id, subject, file_name, file_type
        FROM files
        WHERE file_name LIKE ? OR subject LIKE ?
        ORDER BY id DESC LIMIT 12
    """, (pattern, pattern)).fetchall()

    if not rows:
        send_tracked(chat_id, "لم أعثر على ملفات مطابقة. جرّب كلمة أقصر.", back_keyboard())
        return

    for row_id, subject, file_name, file_type in rows:
        is_fav = conn.execute("""
            SELECT 1 FROM favorites WHERE user_id = ? AND file_row_id = ?
        """, (user_id, row_id)).fetchone()
        keyboard = InlineKeyboardMarkup()
        keyboard.row(
            InlineKeyboardButton("📥 إرسال الملف", callback_data=f"file:{row_id}"),
            InlineKeyboardButton("📝 اختبار المحاضرة", callback_data=f"quiz_file:{row_id}")
        )
        keyboard.add(InlineKeyboardButton(
            "⭐ إزالة من المفضلة" if is_fav else "⭐ إضافة للمفضلة",
            callback_data=f"fav:{row_id}"
        ))
        send_tracked(
            chat_id,
            f"📄 {file_name or 'ملف بدون اسم'}\n📚 المادة: {subject}\nالنوع: {file_type}",
            keyboard
        )


def send_file_by_row_id(chat_id, row_id):
    row = conn.execute("""
        SELECT file_id, file_type, file_name FROM files WHERE id = ?
    """, (row_id,)).fetchone()
    if not row:
        send_tracked(chat_id, "⚠️ لم يعد هذا الملف موجوداً في المكتبة.")
        return

    file_id, file_type, file_name = row
    sender = getattr(bot, "send_" + file_type, None)
    if not sender:
        send_tracked(chat_id, "⚠️ نوع الملف غير مدعوم.")
        return
    if file_type == "voice":
        sender(chat_id, file_id)
    else:
        sender(chat_id, file_id, caption=f"📄 {file_name or 'ملف'}"[:1000])


def toggle_favorite(chat_id, user_id, row_id):
    exists = conn.execute("""
        SELECT 1 FROM favorites WHERE user_id = ? AND file_row_id = ?
    """, (user_id, row_id)).fetchone()
    if exists:
        conn.execute(
            "DELETE FROM favorites WHERE user_id = ? AND file_row_id = ?",
            (user_id, row_id)
        )
        msg = "تمت إزالة الملف من المفضلة."
    else:
        valid = conn.execute("SELECT 1 FROM files WHERE id = ?", (row_id,)).fetchone()
        if not valid:
            send_tracked(chat_id, "الملف غير موجود.")
            return
        conn.execute(
            "INSERT OR IGNORE INTO favorites (user_id, file_row_id) VALUES (?, ?)",
            (user_id, row_id)
        )
        msg = "تمت إضافة الملف إلى المفضلة."
    conn.commit()
    send_tracked(chat_id, "⭐ " + msg, back_keyboard())


def show_favorites(chat_id, user_id):
    rows = conn.execute("""
        SELECT f.id, f.subject, f.file_name
        FROM favorites b JOIN files f ON f.id = b.file_row_id
        WHERE b.user_id = ? ORDER BY b.id DESC LIMIT 20
    """, (user_id,)).fetchall()
    if not rows:
        send_tracked(chat_id, "⭐ لا توجد ملفات في المفضلة حتى الآن.", back_keyboard())
        return
    send_tracked(chat_id, "⭐ ملفاتك المفضلة:")
    for row_id, subject, file_name in rows:
        keyboard = InlineKeyboardMarkup()
        keyboard.row(
            InlineKeyboardButton("📥 إرسال الملف", callback_data=f"file:{row_id}"),
            InlineKeyboardButton("📝 اختبار المحاضرة", callback_data=f"quiz_file:{row_id}")
        )
        send_tracked(chat_id, f"📄 {file_name or 'ملف'}\n📚 {subject}", keyboard)


# ==================================================
# 22C. CLASS SCHEDULE BOARD (SEPARATE FROM LECTURE FILES)
# ==================================================

def schedule_keyboard(user_id):
    keyboard = InlineKeyboardMarkup()
    if is_admin(user_id):
        keyboard.add(InlineKeyboardButton("✏️ تحديث جدول المحاضرات", callback_data="set_schedule"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="back"))
    add_home_button(keyboard)
    return keyboard


def show_schedule(chat_id, user_id):
    row = conn.execute("""
        SELECT file_id, file_type, file_name, updated_at
        FROM schedule_board WHERE id = 1
    """).fetchone()

    if not row:
        send_tracked(
            chat_id,
            "📅 جدول المحاضرات\n\nلم يتم رفع جدول المحاضرات حتى الآن.",
            schedule_keyboard(user_id)
        )
        return

    file_id, file_type, file_name, updated_at = row
    send_tracked(
        chat_id,
        "📅 جدول المحاضرات الأسبوعي\n"
        f"📄 {file_name or 'جدول المحاضرات'}\n"
        f"🕒 آخر تحديث: {updated_at}",
        schedule_keyboard(user_id)
    )
    try:
        if file_type == "photo":
            sent = bot.send_photo(chat_id, file_id, caption="📅 جدول المحاضرات")
        else:
            sent = bot.send_document(chat_id, file_id, caption="📅 جدول المحاضرات")
        track_message(chat_id, sent)
    except Exception as error:
        print("Schedule board send error:", error)
        send_tracked(chat_id, "⚠️ تعذر إرسال الجدول حالياً. حاول لاحقاً.", schedule_keyboard(user_id))


def start_schedule_upload(chat_id):
    schedule_upload_mode[chat_id] = True
    send_tracked(
        chat_id,
        "📤 أرسل الآن صورة جدول المحاضرات أو ملف PDF/مستند.\n\n"
        "سيحل الملف الجديد محل الجدول السابق، ولن يؤثر ذلك في ملفات المحاضرات داخل المواد.\n"
        "للإلغاء أرسل /cancelschedule.",
        back_keyboard()
    )


@bot.message_handler(commands=["setschedule"])
def set_schedule_command(message):
    if message.chat.type != "private" or not is_admin(message.from_user.id):
        return
    start_schedule_upload(message.chat.id)


def save_schedule_attachment(message):
    chat_id = message.chat.id
    if not schedule_upload_mode.get(chat_id) or not is_admin(message.from_user.id):
        return False

    if message.document:
        file_type = "document"
        file_id = message.document.file_id
        file_name = message.document.file_name or "جدول المحاضرات"
    elif message.photo:
        file_type = "photo"
        file_id = message.photo[-1].file_id
        file_name = message.caption or "جدول المحاضرات"
    else:
        return False

    try:
        conn.execute("""
            INSERT INTO schedule_board (id, file_id, file_type, file_name, updated_at, updated_by)
            VALUES (1, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                file_id = excluded.file_id,
                file_type = excluded.file_type,
                file_name = excluded.file_name,
                updated_at = excluded.updated_at,
                updated_by = excluded.updated_by
        """, (
            file_id, file_type, file_name,
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            message.from_user.id
        ))
        conn.commit()
        schedule_upload_mode.pop(chat_id, None)
        bot.reply_to(
            message,
            "✅ تم حفظ جدول المحاضرات بنجاح.\n"
            "أصبح متاحاً للطلاب من زر (الجدول الدراسي)، ويمكنك استبداله في أي وقت."
        )
    except sqlite3.Error as error:
        conn.rollback()
        bot.reply_to(message, f"❌ تعذر حفظ جدول المحاضرات: {error}")
    return True


@bot.message_handler(commands=["cancelschedule"])
def cancel_schedule_upload(message):
    if message.chat.type != "private" or not is_admin(message.from_user.id):
        return
    if schedule_upload_mode.pop(message.chat.id, None):
        bot.reply_to(message, "تم إلغاء عملية رفع جدول المحاضرات.")
    else:
        bot.reply_to(message, "لا توجد عملية رفع جدول نشطة.")


# ==================================================
# 22D. MULTI-PROVIDER EDUCATIONAL AI
# ==================================================

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip()
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "openrouter/free").strip()
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

AI_SYSTEM_PROMPT = (
    "أنت مساعد تعليمي جامعي دقيق ومتمكن، متخصص في هندسة الطائرات بدون طيار والطيران "
    "والاتصالات والهوائيات والديناميكا الهوائية والتحكم والرياضيات والعلوم الهندسية. "
    "أجب بالعربية الواضحة ما لم يطلب المستخدم لغة أخرى، واحتفظ بالمصطلحات العلمية الإنجليزية "
    "عند الحاجة. افهم الطلب كاملاً ولا تتوقف عند التحية إذا تبعها سؤال أو تعليمات. "
    "قدّم إجابة مباشرة ومفيدة، لا تكتفِ بعبارات عامة أو مجاملة لا تجيب عن المطلوب. "
    "في الشرح الهندسي، عرّف الفكرة ثم وضّح سببها وآلية عملها، واستخدم مثالاً عند فائدته. "
    "في المسائل الحسابية، اكتب المعطيات والقانون والتعويض والخطوات والنتيجة مع الوحدات "
    "وتحقق من منطق النتيجة. في المقارنات، استخدم نقاطاً أو جدولاً صغيراً عند الحاجة. "
    "لا تطل بلا داعٍ، لكن لا تختصر على حساب الفهم. نسّق الإجابات بصيغة Markdown نظيفة ومتوافقة "
    "مع Telegram Rich Messages: استخدم عناوين قصيرة وقوائم وجداول صغيرة عند الحاجة، واكتب "
    "المعادلات داخل \\( ... \\) وللمعادلات المستقلة داخل \\[ ... \\]، وضع كل معادلة مستقلة في سطرها، "
    "ولا تضع المعادلات داخل code blocks. لا تستخدم HTML أو XML tags بنفسك، ولا تحط الإجابة كلها "
    "داخل كتلة كود. تجنب الجداول العريضة، واجعل الفقرات قصيرة وواضحة. إذا كانت الرسالة تحية فقط، "
    "أجب بتحية قصيرة وادعُ المستخدم لطرح سؤاله. عند إرفاق ملف محاضرة، اجعل محتواه المصدر الأساسي للإجابة، "
    "ولا تنسب إليه معلومة غير موجودة فيه. إذا لم يدعم الملف الإجابة أو كانت الصفحة غير واضحة، "
    "صرّح بذلك بوضوح ثم ميّز أي توضيح عام من محتوى الملف. إذا كان النص مقتطفاً أو محدوداً، "
    "لا تدّعِ أنك راجعت المستند كاملاً. لا تخترع مراجع أو نتائج، واطلب توضيحاً عند نقص المعطيات."
)


class AIProviderError(Exception):
    def __init__(self, provider, status=None, detail="", retry_after=None):
        self.provider = provider
        self.status = status
        self.detail = str(detail or "")[:500]
        self.retry_after = retry_after
        super().__init__(f"{provider} error {status}: {self.detail}")


def extract_pdf_text(raw_data, max_chars=45000):
    """Extract selectable PDF text locally so text-only providers can answer even when Gemini is busy."""
    if PdfReader is None:
        print("PDF text extraction unavailable: pypdf is not installed")
        return ""
    try:
        reader = PdfReader(io.BytesIO(raw_data), strict=False)
        pages = []
        total = 0
        for page_number, page in enumerate(reader.pages, start=1):
            try:
                page_text = (page.extract_text() or "").strip()
            except Exception as error:
                print(f"PDF page {page_number} extraction error: {error}")
                page_text = ""
            if page_text:
                chunk = f"\n[الصفحة {page_number}]\n{page_text}"
                remaining = max_chars - total
                if remaining <= 0:
                    break
                pages.append(chunk[:remaining])
                total += min(len(chunk), remaining)
        return "\n".join(pages).strip()
    except Exception as error:
        print("PDF text extraction error:", error)
        return ""


def extract_office_text(raw_data, extension):
    """Extract readable text from DOCX/PPTX without extra third-party packages."""
    try:
        with zipfile.ZipFile(io.BytesIO(raw_data)) as archive:
            names = archive.namelist()
            if extension == ".docx":
                xml_names = ["word/document.xml"]
            elif extension == ".pptx":
                xml_names = sorted(
                    name for name in names
                    if name.startswith("ppt/slides/slide") and name.endswith(".xml")
                )
            else:
                return ""
            chunks = []
            for name in xml_names:
                if name not in names:
                    continue
                root = ET.fromstring(archive.read(name))
                for node in root.iter():
                    if node.tag.endswith("}t") and node.text:
                        chunks.append(node.text)
            return "\n".join(chunks).strip()
    except Exception as error:
        print("Office document text extraction error:", error)
        return ""


def load_ai_file_context(chat_id, row_id):
    row = conn.execute("""
        SELECT subject, file_id, file_type, file_name
        FROM files WHERE id = ?
    """, (row_id,)).fetchone()
    if not row:
        return None, "لم أجد هذه المحاضرة في المكتبة."

    subject, telegram_file_id, file_type, file_name = row
    context = {
        "subject": subject,
        "lecture": file_name or "محاضرة بدون اسم",
        "mime_type": None,
        "inline_data": None,
        "text": None
    }

    try:
        file_info = bot.get_file(telegram_file_id)
        raw_data = bot.download_file(file_info.file_path)
        if not raw_data:
            return None, "تعذر تنزيل ملف المحاضرة من تيليجرام."
        if len(raw_data) > 15 * 1024 * 1024:
            return None, "حجم الملف أكبر من الحد الآمن للمعالجة المباشرة (15 MB). أرسل نسخة أصغر أو PDF مضغوطاً."

        extension = os.path.splitext(file_name or "")[1].lower()
        mime_type = mimetypes.guess_type(file_name or "")[0] or "application/octet-stream"

        if file_type == "photo" or mime_type.startswith("image/"):
            context["mime_type"] = mime_type if mime_type.startswith("image/") else "image/jpeg"
            context["inline_data"] = base64.b64encode(raw_data).decode("ascii")
        elif mime_type == "application/pdf" or extension == ".pdf":
            context["mime_type"] = "application/pdf"
            extracted = extract_pdf_text(raw_data)
            if extracted and len(extracted.strip()) >= 1:
                # Text PDF: Groq/OpenRouter can now be used as fallbacks to Gemini.
                context["text"] = extracted
                context["pdf_text_extracted"] = True
                print(f"PDF text extracted locally: {len(extracted)} characters")
            else:
                # Scanned/image-only PDF: keep the original file for Gemini vision.
                context["inline_data"] = base64.b64encode(raw_data).decode("ascii")
                context["pdf_text_extracted"] = False
                print("PDF has no sufficient selectable text; using Gemini document input")
        elif extension in (".docx", ".pptx"):
            extracted = extract_office_text(raw_data, extension)
            if not extracted:
                return None, "لم أتمكن من استخراج النص من هذا المستند. جرّب رفعه بصيغة PDF."
            context["text"] = extracted[:45000]
        elif extension in (".txt", ".md", ".csv"):
            context["text"] = raw_data.decode("utf-8", errors="replace")[:45000]
        else:
            return None, "أستطيع قراءة ملفات PDF والصور وDOCX وPPTX وTXT حالياً. حوّل هذه المحاضرة إلى PDF ثم أعد المحاولة."

        return context, None
    except Exception as error:
        print("Lecture download error:", error)
        return None, "تعذر تجهيز المحاضرة للذكاء الاصطناعي. تحقق من اتصال البوت بتيليجرام وحاول مجدداً."


def ai_today():
    return datetime.now(AI_BAGHDAD_TZ).date().isoformat()


def _db_connection():
    db = sqlite3.connect(DB_PATH, timeout=30)
    db.execute("PRAGMA busy_timeout = 30000")
    return db


def get_ai_setting(key, default):
    try:
        with closing(_db_connection()) as db:
            row = db.execute(
                "SELECT setting_value FROM ai_settings WHERE setting_key = ?", (key,)
            ).fetchone()
        return int(row[0]) if row else int(default)
    except Exception as error:
        print("AI setting read error:", error)
        return int(default)


def set_ai_setting(key, value):
    with closing(_db_connection()) as db:
        db.execute("""
            INSERT INTO ai_settings(setting_key, setting_value) VALUES(?, ?)
            ON CONFLICT(setting_key) DO UPDATE SET setting_value = excluded.setting_value
        """, (key, str(int(value))))
        db.commit()


def get_ai_usage(user_id=None):
    today = ai_today()
    with closing(_db_connection()) as db:
        total = db.execute(
            "SELECT COALESCE(SUM(successful_requests), 0) FROM ai_usage WHERE usage_date = ?",
            (today,)
        ).fetchone()[0]
        users = db.execute(
            "SELECT COUNT(*) FROM ai_usage WHERE usage_date = ? AND successful_requests > 0",
            (today,)
        ).fetchone()[0]
        personal = 0
        if user_id is not None:
            row = db.execute(
                "SELECT successful_requests FROM ai_usage WHERE usage_date = ? AND user_id = ?",
                (today, user_id)
            ).fetchone()
            personal = row[0] if row else 0
    return total, users, personal


def reserve_ai_request(user_id):
    """Accept unlimited successful questions; only prevent parallel duplicate jobs per user."""
    with ai_pending_lock:
        if user_id in ai_pending_users:
            return False, "لديك طلب ذكاء اصطناعي قيد المعالجة بالفعل. انتظر حتى يكتمل."
        if ai_job_queue.full():
            return False, "المساعد مشغول حالياً بطلبات أخرى. انتظر قليلاً ثم أعد المحاولة."
        ai_pending_users.add(user_id)
        return True, None


def release_ai_request(user_id, successful=False):
    with ai_pending_lock:
        if successful:
            today = ai_today()
            with closing(_db_connection()) as db:
                db.execute("""
                    INSERT INTO ai_usage(usage_date, user_id, successful_requests)
                    VALUES(?, ?, 1)
                    ON CONFLICT(usage_date, user_id)
                    DO UPDATE SET successful_requests = successful_requests + 1
                """, (today, user_id))
                db.commit()
        ai_pending_users.discard(user_id)


def _provider_state(provider):
    with closing(_db_connection()) as db:
        row = db.execute(
            "SELECT state, blocked_until, detail FROM ai_provider_state WHERE provider = ?",
            (provider,)
        ).fetchone()
    if not row:
        return None
    state, blocked_until, detail = row
    if float(blocked_until or 0) <= time.time():
        with closing(_db_connection()) as db:
            db.execute("DELETE FROM ai_provider_state WHERE provider = ?", (provider,))
            db.commit()
        return None
    return {"state": state, "blocked_until": float(blocked_until), "detail": detail}


def _clear_provider_state(provider):
    with closing(_db_connection()) as db:
        db.execute("DELETE FROM ai_provider_state WHERE provider = ?", (provider,))
        db.commit()


def _daily_limit_recheck_epoch():
    # Providers have different reset clocks. A conservative 24-hour recheck
    # avoids reopening a daily-exhausted provider before its quota has renewed.
    return time.time() + 24 * 60 * 60


def _mark_provider_limited(provider, status, detail, retry_after=None):
    """Persist provider quota/rate limits only; authentication/permission errors are not quotas."""
    message = str(detail or "").lower()
    if str(status) not in ("429", "402", "403"):
        return
    quota_markers = ("quota", "rate limit", "rate_limit", "resource exhausted",
                     "billing limit", "requests per", "tokens per", "rpd", "rpm", "tpm")
    if str(status) == "403" and not any(marker in message for marker in quota_markers):
        print(f"{provider} HTTP 403 is not classified as quota exhaustion: {str(detail)[:180]}")
        return
    daily_markers = ("per day", "per-day", "per_day", "daily", "requests/day",
                     "tokens/day", "requests per day", "tokens per day",
                     "perday", "daily limit", "rpd")
    is_daily = any(marker in message for marker in daily_markers)
    if is_daily:
        blocked_until = _daily_limit_recheck_epoch()
        state = "daily_exhausted"
    else:
        try:
            seconds = max(5, min(3600, int(float(retry_after)))) if retry_after is not None else 60
        except (TypeError, ValueError):
            seconds = 60
        blocked_until = time.time() + seconds
        state = "temporary_limit"
    with closing(_db_connection()) as db:
        db.execute("""
            INSERT INTO ai_provider_state(provider, state, blocked_until, detail, updated_at)
            VALUES(?, ?, ?, ?, ?)
            ON CONFLICT(provider) DO UPDATE SET
                state=excluded.state, blocked_until=excluded.blocked_until,
                detail=excluded.detail, updated_at=excluded.updated_at
        """, (provider, state, blocked_until, str(detail or "")[:300],
              datetime.now(AI_BAGHDAD_TZ).isoformat()))
        db.commit()
    print(f"{provider} marked {state} until {blocked_until}")


def _configured_providers(has_visual_file=False):
    if has_visual_file:
        return ["Gemini"] if GEMINI_API_KEY else []
    result = []
    if GROQ_API_KEY: result.append("Groq")
    if GEMINI_API_KEY: result.append("Gemini")
    if OPENROUTER_API_KEY: result.append("OpenRouter")
    return result


def _global_ai_limit_message(has_visual_file=False):
    providers = _configured_providers(has_visual_file)
    if not providers:
        return "⚠️ لا توجد خدمة ذكاء اصطناعي مهيأة لهذا النوع من الطلبات حالياً."
    states = [_provider_state(name) for name in providers]
    if not all(states):
        return None
    if all(state["state"] == "daily_exhausted" for state in states):
        return ("⛔ انتهى حد الذكاء الاصطناعي المتاح حالياً لجميع الطلاب.\n\n"
                "تم استهلاك الحصص الفعلية المتاحة لدى مزودي الذكاء الاصطناعي المهيئين. "
                "سيتاح المساعد مجدداً عند تجدد حدود الخدمات.")
    waits = [max(1, int(state["blocked_until"] - time.time())) for state in states]
    wait = min(waits)
    return ("⏳ خدمات الذكاء الاصطناعي مشغولة أو وصلت إلى حد مؤقت حالياً.\n\n"
            f"سيعيد البوت المحاولة تلقائياً بعد نحو {wait} ثانية. لم يُخصم أي رصيد.")


def _retry_post(provider, url, headers, payload, retries=1, timeout=(10, 35)):
    """Retry only transient failures, with bounded waits before trying a fallback provider."""
    last_error = None
    for attempt in range(retries + 1):
        try:
            response = requests.post(
                url, headers=headers, json=payload,
                timeout=timeout
            )
            if response.status_code in (408, 500, 502, 503, 504) and attempt < retries:
                delay = min(1.5 * (attempt + 1), 3.0) + random.uniform(0.1, 0.4)
                print(f"{provider} temporary HTTP {response.status_code}; retry {attempt + 1} after {delay:.1f}s")
                time.sleep(delay)
                continue
            if not response.ok:
                try:
                    detail = response.json().get("error", {}).get("message", response.text[:300])
                except Exception:
                    detail = response.text[:300]
                retry_after = response.headers.get("Retry-After")
                raise AIProviderError(provider, response.status_code, detail, retry_after)
            _clear_provider_state(provider)
            return response.json()
        except requests.exceptions.Timeout as error:
            last_error = error
            if attempt < retries:
                delay = min(1.5 * (attempt + 1), 3.0) + random.uniform(0.1, 0.4)
                print(f"{provider} timeout; retry {attempt + 1} after {delay:.1f}s")
                time.sleep(delay)
                continue
            raise AIProviderError(provider, "timeout", str(error))
        except requests.exceptions.RequestException as error:
            last_error = error
            if attempt < retries:
                time.sleep(1.0)
                continue
            raise AIProviderError(provider, "connection", str(error))
    raise AIProviderError(provider, "unknown", str(last_error or "Unknown error"))

def _extract_gemini_answer(data):
    candidates = data.get("candidates", [])
    answer_parts = []
    if candidates:
        for part in candidates[0].get("content", {}).get("parts", []):
            if part.get("text"):
                answer_parts.append(part["text"])
    return "\n".join(answer_parts).strip()


def _build_gemini_contents(question, context, history):
    contents = copy.deepcopy(history[-10:])
    parts = []
    if context:
        parts.append({"text": f"\nالمادة المختارة: {context.get('subject', 'غير محددة')}"})
        if context.get("lecture"):
            parts.append({"text": f"اسم المحاضرة: {context['lecture']}"})
        if context.get("file_names"):
            parts.append({"text": "الملفات الموجودة في المادة: " + "، ".join(context['file_names'][:40])})
        if context.get("text"):
            parts.append({"text": "\nمحتوى الملف الدراسي المرفق:\n" + context["text"]})
        if context.get("inline_data"):
            parts.append({"inline_data": {
                "mime_type": context["mime_type"],
                "data": context["inline_data"]
            }})
        if context.get("subject_only"):
            parts.append({"text": (
                "هذه جلسة مرتبطة بالمادة فقط. أسماء الملفات متاحة كدليل على محتويات المكتبة، "
                "لكن لم يتم إرفاق نصوص المحاضرات. لا تدّعِ أنك قرأت ملفاً بعينه، واطلب من الطالب "
                "اختيار محاضرة محددة إذا احتاج إجابة مستندة إلى ملفها."
            )})
    parts.append({"text": question})
    contents.append({"role": "user", "parts": parts})
    return contents


def _build_text_messages(question, context, history):
    messages = [{"role": "system", "content": AI_SYSTEM_PROMPT}]
    if context:
        context_parts = [f"المادة المختارة: {context.get('subject', 'غير محددة')}" ]
        if context.get("lecture"):
            context_parts.append(f"اسم المحاضرة: {context['lecture']}")
        if context.get("file_names"):
            context_parts.append("الملفات الموجودة في المادة: " + "، ".join(context["file_names"][:40]))
        if context.get("text"):
            # Keep text-provider prompts within practical free-tier token budgets.
            context_parts.append("محتوى الملف الدراسي (مقتطف للمعالجة):\n" + context["text"][:14000])
        if context.get("subject_only"):
            context_parts.append("هذه جلسة مرتبطة بالمادة فقط. لم يتم إرفاق نصوص المحاضرات، فلا تدّعِ قراءة ملف بعينه.")
        messages.append({"role": "system", "content": "\n\n".join(context_parts)})
    # Only the latest two exchanges are needed for continuity and keep token use bounded.
    for item in history[-4:]:
        role = "assistant" if item.get("role") == "model" else "user"
        text_parts = [part.get("text", "") for part in item.get("parts", []) if part.get("text")]
        if text_parts:
            messages.append({"role": role, "content": "\n".join(text_parts)[:2000]})
    messages.append({"role": "user", "content": question})
    return messages


def _gemini_model_candidates():
    """Try the configured model first, then current lightweight fallback models."""
    candidates = [GEMINI_MODEL]
    for model in ("gemini-3.5-flash-lite", "gemini-3.8-flash"):
        if model not in candidates:
            candidates.append(model)
    return candidates


def _call_gemini(question, context, history):
    payload = {
        "systemInstruction": {"parts": [{"text": AI_SYSTEM_PROMPT}]},
        "contents": _build_gemini_contents(question, context, history),
        "generationConfig": {"temperature": 0.35, "maxOutputTokens": 2200}
    }
    headers = {"Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY}
    last_error = None
    for model in _gemini_model_candidates():
        try:
            print(f"Gemini attempt using model: {model}")
            data = _retry_post(
                "Gemini", GEMINI_URL.format(model=model), headers,
                payload, retries=1, timeout=(10, 50)
            )
            answer = _extract_gemini_answer(data)
            if not answer:
                raise AIProviderError("Gemini", "empty", "No text in candidates")
            print(f"Gemini model succeeded: {model}")
            return answer
        except AIProviderError as error:
            last_error = error
            # A 429 may represent a shared quota. Do not multiply quota-consuming attempts.
            if str(error.status) in ("429", "402"):
                raise
            # Try another model for transient capacity, model availability, or model-specific errors.
            if str(error.status) not in ("503", "500", "502", "504", "timeout", "404", "400", "empty", "connection"):
                raise
            print(f"Gemini model {model} unavailable ({error.status}); trying fallback model")
    if last_error:
        raise last_error
    raise AIProviderError("Gemini", "unknown", "No Gemini model candidates configured")


def _call_compatible_provider(provider, url, api_key, model, question, context, history):
    payload = {
        "model": model,
        "messages": _build_text_messages(question, context, history),
        "temperature": 0.35,
        "max_tokens": 1600
    }
    if provider == "Groq" and model in ("openai/gpt-oss-120b", "openai/gpt-oss-20b"):
        payload["reasoning_effort"] = "medium"

    data = _retry_post(
        provider, url,
        {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        payload, retries=1, timeout=(10, 35)
    )
    choices = data.get("choices", [])
    answer = ""
    if choices:
        message_content = choices[0].get("message", {}).get("content", "")
        if isinstance(message_content, str):
            answer = message_content.strip()
        elif isinstance(message_content, list):
            answer = "\n".join(
                part.get("text", "") for part in message_content if isinstance(part, dict)
            ).strip()
    if not answer:
        raise AIProviderError(provider, "empty", "No text in choices")
    return answer


def generate_ai_answer(question, chat_id, context_snapshot, history_snapshot):
    """Route requests across configured providers, respecting only provider-side limits."""
    has_visual_file = bool(context_snapshot and context_snapshot.get("inline_data"))
    if context_snapshot:
        kind = "visual attachment (Gemini-only route)" if has_visual_file else ("extracted text" if context_snapshot.get("text") else "text-only question")
        print(f"AI request context: {kind}; lecture={context_snapshot.get('lecture', 'none')}")
    providers = _configured_providers(has_visual_file)
    if not providers:
        return ("🤖 لم يتم إعداد مزود مناسب للذكاء الاصطناعي لهذا الطلب. "
                "تحقق من مفاتيح Gemini وGroq في متغيرات البيئة.", None)

    global_message = _global_ai_limit_message(has_visual_file)
    if global_message:
        return global_message, None

    for provider in providers:
        if _provider_state(provider):
            continue
        try:
            if provider == "Gemini":
                answer = _call_gemini(question, context_snapshot, history_snapshot)
            elif provider == "Groq":
                answer = _call_compatible_provider(
                    "Groq", GROQ_URL, GROQ_API_KEY, GROQ_MODEL,
                    question, context_snapshot, history_snapshot
                )
            else:
                answer = _call_compatible_provider(
                    "OpenRouter", OPENROUTER_URL, OPENROUTER_API_KEY, OPENROUTER_MODEL,
                    question, context_snapshot, history_snapshot
                )
            _clear_provider_state(provider)
            print(f"AI provider success: {provider}")
            return answer, provider
        except AIProviderError as error:
            print(f"{provider} request failed: status={error.status}, detail={error.detail}")
            _mark_provider_limited(provider, error.status, error.detail, error.retry_after)

    global_message = _global_ai_limit_message(has_visual_file)
    if global_message:
        return global_message, None
    return ("⚠️ تعذر الحصول على إجابة من خدمات الذكاء الاصطناعي حالياً بسبب عطل أو حد مؤقت. "
            "لم يتم استهلاك أي حصة شخصية. حاول مجدداً بعد قليل.", None)


def _save_ai_history(chat_id, question, answer):
    with ai_pending_lock:
        history = ai_history.setdefault(chat_id, [])
        history.extend([
            {"role": "user", "parts": [{"text": question}]},
            {"role": "model", "parts": [{"text": answer[:5000]}]}
        ])
        ai_history[chat_id] = history[-10:]


def ai_worker():
    while True:
        job = ai_job_queue.get()
        if job is None:
            ai_job_queue.task_done()
            break
        chat_id, user_id, question, status_message_id, context_snapshot, history_snapshot = job
        successful = False
        try:
            answer, provider = generate_ai_answer(
                question, chat_id, context_snapshot, history_snapshot
            )
            successful = provider is not None
            delivered = False
            try:
                delivered = bool(send_ai_answer_message(
                    chat_id,
                    status_message_id,
                    answer[:12000],
                    provider if successful else None
                ))
            except Exception as edit_error:
                print("AI status edit error:", edit_error)
                fallback_text = _plain_ai_fallback(answer, provider if successful else None)
                try:
                    bot.edit_message_text(
                        fallback_text,
                        chat_id,
                        status_message_id,
                        reply_markup=back_keyboard()
                    )
                    delivered = True
                except Exception as fallback_error:
                    print("AI fallback edit error:", fallback_error)
                    try:
                        bot.send_message(chat_id, fallback_text, reply_markup=back_keyboard())
                        delivered = True
                    except Exception as send_error:
                        print("AI answer delivery failed:", send_error)
            # Count a successful AI request only after Telegram confirms delivery.
            if successful and delivered:
                _save_ai_history(chat_id, question, answer)
            release_ai_request(user_id, successful=(successful and delivered))
            if successful and not delivered:
                print("AI answer generated but not delivered; local successful usage was NOT counted.")
        except Exception as error:
            print("AI background worker error:", error)
            release_ai_request(user_id, successful=False)
            try:
                bot.edit_message_text(
                    "⚠️ حدث خطأ غير متوقع أثناء معالجة السؤال. حاول مجدداً.",
                    chat_id, status_message_id, reply_markup=back_keyboard()
                )
            except Exception:
                try:
                    bot.send_message(chat_id, "⚠️ حدث خطأ أثناء معالجة السؤال. حاول مجدداً.", reply_markup=back_keyboard())
                except Exception as send_error:
                    print("AI failure notification error:", send_error)
        finally:
            ai_job_queue.task_done()


def start_ai_workers():
    for index in range(AI_WORKER_COUNT):
        worker = threading.Thread(
            target=ai_worker, name=f"AI-Worker-{index + 1}", daemon=True
        )
        worker.start()
    print(f"AI background workers started: {AI_WORKER_COUNT}")



def _simple_smalltalk_reply(question):
    """Return a local no-quota reply only for exact greetings/thanks, never for real questions."""
    normalized = (question or "").strip().lower()
    normalized = re.sub(r"[.!؟?،,؛;:]+", " ", normalized)
    normalized = " ".join(normalized.split())

    greetings = {
        "hi", "hello", "hey", "good morning", "good afternoon", "good evening",
        "السلام عليكم", "سلام", "مرحبا", "مرحباً", "اهلا", "أهلا", "أهلاً",
        "هلا", "هلا بيك", "شلونك", "كيف حالك", "صباح الخير", "مساء الخير"
    }
    thanks = {"thanks", "thank you", "شكرا", "شكراً", "ممنون", "تسلم", "تسلمين"}

    if normalized in greetings:
        return "أهلاً بك! 👋 أنا مساعدك الدراسي. أرسل سؤالك أو اختر محاضرة حتى أساعدك في شرحها."
    if normalized in thanks:
        return "على الرحب والسعة! 🌟 إذا عندك سؤال دراسي آخر فأنا حاضر."
    return None


def queue_ai_request(message, question):
    chat_id = message.chat.id
    user_id = message.from_user.id

    # Greetings and thanks alone are handled locally, so they do not consume quota.
    local_reply = _simple_smalltalk_reply(question)
    if local_reply:
        send_tracked(chat_id, local_reply, back_keyboard())
        return

    context_now = ai_context.get(chat_id)
    unavailable_message = _global_ai_limit_message(bool(context_now and context_now.get("inline_data")))
    if unavailable_message:
        send_tracked(chat_id, unavailable_message, back_keyboard())
        return

    accepted, reason = reserve_ai_request(user_id)
    if not accepted:
        send_tracked(chat_id, "⚠️ " + reason, back_keyboard())
        return

    try:
        status = bot.send_message(
            chat_id,
            "⏳ جارٍ تحليل سؤالك وتجهيز الإجابة...",
            reply_markup=back_keyboard()
        )
        track_message(chat_id, status)
    except Exception as error:
        print("AI status message error:", error)
        release_ai_request(user_id, successful=False)
        return
    with ai_pending_lock:
        context_snapshot = copy.deepcopy(ai_context.get(chat_id))
        history_snapshot = copy.deepcopy(ai_history.get(chat_id, []))
    job = (chat_id, user_id, question, status.message_id, context_snapshot, history_snapshot)
    try:
        ai_job_queue.put_nowait(job)
    except queue.Full:
        release_ai_request(user_id, successful=False)
        bot.edit_message_text(
            "⚠️ قائمة المساعد ممتلئة حالياً. أعد المحاولة بعد قليل.",
            chat_id, status.message_id, reply_markup=back_keyboard()
        )


def ai_admin_summary():
    total, users, _personal = get_ai_usage()
    with ai_pending_lock:
        pending = len(ai_pending_users)
    providers = _configured_providers(False)
    provider_lines = []
    for name in ("Groq", "Gemini", "OpenRouter"):
        configured = name in providers
        state = _provider_state(name) if configured else None
        if not configured:
            label = "غير مُعدّ"
        elif not state:
            label = "متاح / لم يُسجل حد"
        elif state["state"] == "daily_exhausted":
            label = "انتهى الحد اليومي الفعلي"
        else:
            remaining = max(1, int(state["blocked_until"] - time.time()))
            label = f"حد مؤقت، إعادة المحاولة بعد {remaining} ثانية"
        model = {"Groq": GROQ_MODEL, "Gemini": GEMINI_MODEL, "OpenRouter": OPENROUTER_MODEL}[name]
        provider_lines.append(f"{name}: {label} ({model})")
    return (
        "🤖 إدارة الذكاء الاصطناعي\n\n"
        f"📊 إجمالي الإجابات الناجحة المسجلة اليوم: {total}\n"
        f"👨‍🎓 الطلاب الذين استخدموا المساعد اليوم: {users}\n"
        f"⏳ الطلبات قيد المعالجة: {pending}\n"
        "🎟️ لا توجد حصص شخصية أو سقف يومي يفرضه البوت.\n"
        f"✨ Telegram Rich Messages: {'مفعّلة' if not RICH_MESSAGES_DISABLED else 'احتياطي/غير متاح'}\n\n"
        "حالة مزودي الذكاء الاصطناعي وحدودهم الفعلية:\n" + "\n".join(provider_lines) + "\n\n"
        "التوجيه: Groq للنصوص أولاً، ثم Gemini، ثم OpenRouter.\n"
        "PDF النصي: استخراج محلي ثم Groq أولاً، Gemini ثم OpenRouter.\n"
        "PDF المصوّر والصور: Gemini مع تجربة نموذج احتياطي عند ضغط الخدمة.\n\n"
        "الأوامر: /aistats لعرض الحالة، /aireset لإعادة ضبط حالة الحظر يدوياً بعد التأكد من تجدد الخدمة."
    )


def begin_ai(chat_id, intro=None):
    ai_mode[chat_id] = True
    availability_notice = _global_ai_limit_message(
        bool(ai_context.get(chat_id) and ai_context[chat_id].get("inline_data"))
    )
    intro_text = (intro or "اسأل عن موضوع هندسي، اطلب شرح محاضرة أو ترجمة، أو حل مسألة خطوة بخطوة.")
    if availability_notice:
        intro_text += "\n\n" + availability_notice
    send_tracked(
        chat_id,
        "🤖 مساعد Hard Study AI\n\n"
        + intro_text
        + "\n\nيمكنك إرسال أسئلتك دون حصة شخصية يومية. للخروج اضغط زر رجوع.",
        back_keyboard()
    )


# ==================================================
# 22G. TEXT ROUTER AND HELP
# ==================================================

def _normalize_table_digits(value):
    return str(value).translate(str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789"))


def _build_rich_html_table(columns, rows):
    """Build a native Telegram Rich Message table, not an ASCII/Unicode drawing."""
    blank = "&#x2800;"  # Accepted invisible cell content; keeps empty cells selectable.
    header_cells = "".join(
        f"<th align=\"center\" valign=\"middle\">عمود {index}</th>"
        for index in range(1, columns + 1)
    )
    body_rows = []
    for _ in range(rows):
        cells = "".join(
            f"<td align=\"center\" valign=\"middle\">{blank}</td>"
            for _ in range(columns)
        )
        body_rows.append(f"<tr>{cells}</tr>")
    return (
        "<h3>📋 جدول قابل للتحرير والنسخ</h3>"
        f"<p>عدد الأعمدة: {columns} | عدد الصفوف: {rows}</p>"
        "<table bordered>"
        f"<tr>{header_cells}</tr>"
        + "".join(body_rows)
        + "</table>"
        + "<p>يمكنك تحديد محتوى الجدول ونسخه. قد يختلف شكل اللصق حسب التطبيق الذي تلصق فيه.</p>"
    )


def _send_rich_table_message(chat_id, columns, rows):
    """Send a native Telegram Rich Message table through the configured Worker."""
    endpoint = f"{WORKER_URL}/{ACCESS_KEY}/bot{BOT_TOKEN}/sendRichMessage"
    payload = {
        "chat_id": chat_id,
        "rich_message": {
            "html": _build_rich_html_table(columns, rows),
            "is_rtl": True
        }
    }
    try:
        response = requests.post(endpoint, json=payload, timeout=(8, 25))
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.ok and data.get("ok"):
            result = data.get("result") or {}
            message_id = result.get("message_id")
            if message_id:
                bot_messages.setdefault(chat_id, []).append(message_id)
            return True
        description = str(data.get("description") or response.text or "Unknown Telegram API error")[:350]
        print(f"Rich table send rejected: HTTP {response.status_code}: {description}")
    except requests.exceptions.RequestException as error:
        print(f"Rich table transport error: {error}")
    return False


def _build_table_text_fallback(columns, rows):
    """Readable fallback without decorative border characters or underscore lines."""
    lines = ["	".join(f"عمود {index}" for index in range(1, columns + 1))]
    lines.extend("	".join("" for _ in range(columns)) for _ in range(rows))
    return "\n".join(lines)


def _try_handle_table_request(message, text):
    """Recognize Arabic/English table requests without intercepting active workflows."""
    normalized = _normalize_table_digits(text).lower()
    if "جدول" not in normalized and "table" not in normalized:
        return False
    col_match = re.search(
        r"(?:عدد\s*)?(?:عواميد|أعمدة|اعمدة|الأعمدة|الاعمدة|columns?)\s*[:：]?\s*[\(（]?\s*(\d+)",
        normalized
    )
    row_match = re.search(
        r"(?:عدد\s*)?(?:صفوف|الصفوف|rows?)\s*[:：]?\s*[\(（]?\s*(\d+)",
        normalized
    )
    if not col_match:
        col_match = re.search(r"(\d+)\s*columns?", normalized)
    if not row_match:
        row_match = re.search(r"(\d+)\s*rows?", normalized)
    if not col_match or not row_match:
        if re.search(r"عواميد|أعمدة|اعمدة|صفوف|columns?|rows?", normalized):
            bot.reply_to(
                message,
                "لإنشاء جدول قابل للنسخ أرسل مثلاً:\n"
                "انطيني جدول بعدد عواميد 3 وعدد صفوف 4\n\n"
                "عدد الصفوف هنا لا يشمل صف العناوين."
            )
            return True
        return False
    columns, rows = int(col_match.group(1)), int(row_match.group(1))
    if not (1 <= columns <= 8 and 1 <= rows <= 20):
        bot.reply_to(message, "⚠️ الحد المسموح: من 1 إلى 8 أعمدة، ومن 1 إلى 20 صفاً.")
        return True
    if _send_rich_table_message(message.chat.id, columns, rows):
        return True

    # Compatibility fallback for proxies or Telegram clients that do not accept Rich Messages.
    fallback = (
        "📋 تعذر إرسال الجدول بتنسيق Rich Message. هذه نسخة نصية مفصولة بعلامات تبويب، "
        "وقد يختلف اصطفافها عند اللصق في بعض التطبيقات.\n\n"
        f"<pre>{html.escape(_build_table_text_fallback(columns, rows))}</pre>"
    )
    bot.send_message(message.chat.id, fallback, parse_mode="HTML")
    return True




# ==================================================
# CHANNEL INDEX: UPDATE THE EXISTING PINNED MESSAGE
# ==================================================

CHANNEL_INDEX_CHAT = "@UASE_2"
CHANNEL_INDEX_MESSAGE_ID = 1145

CHANNEL_INDEX_ITEMS = [
    ("📡 الهوائيات وانتشار الموجات", "antenna"),
    ("🛩️ أنظمة الطائرة", "aircraft_systems"),
    ("🔢 التحليلات العددية", "numerical"),
    ("📻 الاتصالات التماثلية", "analog"),
    ("🌀 ديناميك الطائرة", "dynamics"),
    ("🔊 الاهتزازات والضوضاء", "vibrations"),
    ("🕹️ نظرية السيطرة", "control"),
    ("📳 مختبر الاهتزازات", "vibration_lab"),
    ("📻 مختبر الاتصالات التماثلية", "analog_lab"),
    ("☁️ ملازم Google Drive", "drive"),
    ("📝 جدول المحاضرات", "schedule"),
]

def _channel_index_keyboard(urls):
    """Build the agreed two-column index; aircraft dynamics spans a full row."""
    keyboard = InlineKeyboardMarkup(row_width=2)
    keyboard.row(
        InlineKeyboardButton(CHANNEL_INDEX_ITEMS[0][0], url=urls[0]),
        InlineKeyboardButton(CHANNEL_INDEX_ITEMS[1][0], url=urls[1]),
    )
    keyboard.row(
        InlineKeyboardButton(CHANNEL_INDEX_ITEMS[2][0], url=urls[2]),
        InlineKeyboardButton(CHANNEL_INDEX_ITEMS[3][0], url=urls[3]),
    )
    keyboard.row(InlineKeyboardButton(CHANNEL_INDEX_ITEMS[4][0], url=urls[4]))
    keyboard.row(
        InlineKeyboardButton(CHANNEL_INDEX_ITEMS[5][0], url=urls[5]),
        InlineKeyboardButton(CHANNEL_INDEX_ITEMS[6][0], url=urls[6]),
    )
    keyboard.row(
        InlineKeyboardButton(CHANNEL_INDEX_ITEMS[7][0], url=urls[7]),
        InlineKeyboardButton(CHANNEL_INDEX_ITEMS[8][0], url=urls[8]),
    )
    keyboard.row(
        InlineKeyboardButton(CHANNEL_INDEX_ITEMS[9][0], url=urls[9]),
        InlineKeyboardButton(CHANNEL_INDEX_ITEMS[10][0], url=urls[10]),
    )
    return keyboard


def _channel_index_permission_check():
    """Confirm this bot can edit messages in the configured channel."""
    me = bot.get_me()
    member = bot.get_chat_member(CHANNEL_INDEX_CHAT, me.id)
    status = getattr(member, "status", "")
    can_edit = getattr(member, "can_edit_messages", False)
    return status == "administrator" and bool(can_edit)


@bot.message_handler(commands=["setindex"])
def start_channel_index_setup(message):
    if message.chat.type != "private" or not is_admin(message.from_user.id):
        return
    try:
        if not _channel_index_permission_check():
            bot.reply_to(
                message,
                "⛔ لم أتحقق من صلاحية تعديل رسائل الآخرين في قناة @UASE_2. "
                "تأكد من صلاحية Edit Messages ثم أعد المحاولة."
            )
            return
    except Exception as error:
        print("Channel index permission check failed:", error)
        bot.reply_to(message, "⚠️ تعذر التحقق من صلاحيات البوت في القناة. راجع سجل الاستضافة ثم أعد المحاولة.")
        return

    index_setup_state[message.chat.id] = True
    instructions = [
        "📚 إعداد فهرس القناة القديمة",
        "أرسل 11 رابطاً، كل رابط في سطر مستقل، بالترتيب التالي:",
        "1. الهوائيات وانتشار الموجات",
        "2. أنظمة الطائرة",
        "3. التحليلات العددية",
        "4. الاتصالات التماثلية",
        "5. ديناميك الطائرة",
        "6. الاهتزازات والضوضاء",
        "7. نظرية السيطرة",
        "8. مختبر الاهتزازات",
        "9. مختبر الاتصالات التماثلية",
        "10. ملازم Google Drive",
        "11. جدول المحاضرات",
        "",
        "سأضيف الأزرار إلى الرسالة القديمة رقم 1145 دون تغيير نصها أو إنشاء منشور جديد.",
        "للإلغاء أرسل /cancelindex",
    ]
    bot.reply_to(message, "\n".join(instructions))


@bot.message_handler(commands=["cancelindex"])
def cancel_channel_index_setup(message):
    if message.chat.type == "private":
        index_setup_state.pop(message.chat.id, None)
        bot.reply_to(message, "تم إلغاء إعداد فهرس القناة. لم يتم إجراء أي تعديل عليها.")


@bot.message_handler(commands=["removeindex"])
def remove_channel_index_buttons(message):
    if message.chat.type != "private" or not is_admin(message.from_user.id):
        return

    try:
        bot.edit_message_reply_markup(
            chat_id=CHANNEL_INDEX_CHAT,
            message_id=CHANNEL_INDEX_MESSAGE_ID,
            reply_markup=None
        )
        bot.reply_to(message, "✅ تمت إزالة جميع أزرار الفهرس.")
    except Exception as error:
        print("Channel index button removal failed:", error)
        bot.reply_to(message, f"❌ تعذرت إزالة الأزرار: {str(error)[:500]}")


@bot.message_handler(
    func=lambda message: message.chat.type == "private"
    and message.content_type == "text"
    and message.chat.id in index_setup_state
)
def receive_channel_index_links(message):
    if not is_admin(message.from_user.id):
        index_setup_state.pop(message.chat.id, None)
        return

    raw_lines = [line.strip() for line in (message.text or "").splitlines() if line.strip()]
    if len(raw_lines) != len(CHANNEL_INDEX_ITEMS):
        bot.reply_to(
            message,
            f"⚠️ أحتاج 11 رابطاً بالضبط، رابطاً واحداً في كل سطر. وصلني {len(raw_lines)} رابطاً.\n"
            "أعد إرسال الروابط كلها بالترتيب، أو أرسل /cancelindex للإلغاء."
        )
        return

    invalid = [i + 1 for i, url in enumerate(raw_lines) if not re.match(r"^https://\S+$", url, re.IGNORECASE)]
    if invalid:
        bot.reply_to(
            message,
            "⚠️ الروابط في الأسطر التالية غير صالحة أو لا تبدأ بـ https://: "
            + ", ".join(map(str, invalid))
            + "\nأعد إرسال الروابط الـ11 كاملة."
        )
        return

    try:
        if not _channel_index_permission_check():
            raise PermissionError("Missing can_edit_messages permission")
        keyboard = _channel_index_keyboard(raw_lines)
        bot.edit_message_reply_markup(
            chat_id=CHANNEL_INDEX_CHAT,
            message_id=CHANNEL_INDEX_MESSAGE_ID,
            reply_markup=keyboard
        )
        index_setup_state.pop(message.chat.id, None)
        bot.reply_to(
            message,
            "✅ تمت إضافة أزرار الفهرس إلى المنشور القديم رقم 1145.\n"
            "لم أنشئ منشوراً جديداً ولم أغيّر نص الرسالة أو قاعدة بيانات البوت.\n"
            "راجع المنشور في القناة وتأكد من عمل الروابط."
        )
    except Exception as error:
        error_text = str(error)
        if "message is not modified" in error_text.lower():
            index_setup_state.pop(message.chat.id, None)
            bot.reply_to(
                message,
                "✅ لوحة أزرار المنشور مطابقة بالفعل للروابط التي أرسلتها. "
                "لا حاجة إلى تحديثها. لم يتم تغيير نص المنشور أو حذفه."
            )
        else:
            print("Channel index update failed:", error)
            bot.reply_to(
                message,
                "❌ لم أتمكن من تحديث لوحة أزرار المنشور القديم. "
                "لم يتم حذف المنشور أو تغيير نصه.\n"
                f"تفاصيل الخطأ: {error_text[:500]}"
            )


@bot.message_handler(
    func=lambda message: message.content_type == "text"
    and not (message.text or "").startswith("/")
)
def handle_platform_text(message):
    if message.chat.type != "private":
        return
    chat_id = message.chat.id
    user_id = message.from_user.id
    text = (message.text or "").strip()
    if not text:
        return

    if text == MAIN_MENU_BUTTON_TEXT:
        return_to_main_menu(chat_id, user_id)
        return
    if text == BACK_BUTTON_TEXT:
        go_back(chat_id, user_id)
        return

    if chat_id in quiz_fill_mode:
        attempt_id, qid = quiz_fill_mode.pop(chat_id)
        accepted = conn.execute("SELECT answer_text FROM quiz_accepted_answers WHERE question_id=?", (qid,)).fetchall()
        normalized = _quiz_normalize_answer(text)
        is_correct = any(normalized == _quiz_normalize_answer(row[0]) for row in accepted)
        _quiz_after_answer(chat_id, attempt_id, qid, text, is_correct)
        return

    ai_setup = quiz_ai_setup_state.get(chat_id)
    if ai_setup and (ai_setup.get("awaiting_text") or ai_setup.get("collecting_text")) and is_admin(user_id):
        current_text = ai_setup.get("direct_text", "")
        if len(current_text) + len(text) > 150000:
            bot.reply_to(message, "وصل النص إلى الحد الأقصى (150 ألف حرف). اضغط زر إنهاء إدخال النص للمتابعة.")
            return
        ai_setup["direct_text"] = (current_text + "\n\n" + text).strip()
        ai_setup["awaiting_text"] = False
        ai_setup["collecting_text"] = True
        keyboard = InlineKeyboardMarkup()
        keyboard.add(InlineKeyboardButton("✅ انتهيت من إرسال النص", callback_data="qaitext_done"))
        keyboard.add(InlineKeyboardButton("❌ إلغاء", callback_data="qadmin_ai"))
        bot.reply_to(message, f"✅ تم استلام النص ({len(ai_setup['direct_text'])} حرفاً). يمكنك إرسال جزء آخر، أو اضغط إنهاء عند اكتمال المحتوى.", reply_markup=keyboard)
        return

    if ai_setup and ai_setup.get("awaiting_count") and is_admin(user_id):
        raw_count = (message.text or "").strip()
        if raw_count.isdigit() and 1 <= int(raw_count) <= 100:
            ai_setup["awaiting_count"] = False
            selected = ai_setup.get("selected_ids") or ai_setup.get("available_ids", [])
            subject = ai_setup["subject"]
            direct_text = ai_setup.get("direct_text")
            quiz_ai_setup_state.pop(chat_id, None)
            if direct_text:
                _quiz_ai_start_generation_from_text(chat_id, subject, direct_text, int(raw_count))
            else:
                _quiz_ai_start_generation(chat_id, subject, selected, int(raw_count))
        else:
            bot.reply_to(message, "أرسل رقماً صحيحاً من 1 إلى 100، أو /quizcancel للإلغاء.")
        return

    if chat_id in quiz_admin_state:
        if _quiz_handle_admin_text(message):
            return

    if chat_id in search_mode:
        search_mode.pop(chat_id, None)
        perform_search(chat_id, user_id, text)
        return
    if chat_id in ai_mode:
        ai_mode.pop(chat_id, None)
        send_tracked(chat_id, "🤖 المساعد الذكي مؤجل حالياً. انتقل إلى قسم الاختبارات.", back_keyboard())
        return

    if _try_handle_table_request(message, text):
        return


@bot.message_handler(commands=["ask"])
def ask_command(message):
    if message.chat.type == "private":
        bot.reply_to(message, "🤖 المساعد الذكي مؤجل حالياً. يمكنك استخدام اختبارات Hard Study Quiz دون الحاجة إلى API.")


@bot.message_handler(commands=["aistats"])
def ai_stats_command(message):
    if message.chat.type == "private" and is_admin(message.from_user.id):
        jobs = conn.execute("SELECT COUNT(*),COALESCE(SUM(next_chunk),0),COALESCE(SUM(generated_count),0) FROM quiz_ai_jobs").fetchone()
        pending = conn.execute("SELECT COUNT(*) FROM quiz_import_staging WHERE status='pending' AND batch_id IN (SELECT job_id FROM quiz_ai_jobs)").fetchone()[0]
        bot.reply_to(message, f"🧠 إحصائيات توليد الأسئلة\nالعمليات المسجلة: {jobs[0]}\nدفعات Gemini المكتملة: {jobs[1]}\nالأسئلة المولّدة: {jobs[2]}\nأسئلة بانتظار مراجعتك: {pending}\n\nهذه الإحصائيات لا تعرض استهلاك الرموز أو الحصة المتبقية؛ تلك المعلومات يديرها Google AI Studio.")


@bot.message_handler(commands=["aireset"])
def ai_reset_provider_limits_command(message):
    if message.chat.type != "private" or not is_admin(message.from_user.id):
        return
    bot.reply_to(message, "لا يستطيع البوت إعادة ضبط حصة Gemini. حدود الاستخدام المجاني يحددها Google وتُستعاد وفق نافذة الحصة الخاصة بالموديل. عمليات التوليد المتوقفة محفوظة ويمكن استكمالها من (عمليات التوليد السابقة).")


@bot.message_handler(commands=["quizcancel"])
def quiz_cancel_command(message):
    if message.chat.type != "private" or not is_admin(message.from_user.id):
        return
    quiz_admin_state.pop(message.chat.id, None)
    quiz_admin_scope.pop(message.chat.id, None)
    quiz_pdf_import_mode.pop(message.chat.id, None)
    quiz_ai_setup_state.pop(message.chat.id, None)
    bot.reply_to(message, "تم إلغاء عملية إضافة أو استيراد أو توليد الأسئلة.")


@bot.message_handler(commands=["help"])
def help_command(message):
    bot.reply_to(
        message,
        "📘 أوامر المنصة:\n"
        "/start فتح المنصة\n/myid عرض رقم حسابك\n/help المساعدة\n\n"
        "للمسؤول:\n/setschedule لبدء رفع أو تحديث جدول المحاضرات (صورة أو ملف واحد)\n"
        "/cancelschedule لإلغاء عملية الرفع\n"
        "/quizcancel إلغاء إضافة أو استيراد الأسئلة"
    )


# ==================================================
# 22H. HARD STUDY QUIZ ENGINE (LOCAL, NO AI API)
# ==================================================

QUIZ_TYPES = {"mcq": "اختيار من متعدد", "tf": "صح أو خطأ", "fill": "أكمل الفراغ"}


def _quiz_clear_chat_state(chat_id):
    runtime = quiz_runtime.pop(chat_id, None)
    if runtime:
        try:
            conn.execute("UPDATE quiz_attempts SET status='abandoned' WHERE id=? AND status='in_progress'", (runtime["attempt_id"],))
            conn.commit()
        except sqlite3.Error as error:
            print("Quiz abandon update error:", error)
    quiz_fill_mode.pop(chat_id, None)
    quiz_setup_state.pop(chat_id, None)
    quiz_admin_state.pop(chat_id, None)
    quiz_admin_scope.pop(chat_id, None)
    quiz_pdf_import_mode.pop(chat_id, None)
    quiz_ai_setup_state.pop(chat_id, None)


def _quiz_now():
    return datetime.now(AI_BAGHDAD_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _quiz_normalize_answer(value):
    value = (value or "").strip().casefold()
    value = re.sub(r"[\u064b-\u065f\u0670]", "", value)
    value = value.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    value = re.sub(r"\s+", " ", value)
    return value.strip(" .،,؛;:!?؟")


def _quiz_parse_blocks(raw_text, forced_type=None):
    """Parse the documented plain-text question template. No answers are guessed."""
    source = (raw_text or "").replace("\r", "").strip()
    if not source:
        return [], ["النص فارغ."]
    blocks = re.split(r"(?m)^\s*(?:-{3,}|={3,})\s*$", source)
    parsed, errors = [], []
    for block_no, block in enumerate(blocks, 1):
        lines = [line.strip() for line in block.splitlines() if line.strip() and not re.match(r"^\[الصفحة\s+\d+\]$", line.strip())]
        if not lines:
            continue
        q_match = None
        q_line_index = None
        for line_index, line in enumerate(lines):
            q_match = re.match(r"^(?:Q(?:uestion)?\s*\d*|سؤال\s*\d*)\s*[:：]\s*(.+)$", line, re.I)
            if q_match:
                q_line_index = line_index
                break
        if not q_match:
            errors.append(f"الكتلة {block_no}: لم أجد سطراً يبدأ بـ Question: أو سؤال:")
            continue
        question_parts = [q_match.group(1).strip()]
        for continuation in lines[q_line_index + 1:]:
            if re.match(r"^(?:Type|النوع|Answer|Correct\s*Answer|الإجابة(?:\s*الصحيحة)?|الجواب|Explanation|التفسير|الشرح)\s*[:：]", continuation, re.I) or re.match(r"^[A-D]\s*[).:\-]", continuation, re.I):
                break
            question_parts.append(continuation)
        question_text = " ".join(question_parts).strip()
        type_value = forced_type
        for line in lines:
            m = re.match(r"^(?:Type|النوع)\s*[:：]\s*(.+)$", line, re.I)
            if m:
                token = m.group(1).strip().lower()
                type_value = "mcq" if token in ("mcq", "اختيار", "اختيار من متعدد") else "tf" if token in ("tf", "true/false", "صح وخطأ") else "fill" if token in ("fill", "blank", "اكمل", "أكمل الفراغ") else type_value
        options = []
        answer = ""
        explanation = ""
        for line in lines:
            om = re.match(r"^([A-D])\s*[).:\-]\s*(.+)$", line, re.I)
            if om:
                options.append((om.group(1).upper(), om.group(2).strip()))
                continue
            am = re.match(r"^(?:Answer|Correct\s*Answer|الإجابة(?:\s*الصحيحة)?|الجواب)\s*[:：]\s*(.+)$", line, re.I)
            if am:
                answer = am.group(1).strip()
                continue
            em = re.match(r"^(?:Explanation|التفسير|الشرح)\s*[:：]\s*(.*)$", line, re.I)
            if em:
                explanation = em.group(1).strip()
        qtype = type_value or ("mcq" if options else "fill")
        if qtype == "mcq":
            if len(options) < 2:
                errors.append(f"الكتلة {block_no}: سؤال الاختيار يحتاج خيارين على الأقل.")
                continue
            correct_letter = answer[:1].upper()
            correct_text = None
            if correct_letter in [x[0] for x in options]:
                correct_text = next(x[1] for x in options if x[0] == correct_letter)
            else:
                correct_text = next((x[1] for x in options if _quiz_normalize_answer(x[1]) == _quiz_normalize_answer(answer)), None)
            if not answer or not correct_text:
                errors.append(f"الكتلة {block_no}: الإجابة الصحيحة غير محددة أو لا تطابق الخيارات.")
                continue
            parsed.append({"type": "mcq", "question": question_text, "options": [{"text": t, "correct": t == correct_text} for _, t in options], "answers": [], "explanation": explanation})
        elif qtype == "tf":
            norm = _quiz_normalize_answer(answer)
            truth = {"صح", "صحيح", "true", "yes", "1"}
            falsehood = {"خطا", "خاطئ", "false", "no", "0"}
            if norm not in truth | falsehood:
                errors.append(f"الكتلة {block_no}: إجابة الصح والخطأ يجب أن تكون صح أو خطأ.")
                continue
            is_true = norm in truth
            parsed.append({"type": "tf", "question": question_text, "options": [{"text": "صح", "correct": is_true}, {"text": "خطأ", "correct": not is_true}], "answers": [], "explanation": explanation})
        elif qtype == "fill":
            answers = [x.strip() for x in re.split(r"[|;؛]", answer) if x.strip()]
            if not answers:
                errors.append(f"الكتلة {block_no}: أضف إجابة واحدة على الأقل بعد Answer:.")
                continue
            parsed.append({"type": "fill", "question": question_text, "options": [], "answers": answers, "explanation": explanation})
        else:
            errors.append(f"الكتلة {block_no}: نوع السؤال غير معروف.")
    return parsed, errors


def _quiz_legacy_required_quiz_id(subject):
    """
    Compatibility for older databases whose quiz_questions table still has a
    required quiz_id column. Current Hard Study Quiz does not use quiz containers.
    If a foreign key exists, reuse a real parent row; never fabricate a FK value.
    For a legacy non-FK column, reuse the existing legacy bucket or initialize it
    to 1. This does not alter or delete existing rows.
    """
    info = conn.execute("PRAGMA table_info(quiz_questions)").fetchall()
    column = next((row for row in info if row[1] == "quiz_id"), None)
    if not column:
        return None
    # PRAGMA table_info: cid, name, type, notnull, default, pk
    if not column[3] or column[4] is not None:
        return None

    foreign_keys = conn.execute("PRAGMA foreign_key_list(quiz_questions)").fetchall()
    fk = next((row for row in foreign_keys if row[3] == "quiz_id"), None)
    if fk:
        target_table, target_column = fk[2], fk[4]
        target_info = conn.execute(f'PRAGMA table_info("{target_table}")').fetchall()
        target_names = {row[1] for row in target_info}
        if target_column not in target_names:
            target_column = next((row[1] for row in target_info if row[5]), target_column)
        quoted_table = '"' + target_table.replace('"', '""') + '"'
        quoted_col = '"' + target_column.replace('"', '""') + '"'
        if "subject" in target_names:
            row = conn.execute(
                f"SELECT {quoted_col} FROM {quoted_table} WHERE subject=? ORDER BY {quoted_col} DESC LIMIT 1",
                (subject,)
            ).fetchone()
        else:
            row = conn.execute(
                f"SELECT {quoted_col} FROM {quoted_table} ORDER BY {quoted_col} DESC LIMIT 1"
            ).fetchone()
        if not row:
            raise sqlite3.IntegrityError(
                "الجدول القديم يتطلب quiz_id مرتبطاً بسجل أب، لكن لم يُعثر على سجل صالح في جدول الاختبارات."
            )
        return row[0]

    existing = conn.execute(
        "SELECT quiz_id FROM quiz_questions WHERE quiz_id IS NOT NULL ORDER BY quiz_id DESC LIMIT 1"
    ).fetchone()
    return existing[0] if existing else 1


def _quiz_question_column_values(subject, payload, created_by, file_row_id=None, include_quiz_id=True):
    """Build values for both current quiz tables and older denormalized schemas."""
    question = str(payload.get("question") or "")
    options = payload.get("options") or []
    option_texts = [str(item.get("text") or "") for item in options]
    correct_index = next(
        (index for index, item in enumerate(options) if item.get("correct")),
        None,
    )
    correct_letter = chr(65 + correct_index) if correct_index is not None else ""
    correct_text = option_texts[correct_index] if correct_index is not None else ""
    answers = [str(value) for value in (payload.get("answers") or []) if str(value).strip()]
    answer_text = " | ".join(answers) if answers else correct_text
    now = _quiz_now()

    values = {
        "subject": subject,
        "file_row_id": file_row_id,
        "question_type": payload.get("type", "mcq"),
        "type": payload.get("type", "mcq"),
        "question_text": question,
        "question": question,
        "text": question,
        "explanation": payload.get("explanation", ""),
        "points": payload.get("points", 1),
        "created_by": created_by,
        "created_at": now,
        "updated_at": now,
        "is_active": 1,
        "difficulty": payload.get("difficulty", "medium"),
        "source_page": payload.get("source_page"),
        "source_evidence": payload.get("source_evidence", ""),
        "generation_source": payload.get("generation_source", "manual"),
        "answer": answer_text,
        "answer_text": answer_text,
        "correct_answer": correct_text or answer_text,
        "correct_option": correct_letter,
        "correct_option_index": correct_index if correct_index is not None else 0,
        "correct_index": correct_index if correct_index is not None else 0,
        "answer_index": correct_index if correct_index is not None else 0,
        "options_json": json.dumps(option_texts, ensure_ascii=False),
    }

    for index in range(4):
        values[f"option{index + 1}"] = option_texts[index] if index < len(option_texts) else ""
        values[f"option_{index + 1}"] = option_texts[index] if index < len(option_texts) else ""
        values[f"option_{chr(97 + index)}"] = option_texts[index] if index < len(option_texts) else ""

    if include_quiz_id:
        legacy_quiz_id = _quiz_legacy_required_quiz_id(subject)
        if legacy_quiz_id is not None:
            values["quiz_id"] = legacy_quiz_id

    return values, correct_index


def _quiz_save_question(subject, payload, created_by, file_row_id=None, commit=True):
    table_info = conn.execute("PRAGMA table_info(quiz_questions)").fetchall()
    values, correct_index = _quiz_question_column_values(
        subject, payload, created_by, file_row_id
    )

    columns = []
    insert_values = []
    unsupported_required = []
    for column in table_info:
        name, declared_type = column[1], (column[2] or "").upper()
        not_null, default_value, is_primary_key = column[3], column[4], column[5]
        if name in values:
            value = values[name]
            if name == "correct_option" and ("INT" in declared_type or "REAL" in declared_type):
                value = (correct_index + 1) if correct_index is not None else 0
            columns.append(name)
            insert_values.append(value)
        elif is_primary_key:
            continue
        elif not_null and default_value is None:
            unsupported_required.append(name)

    if unsupported_required:
        raise sqlite3.IntegrityError(
            "Unsupported required legacy quiz_questions columns: "
            + ", ".join(unsupported_required)
        )

    quoted_columns = ",".join('"' + name.replace('"', '""') + '"' for name in columns)
    placeholders = ",".join("?" for _ in insert_values)
    cur = conn.execute(
        f"INSERT INTO quiz_questions({quoted_columns}) VALUES({placeholders})",
        insert_values,
    )
    question_id = cur.lastrowid

    for option in payload.get("options", []):
        conn.execute(
            "INSERT INTO quiz_options(question_id,option_text,is_correct) VALUES(?,?,?)",
            (question_id, option["text"], int(option["correct"])),
        )
    for answer in payload.get("answers", []):
        conn.execute(
            "INSERT INTO quiz_accepted_answers(question_id,answer_text) VALUES(?,?)",
            (question_id, answer),
        )
    if commit:
        conn.commit()
    return question_id


def _quiz_update_question(question_id, payload):
    try:
        conn.execute("BEGIN")
        current = conn.execute(
            "SELECT subject,file_row_id,created_by FROM quiz_questions WHERE id=?",
            (question_id,),
        ).fetchone()
        if not current:
            raise sqlite3.IntegrityError("Question not found.")
        subject, file_row_id, created_by = current
        values, correct_index = _quiz_question_column_values(
            subject, payload, created_by, file_row_id, include_quiz_id=False
        )
        table_info = conn.execute("PRAGMA table_info(quiz_questions)").fetchall()
        assignments, update_values = [], []
        for column in table_info:
            name, declared_type = column[1], (column[2] or "").upper()
            if name not in values or column[5]:
                continue
            value = values[name]
            if name == "correct_option" and ("INT" in declared_type or "REAL" in declared_type):
                value = (correct_index + 1) if correct_index is not None else 0
            assignments.append('"' + name.replace('"', '""') + '"=?')
            update_values.append(value)
        if assignments:
            conn.execute(
                "UPDATE quiz_questions SET " + ",".join(assignments) + " WHERE id=?",
                update_values + [question_id],
            )
        conn.execute("DELETE FROM quiz_options WHERE question_id=?", (question_id,))
        conn.execute("DELETE FROM quiz_accepted_answers WHERE question_id=?", (question_id,))
        for option in payload.get("options", []):
            conn.execute(
                "INSERT INTO quiz_options(question_id,option_text,is_correct) VALUES(?,?,?)",
                (question_id, option["text"], int(option["correct"])),
            )
        for answer in payload.get("answers", []):
            conn.execute(
                "INSERT INTO quiz_accepted_answers(question_id,answer_text) VALUES(?,?)",
                (question_id, answer),
            )
        conn.commit()
        return True
    except sqlite3.Error:
        conn.rollback()
        raise

def show_quiz_home(chat_id):
    current_screen[chat_id] = "quiz_home"
    keyboard = subjects_keyboard("quizsubject")
    keyboard.row(InlineKeyboardButton("📊 نتائجي", callback_data="quiz_my_results"), InlineKeyboardButton("🧠 مراجعة أخطائي", callback_data="quiz_review_errors"))
    keyboard.add(InlineKeyboardButton("🏆 المتصدرون", callback_data="quiz_leaderboard"))
    send_tracked(chat_id, "📝 Hard Study Quiz\n\nاختر المادة التي تريد التدرب عليها. جميع الاختبارات تدريبية، دون مؤقت، ويتم التصحيح محلياً.", keyboard)


def show_quiz_subject(chat_id, index):
    if not 0 <= index < len(SUBJECTS):
        return
    subject = SUBJECTS[index]
    total = conn.execute("SELECT COUNT(*) FROM quiz_questions WHERE subject=? AND is_active=1", (subject,)).fetchone()[0]
    keyboard = InlineKeyboardMarkup()
    if total:
        keyboard.add(InlineKeyboardButton(f"📚 جميع أسئلة المادة ({total})", callback_data=f"quiz_all:{index}"))
    files = conn.execute("""
        SELECT f.id, f.file_name,
               (SELECT COUNT(*) FROM quiz_questions q
                WHERE q.subject=f.subject AND q.is_active=1
                AND (q.file_row_id=f.id OR q.file_row_id IS NULL))
        FROM files f WHERE f.subject=? ORDER BY f.id
    """, (subject,)).fetchall()
    files = [row for row in files if row[2] > 0]
    for row_id, file_name, count in files:
        label = (file_name or f"محاضرة {row_id}")[:42]
        keyboard.add(InlineKeyboardButton(f"📄 {label} ({count})", callback_data=f"quiz_file:{row_id}"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="quiz_home"))
    add_home_button(keyboard)
    current_screen[chat_id] = ("quiz_subject", index)
    send_tracked(chat_id, f"📖 {subject}\n\nالأسئلة المتاحة: {total}\nاختر نطاق الاختبار:", keyboard)


def setup_quiz(chat_id, subject, file_row_id=None):
    if file_row_id is None:
        count = conn.execute("SELECT COUNT(*) FROM quiz_questions WHERE subject=? AND is_active=1", (subject,)).fetchone()[0]
    else:
        count = conn.execute("SELECT COUNT(*) FROM quiz_questions WHERE subject=? AND is_active=1 AND (file_row_id=? OR file_row_id IS NULL)", (subject, file_row_id)).fetchone()[0]
    if not count:
        send_tracked(chat_id, "لا توجد أسئلة معتمدة لهذا الاختيار حتى الآن.", back_keyboard())
        return
    quiz_setup_state[chat_id] = {"subject": subject, "file_row_id": file_row_id, "available": count}
    keyboard = InlineKeyboardMarkup(row_width=2)
    for n in (5, 10, 20):
        if count >= n:
            keyboard.add(InlineKeyboardButton(f"{n} أسئلة", callback_data=f"quiz_count:{n}"))
    keyboard.add(InlineKeyboardButton(f"كل الأسئلة ({count})", callback_data="quiz_count:all"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="back"))
    send_tracked(chat_id, f"⚙️ إعداد الاختبار\n\nعدد الأسئلة المتاحة: {count}\nاختر عدد الأسئلة:", keyboard)


def _quiz_begin_attempt(chat_id, user_id, count, reveal_mode):
    setup = quiz_setup_state.get(chat_id)
    if not setup:
        send_tracked(chat_id, "انتهت جلسة إعداد الاختبار. ابدأ من جديد.", back_keyboard())
        return
    subject, file_row_id = setup["subject"], setup["file_row_id"]
    if file_row_id is None:
        rows = conn.execute("SELECT id FROM quiz_questions WHERE subject=? AND is_active=1", (subject,)).fetchall()
    else:
        rows = conn.execute("SELECT id FROM quiz_questions WHERE subject=? AND is_active=1 AND (file_row_id=? OR file_row_id IS NULL)", (subject, file_row_id)).fetchall()
    ids = [r[0] for r in rows]
    if not ids:
        send_tracked(chat_id, "لم تعد هناك أسئلة متاحة لهذا الاختبار.", back_keyboard())
        return
    random.shuffle(ids)
    ids = ids[:min(int(count), len(ids))]
    cur = conn.execute("""
        INSERT INTO quiz_attempts(user_id,subject,total_questions,reveal_mode,question_ids,current_index,created_at)
        VALUES(?,?,?,?,?,?,?)
    """, (user_id, subject, len(ids), reveal_mode, json.dumps(ids), 0, _quiz_now()))
    conn.commit()
    attempt_id = cur.lastrowid
    quiz_setup_state.pop(chat_id, None)
    quiz_runtime[chat_id] = {"attempt_id": attempt_id, "user_id": user_id, "question_ids": ids, "index": 0, "reveal_mode": reveal_mode, "answered": False}
    send_tracked(chat_id, f"🚀 بدأ الاختبار التدريبي\nالمادة: {subject}\nعدد الأسئلة: {len(ids)}\nطريقة عرض الحلول: {'بعد كل سؤال' if reveal_mode == 'each' else 'بعد التسليم'}", back_keyboard())
    _quiz_show_current(chat_id)


def _quiz_show_current(chat_id):
    runtime = quiz_runtime.get(chat_id)
    if not runtime:
        return
    ids = runtime["question_ids"]
    index = runtime["index"]
    if index >= len(ids):
        _quiz_finish_attempt(chat_id)
        return
    qid = ids[index]
    row = conn.execute("SELECT question_type,question_text FROM quiz_questions WHERE id=? AND is_active=1", (qid,)).fetchone()
    if not row:
        runtime["index"] += 1
        _quiz_show_current(chat_id)
        return
    qtype, question = row
    keyboard = InlineKeyboardMarkup()
    if qtype in ("mcq", "tf"):
        options = conn.execute("SELECT id,option_text FROM quiz_options WHERE question_id=? ORDER BY id", (qid,)).fetchall()
        options = list(options)
        random.shuffle(options)
        for option_id, option_text in options:
            keyboard.add(InlineKeyboardButton(option_text[:60], callback_data=f"qans:{runtime['attempt_id']}:{qid}:{option_id}"))
    else:
        keyboard.add(InlineKeyboardButton("✍️ كتابة الإجابة", callback_data=f"qfill:{runtime['attempt_id']}:{qid}"))
    keyboard.add(InlineKeyboardButton("🏁 إنهاء الاختبار", callback_data=f"qfinish:{runtime['attempt_id']}"))
    send_tracked(chat_id, f"📝 السؤال {index+1} من {len(ids)}\n\n{question}", keyboard)


def _quiz_record_answer(chat_id, attempt_id, question_id, answer_text, is_correct):
    runtime = quiz_runtime.get(chat_id)
    if not runtime or runtime["attempt_id"] != attempt_id or runtime.get("answered"):
        return False
    attempt = conn.execute("SELECT user_id,status FROM quiz_attempts WHERE id=?", (attempt_id,)).fetchone()
    if not attempt or attempt[1] != "in_progress":
        return False
    if runtime and attempt[0] != runtime["user_id"]:
        return False
    points = 1.0 if is_correct else 0.0
    conn.execute("""
        INSERT OR REPLACE INTO quiz_answers(attempt_id,question_id,answer_text,is_correct,points_awarded,answered_at)
        VALUES(?,?,?,?,?,?)
    """, (attempt_id, question_id, answer_text[:1000], int(is_correct), points, _quiz_now()))
    conn.commit()
    return True


def _quiz_after_answer(chat_id, attempt_id, question_id, answer_text, is_correct):
    runtime = quiz_runtime.get(chat_id)
    if not runtime or runtime["attempt_id"] != attempt_id:
        return
    if not _quiz_record_answer(chat_id, attempt_id, question_id, answer_text, is_correct):
        return
    runtime["answered"] = True
    if runtime["reveal_mode"] == "each":
        row = conn.execute("SELECT explanation FROM quiz_questions WHERE id=?", (question_id,)).fetchone()
        correct_text = _quiz_correct_answer_text(question_id)
        result = "✅ إجابة صحيحة!" if is_correct else f"❌ إجابة غير صحيحة.\nالإجابة الصحيحة: {correct_text}"
        if row and row[0]:
            result += "\n\n💡 التفسير: " + row[0]
    else:
        result = "تم تسجيل إجابتك. ستظهر الحلول بعد تسليم الاختبار."
    keyboard = InlineKeyboardMarkup()
    keyboard.add(InlineKeyboardButton("السؤال التالي ➡️", callback_data=f"quiznext:{attempt_id}"))
    send_tracked(chat_id, result, keyboard)


def _quiz_correct_answer_text(question_id):
    row = conn.execute("SELECT option_text FROM quiz_options WHERE question_id=? AND is_correct=1", (question_id,)).fetchone()
    if row:
        return row[0]
    rows = conn.execute("SELECT answer_text FROM quiz_accepted_answers WHERE question_id=?", (question_id,)).fetchall()
    return " / ".join(x[0] for x in rows) if rows else "غير محددة"


def _quiz_finish_attempt(chat_id):
    runtime = quiz_runtime.pop(chat_id, None)
    if not runtime:
        return
    attempt_id = runtime["attempt_id"]
    user_id = runtime["user_id"]
    total = len(runtime["question_ids"])
    answered = conn.execute("SELECT COUNT(*) FROM quiz_answers WHERE attempt_id=?", (attempt_id,)).fetchone()[0]
    score = conn.execute("SELECT COALESCE(SUM(points_awarded),0) FROM quiz_answers WHERE attempt_id=?", (attempt_id,)).fetchone()[0]
    percent = (score / total * 100) if total else 0
    conn.execute("UPDATE quiz_attempts SET status='finished',score=?,finished_at=? WHERE id=?", (score, _quiz_now(), attempt_id))
    conn.commit()
    cur = conn.execute("INSERT OR IGNORE INTO quiz_public_ids(user_id) VALUES(?)", (user_id,))
    conn.commit()
    alias_row = conn.execute("SELECT id,public_alias FROM quiz_public_ids WHERE user_id=?", (user_id,)).fetchone()
    alias = alias_row[1]
    if not alias:
        alias = f"طالب {alias_row[0]:03d}"
        conn.execute("UPDATE quiz_public_ids SET public_alias=? WHERE user_id=?", (alias, user_id))
        conn.commit()
    subject = conn.execute("SELECT subject FROM quiz_attempts WHERE id=?", (attempt_id,)).fetchone()[0]
    summary = (f"🏁 انتهى الاختبار التدريبي\n\n📚 المادة: {subject}\n"
               f"📝 الإجابات: {answered}/{total}\n✅ الدرجة: {score:g}/{total}\n"
               f"📊 النسبة: {percent:.1f}%\n🕶️ معرفك في الترتيب المجهول: {alias}")
    keyboard = InlineKeyboardMarkup()
    keyboard.add(InlineKeyboardButton("🏆 لوحة المتصدرين", callback_data="quiz_leaderboard"))
    keyboard.add(InlineKeyboardButton("🔁 اختبار جديد", callback_data="quiz_home"))
    keyboard.add(InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="main_menu"))
    send_tracked(chat_id, summary, keyboard)
    if runtime["reveal_mode"] == "end":
        for qid in runtime["question_ids"]:
            qrow = conn.execute("SELECT question_text,explanation FROM quiz_questions WHERE id=?", (qid,)).fetchone()
            if not qrow:
                continue
            answer_row = conn.execute("SELECT answer_text,is_correct FROM quiz_answers WHERE attempt_id=? AND question_id=?", (attempt_id, qid)).fetchone()
            qtext, explanation = qrow
            user_answer = answer_row[0] if answer_row else "لم تجب"
            correct = bool(answer_row and answer_row[1])
            correct_text = _quiz_correct_answer_text(qid)
            review = f"📌 {qtext}\nإجابتك: {user_answer}\nالإجابة الصحيحة: {correct_text}\n{'✅ صحيح' if correct else '❌ خطأ'}"
            if explanation:
                review += "\nالتفسير: " + explanation
            send_tracked(chat_id, review[:3900])


def _quiz_my_results(chat_id, user_id):
    rows = conn.execute("""
        SELECT id,subject,score,total_questions,created_at
        FROM quiz_attempts WHERE user_id=? AND status='finished'
        ORDER BY id DESC LIMIT 10
    """, (user_id,)).fetchall()
    if not rows:
        send_tracked(chat_id, "📊 لم تُسجل لك محاولات مكتملة بعد.", back_keyboard())
        return
    lines = ["📊 آخر نتائجك\n"]
    for attempt_id, subject, score, total, created in rows:
        pct = (score / total * 100) if total else 0
        lines.append(f"• {subject}\n  {score:g}/{total}  |  {pct:.1f}%  |  {created}")
    send_tracked(chat_id, "\n".join(lines)[:3900], back_keyboard())


def _quiz_review_errors(chat_id, user_id):
    attempt = conn.execute("SELECT id,subject FROM quiz_attempts WHERE user_id=? AND status='finished' ORDER BY id DESC LIMIT 1", (user_id,)).fetchone()
    if not attempt:
        send_tracked(chat_id, "لا توجد محاولة مكتملة لمراجعتها بعد.", back_keyboard())
        return
    attempt_id, subject = attempt
    rows = conn.execute("""
        SELECT q.id,q.question_text,a.answer_text
        FROM quiz_answers a JOIN quiz_questions q ON q.id=a.question_id
        WHERE a.attempt_id=? AND a.is_correct=0 ORDER BY a.id
    """, (attempt_id,)).fetchall()
    if not rows:
        send_tracked(chat_id, f"🎉 لا توجد إجابات خاطئة في آخر اختبار لك في مادة {subject}.", back_keyboard())
        return
    send_tracked(chat_id, f"🧠 مراجعة أخطاء آخر اختبار: {subject}")
    for qid, question, answer in rows:
        correct = _quiz_correct_answer_text(qid)
        explanation = conn.execute("SELECT explanation FROM quiz_questions WHERE id=?", (qid,)).fetchone()[0]
        body = f"❌ {question}\nإجابتك: {answer or 'لم تجب'}\nالإجابة الصحيحة: {correct}"
        if explanation:
            body += "\nالتفسير: " + explanation
        send_tracked(chat_id, body[:3900])


def _quiz_leaderboard(chat_id):
    rows = conn.execute("""
        SELECT p.public_alias, MAX(a.score * 100.0 / NULLIF(a.total_questions,0)) AS best
        FROM quiz_public_ids p JOIN quiz_attempts a ON a.user_id=p.user_id
        WHERE a.status='finished' GROUP BY p.user_id,p.public_alias
        ORDER BY best DESC LIMIT 10
    """).fetchall()
    if not rows:
        send_tracked(chat_id, "🏆 لا توجد نتائج مسجلة حتى الآن.", back_keyboard())
        return
    lines = ["🏆 لوحة المتصدرين المجهولة\n"]
    lines += [f"{i}. {alias or 'طالب'}  |  {score:.1f}%" for i, (alias, score) in enumerate(rows, 1)]
    send_tracked(chat_id, "\n".join(lines), back_keyboard())


def _quiz_ai_build_chunks(file_rows, desired_count):
    """Read PDF (text or scanned), DOCX, PPTX and text files into source-labelled chunks."""
    pages = []
    visual_chunks = []
    skipped = []
    total_chars = 0
    inline_total_bytes = 0
    truncated = False
    for file_row_id, file_id, file_type, file_name in file_rows:
        if total_chars >= 150000:
            truncated = True
            break
        name = file_name or f"محاضرة {file_row_id}"
        if file_type != "document":
            skipped.append(name + " (ليس مستنداً نصياً)")
            continue
        extension = os.path.splitext(name)[1].lower()
        if extension not in (".pdf", ".docx", ".pptx", ".txt", ".md", ".csv", ".rtf"):
            skipped.append(name + " (صيغة غير مدعومة؛ ملفات Word القديمة DOC تحتاج التحويل إلى DOCX)")
            continue
        try:
            info = bot.get_file(file_id)
            raw = bot.download_file(info.file_path)
            if not raw or len(raw) > 15 * 1024 * 1024:
                skipped.append(name + " (فارغ أو أكبر من 15 MB)")
                continue
            if extension == ".pdf":
                extracted_pages = []
                page_count = 1
                if PdfReader is not None:
                    try:
                        reader = PdfReader(io.BytesIO(raw), strict=False)
                        page_count = max(1, len(reader.pages))
                        for page_no, page in enumerate(reader.pages, start=1):
                            try:
                                page_text = (page.extract_text() or "").strip()
                            except Exception:
                                page_text = ""
                            if page_text:
                                extracted_pages.append((page_no, page_text))
                    except Exception as error:
                        skipped.append(f"{name} (تعذر تحليل بنية PDF نصياً: {str(error)[:90]})")
                # If every page has selectable text, use the cheaper local extraction.
                # If even one page is scanned/image-only, send the complete PDF to Gemini
                # so mixed PDFs do not silently lose their image-only pages.
                if extracted_pages and len(extracted_pages) == page_count:
                    for page_no, page_text in extracted_pages:
                        header = f"\n[SOURCE_ID:{file_row_id} | FILE:{name[:120]} | PAGE:{page_no}]\n"
                        piece = (header + page_text).strip()
                        if len(piece) > 14000:
                            piece = piece[:14000]
                        if total_chars + len(piece) > 150000:
                            piece = piece[:max(0, 150000 - total_chars)]
                            truncated = True
                        if piece:
                            pages.append({"text": piece, "source_id": file_row_id, "source_name": name, "page": page_no})
                            total_chars += len(piece)
                        if truncated:
                            break
                else:
                    # Gemini can visually read scanned/image-only and mixed PDF pages directly.
                    if len(raw) > 12 * 1024 * 1024 or inline_total_bytes + len(raw) > 12 * 1024 * 1024:
                        skipped.append(name + " (PDF مصوّر أو مختلط؛ حجم ملفات PDF المرئية تجاوز حد 12 MB للعملية. اضغطه أو قسّمه)")
                        continue
                    inline_total_bytes += len(raw)
                    source = {"id": file_row_id, "name": name, "pages": list(range(1, page_count + 1)), "visual": True}
                    visual_chunks.append({"text": "", "sources": [source], "inline_files": [{"mime_type": "application/pdf", "data": base64.b64encode(raw).decode("ascii")}], "chunk_index": len(visual_chunks)})
                    if PdfReader is None:
                        skipped.append(name + " (لم تتوفر قراءة النص محلياً؛ أُرسل PDF مباشرة إلى Gemini للقراءة البصرية)")
            elif extension in (".docx", ".pptx"):
                extracted = extract_office_text(raw, extension)
                if not extracted:
                    skipped.append(name + " (لم يمكن استخراج نص المستند)")
                    continue
                tagged = f"\n[SOURCE_ID:{file_row_id} | FILE:{name[:120]} | PAGE:1]\n{extracted}"
                for offset in range(0, len(tagged), 14000):
                    piece = tagged[offset:offset + 14000]
                    if total_chars + len(piece) > 150000:
                        piece = piece[:max(0, 150000 - total_chars)]
                        truncated = True
                    if piece:
                        pages.append({"text": piece, "source_id": file_row_id, "source_name": name, "page": 1})
                        total_chars += len(piece)
                    if truncated:
                        break
            elif extension in (".txt", ".md", ".csv"):
                extracted = raw.decode("utf-8-sig", errors="replace").strip()
                if not extracted:
                    skipped.append(name + " (ملف نصي فارغ)")
                    continue
                tagged = f"\n[SOURCE_ID:{file_row_id} | FILE:{name[:120]} | PAGE:1]\n{extracted}"
                for offset in range(0, len(tagged), 14000):
                    piece = tagged[offset:offset + 14000]
                    if total_chars + len(piece) > 150000:
                        piece = piece[:max(0, 150000 - total_chars)]
                        truncated = True
                    if piece:
                        pages.append({"text": piece, "source_id": file_row_id, "source_name": name, "page": 1})
                        total_chars += len(piece)
                    if truncated:
                        break
            elif extension == ".rtf":
                raw_text = raw.decode("utf-8", errors="replace")
                extracted = re.sub(r"\\'[0-9a-fA-F]{2}", " ", raw_text)
                extracted = re.sub(r"\\[a-zA-Z]+-?\d* ?|[{}]", " ", extracted)
                extracted = re.sub(r"\s+", " ", extracted).strip()
                if not extracted:
                    skipped.append(name + " (تعذر استخراج نص RTF)")
                    continue
                tagged = f"\n[SOURCE_ID:{file_row_id} | FILE:{name[:120]} | PAGE:1]\n{extracted}"
                pages.append({"text": tagged[:14000], "source_id": file_row_id, "source_name": name, "page": 1})
                total_chars += min(len(tagged), 14000)
            if truncated:
                break
        except Exception as error:
            skipped.append(f"{name} (تعذر قراءته: {str(error)[:100]})")
    if not pages and not visual_chunks:
        raise ValueError("لم أتمكن من استخراج نص قابل للقراءة. تأكد من أن الملفات سليمة، أو أن PDF المصوّر لا يتجاوز 12 MB.")

    packed = []
    current = []
    current_len = 0
    for page in pages:
        if current and current_len + len(page["text"]) > 18000:
            packed.append(current)
            current, current_len = [], 0
        current.append(page)
        current_len += len(page["text"])
    if current:
        packed.append(current)

    result = []
    for index, group in enumerate(packed):
        text_blob = "\n\n".join(item["text"] for item in group)
        source_map = {}
        for item in group:
            source_key = str(item["source_id"])
            source_map.setdefault(source_key, {"id": item["source_id"], "name": item["source_name"], "pages": []})
            if item["page"] not in source_map[source_key]["pages"]:
                source_map[source_key]["pages"].append(item["page"])
        result.append({"text": text_blob, "sources": list(source_map.values()), "inline_files": [], "chunk_index": index})
    result.extend(visual_chunks)
    if truncated:
        skipped.append("تم بلوغ حد المعالجة الآمن (150 ألف حرف)، لذلك قد لا تدخل بعض الصفحات اللاحقة في التوليد.")
    return result, skipped


def _quiz_ai_json_from_gemini(prompt, inline_files=None):
    if not GEMINI_API_KEY:
        raise AIProviderError("Gemini", "missing_key", "GEMINI_API_KEY is not configured")
    parts = [{"text": prompt}]
    for inline_file in (inline_files or []):
        parts.append({"inline_data": {"mime_type": inline_file["mime_type"], "data": inline_file["data"]}})
    payload = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 8192,
            "responseMimeType": "application/json"
        }
    }
    headers = {"Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY}
    last_error = None
    for model in _gemini_model_candidates():
        try:
            data = _retry_post("Gemini", GEMINI_URL.format(model=model), headers, payload, retries=2, timeout=(10, 90))
            raw = _extract_gemini_answer(data)
            if not raw:
                raise AIProviderError("Gemini", "empty", "No JSON response")
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I)
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                start, end = raw.find("{"), raw.rfind("}")
                if start < 0 or end <= start:
                    raise AIProviderError("Gemini", "invalid_json", "Model response was not valid JSON")
                parsed = json.loads(raw[start:end + 1])
            if not isinstance(parsed, dict) or not isinstance(parsed.get("questions"), list):
                raise AIProviderError("Gemini", "invalid_schema", "JSON must contain a questions array")
            return parsed
        except AIProviderError as error:
            last_error = error
            if str(error.status) in ("429", "402"):
                raise
            if str(error.status) not in ("404", "400", "500", "502", "503", "504", "timeout", "connection", "empty", "invalid_json", "invalid_schema"):
                raise
            print(f"Quiz generator Gemini model {model} failed: {error}")
    raise last_error or AIProviderError("Gemini", "unknown", "No model available")


def _quiz_ai_allocate(total, ratio):
    raw = {key: total * weight for key, weight in ratio.items()}
    result = {key: int(value) for key, value in raw.items()}
    remaining = total - sum(result.values())
    for key, _ in sorted(raw.items(), key=lambda pair: pair[1] - int(pair[1]), reverse=True)[:remaining]:
        result[key] += 1
    return result


def _quiz_ai_weighted_sequence(total, ratio):
    """Create a deterministic sequence whose aggregate counts match the requested ratios."""
    targets = _quiz_ai_allocate(total, ratio)
    used = {key: 0 for key in ratio}
    sequence = []
    for position in range(1, total + 1):
        candidates = [key for key in ratio if used[key] < targets[key]]
        chosen = max(candidates, key=lambda key: (position * ratio[key]) - used[key])
        used[chosen] += 1
        sequence.append(chosen)
    return sequence


def _quiz_ai_validate_questions(data, chunk, subject):
    valid = []
    errors = []
    allowed_sources = {str(source["id"]): source for source in chunk["sources"]}
    for number, item in enumerate(data.get("questions", []), start=1):
        if not isinstance(item, dict):
            errors.append(f"عنصر {number}: ليس كائناً صالحاً")
            continue
        qtype = str(item.get("type", "")).lower().strip()
        question = str(item.get("question", "")).strip()
        explanation = str(item.get("explanation", "")).strip()
        evidence = str(item.get("evidence", "")).strip()
        difficulty = str(item.get("difficulty", "medium")).lower().strip()
        if difficulty not in ("easy", "medium", "hard"):
            difficulty = "medium"
        if not question or len(question) < 8 or not evidence:
            errors.append(f"عنصر {number}: نص السؤال أو الدليل ناقص")
            continue
        source_id = str(item.get("source_id", ""))
        if source_id not in allowed_sources:
            errors.append(f"عنصر {number}: معرّف المصدر غير مطابق للمحاضرات المحددة")
            continue
        source_meta = allowed_sources[source_id]
        if source_meta.get("visual"):
            if len(evidence) < 8:
                errors.append(f"عنصر {number}: الدليل المستخرج من PDF المصوّر قصير أو غير واضح")
                continue
        elif _quiz_normalize_answer(evidence) not in _quiz_normalize_answer(chunk["text"]):
            errors.append(f"عنصر {number}: الدليل المرفق غير موجود حرفياً في النص المستخرج")
            continue
        try:
            source_page = int(item.get("source_page") or allowed_sources[source_id]["pages"][0])
        except Exception:
            source_page = allowed_sources[source_id]["pages"][0]
        if source_page not in allowed_sources[source_id]["pages"]:
            source_page = allowed_sources[source_id]["pages"][0]
        payload = {"type": qtype, "question": question, "explanation": explanation,
                   "difficulty": difficulty, "source_page": source_page,
                   "source_evidence": evidence[:1200], "source_label": allowed_sources[source_id]["name"],
                   "generation_source": "gemini"}
        if qtype == "mcq":
            options = item.get("options")
            answer = str(item.get("answer", "")).strip().upper()
            if not isinstance(options, list) or len(options) != 4:
                errors.append(f"عنصر {number}: سؤال MCQ لا يحتوي أربعة خيارات")
                continue
            clean_options = []
            for option in options:
                if isinstance(option, dict):
                    label = str(option.get("label", "")).strip().upper()
                    text = str(option.get("text", "")).strip()
                else:
                    label, text = "", str(option).strip()
                clean_options.append((label, text))
            labels = [x[0] for x in clean_options]
            if answer not in ("A", "B", "C", "D") or set(labels) != {"A", "B", "C", "D"} or any(not x[1] for x in clean_options):
                errors.append(f"عنصر {number}: خيارات أو إجابة MCQ غير صالحة")
                continue
            payload["options"] = [{"text": text, "correct": label == answer} for label, text in clean_options]
            payload["answers"] = []
        elif qtype == "tf":
            answer = str(item.get("answer", "")).strip().lower()
            if answer in ("true", "صح", "صحيح"):
                is_true = True
            elif answer in ("false", "خطأ", "خطا", "خاطئ"):
                is_true = False
            else:
                errors.append(f"عنصر {number}: إجابة صح/خطأ غير صالحة")
                continue
            payload["options"] = [{"text": "صح", "correct": is_true}, {"text": "خطأ", "correct": not is_true}]
            payload["answers"] = []
        elif qtype == "fill":
            answers = item.get("answers")
            if isinstance(answers, str):
                answers = [answers]
            if not isinstance(answers, list):
                errors.append(f"عنصر {number}: إجابات ملء الفراغ غير صالحة")
                continue
            answers = [str(value).strip() for value in answers if str(value).strip()]
            if not answers:
                errors.append(f"عنصر {number}: لا توجد إجابة مقبولة")
                continue
            payload["options"] = []
            payload["answers"] = answers[:8]
        else:
            errors.append(f"عنصر {number}: نوع سؤال غير مدعوم")
            continue
        payload["source_file_row_id"] = int(source_id)
        valid.append(payload)
    return valid, errors


def _quiz_ai_run_job(chat_id, job_id):
    row = conn.execute("SELECT subject,admin_id,requested_count,chunks_json,next_chunk,generated_count,status FROM quiz_ai_jobs WHERE job_id=?", (job_id,)).fetchone()
    if not row:
        send_tracked(chat_id, "لم أجد عملية التوليد المطلوبة.", back_keyboard())
        return
    subject, admin_id, requested_count, chunks_json, next_chunk, generated_count, status = row
    if int(admin_id) != chat_id and not is_admin(chat_id):
        return
    chunks = json.loads(chunks_json)
    if next_chunk >= len(chunks):
        conn.execute("UPDATE quiz_ai_jobs SET status='review' WHERE job_id=?", (job_id,))
        conn.commit()
        _quiz_ai_show_job_summary(chat_id, job_id)
        return
    conn.execute("UPDATE quiz_ai_jobs SET status='running',last_error='' WHERE job_id=?", (job_id,))
    conn.commit()
    for chunk_index in range(next_chunk, len(chunks)):
        chunk = chunks[chunk_index]
        target = int(chunk.get("target_count", 1))
        type_mix = chunk.get("type_mix") or _quiz_ai_allocate(target, {"mcq": .50, "tf": .25, "fill": .25})
        difficulty_mix = chunk.get("difficulty_mix") or _quiz_ai_allocate(target, {"easy": .30, "medium": .50, "hard": .20})
        source_lines = "\n".join(f"ID={x['id']} | FILE={x['name']} | PAGES={','.join(map(str,x['pages']))}" for x in chunk["sources"])
        prompt = (
            "أنت واضع أسئلة جامعية. أنشئ أسئلة اعتماداً حصراً على النص المرفق، ولا تستخدم معلومات خارجية. "
            "أعد JSON صالحاً فقط بالشكل {\"questions\":[...]}. لا تخترع حقائق أو إجابات. "
            "كل سؤال يجب أن يكون مدعوماً باقتباس حرفي قصير من النص في evidence، مع source_id وsource_page مطابقين للعلامات الموجودة. لا تعِد صياغة الدليل. "
            "الحقول لكل سؤال: type (mcq/tf/fill), question, options (لـ mcq أربعة عناصر كل منها {label:A-D,text}), answer (حرف A-D أو true/false), answers (لـ fill قائمة إجابات), explanation, difficulty (easy/medium/hard), source_id, source_page, evidence. "
            "أسئلة MCQ يجب أن تحتوي إجابة واحدة صحيحة فقط وخيارات غير متكررة. أسئلة الصح والخطأ يجب أن تكون واضحة وغير ملتبسة. "
            "سؤال ملء الفراغ يجب أن يحذف مصطلحاً أو قيمة أساسية من النص، وتكون الإجابة قصيرة ومحددة. "
            "تجنب تكرار الأسئلة أو اختبار الفكرة نفسها بصيغ متقاربة. لا تضع إجابات تعتمد على تخمين.\n\n"
            f"المادة: {subject}\nالمطلوب في هذه الدفعة: {target} سؤالاً بالضبط.\n"
            f"توزيع الأنواع: MCQ={type_mix['mcq']}, TF={type_mix['tf']}, FILL={type_mix['fill']}.\n"
            f"توزيع الصعوبة: easy={difficulty_mix['easy']}, medium={difficulty_mix['medium']}, hard={difficulty_mix['hard']}.\n"
            f"المصادر المسموح بها:\n{source_lines}\n\n"
            "إذا أُرفق ملف PDF مصوّر، اقرأ صفحاته بصرياً واستخرج منها الأسئلة، واكتب اقتباساً داعماً في evidence ورقم الصفحة الصحيح. "
            f"نص المحاضرات (إن توفر):\n{chunk['text']}"
        )
        try:
            result = _quiz_ai_json_from_gemini(prompt, chunk.get("inline_files"))
            valid, errors = _quiz_ai_validate_questions(result, chunk, subject)
            # Avoid exact/near duplicate questions against the current bank and this batch.
            existing = [r[0] for r in conn.execute("SELECT question_text FROM quiz_questions WHERE subject=?", (subject,)).fetchall()]
            for staged_row in conn.execute("SELECT payload_json FROM quiz_import_staging WHERE batch_id=?", (job_id,)).fetchall():
                try:
                    existing.append(json.loads(staged_row[0]).get("question", ""))
                except Exception:
                    pass
            seen = [re.sub(r"\W+", "", q.casefold()) for q in existing if q]
            accepted = []
            for payload in valid:
                norm = re.sub(r"\W+", "", payload["question"].casefold())
                if not norm or any(difflib.SequenceMatcher(None, norm, old).ratio() >= .90 for old in seen if old):
                    errors.append("تم استبعاد سؤال مكرر أو شديد التشابه.")
                    continue
                seen.append(norm)
                accepted.append(payload)
            for payload in accepted:
                file_row_id = payload.pop("source_file_row_id")
                if file_row_id < 0:
                    file_row_id = None
                conn.execute("INSERT INTO quiz_import_staging(batch_id,subject,payload_json,created_by,status,created_at,file_row_id) VALUES(?,?,?,?, 'pending', ?, ?)",
                             (job_id, subject, json.dumps(payload, ensure_ascii=False), admin_id, _quiz_now(), file_row_id))
            generated_count += len(accepted)
            conn.execute("UPDATE quiz_ai_jobs SET next_chunk=?,generated_count=?,status='running',last_error=? WHERE job_id=?",
                         (chunk_index + 1, generated_count, " | ".join(errors[:5])[:1000], job_id))
            conn.commit()
            send_tracked(chat_id, f"✅ اكتملت دفعة {chunk_index + 1}/{len(chunks)}.\nأُنشئ حتى الآن {generated_count} سؤالاً صالحاً للمراجعة.")
        except AIProviderError as error:
            status = "paused" if str(error.status) in ("429", "402") else "failed"
            conn.execute("UPDATE quiz_ai_jobs SET status=?,last_error=? WHERE job_id=?", (status, str(error)[:1000], job_id))
            conn.commit()
            keyboard = InlineKeyboardMarkup()
            keyboard.add(InlineKeyboardButton("▶️ استكمال التوليد", callback_data=f"qai_resume:{job_id}"))
            keyboard.add(InlineKeyboardButton("📋 مراجعة الأسئلة التي أُنشئت", callback_data=f"qai_review:{job_id}"))
            send_tracked(chat_id, f"⚠️ توقف التوليد عند الدفعة {chunk_index + 1}/{len(chunks)}.\nالسبب: {str(error)[:500]}\nالأسئلة السابقة محفوظة، ويمكن استكمال العملية لاحقاً.", keyboard)
            return
        except Exception as error:
            conn.execute("UPDATE quiz_ai_jobs SET status='failed',last_error=? WHERE job_id=?", (str(error)[:1000], job_id))
            conn.commit()
            keyboard = InlineKeyboardMarkup()
            keyboard.add(InlineKeyboardButton("▶️ إعادة المحاولة من الدفعة المتبقية", callback_data=f"qai_resume:{job_id}"))
            keyboard.add(InlineKeyboardButton("📋 مراجعة الأسئلة التي أُنشئت", callback_data=f"qai_review:{job_id}"))
            send_tracked(chat_id, f"حدث خطأ أثناء معالجة الدفعة {chunk_index + 1}. لم تُحذف النتائج السابقة.\n{str(error)[:350]}", keyboard)
            return
    conn.execute("UPDATE quiz_ai_jobs SET status='review' WHERE job_id=?", (job_id,))
    conn.commit()
    _quiz_ai_show_job_summary(chat_id, job_id)


def _quiz_ai_show_job_summary(chat_id, job_id):
    row = conn.execute("SELECT subject,requested_count,generated_count,status FROM quiz_ai_jobs WHERE job_id=?", (job_id,)).fetchone()
    if not row:
        return
    subject, requested, generated, status = row
    pending = conn.execute("SELECT COUNT(*) FROM quiz_import_staging WHERE batch_id=? AND status='pending'", (job_id,)).fetchone()[0]
    keyboard = InlineKeyboardMarkup()
    if pending:
        keyboard.add(InlineKeyboardButton(f"🔎 مراجعة الأسئلة ({pending})", callback_data=f"qai_review:{job_id}"))
    keyboard.add(InlineKeyboardButton("↩️ إدارة بنك الأسئلة", callback_data="quiz_admin"))
    send_tracked(chat_id, f"🧠 اكتملت عملية توليد الأسئلة.\nالمادة: {subject}\nالمطلوب: {requested}\nالأسئلة التي اجتازت الفحص الأولي: {generated}\nبانتظار مراجعتك: {pending}\nالحالة: {status}\n\nلم تتم إضافة أي سؤال إلى البنك حتى تعتمدَه.", keyboard)


def _quiz_ai_review_next(chat_id, job_id):
    row = conn.execute("SELECT id FROM quiz_import_staging WHERE batch_id=? AND status='pending' ORDER BY id LIMIT 1", (job_id,)).fetchone()
    if row:
        _quiz_show_import_review(chat_id, row[0], job_id)
    else:
        _quiz_ai_show_job_summary(chat_id, job_id)


def _quiz_ai_handle_source_upload(message):
    """Save a directly uploaded AI source file into the selected subject's lecture library."""
    chat_id = message.chat.id
    setup = quiz_ai_setup_state.get(chat_id)
    if not setup or not setup.get("awaiting_upload") or not is_admin(message.from_user.id):
        return False
    if not message.document:
        bot.reply_to(message, "أرسل الملف كمستند (Document)، وليس كصورة مضغوطة. الصيغ المدعومة: PDF وDOCX وTXT وMD وCSV وRTF.")
        return True
    file_name = message.document.file_name or "source.pdf"
    extension = os.path.splitext(file_name)[1].lower()
    allowed = {".pdf", ".docx", ".pptx", ".txt", ".md", ".csv", ".rtf"}
    if extension not in allowed:
        bot.reply_to(message, "صيغة الملف غير مدعومة. أرسل PDF أو Word بصيغة DOCX أو TXT / MD / CSV / RTF. ملفات DOC القديمة يجب حفظها بصيغة DOCX.")
        return True
    try:
        info = bot.get_file(message.document.file_id)
        raw = bot.download_file(info.file_path)
        if not raw or len(raw) > 15 * 1024 * 1024:
            bot.reply_to(message, "الملف فارغ أو يتجاوز حد 15 MB. أرسل نسخة أصغر.")
            return True
        subject = setup["subject"]
        cur = conn.execute("INSERT INTO files(subject,file_id,file_type,file_name) VALUES(?,?,?,?)",
                           (subject, message.document.file_id, "document", file_name))
        conn.commit()
        row_id = cur.lastrowid
        setup.update({"awaiting_upload": False, "available_ids": [row_id], "selected_ids": [row_id]})
        _quiz_ai_choose_count(chat_id)
        return True
    except Exception as error:
        print("AI source upload error:", error)
        bot.reply_to(message, "تعذر حفظ الملف. حاول مرة أخرى أو أرسل /quizcancel للإلغاء.")
        return True


def _quiz_ai_create_job_from_chunks(chat_id, subject, chunks, desired_count, skipped=None):
    if not chunks:
        send_tracked(chat_id, "لم أتمكن من تجهيز محتوى صالح للتوليد.", back_keyboard())
        return
    while len(chunks) > desired_count:
        merged = []
        for i in range(0, len(chunks), 2):
            if i + 1 >= len(chunks):
                merged.append(chunks[i])
                continue
            left, right = chunks[i], chunks[i + 1]
            sources = left.get("sources", []) + right.get("sources", [])
            source_map = {}
            for source in sources:
                key = str(source["id"])
                if key not in source_map:
                    source_map[key] = dict(source)
                else:
                    source_map[key]["pages"] = sorted(set(source_map[key].get("pages", []) + source.get("pages", [])))
            merged.append({
                "text": (left.get("text", "") + "\n\n" + right.get("text", "")).strip(),
                "sources": list(source_map.values()),
                "inline_files": left.get("inline_files", []) + right.get("inline_files", []),
                "chunk_index": len(merged)
            })
        chunks = merged
    base = desired_count // len(chunks)
    remainder = desired_count % len(chunks)
    for index, chunk in enumerate(chunks):
        chunk["target_count"] = base + (1 if index < remainder else 0)
    chunks = [chunk for chunk in chunks if chunk["target_count"] > 0]
    type_sequence = _quiz_ai_weighted_sequence(desired_count, {"mcq": .50, "tf": .25, "fill": .25})
    difficulty_sequence = _quiz_ai_weighted_sequence(desired_count, {"easy": .30, "medium": .50, "hard": .20})
    offset = 0
    for chunk in chunks:
        amount = chunk["target_count"]
        chunk["type_mix"] = {key: type_sequence[offset:offset + amount].count(key) for key in ("mcq", "tf", "fill")}
        chunk["difficulty_mix"] = {key: difficulty_sequence[offset:offset + amount].count(key) for key in ("easy", "medium", "hard")}
        offset += amount
    job_id = f"{chat_id}-{int(time.time())}"
    conn.execute("INSERT INTO quiz_ai_jobs(job_id,subject,admin_id,requested_count,chunks_json,next_chunk,generated_count,status,last_error,created_at) VALUES(?,?,?,?,?,0,0,'pending','',?)",
                 (job_id, subject, chat_id, desired_count, json.dumps(chunks, ensure_ascii=False), _quiz_now()))
    conn.commit()
    if skipped:
        send_tracked(chat_id, "⚠️ بعض الملفات لم تدخل في التوليد:\n" + "\n".join("• " + x for x in skipped[:8]))
    _quiz_ai_run_job(chat_id, job_id)


def _quiz_ai_start_generation_from_text(chat_id, subject, raw_text, desired_count):
    if not GEMINI_API_KEY:
        send_tracked(chat_id, "لا يوجد مفتاح Gemini مضبوط في إعدادات الاستضافة. أضف GEMINI_API_KEY ثم أعد تشغيل البوت.", back_keyboard())
        return
    source_id = -max(1, abs(int(chat_id)))
    source_name = "نص ملصوق من المسؤول"
    segments = [raw_text[i:i + 14000] for i in range(0, len(raw_text), 14000)]
    chunks = []
    for page_no, segment in enumerate(segments, start=1):
        tagged = f"[SOURCE_ID:{source_id} | FILE:{source_name} | PAGE:{page_no}]\n{segment}"
        chunks.append({"text": tagged, "sources": [{"id": source_id, "name": source_name, "pages": [page_no]}], "inline_files": [], "chunk_index": page_no - 1})
    send_tracked(chat_id, f"⏳ تم استلام النص. جارٍ تجهيز {len(segments)} جزءاً لإنشاء {desired_count} سؤالاً.")
    _quiz_ai_create_job_from_chunks(chat_id, subject, chunks, desired_count)


def _quiz_ai_start_generation(chat_id, subject, selected_file_ids, desired_count):
    if not GEMINI_API_KEY:
        send_tracked(chat_id, "لا يوجد مفتاح Gemini مضبوط في إعدادات الاستضافة. أضف GEMINI_API_KEY إلى متغيرات البيئة ثم أعد تشغيل البوت.", back_keyboard())
        return
    if not selected_file_ids:
        send_tracked(chat_id, "لم يتم تحديد أي محاضرة. اختر محاضرة واحدة على الأقل.", back_keyboard())
        return
    placeholders = ",".join("?" for _ in selected_file_ids)
    rows = conn.execute(f"SELECT id,file_id,file_type,file_name FROM files WHERE subject=? AND id IN ({placeholders}) ORDER BY id", [subject] + list(selected_file_ids)).fetchall()
    if not rows:
        send_tracked(chat_id, "لم أجد ملفات المحاضرات المحددة في قاعدة البيانات.", back_keyboard())
        return
    send_tracked(chat_id, f"⏳ بدأت قراءة {len(rows)} ملفاً لمادة {subject}. قد تستغرق العملية بعض الوقت حسب عدد الملفات.")
    try:
        chunks, skipped = _quiz_ai_build_chunks(rows, desired_count)
    except Exception as error:
        send_tracked(chat_id, f"تعذرت قراءة الملفات المحددة: {str(error)[:500]}", back_keyboard())
        return
    _quiz_ai_create_job_from_chunks(chat_id, subject, chunks, desired_count, skipped)


def _quiz_ai_show_file_selection(chat_id):
    setup = quiz_ai_setup_state.get(chat_id)
    if not setup:
        return
    rows = conn.execute("SELECT id,file_name FROM files WHERE subject=? AND id IN (%s) ORDER BY id" % ",".join("?" for _ in setup["available_ids"]), [setup["subject"]] + setup["available_ids"]).fetchall()
    keyboard = InlineKeyboardMarkup()
    selected = set(setup.get("selected_ids", []))
    for row_id, file_name in rows:
        mark = "☑️" if row_id in selected else "⬜"
        label = (file_name or f"محاضرة {row_id}")[:42]
        keyboard.add(InlineKeyboardButton(f"{mark} {label}", callback_data=f"qaitoggle:{row_id}"))
    keyboard.add(InlineKeyboardButton(f"✅ متابعة ({len(selected)} محددة)", callback_data="qaiselect_done"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="qadmin_ai"))
    send_tracked(chat_id, f"📑 اختر محاضرة واحدة أو أكثر من مادة:\n{setup['subject']}\n\nاضغط على المحاضرة لتحديدها أو إلغاء تحديدها.", keyboard)


def _quiz_ai_choose_count(chat_id):
    keyboard = InlineKeyboardMarkup(row_width=3)
    for count in (10, 20, 30, 40, 50):
        keyboard.add(InlineKeyboardButton(str(count), callback_data=f"qaicount:{count}"))
    keyboard.add(InlineKeyboardButton("✍️ عدد مخصص", callback_data="qaicount:custom"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="qadmin_ai"))
    setup = quiz_ai_setup_state.get(chat_id, {})
    source_count = len(setup.get("selected_ids") or setup.get("available_ids", []))
    source_label = f"عدد الملفات المختارة: {source_count}" if source_count else "مصدر المحتوى: نص ملصوق في المحادثة"
    send_tracked(chat_id, f"المادة: {setup.get('subject','')}\n{source_label}\n\nاختر عدد الأسئلة. الأنواع: 50% اختيار من متعدد، 25% صح وخطأ، 25% ملء فراغ. الصعوبة متدرجة.", keyboard)


def _quiz_ai_show_jobs(chat_id):
    rows = conn.execute("SELECT job_id,subject,requested_count,generated_count,status,created_at FROM quiz_ai_jobs ORDER BY created_at DESC LIMIT 10").fetchall()
    if not rows:
        send_tracked(chat_id, "لا توجد عمليات توليد سابقة.", back_keyboard())
        return
    keyboard = InlineKeyboardMarkup()
    lines = ["⏯️ عمليات التوليد السابقة"]
    for job_id, subject, requested, generated, status, created_at in rows:
        lines.append(f"• {subject}: {generated}/{requested} | {status} | {created_at}")
        if status in ("paused", "failed", "running", "pending"):
            keyboard.row(InlineKeyboardButton(f"▶️ استكمال {subject[:18]}", callback_data=f"qai_resume:{job_id}"), InlineKeyboardButton("🔎 مراجعة", callback_data=f"qai_review:{job_id}"))
        elif conn.execute("SELECT 1 FROM quiz_import_staging WHERE batch_id=? AND status='pending' LIMIT 1", (job_id,)).fetchone():
            keyboard.add(InlineKeyboardButton(f"🔎 مراجعة {subject[:25]}", callback_data=f"qai_review:{job_id}"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="quiz_admin"))
    send_tracked(chat_id, "\n".join(lines), keyboard)


def _quiz_ai_menu(chat_id):
    keyboard = InlineKeyboardMarkup()
    keyboard.add(InlineKeyboardButton("📚 جميع محاضرات المادة", callback_data="qai_subject_all"))
    keyboard.add(InlineKeyboardButton("📑 اختيار محاضرة أو أكثر", callback_data="qai_subject_pick"))
    keyboard.add(InlineKeyboardButton("📤 رفع PDF / Word / TXT", callback_data="qai_upload_file"))
    keyboard.add(InlineKeyboardButton("📝 لصق نص في المحادثة", callback_data="qai_paste_text"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="quiz_admin"))
    send_tracked(chat_id, "🧠 التوليد الذكي للأسئلة\n\nاختر جميع المحاضرات أو محاضرات محددة من المكتبة، أو ارفع ملفاً جديداً، أو الصق النص مباشرة في المحادثة.", keyboard)


def _quiz_admin_menu(chat_id):
    keyboard = InlineKeyboardMarkup()
    keyboard.add(InlineKeyboardButton("➕ إضافة أسئلة يدوياً", callback_data="qadmin_add"))
    keyboard.add(InlineKeyboardButton("📄 استيراد أسئلة من PDF", callback_data="qadmin_pdf"))
    keyboard.add(InlineKeyboardButton("🧠 توليد أسئلة بالذكاء الاصطناعي", callback_data="qadmin_ai"))
    keyboard.add(InlineKeyboardButton("⏯️ عمليات التوليد السابقة", callback_data="qadmin_ai_jobs"))
    keyboard.add(InlineKeyboardButton("📚 بنك الأسئلة والإحصائيات", callback_data="qadmin_bank"))
    keyboard.add(InlineKeyboardButton("🗂️ مراجعة / تعطيل الأسئلة", callback_data="qadmin_questions"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="back"))
    add_home_button(keyboard)
    send_tracked(chat_id, "🛠️ إدارة Hard Study Quiz\n\nأضف الأسئلة يدوياً أو استوردها من PDF. لن تُضاف أسئلة PDF إلى البنك قبل مراجعتها واعتمادها.", keyboard)


def _quiz_admin_subject_keyboard(action):
    return subjects_keyboard(action)


def _quiz_show_bank(chat_id):
    rows = conn.execute("""
        SELECT subject,COUNT(*),SUM(CASE WHEN question_type='mcq' THEN 1 ELSE 0 END),
        SUM(CASE WHEN question_type='tf' THEN 1 ELSE 0 END),SUM(CASE WHEN question_type='fill' THEN 1 ELSE 0 END)
        FROM quiz_questions WHERE is_active=1 GROUP BY subject ORDER BY subject
    """).fetchall()
    if not rows:
        send_tracked(chat_id, "بنك الأسئلة فارغ حالياً. ابدأ بإضافة أسئلة أو استيراد PDF.", back_keyboard())
        return
    lines = ["📚 بنك الأسئلة\n"]
    for subject, total, mcq, tf, fill in rows:
        lines.append(f"• {subject}\n  المجموع: {total} | اختيار: {mcq or 0} | صح/خطأ: {tf or 0} | أكمل: {fill or 0}")
    total_all = conn.execute("SELECT COUNT(*) FROM quiz_questions WHERE is_active=1").fetchone()[0]
    send_tracked(chat_id, "\n".join(lines) + f"\n\nالإجمالي: {total_all} سؤال", back_keyboard())


def _quiz_admin_recent_questions(chat_id):
    rows = conn.execute("SELECT id,subject,question_text,question_type FROM quiz_questions WHERE is_active=1 ORDER BY id DESC LIMIT 15").fetchall()
    if not rows:
        send_tracked(chat_id, "لا توجد أسئلة نشطة في البنك.", back_keyboard())
        return
    keyboard = InlineKeyboardMarkup()
    for qid, subject, question, qtype in rows:
        label = f"{qid} | {question[:30]}"
        keyboard.row(InlineKeyboardButton(f"✏️ تعديل {label}"[:60], callback_data=f"qadmin_edit:{qid}"), InlineKeyboardButton(f"⏸️ تعطيل #{qid}", callback_data=f"qadmin_disable:{qid}"))
    keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="quiz_admin"))
    send_tracked(chat_id, "🗂️ أحدث الأسئلة النشطة\nاضغط على السؤال لتعطيله من الاختبارات الجديدة. تبقى المحاولات السابقة محفوظة.", keyboard)


def _quiz_admin_start_manual(chat_id, subject, qtype, file_row_id=None):
    quiz_admin_state[chat_id] = {"subject": subject, "type": qtype, "file_row_id": file_row_id}
    template = (
        "أرسل السؤال وفق القالب التالي، ويمكنك إرسال أكثر من سؤال بفصلها بسطر يحتوي --- .\n\n"
        "Question: نص السؤال\nA) الخيار الأول\nB) الخيار الثاني\nC) الخيار الثالث\nD) الخيار الرابع\nAnswer: B\nExplanation: شرح الإجابة\n\n"
        "للصح والخطأ استخدم Answer: صح أو Answer: خطأ.\n"
        "لأكمل الفراغ استخدم Answer: إجابة أولى | إجابة بديلة.\n\n"
        "يمكن ترك Explanation فارغاً. اكتب (إنهاء) للخروج من وضع الإضافة."
    )
    send_tracked(chat_id, f"➕ إضافة أسئلة إلى: {subject}\nالنوع: {QUIZ_TYPES[qtype]}\n\n{template}", back_keyboard())


def _quiz_handle_admin_text(message):
    chat_id = message.chat.id
    state = quiz_admin_state.get(chat_id)
    if not state or not is_admin(message.from_user.id):
        return False
    raw = (message.text or "").strip()
    if raw.lower() in ("إنهاء", "انهاء", "done", "/quizcancel"):
        quiz_admin_state.pop(chat_id, None)
        send_tracked(chat_id, "تم إنهاء وضع إضافة الأسئلة.", back_keyboard())
        return True
    parsed, errors = _quiz_parse_blocks(raw, forced_type=state["type"])
    if state.get("edit_id"):
        if len(parsed) == 1 and not errors:
            try:
                _quiz_update_question(state["edit_id"], parsed[0])
                quiz_admin_state.pop(chat_id, None)
                bot.reply_to(message, f"✅ تم تحديث السؤال #{state['edit_id']} بنجاح.")
            except sqlite3.Error as error:
                bot.reply_to(message, f"تعذر تحديث السؤال: {str(error)[:250]}")
        else:
            detail = "\n".join(errors[:6]) or "أرسل سؤالاً واحداً فقط عند التعديل."
            bot.reply_to(message, "لم يتم تعديل السؤال.\n" + detail[:3000])
        return True
    saved = 0
    for item in parsed:
        try:
            _quiz_save_question(state["subject"], item, message.from_user.id, state.get("file_row_id"))
            saved += 1
        except sqlite3.Error as error:
            errors.append("تعذر حفظ سؤال: " + str(error)[:160])
    response = f"✅ تمت إضافة {saved} سؤال إلى بنك الأسئلة."
    if errors:
        response += "\n\n⚠️ ملاحظات المراجعة:\n" + "\n".join(errors[:8])
    response += "\n\nيمكنك إرسال مجموعة أخرى، أو اكتب (إنهاء)."
    bot.reply_to(message, response[:3900])
    return True


def _quiz_start_pdf_import(chat_id, subject, file_row_id=None):
    quiz_pdf_import_mode[chat_id] = {"subject": subject, "file_row_id": file_row_id}
    link_label = "أسئلة عامة للمادة" if file_row_id is None else "أسئلة المحاضرة المحددة"
    send_tracked(chat_id, f"📄 استيراد أسئلة PDF\nالمادة: {subject}\nالنطاق: {link_label}\n\nأرسل ملف PDF نصيّاً يحتوي الأسئلة بالقالب المعلن. يجب أن يتضمن كل سؤال إجابته الصحيحة. ستظهر الأسئلة للمراجعة قبل إضافتها.\n\nللإلغاء أرسل /quizcancel.", back_keyboard())


def _quiz_handle_pdf_upload(message):
    chat_id = message.chat.id
    scope = quiz_pdf_import_mode.get(chat_id)
    if not scope or not is_admin(message.from_user.id) or not message.document:
        return False
    name = (message.document.file_name or "").lower()
    if not name.endswith(".pdf"):
        bot.reply_to(message, "أرسل ملف PDF فقط، أو أرسل /quizcancel للإلغاء.")
        return True
    try:
        info = bot.get_file(message.document.file_id)
        raw = bot.download_file(info.file_path)
        text = extract_pdf_text(raw, max_chars=120000)
        if not text:
            bot.reply_to(message, "لم أستطع استخراج نص من الملف. قد يكون PDF مصوراً أو ممسوحاً ضوئياً. هذا الإصدار يستورد PDF النصي فقط، دون OCR أو ذكاء اصطناعي.")
            return True
        parsed, errors = _quiz_parse_blocks(text)
        subject = scope["subject"]
        file_row_id = scope.get("file_row_id")
        if not parsed:
            details = "\n".join(errors[:6]) or "لم يتم التعرف على أسئلة بالقالب المعتمد."
            bot.reply_to(message, "لم أعثر على أسئلة قابلة للاستيراد.\n\n" + details[:3000])
            return True
        batch_id = f"{message.from_user.id}-{int(time.time())}"
        for item in parsed:
            conn.execute("INSERT INTO quiz_import_staging(batch_id,subject,payload_json,created_by,created_at,status,file_row_id) VALUES(?,?,?,?,?,'pending',?)", (batch_id, subject, json.dumps(item, ensure_ascii=False), message.from_user.id, _quiz_now(), file_row_id))
        conn.commit()
        quiz_pdf_import_mode.pop(chat_id, None)
        pending = conn.execute("SELECT id FROM quiz_import_staging WHERE batch_id=? AND status='pending' ORDER BY id LIMIT 1", (batch_id,)).fetchone()
        msg = f"تم استخراج {len(parsed)} سؤال للمراجعة. لن يُضاف أي سؤال قبل اعتمادك."
        if errors:
            msg += f"\nملاحظات على {len(errors)} جزءاً لم يتم استيراده."
        bot.reply_to(message, msg)
        if pending:
            _quiz_show_import_review(chat_id, pending[0], batch_id)
    except Exception as error:
        print("Quiz PDF import error:", error)
        bot.reply_to(message, "حدث خطأ أثناء قراءة PDF. تأكد أن الملف سليم وحاول مجدداً.")
    return True


def _quiz_show_import_review(chat_id, staging_id, batch_id=None):
    row = conn.execute("SELECT subject,payload_json,batch_id,file_row_id FROM quiz_import_staging WHERE id=? AND status='pending'", (staging_id,)).fetchone()
    if not row:
        return
    subject, payload_json, batch_id, file_row_id = row
    payload = json.loads(payload_json)
    keyboard = InlineKeyboardMarkup(row_width=2)
    keyboard.row(InlineKeyboardButton("✅ اعتماد السؤال", callback_data=f"qimp_yes:{staging_id}"), InlineKeyboardButton("❌ تخطي", callback_data=f"qimp_no:{staging_id}"))
    keyboard.add(InlineKeyboardButton("إنهاء المراجعة", callback_data=f"qimp_done:{batch_id}"))
    options = ""
    if payload["options"]:
        options = "\n".join(f"{i+1}) {o['text']} {'✓' if o['correct'] else ''}" for i,o in enumerate(payload['options']))
    elif payload["answers"]:
        options = "الإجابات المقبولة: " + " / ".join(payload["answers"])
    source_note = ""
    if file_row_id:
        source_row = conn.execute("SELECT file_name FROM files WHERE id=?", (file_row_id,)).fetchone()
        source_name = source_row[0] if source_row else f"ملف #{file_row_id}"
        source_note = f"\nالمصدر: {source_name} | الصفحة: {payload.get('source_page') or 'غير محددة'}"
    elif payload.get("source_label"):
        source_note = f"\nالمصدر: {payload['source_label']} | الصفحة: {payload.get('source_page') or 'غير محددة'}"
    evidence_note = f"\nالدليل من المحاضرة: {payload.get('source_evidence')}" if payload.get('source_evidence') else ""
    difficulty_note = f"\nالصعوبة: {payload.get('difficulty', 'غير محددة')}" if payload.get('generation_source') == 'gemini' else ""
    body = f"🔎 مراجعة سؤال مستورد\nالمادة: {subject}\nالنوع: {QUIZ_TYPES[payload['type']]}{difficulty_note}{source_note}\n\n{payload['question']}\n\n{options}\n\nالتفسير: {payload.get('explanation') or 'غير مضاف'}{evidence_note}"
    send_tracked(chat_id, body[:3900], keyboard)


def handle_quiz_callback(call):
    data = call.data
    chat_id, user_id = call.message.chat.id, call.from_user.id
    if data == "quiz_home":
        bot.answer_callback_query(call.id)
        clean_messages(chat_id)
        show_quiz_home(chat_id)
        return True
    if data.startswith("quizsubject:"):
        bot.answer_callback_query(call.id)
        clean_messages(chat_id)
        show_quiz_subject(chat_id, int(data.split(":",1)[1]))
        return True
    if data.startswith("quiz_subject:"):
        bot.answer_callback_query(call.id)
        show_quiz_subject(chat_id, int(data.split(":",1)[1]))
        return True
    if data.startswith("quiz_all:"):
        bot.answer_callback_query(call.id)
        index = int(data.split(":",1)[1])
        if 0 <= index < len(SUBJECTS):
            setup_quiz(chat_id, SUBJECTS[index])
        return True
    if data.startswith("quiz_file:"):
        bot.answer_callback_query(call.id)
        row_id = int(data.split(":",1)[1])
        row = conn.execute("SELECT subject FROM files WHERE id=?", (row_id,)).fetchone()
        if row:
            setup_quiz(chat_id, row[0], row_id)
        else:
            send_tracked(chat_id, "لم تعد هذه المحاضرة موجودة.", back_keyboard())
        return True
    if data.startswith("quiz_count:"):
        bot.answer_callback_query(call.id)
        value = data.split(":",1)[1]
        setup = quiz_setup_state.get(chat_id)
        if not setup:
            return True
        count = setup["available"] if value == "all" else int(value)
        keyboard = InlineKeyboardMarkup()
        keyboard.add(InlineKeyboardButton("💡 إظهار الحل بعد كل سؤال", callback_data=f"quiz_reveal:each:{count}"))
        keyboard.add(InlineKeyboardButton("🏁 إظهار الحلول بعد التسليم", callback_data=f"quiz_reveal:end:{count}"))
        keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="back"))
        send_tracked(chat_id, "متى تريد إظهار الإجابات الصحيحة والتفسيرات؟", keyboard)
        return True
    if data.startswith("quiz_reveal:"):
        bot.answer_callback_query(call.id)
        _, mode, count = data.split(":")
        _quiz_begin_attempt(chat_id, user_id, int(count), mode)
        return True
    if data.startswith("qans:"):
        bot.answer_callback_query(call.id)
        _, attempt_id, qid, option_id = data.split(":")
        attempt_id, qid, option_id = int(attempt_id), int(qid), int(option_id)
        runtime = quiz_runtime.get(chat_id)
        if not runtime or runtime["attempt_id"] != attempt_id or runtime.get("answered") or runtime["question_ids"][runtime["index"]] != qid:
            return True
        row = conn.execute("SELECT option_text,is_correct FROM quiz_options WHERE id=? AND question_id=?", (option_id,qid)).fetchone()
        if row:
            _quiz_after_answer(chat_id, attempt_id, qid, row[0], bool(row[1]))
        return True
    if data.startswith("qfill:"):
        bot.answer_callback_query(call.id)
        _, attempt_id, qid = data.split(":")
        runtime = quiz_runtime.get(chat_id)
        if runtime and runtime["attempt_id"] == int(attempt_id) and not runtime.get("answered") and runtime["question_ids"][runtime["index"]] == int(qid):
            quiz_fill_mode[chat_id] = (int(attempt_id), int(qid))
            send_tracked(chat_id, "✍️ أرسل إجابتك الآن برسالة نصية.", back_keyboard())
        return True
    if data.startswith("quiznext:"):
        bot.answer_callback_query(call.id)
        attempt_id = int(data.split(":",1)[1])
        runtime = quiz_runtime.get(chat_id)
        if runtime and runtime["attempt_id"] == attempt_id:
            if not runtime.get("answered"):
                send_tracked(chat_id, "أجب عن السؤال أولاً قبل الانتقال إلى السؤال التالي.")
                return True
            runtime["index"] += 1
            runtime["answered"] = False
            conn.execute("UPDATE quiz_attempts SET current_index=? WHERE id=?", (runtime["index"], attempt_id))
            conn.commit()
            _quiz_show_current(chat_id)
        return True
    if data.startswith("qfinish:"):
        bot.answer_callback_query(call.id)
        attempt_id = int(data.split(":",1)[1])
        runtime = quiz_runtime.get(chat_id)
        if runtime and runtime["attempt_id"] == attempt_id:
            quiz_fill_mode.pop(chat_id, None)
            _quiz_finish_attempt(chat_id)
        return True
    if data == "quiz_leaderboard":
        bot.answer_callback_query(call.id)
        _quiz_leaderboard(chat_id)
        return True
    if data == "quiz_my_results":
        bot.answer_callback_query(call.id)
        _quiz_my_results(chat_id, user_id)
        return True
    if data == "quiz_review_errors":
        bot.answer_callback_query(call.id)
        _quiz_review_errors(chat_id, user_id)
        return True
    if data == "quiz_admin":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id):
            return True
        clean_messages(chat_id)
        _quiz_admin_menu(chat_id)
        return True
    if data == "qadmin_ai":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        quiz_ai_setup_state.pop(chat_id, None)
        _quiz_ai_menu(chat_id)
        return True
    if data == "qadmin_ai_jobs":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        _quiz_ai_show_jobs(chat_id)
        return True
    if data in ("qai_subject_all", "qai_subject_pick"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        mode = "all" if data.endswith("all") else "pick"
        quiz_ai_setup_state[chat_id] = {"mode": mode}
        send_tracked(chat_id, "اختر المادة التي تريد إنشاء الأسئلة منها:", _quiz_admin_subject_keyboard("qaisubject"))
        return True
    if data == "qai_paste_text":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        send_tracked(chat_id, "اختر المادة التي سينتمي إليها النص:", _quiz_admin_subject_keyboard("qaitextsubject"))
        return True
    if data == "qaitext_done":
        if not is_admin(user_id):
            bot.answer_callback_query(call.id)
            return True
        setup = quiz_ai_setup_state.get(chat_id)
        if not setup or not setup.get("direct_text"):
            bot.answer_callback_query(call.id, "لم يتم استلام نص بعد.", show_alert=True)
            return True
        bot.answer_callback_query(call.id)
        setup["collecting_text"] = False
        _quiz_ai_choose_count(chat_id)
        return True
    if data == "qai_upload_file":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        send_tracked(chat_id, "اختر المادة التي تريد إضافة الملف إليها:", _quiz_admin_subject_keyboard("qaiuploadsubject"))
        return True
    if data.startswith("qaitextsubject:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        index = int(data.split(":", 1)[1])
        if not 0 <= index < len(SUBJECTS): return True
        quiz_ai_setup_state[chat_id] = {"mode": "direct_text", "subject": SUBJECTS[index], "awaiting_text": True}
        send_tracked(chat_id, f"📋 المادة: {SUBJECTS[index]}\n\nالصق نص المحاضرة أو المحتوى هنا في رسالة عادية. يمكن إرسال نص يصل إلى 150 ألف حرف.\nللإلغاء أرسل /quizcancel.", back_keyboard())
        return True
    if data.startswith("qaiuploadsubject:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        index = int(data.split(":", 1)[1])
        if not 0 <= index < len(SUBJECTS): return True
        quiz_ai_setup_state[chat_id] = {"mode": "direct_upload", "subject": SUBJECTS[index], "awaiting_upload": True}
        send_tracked(chat_id, f"📤 المادة: {SUBJECTS[index]}\n\nأرسل ملف PDF (نصي أو مصوّر)، أو Word بصيغة DOCX، أو TXT / MD. سيتم حفظ الملف ضمن محاضرات المادة لاستخدامه في التوليد.\nللإلغاء أرسل /quizcancel.", back_keyboard())
        return True
    if data.startswith("qaisubject:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        index = int(data.split(":", 1)[1])
        if not 0 <= index < len(SUBJECTS): return True
        subject = SUBJECTS[index]
        setup = quiz_ai_setup_state.get(chat_id, {})
        rows = conn.execute("SELECT id,file_name,file_type FROM files WHERE subject=? ORDER BY id", (subject,)).fetchall()
        supported_ext = (".pdf", ".docx", ".pptx", ".txt", ".md", ".csv", ".rtf")
        source_rows = [r for r in rows if r[2] == "document" and (r[1] or "").lower().endswith(supported_ext)]
        unsupported_count = len(rows) - len(source_rows)
        if not source_rows:
            send_tracked(chat_id, "لا توجد ملفات مدعومة في هذه المادة. يمكنك رفع PDF أو Word (DOCX) أو TXT، أو لصق النص مباشرة من قائمة التوليد الذكي.", back_keyboard())
            quiz_ai_setup_state.pop(chat_id, None)
            return True
        setup.update({"subject": subject, "subject_index": index, "available_ids": [r[0] for r in source_rows], "selected_ids": []})
        quiz_ai_setup_state[chat_id] = setup
        if unsupported_count:
            send_tracked(chat_id, f"ملاحظة: توجد {unsupported_count} ملفات أخرى غير مدعومة حالياً ولن تدخل في التوليد.")
        if setup.get("mode") == "all":
            _quiz_ai_choose_count(chat_id)
        else:
            _quiz_ai_show_file_selection(chat_id)
        return True
    if data.startswith("qaitoggle:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        file_id = int(data.split(":", 1)[1])
        setup = quiz_ai_setup_state.get(chat_id)
        if not setup or file_id not in setup.get("available_ids", []): return True
        selected = setup.setdefault("selected_ids", [])
        if file_id in selected: selected.remove(file_id)
        else: selected.append(file_id)
        _quiz_ai_show_file_selection(chat_id)
        return True
    if data == "qaiselect_done":
        setup = quiz_ai_setup_state.get(chat_id)
        if not is_admin(user_id):
            bot.answer_callback_query(call.id)
            return True
        if not setup or not setup.get("selected_ids"):
            bot.answer_callback_query(call.id, "اختر محاضرة واحدة على الأقل.", show_alert=True)
            return True
        bot.answer_callback_query(call.id)
        _quiz_ai_choose_count(chat_id)
        return True
    if data.startswith("qaicount:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        value = data.split(":", 1)[1]
        if value == "custom":
            quiz_ai_setup_state.setdefault(chat_id, {})["awaiting_count"] = True
            send_tracked(chat_id, "أرسل عدد الأسئلة المطلوب كرقم من 1 إلى 100. للإلغاء أرسل /quizcancel.", back_keyboard())
            return True
        try: count = int(value)
        except ValueError: return True
        setup = quiz_ai_setup_state.get(chat_id)
        if not setup: return True
        subject = setup["subject"]
        direct_text = setup.get("direct_text")
        selected = setup.get("selected_ids") or setup.get("available_ids", [])
        quiz_ai_setup_state.pop(chat_id, None)
        if direct_text:
            _quiz_ai_start_generation_from_text(chat_id, subject, direct_text, count)
        else:
            _quiz_ai_start_generation(chat_id, subject, selected, count)
        return True
    if data.startswith("qai_resume:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        _quiz_ai_run_job(chat_id, data.split(":", 1)[1])
        return True
    if data.startswith("qai_review:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        _quiz_ai_review_next(chat_id, data.split(":", 1)[1])
        return True
    if data == "qadmin_add":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        send_tracked(chat_id, "اختر المادة التي تريد إضافة الأسئلة إليها:", _quiz_admin_subject_keyboard("qadminsubject"))
        return True
    if data.startswith("qadminsubject:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        index = int(data.split(":",1)[1])
        if not 0 <= index < len(SUBJECTS): return True
        subject = SUBJECTS[index]
        keyboard = InlineKeyboardMarkup()
        keyboard.add(InlineKeyboardButton("📚 أسئلة عامة للمادة", callback_data=f"qadminfile:{index}:0"))
        rows = conn.execute("SELECT id,file_name FROM files WHERE subject=? ORDER BY id", (subject,)).fetchall()
        for row_id, file_name in rows:
            label = (file_name or f"محاضرة {row_id}")[:45]
            keyboard.add(InlineKeyboardButton(f"📄 {label}", callback_data=f"qadminfile:{index}:{row_id}"))
        keyboard.add(InlineKeyboardButton("↩️ رجوع", callback_data="quiz_admin"))
        send_tracked(chat_id, f"المادة: {subject}\nاربط الأسئلة بالمادة كلها أو بمحاضرة محددة:", keyboard)
        return True
    if data.startswith("qadminfile:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        _, index, file_value = data.split(":")
        index, file_row_id = int(index), int(file_value)
        if not 0 <= index < len(SUBJECTS): return True
        quiz_admin_scope[chat_id] = {"subject": SUBJECTS[index], "file_row_id": file_row_id or None}
        keyboard = InlineKeyboardMarkup()
        for qtype, label in QUIZ_TYPES.items():
            keyboard.add(InlineKeyboardButton(label, callback_data=f"qadmintype:{qtype}:{index}"))
        send_tracked(chat_id, "اختر نوع السؤال:", keyboard)
        return True
    if data.startswith("qadmintype:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        _, qtype, index = data.split(":")
        scope = quiz_admin_scope.pop(chat_id, {"subject": SUBJECTS[int(index)], "file_row_id": None})
        _quiz_admin_start_manual(chat_id, scope["subject"], qtype, scope.get("file_row_id"))
        return True
    if data == "qadmin_pdf":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        send_tracked(chat_id, "اختر المادة التي تريد استيراد أسئلتها:", _quiz_admin_subject_keyboard("qadminpdfsubject"))
        return True
    if data.startswith("qadminpdfsubject:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        index = int(data.split(":",1)[1])
        if not 0 <= index < len(SUBJECTS): return True
        subject = SUBJECTS[index]
        keyboard = InlineKeyboardMarkup()
        keyboard.add(InlineKeyboardButton("📚 أسئلة عامة للمادة", callback_data=f"qadminpdfscope:{index}:0"))
        for row_id, file_name in conn.execute("SELECT id,file_name FROM files WHERE subject=? ORDER BY id", (subject,)).fetchall():
            label = (file_name or f"محاضرة {row_id}")[:45]
            keyboard.add(InlineKeyboardButton(f"📄 {label}", callback_data=f"qadminpdfscope:{index}:{row_id}"))
        send_tracked(chat_id, f"المادة: {subject}\nحدد المحاضرة التي تنتمي إليها الأسئلة:", keyboard)
        return True
    if data.startswith("qadminpdfscope:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        _, index, file_value = data.split(":")
        index, file_row_id = int(index), int(file_value)
        if 0 <= index < len(SUBJECTS):
            _quiz_start_pdf_import(chat_id, SUBJECTS[index], file_row_id or None)
        return True
    if data == "qadmin_bank":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        _quiz_show_bank(chat_id)
        return True
    if data == "qadmin_questions":
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        _quiz_admin_recent_questions(chat_id)
        return True
    if data.startswith("qadmin_edit:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        qid = int(data.split(":",1)[1])
        row = conn.execute("SELECT subject,file_row_id,question_type,question_text,explanation FROM quiz_questions WHERE id=? AND is_active=1", (qid,)).fetchone()
        if not row:
            send_tracked(chat_id, "السؤال غير موجود أو معطّل.", back_keyboard())
            return True
        subject, file_row_id, qtype, question, explanation = row
        quiz_admin_state[chat_id] = {"subject": subject, "file_row_id": file_row_id, "type": qtype, "edit_id": qid}
        send_tracked(chat_id, f"✏️ تعديل السؤال #{qid}\nأرسل السؤال كاملاً بالقالب نفسه، مع الخيارات والإجابة الصحيحة والتفسير.\n\nالسؤال الحالي: {question}\n\nأرسل سؤالاً واحداً فقط. للإلغاء أرسل /quizcancel.", back_keyboard())
        return True
    if data.startswith("qadmin_disable:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        qid = int(data.split(":",1)[1])
        conn.execute("UPDATE quiz_questions SET is_active=0 WHERE id=?", (qid,))
        conn.commit()
        send_tracked(chat_id, f"تم تعطيل السؤال #{qid}. ستبقى نتائجه السابقة محفوظة.")
        _quiz_admin_recent_questions(chat_id)
        return True
    if data.startswith("qimp_yes:") or data.startswith("qimp_no:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id):
            return True
        staging_id = int(data.split(":", 1)[1])
        try:
            # Serialize approval clicks and commit the question + staging status together.
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT subject,payload_json,batch_id,file_row_id "
                "FROM quiz_import_staging WHERE id=? AND status='pending'",
                (staging_id,)
            ).fetchone()
            if not row:
                conn.rollback()
                send_tracked(chat_id, "ℹ️ تمت معالجة هذا السؤال مسبقاً، لذلك لم أكرر إضافته.")
                return True
            subject, payload_json, batch_id, file_row_id = row
            if data.startswith("qimp_yes:"):
                _quiz_save_question(
                    subject, json.loads(payload_json), user_id, file_row_id, commit=False
                )
                status = "approved"
                note = "✅ تم اعتماد السؤال وإضافته إلى بنك الأسئلة."
            else:
                status = "skipped"
                note = "تم تخطي السؤال."
            updated = conn.execute(
                "UPDATE quiz_import_staging SET status=? WHERE id=? AND status='pending'",
                (status, staging_id)
            )
            if updated.rowcount != 1:
                raise sqlite3.IntegrityError("تمت معالجة السؤال من طلب آخر.")
            conn.commit()
        except Exception as error:
            conn.rollback()
            print("Quiz staging approval error:", error)
            send_tracked(chat_id, "❌ لم تكتمل العملية ولم يُعلَن اعتماد السؤال. حاول مرة أخرى.")
            return True

        next_row = conn.execute(
            "SELECT id FROM quiz_import_staging WHERE batch_id=? AND status='pending' ORDER BY id LIMIT 1",
            (batch_id,)
        ).fetchone()
        send_tracked(chat_id, note)
        if next_row:
            _quiz_show_import_review(chat_id, next_row[0], batch_id)
        else:
            ai_job = conn.execute(
                "SELECT 1 FROM quiz_ai_jobs WHERE job_id=?", (batch_id,)
            ).fetchone()
            if ai_job:
                _quiz_ai_show_job_summary(chat_id, batch_id)
            else:
                send_tracked(chat_id, "انتهت مراجعة مجموعة الاستيراد.", back_keyboard())
        return True
    if data.startswith("qimp_next:"):
        bot.answer_callback_query(call.id)
        if not is_admin(user_id): return True
        batch_id = data.split(":",1)[1]
        row = conn.execute("SELECT id FROM quiz_import_staging WHERE batch_id=? AND status='pending' ORDER BY id LIMIT 1", (batch_id,)).fetchone()
        if row: _quiz_show_import_review(chat_id, row[0], batch_id)
        else: send_tracked(chat_id, "لا توجد أسئلة أخرى قيد المراجعة.", back_keyboard())
        return True
    if data.startswith("qimp_done:"):
        bot.answer_callback_query(call.id)
        if is_admin(user_id):
            batch_id = data.split(":",1)[1]
            conn.execute("UPDATE quiz_import_staging SET status='skipped' WHERE batch_id=? AND status='pending'", (batch_id,))
            conn.commit()
            if conn.execute("SELECT 1 FROM quiz_ai_jobs WHERE job_id=?", (batch_id,)).fetchone():
                _quiz_ai_show_job_summary(chat_id, batch_id)
            else:
                send_tracked(chat_id, "تم إنهاء مراجعة الاستيراد. الأسئلة غير المعتمدة لم تُضف إلى البنك.", back_keyboard())
        return True
    return False


# ==================================================
# 23. CALLBACK HANDLER
# ==================================================

@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call):

    chat_id = call.message.chat.id
    user_id = call.from_user.id
    data = call.data

    try:

        if handle_quiz_callback(call):
            return

        if data.startswith("stage:"):
            stage = int(data.split(":")[1])
            if stage not in (1, 2, 3, 4):
                bot.answer_callback_query(call.id, "مرحلة غير صحيحة.", show_alert=True)
                return
            ensure_student(call.from_user)
            conn.execute("UPDATE students SET stage = ? WHERE user_id = ?", (stage, user_id))
            conn.commit()
            bot.answer_callback_query(call.id, "تم حفظ مرحلتك.")
            clean_messages(chat_id)
            show_main(chat_id, user_id)
            return

        if data == "search":
            bot.answer_callback_query(call.id)
            clean_messages(chat_id)
            begin_search(chat_id)
            return
        if data == "profile":
            bot.answer_callback_query(call.id)
            clean_messages(chat_id)
            show_profile(chat_id, user_id)
            return
        if data == "favorites":
            bot.answer_callback_query(call.id)
            clean_messages(chat_id)
            show_favorites(chat_id, user_id)
            return
        if data.startswith("file:"):
            bot.answer_callback_query(call.id)
            send_file_by_row_id(chat_id, int(data.split(":")[1]))
            return
        if data.startswith("fav:"):
            bot.answer_callback_query(call.id)
            toggle_favorite(chat_id, user_id, int(data.split(":")[1]))
            return
        if data == "ai":
            bot.answer_callback_query(call.id)
            send_tracked(chat_id, "🤖 تم تأجيل المساعد الذكي إلى مرحلة مستقبلية. يمكنك استخدام نظام الاختبارات التدريبي حالياً.", back_keyboard())
            return

        if data.startswith("ai_subject:") or data.startswith("ai_file:"):
            bot.answer_callback_query(call.id)
            send_tracked(chat_id, "🤖 المساعد الذكي مؤجل حالياً. استخدم اختبارات Hard Study Quiz.", back_keyboard())
            return

        if data == "set_schedule":
            bot.answer_callback_query(call.id)
            if not is_admin(user_id):
                return
            clean_messages(chat_id)
            start_schedule_upload(chat_id)
            return
        if data == "schedule":
            bot.answer_callback_query(call.id)
            clean_messages(chat_id)
            show_schedule(chat_id, user_id)
            return
        if data == "admin_dashboard":
            bot.answer_callback_query(call.id)
            if not is_admin(user_id):
                return
            clean_messages(chat_id)
            show_admin_dashboard(chat_id)
            return

        if data == "ai_admin":
            bot.answer_callback_query(call.id)
            if not is_admin(user_id):
                return
            clean_messages(chat_id)
            send_tracked(chat_id, ai_admin_summary(), back_keyboard())
            return

        if data == "main_menu":

            bot.answer_callback_query(call.id)
            _quiz_clear_chat_state(chat_id)
            clean_messages(chat_id)

            add_mode.pop(chat_id, None)
            selected_files.pop(chat_id, None)
            delete_ui_message.pop(chat_id, None)
            ai_mode.pop(chat_id, None)
            ai_context.pop(chat_id, None)
            ai_history.pop(chat_id, None)

            show_main(chat_id, user_id)

            return

        if data == "back":

            bot.answer_callback_query(call.id)

            go_back(chat_id, user_id)

            return

        if data == "subjects":

            bot.answer_callback_query(call.id)

            clean_messages(chat_id)

            current_screen[chat_id] = "subjects"

            send_tracked(
                chat_id,
                "📚 مكتبة المحاضرات\n\nاختر المادة:",
                subjects_keyboard("subject")
            )

            return

        admin_actions = (
            "add_subjects",
            "delete_subjects",
            "set_schedule"
        )

        admin_prefixes = (
            "add:",
            "delete:",
            "delpage:",
            "toggle:",
            "bulkdel:"
        )

        if data in admin_actions or data.startswith(admin_prefixes):

            if not is_admin(user_id):

                bot.answer_callback_query(
                    call.id,
                    "⛔ هذه العملية للمسؤول فقط.",
                    show_alert=True
                )

                return

        bot.answer_callback_query(call.id)

        if data.startswith("subject:"):

            index = int(data.split(":")[1])

            if not 0 <= index < len(SUBJECTS):
                return

            clean_messages(chat_id)

            send_subject_files(chat_id, index)

            return

        if data == "add_subjects":

            clean_messages(chat_id)

            show_add_subjects(chat_id)

            return

        if data.startswith("add:"):

            index = int(data.split(":")[1])

            if not 0 <= index < len(SUBJECTS):
                return

            clean_messages(chat_id)

            start_adding(chat_id, index)

            return

        if data == "delete_subjects":

            clean_messages(chat_id)

            show_delete_subjects(chat_id)

            return

        if data.startswith("delete:"):

            index = int(data.split(":")[1])
            delete_ui_message.pop(chat_id, None)

            if not 0 <= index < len(SUBJECTS):
                return

            selected_files.pop(chat_id, None)

            clean_messages(chat_id)

            show_delete_files(chat_id, index)

            return

        if data.startswith("delpage:"):

            _, index, page = data.split(":")

            show_delete_files(
                chat_id,
                int(index),
                int(page)
            )

            return

        if data.startswith("toggle:"):

            _, file_id, index, page = data.split(":")

            toggle_file(
                chat_id,
                int(file_id),
                int(index),
                int(page)
            )

            return

        if data.startswith("bulkdel:"):

            _, index, page = data.split(":")

            execute_bulk_delete(
                chat_id,
                int(index),
                int(page)
            )

            return

    except Exception as error:

        print("Callback error:", error)

        try:

            bot.answer_callback_query(
                call.id,
                "⚠️ حدث خطأ أثناء تنفيذ العملية.",
                show_alert=True
            )

        except Exception:
            pass


# ==================================================
# 24. RUN BOT
# ==================================================

print(f"Hard Study Quiz initialized. Gemini question generation: {'enabled' if GEMINI_API_KEY else 'disabled (missing GEMINI_API_KEY)'}. General AI chat workers remain disabled.")
print("Bot is starting...")

try:

    bot.infinity_polling(
        skip_pending=True,
        timeout=30,
        long_polling_timeout=30
    )

except Exception as error:

    print("Bot stopped because of an error:", error)

    raise

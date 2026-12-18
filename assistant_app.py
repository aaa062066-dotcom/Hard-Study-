import ast
import math
import operator
import os
import sqlite3
import threading
from contextlib import closing
from datetime import datetime
from pathlib import Path

import requests
import telebot
from telebot import apihelper
from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup


# ============================================================
# Hard Study Assistant: four focused tools, one edited message
# ============================================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is missing.")

# Preserve the existing Cloudflare Telegram proxy configuration.
WORKER_URL = "https://aliak-telegram-proxy.aaa062066.workers.dev"
ACCESS_KEY = os.getenv("CF_ACCESS_KEY", "").strip()
if ACCESS_KEY:
    apihelper.API_URL = WORKER_URL + "/" + ACCESS_KEY + "/bot{0}/{1}"
    apihelper.FILE_URL = WORKER_URL + "/" + ACCESS_KEY + "/file/bot{0}/{1}"

DATA_DIR = Path("/data")
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "lectures.db"

bot = telebot.TeleBot(BOT_TOKEN, threaded=True, num_threads=4)
db_lock = threading.RLock()
ui_lock = threading.RLock()
panel_ids = {}
user_states = {}

HOME_TEXT = "هلا بيك في بوت مُساعد المهندس"

# Keep calculations local and deterministic. No eval(), exec(), or external API.
BINARY_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
UNARY_OPERATORS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
FUNCTIONS = {
    "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "asin": math.asin, "acos": math.acos, "atan": math.atan,
    "sinh": math.sinh, "cosh": math.cosh, "tanh": math.tanh,
    "log": math.log10, "ln": math.log, "exp": math.exp,
    "abs": abs, "ceil": math.ceil, "floor": math.floor,
    "factorial": math.factorial, "degrees": math.degrees,
    "radians": math.radians,
}
CONSTANTS = {"pi": math.pi, "e": math.e, "tau": math.tau}


def db_connect():
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.execute("PRAGMA busy_timeout=20000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    with db_lock, closing(db_connect()) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS hs_tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            due_text TEXT NOT NULL DEFAULT '',
            priority TEXT NOT NULL DEFAULT 'متوسطة',
            is_done INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_hs_tasks_user
            ON hs_tasks(user_id, is_done, id DESC);

        CREATE TABLE IF NOT EXISTS hs_profiles (
            user_id INTEGER PRIMARY KEY,
            full_name TEXT NOT NULL DEFAULT '',
            university TEXT NOT NULL DEFAULT '',
            department TEXT NOT NULL DEFAULT '',
            stage TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS hs_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            title TEXT NOT NULL DEFAULT 'ملاحظة',
            body TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_hs_notes_user
            ON hs_notes(user_id, id DESC);
        """)
        conn.commit()


def now_text():
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")


def home_keyboard():
    kb = InlineKeyboardMarkup(row_width=2)
    kb.row(
        InlineKeyboardButton("📝 قائمة المهام", callback_data="tasks"),
        InlineKeyboardButton("✍️ مساعد الكتابة", callback_data="writer"),
    )
    kb.row(
        InlineKeyboardButton("🧮 الحاسبة العلمية", callback_data="calculator"),
        InlineKeyboardButton("👤 المساحة الشخصية", callback_data="personal"),
    )
    return kb


def back_keyboard():
    kb = InlineKeyboardMarkup()
    kb.add(InlineKeyboardButton("⬅️ الرئيسية", callback_data="home"))
    return kb


def show_panel(chat_id, text, markup=None, user_id=None):
    """Edit the same bot message whenever possible; send only the first panel."""
    target = user_id if user_id is not None else chat_id
    with ui_lock:
        message_id = panel_ids.get(target)
        if message_id:
            try:
                bot.edit_message_text(
                    text, chat_id, message_id,
                    reply_markup=markup, disable_web_page_preview=True
                )
                return message_id
            except Exception as exc:
                # Telegram reports "message is not modified" for identical content.
                if "message is not modified" in str(exc).lower():
                    return message_id
                if "message to edit not found" not in str(exc).lower() and \
                   "message can't be edited" not in str(exc).lower():
                    print("Panel edit warning:", str(exc)[:250])
        sent = bot.send_message(
            chat_id, text, reply_markup=markup, disable_web_page_preview=True
        )
        panel_ids[target] = sent.message_id
        return sent.message_id


def set_state(user_id, state):
    user_states[user_id] = state


def clear_state(user_id):
    user_states.pop(user_id, None)


def safe_calculate(expression):
    expression = expression.strip().replace("^", "**").replace("×", "*").replace("÷", "/")
    if not expression or len(expression) > 160:
        raise ValueError("أدخل تعبيراً رياضياً صحيحاً.")
    tree = ast.parse(expression, mode="eval")

    def visit(node):
        if isinstance(node, ast.Expression):
            return visit(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in CONSTANTS:
                return CONSTANTS[node.id]
            if node.id in FUNCTIONS:
                return FUNCTIONS[node.id]
            raise ValueError("اسم أو دالة غير مدعومة.")
        if isinstance(node, ast.BinOp) and type(node.op) in BINARY_OPERATORS:
            left, right = visit(node.left), visit(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 1000:
                raise ValueError("الأس كبير جداً.")
            return BINARY_OPERATORS[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in UNARY_OPERATORS:
            return UNARY_OPERATORS[type(node.op)](visit(node.operand))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            name = node.func.id
            if name not in FUNCTIONS or node.keywords or len(node.args) > 2:
                raise ValueError("الدالة أو صيغة استخدامها غير مدعومة.")
            args = [visit(arg) for arg in node.args]
            return FUNCTIONS[name](*args)
        raise ValueError("التعبير يحتوي على صيغة غير مسموحة.")

    result = visit(tree)
    if isinstance(result, (int, float)) and not math.isfinite(result):
        raise ValueError("الناتج غير محدود.")
    return result


def tasks_screen(chat_id, user_id):
    with db_lock, closing(db_connect()) as conn:
        rows = conn.execute(
            "SELECT id,title,due_text,priority,is_done FROM hs_tasks "
            "WHERE user_id=? ORDER BY is_done ASC,id DESC LIMIT 12",
            (user_id,)
        ).fetchall()
        total = conn.execute(
            "SELECT COUNT(*) FROM hs_tasks WHERE user_id=? AND is_done=0",
            (user_id,)
        ).fetchone()[0]
    lines = [f"📝 قائمة مهامك | المتبقي: {total}", ""]
    if not rows:
        lines.append("لا توجد مهام بعد. أضف أول مهمة من الزر أدناه.")
    else:
        for task_id, title, due, priority, done in rows:
            mark = "✅" if done else "▫️"
            line = f"{mark} {title[:65]}"
            if due:
                line += f"\n   📅 {due[:40]}"
            if not done:
                line += f"  · {priority}"
            lines.append(line)
    kb = InlineKeyboardMarkup(row_width=2)
    kb.row(
        InlineKeyboardButton("➕ إضافة مهمة", callback_data="task_add"),
        InlineKeyboardButton("🔄 تحديث", callback_data="tasks"),
    )
    for task_id, title, due, priority, done in rows:
        if not done:
            kb.add(InlineKeyboardButton(
                f"☑️ إنجاز: {title[:30]}", callback_data=f"task_done:{task_id}"
            ))
        else:
            kb.add(InlineKeyboardButton(
                f"↩️ استعادة: {title[:30]}", callback_data=f"task_undo:{task_id}"
            ))
        kb.add(InlineKeyboardButton(
            f"🗑 حذف: {title[:25]}", callback_data=f"task_del:{task_id}"
        ))
    kb.add(InlineKeyboardButton("⬅️ الرئيسية", callback_data="home"))
    show_panel(chat_id, "\n".join(lines), kb, user_id)


def personal_screen(chat_id, user_id):
    with db_lock, closing(db_connect()) as conn:
        profile = conn.execute(
            "SELECT full_name,university,department,stage FROM hs_profiles WHERE user_id=?",
            (user_id,)
        ).fetchone()
        notes = conn.execute(
            "SELECT id,title,body FROM hs_notes WHERE user_id=? ORDER BY id DESC LIMIT 5",
            (user_id,)
        ).fetchall()
    if profile:
        name, university, department, stage = profile
    else:
        name = university = department = stage = ""
    lines = [
        "👤 مساحتك الشخصية", "",
        f"الاسم: {name or 'غير محدد'}",
        f"الجامعة: {university or 'غير محددة'}",
        f"القسم: {department or 'غير محدد'}",
        f"المرحلة: {stage or 'غير محددة'}",
        "", "📒 آخر ملاحظاتك:"
    ]
    if notes:
        for note_id, title, body in notes:
            lines.append(f"• {title[:35]}: {body[:75]}")
    else:
        lines.append("لا توجد ملاحظات محفوظة.")
    kb = InlineKeyboardMarkup(row_width=2)
    kb.row(
        InlineKeyboardButton("🪪 تعديل بياناتي", callback_data="profile_edit"),
        InlineKeyboardButton("➕ إضافة ملاحظة", callback_data="note_add"),
    )
    if notes:
        kb.add(InlineKeyboardButton("📚 كل الملاحظات", callback_data="notes_list"))
    kb.add(InlineKeyboardButton("⬅️ الرئيسية", callback_data="home"))
    show_panel(chat_id, "\n".join(lines), kb, user_id)


def writer_prompt(chat_id, user_id):
    set_state(user_id, "writer")
    kb = back_keyboard()
    show_panel(
        chat_id,
        "✍️ مساعد الكتابة\n\nأرسل النص الذي تريد العمل عليه، واكتب في بدايته ما تريده مثل:\n"
        "• حسّن الصياغة\n• صحّح الأخطاء\n• لخّص النص\n• اكتب رسالة رسمية\n\n"
        "سأحافظ على المعنى وأرتّب النص.",
        kb, user_id
    )


def ai_write(prompt):
    """Use a configured provider if available; never block basic bot tools on AI."""
    system_prompt = (
        "You are a concise Arabic and English writing assistant for university students. "
        "Follow the user's requested operation, preserve factual meaning, do not invent "
        "sources or facts, and return only the useful result."
    )
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    openai_key = os.getenv("OPENAI_API_KEY", "").strip() or os.getenv("openai", "").strip()
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    timeout = (4, 18)

    if groq_key:
        response = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {groq_key}"},
            json={
                "model": os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt}
                ],
                "temperature": 0.3,
                "max_tokens": 1400
            },
            timeout=timeout
        )
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"].strip()

    if openai_key:
        response = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {openai_key}"},
            json={
                "model": os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt}
                ],
                "temperature": 0.3,
                "max_tokens": 1400
            },
            timeout=timeout
        )
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"].strip()

    if gemini_key:
        model = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
        response = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            params={"key": gemini_key},
            json={
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.3, "maxOutputTokens": 1400}
            },
            timeout=timeout
        )
        response.raise_for_status()
        return response.json()["candidates"][0]["content"]["parts"][0]["text"].strip()

    raise RuntimeError("لم يتم إعداد مفتاح خدمة الذكاء الاصطناعي في إعدادات البوت.")


@bot.message_handler(commands=["start", "menu"])
def start_handler(message):
    if message.chat.type != "private":
        return
    clear_state(message.from_user.id)
    show_panel(message.chat.id, HOME_TEXT, home_keyboard(), message.from_user.id)


@bot.callback_query_handler(func=lambda call: True)
def callback_handler(call):
    user_id = call.from_user.id
    chat_id = call.message.chat.id
    data = call.data or ""
    try:
        bot.answer_callback_query(call.id)
    except Exception:
        pass

    if data == "home":
        clear_state(user_id)
        show_panel(chat_id, HOME_TEXT, home_keyboard(), user_id)
    elif data == "tasks":
        clear_state(user_id)
        tasks_screen(chat_id, user_id)
    elif data == "task_add":
        set_state(user_id, "task_add")
        show_panel(
            chat_id,
            "➕ إضافة مهمة\n\nأرسل تفاصيل المهمة بهذا الشكل:\n"
            "اسم المهمة | الموعد (اختياري) | الأولوية (عالية/متوسطة/منخفضة)\n\n"
            "مثال: تسليم التقرير | الأحد 8 مساءً | عالية",
            back_keyboard(), user_id
        )
    elif data.startswith(("task_done:", "task_undo:", "task_del:")):
        action, raw_id = data.split(":", 1)
        try:
            task_id = int(raw_id)
            with db_lock, closing(db_connect()) as conn:
                if action == "task_del":
                    conn.execute("DELETE FROM hs_tasks WHERE id=? AND user_id=?", (task_id, user_id))
                else:
                    done = 1 if action == "task_done" else 0
                    conn.execute("UPDATE hs_tasks SET is_done=? WHERE id=? AND user_id=?", (done, task_id, user_id))
                conn.commit()
        except (ValueError, sqlite3.Error):
            pass
        tasks_screen(chat_id, user_id)
    elif data == "writer":
        writer_prompt(chat_id, user_id)
    elif data == "calculator":
        set_state(user_id, "calculator")
        kb = InlineKeyboardMarkup(row_width=3)
        kb.row(
            InlineKeyboardButton("sin", callback_data="calc_help"),
            InlineKeyboardButton("cos", callback_data="calc_help"),
            InlineKeyboardButton("tan", callback_data="calc_help"),
        )
        kb.row(
            InlineKeyboardButton("√", callback_data="calc_help"),
            InlineKeyboardButton("log", callback_data="calc_help"),
            InlineKeyboardButton("ln", callback_data="calc_help"),
        )
        kb.add(InlineKeyboardButton("⬅️ الرئيسية", callback_data="home"))
        show_panel(
            chat_id,
            "🧮 الحاسبة العلمية\n\nأرسل العملية الحسابية، مثال:\n"
            "sqrt(25) + 3^2\n\n"
            "الدوال: sin, cos, tan, asin, acos, atan, sqrt, log, ln, exp, "
            "abs, ceil, floor, factorial, degrees, radians\n"
            "الثوابت: pi, e, tau\n\n"
            "ملاحظة: الدوال المثلثية تستخدم الراديان.",
            kb, user_id
        )
    elif data == "calc_help":
        show_panel(
            chat_id,
            "اكتب العملية مباشرة. أمثلة:\nsin(pi/2)\ncos(pi)\nsqrt(144)\nlog(100)\n"
            "factorial(5)\n2^8",
            back_keyboard(), user_id
        )
    elif data == "personal":
        clear_state(user_id)
        personal_screen(chat_id, user_id)
    elif data == "profile_edit":
        set_state(user_id, "profile")
        show_panel(
            chat_id,
            "🪪 بياناتك الشخصية\n\nأرسلها بهذا الترتيب، وافصل بينها بعلامة |:\n"
            "الاسم الكامل | الجامعة | القسم | المرحلة\n\n"
            "مثال: علي أحمد | الجامعة التكنولوجية | هندسة | الثالثة",
            back_keyboard(), user_id
        )
    elif data == "note_add":
        set_state(user_id, "note")
        show_panel(chat_id, "➕ إضافة ملاحظة\n\nأرسل عنوان الملاحظة ثم | ثم محتواها.\nمثال: فكرة مشروع | أبحث عن موضوع للطائرة بدون طيار", back_keyboard(), user_id)
    elif data == "notes_list":
        with db_lock, closing(db_connect()) as conn:
            rows = conn.execute(
                "SELECT id,title,body,created_at FROM hs_notes WHERE user_id=? ORDER BY id DESC LIMIT 15",
                (user_id,)
            ).fetchall()
        lines = ["📚 ملاحظاتك"]
        lines += [f"\n{n}. {title}\n{body[:220]}\n{created}" for n, title, body, created in rows]
        show_panel(chat_id, "\n".join(lines)[:3900] if rows else "لا توجد ملاحظات محفوظة.", back_keyboard(), user_id)
    else:
        show_panel(chat_id, HOME_TEXT, home_keyboard(), user_id)


@bot.message_handler(content_types=["text"])
def text_handler(message):
    if message.chat.type != "private" or not message.from_user:
        return
    user_id = message.from_user.id
    text = (message.text or "").strip()
    if text.startswith("/"):
        return

    # Remove the student's input message to keep the chat visually tidy.
    try:
        bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    state = user_states.get(user_id)
    if not state:
        show_panel(message.chat.id, HOME_TEXT, home_keyboard(), user_id)
        return

    if state == "task_add":
        parts = [part.strip() for part in text.split("|")]
        title = parts[0] if parts else ""
        due = parts[1] if len(parts) > 1 else ""
        priority = parts[2] if len(parts) > 2 else "متوسطة"
        if not title:
            show_panel(message.chat.id, "لم أجد اسم المهمة. أرسل اسم المهمة من جديد.", back_keyboard(), user_id)
            return
        if priority not in ("عالية", "متوسطة", "منخفضة"):
            priority = "متوسطة"
        with db_lock, closing(db_connect()) as conn:
            conn.execute(
                "INSERT INTO hs_tasks(user_id,title,due_text,priority,created_at) VALUES(?,?,?,?,?)",
                (user_id, title[:180], due[:100], priority, now_text())
            )
            conn.commit()
        clear_state(user_id)
        tasks_screen(message.chat.id, user_id)
    elif state == "writer":
        set_state(user_id, "writer_busy")
        show_panel(message.chat.id, "⏳ جارٍ تجهيز النص...", None, user_id)
        try:
            result = ai_write(text)
            clear_state(user_id)
            show_panel(message.chat.id, "✍️ النتيجة\n\n" + result[:3600], back_keyboard(), user_id)
        except Exception as exc:
            set_state(user_id, "writer")
            show_panel(message.chat.id, "تعذر تنفيذ الطلب حالياً.\n"
                        + str(exc)[:500]
                        + "\n\nيمكنك المحاولة مرة أخرى بإرسال النص.", back_keyboard(), user_id)
    elif state == "calculator":
        try:
            result = safe_calculate(text)
            rendered = f"{result:.12g}" if isinstance(result, float) else str(result)
            show_panel(message.chat.id, f"🧮 الناتج\n\n{rendered}\n\nأرسل عملية أخرى أو ارجع للرئيسية.", back_keyboard(), user_id)
        except Exception as exc:
            show_panel(message.chat.id, f"⚠️ {str(exc)[:250]}\n\nأرسل عملية صحيحة للمحاولة مجدداً.", back_keyboard(), user_id)
    elif state == "profile":
        parts = [part.strip() for part in text.split("|", 3)]
        parts += [""] * (4 - len(parts))
        with db_lock, closing(db_connect()) as conn:
            conn.execute(
                "INSERT INTO hs_profiles(user_id,full_name,university,department,stage,updated_at) "
                "VALUES(?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET "
                "full_name=excluded.full_name,university=excluded.university,"
                "department=excluded.department,stage=excluded.stage,updated_at=excluded.updated_at",
                (user_id, parts[0][:100], parts[1][:120], parts[2][:120], parts[3][:50], now_text())
            )
            conn.commit()
        clear_state(user_id)
        personal_screen(message.chat.id, user_id)
    elif state == "note":
        title, separator, body = text.partition("|")
        if not separator or not body.strip():
            show_panel(message.chat.id, "يرجى إرسال العنوان والمحتوى بهذا الشكل:\nالعنوان | محتوى الملاحظة", back_keyboard(), user_id)
            return
        with db_lock, closing(db_connect()) as conn:
            conn.execute(
                "INSERT INTO hs_notes(user_id,title,body,created_at) VALUES(?,?,?,?)",
                (user_id, title.strip()[:100] or "ملاحظة", body.strip()[:3000], now_text())
            )
            conn.commit()
        clear_state(user_id)
        personal_screen(message.chat.id, user_id)
    elif state == "writer_busy":
        show_panel(message.chat.id, "طلبك السابق قيد المعالجة. انتظر لحظة أو ارجع للرئيسية.", back_keyboard(), user_id)
    else:
        clear_state(user_id)
        show_panel(message.chat.id, HOME_TEXT, home_keyboard(), user_id)


def main():
    init_db()
    print(f"Hard Study Assistant starting. Database: {DB_PATH}")
    print("Enabled tools: tasks, writing assistant, scientific calculator, personal space.")
    bot.infinity_polling(skip_pending=True, timeout=20, long_polling_timeout=20)


if __name__ == "__main__":
    main()

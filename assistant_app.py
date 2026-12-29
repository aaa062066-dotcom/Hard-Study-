import ast
import operator
import re
import os
import sqlite3
import threading
import time as time_module
from contextlib import closing
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import telebot
import pdf_tools
import admin_control
from telebot import apihelper
from telebot.types import (
    InlineKeyboardButton, InlineKeyboardMarkup, InputFile,
    InputRichMessage, InputRichBlockSectionHeading, InputRichBlockParagraph,
    InputRichBlockTable, RichBlockTableCell, RichMessageButton,
    RichTextButton, WebAppInfo,
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is missing.")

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
states = {}
uase_upload_counts = {}
task_views = {}
CALCULATOR_URL = "https://aaa062066-dotcom.github.io/Hard-Study-/"
HOME_TEXT = "هلا بيك في بوت مُساعد المهندس"
OWNER_ID = 1153829962
REMINDER_TZ = ZoneInfo("Asia/Baghdad")
REMINDER_HOUR = 9
UASE_UPLOAD_API_URL = os.getenv("UASE_UPLOAD_API_URL", "https://aaa062066-dotcom-production.up.railway.app").strip().rstrip("/")
UASE_BRIDGE_SECRET = os.getenv("UASE_BRIDGE_SECRET", "").strip()

OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
       ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod}
UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
def db():
    c = sqlite3.connect(DB_PATH, timeout=20)
    c.execute("PRAGMA busy_timeout=20000")
    c.execute("PRAGMA foreign_keys=ON")
    return c


def init_db():
    with db_lock, closing(db()) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS hs_tasks(
          id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,
          title TEXT NOT NULL,due_text TEXT NOT NULL DEFAULT '',
          priority INTEGER NOT NULL DEFAULT 3,is_done INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS hs_tasks_user ON hs_tasks(user_id,due_text,is_done);
        CREATE TABLE IF NOT EXISTS hs_profiles(
          user_id INTEGER PRIMARY KEY,full_name TEXT NOT NULL DEFAULT '',
          university TEXT NOT NULL DEFAULT '',department TEXT NOT NULL DEFAULT '',
          stage TEXT NOT NULL DEFAULT '',updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS hs_notes(
          id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,
          title TEXT NOT NULL DEFAULT 'ملاحظة',body TEXT NOT NULL,created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS hs_calendar(
          id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,
          task_id INTEGER,title TEXT NOT NULL,event_date TEXT NOT NULL,
          created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS hs_calendar_user_date ON hs_calendar(user_id,event_date);
        CREATE TABLE IF NOT EXISTS hs_task_reminders(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          task_id INTEGER NOT NULL,user_id INTEGER NOT NULL,
          reminder_type TEXT NOT NULL,remind_at TEXT NOT NULL,
          sent_at TEXT NOT NULL DEFAULT '',last_attempt_at TEXT NOT NULL DEFAULT '',
          attempts INTEGER NOT NULL DEFAULT 0,
          UNIQUE(task_id,reminder_type));
        CREATE INDEX IF NOT EXISTS hs_task_reminders_due
          ON hs_task_reminders(sent_at,remind_at,last_attempt_at);
        CREATE TABLE IF NOT EXISTS hs_task_reminder_settings(
          id INTEGER PRIMARY KEY AUTOINCREMENT,task_id INTEGER NOT NULL,user_id INTEGER NOT NULL,
          offset_minutes INTEGER NOT NULL,disable_notification INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS hs_task_reminder_settings_task ON hs_task_reminder_settings(task_id,user_id);
        CREATE TABLE IF NOT EXISTS hs_task_reminder_queue(
          id INTEGER PRIMARY KEY AUTOINCREMENT,setting_id INTEGER NOT NULL,task_id INTEGER NOT NULL,
          user_id INTEGER NOT NULL,remind_at TEXT NOT NULL,sent_at TEXT NOT NULL DEFAULT '',
          last_attempt_at TEXT NOT NULL DEFAULT '',attempts INTEGER NOT NULL DEFAULT 0,
          UNIQUE(setting_id,remind_at));
        CREATE INDEX IF NOT EXISTS hs_task_reminder_queue_due ON hs_task_reminder_queue(sent_at,remind_at,last_attempt_at);
        """)
        # Migrate existing task priority text safely, without touching old records.
        cols = {r[1] for r in c.execute("PRAGMA table_info(hs_tasks)")}
        if "priority" in cols:
            c.execute("UPDATE hs_tasks SET priority=CASE lower(priority) "
                      "WHEN 'عالية' THEN 5 WHEN 'متوسطة' THEN 3 WHEN 'منخفضة' THEN 1 "
                      "WHEN 'high' THEN 5 WHEN 'medium' THEN 3 WHEN 'low' THEN 1 "
                      "WHEN '1' THEN 1 WHEN '2' THEN 2 WHEN '3' THEN 3 "
                      "WHEN '4' THEN 4 WHEN '5' THEN 5 ELSE 3 END "
                      "WHERE typeof(priority)='text'")
        c.commit()


def now():
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")


def reminder_timezone():
    try:
        return ZoneInfo(admin_control.get_setting("timezone", "Asia/Baghdad"))
    except Exception:
        return ZoneInfo("Asia/Baghdad")


def reminder_hour():
    try:
        return max(0, min(23, int(admin_control.get_setting("default_reminder_hour", "9"))))
    except (TypeError, ValueError):
        return 9


def baghdad_now():
    return datetime.now(reminder_timezone()).replace(tzinfo=None)


def task_due_datetime(due_text):
    if not due_text:
        return None
    try:
        raw = str(due_text).strip()
        if len(raw) <= 10:
            return datetime.combine(date.fromisoformat(raw[:10]), time(reminder_hour()), reminder_timezone())
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=reminder_timezone()) if parsed.tzinfo is None else parsed.astimezone(reminder_timezone())
    except (TypeError, ValueError):
        return None


def sync_custom_task_reminders():
    current = datetime.now(reminder_timezone())
    with db_lock, closing(db()) as c:
        rows = c.execute(
            "SELECT s.id,s.task_id,s.user_id,s.offset_minutes,t.due_text "
            "FROM hs_task_reminder_settings s JOIN hs_tasks t ON t.id=s.task_id "
            "WHERE t.is_done=0 AND t.due_text<>''"
        ).fetchall()
        for sid, tid, uid, offset, due_text in rows:
            due_at = task_due_datetime(due_text)
            if not due_at:
                continue
            remind_at = due_at - timedelta(minutes=int(offset))
            if remind_at > current:
                c.execute(
                    "INSERT OR IGNORE INTO hs_task_reminder_queue(setting_id,task_id,user_id,remind_at) VALUES(?,?,?,?)",
                    (sid, tid, uid, remind_at.strftime("%Y-%m-%d %H:%M:%S")),
                )
        c.commit()


def send_pending_custom_reminders():
    current = datetime.now(reminder_timezone())
    now_text = current.strftime("%Y-%m-%d %H:%M:%S")
    retry_before = (current - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")
    with db_lock, closing(db()) as c:
        rows = c.execute(
            "SELECT q.id,q.user_id,t.title,t.due_text,s.disable_notification "
            "FROM hs_task_reminder_queue q JOIN hs_task_reminder_settings s ON s.id=q.setting_id "
            "JOIN hs_tasks t ON t.id=q.task_id WHERE q.sent_at='' AND q.remind_at<=? "
            "AND t.is_done=0 AND (q.last_attempt_at='' OR q.last_attempt_at<=?) "
            "ORDER BY q.remind_at LIMIT 25", (now_text, retry_before)
        ).fetchall()
        for rid, *_ in rows:
            c.execute("UPDATE hs_task_reminder_queue SET last_attempt_at=?,attempts=attempts+1 WHERE id=? AND sent_at=''", (now_text, rid))
        c.commit()
    for rid, uid, title, due_text, silent in rows:
        msg = f"⏰ تذكير من قائمة المهام\n\n📌 المهمة: {title}\n📅 الموعد: {str(due_text)[:16]}\n\nحان وقت التذكير الذي ضبطته."
        try:
            bot.send_message(uid, msg, disable_notification=bool(silent))
        except Exception as exc:
            admin_control.log_error("task_reminder_send", exc)
            continue
        with db_lock, closing(db()) as c:
            c.execute("UPDATE hs_task_reminder_queue SET sent_at=? WHERE id=? AND sent_at=''", (now_text, rid))
            c.commit()


def reminder_loop():
    print("Custom task reminders enabled (Asia/Baghdad).")
    while True:
        try:
            sync_custom_task_reminders()
            send_pending_custom_reminders()
        except Exception as exc:
            admin_control.log_error("reminder_worker", exc)
        time_module.sleep(30)


def show(chat_id, text, kb=None, uid=None, parse_mode=None):
    uid = uid or chat_id
    with ui_lock:
        mid = panel_ids.get(uid)
        if mid:
            try:
                bot.edit_message_text(text, chat_id, mid, reply_markup=kb,
                                      parse_mode=parse_mode, disable_web_page_preview=True)
                return mid
            except Exception as e:
                if "message is not modified" in str(e).lower():
                    return mid
                if "message to edit not found" not in str(e).lower() and "can't be edited" not in str(e).lower():
                    admin_control.log_error("panel_edit", e)
        msg = bot.send_message(chat_id, text, reply_markup=kb,
                               parse_mode=parse_mode, disable_web_page_preview=True)
        panel_ids[uid] = msg.message_id
        return msg.message_id

def show_rich(chat_id, rich_message, kb=None, uid=None):
    """Create or update the user's single task-panel message as a native Rich Message."""
    uid = uid or chat_id
    with ui_lock:
        mid = panel_ids.get(uid)
        if mid:
            try:
                bot.edit_message_text(
                    chat_id=chat_id, message_id=mid,
                    reply_markup=kb, rich_message=rich_message,
                )
                return mid
            except Exception as e:
                message = str(e).lower()
                if "message is not modified" in message:
                    return mid
                if ("message to edit not found" not in message
                        and "can't be edited" not in message):
                    admin_control.log_error("rich_panel_edit", e)
                    raise
        msg = bot.send_rich_message(chat_id, rich_message, reply_markup=kb)
        panel_ids[uid] = msg.message_id
        return msg.message_id


def move_panel_to_bottom(chat_id, uid):
    """Recreate the active bot panel after a user's message so it becomes the newest chat message."""
    with ui_lock:
        mid = panel_ids.pop(uid, None)
        if mid:
            try:
                bot.delete_message(chat_id, mid)
            except Exception as exc:
                admin_control.log_error("panel_relocation", exc)


def home_kb():
    k = InlineKeyboardMarkup(row_width=2)
    rows = []
    if admin_control.get_setting("feature_tasks", "1") == "1":
        rows.append(InlineKeyboardButton(admin_control.get_setting("label_tasks", "📝 قائمة المهام"), callback_data="tasks"))
    if admin_control.get_setting("feature_calculator", "1") == "1":
        rows.append(InlineKeyboardButton(admin_control.get_setting("label_calculator", "🧮 الحاسبة العلمية"), web_app=WebAppInfo(url=CALCULATOR_URL)))
    if rows:
        k.row(*rows)
    if admin_control.get_setting("feature_uase", "1") == "1":
        k.add(InlineKeyboardButton(admin_control.get_setting("label_uase", "🎓 المنصة التعليمية"), web_app=WebAppInfo(url="https://aaa062066-dotcom-production.up.railway.app")))
    if admin_control.get_setting("feature_pdf", "1") == "1":
        k.add(InlineKeyboardButton(admin_control.get_setting("label_pdf", "📄 أدوات PDF"), callback_data="pdf:menu"))
    return k


def back():
    k = InlineKeyboardMarkup()
    k.add(InlineKeyboardButton("⬅️ الرئيسية", callback_data="home"))
    return k


def task_screen(chat, uid):
    view = task_views.get(uid, {"category": "all", "search": ""})
    today = baghdad_now().date()
    with db_lock, closing(db()) as c:
        all_rows = c.execute(
            "SELECT id,title,due_text,priority,is_done FROM hs_tasks WHERE user_id=? "
            "ORDER BY is_done, CASE WHEN due_text='' THEN 1 ELSE 0 END, due_text ASC, id DESC",
            (uid,),
        ).fetchall()
        left = sum(1 for row in all_rows if not row[4])
    rows = []
    search_term = (view.get("search") or "").strip().casefold()
    category = view.get("category", "all")
    for row in all_rows:
        tid, title, due, priority, done = row
        if search_term and search_term not in title.casefold():
            continue
        try:
            due_date = date.fromisoformat(due[:10]) if due else None
        except ValueError:
            due_date = None
        if category == "open" and done:
            continue
        if category == "done" and not done:
            continue
        if category == "overdue" and (done or not due_date or due_date >= today):
            continue
        if category == "today" and (done or due_date != today):
            continue
        if category == "upcoming" and (done or not due_date or due_date <= today):
            continue
        if category == "no_date" and (done or due_date is not None):
            continue
        if category == "no_priority" and int(priority or 0) > 0:
            continue
        if category.startswith("priority:") and int(priority or 0) != int(category.split(":")[1]):
            continue
        rows.append(row)
    total_filtered = len(rows)
    rows = rows[:20]

    header = [
        RichBlockTableCell(text="المهمة", align="right", valign="middle", is_header=True),
        RichBlockTableCell(text="التاريخ", align="center", valign="middle", is_header=True),
        RichBlockTableCell(text="الأهمية", align="center", valign="middle", is_header=True),
        RichBlockTableCell(text="الإجراءات", align="center", valign="middle", is_header=True),
    ]
    table_rows = [header]
    if rows:
        weekdays = ("الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد")
        for tid, title, due, priority, done in rows:
            clean_title = title.replace(chr(10), " ").replace(chr(13), " ").strip()
            task_name = ("✅\n" if done else "⏳\n") + clean_title
            overdue = False
            if due:
                try:
                    due_date = date.fromisoformat(due[:10])
                    overdue = not done and due_date < baghdad_now().date()
                    due_label = f"{weekdays[due_date.weekday()]}\n{due_date.strftime('%Y-%m-%d')}" + (f"\n{due[11:16]}" if len(due) >= 16 else "")
                    if overdue:
                        due_label = "🔴 متأخرة\n" + due_label
                except ValueError:
                    due_label = due[:16]
            else:
                due_label = "بلا موعد محدد"
            if overdue:
                task_name = "🚨\n" + task_name
            priority_label = "⚪" if int(priority or 0) <= 0 else "⭐" * min(5, int(priority))
            table_rows.append([
                RichBlockTableCell(text=task_name, align="right", valign="middle"),
                RichBlockTableCell(text=due_label, align="center", valign="middle"),
                RichBlockTableCell(text=priority_label, align="center", valign="middle"),
                RichBlockTableCell(
                    text=[
                        RichTextButton(button=RichMessageButton(
                            text="✓" if not done else "↩️", style="success",
                            callback_data=f"task_toggle:{tid}"
                        )),
                        RichTextButton(button=RichMessageButton(
                            text="✏️", style="primary", callback_data=f"task_edit:{tid}"
                        )),
                        RichTextButton(button=RichMessageButton(
                            text="⏭️", style="primary", callback_data=f"task_postpone:{tid}"
                        )),
                        RichTextButton(button=RichMessageButton(
                            text="🗑️", style="danger", callback_data=f"task_delete:{tid}"
                        )),
                    ],
                    align="center", valign="middle",
                ),
            ])
    else:
        table_rows.append([
            RichBlockTableCell(
                text="لا توجد مهام حالياً", align="center", valign="middle", colspan=4
            )
        ])

    rich_message = InputRichMessage(
        blocks=[
            InputRichBlockSectionHeading(text="📝 قائمة المهام", size=3),
            InputRichBlockParagraph(
                text=f"المهام غير المكتملة: {left} | المعروضة: {total_filtered}"
                + (f" | البحث: {view.get('search')}" if search_term else "")
                + (f" | التصنيف: {('⭐' * int(category.split(':')[1])) if category.startswith('priority:') else {'all':'الكل','open':'غير مكتملة','done':'مكتملة','overdue':'متأخرة','today':'اليوم','upcoming':'القادمة','no_date':'بلا موعد','no_priority':'بلا أهمية'}.get(category, 'الكل')}" if category != "all" else "")
            ),
            InputRichBlockTable(
                cells=table_rows, is_bordered=True, is_striped=True, is_compact=False
            ),
        ],
        is_rtl=True,
    )

    k = InlineKeyboardMarkup(row_width=2)
    k.row(
        InlineKeyboardButton("➕ إضافة مهمة", callback_data="task_add"),
        InlineKeyboardButton("🔄 تحديث", callback_data="tasks"),
    )
    k.row(
        InlineKeyboardButton("📊 الإحصائيات", callback_data="task_stats"),
        InlineKeyboardButton("🔎 البحث", callback_data="task_search"),
    )
    k.row(
        InlineKeyboardButton("🏷️ التصنيفات", callback_data="task_categories"),
        InlineKeyboardButton("⬅️ الرئيسية", callback_data="home"),
    )
    if search_term or category != "all":
        k.add(InlineKeyboardButton("✖️ مسح البحث والتصنيف", callback_data="task_view_clear"))
    show_rich(chat, rich_message, k, uid)


def add_task_prompt(chat, uid):
    states[uid] = "task_add"
    show(chat, "➕ أرسل المهمة بالطريقة التي تناسبك، بدون تنسيق إلزامي.\n\n"
               "أمثلة:\n"
               "فاينل ديناميك الطيران 2027-1-7 5\n"
               "فاينل ديناميك الطيران 7-1 5\n"
               "مراجعة المحاضرة / 7-1 / 4\n"
               "قراءة المحاضرة\n\n"
               "التاريخ اختياري، والأهمية من 1 إلى 5 واختيارية. إذا لم تكتبها فستكون ⚪ بلا أهمية. "
               "إذا لم تكتب السنة، سيختار البوت أقرب تاريخ قادم.\n\n"
               "بعد الحفظ يمكنك ضبط تذكير واحد أو أكثر، صامت أو بإشعار عادي.", back(), uid)


def parse_duration_minutes(raw_text):
    value = (raw_text or "").strip().translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    match = re.search(r"(\d+)\s*(دقيقة|دقائق|دقيقه|دقايق|minute|minutes|min|ساعة|ساعات|ساعه|hour|hours|hr|يوم|أيام|ايام|day|days|أسبوع|اسبوع|أسابيع|اسابيع|week|weeks|شهر|أشهر|اشهر|month|months|سنة|سنوات|year|years)", value, re.IGNORECASE)
    if not match or int(match.group(1)) < 1:
        raise ValueError("اكتب مدة صحيحة، مثل 15 دقيقة أو 2 ساعة أو 3 أيام.")
    unit = match.group(2).lower()
    factors = {
        "دقيقة":1,"دقائق":1,"دقيقه":1,"دقايق":1,"minute":1,"minutes":1,"min":1,
        "ساعة":60,"ساعات":60,"ساعه":60,"hour":60,"hours":60,"hr":60,
        "يوم":1440,"أيام":1440,"ايام":1440,"day":1440,"days":1440,
        "أسبوع":10080,"اسبوع":10080,"أسابيع":10080,"اسابيع":10080,"week":10080,"weeks":10080,
        "شهر":43200,"أشهر":43200,"اشهر":43200,"month":43200,"months":43200,
        "سنة":525600,"سنوات":525600,"year":525600,"years":525600,
    }
    return int(match.group(1)) * factors[unit]


def parse_duration_minutes(raw_text):
    value = (raw_text or "").strip().translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    match = re.search(r"(\d+)?\s*(دقيقة|دقائق|دقيقه|دقايق|minute|minutes|min|ساعة|ساعات|ساعه|hour|hours|hr|يوم|أيام|ايام|day|days|أسبوع|اسبوع|أسابيع|اسابيع|week|weeks|شهر|أشهر|اشهر|month|months|سنة|سنوات|year|years)", value, re.IGNORECASE)
    if not match or int(match.group(1) or 1) < 1:
        raise ValueError("اكتب مدة صحيحة، مثل 15 دقيقة أو 2 ساعة أو 3 أيام.")
    factors = {
        "دقيقة":1,"دقائق":1,"دقيقه":1,"دقايق":1,"minute":1,"minutes":1,"min":1,
        "ساعة":60,"ساعات":60,"ساعه":60,"hour":60,"hours":60,"hr":60,
        "يوم":1440,"أيام":1440,"ايام":1440,"day":1440,"days":1440,
        "أسبوع":10080,"اسبوع":10080,"أسابيع":10080,"اسابيع":10080,"week":10080,"weeks":10080,
        "شهر":43200,"أشهر":43200,"اشهر":43200,"month":43200,"months":43200,
        "سنة":525600,"سنوات":525600,"year":525600,"years":525600,
    }
    return int(match.group(1) or 1) * factors[match.group(2).lower()]


def reminder_menu(chat, uid, task_id):
    with db_lock, closing(db()) as c:
        task = c.execute("SELECT title,due_text,is_done FROM hs_tasks WHERE id=? AND user_id=?", (task_id, uid)).fetchone()
        settings = c.execute("SELECT id,offset_minutes,disable_notification FROM hs_task_reminder_settings WHERE task_id=? AND user_id=? ORDER BY offset_minutes", (task_id, uid)).fetchall()
    if not task:
        show(chat, "لم أجد هذه المهمة.", back(), uid)
        return
    title, due_text, done = task
    k = InlineKeyboardMarkup(row_width=1)
    for sid, offset, silent in settings:
        k.add(InlineKeyboardButton(f"🗑️ حذف تذكير قبل {offset} دقيقة ({'صامت' if silent else 'عادي'})", callback_data=f"task_reminder_del:{task_id}:{sid}"))
    if not settings:
        k.add(InlineKeyboardButton("لا توجد تذكيرات مضبوطة", callback_data=f"task_reminder_menu:{task_id}"))
    if due_text and not done:
        k.add(InlineKeyboardButton("➕ إضافة تذكير", callback_data=f"task_reminder_add:{task_id}"))
    k.add(InlineKeyboardButton("⬅️ العودة إلى المهام", callback_data="tasks"))
    show(chat, f"🔔 تذكيرات المهمة\n\n{title}\nالموعد: {due_text or 'بلا موعد'}\n\n"
               "هذه التذكيرات تُرسل قبل موعد المهمة، وليست في وقت مستقل عنه.\n"
               "مثال: إذا كان موعد المهمة 09:00 واخترت (ساعة واحدة)، فسيصلك التذكير 08:00.\n\n"
               "يمكنك إضافة أكثر من تذكير: قبل الموعد بـ 10 دقائق، أو ساعة، أو يوم، وغيرها.\n"
               "اكتب المدة التي تريد أن يسبق بها التذكير موعد المهمة، وأضف كلمة (صامت) لكتم إشعار Telegram.\n"
               "إذا لم تحدد ساعة للموعد، فسيكون الموعد 09:00 صباحاً بتوقيت بغداد.", k, uid)


ARABIC_MONTHS = {
    "يناير":1,"كانون الثاني":1,"فبراير":2,"شباط":2,"مارس":3,"آذار":3,"اذار":3,
    "ابريل":4,"أبريل":4,"نيسان":4,"مايو":5,"أيار":5,"ايار":5,"يونيو":6,"حزيران":6,
    "يوليو":7,"تموز":7,"أغسطس":8,"اغسطس":8,"آب":8,"اب":8,"سبتمبر":9,"أيلول":9,"ايلول":9,
    "أكتوبر":10,"اكتوبر":10,"تشرين الأول":10,"تشرين الاول":10,"نوفمبر":11,
    "تشرين الثاني":11,"ديسمبر":12,"كانون الأول":12,"كانون الاول":12,
    "january":1,"february":2,"march":3,"april":4,"may":5,"june":6,
    "july":7,"august":8,"september":9,"october":10,"november":11,"december":12,
}


def next_task_date(day, month, year=None):
    today = baghdad_now().date()
    if year:
        return date(int(year), int(month), int(day))
    candidate = date(today.year, int(month), int(day))
    return date(today.year + 1, int(month), int(day)) if candidate < today else candidate


def parse_task_details(raw_text):
    value = (raw_text or "").strip()
    value = value.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    value = value.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789"))
    due = ""
    span = None
    parsed = None

    # Month names: 7 يناير, 7 من يناير, يناير 7, or a month alone (day 1).
    names = sorted(ARABIC_MONTHS, key=len, reverse=True)
    alt = "|".join(re.escape(x) for x in names)
    m = re.search(
        rf"(?<!\w)(?:(\d{{1,2}})\s*(?:من\s+)?({alt})|({alt})\s*(\d{{1,2}})?)(?:\s+(\d{{4}}))?(?!\w)",
        value, re.IGNORECASE,
    )
    if m:
        day = int(m.group(1) or m.group(4) or 1)
        month_name = m.group(2) or m.group(3)
        month = ARABIC_MONTHS[month_name.lower()]
        parsed = next_task_date(day, month, m.group(5))
        span = m.span()
    else:
        # Ordinal words in explicit date phrases.
        ordinal_words = {"الأول":"1","الاول":"1","الواحد":"1","واحد":"1",
                         "الثاني":"2","الثانية":"2","الثالث":"3","الثالثة":"3",
                         "الرابع":"4","الخامس":"5"}
        for word, digit in ordinal_words.items():
            value = re.sub(r"((?:اليوم|يوم|الشهر|شهر)\s*(?:رقم\s*)?)" + re.escape(word) + r"(?=\s|$)", lambda m: m.group(1) + digit, value)
        verbal = re.search(
            r"(?:(?:اليوم|يوم)\s*(?:رقم\s*)?(\d{1,2})\s*(?:الشهر|شهر)\s*(?:رقم\s*)?(\d{1,2})|(?:الشهر|شهر)\s*(?:رقم\s*)?(\d{1,2}))(?:\s*(?:لسنة|سنة)\s*(\d{4}))?",
            value,
        )
        numeric = re.search(
            r"(?<!\d)(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?!\d)|(?<!\d)(\d{1,2})[-/](\d{1,2})(?:[-/](\d{4}))?(?!\d)",
            value,
        )
        if verbal:
            if verbal.group(3):
                parsed = next_task_date(1, int(verbal.group(3)), verbal.group(4))
            else:
                parsed = next_task_date(int(verbal.group(1)), int(verbal.group(2)), verbal.group(4))
            span = verbal.span()
        elif numeric:
            if numeric.group(1):
                parsed = date(int(numeric.group(1)), int(numeric.group(2)), int(numeric.group(3)))
            else:
                parsed = next_task_date(int(numeric.group(4)), int(numeric.group(5)), numeric.group(6))
            span = numeric.span()

    if span:
        value = value[:span[0]] + " " + value[span[1]:]

    time_match = re.search(r"(?:الساعة\s*)?([01]?\d|2[0-3]):([0-5]\d)", value) if parsed else None
    due_time = None
    if time_match:
        due_time = time(int(time_match.group(1)), int(time_match.group(2)))
        value = value[:time_match.start()] + " " + value[time_match.end():]
    if parsed:
        due = parsed.isoformat() + ((" " + due_time.strftime("%H:%M")) if due_time else "")

    # A trailing number is treated as importance only when a date or explicit separator/label exists.
    priority_match = re.search(r"(?:الأهمية|اهمية|priority)\s*[:=]?\s*([1-5])|⭐{1,5}", value, re.IGNORECASE)
    if not priority_match and parsed:
        priority_match = re.search(r"(?:[/|،,;]\s*|\s+)([1-5])\s*$", value)
    priority = None
    if priority_match:
        token = priority_match.group(0)
        priority = token.count("⭐") if "⭐" in token else int(re.search(r"[1-5]", token).group(0))
        value = value[:priority_match.start()] + " " + value[priority_match.end():]

    title = re.sub(r"[/|،,;]+", " ", value)
    title = re.sub(r"\s+", " ", title).strip(" -_،,;:")
    if not title:
        raise ValueError("اسم المهمة مطلوب.")
    return title[:160], due, priority




@bot.message_handler(commands=["admin"])
def admin_command(m):
    if m.chat.type == "private" and m.from_user:
        admin_control.open_panel(m.chat.id, m.from_user.id)


@bot.message_handler(commands=["start","menu"])
def start(m):
    if m.chat.type=="private":
        uid=m.from_user.id
        admin_control.touch_user(m.from_user)
        with sqlite3.connect(DB_PATH, timeout=20) as _c:
            _blocked = _c.execute("SELECT is_blocked FROM hs_users WHERE user_id=?", (uid,)).fetchone()
        if _blocked and _blocked[0] and not admin_control.is_admin(uid):
            show(m.chat.id, "🚫 تم تقييد استخدامك لهذا البوت.", None, uid)
            return
        if admin_control.get_setting("maintenance_mode", "0") == "1" and not admin_control.is_admin(uid):
            show(m.chat.id, admin_control.get_setting("maintenance_message", "🛠 البوت في وضع الصيانة حالياً."), None, uid)
            return
        move_panel_to_bottom(m.chat.id, uid)
        payload=""
        parts=(m.text or "").split(maxsplit=1)
        if len(parts)>1:
            payload=parts[1].strip()
        if payload.startswith("uaseupload_"):
            token=payload[len("uaseupload_"):]
            if not token or not re.fullmatch(r"[A-Za-z0-9_-]{20,100}",token):
                states.pop(uid,None)
                show(m.chat.id,"رابط رفع الملف غير صالح. ارجع إلى المنصة واضغط «إضافة من تيليجرام» مجدداً.",home_kb(),uid)
                return
            states[uid]="uase_upload:"+token
            uase_upload_counts[uid]=0
            show(m.chat.id,"📎 جلسة إضافة ملفات إلى منصة UASE\n\nأرسل الملفات واحداً تلو الآخر، ويمكنك إرسال أكثر من ملف في الجلسة نفسها.\nسيُضاف كل ملف مباشرةً إلى المادة أو المختبر المحدد مع الحفاظ على ترتيب الإرسال.\n\n⏳ صلاحية الجلسة 10 دقائق. بعد الانتهاء اضغط «إنهاء الإضافة».",InlineKeyboardMarkup().add(InlineKeyboardButton("إلغاء",callback_data="uase_upload_cancel")),uid)
            return
        states.pop(uid,None)
        welcome = admin_control.get_setting("welcome_text", HOME_TEXT)
        k = home_kb()
        if admin_control.is_admin(uid):
            k.add(InlineKeyboardButton("🛡 لوحة الإدارة", callback_data="adm:home"))
        show(m.chat.id,welcome,k,uid)


def _uase_upload_keyboard(uid):
    keyboard = InlineKeyboardMarkup(row_width=1)
    if uase_upload_counts.get(uid, 0) > 0:
        keyboard.add(InlineKeyboardButton("✅ إنهاء الإضافة", callback_data="uase_upload_finish"))
    keyboard.add(InlineKeyboardButton("إلغاء", callback_data="uase_upload_cancel"))
    return keyboard


def _telegram_upload_file(m, file_id, filename, mime_type, file_size=None):
    uid=m.from_user.id
    state=states.get(uid,"")
    if not state.startswith("uase_upload:"):
        return False
    move_panel_to_bottom(m.chat.id, uid)
    token=state.split(":",1)[1]
    if not UASE_BRIDGE_SECRET:
        show(m.chat.id,"تعذر إكمال الرفع: إعداد UASE_BRIDGE_SECRET غير موجود في إعدادات البوت.",home_kb(),uid)
        states.pop(uid,None)
        return True
    # Telegram's hosted Bot API cannot download files larger than 20 MB.
    # Keep the upload session active and direct the user to the platform's
    # existing direct-from-device upload, which supports files up to 30 MB.
    if file_size and file_size > 20*1024*1024:
        size_mb=file_size/(1024*1024)
        show(
            m.chat.id,
            f"⚠️ حجم الملف ({size_mb:.1f} MB) أكبر من حد تنزيل البوت عبر تيليجرام (20 MB).\n\n"
            "لم يتم إلغاء جلسة الرفع. ارجع إلى منصة UASE واستخدم زر «📱 إضافة من الهاتف» "
            "واختر الملف بعد حفظه على جهازك. هذا المسار يدعم حتى 30 MB.\n\n"
            "يمكنك العودة إلى هذه المحادثة بعد الرفع وإنهاء الجلسة كالمعتاد.",
            _uase_upload_keyboard(uid),
            uid,
        )
        return True
    try:
        tg_file=bot.get_file(file_id)
        data=bot.download_file(tg_file.file_path)
        if not data:
            raise ValueError("لم يتمكن البوت من تنزيل الملف من تيليجرام.")
        if len(data)>30*1024*1024:
            raise ValueError("حجم الملف أكبر من الحد المسموح (30 MB).")
        response=requests.post(
            UASE_UPLOAD_API_URL+"/api/telegram-upload/complete",
            data={"token":token,"admin_id":str(uid)},
            files={"file":(filename, data, mime_type or "application/octet-stream")},
            headers={"X-UASE-Bridge-Secret":UASE_BRIDGE_SECRET},
            timeout=90,
        )
        try:
            result=response.json()
        except ValueError:
            result={}
        if not response.ok:
            detail=result.get("detail") or "رفضت المنصة الملف."
            raise ValueError(str(detail))
        uase_upload_counts[uid]=uase_upload_counts.get(uid,0)+1
        count=uase_upload_counts[uid]
        show(m.chat.id,f"✅ تمت إضافة الملف بنجاح.\n\n📎 عدد الملفات المضافة في هذه الجلسة: {count}\nأرسل الملف التالي، أو اضغط «إنهاء الإضافة» عند الاكتمال.",_uase_upload_keyboard(uid),uid)
    except Exception as exc:
        admin_control.log_error("uase_upload", exc)
        show(m.chat.id,"تعذر رفع الملف: "+str(exc)+"\n\nيمكنك إعادة إرسال الملف خلال صلاحية الجلسة. إذا أضفت ملفات بالفعل، يمكنك إنهاء الجلسة بالزر أدناه.",_uase_upload_keyboard(uid),uid)
    return True


@bot.message_handler(content_types=["document"])
def uase_upload_document(m):
    if m.chat.type=="private" and m.from_user and admin_control.user_restricted(m.from_user.id):
        return
    if m.chat.type=="private" and m.from_user and states.get(m.from_user.id,"").startswith("uase_upload:"):
        doc=m.document
        _telegram_upload_file(m,doc.file_id,doc.file_name or "telegram_file",doc.mime_type or "application/octet-stream",doc.file_size)
        return
    if pdf_tools.handle_upload(m):
        return


@bot.message_handler(content_types=["photo"])
def uase_upload_photo(m):
    if m.chat.type=="private" and m.from_user and admin_control.user_restricted(m.from_user.id):
        return
    if m.chat.type=="private" and m.from_user and states.get(m.from_user.id,"").startswith("uase_upload:"):
        photo=m.photo[-1]
        _telegram_upload_file(m,photo.file_id,"telegram_photo.jpg","image/jpeg",photo.file_size)
        return
    if pdf_tools.handle_upload(m):
        return


@bot.message_handler(content_types=["video"])
def uase_upload_video(m):
    if m.chat.type=="private" and m.from_user and admin_control.user_restricted(m.from_user.id):
        return
    if m.chat.type=="private" and m.from_user and states.get(m.from_user.id,"").startswith("uase_upload:"):
        video=m.video
        _telegram_upload_file(m,video.file_id,video.file_name or "telegram_video.mp4",video.mime_type or "video/mp4",video.file_size)


@bot.message_handler(content_types=["animation"])
def uase_upload_animation(m):
    if m.chat.type=="private" and m.from_user and admin_control.user_restricted(m.from_user.id):
        return
    if m.chat.type=="private" and m.from_user and states.get(m.from_user.id,"").startswith("uase_upload:"):
        animation=m.animation
        _telegram_upload_file(m,animation.file_id,animation.file_name or "telegram_animation.mp4",animation.mime_type or "video/mp4",animation.file_size)


@bot.callback_query_handler(func=lambda q:True)
def callbacks(q):
    uid,chat,data=q.from_user.id,q.message.chat.id,q.data or ""
    try: bot.answer_callback_query(q.id)
    except Exception: pass
    if data.startswith("adm:"):
        admin_control.handle_admin_callback(q)
        return
    if not admin_control.is_admin(uid):
        with sqlite3.connect(DB_PATH, timeout=20) as _c:
            _blocked = _c.execute("SELECT is_blocked FROM hs_users WHERE user_id=?", (uid,)).fetchone()
        if _blocked and _blocked[0]:
            show(chat, "🚫 تم تقييد استخدامك لهذا البوت.", None, uid)
            return
        if admin_control.get_setting("maintenance_mode", "0") == "1":
            show(chat, admin_control.get_setting("maintenance_message", "🛠 البوت في وضع الصيانة حالياً."), None, uid)
            return
    if (data == "tasks" or data.startswith("task_")) and admin_control.get_setting("feature_tasks", "1") != "1":
        show(chat, "مدير المهام متوقف مؤقتاً من الإدارة.", home_kb(), uid)
        return
    if data.startswith("pdf:") and admin_control.get_setting("feature_pdf", "1") != "1":
        show(chat, "أدوات PDF متوقفة مؤقتاً من الإدارة.", home_kb(), uid)
        return
    if pdf_tools.handle_callback(q):
        return
    if data=="uase_upload_finish":
        state=states.get(uid,"")
        if not state.startswith("uase_upload:"):
            show(chat,HOME_TEXT,home_kb(),uid)
            return
        if not UASE_BRIDGE_SECRET:
            show(chat,"تعذر إنهاء الجلسة: إعداد UASE_BRIDGE_SECRET غير موجود في إعدادات البوت.",_uase_upload_keyboard(uid),uid)
            return
        token=state.split(":",1)[1]
        try:
            response=requests.post(
                UASE_UPLOAD_API_URL+"/api/telegram-upload/finish",
                data={"token":token,"admin_id":str(uid)},
                headers={"X-UASE-Bridge-Secret":UASE_BRIDGE_SECRET},
                timeout=20,
            )
            try:
                result=response.json()
            except ValueError:
                result={}
            if not response.ok:
                raise ValueError(str(result.get("detail") or "تعذر إنهاء جلسة الرفع."))
            count=uase_upload_counts.get(uid,0)
            states.pop(uid,None)
            uase_upload_counts.pop(uid,None)
            show(chat,f"🎉 انتهت جلسة الإضافة بنجاح.\n\n✅ إجمالي الملفات المضافة: {count}\nارجع إلى منصة UASE وحدّث قائمة الملفات.",home_kb(),uid)
        except Exception as exc:
            admin_control.log_error("uase_upload_finish", exc)
            show(chat,"تعذر إنهاء الجلسة: "+str(exc),_uase_upload_keyboard(uid),uid)
    elif data=="uase_upload_cancel":
        states.pop(uid,None)
        uase_upload_counts.pop(uid,None)
        show(chat,HOME_TEXT,home_kb(),uid)
    elif data=="home":
        states.pop(uid,None)
        _home = home_kb()
        if admin_control.is_admin(uid):
            _home.add(InlineKeyboardButton("🛡 لوحة الإدارة", callback_data="adm:home"))
        show(chat,admin_control.get_setting("welcome_text",HOME_TEXT),_home,uid)
    elif data=="tasks": states.pop(uid,None); task_screen(chat,uid)
    elif data == "task_stats":
        with db_lock, closing(db()) as c:
            stats_rows = c.execute(
                "SELECT due_text,is_done,priority FROM hs_tasks WHERE user_id=?", (uid,)
            ).fetchall()
        today = baghdad_now().date()
        total = len(stats_rows)
        completed = sum(1 for _, done, _ in stats_rows if done)
        pending = total - completed
        overdue = today_count = upcoming = no_date = 0
        importance_counts = {level: 0 for level in range(6)}
        for due_text, done, priority in stats_rows:
            importance_counts[max(0, min(5, int(priority or 0)))] += 1
            if done:
                continue
            try:
                due_date = date.fromisoformat(due_text[:10]) if due_text else None
            except ValueError:
                due_date = None
            if due_date is None:
                no_date += 1
            elif due_date < today:
                overdue += 1
            elif due_date == today:
                today_count += 1
            else:
                upcoming += 1
        rate = (completed / total * 100) if total else 0
        def percent(value):
            return (value / total * 100) if total else 0

        def progress_bar(value, maximum, width=10):
            filled = round((value / maximum) * width) if maximum else 0
            filled = max(0, min(width, filled))
            return "█" * filled + "░" * (width - filled)

        k = InlineKeyboardMarkup(row_width=2)
        k.row(
            InlineKeyboardButton("🚨 المتأخرة", callback_data="task_filter:overdue"),
            InlineKeyboardButton("⏳ غير المكتملة", callback_data="task_filter:open"),
        )
        k.add(InlineKeyboardButton("📝 العودة إلى المهام", callback_data="tasks"))

        completion_bar = progress_bar(completed, total)
        priority_lines = []
        priority_labels = {
            5: "⭐⭐⭐⭐⭐",
            4: "⭐⭐⭐⭐",
            3: "⭐⭐⭐",
            2: "⭐⭐",
            1: "⭐",
            0: "⚪ بلا أهمية",
        }
        for level in range(5, -1, -1):
            count = importance_counts[level]
            priority_lines.append(
                f"{priority_labels[level]}  <code>{count:>3}</code>  "
                f"<code>{progress_bar(count, total, 8)}</code>  "
                f"<code>{percent(count):4.1f}%</code>"
            )

        updated_at = datetime.now(reminder_timezone()).strftime("%Y-%m-%d  %H:%M")
        stats_message = (
            "<b>📊 تقرير المهام الشخصي</b>\n"
            "<code>━━━━━━━━━━━━━━━━━━━━</code>\n"
            f"🗂 <b>إجمالي المهام</b>  <code>{total}</code>\n"
            "\n"
            "<b>01 | ملخص الإنجاز</b>\n"
            f"🟢 مكتملة       <code>{completed:>3}</code>  <code>{percent(completed):4.1f}%</code>\n"
            f"🟡 غير مكتملة   <code>{pending:>3}</code>  <code>{percent(pending):4.1f}%</code>\n"
            f"<code>{completion_bar}  {rate:.1f}%</code>\n"
            "\n"
            "<b>02 | حالة المواعيد</b>\n"
            f"🚨 متأخرة       <code>{overdue:>3}</code>\n"
            f"📅 موعدها اليوم <code>{today_count:>3}</code>\n"
            f"🗓 قادمة        <code>{upcoming:>3}</code>\n"
            f"📭 بلا موعد     <code>{no_date:>3}</code>\n"
            "\n"
            "<b>03 | توزيع الأهمية</b>\n"
            "<i>الأعداد والنسب محسوبة من إجمالي المهام</i>\n"
            + "\n".join(priority_lines)
            + "\n\n"
            "<code>━━━━━━━━━━━━━━━━━━━━</code>\n"
            f"🕒 <i>آخر تحديث: {updated_at} (بغداد)</i>"
        )
        show(chat, stats_message, k, uid, parse_mode="HTML")
    elif data.startswith("task_reminder_menu:"):
        reminder_menu(chat, uid, int(data.split(":", 1)[1]))
    elif data.startswith("task_reminder_add:"):
        tid = int(data.split(":", 1)[1])
        states[uid] = f"task_reminder_add:{tid}"
        show(chat, "🔔 كم تريد أن يصلك التذكير قبل موعد المهمة؟\nأرسل المدة التي تسبق الموعد، مثل: 15 دقيقة أو ساعتين أو يوم.\nمثال: إذا كان الموعد 09:00 واخترت ساعة، فسيصلك التذكير 08:00.\nأضف كلمة (صامت) لكتم الإشعار، ويمكنك إضافة عدة تذكيرات.", back(), uid)
    elif data.startswith("task_reminder_del:"):
        _, raw_tid, raw_sid = data.split(":")
        tid, sid = int(raw_tid), int(raw_sid)
        with db_lock, closing(db()) as c:
            c.execute("DELETE FROM hs_task_reminder_queue WHERE setting_id=? AND task_id=? AND user_id=?", (sid, tid, uid))
            c.execute("DELETE FROM hs_task_reminder_settings WHERE id=? AND task_id=? AND user_id=?", (sid, tid, uid))
            c.commit()
        reminder_menu(chat, uid, tid)
    elif data == "task_search":
        states[uid] = "task_search"
        show(chat, "🔎 أرسل كلمة أو جزءاً من اسم المهمة للبحث.\n\n"
                   "سيبحث البوت في جميع مهامك، وليس في المهام الظاهرة حالياً فقط.",
             back(), uid)
    elif data == "task_categories":
        k = InlineKeyboardMarkup(row_width=2)
        k.row(
            InlineKeyboardButton("📋 الكل", callback_data="task_filter:all"),
            InlineKeyboardButton("⏳ غير المكتملة", callback_data="task_filter:open"),
        )
        k.row(
            InlineKeyboardButton("✅ المكتملة", callback_data="task_filter:done"),
            InlineKeyboardButton("🚨 المتأخرة", callback_data="task_filter:overdue"),
        )
        k.row(
            InlineKeyboardButton("📅 اليوم", callback_data="task_filter:today"),
            InlineKeyboardButton("🗓️ القادمة", callback_data="task_filter:upcoming"),
        )
        k.add(InlineKeyboardButton("📭 بلا موعد", callback_data="task_filter:no_date"))
        k.add(InlineKeyboardButton("⭐ حسب الأهمية", callback_data="task_priority_menu"))
        k.add(InlineKeyboardButton("⚪ بلا أهمية", callback_data="task_filter:no_priority"))
        k.add(InlineKeyboardButton("⬅️ العودة إلى المهام", callback_data="tasks"))
        show(chat, "🏷️ تصنيفات المهام\nالتصنيفات التسعة: سبعة أساسية، حسب الأهمية، وبلا أهمية.", k, uid)
    elif data == "task_priority_menu":
        k = InlineKeyboardMarkup(row_width=2)
        for level in range(5, 0, -1):
            k.add(InlineKeyboardButton("⭐" * level, callback_data=f"task_filter:priority:{level}"))
        k.add(InlineKeyboardButton("⬅️ التصنيفات", callback_data="task_categories"))
        show(chat, "⭐ اختر مستوى الأهمية لعرض جميع المهام التي تحمله:", k, uid)
    elif data.startswith("task_filter:"):
        category = data.split(":", 1)[1]
        allowed = {"all", "open", "done", "overdue", "today", "upcoming", "no_date", "no_priority"}
        if category in allowed or (category.startswith("priority:") and category.split(":")[-1] in {"1","2","3","4","5"}):
            task_views[uid] = {"category": category, "search": ""}
        task_screen(chat, uid)
    elif data == "task_view_clear":
        task_views[uid] = {"category": "all", "search": ""}
        task_screen(chat, uid)
    elif data=="task_add": add_task_prompt(chat,uid)
    elif data.startswith("task_edit:"):
        tid = int(data.split(":", 1)[1])
        with db_lock, closing(db()) as c:
            task = c.execute(
                "SELECT title,due_text,priority FROM hs_tasks WHERE id=? AND user_id=?",
                (tid, uid),
            ).fetchone()
        if not task:
            states.pop(uid, None)
            show(chat, "لم أجد هذه المهمة. ربما حُذفت بالفعل.", back(), uid)
            return
        states.pop(uid, None)
        title, due, priority = task
        k = InlineKeyboardMarkup(row_width=2)
        k.row(InlineKeyboardButton("✏️ تعديل الاسم", callback_data=f"task_edit_field:{tid}:title"),
              InlineKeyboardButton("📅 تعديل الموعد", callback_data=f"task_edit_field:{tid}:date"))
        k.row(InlineKeyboardButton("⭐ تعديل الأهمية", callback_data=f"task_edit_field:{tid}:priority"),
              InlineKeyboardButton("🔔 التذكيرات", callback_data=f"task_reminder_menu:{tid}"))
        k.add(InlineKeyboardButton("⬅️ العودة إلى المهام", callback_data="tasks"))
        show(chat, f"✏️ تعديل المهمة\n\n{title}\nالموعد: {due or 'بلا موعد'}\nالأهمية: {'⚪ بلا أهمية' if int(priority or 0)==0 else str(priority)+' نجوم'}\n\nاختر الحقل الذي تريد تعديله. ستبقى الحقول الأخرى كما هي.", k, uid)
    elif data.startswith("task_edit_field:"):
        _, raw_tid, field = data.split(":")
        tid = int(raw_tid)
        if field not in {"title","date","priority"}:
            show(chat, "حقل غير صالح.", back(), uid)
            return
        states[uid] = f"task_edit_field:{tid}:{field}"
        prompts = {"title":"أرسل الاسم الجديد فقط.", "date":"أرسل الموعد مثل 7 يناير أو 2027-01-07، أو اكتب بلا موعد.", "priority":"أرسل رقماً من 1 إلى 5، أو 0 لتصبح ⚪ بلا أهمية."}
        show(chat, prompts[field], back(), uid)
    elif data.startswith("task_postpone:"):
        tid = int(data.split(":", 1)[1])
        with db_lock, closing(db()) as c:
            task = c.execute("SELECT due_text,is_done FROM hs_tasks WHERE id=? AND user_id=?", (tid, uid)).fetchone()
        if not task:
            show(chat, "لم أجد هذه المهمة.", back(), uid)
        elif task[1]:
            show(chat, "هذه المهمة مكتملة بالفعل، لا يمكن تأجيلها.", back(), uid)
        elif not task[0]:
            show(chat, "لا يمكن تأجيل مهمة بلا موعد. أضف موعداً أولاً.", back(), uid)
        else:
            states[uid] = f"task_postpone_input:{tid}"
            show(chat, "⏭️ أرسل مدة التأجيل، من دقيقة واحدة فما فوق.\nأمثلة: 1 دقيقة، 15 دقيقة، 2 ساعة، 3 أيام، أسبوع، شهر، سنة.", back(), uid)
    elif data.startswith(("task_toggle:","task_delete:")):
        action,tid=data.split(":"); tid=int(tid)
        with db_lock,closing(db()) as c:
            if action=="task_delete":
                c.execute("DELETE FROM hs_task_reminder_queue WHERE task_id=? AND user_id=?", (tid, uid))
                c.execute("DELETE FROM hs_task_reminder_settings WHERE task_id=? AND user_id=?", (tid, uid))
                c.execute("DELETE FROM hs_task_reminders WHERE task_id=? AND user_id=?", (tid, uid))
                c.execute("DELETE FROM hs_tasks WHERE id=? AND user_id=?",(tid,uid))
            else:
                c.execute("UPDATE hs_tasks SET is_done=1-is_done WHERE id=? AND user_id=?",(tid,uid))
                c.execute("DELETE FROM hs_task_reminder_queue WHERE task_id=? AND user_id=?", (tid, uid))
            c.commit()
        task_screen(chat,uid)
    else: show(chat,HOME_TEXT,home_kb(),uid)


@bot.message_handler(content_types=["text"])
def text_messages(m):
    if m.chat.type!="private" or not m.from_user: return
    uid,txt=m.from_user.id,(m.text or "").strip()
    admin_control.touch_user(m.from_user)
    if admin_control.has_pending(uid):
        admin_control.handle_admin_text(m)
        return
    if not admin_control.is_admin(uid):
        with sqlite3.connect(DB_PATH, timeout=20) as _c:
            _blocked = _c.execute("SELECT is_blocked FROM hs_users WHERE user_id=?", (uid,)).fetchone()
        if _blocked and _blocked[0]:
            return
        if admin_control.get_setting("maintenance_mode", "0") == "1":
            show(m.chat.id, admin_control.get_setting("maintenance_message", "🛠 البوت في وضع الصيانة حالياً."), None, uid)
            return
    if txt.startswith("/"): return
    try: bot.delete_message(m.chat.id,m.message_id)
    except Exception: pass
    move_panel_to_bottom(m.chat.id, uid)
    if pdf_tools.handle_text(m):
        return
    state=states.get(uid)
    if state == "task_search":
        task_views[uid] = {"category": "all", "search": txt}
        states.pop(uid, None)
        task_screen(m.chat.id, uid)
    elif state=="task_add":
        try:
            task_title, due, stars = parse_task_details(txt)
        except ValueError as exc:
            show(m.chat.id, str(exc) or "لم أستطع تحديد اسم المهمة. أرسل اسم المهمة مرة أخرى.", back(), uid)
            return
        with db_lock,closing(db()) as c:
            c.execute("INSERT INTO hs_tasks(user_id,title,due_text,priority,is_done,created_at) VALUES(?,?,?,?,0,?)",
                      (uid,task_title,due[:40],int(stars or 0),now())); c.commit()
            task_id=c.execute("SELECT last_insert_rowid()").fetchone()[0]
            if due:
                c.execute("INSERT INTO hs_calendar(user_id,task_id,title,event_date,created_at) VALUES(?,?,?,?,?)",
                          (uid,task_id,task_title,due,now())); c.commit()
        states.pop(uid,None); reminder_menu(m.chat.id, uid, task_id)
    elif state and state.startswith("task_edit:"):
        try:
            task_id = int(state.split(":", 1)[1])
            task_title, due, stars = parse_task_details(txt)
        except (ValueError, TypeError) as exc:
            show(
                m.chat.id,
                str(exc) or "تعذر فهم تفاصيل المهمة. أرسلها مرة أخرى.",
                back(), uid,
            )
            return
        with db_lock, closing(db()) as c:
            owned = c.execute(
                "SELECT 1 FROM hs_tasks WHERE id=? AND user_id=?",
                (task_id, uid),
            ).fetchone()
            if not owned:
                states.pop(uid, None)
                show(m.chat.id, "لم أجد هذه المهمة. ربما حُذفت بالفعل.", back(), uid)
                return
            c.execute(
                "UPDATE hs_tasks SET title=?,due_text=?,priority=COALESCE(?,priority) "
                "WHERE id=? AND user_id=?",
                (task_title, due[:40], stars, task_id, uid),
            )
            c.execute(
                "DELETE FROM hs_calendar WHERE task_id=? AND user_id=?",
                (task_id, uid),
            )
            if due:
                c.execute(
                    "INSERT INTO hs_calendar(user_id,task_id,title,event_date,created_at) "
                    "VALUES(?,?,?,?,?)",
                    (uid, task_id, task_title, due, now()),
                )
            # Rebuild reminders using the edited title/date on the next worker cycle.
            c.execute("DELETE FROM hs_task_reminder_queue WHERE task_id=? AND user_id=?", (task_id, uid))
            c.execute("DELETE FROM hs_task_reminder_queue WHERE task_id=? AND user_id=?", (task_id, uid))
            c.execute(
                "DELETE FROM hs_task_reminders WHERE task_id=? AND user_id=?",
                (task_id, uid),
            )
            c.commit()
        states.pop(uid, None)
        task_screen(m.chat.id, uid)
    elif state and state.startswith("task_postpone_input:"):
        tid = int(state.split(":", 1)[1])
        try:
            minutes = parse_duration_minutes(txt)
            with db_lock, closing(db()) as c:
                task = c.execute("SELECT title,due_text,is_done FROM hs_tasks WHERE id=? AND user_id=?", (tid, uid)).fetchone()
                if not task or task[2] or not task[1]:
                    raise ValueError("تعذر تأجيل هذه المهمة.")
                title, old_due, _ = task
                old_dt = task_due_datetime(old_due)
                if not old_dt:
                    raise ValueError("موعد المهمة غير صالح.")
                old_dt = max(old_dt, datetime.now(reminder_timezone()))
                new_dt = old_dt + timedelta(minutes=minutes)
                new_due = new_dt.strftime("%Y-%m-%d %H:%M")
                c.execute("UPDATE hs_tasks SET due_text=? WHERE id=? AND user_id=?", (new_due, tid, uid))
                c.execute("DELETE FROM hs_calendar WHERE task_id=? AND user_id=?", (tid, uid))
                c.execute("INSERT INTO hs_calendar(user_id,task_id,title,event_date,created_at) VALUES(?,?,?,?,?)", (uid, tid, title, new_due, now()))
                c.execute("DELETE FROM hs_task_reminder_queue WHERE task_id=? AND user_id=?", (tid, uid))
                c.commit()
            states.pop(uid, None)
            task_screen(m.chat.id, uid)
        except (ValueError, TypeError, OverflowError) as exc:
            show(m.chat.id, str(exc), back(), uid)
            return
    elif state and state.startswith("task_edit_field:"):
        _, raw_tid, field = state.split(":")
        tid = int(raw_tid)
        try:
            with db_lock, closing(db()) as c:
                task = c.execute("SELECT title FROM hs_tasks WHERE id=? AND user_id=?", (tid, uid)).fetchone()
                if not task:
                    raise ValueError("لم أجد هذه المهمة.")
                title = task[0]
                if field == "title":
                    value = txt.strip()
                    if not value:
                        raise ValueError("اسم المهمة مطلوب.")
                    c.execute("UPDATE hs_tasks SET title=? WHERE id=? AND user_id=?", (value[:160], tid, uid))
                    c.execute("UPDATE hs_calendar SET title=? WHERE task_id=? AND user_id=?", (value[:160], tid, uid))
                elif field == "date":
                    if txt.strip().casefold() in {"بلا موعد","بدون موعد","لا يوجد","none","no date"}:
                        due = ""
                    else:
                        _, due, _ = parse_task_details("مهمة " + txt)
                        if not due:
                            raise ValueError("لم أتعرف على التاريخ.")
                    c.execute("UPDATE hs_tasks SET due_text=? WHERE id=? AND user_id=?", (due[:40], tid, uid))
                    c.execute("DELETE FROM hs_calendar WHERE task_id=? AND user_id=?", (tid, uid))
                    if due:
                        c.execute("INSERT INTO hs_calendar(user_id,task_id,title,event_date,created_at) VALUES(?,?,?,?,?)", (uid, tid, title, due, now()))
                    c.execute("DELETE FROM hs_task_reminder_queue WHERE task_id=? AND user_id=?", (tid, uid))
                elif field == "priority":
                    priority = 0 if txt.strip() in {"0","⚪","بلا أهمية","بدون أهمية"} else int(txt.strip())
                    if priority < 0 or priority > 5:
                        raise ValueError("الأهمية من 1 إلى 5، أو 0 لبلا أهمية.")
                    c.execute("UPDATE hs_tasks SET priority=? WHERE id=? AND user_id=?", (priority, tid, uid))
                c.commit()
            states.pop(uid, None)
            task_screen(m.chat.id, uid)
        except (ValueError, TypeError) as exc:
            show(m.chat.id, str(exc), back(), uid)
            return
    elif state and state.startswith("task_reminder_add:"):
        tid = int(state.split(":", 1)[1])
        try:
            offset = parse_duration_minutes(txt)
            silent = bool(re.search(r"صامت|silent", txt, re.IGNORECASE))
            with db_lock, closing(db()) as c:
                task = c.execute("SELECT due_text,is_done FROM hs_tasks WHERE id=? AND user_id=?", (tid, uid)).fetchone()
                if not task or not task[0] or task[1]:
                    raise ValueError("التذكير يحتاج مهمة غير مكتملة ولها موعد.")
                c.execute("INSERT INTO hs_task_reminder_settings(task_id,user_id,offset_minutes,disable_notification,created_at) VALUES(?,?,?,?,?)",
                          (tid, uid, offset, int(silent), now()))
                c.commit()
            states.pop(uid, None)
            reminder_menu(m.chat.id, uid, tid)
        except (ValueError, TypeError, OverflowError) as exc:
            show(m.chat.id, str(exc), back(), uid)
            return
    else:
        show(m.chat.id,HOME_TEXT,home_kb(),uid)


def clear_bot_command_menu():
    """Remove Telegram's command list/menu shortcut for the demo bot."""
    for language_code in (None, "ar", "en"):
        try:
            if language_code is None:
                bot.delete_my_commands()
            else:
                bot.delete_my_commands(language_code=language_code)
        except Exception as exc:
            admin_control.log_error("delete_bot_commands", exc)
    try:
        bot.set_chat_menu_button(menu_button=telebot.types.MenuButtonDefault())
    except Exception as exc:
        admin_control.log_error("reset_bot_menu_button", exc)


def main():
    clear_bot_command_menu()
    init_db()
    pdf_tools.setup(bot, states, show, home_kb, admin_control.get_setting, admin_control.log_error)
    admin_control.setup(bot, DB_PATH, OWNER_ID, home_kb, show)
    print(f"Hard Study Assistant starting. Database: {DB_PATH}")
    print("Enabled: task manager, reminders, scientific calculator, and PDF/Word tools.")
    threading.Thread(target=reminder_loop, name="task-reminders", daemon=True).start()
    bot.infinity_polling(skip_pending=True,timeout=20,long_polling_timeout=20)


if __name__=="__main__":
    main()

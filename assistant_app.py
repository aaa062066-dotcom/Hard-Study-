import ast
import html
import math
import operator
import os
import sqlite3
import threading
from contextlib import closing
from datetime import date, datetime
from pathlib import Path

import requests
import telebot
from telebot import apihelper
from telebot.types import (
    InlineKeyboardButton, InlineKeyboardMarkup, InputFile,
    InputRichMessage, InputRichBlockSectionHeading, InputRichBlockParagraph,
    InputRichBlockTable, RichBlockTableCell,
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
calc_values = {}
HOME_TEXT = "هلا بيك في بوت مُساعد المهندس"

OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
       ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod}
UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
FUNCS = {"sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan,
         "asin": math.asin, "acos": math.acos, "atan": math.atan,
         "log": math.log10, "ln": math.log, "exp": math.exp,
         "asin": math.asin, "acos": math.acos, "atan": math.atan,
         "abs": abs, "factorial": math.factorial, "pi": math.pi, "e": math.e}
CONSTS = {"pi": math.pi, "e": math.e}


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
                    print("Panel edit:", str(e)[:180])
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
                    print("Rich panel edit:", str(e)[:180])
                    raise
        msg = bot.send_rich_message(chat_id, rich_message, reply_markup=kb)
        panel_ids[uid] = msg.message_id
        return msg.message_id


def home_kb():
    k = InlineKeyboardMarkup(row_width=2)
    k.row(InlineKeyboardButton("📝 قائمة المهام", callback_data="tasks"),
          InlineKeyboardButton("🧮 الحاسبة العلمية", callback_data="calc"))
    return k


def back():
    k = InlineKeyboardMarkup()
    k.add(InlineKeyboardButton("⬅️ الرئيسية", callback_data="home"))
    return k


def task_screen(chat, uid):
    with db_lock, closing(db()) as c:
        rows = c.execute("SELECT id,title,due_text,priority,is_done FROM hs_tasks "
                         "WHERE user_id=? ORDER BY is_done,due_text,id DESC LIMIT 8", (uid,)).fetchall()
        left = c.execute("SELECT count(*) FROM hs_tasks WHERE user_id=? AND is_done=0", (uid,)).fetchone()[0]

    header = [
        RichBlockTableCell(text="اسم المهمة", align="right", valign="middle", is_header=True),
        RichBlockTableCell(text="الموعد", align="center", valign="middle", is_header=True),
        RichBlockTableCell(text="الأهمية", align="center", valign="middle", is_header=True),
    ]
    table_rows = [header]
    if rows:
        for tid, title, due, priority, done in rows:
            task_name = ("✓ " if done else "○ ") + title.replace(chr(10), " ").replace(chr(13), " ").strip()
            due_label = due[:10] if due else "بدون موعد"
            priority_label = "★" * max(1, min(5, int(priority)))
            table_rows.append([
                RichBlockTableCell(text=task_name, align="right", valign="middle"),
                RichBlockTableCell(text=due_label, align="center", valign="middle"),
                RichBlockTableCell(text=priority_label, align="center", valign="middle"),
            ])
    else:
        table_rows.append([
            RichBlockTableCell(
                text="لا توجد مهام حالياً", align="center", valign="middle", colspan=3
            )
        ])

    rich_message = InputRichMessage(
        blocks=[
            InputRichBlockSectionHeading(text="📝 قائمة المهام", size=3),
            InputRichBlockParagraph(text=f"المهام غير المكتملة: {left}"),
            InputRichBlockTable(
                cells=table_rows, is_bordered=True, is_striped=True, is_compact=True
            ),
        ],
        is_rtl=True,
    )

    k = InlineKeyboardMarkup(row_width=2)
    k.row(InlineKeyboardButton("➕ إضافة مهمة", callback_data="task_add"),
          InlineKeyboardButton("🔄 تحديث", callback_data="tasks"))
    for tid, title, due, priority, done in rows:
        k.row(InlineKeyboardButton(("↩️ " if done else "✅ ") + title[:22],
                                   callback_data=f"task_toggle:{tid}"),
              InlineKeyboardButton("🗑 حذف", callback_data=f"task_delete:{tid}"))
    k.add(InlineKeyboardButton("⬅️ الرئيسية", callback_data="home"))
    show_rich(chat, rich_message, k, uid)


def add_task_prompt(chat, uid):
    states[uid] = "task_add"
    show(chat, "➕ أرسل تفاصيل المهمة بهذا الترتيب:\n\nاسم المهمة / الموعد / الأهمية من 1 إلى 5\n\n"
               "مثال:\nتسليم تقرير الاهتزازات / 2026-12-25 / 4\n\n"
               "يمكن ترك الموعد فارغاً:\nقراءة المحاضرة / / 3", back(), uid)


def safe_calc(expr):
    expr = expr.strip().replace("^", "**").replace("×", "*").replace("÷", "/")
    if not expr or len(expr) > 120:
        raise ValueError("تعبير غير صالح")
    root = ast.parse(expr, mode="eval")
    def ev(n):
        if isinstance(n, ast.Expression): return ev(n.body)
        if isinstance(n, ast.Constant) and type(n.value) in (int, float): return n.value
        if isinstance(n, ast.Name):
            if n.id in CONSTS: return CONSTS[n.id]
            if n.id in FUNCS: return FUNCS[n.id]
            raise ValueError("دالة غير مدعومة")
        if isinstance(n, ast.BinOp) and type(n.op) in OPS:
            a,b=ev(n.left),ev(n.right)
            if isinstance(n.op,ast.Pow) and abs(b)>100: raise ValueError("الأس كبير")
            return OPS[type(n.op)](a,b)
        if isinstance(n, ast.UnaryOp) and type(n.op) in UNARY: return UNARY[type(n.op)](ev(n.operand))
        if isinstance(n, ast.Call) and isinstance(n.func,ast.Name) and n.func.id in FUNCS:
            if n.keywords or len(n.args)>2: raise ValueError("صيغة الدالة غير صحيحة")
            return FUNCS[n.func.id](*[ev(x) for x in n.args])
        raise ValueError("تعبير غير مسموح")
    result=ev(root)
    if isinstance(result,(int,float)) and not math.isfinite(result): raise ValueError("الناتج غير محدود")
    return result


def calculator_screen(chat, uid):
    expr = calc_values.get(uid, "")
    display = expr[-22:] if expr else "0"
    k = InlineKeyboardMarkup(row_width=4)
    keys = [
        ("AC","AC"),("(",")"),("⌫","DEL"),("÷","÷"),
        ("7","7"),("8","8"),("9","9"),("×","×"),
        ("4","4"),("5","5"),("6","6"),("-","-"),
        ("1","1"),("2","2"),("3","3"),("+","+"),
        ("0","0"),(".","."),("^","^"),("=","="),
        ("sin","sin("),("cos","cos("),("tan","tan("),("√","sqrt("),
        ("log","log("),("ln","ln("),("π","pi"),("x!","factorial("),
    ]
    for label, value in keys:
        k.add(InlineKeyboardButton(label, callback_data="calc_key:"+value))
    k.add(InlineKeyboardButton("⬅️ الرئيسية", callback_data="home"))
    show(chat, f"🧮 <b>الحاسبة العلمية</b>\n\n<pre>{html.escape(display)}</pre>\n\n"
               "العمليات: + − × ÷ ^ / الجذر / sin / cos / tan / log / ln / π / !\nالزوايا بالراديان.", k, uid, "HTML")



@bot.message_handler(commands=["start","menu"])
def start(m):
    if m.chat.type=="private":
        states.pop(m.from_user.id,None)
        show(m.chat.id,HOME_TEXT,home_kb(),m.from_user.id)


@bot.callback_query_handler(func=lambda q:True)
def callbacks(q):
    uid,chat,data=q.from_user.id,q.message.chat.id,q.data or ""
    try: bot.answer_callback_query(q.id)
    except Exception: pass
    if data=="home":
        states.pop(uid,None); show(chat,HOME_TEXT,home_kb(),uid)
    elif data=="tasks": states.pop(uid,None); task_screen(chat,uid)
    elif data=="task_add": add_task_prompt(chat,uid)
    elif data.startswith(("task_toggle:","task_delete:")):
        action,tid=data.split(":"); tid=int(tid)
        with db_lock,closing(db()) as c:
            if action=="task_delete": c.execute("DELETE FROM hs_tasks WHERE id=? AND user_id=?",(tid,uid))
            else: c.execute("UPDATE hs_tasks SET is_done=1-is_done WHERE id=? AND user_id=?",(tid,uid))
            c.commit()
        task_screen(chat,uid)
    elif data=="calc":
        states[uid]="calculator"; calc_values[uid]=""; calculator_screen(chat,uid)
    elif data.startswith("calc_key:"):
        key=data.split(":",1)[1]
        expr=calc_values.get(uid,"")
        if key=="AC": expr=""
        elif key=="DEL": expr=expr[:-1]
        elif key=="=":
            try:
                result=safe_calc(expr)
                expr=f"{result:.12g}" if isinstance(result,float) else str(result)
            except Exception as e: expr="خطأ: "+str(e)
        else: expr+=key
        calc_values[uid]=expr
        calculator_screen(chat,uid)
    else: show(chat,HOME_TEXT,home_kb(),uid)


@bot.message_handler(content_types=["text"])
def text_messages(m):
    if m.chat.type!="private" or not m.from_user: return
    uid,txt=m.from_user.id,(m.text or "").strip()
    if txt.startswith("/"): return
    try: bot.delete_message(m.chat.id,m.message_id)
    except Exception: pass
    state=states.get(uid)
    if state=="task_add":
        p=[x.strip() for x in txt.split("/")]
        if not p[0]: show(m.chat.id,"اسم المهمة مطلوب.",back(),uid); return
        due=p[1] if len(p)>1 else ""
        try:
            stars = int(p[2]) if len(p)>2 and p[2] else 3
            if not 1 <= stars <= 5: raise ValueError()
            if due: date.fromisoformat(due)
        except ValueError:
            show(m.chat.id, "تأكد من الموعد بصيغة YYYY-MM-DD ومن الأهمية بين 1 و5.", back(), uid)
            return
        with db_lock,closing(db()) as c:
            c.execute("INSERT INTO hs_tasks(user_id,title,due_text,priority,is_done,created_at) VALUES(?,?,?,?,0,?)",
                      (uid,p[0][:160],due[:40],stars,now())); c.commit()
            task_id=c.execute("SELECT last_insert_rowid()").fetchone()[0]
            if due:
                try:
                    date.fromisoformat(due)
                    c.execute("INSERT INTO hs_calendar(user_id,task_id,title,event_date,created_at) VALUES(?,?,?,?,?)",
                              (uid,task_id,p[0][:160],due,now())); c.commit()
                except ValueError: pass
        states.pop(uid,None); task_screen(m.chat.id,uid)
    elif state=="calculator":
        try:
            result=safe_calc(txt); show(m.chat.id,"🧮 الناتج: "+str(result),back(),uid)
        except Exception as e: show(m.chat.id,"خطأ في العملية: "+str(e),back(),uid)
    else:
        show(m.chat.id,HOME_TEXT,home_kb(),uid)


def main():
    init_db()
    print(f"Hard Study Assistant starting. Database: {DB_PATH}")
    print("Enabled: personal task manager and scientific calculator.")
    bot.infinity_polling(skip_pending=True,timeout=20,long_polling_timeout=20)


if __name__=="__main__":
    main()

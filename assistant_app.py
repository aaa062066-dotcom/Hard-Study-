import ast
import calendar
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
from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup, InputFile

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
         "abs": abs, "pi": math.pi, "e": math.e}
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


def home_kb():
    k = InlineKeyboardMarkup(row_width=2)
    k.row(InlineKeyboardButton("📝 قائمة المهام", callback_data="tasks"),
          InlineKeyboardButton("📄 مولّد التقارير", callback_data="report"))
    k.row(InlineKeyboardButton("🧮 الحاسبة العلمية", callback_data="calc"),
          InlineKeyboardButton("📅 التقويم", callback_data="calendar"))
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
    # Telegram Bot API has no native HTML table element. A compact monospace table
    # preserves aligned columns, with per-row inline controls immediately below it.
    lines = ["📝 <b>قائمة المهام</b>  |  المتبقي: " + str(left), "",
             "<pre>الحالة  المهمة          الموعد       الأهمية",
             "────────────────────────────────────"]
    if rows:
        for tid, title, due, stars, done in rows:
            mark = "✓" if done else "○"
            name = title[:13].replace("\n", " ")
            when = (due[:10] if due else "—")
            star = "★" * max(1, min(5, int(stars))) + "☆" * (5-max(1,min(5,int(stars))))
            lines.append(f"{mark}  {name:<13} {when:<11} {star}")
    else:
        lines.append("لا توجد مهام حالياً.")
    lines.append("</pre>")
    k = InlineKeyboardMarkup(row_width=2)
    k.row(InlineKeyboardButton("➕ إضافة مهمة", callback_data="task_add"),
          InlineKeyboardButton("🔄 تحديث", callback_data="tasks"))
    for tid, title, due, stars, done in rows:
        k.row(InlineKeyboardButton(("↩️ " if done else "✅ ") + title[:22],
                                   callback_data=f"task_toggle:{tid}"),
              InlineKeyboardButton("🗑 حذف", callback_data=f"task_delete:{tid}"))
    k.add(InlineKeyboardButton("⬅️ الرئيسية", callback_data="home"))
    show(chat, "\n".join(lines), k, uid, "HTML")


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
        ("AC","C"),("(",")"),("⌫","DEL"),("÷","÷"),
        ("7","7"),("8","8"),("9","9"),("×","×"),
        ("4","4"),("5","5"),("6","6"),("-","-"),
        ("1","1"),("2","2"),("3","3"),("+","+"),
        ("0","0"),(".","."),("^","^"),("=","="),
        ("sin","sin("),("cos","cos("),("tan","tan("),("√","sqrt("),
        ("log","log("),("ln","ln("),("π","pi"),("e","e"),
    ]
    for label, value in keys:
        k.add(InlineKeyboardButton(label, callback_data="calc_key:"+value))
    k.add(InlineKeyboardButton("⬅️ الرئيسية", callback_data="home"))
    show(chat, f"🧮 <b>الحاسبة العلمية</b>\n\n<pre>{html.escape(display)}</pre>\n\n"
               "استخدم الأزرار أو اكتب التعبير مباشرة. الزوايا بالراديان.", k, uid, "HTML")


def calendar_screen(chat, uid, year=None, month=None):
    today=date.today()
    year,month=year or today.year,month or today.month
    cal=calendar.Calendar(firstweekday=5)
    with db_lock, closing(db()) as c:
        events=c.execute("SELECT event_date,count(*) FROM hs_calendar WHERE user_id=? "
                         "AND substr(event_date,1,7)=? GROUP BY event_date",
                         (uid,f"{year:04d}-{month:02d}")).fetchall()
    counts={d:int(n) for d,n in events}
    lines=[f"📅 <b>{calendar.month_name[month]} {year}</b>","<pre>Su Mo Tu We Th Fr Sa"]
    for week in cal.monthdayscalendar(year,month):
        cells=[]
        for day in week:
            cells.append("  " if not day else (f"{day:2d}•" if counts.get(f"{year:04d}-{month:02d}-{day:02d}") else f"{day:2d} "))
        lines.append(" ".join(cells))
    lines.append("</pre>")
    lines.append("\n• النقطة تعني وجود مهمة في ذلك اليوم.")
    k=InlineKeyboardMarkup(row_width=3)
    prev=(date(year,month,1).replace(day=1))
    py,pm=(year-1,12) if month==1 else (year,month-1)
    ny,nm=(year+1,1) if month==12 else (year,month+1)
    k.row(InlineKeyboardButton("◀️",callback_data=f"cal:{py}:{pm}"),
          InlineKeyboardButton("اليوم",callback_data="calendar"),
          InlineKeyboardButton("▶️",callback_data=f"cal:{ny}:{nm}"))
    for day in range(1,calendar.monthrange(year,month)[1]+1):
        if counts.get(f"{year:04d}-{month:02d}-{day:02d}"):
            k.add(InlineKeyboardButton(f"{day} ({counts[f'{year:04d}-{month:02d}-{day:02d}']})",
                                       callback_data=f"calday:{year}:{month}:{day}"))
    k.row(InlineKeyboardButton("➕ إضافة موعد",callback_data="cal_add"),
          InlineKeyboardButton("📋 مواعيدي",callback_data="cal_list"))
    k.add(InlineKeyboardButton("⬅️ الرئيسية",callback_data="home"))
    show(chat,"\n".join(lines),k,uid,"HTML")


def report_prompt(chat,uid):
    states[uid]="report"
    show(chat,"📄 <b>مولّد التقارير</b>\n\nأرسل تفاصيل التقرير في رسالة واحدة بهذا الترتيب، باستخدام / للفصل:\n\n"
         "الموضوع / المحاور / عدد الصفحات / عدد الصور / حجم العنوان / حجم العناوين الفرعية / حجم النص\n\n"
         "مثال:\n"
         "Vibration isolation in UAVs / Introduction, Model, Results, Conclusion / 5 / 2 / 18 / 14 / 12\n\n"
         "سيُنشأ PDF. لا تضع معلومات أو نتائج علمية غير موثقة على أنها حقائق.",back(),uid,"HTML")


def generate_report_pdf(uid, raw):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak
    import re
    parts=[x.strip() for x in raw.split("/")]
    if len(parts)<7: raise ValueError("أرسل الحقول السبعة مفصولة بعلامة /.")
    topic,outline=parts[0],parts[1]
    pages=max(1,min(20,int(parts[2])))
    images=max(0,min(8,int(parts[3])))
    title_size=max(14,min(28,int(parts[4])))
    sub_size=max(11,min(20,int(parts[5])))
    body_size=max(9,min(14,int(parts[6])))
    # ReportLab requires a real TTF. Do not silently substitute another font.
    candidates=[
      Path("/usr/share/fonts/truetype/msttcorefonts/times.ttf"),
      Path("/usr/share/fonts/truetype/msttcorefonts/Times_New_Roman.ttf"),
      Path("/app/fonts/times.ttf"), Path("fonts/times.ttf")
    ]
    font=next((p for p in candidates if p.exists()),None)
    if not font:
        raise RuntimeError("خط Times New Roman غير مثبت على الخادم. أضف ملف times.ttf مرخّصاً إلى مجلد fonts أولاً.")
    pdfmetrics.registerFont(TTFont("TimesNewRoman",str(font)))
    out=DATA_DIR/f"hardstudy_report_{uid}.pdf"
    doc=SimpleDocTemplate(str(out),pagesize=A4,rightMargin=22*mm,leftMargin=22*mm,topMargin=20*mm,bottomMargin=20*mm)
    styles=getSampleStyleSheet()
    title=ParagraphStyle("T",parent=styles["Title"],fontName="TimesNewRoman",fontSize=title_size,leading=title_size*1.25,alignment=TA_CENTER,spaceAfter=18)
    sub=ParagraphStyle("S",parent=styles["Heading2"],fontName="TimesNewRoman",fontSize=sub_size,leading=sub_size*1.25,spaceBefore=12,spaceAfter=6)
    body=ParagraphStyle("B",parent=styles["BodyText"],fontName="TimesNewRoman",fontSize=body_size,leading=body_size*1.45,alignment=TA_JUSTIFY,spaceAfter=7)
    story=[Paragraph(html.escape(topic),title)]
    sections=[s.strip() for s in re.split(r"[,;\n]+",outline) if s.strip()]
    for i,section in enumerate(sections or ["Introduction","Main Discussion","Conclusion"]):
        story.append(Paragraph(html.escape(section),sub))
        story.append(Paragraph(
            "This section should be completed with verified technical information, relevant evidence, "
            "and references supplied or approved by the student. The generated document provides a "
            "structured academic draft and does not invent experimental measurements or citations.",body))
        if images and i < images:
            story.append(Paragraph(f"[Insert requested figure {i+1} here: add a caption and cite its source.]",body))
    story.append(Spacer(1,10))
    story.append(Paragraph("References",sub))
    story.append(Paragraph("Add and verify the sources used in this report before submission.",body))
    doc.build(story)
    return out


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
    elif data=="calendar": states.pop(uid,None); calendar_screen(chat,uid)
    elif data.startswith("cal:"):
        _,y,m=data.split(":"); calendar_screen(chat,uid,int(y),int(m))
    elif data=="cal_add":
        states[uid]="cal_add"
        show(chat,"➕ أرسل الموعد بهذا الشكل:\nعنوان المهمة / YYYY-MM-DD\nمثال: تسليم التقرير / 2026-12-25",back(),uid)
    elif data=="cal_list":
        with db_lock,closing(db()) as c:
            rows=c.execute("SELECT id,title,event_date FROM hs_calendar WHERE user_id=? ORDER BY event_date LIMIT 20",(uid,)).fetchall()
        text="📋 <b>مواعيدك</b>\n\n"+"\n".join(f"• {d}  {t}" for _,t,d in rows) if rows else "لا توجد مواعيد محفوظة."
        show(chat,text,back(),uid,"HTML")
    elif data.startswith("calday:"):
        _,y,m,d=data.split(":"); day=f"{int(y):04d}-{int(m):02d}-{int(d):02d}"
        with db_lock,closing(db()) as c:
            rows=c.execute("SELECT title FROM hs_calendar WHERE user_id=? AND event_date=?",(uid,day)).fetchall()
        show(chat,f"📅 {day}\n\n"+"\n".join("• "+r[0] for r in rows) if rows else f"لا توجد مهام في {day}.",back(),uid)
    elif data=="report": report_prompt(chat,uid)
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
        try: stars=max(1,min(5,int(p[2]))) if len(p)>2 and p[2] else 3
        except ValueError: stars=3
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
    elif state=="cal_add":
        p=[x.strip() for x in txt.split("/",1)]
        try:
            if len(p)!=2: raise ValueError()
            date.fromisoformat(p[1])
            with db_lock,closing(db()) as c:
                c.execute("INSERT INTO hs_calendar(user_id,title,event_date,created_at) VALUES(?,?,?,?)",(uid,p[0][:160],p[1],now())); c.commit()
            states.pop(uid,None); calendar_screen(m.chat.id,uid)
        except ValueError: show(m.chat.id,"صيغة غير صحيحة. استخدم: عنوان المهمة / YYYY-MM-DD",back(),uid)
    elif state=="report":
        try:
            path=generate_report_pdf(uid,txt)
            states.pop(uid,None)
            with open(path,"rb") as f: bot.send_document(m.chat.id,InputFile(f,filename="Hard_Study_Report.pdf"),caption="تم إنشاء مسودة التقرير. راجع المحتوى وأضف المصادر والصور الفعلية قبل التسليم.")
            show(m.chat.id,"📄 تم إنشاء ملف التقرير. يمكنك العودة للرئيسية.",back(),uid)
        except Exception as e:
            show(m.chat.id,"تعذر إنشاء PDF:\n"+str(e)[:500]+"\n\nأعد إرسال التفاصيل بالصيغة المطلوبة.",back(),uid)
    elif state=="calculator":
        try:
            result=safe_calc(txt); show(m.chat.id,"🧮 الناتج: "+str(result),back(),uid)
        except Exception as e: show(m.chat.id,"خطأ في العملية: "+str(e),back(),uid)
    else:
        show(m.chat.id,HOME_TEXT,home_kb(),uid)


def main():
    init_db()
    print(f"Hard Study Assistant starting. Database: {DB_PATH}")
    print("Enabled: task table, report PDF draft, scientific keypad, calendar.")
    bot.infinity_polling(skip_pending=True,timeout=20,long_polling_timeout=20)


if __name__=="__main__":
    main()

"""Hard Study Control Center: persistent admin settings and audit tools."""
import sqlite3
from contextlib import closing
from datetime import datetime
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

BOT = DB_PATH = HOME = SHOW = None
OWNER_ID = 0
ADMIN_STATES = {}


def _now():
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _db():
    c = sqlite3.connect(DB_PATH, timeout=20)
    c.execute("PRAGMA busy_timeout=20000")
    return c


def setup(bot, db_path, owner_id, home_kb, show):
    global BOT, DB_PATH, OWNER_ID, HOME, SHOW
    BOT, DB_PATH, OWNER_ID, HOME, SHOW = bot, db_path, int(owner_id), home_kb, show
    with closing(_db()) as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS hs_settings(
          setting_key TEXT PRIMARY KEY, setting_value TEXT NOT NULL,
          updated_by INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS hs_admins(
          user_id INTEGER PRIMARY KEY, role TEXT NOT NULL DEFAULT 'admin',
          added_by INTEGER NOT NULL DEFAULT 0, added_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS hs_users(
          user_id INTEGER PRIMARY KEY, username TEXT NOT NULL DEFAULT '',
          first_name TEXT NOT NULL DEFAULT '', first_seen TEXT NOT NULL,
          last_seen TEXT NOT NULL, is_blocked INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS hs_audit(
          id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id INTEGER NOT NULL,
          action TEXT NOT NULL, details TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS hs_errors(
          id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL,
          message TEXT NOT NULL, created_at TEXT NOT NULL);
        """)
        c.execute("INSERT OR IGNORE INTO hs_admins(user_id,role,added_by,added_at) VALUES(?,?,?,?)",
                  (OWNER_ID, "owner", OWNER_ID, _now()))
        defaults = {
            "welcome_text": "هلا بيك في بوت مُساعد المهندس",
            "maintenance_mode": "0",
            "maintenance_message": "🛠 البوت في وضع الصيانة حالياً. حاول لاحقاً.",
            "feature_tasks": "1", "feature_calculator": "1",
            "feature_uase": "1", "feature_pdf": "1", "max_pdf_mb": "19",
            "timezone": "Asia/Baghdad", "default_reminder_hour": "9",
            "label_tasks": "📝 قائمة المهام", "label_calculator": "🧮 الحاسبة العلمية",
            "label_uase": "🎓 المنصة التعليمية", "label_pdf": "📄 أدوات PDF",
            "ilovepdf_url": "https://www.ilovepdf.com/ar",
        }
        for key, value in defaults.items():
            c.execute("INSERT OR IGNORE INTO hs_settings(setting_key,setting_value,updated_by,updated_at) VALUES(?,?,?,?)",
                      (key, value, OWNER_ID, _now()))
        c.commit()
    import pdf_tools
    pdf_tools.set_max_input_mb(int(get_setting("max_pdf_mb", "19")))


def get_setting(key, default=""):
    if DB_PATH is None:
        return default
    try:
        with closing(_db()) as c:
            row = c.execute("SELECT setting_value FROM hs_settings WHERE setting_key=?", (key,)).fetchone()
        return row[0] if row else default
    except Exception:
        return default


def has_pending(uid):
    return int(uid or 0) in ADMIN_STATES


def user_restricted(uid):
    admin = is_admin(uid)
    with closing(_db()) as c:
        row = c.execute("SELECT is_blocked FROM hs_users WHERE user_id=?", (int(uid),)).fetchone()
    blocked = bool(row and row[0]) and not admin
    maintenance = get_setting("maintenance_mode", "0") == "1"
    return blocked or maintenance


def is_admin(uid):
    if int(uid or 0) == OWNER_ID:
        return True
    if DB_PATH is None:
        return False
    with closing(_db()) as c:
        return c.execute("SELECT 1 FROM hs_admins WHERE user_id=?", (int(uid),)).fetchone() is not None


def _audit(actor, action, details=""):
    with closing(_db()) as c:
        c.execute("INSERT INTO hs_audit(actor_id,action,details,created_at) VALUES(?,?,?,?)",
                  (int(actor), str(action)[:80], str(details)[:500], _now()))
        c.commit()


def log_error(source, message):
    try:
        with closing(_db()) as c:
            c.execute("INSERT INTO hs_errors(source,message,created_at) VALUES(?,?,?)",
                      (str(source)[:80], str(message)[:1000], _now()))
            c.commit()
    except Exception:
        pass


def touch_user(user):
    if not user:
        return
    stamp = _now()
    with closing(_db()) as c:
        c.execute("INSERT INTO hs_users(user_id,username,first_name,first_seen,last_seen) VALUES(?,?,?,?,?) "
                  "ON CONFLICT(user_id) DO UPDATE SET username=excluded.username,first_name=excluded.first_name,last_seen=excluded.last_seen",
                  (int(user.id), (getattr(user, "username", "") or "")[:100],
                   (getattr(user, "first_name", "") or "")[:160], stamp, stamp))
        c.commit()


def _set(actor, key, value):
    with closing(_db()) as c:
        c.execute("INSERT INTO hs_settings(setting_key,setting_value,updated_by,updated_at) VALUES(?,?,?,?) "
                  "ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value,updated_by=excluded.updated_by,updated_at=excluded.updated_at",
                  (key, str(value), int(actor), _now()))
        c.commit()
    _audit(actor, "setting_changed", key + "=" + str(value)[:180])


def _kb(rows):
    k = InlineKeyboardMarkup(row_width=2)
    for row in rows:
        k.row(*[InlineKeyboardButton(label, callback_data=data) for label, data in row])
    return k


def open_panel(chat_id, uid):
    if not is_admin(uid):
        SHOW(chat_id, "⛔ لا تملك صلاحية الوصول إلى لوحة الإدارة.", HOME(), uid)
        return
    k = _kb([
        [("📊 حالة النظام", "adm:status"), ("🎛 الخصائص", "adm:features")],
        [("🖥 الواجهة والرسائل", "adm:ui"), ("📁 الملفات والتحويل", "adm:files")],
        [("👥 المستخدمون والمشرفون", "adm:users"), ("📜 السجلات", "adm:logs")],
        [("🕒 الوقت والمنطقة", "adm:system"), ("🛠 وضع الصيانة", "adm:maintenance")],
        [("⬅️ الرئيسية", "adm:main")],
    ])
    SHOW(chat_id, "🛡 Hard Study Control Center\n\nإدارة إعدادات البوت وسجلاته. التغييرات المحفوظة هنا تُطبّق فوراً دون Redeploy.", k, uid)


def _show_features(chat, uid):
    keys = [("feature_tasks", "📝 مدير المهام"), ("feature_calculator", "🧮 الحاسبة العلمية"),
            ("feature_uase", "🎓 منصة UASE"), ("feature_pdf", "📄 أدوات PDF")]
    k = InlineKeyboardMarkup(row_width=1)
    for key, title in keys:
        state = get_setting(key, "1") == "1"
        k.add(InlineKeyboardButton(("🟢 " if state else "🔴 ") + title, callback_data="adm:toggle:" + key))
    k.add(InlineKeyboardButton("⬅️ الإدارة", callback_data="adm:home"))
    SHOW(chat, "🎛 الخصائص\nاضغط على أي خاصية لتفعيلها أو إيقافها. التغيير فوري.", k, uid)


def _show_users(chat, uid):
    k = _kb([
        [("➕ إضافة مشرف", "adm:input:add_admin"), ("➖ إزالة مشرف", "adm:input:remove_admin")],
        [("🚫 حظر مستخدم", "adm:input:block_user"), ("✅ رفع الحظر", "adm:input:unblock_user")],
        [("📋 قائمة المشرفين", "adm:admins"), ("👤 آخر المستخدمين", "adm:users_list")],
        [("⬅️ الإدارة", "adm:home")],
    ])
    SHOW(chat, "👥 المستخدمون والصلاحيات\nأرسل Telegram ID لتنفيذ العملية. لا يمكن إزالة المالك الأساسي.", k, uid)


def _show_status(chat, uid):
    with closing(_db()) as c:
        users = c.execute("SELECT COUNT(*) FROM hs_users").fetchone()[0]
        blocked = c.execute("SELECT COUNT(*) FROM hs_users WHERE is_blocked=1").fetchone()[0]
        admins = c.execute("SELECT COUNT(*) FROM hs_admins").fetchone()[0]
        tasks = c.execute("SELECT COUNT(*) FROM hs_tasks").fetchone()[0]
        errors = c.execute("SELECT COUNT(*) FROM hs_errors").fetchone()[0]
        last = c.execute("SELECT source,message,created_at FROM hs_errors ORDER BY id DESC LIMIT 1").fetchone()
    text = ("📊 حالة النظام\n\n🟢 البوت: يعمل\n"
            "👥 المستخدمون المسجلون: %s\n🚫 المحظورون: %s\n🛡 المشرفون: %s\n"
            "📝 المهام المخزنة: %s\n⚠️ الأخطاء المسجلة: %s\n💾 قاعدة البيانات: %s\n"
            "🛠 الصيانة: %s" % (users, blocked, admins, tasks, errors, DB_PATH,
                                "مفعّلة" if get_setting("maintenance_mode") == "1" else "متوقفة"))
    if last:
        text += "\n\nآخر خطأ: %s | %s | %s" % (last[0], last[2], last[1][:250])
    k = _kb([[("🔄 تحديث", "adm:status"), ("⬅️ الإدارة", "adm:home")]])
    SHOW(chat, text, k, uid)


def _show_logs(chat, uid):
    with closing(_db()) as c:
        audit = c.execute("SELECT actor_id,action,details,created_at FROM hs_audit ORDER BY id DESC LIMIT 8").fetchall()
        errors = c.execute("SELECT source,message,created_at FROM hs_errors ORDER BY id DESC LIMIT 5").fetchall()
    out = ["📜 سجل التغييرات والأخطاء", "", "آخر التغييرات:"]
    out.extend(["• %s | %s | %s" % (r[3], r[1], r[2][:100]) for r in audit] or ["لا توجد تغييرات."])
    out.extend(["", "آخر الأخطاء:"])
    out.extend(["• %s | %s | %s" % (r[2], r[0], r[1][:140]) for r in errors] or ["لا توجد أخطاء."])
    SHOW(chat, "\n".join(out)[:3900], InlineKeyboardMarkup().add(InlineKeyboardButton("⬅️ الإدارة", callback_data="adm:home")), uid)


def handle_admin_callback(q):
    uid, chat, data = q.from_user.id, q.message.chat.id, q.data
    if not is_admin(uid):
        SHOW(chat, "⛔ لا تملك صلاحية الإدارة.", HOME(), uid)
        return
    try:
        BOT.answer_callback_query(q.id)
    except Exception:
        pass
    if data in ("adm:home", "adm:main"):
        if data == "adm:main":
            SHOW(chat, get_setting("welcome_text", "هلا بيك في بوت مُساعد المهندس"), HOME(), uid)
        else:
            open_panel(chat, uid)
    elif data == "adm:status":
        _show_status(chat, uid)
    elif data == "adm:features":
        _show_features(chat, uid)
    elif data == "adm:users":
        _show_users(chat, uid)
    elif data == "adm:logs":
        _show_logs(chat, uid)
    elif data == "adm:ui":
        k = _kb([[("✏️ رسالة الترحيب", "adm:edit:welcome_text")],
                 [("📝 اسم زر المهام", "adm:edit:label_tasks"), ("🧮 اسم زر الحاسبة", "adm:edit:label_calculator")],
                 [("🎓 اسم زر المنصة", "adm:edit:label_uase"), ("📄 اسم زر PDF", "adm:edit:label_pdf")],
                 [("⬅️ الإدارة", "adm:home")]])
        SHOW(chat, "🖥 الواجهة والرسائل\nيمكن تعديل رسالة الترحيب وتسميات الأزرار الرئيسية، وتظهر عند فتح القائمة مجدداً.", k, uid)
    elif data == "adm:system":
        k = _kb([[("🌍 المنطقة الزمنية: " + get_setting("timezone", "Asia/Baghdad"), "adm:edit:timezone")],
                 [("⏰ ساعة الموعد الافتراضية: " + get_setting("default_reminder_hour", "9") + ":00", "adm:edit:default_reminder_hour")],
                 [("⬅️ الإدارة", "adm:home")]])
        SHOW(chat, "🕒 إعدادات الوقت\nتُستخدم المنطقة الزمنية في حساب المواعيد والتذكيرات. الساعة الافتراضية للمهام التي لا تتضمن وقتاً.", k, uid)
    elif data == "adm:files":
        k = _kb([[("📏 حد الملف: %s MB" % get_setting("max_pdf_mb", "19"), "adm:edit:max_pdf_mb")],
                 [("🌐 رابط iLovePDF", "adm:edit:ilovepdf_url")], [("⬅️ الإدارة", "adm:home")]])
        SHOW(chat, "📁 الملفات والتحويل\nيمكن تعديل الحد والرابط من هنا. الحد التقني الحالي لتنزيل ملفات Telegram هو 19 MB.", k, uid)
    elif data == "adm:maintenance":
        enabled = get_setting("maintenance_mode") == "1"
        k = _kb([[("🟢 إيقاف الصيانة" if enabled else "🔴 تفعيل الصيانة", "adm:maintenance_toggle")],
                 [("✏️ رسالة الصيانة", "adm:edit:maintenance_message")], [("⬅️ الإدارة", "adm:home")]])
        SHOW(chat, "🛠 وضع الصيانة: " + ("مفعّل" if enabled else "متوقف"), k, uid)
    elif data == "adm:maintenance_toggle":
        value = "0" if get_setting("maintenance_mode") == "1" else "1"
        _set(uid, "maintenance_mode", value)
        open_panel(chat, uid)
    elif data.startswith("adm:toggle:"):
        key = data.split(":", 2)[2]
        if key not in {"feature_tasks", "feature_calculator", "feature_uase", "feature_pdf"}:
            open_panel(chat, uid)
        else:
            _set(uid, key, "0" if get_setting(key, "1") == "1" else "1")
            _show_features(chat, uid)
    elif data.startswith("adm:edit:"):
        key = data.split(":", 2)[2]
        if key not in {"welcome_text", "maintenance_message", "max_pdf_mb", "ilovepdf_url", "timezone", "default_reminder_hour", "label_tasks", "label_calculator", "label_uase", "label_pdf"}:
            open_panel(chat, uid)
        else:
            ADMIN_STATES[uid] = "edit:" + key
            prompts = {"welcome_text": "أرسل رسالة الترحيب الجديدة.", "maintenance_message": "أرسل رسالة الصيانة الجديدة.",
                       "max_pdf_mb": "أرسل الحد بالميغابايت من 1 إلى 19.", "ilovepdf_url": "أرسل رابط iLovePDF.",
                       "timezone": "أرسل اسم المنطقة الزمنية بصيغة IANA، مثل Asia/Baghdad أو Europe/London.",
                       "default_reminder_hour": "أرسل الساعة الافتراضية من 0 إلى 23 (مثلاً 9 تعني 09:00).",
                       "label_tasks": "أرسل النص الجديد لزر المهام.", "label_calculator": "أرسل النص الجديد لزر الحاسبة.",
                       "label_uase": "أرسل النص الجديد لزر المنصة.", "label_pdf": "أرسل النص الجديد لزر PDF."}
            SHOW(chat, prompts[key], InlineKeyboardMarkup().add(InlineKeyboardButton("إلغاء", callback_data="adm:home")), uid)
    elif data.startswith("adm:input:"):
        action = data.split(":", 2)[2]
        ADMIN_STATES[uid] = action
        prompts = {"add_admin": "أرسل Telegram ID للمشرف الجديد.", "remove_admin": "أرسل Telegram ID للمشرف المراد إزالته.",
                   "block_user": "أرسل Telegram ID للمستخدم المراد حظره.", "unblock_user": "أرسل Telegram ID لرفع الحظر عنه."}
        SHOW(chat, prompts.get(action, "عملية غير معروفة."), InlineKeyboardMarkup().add(InlineKeyboardButton("إلغاء", callback_data="adm:users")), uid)
    elif data == "adm:admins":
        with closing(_db()) as c:
            rows = c.execute("SELECT user_id,role,added_at FROM hs_admins ORDER BY role DESC,user_id").fetchall()
        body = "\n".join("%s | %s | %s" % r for r in rows) or "لا يوجد مشرفون."
        SHOW(chat, "📋 المشرفون:\n" + body, InlineKeyboardMarkup().add(InlineKeyboardButton("⬅️ المستخدمون", callback_data="adm:users")), uid)
    elif data == "adm:users_list":
        with closing(_db()) as c:
            rows = c.execute("SELECT user_id,username,first_name,last_seen,is_blocked FROM hs_users ORDER BY last_seen DESC LIMIT 15").fetchall()
        body = "\n".join("%s | %s | @%s | %s" % (r[0], r[2], r[1], "محظور" if r[4] else "نشط") for r in rows) or "لا يوجد مستخدمون."
        SHOW(chat, "👤 آخر المستخدمين:\n" + body, InlineKeyboardMarkup().add(InlineKeyboardButton("⬅️ المستخدمون", callback_data="adm:users")), uid)


def handle_admin_text(m):
    uid = m.from_user.id
    state = ADMIN_STATES.pop(uid, None)
    if not state or not is_admin(uid):
        return
    value = (m.text or "").strip()
    try:
        BOT.delete_message(m.chat.id, m.message_id)
    except Exception:
        pass
    if state.startswith("edit:"):
        key = state.split(":", 1)[1]
        if key == "max_pdf_mb":
            try:
                number = int(value.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))
                if not 1 <= number <= 19:
                    raise ValueError
                value = str(number)
            except ValueError:
                ADMIN_STATES[uid] = state
                SHOW(m.chat.id, "أدخل رقماً صحيحاً من 1 إلى 19.", HOME(), uid)
                return
        elif key == "ilovepdf_url":
            if not value.startswith("https://") or "ilovepdf.com" not in value:
                ADMIN_STATES[uid] = state
                SHOW(m.chat.id, "أرسل رابطاً صحيحاً يبدأ بـ https:// ويخص ilovepdf.com.", HOME(), uid)
                return
        elif key == "timezone":
            try:
                from zoneinfo import ZoneInfo
                ZoneInfo(value)
            except Exception:
                ADMIN_STATES[uid] = state
                SHOW(m.chat.id, "اسم المنطقة الزمنية غير معروف. مثال صحيح: Asia/Baghdad.", HOME(), uid)
                return
        elif key == "default_reminder_hour":
            try:
                hour = int(value.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))
                if not 0 <= hour <= 23:
                    raise ValueError
                value = str(hour)
            except ValueError:
                ADMIN_STATES[uid] = state
                SHOW(m.chat.id, "أدخل ساعة من 0 إلى 23.", HOME(), uid)
                return
        if not value:
            ADMIN_STATES[uid] = state
            SHOW(m.chat.id, "لا يمكن حفظ قيمة فارغة. أعد الإرسال.", HOME(), uid)
            return
        _set(uid, key, value[:3500])
        if key == "max_pdf_mb":
            import pdf_tools
            pdf_tools.set_max_input_mb(int(value))
        SHOW(m.chat.id, "✅ تم حفظ الإعداد وتسجيل التغيير.", HOME(), uid)
        return
    try:
        target = int(value.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))
        if target <= 0:
            raise ValueError
    except ValueError:
        ADMIN_STATES[uid] = state
        SHOW(m.chat.id, "أرسل Telegram ID رقمياً فقط.", HOME(), uid)
        return
    if state == "add_admin":
        with closing(_db()) as c:
            c.execute("INSERT OR IGNORE INTO hs_admins(user_id,role,added_by,added_at) VALUES(?,?,?,?)",
                      (target, "admin", uid, _now()))
            c.commit()
        _audit(uid, "admin_added", str(target))
        result = "تمت إضافة المشرف: %s" % target
    elif state == "remove_admin":
        if target == OWNER_ID:
            result = "لا يمكن إزالة المالك الأساسي."
        else:
            with closing(_db()) as c:
                c.execute("DELETE FROM hs_admins WHERE user_id=?", (target,))
                c.commit()
            _audit(uid, "admin_removed", str(target))
            result = "تمت إزالة المشرف: %s" % target
    elif state in ("block_user", "unblock_user"):
        blocked = 1 if state == "block_user" else 0
        with closing(_db()) as c:
            stamp = _now()
            c.execute("INSERT INTO hs_users(user_id,username,first_name,first_seen,last_seen,is_blocked) VALUES(?,?,?,?,?,?) "
                      "ON CONFLICT(user_id) DO UPDATE SET is_blocked=excluded.is_blocked",
                      (target, "", "", stamp, stamp, blocked))
            c.commit()
        _audit(uid, state, str(target))
        result = ("تم حظر المستخدم: " if blocked else "تم رفع الحظر عن المستخدم: ") + str(target)
    else:
        result = "عملية غير معروفة."
    open_panel(m.chat.id, uid)
    SHOW(m.chat.id, "✅ " + result, InlineKeyboardMarkup().add(InlineKeyboardButton("⬅️ الإدارة", callback_data="adm:home")), uid)

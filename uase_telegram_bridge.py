
import os
import threading
import requests

from telebot import apihelper


# =========================================================
# CONFIGURATION
# =========================================================

PLATFORM_URL = os.getenv(
    "UASE_PLATFORM_URL",
    "https://aaa062066-dotcom-production.up.railway.app"
).strip().rstrip("/")

BRIDGE_SECRET = os.getenv(
    "UASE_BRIDGE_SECRET",
    ""
).strip()

BOT_TOKEN = os.getenv(
    "BOT_TOKEN",
    ""
).strip()

MAX_FILE_SIZE = 30 * 1024 * 1024

_pending = {}
_lock = threading.Lock()


# =========================================================
# SUPPORTED FILE TYPES
# =========================================================

ALLOWED_EXTENSIONS = {
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".doc",
    ".docx",
    ".ppt",
    ".pptx",
    ".xls",
    ".xlsx",
    ".txt",
    ".zip",
    ".mp4",
}


# =========================================================
# START COMMAND HANDLER
# =========================================================

def handle_start(message, bot, is_admin):

    if message.chat.type != "private":
        return False

    parts = (message.text or "").split(
        maxsplit=1
    )

    if len(parts) < 2:
        return False

    payload = parts[1].strip()

    if not payload.startswith("uaseupload_"):
        return False

    if not is_admin(message.from_user.id):

        bot.send_message(
            message.chat.id,
            "⛔ هذه الخاصية مخصصة للمشرف فقط."
        )

        return True

    token = payload[len("uaseupload_"):]

    if not token or len(token) > 100:

        bot.send_message(
            message.chat.id,
            "⚠️ رمز الرفع غير صالح."
        )

        return True

    with _lock:

        _pending[message.chat.id] = {
            "token": token,
            "admin_id": int(message.from_user.id)
        }

    bot.send_message(
        message.chat.id,
        "📨 استقبال ملف لمنصة UASE\n\n"
        "أعد توجيه الملف من القناة أو المحادثة إلى هنا.\n\n"
        "سيتم إرساله إلى المادة التي اخترتها في المنصة، "
        "وبالترتيب الذي حددته.\n\n"
        "يمكنك إرسال ملف واحد لكل طلب.\n\n"
        "للإلغاء أرسل /cancel"
    )

    return True


# =========================================================
# CANCEL COMMAND
# =========================================================

def handle_cancel(message, bot):

    if message.chat.type != "private":
        return False

    with _lock:

        pending = _pending.pop(
            message.chat.id,
            None
        )

    if pending is None:
        return False

    bot.send_message(
        message.chat.id,
        "تم إلغاء عملية الرفع. يمكنك العودة إلى منصة UASE وبدء طلب جديد."
    )

    return True


# =========================================================
# EXTRACT TELEGRAM FILE
# =========================================================

def extract_file(message):

    if message.document:

        item = message.document

        return (
            item.file_id,
            item.file_name or "telegram_file",
            item.mime_type or "application/octet-stream"
        )

    if message.photo:

        item = message.photo[-1]

        return (
            item.file_id,
            "telegram_photo.jpg",
            "image/jpeg"
        )

    if message.video:

        item = message.video

        return (
            item.file_id,
            item.file_name or "telegram_video.mp4",
            item.mime_type or "video/mp4"
        )

    if message.audio:

        item = message.audio

        return (
            item.file_id,
            item.file_name or "telegram_audio",
            item.mime_type or "application/octet-stream"
        )

    if message.animation:

        item = message.animation

        return (
            item.file_id,
            item.file_name or "telegram_animation.mp4",
            item.mime_type or "video/mp4"
        )

    return None


# =========================================================
# HANDLE FILE MESSAGE
# =========================================================

def handle_file(message, bot, is_admin):

    if message.chat.type != "private":
        return False

    with _lock:

        pending = _pending.get(
            message.chat.id
        )

    if not pending:
        return False

    admin_id = int(
        message.from_user.id
    )

    if not is_admin(admin_id):

        with _lock:
            _pending.pop(
                message.chat.id,
                None
            )

        bot.send_message(
            message.chat.id,
            "⛔ غير مسموح لك برفع الملفات."
        )

        return True

    if admin_id != pending["admin_id"]:

        bot.send_message(
            message.chat.id,
            "⛔ هذه الجلسة تخص مشرفاً آخر."
        )

        return True

    if not BRIDGE_SECRET:

        bot.send_message(
            message.chat.id,
            "⚠️ إعداد UASE_BRIDGE_SECRET غير موجود في إعدادات البوت."
        )

        return True

    if not BOT_TOKEN:

        bot.send_message(
            message.chat.id,
            "⚠️ إعداد BOT_TOKEN غير موجود في إعدادات البوت."
        )

        return True

    item = extract_file(message)

    if not item:

        bot.send_message(
            message.chat.id,
            "⚠️ نوع الملف غير مدعوم.\n"
            "أرسل PDF أو صورة أو مستنداً أو فيديو."
        )

        return True

    file_id, filename, mime_type = item

    extension = os.path.splitext(filename)[1].lower()

    if extension not in ALLOWED_EXTENSIONS:

        bot.send_message(
            message.chat.id,
            "⚠️ امتداد الملف غير مدعوم في منصة UASE."
        )

        return True

    try:

        bot.send_message(
            message.chat.id,
            "⏳ جارٍ نقل الملف إلى منصة UASE..."
        )

        # Get Telegram file information
        telegram_file = bot.get_file(
            file_id
        )

        if telegram_file.file_size and telegram_file.file_size > MAX_FILE_SIZE:

            raise ValueError(
                "حجم الملف يتجاوز 30 MB."
            )

        # Download through configured Telegram API proxy
        download_url = apihelper.FILE_URL.format(
            BOT_TOKEN,
            telegram_file.file_path
        )

        response = requests.get(
            download_url,
            timeout=90
        )

        response.raise_for_status()

        if len(response.content) > MAX_FILE_SIZE:

            raise ValueError(
                "حجم الملف يتجاوز 30 MB."
            )

        if not response.content:

            raise ValueError(
                "الملف فارغ."
            )

        # Send file to UASE platform
        files = {
            "file": (
                filename,
                response.content,
                mime_type
            )
        }

        data = {
            "token": pending["token"],
            "admin_id": admin_id
        }

        result = requests.post(
            f"{PLATFORM_URL}/api/telegram-upload/complete",
            headers={
                "X-UASE-Bridge-Secret": BRIDGE_SECRET
            },
            data=data,
            files=files,
            timeout=120
        )

        try:
            result_data = result.json()
        except ValueError:
            result_data = {}

        if not result.ok:

            error_message = result_data.get(
                "detail",
                "تعذر حفظ الملف في منصة UASE."
            )

            raise RuntimeError(
                str(error_message)
            )

        with _lock:

            _pending.pop(
                message.chat.id,
                None
            )

        bot.send_message(
            message.chat.id,
            "✅ تم إرسال الملف إلى منصة UASE بنجاح!\n\n"
            "ارجع إلى المنصة واضغط «تحديث الملفات» لرؤية الملف."
        )

    except Exception as error:

        print(
            "UASE Telegram bridge error:",
            str(error)
        )

        bot.send_message(
            message.chat.id,
            "❌ لم تكتمل عملية رفع الملف.\n\n"
            f"السبب: {str(error)[:300]}\n\n"
            "يمكنك إعادة إرسال الملف للمحاولة مرة أخرى، "
            "أو إلغاء العملية باستخدام /cancel."
        )

    return True

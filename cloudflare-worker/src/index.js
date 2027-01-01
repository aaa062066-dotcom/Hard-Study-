const TELEGRAM_API = "https://api.telegram.org";
const CALCULATOR_URL = "https://hard-study-bot.aaa062066.workers.dev/calculator/";
const PLATFORM_URL = "https://aaa062066-dotcom-production.up.railway.app";
const BAGHDAD_OFFSET_MINUTES = 180;
let commandMenuCleaned = false;
const replyKeyboardRemoved = new Set();

function json(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json; charset=utf-8" } });
}
function safeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string") return false;
  const x = new TextEncoder().encode(a), y = new TextEncoder().encode(b);
  if (x.length !== y.length) return false;
  let d = 0; for (let i = 0; i < x.length; i++) d |= x[i] ^ y[i];
  return d === 0;
}
async function telegram(env, method, payload) {
  if (!env.TELEGRAM_BOT_TOKEN) throw new Error("TELEGRAM_BOT_TOKEN is not configured");
  const r = await fetch(`${TELEGRAM_API}/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload)
  });
  let data;
  try { data = await r.json(); }
  catch { throw new Error(`Telegram API returned a non-JSON response (HTTP ${r.status})`); }
  if (!r.ok || !data.ok) {
    const error = new Error(`Telegram API request failed: ${method} (${r.status})`);
    error.telegram = {
      http_status: r.status,
      error_code: Number.isInteger(data.error_code) ? data.error_code : null,
      description: typeof data.description === "string" ? data.description.slice(0, 300) : "No description returned"
    };
    throw error;
  }
  return data.result;
}
async function sendMessage(env, chatId, text, replyMarkup, parseMode = null) {
  const payload = { chat_id: chatId, text, disable_web_page_preview: true };
  if (replyMarkup) payload.reply_markup = replyMarkup;
  if (parseMode) payload.parse_mode = parseMode;
  return telegram(env, "sendMessage", payload);
}
async function editMessage(env, chatId, messageId, text, replyMarkup, parseMode = null) {
  const payload = { chat_id: chatId, message_id: messageId, text, disable_web_page_preview: true };
  if (replyMarkup) payload.reply_markup = replyMarkup;
  if (parseMode) payload.parse_mode = parseMode;
  try { return await telegram(env, "editMessageText", payload); }
  catch (error) {
    if (/message is not modified/i.test(error.message || "")) return null;
    return sendMessage(env, chatId, text, replyMarkup, parseMode);
  }
}
async function sendRichMessage(env, chatId, richMessage, replyMarkup) {
  const payload = { chat_id: chatId, rich_message: richMessage };
  if (replyMarkup) payload.reply_markup = replyMarkup;
  return telegram(env, "sendRichMessage", payload);
}
async function editRichMessage(env, chatId, messageId, richMessage, replyMarkup) {
  const payload = { chat_id: chatId, message_id: messageId, rich_message: richMessage };
  if (replyMarkup) payload.reply_markup = replyMarkup;
  try {
    return await telegram(env, "editMessageText", payload);
  } catch (error) {
    const message = String(error?.telegram?.description || error?.message || "").toLowerCase();
    if (message.includes("message is not modified")) return null;
    if (message.includes("message to edit not found") || message.includes("message can't be edited") || message.includes("message_id_invalid")) {
      return sendRichMessage(env, chatId, richMessage, replyMarkup);
    }
    throw error;
  }
}
async function showRichPanel(env, chatId, userId, richMessage, replyMarkup) {
  const row = await env.DB.prepare("SELECT message_id FROM hs_user_panels WHERE telegram_user_id=?")
    .bind(String(userId)).first();
  if (row?.message_id) {
    const result = await editRichMessage(env, chatId, Number(row.message_id), richMessage, replyMarkup);
    if (result?.message_id) {
      await env.DB.prepare("UPDATE hs_user_panels SET chat_id=?,message_id=?,updated_at=CURRENT_TIMESTAMP WHERE telegram_user_id=?")
        .bind(String(chatId), result.message_id, String(userId)).run();
    }
    return result;
  }
  const result = await sendRichMessage(env, chatId, richMessage, replyMarkup);
  if (result?.message_id) {
    await env.DB.prepare("INSERT INTO hs_user_panels(telegram_user_id,chat_id,message_id,updated_at) VALUES(?,?,?,CURRENT_TIMESTAMP) ON CONFLICT(telegram_user_id) DO UPDATE SET chat_id=excluded.chat_id,message_id=excluded.message_id,updated_at=CURRENT_TIMESTAMP")
      .bind(String(userId), String(chatId), result.message_id).run();
  }
  return result;
}
async function movePanelToBottom(env, chatId, userId) {
  const row = await env.DB.prepare("SELECT message_id FROM hs_user_panels WHERE telegram_user_id=?")
    .bind(String(userId)).first();
  if (!row?.message_id) return true;
  try {
    await telegram(env, "deleteMessage", { chat_id: chatId, message_id: Number(row.message_id) });
    await env.DB.prepare("DELETE FROM hs_user_panels WHERE telegram_user_id=?").bind(String(userId)).run();
    return true;
  } catch (error) {
    const description = String(error?.telegram?.description || error?.message || "").toLowerCase();
    if (description.includes("message to delete not found")) {
      await env.DB.prepare("DELETE FROM hs_user_panels WHERE telegram_user_id=?").bind(String(userId)).run();
      return true;
    }
    console.error("Panel relocation failed; keeping its database reference:", JSON.stringify({
      message: error?.message || "Unknown error",
      description: error?.telegram?.description || null
    }));
    return false;
  }
}
async function configureStartMenu(env) {
  const commands = [{ command: "start", description: "إبدأ" }];
  let commandsSet = false;
  try {
    await telegram(env, "setMyCommands", { commands });
    await telegram(env, "setMyCommands", {
      commands,
      scope: { type: "all_private_chats" },
      language_code: "ar"
    });
    commandsSet = true;
  } catch (error) {
    console.error("Could not configure /start command:", JSON.stringify({
      message: error?.message || "Unknown error",
      description: error?.telegram?.description || null
    }));
  }
  let menuSet = false;
  try {
    await telegram(env, "setChatMenuButton", { menu_button: { type: "commands" } });
    menuSet = true;
  } catch (error) {
    console.error("Could not replace Student Portal menu button:", JSON.stringify({
      message: error?.message || "Unknown error",
      description: error?.telegram?.description || null
    }));
  }
  return commandsSet && menuSet;
}
async function removeLegacyReplyKeyboard(env, chatId) {
  const key = String(chatId);
  if (replyKeyboardRemoved.has(key)) return;
  try {
    const notice = await telegram(env, "sendMessage", {
      chat_id: chatId,
      text: "\u2063",
      disable_notification: true,
      reply_markup: { remove_keyboard: true }
    });
    if (notice?.message_id) {
      try {
        await telegram(env, "deleteMessage", { chat_id: chatId, message_id: notice.message_id });
      } catch (error) {
        console.error("Could not delete temporary keyboard-removal message:", error?.message || "Unknown error");
      }
    }
    replyKeyboardRemoved.add(key);
  } catch (error) {
    console.error("Could not remove legacy reply keyboard:", error?.message || "Unknown error");
  }
}
async function showPanel(env,chatId,userId,text,replyMarkup,parseMode=null) {
  const row=await env.DB.prepare("SELECT message_id FROM hs_user_panels WHERE telegram_user_id=?")
    .bind(String(userId)).first();
  if(row?.message_id) {
    const result=await editMessage(env,chatId,Number(row.message_id),text,replyMarkup,parseMode);
    if(result?.message_id) await env.DB.prepare("UPDATE hs_user_panels SET chat_id=?,message_id=?,updated_at=CURRENT_TIMESTAMP WHERE telegram_user_id=?")
      .bind(String(chatId),result.message_id,String(userId)).run();
    return result;
  }
  const result=await sendMessage(env,chatId,text,replyMarkup,parseMode);
  if(result?.message_id) await env.DB.prepare(`INSERT INTO hs_user_panels(telegram_user_id,chat_id,message_id,updated_at) VALUES(?,?,?,CURRENT_TIMESTAMP)
    ON CONFLICT(telegram_user_id) DO UPDATE SET chat_id=excluded.chat_id,message_id=excluded.message_id,updated_at=CURRENT_TIMESTAMP`)
    .bind(String(userId),String(chatId),result.message_id).run();
  return result;
}
async function answerCallback(env, id, text = "") {
  return telegram(env, "answerCallbackQuery", { callback_query_id: id, ...(text ? { text } : {}) });
}
function homeKeyboard(env, workerOrigin) {
  const calculatorUrl = `${workerOrigin}/calculator/`;
  return { inline_keyboard: [
    [{ text: "📝 قائمة المهام", callback_data: "nav:tasks" }, { text: "🧮 الحاسبة العلمية", web_app: { url: calculatorUrl } }],
    [{ text: "📄 أدوات PDF📑", callback_data: "pdf:menu" }],
    [{ text: "منصة UASE التعليمية ✈️", web_app: { url: PLATFORM_URL } }]
  ] };
}
function pdfKeyboard() {
  return { inline_keyboard: [
    [{ text: "🌐 فتح أدوات PDF من الموقع", web_app: { url: "https://hard-study-bot.aaa062066.workers.dev/pdf-tools/" } }],
    [{ text: "🗜️ ضغط ملف PDF📑", callback_data: "pdf:op:compress" }, { text: "إستخراج نص من PDF📑", callback_data: "pdf:op:extract_text" }],
    [{ text: "📎 دمج ملفات PDF📑", callback_data: "pdf:op:merge" }, { text: "✂️ تقسيم ملف PDF📑", callback_data: "pdf:op:split" }],
    [{ text: "🖼️ إنشاء ملف PDF📑 من صور", callback_data: "pdf:op:images_to_pdf" }],
    [{ text: "من نص إلى PDF📑", callback_data: "pdf:op:text_to_pdf" }, { text: "📝 إنشاء Word من نص", callback_data: "pdf:op:text_to_word" }],
    [{ text: "من PDF📑 إلى Word", callback_data: "pdf:op:pdf_to_word" }],
    [{ text: "من Word إلى PDF📑", callback_data: "pdf:op:word_to_pdf" }],
    [{ text: "🔎 OCR للملفات الممسوحة", callback_data: "pdf:op:ocr" }],
    [{ text: "🏠 الرئيسية", callback_data: "nav:home" }]
  ] };
}
const PDF_PROMPTS = {
  compress: "🗜️ أرسل ملف PDF📑 الذي تريد ضغطه. الحد الأقصى 10 MB.",
  merge: "📎 أرسل ملفي PDF📑 أو أكثر واحداً تلو الآخر، ثم اضغط دمج الملفات.",
  split: "✂️ أرسل نطاق الصفحات أولاً، مثل 1-5 أو 3-3.",
  extract_text: "📃 أرسل ملف PDF📑 لاستخراج النص منه. الحد الأقصى 10 MB.",
  images_to_pdf: "🖼️ أرسل صورة بصيغة JPG أو PNG لإنشاء ملف PDF📑 منها. الحد الأقصى 10 MB.",
  text_to_pdf: "✍️ أرسل النص أو ملف TXT. سأعرض لك معاينة كاملة لملف PDF📑 أولاً، ثم تستطيع تعديل التنسيق ومراجعتها قبل الإنشاء.",
  text_to_word: "📝 أرسل النص أو ملف TXT. سأعرض لك معاينة كاملة للملف، ويمكنك تعديل التنسيق ومراجعته قبل إنشاء مستند وورد.",
  pdf_to_word: "📕 أرسل ملف PDF📑 كمستند. سأحوّله إلى مستند وورد مع الحفاظ على تنسيق الصفحات قدر الإمكان.",
  word_to_pdf: "📘 تحويل مستند وورد إلى PDF📑 متوقف حالياً، لعدم توفر محرك تحويل مجاني لهذه العملية.",
  ocr: "🔎 أرسل ملف PDF📑 ممسوحاً ضوئياً لإجراء OCR. تتطلب هذه العملية محرك OCR مجاني مضبوط."
};
const DEFAULT_PDF_ROUTER_URL = "https://hard-study-pdf-router-production.up.railway.app";

async function callPdfRouter(env, operation, fields, upload) {
  let base = String(env.PDF_ROUTER_URL || DEFAULT_PDF_ROUTER_URL);
  while (base.endsWith("/")) base = base.slice(0, -1);
  if (!base || !env.PDF_ROUTER_TOKEN) throw new Error("خدمة التحويل غير مرتبطة بالكامل. تحقق من إعدادات النسخة التجريبية.");
  const form = new FormData();
  for (const [key, value] of Object.entries(fields || {})) form.append(key, String(value));
  if (Array.isArray(upload)) {
    for (const item of upload) form.append(item.field || "files", new Blob([item.bytes], { type: item.type || "application/pdf" }), item.name || "file.pdf");
  } else if (upload) form.append(upload.field || "file", new Blob([upload.bytes], { type: upload.type || "application/octet-stream" }), upload.name || "file.bin");
  const routerOperation = ({
    images_to_pdf: "images-to-pdf",
    text_to_pdf: "text-to-pdf",
    text_to_word: "text-to-word",
    extract_text: "extract-text",
    pdf_to_word: "pdf-to-word",
    word_to_pdf: "word-to-pdf",
    remote_compress: "remote-compress",
    split_ranges: "split-ranges"
  })[operation] || operation;
  const endpoint = base + "/v1/" + routerOperation;
  const makeForm = () => {
    const retryForm = new FormData();
    for (const [key, value] of Object.entries(fields || {})) retryForm.append(key, String(value));
    if (Array.isArray(upload)) {
      for (const item of upload) retryForm.append(item.field || "files", new Blob([item.bytes], { type: item.type || "application/pdf" }), item.name || "file.pdf");
    } else if (upload) {
      retryForm.append(upload.field || "file", new Blob([upload.bytes], { type: upload.type || "application/octet-stream" }), upload.name || "file.bin");
    }
    return retryForm;
  };
  // Railway may put this free service to sleep. Wake it through its cheap
  // health endpoint before sending a potentially large multipart request.
  // A 502 from the router's PDF converter is an application error, not a cold-start signal.
  // Do not repeat the expensive conversion; surface its diagnostic detail immediately.
  const retryable = new Set([503, 504]);
  const delays = [1500, 3500, 7000];
  let lastResponse = null;
  let lastNetworkError = null;
  let routerReady = false;
  for (let attempt = 0; attempt < 4; attempt++) {
    try {
      if (!routerReady) {
        const health = await fetch(base + "/health", { headers: { "X-PDF-Router-Token": env.PDF_ROUTER_TOKEN } });
        if (health.ok) {
          routerReady = true;
        } else if (retryable.has(health.status)) {
          lastResponse = health;
          if (attempt < 3) { await new Promise(resolve => setTimeout(resolve, delays[attempt])); continue; }
        } else {
          throw new Error("تعذر تهيئة خدمة التحويل (HTTP " + health.status + ").");
        }
      }
      if (!routerReady) continue;
      const response = await fetch(endpoint, {
        method: "POST",
        headers: { "X-PDF-Router-Token": env.PDF_ROUTER_TOKEN },
        body: makeForm()
      });
      if (response.ok) return { response, bytes: await response.arrayBuffer() };
      if (retryable.has(response.status) && attempt < 3) {
        lastResponse = response;
        await new Promise(resolve => setTimeout(resolve, delays[attempt]));
        continue;
      }
      let detail = "";
      try {
        const body = await response.json();
        detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail || body);
      } catch { detail = await response.text().catch(() => ""); }
      if (response.status === 503) throw new Error("تعذرت المعالجة مؤقتاً لأن خدمة التحويل لم تصبح جاهزة بعد أو أن محرك هذه العملية غير متاح. حاول مرة أخرى بعد لحظات.");
      if (response.status === 401 || response.status === 403) throw new Error("تعذر التحقق من اتصال خدمة التحويل. تحقق من المفتاح السري للنسخة التجريبية.");
      throw new Error((detail || ("تعذرت المعالجة (HTTP " + response.status + ").")).slice(0, 350));
    } catch (error) {
      if (error instanceof Error && /فشل التحقق|تعذرت المعالجة|محرك هذه العملية/.test(error.message)) throw error;
      lastNetworkError = error;
      if (attempt < 3) {
        await new Promise(resolve => setTimeout(resolve, delays[attempt]));
        continue;
      }
    }
  }
  if (lastResponse) throw new Error("خدمة التحويل لم تستجب بعد محاولات إعادة الاتصال (HTTP " + lastResponse.status + "). انتظر قليلاً ثم أعد المحاولة.");
  throw new Error("تعذر الاتصال بخدمة التحويل بعد عدة محاولات: " + String(lastNetworkError?.message || "اتصال غير متاح").slice(0, 180));
}
async function sendTelegramDocument(env, chatId, bytes, filename, mimeType) {
  const form = new FormData();
  form.append("chat_id", String(chatId));
  form.append("document", new Blob([bytes], { type: mimeType || "application/octet-stream" }), filename || "result.bin");
  const response = await fetch(`${TELEGRAM_API}/bot${env.TELEGRAM_BOT_TOKEN}/sendDocument`, { method: "POST", body: form });
  let data;
  try { data = await response.json(); } catch { throw new Error("تعذر إرسال الملف الناتج إلى تيليجرام."); }
  if (!response.ok || !data.ok) throw new Error(data.description || "تعذر إرسال الملف الناتج.");
  return data.result;
}
async function telegramFileBytes(env, fileId) {
  const info = await telegram(env, "getFile", { file_id: fileId });
  if (!info?.file_path) throw new Error("تعذر العثور على الملف في تيليجرام.");
  const response = await fetch(`${TELEGRAM_API}/file/bot${env.TELEGRAM_BOT_TOKEN}/${info.file_path}`);
  if (!response.ok) throw new Error("تعذر تنزيل الملف من تيليجرام.");
  return response.arrayBuffer();
}
async function processPdfMessage(env, message, operation) {
  const operationParts=String(operation).split(":");
  const baseOperation=operationParts[0], requestedColorMode=operationParts[1];
  let layoutOptions={}, splitRange=null;
  if(baseOperation==="split"&&operationParts.length>=3) {
    splitRange={start_page:Number(operationParts[1]),end_page:Number(operationParts[2])};
    operation="split";
  } else {
    if(["text_to_pdf","text_to_word","pdf_to_word"].includes(baseOperation)&&operationParts.length>2) {
      try { layoutOptions=JSON.parse(operationParts.slice(2).join(":")); }
      catch { throw new Error("تعذر قراءة إعدادات التنسيق. أعد اختيار النمط."); }
    }
    operation=baseOperation;
  }
  const colorMode=requestedColorMode==="mono"?"mono":"multi";
  const chatId = message.chat.id, userId = message.from.id;
  try {
    if (operation === "merge") {
      const file = message.document;
      if (!file?.file_id || !String(file.file_name || "").toLowerCase().endsWith(".pdf")) throw new Error("أرسل ملف PDF📑 كمستند.");
      if (Number(file.file_size || 0) > 10 * 1024 * 1024) throw new Error("الحد الأقصى لكل ملف 10 MB.");
      const row = await env.DB.prepare("SELECT files_json FROM hs_pdf_merge_sessions WHERE telegram_user_id=?").bind(String(userId)).first();
      const files = JSON.parse(row?.files_json || "[]");
      const total = files.reduce((sum, item) => sum + Number(item.file_size || 0), 0) + Number(file.file_size || 0);
      if (total > 15 * 1024 * 1024) throw new Error("مجموع ملفات الدمج يجب ألا يتجاوز 15 MB.");
      files.push({ file_id: file.file_id, file_name: file.file_name, file_size: Number(file.file_size || 0) });
      await env.DB.prepare("INSERT INTO hs_pdf_merge_sessions(telegram_user_id,files_json,updated_at) VALUES(?,?,CURRENT_TIMESTAMP) ON CONFLICT(telegram_user_id) DO UPDATE SET files_json=excluded.files_json,updated_at=CURRENT_TIMESTAMP").bind(String(userId), JSON.stringify(files)).run();
      await showPanel(env, chatId, userId, "✅ تمت إضافة الملف رقم " + files.length + ". أرسل ملفاً آخر أو اضغط دمج الملفات.", { inline_keyboard: [[{ text: "📎 دمج الملفات", callback_data: "pdf:merge:finish" }, { text: "❌ إلغاء", callback_data: "pdf:cancel" }]] });
      return;
    }
    if (operation === "text_to_pdf" || operation === "text_to_word") {
      let textValue = message.text || "";
      if (!textValue && message.document) {
        const doc = message.document;
        if (!String(doc.file_name || "").toLowerCase().endsWith(".txt")) throw new Error("أرسل ملف TXT فقط أو أرسل النص مباشرةً.");
        if (Number(doc.file_size || 0) > 10 * 1024 * 1024) throw new Error("الحد الأقصى 10 MB.");
        const bytes = await telegramFileBytes(env, doc.file_id);
        textValue = new TextDecoder("utf-8").decode(bytes);
      }
      if (!textValue.trim()) throw new Error("لم يصل نص صالح. أرسل النص أو ملف TXT.");
      await saveWordPreview(env,chatId,userId,textValue,message.document?.file_name || "document.txt",operation+":"+colorMode+":"+JSON.stringify(layoutOptions));
      return;
    }

    let file = message.document || null;
    let isPhoto = false;
    if (operation === "images_to_pdf" && Array.isArray(message.photo) && message.photo.length) {
      file = message.photo[message.photo.length - 1];
      isPhoto = true;
    }
    if (!file?.file_id) throw new Error("أرفق الملف المطلوب كمستند أو صورة.");
    const maxFileBytes = operation === "pdf_to_word" ? 19 * 1024 * 1024 : 10 * 1024 * 1024;
    if (Number(file.file_size || 0) > maxFileBytes) throw new Error(operation === "pdf_to_word" ? "الحد الأقصى لملف PDF📑 المراد تحويله إلى وورد هو 19 MB." : "الحد الأقصى للملف 10 MB.");
    let filename = isPhoto ? "image.jpg" : String(file.file_name || "upload.bin");
    const lower = filename.toLowerCase();
    if (["compress", "extract_text", "pdf_to_word", "ocr", "split"].includes(operation) && !lower.endsWith(".pdf")) throw new Error("هذه العملية تقبل ملفات PDF📑 فقط.");
    if (operation === "word_to_pdf" && ![".doc", ".docx", ".odt", ".rtf"].some(ext => lower.endsWith(ext))) throw new Error("أرسل مستند وورد بصيغة DOC أو DOCX أو ODT أو RTF.");
    if (operation === "images_to_pdf" && !isPhoto && !String(file.mime_type || "").startsWith("image/") && ![".png", ".jpg", ".jpeg", ".webp"].some(ext => lower.endsWith(ext))) throw new Error("أرسل صورة JPG أو PNG أو WEBP.");
    const bytes = await telegramFileBytes(env, file.file_id);
    await showPanel(env, chatId, userId, "⏳ وصل الملف. بدأت المعالجة...");
    const upload = { field: operation === "images_to_pdf" ? "files" : "file", bytes, name: filename,
      type: isPhoto ? "image/jpeg" : (file.mime_type || "application/octet-stream") };
    const { response, bytes: result } = await callPdfRouter(env, operation, splitRange || {}, upload);
    if (operation === "pdf_to_word" && (result.byteLength < 500 || new Uint8Array(result, 0, 2)[0] !== 0x50 || new Uint8Array(result, 0, 2)[1] !== 0x4b)) throw new Error("لم تُرجع خدمة التحويل مستند وورد صالحاً.");
    if (operation === "extract_text") {
      const extracted = new TextDecoder("utf-8").decode(result).trim();
      if (!extracted) throw new Error("لم يُعثر على نص داخل الملف.");
      for (let i = 0; i < extracted.length; i += 3500) await sendMessage(env, chatId, extracted.slice(i, i + 3500));
    } else {
      const disposition = response.headers.get("content-disposition") || "";
      const match = disposition.match(/filename="?([^";]+)"?/i);
      const outputName = match?.[1] || (operation === "images_to_pdf" ? "images.pdf" : "processed.pdf");
      const mime = operation === "text_to_pdf" || operation === "word_to_pdf" || operation === "compress" || operation === "split" || operation === "images_to_pdf" || operation === "ocr"
        ? "application/pdf"
        : operation === "text_to_word" || operation === "pdf_to_word"
          ? "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
          : "application/octet-stream";
      await sendTelegramDocument(env, chatId, result, outputName, mime);
    }
    await setState(env.DB, userId, "");
    await showPanel(env, chatId, userId, "✅ اكتملت المعالجة بنجاح.", pdfKeyboard());
  } catch (error) {
    await setState(env.DB, userId, operation === "merge" ? "pdf:merge" : "");
    await showPanel(env, chatId, userId, "⚠️ " + (error?.message || "تعذرت معالجة الملف."), pdfKeyboard());
  }
}

function homeText() {
  return "هلا بيك في بوت مُساعد المهندس ✈️\n\nمساعدك الدراسي في مكان واحد. اختر الخدمة التي تريدها من الأزرار أدناه.";
}
function homeButton() { return [[{ text: "🏠 الرئيسية", callback_data: "nav:home" }]]; }
function commandOf(text = "") {
  const m = text.trim().match(/^\/([a-z0-9_]+)(?:@\w+)?(?:\s+([\s\S]*))?$/i);
  return m ? { command: m[1].toLowerCase(), argument: (m[2] || "").trim() } : null;
}
export function normalizeDigits(value) {
  return String(value || "").replace(/[٠-٩۰-۹]/g, d => "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹".indexOf(d) < 10
    ? String("٠١٢٣٤٥٦٧٨٩".indexOf(d)) : String("۰۱۲۳۴۵۶۷۸۹".indexOf(d)));
}
const MONTHS = {
  "يناير":1,"كانون الثاني":1,"فبراير":2,"شباط":2,"مارس":3,"آذار":3,"اذار":3,
  "ابريل":4,"أبريل":4,"نيسان":4,"مايو":5,"أيار":5,"ايار":5,"يونيو":6,"حزيران":6,
  "يوليو":7,"تموز":7,"أغسطس":8,"اغسطس":8,"آب":8,"اب":8,"سبتمبر":9,"أيلول":9,"ايلول":9,
  "أكتوبر":10,"اكتوبر":10,"تشرين الأول":10,"تشرين الاول":10,"نوفمبر":11,"تشرين الثاني":11,
  "ديسمبر":12,"كانون الأول":12,"كانون الاول":12,
  "january":1,"february":2,"march":3,"april":4,"may":5,"june":6,"july":7,"august":8,
  "september":9,"october":10,"november":11,"december":12
};
function baghdadToday() {
  const d = new Date(Date.now() + BAGHDAD_OFFSET_MINUTES * 60000);
  return { y: d.getUTCFullYear(), m: d.getUTCMonth()+1, d: d.getUTCDate() };
}
function isoDate(y,m,d) {
  const dt = new Date(Date.UTC(y,m-1,d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth()+1 !== m || dt.getUTCDate() !== d) throw new Error("التاريخ غير صحيح.");
  return `${y}-${String(m).padStart(2,"0")}-${String(d).padStart(2,"0")}`;
}
function nextDate(day, month, year) {
  const t = baghdadToday(); let y = year || t.y;
  let result = isoDate(y, month, day);
  if (!year && result < isoDate(t.y,t.m,t.d)) result = isoDate(t.y+1,month,day);
  return result;
}
export function parseTaskDetails(raw) {
  let value = normalizeDigits(raw).trim(), due = "", priority = null, span = null, dateMatch = null;
  const names = Object.keys(MONTHS).sort((a,b)=>b.length-a.length);
  const monthAlt = names.map(x=>x.replace(/[.*+?^${}()|[\]\\]/g,"\\$&")).join("|");
  const named = new RegExp(`(?<!\\w)(?:(\\d{1,2})\\s*(?:من\\s+)?(${monthAlt})|(${monthAlt})\\s*(\\d{1,2})?)(?:\\s+(\\d{4}))?(?!\\w)`,"i").exec(value);
  if (named) {
    const day = Number(named[1] || named[4] || 1), monthName = named[2] || named[3];
    const month = MONTHS[monthName.toLowerCase()] || MONTHS[monthName];
    dateMatch = { date: nextDate(day,month,named[5] ? Number(named[5]) : null), index:named.index, length:named[0].length };
  } else {
    const iso = /(?<!\d)(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?!\d)/.exec(value);
    const numeric = /(?<!\d)(\d{1,2})[-/](\d{1,2})(?:[-/](\d{4}))?(?!\d)/.exec(value);
    const m = iso || numeric;
    if (m) {
      const date = iso ? isoDate(Number(m[1]),Number(m[2]),Number(m[3])) : nextDate(Number(m[1]),Number(m[2]),m[3] ? Number(m[3]) : null);
      dateMatch = { date,index:m.index,length:m[0].length };
    }
  }
  if (dateMatch) {
    due = dateMatch.date;
    value = value.slice(0,dateMatch.index) + " " + value.slice(dateMatch.index+dateMatch.length);
    const tm = /(?:الساعة\s*)?([01]?\d|2[0-3]):([0-5]\d)/.exec(value);
    if (tm) {
      due += ` ${String(Number(tm[1])).padStart(2,"0")}:${tm[2]}`;
      value = value.slice(0,tm.index) + " " + value.slice(tm.index+tm[0].length);
    }
  }
  let pm = /(?:الأهمية|اهمية|priority)\s*[:=]?\s*([1-5])|⭐{1,5}/i.exec(value);
  if (!pm && due) pm = /(?:[/|،,;]\s*|\s+)([1-5])\s*$/.exec(value);
  if (pm) {
    priority = pm[0].includes("⭐") ? pm[0].match(/⭐/g).length : Number(pm[1] || pm[0].match(/[1-5]/)?.[0]);
    value = value.slice(0,pm.index) + " " + value.slice(pm.index+pm[0].length);
  }
  const title = value.replace(/[/|،,;]+/g," ").replace(/\s+/g," ").trim().replace(/^[-_:]+|[-_:]+$/g,"");
  if (!title) throw new Error("اسم المهمة مطلوب.");
  return { title:title.slice(0,160), due, priority:priority ?? 0 };
}
export function parseDurationMinutes(raw) {
  const value = normalizeDigits(raw).toLowerCase();
  const m = /(\d+)?\s*(دقيقة|دقائق|دقيقه|دقايق|minute|minutes|min|ساعتين|ساعتان|ساعة|ساعات|ساعه|hour|hours|hr|يومين|يوم|أيام|ايام|day|days|أسبوعين|اسبوعين|أسبوع|اسبوع|أسابيع|اسابيع|week|weeks|شهرين|شهر|أشهر|اشهر|month|months|سنتين|سنة|سنوات|year|years)/i.exec(value);
  if (!m || Number(m[1] || 1) < 1) throw new Error("اكتب مدة صحيحة، مثل 15 دقيقة أو ساعتين أو 3 أيام.");
  const factors = {
    "دقيقة":1,"دقائق":1,"دقيقه":1,"دقايق":1,"minute":1,"minutes":1,"min":1,
    "ساعة":60,"ساعات":60,"ساعه":60,"ساعتين":120,"ساعتان":120,"hour":60,"hours":60,"hr":60,
    "يوم":1440,"أيام":1440,"ايام":1440,"يومين":2880,"day":1440,"days":1440,
    "أسبوع":10080,"اسبوع":10080,"أسابيع":10080,"اسابيع":10080,"أسبوعين":20160,"اسبوعين":20160,"week":10080,"weeks":10080,
    "شهر":43200,"أشهر":43200,"اشهر":43200,"شهرين":86400,"month":43200,"months":43200,
    "سنة":525600,"سنوات":525600,"سنتين":1051200,"year":525600,"years":525600
  };
  return Number(m[1] || 1) * factors[m[2].toLowerCase()];
}
async function ensureTables(db) {
  // All schema creation is additive. Existing Production rows and tables are never dropped or rebuilt.
  // Keeping the base schema self-healing also lets isolated Cloudflare Preview databases start empty.
  await db.batch([
    db.prepare(`CREATE TABLE IF NOT EXISTS hs_users (
      telegram_user_id TEXT PRIMARY KEY, username TEXT NOT NULL DEFAULT '', first_name TEXT NOT NULL DEFAULT '',
      first_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, last_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )`),
    db.prepare(`CREATE TABLE IF NOT EXISTS hs_tasks (
      id INTEGER PRIMARY KEY AUTOINCREMENT, telegram_user_id TEXT NOT NULL, title TEXT NOT NULL,
      due_text TEXT NOT NULL DEFAULT '', priority INTEGER NOT NULL DEFAULT 3 CHECK(priority BETWEEN 0 AND 5),
      is_done INTEGER NOT NULL DEFAULT 0 CHECK(is_done IN (0,1)), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      FOREIGN KEY(telegram_user_id) REFERENCES hs_users(telegram_user_id)
    )`),
    db.prepare(`CREATE TABLE IF NOT EXISTS hs_processed_updates (
      update_id INTEGER PRIMARY KEY, status TEXT NOT NULL CHECK(status IN ('processing','processed','failed')),
      started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, processed_at TEXT
    )`),
    db.prepare("CREATE INDEX IF NOT EXISTS hs_tasks_user_status ON hs_tasks(telegram_user_id,is_done,id DESC)"),
    db.prepare("CREATE INDEX IF NOT EXISTS hs_processed_updates_status_started ON hs_processed_updates(status,started_at)"),
    db.prepare(`CREATE TABLE IF NOT EXISTS hs_user_states (
      telegram_user_id TEXT PRIMARY KEY, state TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )`),
    db.prepare(`CREATE TABLE IF NOT EXISTS hs_task_reminder_settings (
      id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL, telegram_user_id TEXT NOT NULL,
      offset_minutes INTEGER NOT NULL, disable_notification INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )`),
    db.prepare(`CREATE TABLE IF NOT EXISTS hs_task_reminder_queue (
      id INTEGER PRIMARY KEY AUTOINCREMENT, setting_id INTEGER NOT NULL, task_id INTEGER NOT NULL,
      telegram_user_id TEXT NOT NULL, remind_at TEXT NOT NULL, sent_at TEXT NOT NULL DEFAULT '',
      last_attempt_at TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0,
      UNIQUE(setting_id,remind_at)
    )`),
    db.prepare("CREATE INDEX IF NOT EXISTS hs_task_reminder_queue_due ON hs_task_reminder_queue(sent_at,remind_at,last_attempt_at)"),
    db.prepare(`CREATE TABLE IF NOT EXISTS hs_user_panels (
      telegram_user_id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, message_id INTEGER NOT NULL,
      updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )`),
    db.prepare(`CREATE TABLE IF NOT EXISTS hs_pdf_merge_sessions (
      telegram_user_id TEXT PRIMARY KEY, files_json TEXT NOT NULL DEFAULT '[]', updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )`),
    db.prepare(`CREATE TABLE IF NOT EXISTS hs_pdf_pending_word (
      telegram_user_id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, text_value TEXT NOT NULL,
      source_name TEXT NOT NULL DEFAULT 'document', operation TEXT NOT NULL,
      updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )`)
  ]);
}
async function setState(db,userId,state) {
  if (state) await db.prepare(`INSERT INTO hs_user_states(telegram_user_id,state,updated_at) VALUES(?,?,CURRENT_TIMESTAMP)
    ON CONFLICT(telegram_user_id) DO UPDATE SET state=excluded.state,updated_at=CURRENT_TIMESTAMP`).bind(String(userId),state).run();
  else await db.prepare("DELETE FROM hs_user_states WHERE telegram_user_id=?").bind(String(userId)).run();
}
async function getState(db,userId) {
  const row=await db.prepare("SELECT state FROM hs_user_states WHERE telegram_user_id=?").bind(String(userId)).first();
  return row?.state || "";
}
function safePdfFilename(value, fallback = "document", extension = "docx") {
  const clean = String(value || "").trim().replace(/\.[^.]+$/, "")
    .replace(/[^\w.\-\u0600-\u06ff ]+/g, "_").replace(/[ .]+$/g, "").slice(0, 80);
  return (clean || fallback) + "." + (extension === "pdf" ? "pdf" : "docx");
}
function pendingDocumentFields(row) {
  const parts=String(row.operation||"text_to_word:multi").split(":");
  const sourceOperation=parts[0], colorMode=parts[1]==="mono"?"mono":"multi";
  let layoutOptions={};
  if(parts.length>2) { try { layoutOptions=JSON.parse(parts.slice(2).join(":")); } catch { throw new Error("إعدادات التنسيق غير صالحة. أعد العملية."); } }
  return {sourceOperation,colorMode,layoutOptions};
}
async function previewPendingDocument(env,chatId,userId) {
  const row=await env.DB.prepare("SELECT text_value,source_name,operation FROM hs_pdf_pending_word WHERE telegram_user_id=?").bind(String(userId)).first();
  if(!row) throw new Error("انتهت جلسة المعاينة. أعد إرسال النص أو ملف PDF📑.");
  const {sourceOperation,colorMode,layoutOptions}=pendingDocumentFields(row);
  const kind=sourceOperation==="text_to_pdf"?"PDF📑":"وورد";
  await showPanel(env,chatId,userId,"⏳ جارٍ تحضير المستند وإعداد المعاينة...");
  const fields={text:row.text_value,font_size:layoutOptions.font_size||12,color_mode:colorMode,
    title_size:layoutOptions.title_size||18,h1_size:layoutOptions.h1_size||16,h2_size:layoutOptions.h2_size||14,
    page_size:layoutOptions.page_size||"A4",orientation:layoutOptions.orientation||"auto",
    margin_top:layoutOptions.margin_top||2,margin_bottom:layoutOptions.margin_bottom||2,
    margin_left:layoutOptions.margin_left||2,margin_right:layoutOptions.margin_right||2,
    line_spacing:layoutOptions.line_spacing||1.15,paragraph_spacing:layoutOptions.paragraph_spacing??4,
    border_style:layoutOptions.border_style||"none",border_width:layoutOptions.border_width||1,
    border_color:layoutOptions.border_color||"#1F4E79",page_number_position:layoutOptions.page_number_position||"none",alignment:layoutOptions.alignment||"auto",
    title_color:layoutOptions.title_color||"",h1_color:layoutOptions.h1_color||"",h2_color:layoutOptions.h2_color||"",body_color:layoutOptions.body_color||"",
    inline_styles:JSON.stringify(layoutOptions.inline_styles||[]),
    font_name:layoutOptions.font_name||"Arial",heading_overrides:JSON.stringify(layoutOptions.heading_overrides||{})};
  const {bytes}=await callPdfRouter(env,"text_to_pdf",fields,null);
  const base=String(row.source_name||"document").replace(/\.[^.]+$/,"").replace(/[^\\w\\u0600-\\u06ff -]/g,"_").slice(0,55)||"document";
  const modeLabel=colorMode==="mono"?"لون موحّد":"ألوان متعددة";
  const layoutLabel=(layoutOptions.font_name||"Arial")+" · "+(layoutOptions.font_size||12)+" pt · "+(layoutOptions.page_size||"A4");
  await showPanel(env,chatId,userId,"✅ اكتملت المعاينة، جارٍ إرسال ملف PDF📑...");
  await sendTelegramDocument(env,chatId,bytes,"معاينة_"+base+".pdf","application/pdf");
  await showPanel(env,chatId,userId,"📄 معاينة كاملة للملف: "+kind+"\n\nافتح ملف PDF📑 المرفق لمراجعة جميع الصفحات.\n\nنمط التنسيق: "+modeLabel+"\nالإعدادات: "+layoutLabel,{inline_keyboard:[
    [{text:"🧠 التنسيق الذكي",callback_data:"pdf:smart:menu"}],
    [{text:"📝 صفحة التحرير المباشر",web_app:{url:"https://hard-study-restore-main-menu-hard-study-bot.aaa062066.workers.dev/pdf-editor/"}}],
    [{text:"✅ اعتماد وإنشاء "+kind,callback_data:"pdf:word:approve"}],
    [{text:"رجوع🔙",callback_data:"pdf:menu"}]
  ]});
}
async function validatePdfEditorInitData(initData, botToken) {
  if (typeof initData !== "string" || !initData || !botToken) return null;
  const params = new URLSearchParams(initData);
  const suppliedHash = params.get("hash") || "";
  if (!/^[a-f0-9]{64}$/i.test(suppliedHash)) return null;
  params.delete("hash");
  const authDate = Number(params.get("auth_date") || 0);
  if (!Number.isFinite(authDate) || Math.abs(Date.now()/1000-authDate) > 86400) return null;
  const checkString = [...params.entries()].sort(([a],[b])=>a<b?-1:a>b?1:0).map(([k,v])=>k+"="+v).join("\n");
  const encoder = new TextEncoder();
  // Telegram Bot-token validation: HMAC key is the literal "WebAppData",
  // and the message is the bot token (not the other way around).
  const tokenKey = await crypto.subtle.importKey("raw",encoder.encode("WebAppData"),{name:"HMAC",hash:"SHA-256"},false,["sign"]);
  const secret = await crypto.subtle.sign("HMAC",tokenKey,encoder.encode(botToken));
  const dataKey = await crypto.subtle.importKey("raw",secret,{name:"HMAC",hash:"SHA-256"},false,["sign"]);
  const digest = new Uint8Array(await crypto.subtle.sign("HMAC",dataKey,encoder.encode(checkString)));
  const calculated = [...digest].map(v=>v.toString(16).padStart(2,"0")).join("");
  if (!safeEqual(calculated.toLowerCase(),suppliedHash.toLowerCase())) return null;
  try {
    const user = JSON.parse(params.get("user") || "{}");
    return Number.isSafeInteger(Number(user.id)) && Number(user.id)>0 ? Number(user.id) : null;
  } catch { return null; }
}
function clampEditorOptions(input) {
  const n=(key,fallback,min,max)=>Math.min(max,Math.max(min,Number.isFinite(Number(input?.[key]))?Number(input[key]):fallback));
  const margin=n("margin",2,0.5,4);
  return {
    font_name:["Arial","Times New Roman","Calibri","Georgia","Garamond","Verdana","Tahoma","Courier New","DejaVu Sans","Liberation Serif","Cambria","Book Antiqua","Palatino Linotype","Century Gothic","Trebuchet MS","Comic Sans MS","Brush Script MT","Impact"].includes(input?.font_name)?input.font_name:"Arial",
    font_size:n("font_size",12,1,72),title_size:n("title_size",18,1,72),
    h1_size:n("h1_size",16,1,72),h2_size:n("h2_size",14,1,72),
    page_size:input?.page_size==="LETTER"?"LETTER":"A4",
    orientation:["portrait","landscape","auto"].includes(input?.orientation)?input.orientation:"auto",
    margin_top:n("margin_top",margin,0.5,4),margin_bottom:n("margin_bottom",margin,0.5,4),
    margin_left:n("margin_left",margin,0.5,4),margin_right:n("margin_right",margin,0.5,4),
    line_spacing:n("line_spacing",1.15,0.8,2),paragraph_spacing:n("paragraph_spacing",4,0,20),
    border_style:["none","simple","double","triple","dotted","dashed","dash-dot","wave","double-wave","thin-thick","thick-thin","thin-thick-thin","inset","outset","decorative","shadow"].includes(input?.border_style)?input.border_style:"none",
    border_width:n("border_width",1,0.5,4),
    border_color:/^#[0-9a-f]{6}$/i.test(input?.border_color||"")?input.border_color:"#1F4E79",
    page_number_position:["none","top-left","top-center","top-right","bottom-left","bottom-center","bottom-right"].includes(input?.page_number_position)?input.page_number_position:"none",
    alignment:["auto","right","left","center","justify"].includes(input?.alignment)?input.alignment:"auto",
    title_color:/^#[0-9a-f]{6}$/i.test(input?.title_color||"")?input.title_color:"#000000",
    h1_color:/^#[0-9a-f]{6}$/i.test(input?.h1_color||"")?input.h1_color:"#000000",
    h2_color:/^#[0-9a-f]{6}$/i.test(input?.h2_color||"")?input.h2_color:"#000000",
    body_color:/^#[0-9a-f]{6}$/i.test(input?.body_color||"")?input.body_color:"#000000",
    inline_styles:Array.isArray(input?.inline_styles)?input.inline_styles.filter(x=>x&&Number.isInteger(x.start)&&Number.isInteger(x.end)&&x.start>=0&&x.end>x.start&&x.end-x.start<=20000).slice(0,120).map(x=>({start:x.start,end:x.end,...(/^#[0-9a-f]{6}$/i.test(x.color||"")?{color:x.color}:{}),...(Number.isInteger(x.font_size)&&x.font_size>=1&&x.font_size<=72?{font_size:x.font_size}:{}),...(typeof x.font_name==="string"&&x.font_name.length<=40?{font_name:x.font_name}:{}),...(typeof x.bold==="boolean"?{bold:x.bold}:{}),...(typeof x.italic==="boolean"?{italic:x.italic}:{}),...(typeof x.underline==="boolean"?{underline:x.underline}:{}),...(typeof x.strike==="boolean"?{strike:x.strike}:{}),...(["right","left","center","justify"].includes(x.alignment)?{alignment:x.alignment}:{})})):[],
    heading_overrides:input?.heading_overrides&&typeof input.heading_overrides==="object"&&!Array.isArray(input.heading_overrides)
      ? Object.fromEntries(Object.entries(input.heading_overrides).filter(([k,v])=>typeof k==="string"&&k.length<=500&&["title","h1","h2","body"].includes(v)).slice(0,100)) : {}
  };
}
async function handlePdfToolsApi(request,env) {
  let form;
  try { form=await request.formData(); }
  catch { return json({ok:false,error:"تعذر قراءة الملفات المرفوعة."},400); }
  const userId=await validatePdfEditorInitData(String(form.get("initData")||""),env.TELEGRAM_BOT_TOKEN);
  if(!userId) return json({ok:false,error:"تعذر التحقق من جلسة Telegram. افتح أدوات PDF من البوت مرة أخرى."},401);
  const operation=String(form.get("operation")||"");
  const allowed=new Set(["compress","extract_text","merge","split","images_to_pdf","pdf_to_word","word_to_pdf","text_to_pdf","text_to_word","ocr"]);
  if(!allowed.has(operation)) return json({ok:false,error:"الأداة المطلوبة غير متاحة."},400);
  try {
    const fields={};
    let upload=null;
    if(operation==="text_to_pdf"||operation==="text_to_word") {
      const text=String(form.get("text")||"");
      if(!text.trim()) return json({ok:false,error:"أدخل النص أولاً."},400);
      if(text.length>200000) return json({ok:false,error:"النص يتجاوز الحد المسموح."},413);
      fields.text=text;
      fields.font_name="Arial"; fields.font_size="12";
    } else if(operation==="merge"||operation==="images_to_pdf") {
      const files=form.getAll("files").filter(file=>file&&typeof file.arrayBuffer==="function");
      if(files.length<(operation==="merge"?2:1)) return json({ok:false,error:operation==="merge"?"اختر ملفي PDF على الأقل.":"اختر صورة واحدة على الأقل."},400);
      upload=[];
      for(const file of files) upload.push({field:"files",bytes:await file.arrayBuffer(),name:file.name||"upload.bin",type:file.type||"application/octet-stream"});
    } else {
      const file=form.get("file");
      if(!file||typeof file.arrayBuffer!=="function") return json({ok:false,error:"اختر الملف المطلوب."},400);
      upload={field:"file",bytes:await file.arrayBuffer(),name:file.name||"upload.bin",type:file.type||"application/octet-stream"};
    }
    if(operation==="split") {
      const ranges=String(form.get("ranges_json")||"");
      let parsed;
      try { parsed=JSON.parse(ranges); } catch { return json({ok:false,error:"قائمة نطاقات الصفحات غير صالحة."},400); }
      if(!Array.isArray(parsed)||parsed.length<1||parsed.length>20) return json({ok:false,error:"يجب إضافة نطاق واحد على الأقل، وبحد أقصى 20 نطاقاً."},400);
      fields.ranges_json=JSON.stringify(parsed);
    }
    const {response,bytes}=await callPdfRouter(env,operation==="split"?"split_ranges":operation,fields,upload);
    const headers=new Headers();
    headers.set("content-type",response.headers.get("content-type")||"application/octet-stream");
    const disposition=response.headers.get("content-disposition");
    if(disposition) headers.set("content-disposition",disposition);
    headers.set("cache-control","no-store");
    headers.set("x-content-type-options","nosniff");
    return new Response(bytes,{status:200,headers});
  } catch(error) {
    console.error("PDF tools portal request failed:",error?.message||"Unknown error");
    return json({ok:false,error:error?.message||"تعذرت معالجة الملف."},502);
  }
}
async function handlePdfToolsSession(request,env) {
  let body;
  try { body=await request.json(); }
  catch { return json({ok:false,error:"طلب غير صالح."},400); }
  const userId=await validatePdfEditorInitData(body?.initData,env.TELEGRAM_BOT_TOKEN);
  if(!userId) return json({ok:false,error:"تعذر التحقق من جلسة Telegram. افتح أدوات PDF من البوت مرة أخرى."},401);
  const operation=String(body?.operation||"");
  if(!["text_to_pdf","text_to_word"].includes(operation))
    return json({ok:false,error:"المحرر المباشر متاح حالياً لعمليات إنشاء المستندات من النص."},400);
  const text=String(body?.text||"");
  if(!text.trim()) return json({ok:false,error:"أدخل النص أولاً."},400);
  if(text.length>200000) return json({ok:false,error:"النص يتجاوز الحد المسموح وهو 200 ألف حرف."},413);
  try {
    await ensureTables(env.DB);
    await env.DB.prepare(`INSERT INTO hs_pdf_pending_word(telegram_user_id,chat_id,text_value,source_name,operation,updated_at)
      VALUES(?,?,?,?,?,CURRENT_TIMESTAMP)
      ON CONFLICT(telegram_user_id) DO UPDATE SET chat_id=excluded.chat_id,text_value=excluded.text_value,
      source_name=excluded.source_name,operation=excluded.operation,updated_at=CURRENT_TIMESTAMP`)
      .bind(String(userId),String(userId),text,"document",operation+":multi").run();
    return json({ok:true,redirect:"/pdf-editor/"});
  } catch(error) {
    console.error("PDF editor session creation failed:",error?.message||"Unknown error");
    return json({ok:false,error:"تعذر تجهيز جلسة محرر التنسيق. أعد المحاولة."},500);
  }
}
async function handlePdfEditorApi(request,env) {
  let body;
  try { body=await request.json(); } catch { return json({ok:false,error:"طلب غير صالح."},400); }
  const userId=await validatePdfEditorInitData(body?.initData,env.TELEGRAM_BOT_TOKEN);
  if(!userId) return json({ok:false,error:"تعذر التحقق من جلسة Telegram. افتح المحرر من البوت مرة أخرى."},401);
  const row=await env.DB.prepare("SELECT text_value,source_name,operation,chat_id FROM hs_pdf_pending_word WHERE telegram_user_id=?").bind(String(userId)).first();
  if(!row) return json({ok:false,error:"انتهت جلسة الملف. أعد إرسال النص أو ملف PDF📑."},404);
  const {sourceOperation,colorMode,layoutOptions:stored}=pendingDocumentFields(row);
  const options=clampEditorOptions({...stored,...(body.options||{}),...(typeof body.alignment==="string"?{alignment:body.alignment}:{})});
  if(body.action==="config") {
    const headingLines=String(row.text_value||"").split(/\r?\n/).map(line=>line.trim())
      .filter(line=>line&&line.length<=110&&!line.startsWith("|")).slice(0,60)
      .map((text,index)=>({text,suggestion:index===0?"title":(!/[.!؟،؛:]$/.test(text)&&text.length<=72?"h1":"body")}));
    return json({ok:true,sourceOperation,colorMode,options,headingLines,text:String(row.text_value||"")});
  }
  if(body.action==="preview") {
    if(typeof body.text==="string") {
      if(body.text.length>200000) return json({ok:false,error:"النص طويل جداً. الحد الأقصى 200 ألف حرف."},413);
      if(body.text!==row.text_value) {
        await env.DB.prepare("UPDATE hs_pdf_pending_word SET text_value=?,updated_at=CURRENT_TIMESTAMP WHERE telegram_user_id=?").bind(body.text,String(userId)).run();
        row.text_value=body.text;
      }
    }
    const fields={text:row.text_value,font_size:options.font_size,color_mode:colorMode,title_size:options.title_size,
      h1_size:options.h1_size,h2_size:options.h2_size,page_size:options.page_size,orientation:options.orientation,
      margin_top:options.margin_top,margin_bottom:options.margin_bottom,margin_left:options.margin_left,
      margin_right:options.margin_right,line_spacing:options.line_spacing,paragraph_spacing:options.paragraph_spacing,
      border_style:options.border_style,border_width:options.border_width,border_color:options.border_color,
      page_number_position:options.page_number_position,alignment:options.alignment,title_color:options.title_color,h1_color:options.h1_color,
      h2_color:options.h2_color,body_color:options.body_color,
      inline_styles:JSON.stringify(options.inline_styles||[]),
      font_name:options.font_name,heading_overrides:JSON.stringify(options.heading_overrides||{})};
    const {bytes:pdfBytes}=await callPdfRouter(env,"text_to_pdf",fields,null);
    const {bytes:imageBytes}=await callPdfRouter(env,"pdf-preview-images",{},{
      field:"file",bytes:pdfBytes,name:"preview.pdf",type:"application/pdf"
    });
    let previewImages;
    try { previewImages=JSON.parse(new TextDecoder().decode(imageBytes)); }
    catch { throw new Error("تعذر قراءة صور معاينة PDF📑."); }
    if(!Array.isArray(previewImages?.pages)||!previewImages.pages.length) throw new Error("لم يتم إنشاء صفحات المعاينة.");
    return new Response(JSON.stringify({...previewImages,alignment:options.alignment}),{status:200,headers:{"content-type":"application/json; charset=utf-8","cache-control":"no-store"}});
  }
  if(body.action==="save") {
    const savedText=typeof body.text==="string"?body.text:row.text_value;
    if(savedText.length>200000) return json({ok:false,error:"النص طويل جداً. الحد الأقصى 200 ألف حرف."},413);
    await env.DB.prepare("UPDATE hs_pdf_pending_word SET operation=?,text_value=?,updated_at=CURRENT_TIMESTAMP WHERE telegram_user_id=?")
      .bind(sourceOperation+":"+colorMode+":"+JSON.stringify(options),savedText,String(userId)).run();
    await previewPendingDocument(env,Number(row.chat_id),userId);
    return json({ok:true,message:"تم حفظ التنسيق وتحديث معاينة Telegram."});
  }
  return json({ok:false,error:"إجراء غير معروف."},400);
}
async function saveWordPreview(env, chatId, userId, textValue, sourceName, operation) {
  await env.DB.prepare("INSERT INTO hs_pdf_pending_word(telegram_user_id,chat_id,text_value,source_name,operation,updated_at) VALUES(?,?,?,?,?,CURRENT_TIMESTAMP) ON CONFLICT(telegram_user_id) DO UPDATE SET chat_id=excluded.chat_id,text_value=excluded.text_value,source_name=excluded.source_name,operation=excluded.operation,updated_at=CURRENT_TIMESTAMP").bind(String(userId),String(chatId),textValue,String(sourceName || "document"),operation).run();
  await setState(env.DB,userId,"pdf:word_preview");
  await previewPendingDocument(env,chatId,userId);
}
async function createPendingWord(env,chatId,userId,requestedName=null) {
  const row=await env.DB.prepare("SELECT text_value,source_name,operation FROM hs_pdf_pending_word WHERE telegram_user_id=?").bind(String(userId)).first();
  if(!row) throw new Error("انتهت جلسة المعاينة. أعد إرسال النص أو ملف PDF📑.");
  const parts=String(row.operation||"text_to_word:multi").split(":");
  const sourceOperation=parts[0], colorMode=parts[1]==="mono"?"mono":"multi";
  let layoutOptions={};
  if(parts.length>2) { try { layoutOptions=JSON.parse(parts.slice(2).join(":")); } catch { throw new Error("إعدادات التنسيق غير صالحة. أعد العملية."); } }
  const isPdf=sourceOperation==="text_to_pdf";
  const extension=isPdf?"pdf":"docx";
  const fallback=String(row.source_name || "document").replace(/\.[^.]+$/,"").trim() || "document";
  const filename=safePdfFilename(requestedName || fallback,fallback,extension);
  await showPanel(env,chatId,userId,"⏳ جارٍ إنشاء ملف "+(isPdf?"PDF📑":"وورد")+" بالتنسيق المعتمد...");
  const fields={text:row.text_value,font_size:layoutOptions.font_size||12,color_mode:colorMode,
    title_size:layoutOptions.title_size||18,h1_size:layoutOptions.h1_size||16,h2_size:layoutOptions.h2_size||14,
    page_size:layoutOptions.page_size||"A4",orientation:layoutOptions.orientation||"auto",
    margin_top:layoutOptions.margin_top||2,margin_bottom:layoutOptions.margin_bottom||2,
    margin_left:layoutOptions.margin_left||2,margin_right:layoutOptions.margin_right||2,
    line_spacing:layoutOptions.line_spacing||1.15,paragraph_spacing:layoutOptions.paragraph_spacing??4,
    border_style:layoutOptions.border_style||"none",border_width:layoutOptions.border_width||1,
    border_color:layoutOptions.border_color||"#1F4E79",page_number_position:layoutOptions.page_number_position||"none",alignment:layoutOptions.alignment||"auto",
    title_color:layoutOptions.title_color||"",h1_color:layoutOptions.h1_color||"",h2_color:layoutOptions.h2_color||"",body_color:layoutOptions.body_color||"",
    inline_styles:JSON.stringify(layoutOptions.inline_styles||[]),
    heading_overrides:JSON.stringify(layoutOptions.heading_overrides||{})};
  fields.font_name=layoutOptions.font_name||"Arial";
  const {bytes}=await callPdfRouter(env,isPdf?"text_to_pdf":"text_to_word",fields,null);
  const mime=isPdf?"application/pdf":"application/vnd.openxmlformats-officedocument.wordprocessingml.document";
  await sendTelegramDocument(env,chatId,bytes,filename,mime);
  await env.DB.prepare("DELETE FROM hs_pdf_pending_word WHERE telegram_user_id=?").bind(String(userId)).run();
  await setState(env.DB,userId,"");
  await showPanel(env,chatId,userId,"✅ تم إنشاء الملف وإرساله باسم "+filename,pdfKeyboard());
}
async function rememberUser(db,user) {
  await db.prepare(`INSERT INTO hs_users(telegram_user_id,username,first_name,last_seen) VALUES(?,?,?,CURRENT_TIMESTAMP)
    ON CONFLICT(telegram_user_id) DO UPDATE SET username=excluded.username,first_name=excluded.first_name,last_seen=CURRENT_TIMESTAMP`)
    .bind(String(user.id),(user.username||"").slice(0,100),(user.first_name||"").slice(0,160)).run();
}
async function getTask(db,userId,id) {
  return db.prepare("SELECT id,title,due_text,priority,is_done FROM hs_tasks WHERE id=? AND telegram_user_id=?").bind(id,String(userId)).first();
}
async function addTask(db,userId,details) {
  const r=await db.prepare("INSERT INTO hs_tasks(telegram_user_id,title,due_text,priority) VALUES(?,?,?,?)")
    .bind(String(userId),details.title,details.due,details.priority).run();
  return r.meta.last_row_id;
}
function priorityLabel(n) { return Number(n||0)>0 ? "⭐".repeat(Math.min(5,Number(n))) : "⚪"; }
function categoryLabel(category) {
  return ({all:"الكل",open:"غير مكتملة",done:"مكتملة",overdue:"متأخرة",today:"اليوم",upcoming:"القادمة",no_date:"بلا موعد",no_priority:"بلا أهمية"})[category] || (category.startsWith("priority:") ? priorityLabel(category.split(":")[1]) : "الكل");
}
function taskIsInCategory(task,category) {
  const today=isoDate(...Object.values(baghdadToday()));
  const due=(task.due_text||"").slice(0,10);
  if (category==="open") return !task.is_done;
  if (category==="done") return !!task.is_done;
  if (category==="overdue") return !task.is_done && !!due && due<today;
  if (category==="today") return !task.is_done && due===today;
  if (category==="upcoming") return !task.is_done && !!due && due>today;
  if (category==="no_date") return !task.is_done && !due;
  if (category==="no_priority") return Number(task.priority||0)===0;
  if (category.startsWith("priority:")) return Number(task.priority||0)===Number(category.split(":")[1]);
  return true;
}
function escapeHtml(value) {
  return String(value ?? "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
}
async function taskScreen(env,chatId,userId,options={},messageId=null) {
  const category=options.category||"all", search=(options.search||"").trim();
  const result=await env.DB.prepare("SELECT id,title,due_text,priority,is_done FROM hs_tasks WHERE telegram_user_id=? ORDER BY is_done,CASE WHEN due_text='' THEN 1 ELSE 0 END,due_text ASC,id DESC LIMIT 100")
    .bind(String(userId)).all();
  const all=result.results||[];
  const rows=all.filter(t=>taskIsInCategory(t,category)&&(!search||t.title.toLowerCase().includes(search.toLowerCase()))).slice(0,20);
  const pending=all.filter(t=>!t.is_done).length;
  const weekdays=["الأحد","الاثنين","الثلاثاء","الأربعاء","الخميس","الجمعة","السبت"];
  const header=[
    {text:"المهمة",align:"right",valign:"middle",is_header:true},
    {text:"التاريخ",align:"center",valign:"middle",is_header:true},
    {text:"الأهمية",align:"center",valign:"middle",is_header:true},
    {text:"الإجراءات",align:"center",valign:"middle",is_header:true}
  ];
  const cells=[header];
  for(const task of rows) {
    const due=String(task.due_text||"");
    const dueDate=due.slice(0,10);
    const isOverdue=!task.is_done&&!!dueDate&&dueDate<isoDate(...Object.values(baghdadToday()));
    let dueLabel="بلا موعد محدد";
    if(dueDate) {
      const dateObj=new Date(dueDate+"T00:00:00+03:00");
      const weekday=weekdays[dateObj.getUTCDay()];
      dueLabel=weekday+"\n"+dueDate+(due.length>=16?"\n"+due.slice(11,16):"");
      if(isOverdue) dueLabel="🔴 متأخرة\n"+dueLabel;
    }
    const title=String(task.title||"").replace(/[\r\n]+/g," ").trim().slice(0,160);
    const taskLabel=(isOverdue?"🚨\n":"")+(task.is_done?"✅":"⏳")+"\n"+title;
    const actions=[
      {type:"button",button:{text:task.is_done?"↩️":"✓",style:"success",callback_data:"task:toggle:"+task.id}},
      {type:"button",button:{text:"✏️",style:"primary",callback_data:"task:edit:"+task.id}},
      {type:"button",button:{text:"⏭️",style:"primary",callback_data:"task:postpone:"+task.id}},
      {type:"button",button:{text:"🗑️",style:"danger",callback_data:"task:delete:"+task.id}}
    ];
    cells.push([
      {text:taskLabel,align:"right",valign:"middle"},
      {text:dueLabel,align:"center",valign:"middle"},
      {text:priorityLabel(task.priority),align:"center",valign:"middle"},
      {text:actions,align:"center",valign:"middle"}
    ]);
  }
  if(!rows.length) cells.push([{text:"لا توجد مهام حالياً",align:"center",valign:"middle",colspan:4}]);
  const blocks=[
    {type:"heading",text:"📝 قائمة المهام",size:3},
    {type:"paragraph",text:"المهام غير المكتملة: "+pending+" | المعروضة: "+rows.length+(search?" | البحث: "+search:"")+(category!=="all"?" | التصنيف: "+categoryLabel(category):"")},
    {type:"table",cells,is_bordered:true,is_striped:true,is_compact:false}
  ];
  const richMessage={blocks,is_rtl:true};
  const keyboard=[
    [{text:"➕ إضافة مهمة",callback_data:"task:add"},{text:"🔄 تحديث",callback_data:"task:filter:"+category}],
    [{text:"📊 الإحصائيات",callback_data:"task:stats"},{text:"🔎 البحث",callback_data:"task:search"}],
    [{text:"🏷️ التصنيفات",callback_data:"task:categories"},{text:"⬅️ الرئيسية",callback_data:"nav:home"}]
  ];
  if(search||category!=="all") keyboard.push([{text:"✖️ مسح البحث والتصنيف",callback_data:"task:filter:all"}]);
  const markup={inline_keyboard:keyboard};
  try {
    if(messageId) return await editRichMessage(env,chatId,messageId,richMessage,markup);
    return await showRichPanel(env,chatId,userId,richMessage,markup);
  } catch(error) {
    const reason = String(error?.telegram?.description || error?.message || "Unknown Telegram API error").slice(0,220);
    console.error("Rich task table delivery failed:", JSON.stringify({
      method: error?.message?.match(/failed: ([^( ]+)/)?.[1] || "sendRichMessage/editMessageText",
      description: error?.telegram?.description || reason
    }));
    const notice = "تعذر عرض جدول Rich Message من تيليجرام.\nسبب الرفض: " + reason;
    if(messageId) return editMessage(env,chatId,messageId,notice,{inline_keyboard:keyboard});
    return showPanel(env,chatId,userId,notice,{inline_keyboard:keyboard});
  }
}
async function categoriesMenu(env,chatId,messageId=null) {
  const keyboard=[
    [{text:"📋 الكل",callback_data:"task:filter:all"},{text:"⏳ غير المكتملة",callback_data:"task:filter:open"}],
    [{text:"✅ المكتملة",callback_data:"task:filter:done"},{text:"🚨 المتأخرة",callback_data:"task:filter:overdue"}],
    [{text:"📅 اليوم",callback_data:"task:filter:today"},{text:"🗓️ القادمة",callback_data:"task:filter:upcoming"}],
    [{text:"📭 بلا موعد",callback_data:"task:filter:no_date"},{text:"⚪ بلا أهمية",callback_data:"task:filter:no_priority"}],
    ...[5,4,3,2,1].map(n=>[{text:priorityLabel(n),callback_data:`task:filter:priority:${n}`}]),
    [{text:"⬅️ المهام",callback_data:"nav:tasks"}]
  ];
  const text="🏷️ تصنيفات المهام\n\nاختر العرض الذي تريد إظهاره.";
  return messageId?editMessage(env,chatId,messageId,text,{inline_keyboard:keyboard}):showPanel(env,chatId,userId,text,{inline_keyboard:keyboard});
}
async function statsScreen(env,chatId,userId,messageId=null) {
  const r=await env.DB.prepare("SELECT COUNT(*) total,SUM(CASE WHEN is_done=0 THEN 1 ELSE 0 END) pending,SUM(CASE WHEN is_done=1 THEN 1 ELSE 0 END) done,SUM(CASE WHEN is_done=0 AND due_text<>'' AND substr(due_text,1,10)<date('now','+3 hours') THEN 1 ELSE 0 END) overdue,SUM(CASE WHEN priority=0 THEN 1 ELSE 0 END) no_priority FROM hs_tasks WHERE telegram_user_id=?")
    .bind(String(userId)).first();
  const total=Number(r?.total||0), done=Number(r?.done||0), pending=Number(r?.pending||0);
  const text=`📊 إحصائيات المهام\n\n🗂 الإجمالي: ${total}\n🟢 المكتملة: ${done}\n🟡 غير المكتملة: ${pending}\n🚨 المتأخرة: ${Number(r?.overdue||0)}\n⚪ بلا أهمية: ${Number(r?.no_priority||0)}\n\nنسبة الإنجاز: ${total?((done/total)*100).toFixed(1):"0.0"}%`;
  const markup={inline_keyboard:[[{text:"⬅️ المهام",callback_data:"nav:tasks"},{text:"🏠 الرئيسية",callback_data:"nav:home"}]]};
  return messageId?editMessage(env,chatId,messageId,text,markup):showPanel(env,chatId,userId,text,markup);
}
async function remindersMenu(env,chatId,userId,taskId,messageId=null) {
  const task=await getTask(env.DB,userId,taskId);
  if(!task) {
    const text="لم أجد هذه المهمة.";
    return messageId?editMessage(env,chatId,messageId,text,{inline_keyboard:homeButton()}):showPanel(env,chatId,userId,text,{inline_keyboard:homeButton()});
  }
  const r=await env.DB.prepare("SELECT id,offset_minutes,disable_notification FROM hs_task_reminder_settings WHERE task_id=? AND telegram_user_id=? ORDER BY offset_minutes")
    .bind(taskId,String(userId)).all();
  const lines=[`🔔 تذكيرات المهمة #${taskId}`,task.title,`الموعد: ${task.due_text||"بلا موعد"}`,""];
  const keyboard=[];
  for(const s of r.results||[]) {
    lines.push(`• قبل ${s.offset_minutes} دقيقة · ${s.disable_notification?"صامت":"بإشعار"}`);
    keyboard.push([{text:`🗑 حذف تذكير #${s.id}`,callback_data:`task:reminder-delete:${taskId}:${s.id}`}]);
  }
  if(!task.due_text||task.is_done) lines.push("لإضافة تذكير، يجب أن تكون المهمة غير مكتملة ولها موعد.");
  else keyboard.push([{text:"➕ إضافة تذكير",callback_data:`task:reminder-add:${taskId}`}]);
  keyboard.push([{text:"⬅️ المهام",callback_data:"nav:tasks"}]);
  const text=lines.join("\n");
  return messageId?editMessage(env,chatId,messageId,text,{inline_keyboard:keyboard}):showPanel(env,chatId,userId,text,{inline_keyboard:keyboard});
}
async function promptState(env,chatId,userId,state,text,messageId=null) {
  await setState(env.DB,userId,state);
  const markup={inline_keyboard:[[{text:"❌ إلغاء",callback_data:"task:cancel"},{text:"🏠 الرئيسية",callback_data:"nav:home"}]]};
  return messageId?editMessage(env,chatId,messageId,text,markup):showPanel(env,chatId,userId,text,markup);
}
async function finishTaskInput(env,message,state) {
  const chatId=message.chat.id,userId=message.from.id,text=(message.text||"").trim();
  if(state==="awaiting_task_title") {
    const details=parseTaskDetails(text),id=await addTask(env.DB,userId,details);
    await setState(env.DB,userId,"");
    await showPanel(env,chatId,userId,`✅ أُضيفت المهمة #${id}\n${details.title}\n📅 ${details.due||"بلا موعد"} · ${priorityLabel(details.priority)}`,
      {inline_keyboard:[[{text:"📝 قائمة المهام",callback_data:"nav:tasks"},{text:"🏠 الرئيسية",callback_data:"nav:home"}]]});
    return true;
  }
  if(state==="awaiting_task_search") {
    await setState(env.DB,userId,"");
    await taskScreen(env,chatId,userId,{category:"all",search:text});
    return true;
  }
  let m=state.match(/^edit:(\d+):(title|date|priority)$/);
  if(m) {
    const id=Number(m[1]),field=m[2],task=await getTask(env.DB,userId,id);
    if(!task) throw new Error("لم أجد هذه المهمة.");
    if(field==="title") {
      if(!text) throw new Error("اسم المهمة مطلوب.");
      await env.DB.prepare("UPDATE hs_tasks SET title=? WHERE id=? AND telegram_user_id=?").bind(text.slice(0,160),id,String(userId)).run();
    } else if(field==="date") {
      const due=["بلا موعد","بدون موعد","لا يوجد","none","no date"].includes(text.toLowerCase())?"":parseTaskDetails("مهمة "+text).due;
      if(text && !due && !["بلا موعد","بدون موعد","لا يوجد","none","no date"].includes(text.toLowerCase())) throw new Error("لم أتعرف على الموعد. أرسل 2027-01-07 أو 7 يناير 14:30.");
      await env.DB.prepare("UPDATE hs_tasks SET due_text=? WHERE id=? AND telegram_user_id=?").bind(due,id,String(userId)).run();
      await env.DB.prepare("DELETE FROM hs_task_reminder_queue WHERE task_id=? AND telegram_user_id=?").bind(id,String(userId)).run();
    } else {
      const p=Number(text);
      if(!/^[0-5]$/.test(text)) throw new Error("أرسل رقماً من 1 إلى 5، أو 0 لبلا أهمية.");
      await env.DB.prepare("UPDATE hs_tasks SET priority=? WHERE id=? AND telegram_user_id=?").bind(p,id,String(userId)).run();
    }
    await setState(env.DB,userId,"");
    await showPanel(env,chatId,userId,"✅ تم تعديل المهمة.",{inline_keyboard:[[{text:"📝 عرض المهام",callback_data:"nav:tasks"}]]});
    return true;
  }
  m=state.match(/^postpone:(\d+)$/);
  if(m) {
    const id=Number(m[1]),minutes=parseDurationMinutes(text),task=await getTask(env.DB,userId,id);
    if(!task||task.is_done||!task.due_text) throw new Error("تعذر تأجيل هذه المهمة.");
    const dueRaw=task.due_text.length===10?task.due_text+" 09:00":task.due_text;
    const old=new Date(dueRaw.replace(" ","T")+":00+03:00");
    if(Number.isNaN(old.getTime())) throw new Error("موعد المهمة غير صالح.");
    const shifted=new Date(old.getTime()+minutes*60000+3*60*60000);
    const due=`${shifted.getUTCFullYear()}-${String(shifted.getUTCMonth()+1).padStart(2,"0")}-${String(shifted.getUTCDate()).padStart(2,"0")} ${String(shifted.getUTCHours()).padStart(2,"0")}:${String(shifted.getUTCMinutes()).padStart(2,"0")}`;
    await env.DB.prepare("UPDATE hs_tasks SET due_text=? WHERE id=? AND telegram_user_id=?").bind(due,id,String(userId)).run();
    await env.DB.prepare("DELETE FROM hs_task_reminder_queue WHERE task_id=? AND telegram_user_id=?").bind(id,String(userId)).run();
    await setState(env.DB,userId,"");
    await showPanel(env,chatId,userId,`⏭️ تم تأجيل المهمة إلى ${due} بتوقيت بغداد.`,{inline_keyboard:[[{text:"📝 عرض المهام",callback_data:"nav:tasks"}]]});
    return true;
  }
  m=state.match(/^reminder_add:(\d+)$/);
  if(m) {
    const id=Number(m[1]),minutes=parseDurationMinutes(text),silent=/صامت|silent/i.test(text),task=await getTask(env.DB,userId,id);
    if(!task||task.is_done||!task.due_text) throw new Error("التذكير يحتاج مهمة غير مكتملة ولها موعد.");
    await env.DB.prepare("INSERT INTO hs_task_reminder_settings(task_id,telegram_user_id,offset_minutes,disable_notification) VALUES(?,?,?,?)")
      .bind(id,String(userId),minutes,silent?1:0).run();
    await setState(env.DB,userId,"");
    await showPanel(env,chatId,userId,"🔔 تمت إضافة التذكير. سيصل قبل الموعد المحدد.",{inline_keyboard:[[{text:"🔔 تذكيرات المهمة",callback_data:`task:reminders:${id}`},{text:"📝 المهام",callback_data:"nav:tasks"}]]});
    return true;
  }
  return false;
}
async function handleMessage(env,message,requestUrl,ctx) {
  if(!message?.chat?.id||!message?.from?.id) return;
  const workerOrigin=new URL(requestUrl).origin;
  const chatId=message.chat.id,userId=message.from.id,text=message.text||"";
  await removeLegacyReplyKeyboard(env,chatId);
  await movePanelToBottom(env,chatId,userId);
  if (!commandMenuCleaned) {
    commandMenuCleaned = await configureStartMenu(env);
  }
  await rememberUser(env.DB,message.from);
  const parsed=commandOf(text);
  const currentState=await getState(env.DB,userId);
  if (!parsed && currentState === "pdf:split_range") {
    const rangeParts = normalizeDigits(text).trim().split(/[-–]/).map(value => Number(value.trim()));
    const range = rangeParts.length === 2 && rangeParts.every(Number.isInteger) ? rangeParts : null;
    if (!range || Number(range[0]) < 1 || Number(range[1]) < Number(range[0])) {
      await showPanel(env, chatId, userId, "أرسل نطاقاً صحيحاً مثل 1-5 أو 3-3.");
    } else {
      await setState(env.DB, userId, "pdf:split:" + Number(range[0]) + ":" + Number(range[1]));
      await showPanel(env, chatId, userId, "أرسل الآن ملف PDF📑 لتقسيم الصفحات " + range[0] + " إلى " + range[1] + ".", { inline_keyboard: [[{ text: "❌ إلغاء", callback_data: "pdf:cancel" }]] });
    }
    return;
  }
  if (!parsed && currentState === "pdf:word_name") { if (!message.text?.trim()) { await showPanel(env,chatId,userId,"أرسل اسماً للملف أو اختر استخدام الاسم الأصلي.",{inline_keyboard:[[{text:"استخدم الاسم الأصلي",callback_data:"pdf:word:original"}],[{text:"❌ إلغاء",callback_data:"pdf:word:cancel"}]]}); } else { try { await createPendingWord(env,chatId,userId,message.text); } catch(error) { await setState(env.DB,userId,""); await showPanel(env,chatId,userId,"⚠️ "+(error?.message || "تعذر إنشاء مستند وورد."),pdfKeyboard()); } } return; }
  if (!parsed && currentState.startsWith("pdf:custom:")) {
    await showPanel(env,chatId,userId,"🎛️ أكمل اختيار إعدادات التنسيق من الأزرار الظاهرة في الرسالة.");
    return;
  }
  if (!parsed && currentState.startsWith("pdf:")) {
    const operation = currentState.slice(4);
    if (["text_to_pdf", "text_to_word"].includes(operation.split(":")[0]) || message.document || message.photo) {
      await processPdfMessage(env, message, operation);
    } else {
      await showPanel(env, chatId, userId, "أرسل النص أو الملف المطلوب لإكمال العملية، أو اضغط إلغاء.", {
        inline_keyboard: [[{ text: "📄 قائمة PDF📑", callback_data: "pdf:menu" }]]
      });
    }
    return;
  }
  if(!parsed) {
    const state=await getState(env.DB,userId);
    if(state) {
      try { if(await finishTaskInput(env,message,state)) return; }
      catch(error) { await showPanel(env,chatId,userId,`⚠️ ${error.message}\n\nأرسل القيمة مرة أخرى أو /cancel للإلغاء.`); return; }
    }
    await showPanel(env,chatId,userId,homeText(),homeKeyboard(env,workerOrigin));
    return;
  }
  switch(parsed.command) {
    case "start": case "menu":
      await setState(env.DB,userId,"");
      await showPanel(env,chatId,userId,homeText(),homeKeyboard(env,workerOrigin)); break;
    case "help":
      await showPanel(env,chatId,userId,"🛠 أوامر Hard Study\n\n/add عنوان المهمة · إضافة مهمة\n/tasks · قائمة المهام\n/completed · المكتملة\n/done رقم · إكمال\n/restore رقم · استعادة\n/delete رقم · حذف\n/search كلمة · بحث\n/stats · إحصائيات\n/ping · فحص الاتصال\n/cancel · إلغاء الإدخال",{inline_keyboard:homeButton()}); break;
    case "ping":
      await showPanel(env,chatId,userId,"🟢 Hard Study على Cloudflare يستقبل الرسائل ويعالجها بنجاح."); break;
    case "add":
      if(parsed.argument) {
        try { const details=parseTaskDetails(parsed.argument),id=await addTask(env.DB,userId,details);
          await showPanel(env,chatId,userId,`✅ أُضيفت المهمة #${id}\n${details.title}\n📅 ${details.due||"بلا موعد"} · ${priorityLabel(details.priority)}`,
            {inline_keyboard:[[{text:"📝 قائمة المهام",callback_data:"nav:tasks"},{text:"🏠 الرئيسية",callback_data:"nav:home"}]]});
        } catch(e) { await showPanel(env,chatId,userId,`⚠️ ${e.message}\nمثال: /add فاينل ديناميك الطيران / 2027-01-07 / 5`); }
      } else await promptState(env,chatId,userId,"awaiting_task_title","➕ أرسل تفاصيل المهمة.\n\nمثال:\nفاينل ديناميك الطيران / 2027-01-07 / 5\n\nالتاريخ اختياري، والأهمية من 1 إلى 5. إذا لم تحدد الأهمية فستكون ⚪ بلا أهمية.");
      break;
    case "cancel":
      await setState(env.DB,userId,""); await env.DB.prepare("DELETE FROM hs_pdf_merge_sessions WHERE telegram_user_id=?").bind(String(userId)).run(); await showPanel(env,chatId,userId,"تم إلغاء العملية.",{inline_keyboard:homeButton()}); break;
    case "tasks": await taskScreen(env,chatId,userId,{category:"open"}); break;
    case "completed": await taskScreen(env,chatId,userId,{category:"done"}); break;
    case "search":
      if(parsed.argument) await taskScreen(env,chatId,userId,{category:"all",search:parsed.argument});
      else await promptState(env,chatId,userId,"awaiting_task_search","🔎 أرسل كلمة البحث أو جزءاً من اسم المهمة.");
      break;
    case "stats": await statsScreen(env,chatId,userId); break;
    case "done": case "restore": case "delete": {
      const id=Number.parseInt(parsed.argument,10);
      if(!Number.isSafeInteger(id)||id<1) { await showPanel(env,chatId,userId,`اكتب رقم المهمة بعد الأمر، مثال: /${parsed.command} 12`); break; }
      const task=await getTask(env.DB,userId,id);
      if(!task) { await showPanel(env,chatId,userId,"لم أعثر على مهمة بهذا الرقم ضمن مهامك."); break; }
      if(parsed.command==="delete") {
        await env.DB.prepare("DELETE FROM hs_task_reminder_queue WHERE task_id=? AND telegram_user_id=?").bind(id,String(userId)).run();
        await env.DB.prepare("DELETE FROM hs_task_reminder_settings WHERE task_id=? AND telegram_user_id=?").bind(id,String(userId)).run();
        await env.DB.prepare("DELETE FROM hs_tasks WHERE id=? AND telegram_user_id=?").bind(id,String(userId)).run();
      } else await env.DB.prepare("UPDATE hs_tasks SET is_done=? WHERE id=? AND telegram_user_id=?").bind(parsed.command==="done"?1:0,id,String(userId)).run();
      await showPanel(env,chatId,userId,parsed.command==="delete"?"🗑️ تم حذف المهمة.":parsed.command==="done"?"✅ تم إكمال المهمة.":"↩️ تمت إعادة المهمة إلى غير المكتملة.",{inline_keyboard:[[{text:"📝 قائمة المهام",callback_data:"nav:tasks"}]]});
      break;
    }
    default: await showPanel(env,chatId,userId,"الأمر غير معروف. أرسل /help أو استخدم القائمة الرئيسية.",homeKeyboard(env,workerOrigin));
  }
}

function customLayoutQuestion(step) {
  const questions = {
    font: ["نوع الخط", [["Arial","Arial"],["Times New Roman","TimesNewRoman"]]],
    body: ["حجم خط النص", [["11","11"],["12","12"],["14","14"]]],
    title: ["حجم العنوان الرئيسي", [["16","16"],["18","18"],["20","20"]]],
    h1: ["حجم العناوين الرئيسية", [["14","14"],["16","16"],["18","18"]]],
    h2: ["حجم العناوين الفرعية", [["12","12"],["14","14"],["16","16"]]],
    page: ["حجم الورق", [["A4","A4"],["Letter","LETTER"]]],
    orientation: ["اتجاه الصفحة", [["عمودي","portrait"],["أفقي","landscape"]]],
    margin: ["الهوامش (سم)", [["1.5","1.5"],["2","2"],["2.5","2.5"]]],
    line: ["تباعد الأسطر", [["مفرد","1"],["1.15","1.15"],["1.5","1.5"]]],
    paragraph: ["المسافة بين الفقرات (نقطة)", [["2","2"],["4","4"],["8","8"]]]
  };
  return questions[step] || questions.body;
}
async function showCustomLayoutQuestion(env,chatId,userId,mid,step) {
  const [label,choices]=customLayoutQuestion(step);
  const keyboard={inline_keyboard:choices.map(([title,value])=>[{text:title,callback_data:"pdf:custom:pick:"+value}]).concat([
    [{text:"⬅️ رجوع خطوة",callback_data:"pdf:custom:back"}],
    [{text:"❌ إلغاء",callback_data:"pdf:cancel"}]
  ])};
  await editMessage(env,chatId,mid,"🎛️ التنسيق المخصص\n\n"+label+"\nاختر القيمة المناسبة:",keyboard);
}

async function handleCallback(env,callback,requestUrl,ctx) {
  if(!callback?.id||!callback?.from?.id||!callback?.message?.chat?.id) return;
  const workerOrigin=new URL(requestUrl).origin;
  const chatId=callback.message.chat.id,userId=callback.from.id,data=callback.data||"",mid=callback.message.message_id;
  await answerCallback(env,callback.id);
  if(data==="nav:home") { await setState(env.DB,userId,""); await editMessage(env,chatId,mid,homeText(),homeKeyboard(env,workerOrigin)); return; }
  if(data==="pdf:menu") { await setState(env.DB,userId,""); await editMessage(env,chatId,mid,"📄 أدوات PDF\n\nاختر الأداة المطلوبة. الحد الأقصى لتحويل PDF إلى Word هو 19 ميغابايت، وبقية الأدوات 10 ميغابايت.",pdfKeyboard()); return; }
  if(data==="pdf:cancel" || data==="pdf:word:cancel") { await setState(env.DB,userId,""); await env.DB.prepare("DELETE FROM hs_pdf_merge_sessions WHERE telegram_user_id=?").bind(String(userId)).run(); await env.DB.prepare("DELETE FROM hs_pdf_pending_word WHERE telegram_user_id=?").bind(String(userId)).run(); await editMessage(env,chatId,mid,"تم إلغاء عملية PDF📑.",pdfKeyboard()); return; }
  if(data==="pdf:preview:refresh") { try { await previewPendingDocument(env,chatId,userId); } catch(error) { await showPanel(env,chatId,userId,"⚠️ "+(error?.message||"تعذرت المعاينة.")); } return; }
  if(data==="pdf:preview:custom") {
    const row=await env.DB.prepare("SELECT operation FROM hs_pdf_pending_word WHERE telegram_user_id=?").bind(String(userId)).first();
    if(!row) { await editMessage(env,chatId,mid,"انتهت جلسة المعاينة. أعد إرسال النص أو ملف PDF📑.",pdfKeyboard()); return; }
    const {sourceOperation,colorMode,layoutOptions}=pendingDocumentFields(row);
    await setState(env.DB,userId,"pdf:custom:"+sourceOperation+":"+colorMode+":font:"+encodeURIComponent(JSON.stringify(layoutOptions)));
    await showCustomLayoutQuestion(env,chatId,userId,mid,"font"); return;
  }
  if(data==="pdf:smart:menu") {
    const row=await env.DB.prepare("SELECT operation FROM hs_pdf_pending_word WHERE telegram_user_id=?").bind(String(userId)).first();
    if(!row) { await editMessage(env,chatId,mid,"انتهت جلسة المعاينة. أعد إرسال النص أو ملف PDF📑.",pdfKeyboard()); return; }
    await editMessage(env,chatId,mid,"🧠 التنسيق الذكي\n\nاختر النمط المناسب للمستند:",{inline_keyboard:[
      [{text:"⚫ نص رسمي موحّد اللون",callback_data:"pdf:preview:color:mono"}],
      [{text:"🌈 ألوان وزخارف وخطوط إضافية",callback_data:"pdf:preview:color:multi"}],
      [{text:"رجوع🔙",callback_data:"pdf:smart:back"}]
    ]});
    return;
  }
  if(data==="pdf:smart:back") {
    try {
      // Rebuild and resend the complete PDF preview when returning from the smart-format menu.
      await previewPendingDocument(env,chatId,userId);
    } catch(error) {
      const reason=String(error?.message||"تعذرت إعادة إنشاء المعاينة.");
      await showPanel(env,chatId,userId,"⚠️ لم أتمكن من إعادة إرسال ملف المعاينة.\n\n"+reason,{
        inline_keyboard:[
          [{text:"🔄 إعادة إرسال المعاينة",callback_data:"pdf:smart:back"}],
          [{text:"⬅️ قائمة أدوات PDF📑",callback_data:"pdf:menu"}]
        ]
      });
    }
    return;
  }
  if(data.startsWith("pdf:preview:color:")) {
    const selected=data.slice("pdf:preview:color:".length);
    if(!["mono","multi"].includes(selected)) return;
    const row=await env.DB.prepare("SELECT operation FROM hs_pdf_pending_word WHERE telegram_user_id=?").bind(String(userId)).first();
    if(!row) { await editMessage(env,chatId,mid,"انتهت جلسة المعاينة. أعد إرسال النص أو ملف PDF📑.",pdfKeyboard()); return; }
    const {sourceOperation,layoutOptions}=pendingDocumentFields(row);
    await env.DB.prepare("UPDATE hs_pdf_pending_word SET operation=?,updated_at=CURRENT_TIMESTAMP WHERE telegram_user_id=?").bind(sourceOperation+":"+selected+":"+JSON.stringify(layoutOptions),String(userId)).run();
    try { await previewPendingDocument(env,chatId,userId); } catch(error) { await showPanel(env,chatId,userId,"⚠️ "+(error?.message||"تعذرت المعاينة.")); }
    return;
  }
  if(data==="pdf:word:approve") { const row=await env.DB.prepare("SELECT source_name,operation FROM hs_pdf_pending_word WHERE telegram_user_id=?").bind(String(userId)).first(); if(!row) { await editMessage(env,chatId,mid,"انتهت جلسة المعاينة. أعد إرسال النص أو ملف PDF📑.",pdfKeyboard()); return; } const {sourceOperation}=pendingDocumentFields(row); const kind=sourceOperation==="text_to_pdf"?"PDF📑":"وورد"; await setState(env.DB,userId,"pdf:word_name"); await editMessage(env,chatId,mid,"✅ تمت مراجعة الملف كاملاً.\n\nأرسل اسم ملف "+kind+" الآن، أو اختر استخدام الاسم الأصلي.",{inline_keyboard:[[{text:"استخدم الاسم الأصلي",callback_data:"pdf:word:original"}],[{text:"🎛️ الرجوع لتعديل التنسيق",callback_data:"pdf:preview:custom"}],[{text:"❌ إلغاء",callback_data:"pdf:word:cancel"}]]}); return; }
  if(data==="pdf:word:original") { try { await createPendingWord(env,chatId,userId); } catch(error) { await setState(env.DB,userId,""); await editMessage(env,chatId,mid,"⚠️ "+(error?.message || "تعذر إنشاء مستند وورد."),pdfKeyboard()); } return; }
  if(data==="pdf:merge:finish") {
    const row = await env.DB.prepare("SELECT files_json FROM hs_pdf_merge_sessions WHERE telegram_user_id=?").bind(String(userId)).first();
    const files = JSON.parse(row?.files_json || "[]");
    if (files.length < 2) { await editMessage(env,chatId,mid,"أضف ملفي PDF📑 على الأقل قبل الدمج.",{inline_keyboard:[[ {text:"❌ إلغاء",callback_data:"pdf:cancel"} ]]}); return; }
    try {
      await editMessage(env,chatId,mid,"⏳ جارٍ تنزيل الملفات ودمجها...");
      const uploads = [];
      for (const file of files) uploads.push({ field:"files", bytes:await telegramFileBytes(env,file.file_id), name:file.file_name, type:"application/pdf" });
      const { response, bytes } = await callPdfRouter(env,"merge",{},uploads);
      const disposition = response.headers.get("content-disposition") || "";
      const match = disposition.match(/filename="?([^";]+)"?/i);
      await sendTelegramDocument(env,chatId,bytes,match?.[1] || "merged.pdf","application/pdf");
      await env.DB.prepare("DELETE FROM hs_pdf_merge_sessions WHERE telegram_user_id=?").bind(String(userId)).run();
      await setState(env.DB,userId,"");
      await editMessage(env,chatId,mid,"✅ تم دمج " + files.length + " ملفات PDF📑 بنجاح.",pdfKeyboard());
    } catch(error) {
      await editMessage(env,chatId,mid,"⚠️ " + (error?.message || "تعذر دمج الملفات."),pdfKeyboard());
    }
    return;
  }
  if(data.startsWith("pdf:style:")) {
    const parts=data.split(":");
    const colorMode=parts[2], operation=parts[3];
    if(!["mono","multi"].includes(colorMode)||!["text_to_pdf","text_to_word"].includes(operation)) {
      await editMessage(env,chatId,mid,"اختيار تنسيق غير صالح.",pdfKeyboard()); return;
    }
    await editMessage(env,chatId,mid,"🎨 تم اختيار الألوان. اختر طريقة ضبط بقية التنسيق:",{inline_keyboard:[
      [{text:"🧠 تنسيق ذكي تلقائي",callback_data:"pdf:layout:auto:"+operation+":"+colorMode}],
      [{text:"🎛️ تخصيص التنسيق بنفسي",callback_data:"pdf:layout:custom:"+operation+":"+colorMode}],
      [{text:"❌ إلغاء",callback_data:"pdf:cancel"}]
    ]});
    return;
  }
  if(data.startsWith("pdf:layout:auto:")) {
    const parts=data.split(":");
    const operation=parts[3], colorMode=parts[4];
    if(!["text_to_pdf","text_to_word"].includes(operation)||!["mono","multi"].includes(colorMode)) {
      await editMessage(env,chatId,mid,"اختيار تنسيق غير صالح.",pdfKeyboard()); return;
    }
    await setState(env.DB,userId,"pdf:"+operation+":"+colorMode);
    await editMessage(env,chatId,mid,PDF_PROMPTS[operation],{inline_keyboard:[
      [{text:"📄 قائمة PDF📑",callback_data:"pdf:menu"}]
    ]});
    return;
  }
  if(data.startsWith("pdf:layout:custom:")) {
    const parts=data.split(":");
    const operation=parts[3], colorMode=parts[4];
    if(!["text_to_pdf","text_to_word"].includes(operation)||!["mono","multi"].includes(colorMode)) {
      await editMessage(env,chatId,mid,"اختيار تنسيق غير صالح.",pdfKeyboard()); return;
    }
    await setState(env.DB,userId,"pdf:custom:"+operation+":"+colorMode+":font:%7B%7D");
    await showCustomLayoutQuestion(env,chatId,userId,mid,"font");
    return;
  }
  if(data==="pdf:custom:back") {
    const state=await getState(env.DB,userId);
    const match=state.match(/^pdf:custom:([^:]+):([^:]+):([^:]+):(.+)$/);
    if(!match) { await previewPendingDocument(env,chatId,userId); return; }
    const [,operation,colorMode,step,encoded]=match;
    const steps=["font","body","title","h1","h2","page","orientation","margin","line","paragraph"];
    const previous=steps[steps.indexOf(step)-1];
    let options={}; try { options=JSON.parse(decodeURIComponent(encoded)); } catch {}
    if(!previous) {
      await setState(env.DB,userId,"pdf:word_preview");
      await previewPendingDocument(env,chatId,userId);
    } else {
      await setState(env.DB,userId,"pdf:custom:"+operation+":"+colorMode+":"+previous+":"+encodeURIComponent(JSON.stringify(options)));
      await showCustomLayoutQuestion(env,chatId,userId,mid,previous);
    }
    return;
  }
  if(data.startsWith("pdf:custom:pick:")) {
    const state=await getState(env.DB,userId);
    const match=state.match(/^pdf:custom:([^:]+):([^:]+):([^:]+):(.+)$/);
    if(!match) { await editMessage(env,chatId,mid,"انتهت جلسة التنسيق المخصص. ابدأ العملية من جديد.",pdfKeyboard()); return; }
    const [,operation,colorMode,step,encoded]=match;
    const steps=["font","body","title","h1","h2","page","orientation","margin","line","paragraph"];
    const values={font:["Arial","TimesNewRoman"],body:["11","12","14"],title:["16","18","20"],h1:["14","16","18"],h2:["12","14","16"],page:["A4","LETTER"],orientation:["portrait","landscape"],margin:["1.5","2","2.5"],line:["1","1.15","1.5"],paragraph:["2","4","8"]};
    const selected=data.slice("pdf:custom:pick:".length);
    if(!values[step]?.includes(selected)) { await editMessage(env,chatId,mid,"القيمة المختارة غير صالحة.",pdfKeyboard()); return; }
    let options={}; try { options=JSON.parse(decodeURIComponent(encoded)); } catch {}
    const keys={font:"font_name",body:"font_size",title:"title_size",h1:"h1_size",h2:"h2_size",page:"page_size",orientation:"orientation",margin:"margin",line:"line_spacing",paragraph:"paragraph_spacing"};
    options[keys[step]]=step==="page"?selected:step==="font"?(selected==="TimesNewRoman"?"Times New Roman":"Arial"):step==="orientation"?selected:Number(selected);
    const next=steps[steps.indexOf(step)+1];
    if(next) {
      await setState(env.DB,userId,"pdf:custom:"+operation+":"+colorMode+":"+next+":"+encodeURIComponent(JSON.stringify(options)));
      await showCustomLayoutQuestion(env,chatId,userId,mid,next);
    } else {
      if(options.margin!==undefined) {
        options.margin_top=options.margin_bottom=options.margin_left=options.margin_right=options.margin;
        delete options.margin;
      }
      const pending=await env.DB.prepare("SELECT 1 FROM hs_pdf_pending_word WHERE telegram_user_id=?").bind(String(userId)).first();
      if(pending) {
        await env.DB.prepare("UPDATE hs_pdf_pending_word SET operation=?,updated_at=CURRENT_TIMESTAMP WHERE telegram_user_id=?").bind(operation+":"+colorMode+":"+JSON.stringify(options),String(userId)).run();
        await setState(env.DB,userId,"pdf:word_preview");
        try { await previewPendingDocument(env,chatId,userId); }
        catch(error) { await showPanel(env,chatId,userId,"⚠️ "+(error?.message||"تعذرت إعادة المعاينة.")); }
      } else {
        await setState(env.DB,userId,"pdf:"+operation+":"+colorMode+":"+JSON.stringify(options));
        await editMessage(env,chatId,mid,"✅ اكتملت إعدادات التنسيق.\n\nأرسل النص أو الملف لعرض المعاينة الكاملة.",{inline_keyboard:[
          [{text:"❌ إلغاء",callback_data:"pdf:cancel"}]
        ]});
      }
    }
    return;
  }
  if(data.startsWith("pdf:op:")) {
    const operation=data.slice("pdf:op:".length);
    if (!Object.prototype.hasOwnProperty.call(PDF_PROMPTS, operation)) {
      await editMessage(env,chatId,mid,"هذه العملية غير متاحة.",pdfKeyboard()); return;
    }
    if (["word_to_pdf", "ocr"].includes(operation)) {
      await editMessage(env,chatId,mid,"⏸️ هذه العملية تحتاج محركاً خارجياً مجانياً، ولا يوجد محرك مضبوط حالياً. أبقيناها متوقفة حتى لا نرسل ملفاتك إلى خدمة مدفوعة.",pdfKeyboard()); return;
    }
    if (["text_to_pdf", "text_to_word"].includes(operation)) {
      await setState(env.DB,userId,"pdf:"+operation+":multi");
      await editMessage(env,chatId,mid,PDF_PROMPTS[operation],{inline_keyboard:[
        [{text:"📄 قائمة PDF📑",callback_data:"pdf:menu"}]
      ]});
      return;
    }
    if (operation === "merge") {
      await env.DB.prepare("DELETE FROM hs_pdf_merge_sessions WHERE telegram_user_id=?").bind(String(userId)).run();
      await env.DB.prepare("INSERT INTO hs_pdf_merge_sessions(telegram_user_id,files_json) VALUES(?,?)").bind(String(userId), "[]").run();
    }
    if (operation === "split") {
      await setState(env.DB,userId,"pdf:split_range");
    } else {
      await setState(env.DB,userId,"pdf:"+operation);
    }
    await editMessage(env,chatId,mid,PDF_PROMPTS[operation],{inline_keyboard:[
      [{text:"📄 قائمة PDF📑",callback_data:"pdf:menu"}]
    ]});
    return;
  }
  if(data==="nav:tasks"||data==="task:filter:open") { await setState(env.DB,userId,""); await taskScreen(env,chatId,userId,{category:"open"},mid); return; }
  if(data==="task:cancel") { await setState(env.DB,userId,""); await editMessage(env,chatId,mid,"تم إلغاء العملية.",{inline_keyboard:homeButton()}); return; }
  if(data==="task:add") { await promptState(env,chatId,userId,"awaiting_task_title","➕ أرسل تفاصيل المهمة.\n\nمثال: مراجعة نظرية السيطرة / 2027-01-07 / 4",mid); return; }
  if(data==="task:search") { await promptState(env,chatId,userId,"awaiting_task_search","🔎 أرسل كلمة البحث أو جزءاً من اسم المهمة.",mid); return; }
  if(data==="task:categories") { await categoriesMenu(env,chatId,mid); return; }
  if(data==="task:stats") { await statsScreen(env,chatId,userId,mid); return; }
  if(data.startsWith("task:filter:")) {
    const category=data.slice("task:filter:".length);
    const allowed=["all","open","done","overdue","today","upcoming","no_date","no_priority"];
    if(allowed.includes(category)||/^priority:[1-5]$/.test(category)) await taskScreen(env,chatId,userId,{category},mid);
    return;
  }
  let m=data.match(/^task:(toggle|delete|edit|postpone|reminders):(\d+)$/);
  if(m) {
    const action=m[1],id=Number(m[2]),task=await getTask(env.DB,userId,id);
    if(!task) { await editMessage(env,chatId,mid,"لم أجد هذه المهمة.",{inline_keyboard:homeButton()}); return; }
    if(action==="toggle") {
      await env.DB.prepare("UPDATE hs_tasks SET is_done=1-is_done WHERE id=? AND telegram_user_id=?").bind(id,String(userId)).run();
      await env.DB.prepare("DELETE FROM hs_task_reminder_queue WHERE task_id=? AND telegram_user_id=?").bind(id,String(userId)).run();
      await taskScreen(env,chatId,userId,{category:"open"},mid); return;
    }
    if(action==="delete") {
      await env.DB.prepare("DELETE FROM hs_task_reminder_queue WHERE task_id=? AND telegram_user_id=?").bind(id,String(userId)).run();
      await env.DB.prepare("DELETE FROM hs_task_reminder_settings WHERE task_id=? AND telegram_user_id=?").bind(id,String(userId)).run();
      await env.DB.prepare("DELETE FROM hs_tasks WHERE id=? AND telegram_user_id=?").bind(id,String(userId)).run();
      await taskScreen(env,chatId,userId,{category:"open"},mid); return;
    }
    if(action==="edit") {
      const keyboard={inline_keyboard:[
        [{text:"✏️ الاسم",callback_data:`task:edit-field:${id}:title`},{text:"📅 الموعد",callback_data:`task:edit-field:${id}:date`}],
        [{text:"⭐ الأهمية",callback_data:`task:edit-field:${id}:priority`},{text:"🔔 التذكيرات",callback_data:`task:reminders:${id}`}],
        [{text:"⬅️ المهام",callback_data:"nav:tasks"}]
      ]};
      await editMessage(env,chatId,mid,`✏️ تعديل المهمة #${id}\n${task.title}\nالموعد: ${task.due_text||"بلا موعد"}\nالأهمية: ${priorityLabel(task.priority)}\n\nاختر الحقل.`,keyboard); return;
    }
    if(action==="postpone") {
      if(task.is_done||!task.due_text) { await editMessage(env,chatId,mid,"تحتاج هذه العملية إلى مهمة غير مكتملة ولها موعد.",{inline_keyboard:homeButton()}); return; }
      await promptState(env,chatId,userId,`postpone:${id}`,"⏭️ أرسل مدة التأجيل، مثل 15 دقيقة أو ساعتين أو 3 أيام أو أسبوع.",mid); return;
    }
    if(action==="reminders") { await remindersMenu(env,chatId,userId,id,mid); return; }
  }
  m=data.match(/^task:edit-field:(\d+):(title|date|priority)$/);
  if(m) {
    const id=Number(m[1]),field=m[2];
    const prompts={title:"أرسل الاسم الجديد فقط.",date:"أرسل الموعد مثل 2027-01-07 09:00 أو 7 يناير، أو اكتب بلا موعد.",priority:"أرسل رقماً من 1 إلى 5، أو 0 لبلا أهمية."};
    await promptState(env,chatId,userId,`edit:${id}:${field}`,prompts[field],mid); return;
  }
  m=data.match(/^task:reminder-add:(\d+)$/);
  if(m) { const id=Number(m[1]); await promptState(env,chatId,userId,`reminder_add:${id}`,"🔔 أرسل مدة التذكير قبل الموعد، مثل 15 دقيقة أو ساعة أو يوم. أضف كلمة (صامت) لكتم الإشعار.",mid); return; }
  m=data.match(/^task:reminder-delete:(\d+):(\d+)$/);
  if(m) {
    const id=Number(m[1]),rid=Number(m[2]);
    await env.DB.prepare("DELETE FROM hs_task_reminder_queue WHERE setting_id=? AND task_id=? AND telegram_user_id=?").bind(rid,id,String(userId)).run();
    await env.DB.prepare("DELETE FROM hs_task_reminder_settings WHERE id=? AND task_id=? AND telegram_user_id=?").bind(rid,id,String(userId)).run();
    await remindersMenu(env,chatId,userId,id,mid); return;
  }
  await editMessage(env,chatId,mid,"هذا الإجراء غير متاح.",{inline_keyboard:homeButton()});
}
async function handleUpdate(env,update,requestUrl,ctx) {
  if(update.message) return handleMessage(env,update.message,requestUrl,ctx);
  if(update.callback_query) return handleCallback(env,update.callback_query,requestUrl,ctx);
}
async function claimUpdate(db,updateId) {
  const claim=await db.prepare(`INSERT INTO hs_processed_updates(update_id,status,started_at) VALUES(?,'processing',CURRENT_TIMESTAMP)
    ON CONFLICT(update_id) DO UPDATE SET status='processing',started_at=CURRENT_TIMESTAMP,processed_at=NULL
    WHERE hs_processed_updates.status='failed' OR (hs_processed_updates.status='processing' AND hs_processed_updates.started_at<=datetime('now','-5 minutes'))
    RETURNING update_id`).bind(updateId).first();
  return Boolean(claim);
}
async function processReminders(env) {
  await ensureTables(env.DB);
  await env.DB.prepare(`INSERT OR IGNORE INTO hs_task_reminder_queue(setting_id,task_id,telegram_user_id,remind_at)
    SELECT s.id,t.id,t.telegram_user_id,datetime((CASE WHEN length(t.due_text)=10 THEN t.due_text || ' 09:00' ELSE t.due_text END),'-' || s.offset_minutes || ' minutes')
    FROM hs_task_reminder_settings s JOIN hs_tasks t ON t.id=s.task_id
    WHERE t.is_done=0 AND t.due_text<>'' AND datetime((CASE WHEN length(t.due_text)=10 THEN t.due_text || ' 09:00' ELSE t.due_text END),'-' || s.offset_minutes || ' minutes') IS NOT NULL`).run();
  const nowBaghdad= new Date(Date.now()+BAGHDAD_OFFSET_MINUTES*60000).toISOString().slice(0,19).replace("T"," ");
  const retryBefore=new Date(Date.now()+(BAGHDAD_OFFSET_MINUTES-10)*60000).toISOString().slice(0,19).replace("T"," ");
  const rows=await env.DB.prepare(`SELECT q.id,q.setting_id,q.task_id,q.telegram_user_id,q.remind_at,s.disable_notification,t.title,t.due_text
    FROM hs_task_reminder_queue q JOIN hs_task_reminder_settings s ON s.id=q.setting_id
    JOIN hs_tasks t ON t.id=q.task_id
    WHERE q.sent_at='' AND q.remind_at<=? AND (q.last_attempt_at='' OR q.last_attempt_at<=?)
      AND t.is_done=0 ORDER BY q.remind_at LIMIT 15`).bind(nowBaghdad,retryBefore).all();
  for(const row of rows.results||[]) {
    await env.DB.prepare("UPDATE hs_task_reminder_queue SET last_attempt_at=?,attempts=attempts+1 WHERE id=? AND sent_at=''")
      .bind(nowBaghdad,row.id).run();
    try {
      await telegram(env,"sendMessage",{chat_id:Number(row.telegram_user_id),text:`⏰ تذكير من قائمة المهام\n\n📌 ${row.title}\n📅 الموعد: ${row.due_text}\n\nحان وقت التذكير الذي ضبطته.`,disable_notification:Boolean(row.disable_notification)});
      await env.DB.prepare("UPDATE hs_task_reminder_queue SET sent_at=? WHERE id=? AND sent_at=''").bind(nowBaghdad,row.id).run();
    } catch(error) { console.error("Reminder send failed:",error?.message||"Unknown error"); }
  }
}
export default {
  async scheduled(controller,env,ctx) {
    ctx.waitUntil(processReminders(env));
  },
  async fetch(request,env,ctx) {
    const url=new URL(request.url);
    if(request.method==="GET"&&url.pathname==="/") return json({service:"Hard Study Telegram Worker",status:"online",webhook:"POST /telegram/webhook",version:"hard-study-pdf-direct-docx-v2"});
    if(request.method==="GET"&&url.pathname==="/health/telegram") {
      try {
        const [hook,commands,menu] = await Promise.all([
          telegram(env,"getWebhookInfo",{}),
          telegram(env,"getMyCommands",{}),
          telegram(env,"getChatMenuButton",{})
        ]);
        const expected = new URL("/telegram/webhook",request.url).toString();
        return json({
          service:"Hard Study Telegram Worker",
          telegram_api:"connected",
          webhook_url:hook?.url || "",
          webhook_matches_this_preview:(hook?.url || "")===expected,
          pending_updates:Number(hook?.pending_update_count || 0),
          default_commands_count:Array.isArray(commands)?commands.length:0,
          menu_button_type:menu?.type || "unknown"
        });
      } catch(error) {
        return json({
          service:"Hard Study Telegram Worker",
          telegram_api:"error",
          description:error?.telegram?.description || error?.message || "Unknown error"
        },502);
      }
    }
    if(request.method==="GET"&&url.pathname==="/pdf-tools") return Response.redirect(new URL("/pdf-tools/",request.url),302);
    if(request.method==="GET"&&url.pathname==="/pdf-tools/") { const asset=await env.ASSETS.fetch(new Request(new URL("/pdf-tools/index.html",request.url))); const headers=new Headers(asset.headers); headers.set("cache-control","no-store"); headers.set("content-type","text/html; charset=utf-8"); return new Response(asset.body,{status:asset.status,headers}); }
    if(request.method==="POST"&&url.pathname==="/pdf-tools/api") return await handlePdfToolsApi(request,env);
    if(request.method==="POST"&&url.pathname==="/pdf-tools/session") return await handlePdfToolsSession(request,env);
    if(request.method==="GET"&&url.pathname==="/pdf-editor") return Response.redirect(new URL("/pdf-editor/",request.url),302);
    if(request.method==="GET"&&url.pathname==="/pdf-editor/") { const asset=await env.ASSETS.fetch(new Request(new URL("/pdf-editor/index.html",request.url))); const headers=new Headers(asset.headers); headers.set("cache-control","no-store"); headers.set("content-type","text/html; charset=utf-8"); return new Response(asset.body,{status:asset.status,headers}); }
    if(request.method==="POST"&&url.pathname==="/pdf-editor/api") {
      try { return await handlePdfEditorApi(request,env); }
      catch(error) { console.error("PDF editor request failed:",error?.message||"Unknown error"); return json({ok:false,error:error?.message||"تعذر تنفيذ الطلب."},500); }
    }
    if(request.method==="GET"&&url.pathname==="/calculator") return Response.redirect(new URL("/calculator/",request.url),301);
    if(request.method==="GET"&&url.pathname.startsWith("/calculator/")) return env.ASSETS.fetch(request);
    if(request.method==="GET"&&url.pathname==="/health/pdf") {
      const routerUrl = String(env.PDF_ROUTER_URL || DEFAULT_PDF_ROUTER_URL);
      return json({
        service:"Hard Study PDF Preview",
        router_url_configured:Boolean(routerUrl),
        router_url_host:routerUrl ? new URL(routerUrl).host : null,
        router_token_configured:Boolean(env.PDF_ROUTER_TOKEN),
        ready:Boolean(routerUrl && env.PDF_ROUTER_TOKEN)
      });
    }
    if(request.method==="GET"&&url.pathname==="/health/db") {
      try {
        await ensureTables(env.DB);
        const schema=await env.DB.prepare("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('hs_users','hs_tasks','hs_processed_updates','hs_user_states','hs_task_reminder_settings','hs_task_reminder_queue','hs_user_panels')").all();
        const present=new Set((schema.results||[]).map(row=>row.name));
        const required=['hs_users','hs_tasks','hs_processed_updates','hs_user_states','hs_task_reminder_settings','hs_task_reminder_queue','hs_user_panels'];
        const missing=required.filter(name=>!present.has(name));
        if(missing.length) return json({service:"Hard Study",status:"degraded",database:"connected",schema:"incomplete",missing_tables:missing},503);
        return json({service:"Hard Study",status:"online",database:"connected",schema:"ready"});
      } catch(error) {
        console.error("Database health check failed:",error?.message||"Unknown error");
        return json({service:"Hard Study",status:"degraded",database:"unavailable"},503);
      }
    }
    if(url.pathname==="/setup-webhook"&&request.method==="GET") {
      return new Response(`<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><title>Hard Study setup</title><main style="font:16px system-ui;max-width:420px;margin:12vh auto;padding:20px"><h2>إعداد اتصال Hard Study</h2><p>أدخل رمز الإعداد الذي أضفته في Cloudflare Secrets.</p><input id="key" type="password" autocomplete="off" placeholder="رمز الإعداد" style="box-sizing:border-box;width:100%;padding:12px"><button id="go" style="margin-top:12px;padding:12px;width:100%">تسجيل Webhook</button><pre id="out" style="white-space:pre-wrap"></pre><script>document.getElementById('go').onclick=async()=>{const out=document.getElementById('out');out.textContent='جارٍ التسجيل...';try{const r=await fetch('/setup-webhook',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({key:document.getElementById('key').value})});out.textContent=JSON.stringify(await r.json(),null,2)}catch(e){out.textContent='تعذر الاتصال: '+e.message}}</script></main>`,{headers:{"content-type":"text/html; charset=utf-8"}});
    }
    if(url.pathname==="/setup-webhook"&&request.method==="POST") {
      const missing=["WEBHOOK_SETUP_SECRET","TELEGRAM_BOT_TOKEN","TELEGRAM_WEBHOOK_SECRET"].filter(k=>!env[k]);
      if(missing.length) return json({ok:false,error:"Worker is missing required runtime secrets",missing},503);
      let body; try { body=await request.json(); } catch { return json({ok:false,error:"Invalid JSON"},400); }
      if(!safeEqual(body?.key||"",env.WEBHOOK_SETUP_SECRET)) return json({ok:false,error:"رمز الإعداد غير صحيح"},403);
      try {
        const result=await telegram(env,"setWebhook",{url:new URL("/telegram/webhook",request.url).toString(),ip_address:"104.21.17.253",secret_token:env.TELEGRAM_WEBHOOK_SECRET,allowed_updates:["message","callback_query"],drop_pending_updates:false});
        const startMenuConfigured = await configureStartMenu(env);
        commandMenuCleaned = startMenuConfigured;
        return json({ok:true,webhook_registered:result,start_menu_configured:startMenuConfigured,message:startMenuConfigured ? "Webhook registered and /start menu configured" : "Webhook registered, but the /start menu could not be fully configured"});
      } catch(error) {
        const telegramError = error?.telegram || null;
        console.error("Webhook setup failed:", JSON.stringify({
          message: error?.message || "Unknown error",
          http_status: telegramError?.http_status ?? null,
          error_code: telegramError?.error_code ?? null,
          description: telegramError?.description ?? null
        }));
        return json({
          ok: false,
          error: "Telegram rejected webhook setup.",
          ...(telegramError || { diagnostic: "Request failed before a Telegram API response was received." })
        }, 502);
      }
    }
    if(request.method!=="POST"||url.pathname!=="/telegram/webhook") return json({error:"Not found"},404);
    if(!env.TELEGRAM_WEBHOOK_SECRET||!env.TELEGRAM_BOT_TOKEN||!env.DB) return json({error:"Worker secrets or D1 binding are not configured"},503);
    if(!safeEqual(request.headers.get("X-Telegram-Bot-Api-Secret-Token")||"",env.TELEGRAM_WEBHOOK_SECRET)) return json({error:"Unauthorized"},401);
    let update; try { update=await request.json(); } catch { return json({error:"Invalid JSON"},400); }
    if(!Number.isSafeInteger(update?.update_id)||update.update_id<0) return json({error:"Missing or invalid Telegram update_id"},400);
    let claimed=false;
    try {
      await ensureTables(env.DB);
      claimed=await claimUpdate(env.DB,update.update_id);
      if(!claimed) return json({ok:true,duplicate:true});
      await handleUpdate(env,update,request.url,ctx);
      await env.DB.prepare("UPDATE hs_processed_updates SET status='processed',processed_at=CURRENT_TIMESTAMP WHERE update_id=?").bind(update.update_id).run();
      return json({ok:true});
    } catch(error) {
      console.error("Webhook update failed:",error?.message||"Unknown error");
      if(claimed) { try { await env.DB.prepare("UPDATE hs_processed_updates SET status='failed' WHERE update_id=?").bind(update.update_id).run(); } catch {} }
      return json({ok:false,error:"Update processing failed"},500);
    }
  }
};

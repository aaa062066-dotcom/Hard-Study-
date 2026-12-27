const TELEGRAM_API = "https://api.telegram.org";
const CALCULATOR_URL = "https://hard-study-bot.aaa062066.workers.dev/calculator/";
const PLATFORM_URL = "https://aaa062066-dotcom-production.up.railway.app";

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
  const data = await r.json();
  if (!r.ok || !data.ok) throw new Error(`Telegram API request failed: ${method} (${r.status})`);
  return data.result;
}
async function sendMessage(env, chatId, text, replyMarkup) {
  const payload = { chat_id: chatId, text, disable_web_page_preview: true };
  if (replyMarkup) payload.reply_markup = replyMarkup;
  return telegram(env, "sendMessage", payload);
}
async function answerCallback(env, id, text = "") {
  return telegram(env, "answerCallbackQuery", { callback_query_id: id, ...(text ? { text } : {}) });
}
function homeKeyboard() {
  return { inline_keyboard: [
    [{ text: "📝 قائمة المهام", callback_data: "nav:tasks" }, { text: "🧮 الحاسبة العلمية", web_app: { url: CALCULATOR_URL } }],
    [{ text: "🎓 المنصة التعليمية", web_app: { url: PLATFORM_URL } }]
  ] };
}
function homeText() {
  return "هلا بيك في بوت مُساعد المهندس ✈️\n\nمساعدك الدراسي في مكان واحد. اختر الخدمة التي تريدها من الأزرار أدناه.\n\n/help لعرض الأوامر.";
}
function commandOf(text = "") {
  const m = text.trim().match(/^\/([a-z0-9_]+)(?:@\w+)?(?:\s+([\s\S]*))?$/i);
  return m ? { command: m[1].toLowerCase(), argument: (m[2] || "").trim() } : null;
}
async function ensureStateTable(db) {
  await db.prepare(`CREATE TABLE IF NOT EXISTS hs_user_states (
    telegram_user_id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
  )`).run();
}
async function setState(db, userId, state) {
  if (state) {
    await db.prepare(`INSERT INTO hs_user_states (telegram_user_id,state,updated_at) VALUES (?,?,CURRENT_TIMESTAMP)
      ON CONFLICT(telegram_user_id) DO UPDATE SET state=excluded.state,updated_at=CURRENT_TIMESTAMP`).bind(String(userId), state).run();
  } else {
    await db.prepare("DELETE FROM hs_user_states WHERE telegram_user_id=?").bind(String(userId)).run();
  }
}
async function getState(db, userId) {
  const row = await db.prepare("SELECT state FROM hs_user_states WHERE telegram_user_id=?").bind(String(userId)).first();
  return row?.state || "";
}
async function rememberUser(db, user) {
  await db.prepare(`INSERT INTO hs_users (telegram_user_id,username,first_name,last_seen)
    VALUES (?,?,?,CURRENT_TIMESTAMP)
    ON CONFLICT(telegram_user_id) DO UPDATE SET username=excluded.username,first_name=excluded.first_name,last_seen=CURRENT_TIMESTAMP`)
    .bind(String(user.id), (user.username || "").slice(0,100), (user.first_name || "").slice(0,160)).run();
}
async function addTask(db, userId, title) {
  const r = await db.prepare("INSERT INTO hs_tasks (telegram_user_id,title) VALUES (?,?)")
    .bind(String(userId), title.slice(0,500)).run();
  return r.meta.last_row_id;
}
async function listTasks(env, chatId, userId, completed = false) {
  const result = await env.DB.prepare(
    "SELECT id,title,due_text,priority,is_done FROM hs_tasks WHERE telegram_user_id=? AND is_done=? ORDER BY id DESC LIMIT 20"
  ).bind(String(userId), completed ? 1 : 0).all();
  const rows = result.results || [];
  const title = completed ? "✅ المهام المكتملة" : "📝 مهامك غير المكتملة";
  if (!rows.length) {
    await sendMessage(env, chatId, `${title}\n\nلا توجد مهام ${completed ? "مكتملة" : "غير مكتملة"} حالياً.\n\nلإضافة مهمة أرسل /add عنوان المهمة`,
      { inline_keyboard: [[{ text: "➕ إضافة مهمة", callback_data: "task:add" }], [{ text: "🏠 الرئيسية", callback_data: "nav:home" }]] });
    return;
  }
  const lines = [title, ""], keyboard = [];
  for (const t of rows) {
    const priority = Number(t.priority || 0) > 0 ? "⭐".repeat(Math.min(5, Number(t.priority))) : "⚪";
    lines.push(`#${t.id} · ${t.title}`);
    if (t.due_text) lines.push(`   📅 ${t.due_text}`);
    lines.push(`   ${priority}`);
    keyboard.push(completed
      ? [{ text: `↩️ إعادة #${t.id}`, callback_data: `task:restore:${t.id}` }, { text: `🗑️ حذف #${t.id}`, callback_data: `task:delete:${t.id}` }]
      : [{ text: `✅ إكمال #${t.id}`, callback_data: `task:done:${t.id}` }, { text: `🗑️ حذف #${t.id}`, callback_data: `task:delete:${t.id}` }]);
  }
  keyboard.push([{ text: "➕ إضافة مهمة", callback_data: "task:add" }, { text: completed ? "⏳ غير المكتملة" : "✅ المكتملة", callback_data: completed ? "nav:tasks" : "nav:completed" }]);
  keyboard.push([{ text: "🏠 الرئيسية", callback_data: "nav:home" }]);
  await sendMessage(env, chatId, lines.join("\n"), { inline_keyboard: keyboard });
}
async function handleMessage(env, message) {
  if (!message?.chat?.id || !message?.from?.id) return;
  const chatId = message.chat.id, userId = message.from.id, text = message.text || "";
  await rememberUser(env.DB, message.from);
  const parsed = commandOf(text);
  if (!parsed) {
    const state = await getState(env.DB, userId);
    if (state === "awaiting_task_title" && text.trim()) {
      const id = await addTask(env.DB, userId, text.trim());
      await setState(env.DB, userId, "");
      await sendMessage(env, chatId, `✅ أُضيفت المهمة بنجاح. رقمها: #${id}`, { inline_keyboard: [[{ text: "📝 عرض المهام", callback_data: "nav:tasks" }, { text: "🏠 الرئيسية", callback_data: "nav:home" }]] });
      return;
    }
    await sendMessage(env, chatId, homeText(), homeKeyboard());
    return;
  }
  switch (parsed.command) {
    case "start":
      await setState(env.DB, userId, "");
      await sendMessage(env, chatId, homeText(), homeKeyboard());
      break;
    case "help":
      await sendMessage(env, chatId,
        "🛠 أوامر Hard Study\n\n/add عنوان المهمة  إضافة مهمة\n/tasks عرض المهام غير المكتملة\n/completed عرض المهام المكتملة\n/done رقم المهمة  إكمال مهمة\n/restore رقم المهمة  إعادة مهمة مكتملة\n/delete رقم المهمة  حذف مهمة\n/ping فحص الاتصال\n\nيمكنك أيضاً استخدام الأزرار الرئيسية للوصول إلى قائمة المهام والحاسبة العلمية والمنصة التعليمية.",
        { inline_keyboard: [[{ text: "🏠 القائمة الرئيسية", callback_data: "nav:home" }]] });
      break;
    case "ping":
      await sendMessage(env, chatId, "🟢 Hard Study على Cloudflare يستقبل الرسائل ويعالجها بنجاح.");
      break;
    case "add":
      if (parsed.argument) {
        const id = await addTask(env.DB, userId, parsed.argument);
        await sendMessage(env, chatId, `✅ أُضيفت المهمة بنجاح. رقمها: #${id}`, { inline_keyboard: [[{ text: "📝 عرض المهام", callback_data: "nav:tasks" }, { text: "🏠 الرئيسية", callback_data: "nav:home" }]] });
      } else {
        await setState(env.DB, userId, "awaiting_task_title");
        await sendMessage(env, chatId, "➕ أرسل عنوان المهمة في الرسالة التالية.\n\nللإلغاء أرسل /cancel.");
      }
      break;
    case "cancel":
      await setState(env.DB, userId, "");
      await sendMessage(env, chatId, "تم إلغاء العملية.", { inline_keyboard: [[{ text: "🏠 الرئيسية", callback_data: "nav:home" }]] });
      break;
    case "tasks":
      await listTasks(env, chatId, userId, false);
      break;
    case "completed":
      await listTasks(env, chatId, userId, true);
      break;
    case "done":
    case "restore":
    case "delete": {
      const id = Number.parseInt(parsed.argument, 10);
      if (!Number.isSafeInteger(id) || id < 1) {
        await sendMessage(env, chatId, `اكتب رقم المهمة بعد الأمر، مثال: /${parsed.command} 12`);
        break;
      }
      const sql = parsed.command === "delete"
        ? "DELETE FROM hs_tasks WHERE id=? AND telegram_user_id=?"
        : `UPDATE hs_tasks SET is_done=${parsed.command === "done" ? 1 : 0} WHERE id=? AND telegram_user_id=?`;
      const r = await env.DB.prepare(sql).bind(id, String(userId)).run();
      await sendMessage(env, chatId, r.meta.changes
        ? (parsed.command === "delete" ? "🗑️ تم حذف المهمة." : parsed.command === "done" ? "✅ تم إكمال المهمة." : "↩️ تمت إعادة المهمة إلى غير المكتملة.")
        : "لم أعثر على مهمة بهذا الرقم ضمن مهامك.");
      break;
    }
    default:
      await sendMessage(env, chatId, "الأمر غير معروف. أرسل /help أو استخدم القائمة الرئيسية.", homeKeyboard());
  }
}
async function handleCallback(env, callback) {
  if (!callback?.id || !callback?.from?.id || !callback?.message?.chat?.id) return;
  const chatId = callback.message.chat.id, userId = callback.from.id, data = callback.data || "";
  if (data === "nav:home") {
    await answerCallback(env, callback.id);
    await sendMessage(env, chatId, homeText(), homeKeyboard());
    return;
  }
  if (data === "nav:tasks" || data === "nav:completed") {
    await answerCallback(env, callback.id);
    await listTasks(env, chatId, userId, data === "nav:completed");
    return;
  }
  if (data === "task:add") {
    await answerCallback(env, callback.id);
    await setState(env.DB, userId, "awaiting_task_title");
    await sendMessage(env, chatId, "➕ أرسل عنوان المهمة في الرسالة التالية.\n\nللإلغاء أرسل /cancel.");
    return;
  }
  const m = data.match(/^task:(done|restore|delete):(\d+)$/);
  if (!m) {
    await answerCallback(env, callback.id, "هذا الإجراء غير متاح.");
    return;
  }
  const action = m[1], id = Number(m[2]);
  const sql = action === "delete"
    ? "DELETE FROM hs_tasks WHERE id=? AND telegram_user_id=?"
    : `UPDATE hs_tasks SET is_done=${action === "done" ? 1 : 0} WHERE id=? AND telegram_user_id=?`;
  const r = await env.DB.prepare(sql).bind(id, String(userId)).run();
  await answerCallback(env, callback.id, r.meta.changes ? "تم تنفيذ الإجراء." : "المهمة غير موجودة.");
  await listTasks(env, chatId, userId, false);
}
async function handleUpdate(env, update) {
  if (update.message) return handleMessage(env, update.message);
  if (update.callback_query) return handleCallback(env, update.callback_query);
}
async function claimUpdate(db, updateId) {
  const claim = await db.prepare(`INSERT INTO hs_processed_updates (update_id,status,started_at)
    VALUES (?,'processing',CURRENT_TIMESTAMP)
    ON CONFLICT(update_id) DO UPDATE SET status='processing',started_at=CURRENT_TIMESTAMP,processed_at=NULL
    WHERE hs_processed_updates.status='failed'
    OR (hs_processed_updates.status='processing' AND hs_processed_updates.started_at<=datetime('now','-5 minutes'))
    RETURNING update_id`).bind(updateId).first();
  return Boolean(claim);
}
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/") {
      return json({ service: "Hard Study Telegram Worker", status: "online", webhook: "POST /telegram/webhook", version: "restored-main-menu-v1" });
    }
    if (request.method === "GET" && url.pathname === "/calculator") {
      return Response.redirect(new URL("/calculator/", request.url), 301);
    }
    if (request.method === "GET" && url.pathname.startsWith("/calculator/")) {
      return env.ASSETS.fetch(request);
    }
    if (request.method === "GET" && url.pathname === "/health/db") {
      try {
        await env.DB.prepare("SELECT 1 AS ok").first();
        return json({ service: "Hard Study", status: "online", database: "connected" });
      } catch (error) {
        console.error("Database health check failed:", error?.message || "Unknown error");
        return json({ service: "Hard Study", status: "degraded", database: "unavailable" }, 503);
      }
    }
    if (url.pathname === "/setup-webhook" && request.method === "GET") {
      return new Response(`<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><title>Hard Study setup</title><main style="font:16px system-ui;max-width:420px;margin:12vh auto;padding:20px"><h2>إعداد اتصال Hard Study</h2><p>أدخل رمز الإعداد الذي أضفته في Cloudflare Secrets.</p><input id="key" type="password" autocomplete="off" placeholder="رمز الإعداد" style="box-sizing:border-box;width:100%;padding:12px"><button id="go" style="margin-top:12px;padding:12px;width:100%">تسجيل Webhook</button><pre id="out" style="white-space:pre-wrap"></pre><script>document.getElementById('go').onclick=async()=>{const out=document.getElementById('out');out.textContent='جارٍ التسجيل...';try{const r=await fetch('/setup-webhook',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({key:document.getElementById('key').value})});out.textContent=JSON.stringify(await r.json(),null,2)}catch(e){out.textContent='تعذر الاتصال: '+e.message}}</script></main>`, { headers: { "content-type": "text/html; charset=utf-8" } });
    }
    if (url.pathname === "/setup-webhook" && request.method === "POST") {
      const missing = ["WEBHOOK_SETUP_SECRET","TELEGRAM_BOT_TOKEN","TELEGRAM_WEBHOOK_SECRET"].filter(k => !env[k]);
      if (missing.length) return json({ ok: false, error: "Worker is missing required runtime secrets", missing }, 503);
      let body; try { body = await request.json(); } catch { return json({ ok: false, error: "Invalid JSON" }, 400); }
      if (!safeEqual(body?.key || "", env.WEBHOOK_SETUP_SECRET)) return json({ ok: false, error: "رمز الإعداد غير صحيح" }, 403);
      try {
        const result = await telegram(env, "setWebhook", {
          url: new URL("/telegram/webhook", request.url).toString(),
          secret_token: env.TELEGRAM_WEBHOOK_SECRET,
          allowed_updates: ["message","callback_query"],
          drop_pending_updates: false
        });
        return json({ ok: true, webhook_registered: result, message: "Webhook registered successfully" });
      } catch (error) {
        console.error("Webhook setup failed:", error?.message || "Unknown error");
        return json({ ok: false, error: "Telegram rejected webhook setup. Check bot token and webhook URL." }, 502);
      }
    }
    if (request.method !== "POST" || url.pathname !== "/telegram/webhook") return json({ error: "Not found" }, 404);
    if (!env.TELEGRAM_WEBHOOK_SECRET || !env.TELEGRAM_BOT_TOKEN || !env.DB) return json({ error: "Worker secrets or D1 binding are not configured" }, 503);
    if (!safeEqual(request.headers.get("X-Telegram-Bot-Api-Secret-Token") || "", env.TELEGRAM_WEBHOOK_SECRET)) return json({ error: "Unauthorized" }, 401);
    let update; try { update = await request.json(); } catch { return json({ error: "Invalid JSON" }, 400); }
    if (!Number.isSafeInteger(update?.update_id) || update.update_id < 0) return json({ error: "Missing or invalid Telegram update_id" }, 400);
    let claimed = false;
    try {
      await ensureStateTable(env.DB);
      claimed = await claimUpdate(env.DB, update.update_id);
      if (!claimed) return json({ ok: true, duplicate: true });
      await handleUpdate(env, update);
      await env.DB.prepare("UPDATE hs_processed_updates SET status='processed',processed_at=CURRENT_TIMESTAMP WHERE update_id=?").bind(update.update_id).run();
      return json({ ok: true });
    } catch (error) {
      console.error("Webhook update failed:", error?.message || "Unknown error");
      if (claimed) {
        try { await env.DB.prepare("UPDATE hs_processed_updates SET status='failed' WHERE update_id=?").bind(update.update_id).run(); } catch {}
      }
      return json({ ok: false, error: "Update processing failed" }, 500);
    }
  }
};

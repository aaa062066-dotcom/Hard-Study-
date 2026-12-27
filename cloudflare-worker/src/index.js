const TELEGRAM_API = "https://api.telegram.org";

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json; charset=utf-8" },
  });
}

function safeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string") return false;
  const left = new TextEncoder().encode(a);
  const right = new TextEncoder().encode(b);
  if (left.length !== right.length) return false;
  let mismatch = 0;
  for (let i = 0; i < left.length; i++) mismatch |= left[i] ^ right[i];
  return mismatch === 0;
}

async function telegram(env, method, payload) {
  if (!env.TELEGRAM_BOT_TOKEN) throw new Error("TELEGRAM_BOT_TOKEN is not configured");
  const response = await fetch(`${TELEGRAM_API}/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
  const result = await response.json();
  if (!response.ok || !result.ok) {
    throw new Error(`Telegram API request failed: ${method} (${response.status})`);
  }
  return result.result;
}

async function sendMessage(env, chatId, text, replyMarkup) {
  const payload = { chat_id: chatId, text, disable_web_page_preview: true };
  if (replyMarkup) payload.reply_markup = replyMarkup;
  return telegram(env, "sendMessage", payload);
}

async function answerCallback(env, callbackId, text = "") {
  return telegram(env, "answerCallbackQuery", {
    callback_query_id: callbackId,
    ...(text ? { text } : {}),
  });
}

async function rememberUser(db, user) {
  if (!user?.id) return;
  await db.prepare(
    `INSERT INTO hs_users (telegram_user_id, username, first_name, last_seen)
     VALUES (?, ?, ?, CURRENT_TIMESTAMP)
     ON CONFLICT(telegram_user_id) DO UPDATE SET
       username = excluded.username,
       first_name = excluded.first_name,
       last_seen = CURRENT_TIMESTAMP`,
  ).bind(
    String(user.id),
    (user.username || "").slice(0, 100),
    (user.first_name || "").slice(0, 160),
  ).run();
}

function commandOf(text = "") {
  const trimmed = text.trim();
  const match = trimmed.match(/^\/([a-z0-9_]+)(?:@\w+)?(?:\s+([\s\S]*))?$/i);
  return match ? { command: match[1].toLowerCase(), argument: (match[2] || "").trim() } : null;
}

async function listTasks(env, chatId, userId) {
  const result = await env.DB.prepare(
    "SELECT id, title, due_text FROM hs_tasks WHERE telegram_user_id = ? AND is_done = 0 ORDER BY id DESC LIMIT 15",
  ).bind(String(userId)).all();

  if (!result.results.length) {
    await sendMessage(env, chatId, "📝 لا توجد مهام غير مكتملة حالياً.\n\nلإضافة مهمة أرسل:\n/add عنوان المهمة");
    return;
  }

  const lines = ["📝 مهامك غير المكتملة:"];
  const keyboard = [];
  for (const task of result.results) {
    lines.push(`• #${task.id}  ${task.title}${task.due_text ? ` | ${task.due_text}` : ""}`);
    keyboard.push([{ text: `✅ إكمال #${task.id}`, callback_data: `done:${task.id}` }]);
  }
  await sendMessage(env, chatId, lines.join("\n"), { inline_keyboard: keyboard });
}

const LEGACY_OWNER_ID = "1153829962";

// Read-only bridge for the imported FadeHost records. Never writes to legacy tables.
function normalizeDigits(value) { return String(value || "").replace(/[٠-٩]/g, d => "٠١٢٣٤٥٦٧٨٩".indexOf(d)); }
function parseLegacyTaskInput(raw) {
  let value=normalizeDigits(raw).trim(); if(!value) throw new Error("اكتب عنوان المهمة أولاً.");
  let due=""; const patterns=[/\b(20\d{2})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}:\d{2}))?\b/,/\b(\d{1,2})[-/](\d{1,2})[-/](20\d{2})(?:[ T](\d{1,2}:\d{2}))?\b/,/\b(\d{1,2})[-/](\d{1,2})\b/];
  for(let i=0;i<patterns.length;i++){ const m=value.match(patterns[i]); if(!m) continue; let y,mo,d,clock="";
    if(i===0){y=m[1];mo=m[2];d=m[3];clock=m[4]||"";} else if(i===1){d=m[1];mo=m[2];y=m[3];clock=m[4]||"";} else {d=m[1];mo=m[2];const n=new Date();y=String(n.getFullYear());const c=new Date(Number(y),Number(mo)-1,Number(d));if(c<new Date(n.getFullYear(),n.getMonth(),n.getDate()))y=String(n.getFullYear()+1);}
    const yy=Number(y),mm=Number(mo),dd=Number(d),check=new Date(yy,mm-1,dd); if(check.getFullYear()!==yy||check.getMonth()!==mm-1||check.getDate()!==dd) throw new Error("التاريخ غير صحيح. استخدم YYYY-MM-DD أو يوم-شهر.");
    due=String(yy).padStart(4,"0")+"-"+String(mm).padStart(2,"0")+"-"+String(dd).padStart(2,"0")+(clock?" "+clock:""); value=value.replace(m[0]," "); break; }
  let priority=0;const pm=value.match(/(?:^|[\s/])([0-5])\s*$/);if(pm){priority=Number(pm[1]);value=value.slice(0,pm.index)+" ";}
  const title=value.replace(/[\s/|،]+$/g,"").replace(/^[\s/|،]+/g,"").replace(/\s+/g," ").trim();if(!title)throw new Error("لم أستطع تحديد عنوان المهمة.");return {title:title.slice(0,500),due,priority};
}
async function listLegacyTasks(env,chatId,userId){
  const r=await env.DB.prepare("SELECT id,title,due_text,priority,is_done FROM hs_legacy_tasks WHERE user_id=? ORDER BY is_done,CASE WHEN due_text='' THEN 1 ELSE 0 END,due_text ASC,id DESC LIMIT 30").bind(String(userId)).all();
  if(!r.results.length){await sendMessage(env,chatId,"📝 لا توجد مهام حالياً. أرسل /add عنوان المهمة لإضافة أول مهمة.");return;}
  const lines=["📝 قائمة المهام:"],keyboard=[];for(const t of r.results){const done=Number(t.is_done);const p=Number(t.priority)>0?"⭐".repeat(Math.min(5,Number(t.priority))):"⚪";lines.push((done?"✅":"⏳")+" #"+t.id+" "+t.title+" | "+p+(t.due_text?" | "+t.due_text:" | بلا موعد"));keyboard.push([{text:done?"↩️ إعادة #"+t.id:"✅ إكمال #"+t.id,callback_data:"legacy_toggle:"+t.id},{text:"🗑️ حذف #"+t.id,callback_data:"legacy_delete:"+t.id}]);}
  await sendMessage(env,chatId,lines.join("\n"),{inline_keyboard:keyboard});
}
async function listLegacyProfile(env, chatId, userId) {
  if (String(userId) !== LEGACY_OWNER_ID) {
    await sendMessage(env, chatId, "هذا الأمر مخصص لمالك البوت فقط.");
    return;
  }
  const row = await env.DB.prepare(
    "SELECT full_name, university, department, stage, updated_at FROM hs_legacy_profiles WHERE user_id = ?",
  ).bind(String(userId)).first();
  if (!row) {
    await sendMessage(env, chatId, "لا يوجد ملف شخصي قديم لهذا الحساب.");
    return;
  }
  await sendMessage(env, chatId,
    "👤 الملف الشخصي المستعاد\n\n" +
    "الاسم: " + (row.full_name || "غير محدد") + "\n" +
    "الجامعة: " + (row.university || "غير محددة") + "\n" +
    "القسم: " + (row.department || "غير محدد") + "\n" +
    "المرحلة: " + (row.stage || "غير محددة") + "\n" +
    "آخر تحديث: " + (row.updated_at || "غير معروف") +
    "\n\nمعاينة للقراءة فقط.");
}

async function listLegacyNotes(env, chatId, userId) {
  if (String(userId) !== LEGACY_OWNER_ID) {
    await sendMessage(env, chatId, "هذا الأمر مخصص لمالك البوت فقط.");
    return;
  }
  const result = await env.DB.prepare(
    "SELECT id, title, body, created_at FROM hs_legacy_notes WHERE user_id = ? ORDER BY id DESC LIMIT 10",
  ).bind(String(userId)).all();
  if (!result.results.length) {
    await sendMessage(env, chatId, "لا توجد ملاحظات قديمة لهذا الحساب.");
    return;
  }
  const lines = ["🗒 الملاحظات المستعادة:"];
  for (const row of result.results) {
    lines.push("\n#" + row.id + " " + (row.title || "ملاحظة") +
      "\n" + String(row.body || "").slice(0, 2500) +
      (row.created_at ? "\n" + row.created_at : ""));
  }
  lines.push("\nمعاينة للقراءة فقط.");
  await sendMessage(env, chatId, lines.join("\n"));
}

async function listLegacyCalendar(env, chatId, userId) {
  if (String(userId) !== LEGACY_OWNER_ID) {
    await sendMessage(env, chatId, "هذا الأمر مخصص لمالك البوت فقط.");
    return;
  }
  const result = await env.DB.prepare(
    "SELECT id, title, event_date FROM hs_legacy_calendar WHERE user_id = ? ORDER BY event_date, id LIMIT 25",
  ).bind(String(userId)).all();
  if (!result.results.length) {
    await sendMessage(env, chatId, "لا توجد أحداث قديمة في التقويم لهذا الحساب.");
    return;
  }
  const lines = ["📅 أحداث التقويم المستعادة:"];
  for (const row of result.results) {
    lines.push("• #" + row.id + " " + row.title + " | " + row.event_date);
  }
  lines.push("معاينة للقراءة فقط.");
  await sendMessage(env, chatId, lines.join("\n"));
}

async function handleMessage(env, message) {
  if (!message?.chat?.id || !message?.from?.id) return;
  const chatId = message.chat.id;
  const userId = message.from.id;
  const text = message.text || "";
  await rememberUser(env.DB, message.from);

  const parsed = commandOf(text);
  if (!parsed) {
    await sendMessage(env, chatId, "وصلتني رسالتك. استخدم /help لمعرفة الأوامر المتاحة حالياً.");
    return;
  }

  switch (parsed.command) {
    case "start":
      await sendMessage(env, chatId,
        "هلا بيك في بوت مُساعد المهندس ✈️\n\nهذه نسخة الاختبار الجديدة من Hard Study.\nاستخدم /help لعرض الوظائف المتاحة في هذه المرحلة.");
      break;
    case "help":
      await sendMessage(env, chatId,
        "🛠 أوامر نسخة الاختبار\\n\\n/add عنوان المهمة  إضافة مهمة\\n/tasks عرض المهام\\n/done رقم المهمة  إكمال مهمة\\n/delete رقم المهمة  حذف مهمة\\n/legacy_tasks معاينة المهام القديمة\\n/legacy_profile معاينة الملف الشخصي القديم\\n/legacy_notes معاينة الملاحظات القديمة\\n/legacy_calendar معاينة التقويم القديم\\n/ping فحص الاتصال\\n\\nبيانات النسخة القديمة للقراءة فقط في هذه المرحلة.");
      break;
    case "ping":
      await sendMessage(env, chatId, "🟢 Hard Study على Cloudflare يستقبل الرسائل بنجاح.");
      break;
    case "add": {
      if(!parsed.argument){await sendMessage(env,chatId,"اكتب المهمة بعد الأمر. مثال:\n/add مراجعة نظرية السيطرة / 2027-01-07 / 5");break;}
      let task;
      try { task=parseLegacyTaskInput(parsed.argument); }
      catch(error) { await sendMessage(env,chatId,error.message || "صيغة المهمة غير واضحة."); break; }
      const ins=await env.DB.prepare("INSERT INTO hs_legacy_tasks (user_id,title,due_text,priority,is_done,created_at) VALUES (?,?,?,?,0,datetime('now'))").bind(String(userId),task.title,task.due,task.priority).run();
      if(task.due) await env.DB.prepare("INSERT INTO hs_legacy_calendar (user_id,task_id,title,event_date,created_at) VALUES (?,?,?,?,datetime('now'))").bind(String(userId),ins.meta.last_row_id,task.title,task.due).run();
      await sendMessage(env,chatId,"✅ أُضيفت المهمة. رقمها: #"+ins.meta.last_row_id+"\nاستخدم /tasks لعرض القائمة.");break;
    }
    case "tasks": await listLegacyTasks(env,chatId,userId); break;
    case "legacy_tasks":
      await listLegacyTasks(env, chatId, userId);
      break;
    case "legacy_profile":
      await listLegacyProfile(env, chatId, userId);
      break;
    case "legacy_notes":
      await listLegacyNotes(env, chatId, userId);
      break;
    case "legacy_calendar":
      await listLegacyCalendar(env, chatId, userId);
      break;
    case "done":
    case "delete": {
      const id = Number.parseInt(parsed.argument, 10);
      if (!Number.isSafeInteger(id) || id < 1) {
        await sendMessage(env, chatId, `اكتب رقم المهمة بعد الأمر، مثال: /${parsed.command} 12`);
        break;
      }
      const sql = parsed.command === "done" ? "UPDATE hs_legacy_tasks SET is_done = 1 WHERE id = ? AND user_id = ?" : "DELETE FROM hs_legacy_tasks WHERE id = ? AND user_id = ?";
      const result = await env.DB.prepare(sql).bind(id, String(userId)).run();
      if (result.meta.changes && parsed.command === "delete") {
        await env.DB.prepare("DELETE FROM hs_legacy_calendar WHERE task_id = ? AND user_id = ?").bind(id, String(userId)).run();
        await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_queue WHERE task_id = ? AND user_id = ?").bind(id, String(userId)).run();
        await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_settings WHERE task_id = ? AND user_id = ?").bind(id, String(userId)).run();
        await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_settings WHERE task_id = ? AND user_id = ?").bind(id, String(userId)).run();
        await env.DB.prepare("DELETE FROM hs_legacy_task_reminders WHERE task_id = ? AND user_id = ?").bind(id, String(userId)).run();
      }
      if (result.meta.changes && parsed.command === "done") {
        await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_queue WHERE task_id = ? AND user_id = ?").bind(id, String(userId)).run();
      }
      await sendMessage(env, chatId, result.meta.changes
        ? (parsed.command === "done" ? "✅ تم إكمال المهمة." : "🗑️ تم حذف المهمة.")
        : "لم أعثر على مهمة بهذا الرقم ضمن مهامك.");
      break;
    }
    default:
      await sendMessage(env, chatId, "الأمر غير معروف. أرسل /help لعرض الأوامر المتاحة.");
  }
}

async function handleCallback(env, callback) {
  if (!callback?.id || !callback?.from?.id || !callback?.message?.chat?.id) return;
  const match=(callback.data||"").match(/^legacy_(toggle|delete):(\d+)$/);
  if(!match){await answerCallback(env,callback.id,"هذا الإجراء غير متاح.");return;}
  const id=Number(match[2]),action=match[1],uid=String(callback.from.id);
  const sql=action==="toggle"?"UPDATE hs_legacy_tasks SET is_done=1-is_done WHERE id=? AND user_id=?":"DELETE FROM hs_legacy_tasks WHERE id=? AND user_id=?";
  const result=await env.DB.prepare(sql).bind(id,uid).run();
  if(action==="delete"&&result.meta.changes){
    await env.DB.prepare("DELETE FROM hs_legacy_calendar WHERE task_id=? AND user_id=?").bind(id,uid).run();
    await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_queue WHERE task_id=? AND user_id=?").bind(id,uid).run();
    await env.DB.prepare("DELETE FROM hs_legacy_task_reminder_settings WHERE task_id=? AND user_id=?").bind(id,uid).run();
    await env.DB.prepare("DELETE FROM hs_legacy_task_reminders WHERE task_id=? AND user_id=?").bind(id,uid).run();
  }
  await answerCallback(env,callback.id,result.meta.changes?(action==="toggle"?"تم تحديث حالة المهمة.":"تم حذف المهمة."):"المهمة غير موجودة.");
  await listLegacyTasks(env,callback.message.chat.id,callback.from.id);
}

async function handleUpdate(env, update) {
  if (update.message) return handleMessage(env, update.message);
  if (update.edited_message) return;
  if (update.callback_query) return handleCallback(env, update.callback_query);
}

async function claimUpdate(db, updateId) {
  // Claim once. A stale claim can be retried after five minutes if an execution was interrupted.
  const claim = await db.prepare(
    `INSERT INTO hs_processed_updates (update_id, status, started_at)
     VALUES (?, 'processing', CURRENT_TIMESTAMP)
     ON CONFLICT(update_id) DO UPDATE SET
       status = 'processing',
       started_at = CURRENT_TIMESTAMP,
       processed_at = NULL
     WHERE hs_processed_updates.status = 'failed'
        OR (
          hs_processed_updates.status = 'processing'
          AND hs_processed_updates.started_at <= datetime('now', '-5 minutes')
        )
     RETURNING update_id`,
  ).bind(updateId).first();
  return Boolean(claim);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (request.method === "GET" && url.pathname === "/") {
      return json({
        service: "Hard Study Telegram Worker",
        status: "online",
        webhook: "POST /telegram/webhook",
      });
    }

    if (url.pathname === "/setup-webhook" && request.method === "GET") {
      return new Response(`<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><title>Hard Study setup</title><main style="font:16px system-ui;max-width:420px;margin:12vh auto;padding:20px"><h2>إعداد اتصال Hard Study</h2><p>أدخل رمز الإعداد الذي ستضيفه في Cloudflare Secrets.</p><input id="key" type="password" autocomplete="off" placeholder="رمز الإعداد" style="box-sizing:border-box;width:100%;padding:12px"><button id="go" style="margin-top:12px;padding:12px;width:100%">تسجيل Webhook</button><pre id="out" style="white-space:pre-wrap"></pre><script>document.getElementById('go').onclick=async()=>{const out=document.getElementById('out');out.textContent='جارٍ التسجيل...';try{const r=await fetch('/setup-webhook',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({key:document.getElementById('key').value})});out.textContent=JSON.stringify(await r.json(),null,2)}catch(e){out.textContent='تعذر الاتصال: '+e.message}}</script></main>`, { headers: { "content-type": "text/html; charset=utf-8" } });
    }

    if (url.pathname === "/setup-webhook" && request.method === "POST") {
      // Fail closed by default. Explicitly enable webhook registration only on the intended production Worker.
      if (env.WEBHOOK_SETUP_ENABLED !== "true") {
        return json({ ok: false, error: "Webhook setup is disabled for this Worker environment" }, 403);
      }
      const missing = ["WEBHOOK_SETUP_SECRET", "TELEGRAM_BOT_TOKEN", "TELEGRAM_WEBHOOK_SECRET"]
        .filter((name) => !env[name]);
      if (missing.length) {
        return json({ ok: false, error: "Worker is missing required runtime secrets", missing }, 503);
      }
      let body;
      try { body = await request.json(); } catch { return json({ ok: false, error: "Invalid JSON" }, 400); }
      if (!safeEqual(body?.key || "", env.WEBHOOK_SETUP_SECRET)) {
        return json({ ok: false, error: "رمز الإعداد غير صحيح" }, 403);
      }
      try {
        const result = await telegram(env, "setWebhook", {
          url: new URL("/telegram/webhook", request.url).toString(),
          secret_token: env.TELEGRAM_WEBHOOK_SECRET,
          allowed_updates: ["message", "callback_query"],
          drop_pending_updates: false
        });
        return json({ ok: true, webhook_registered: result, message: "Webhook registered successfully" });
      } catch (error) {
        console.error("Webhook setup failed:", error?.message || "Unknown error");
        return json({ ok: false, error: "Telegram rejected webhook setup. Check bot token and webhook URL." }, 502);
      }
    }

    if (request.method !== "POST" || url.pathname !== "/telegram/webhook") {
      return json({ error: "Not found" }, 404);
    }

    if (!env.TELEGRAM_WEBHOOK_SECRET || !env.TELEGRAM_BOT_TOKEN || !env.DB) {
      return json({ error: "Worker secrets or D1 binding are not configured" }, 503);
    }

    const suppliedSecret = request.headers.get("X-Telegram-Bot-Api-Secret-Token") || "";
    if (!safeEqual(suppliedSecret, env.TELEGRAM_WEBHOOK_SECRET)) {
      return json({ error: "Unauthorized" }, 401);
    }

    let update;
    try {
      update = await request.json();
    } catch {
      return json({ error: "Invalid JSON" }, 400);
    }

    if (!Number.isSafeInteger(update?.update_id) || update.update_id < 0) {
      return json({ error: "Missing or invalid Telegram update_id" }, 400);
    }

    let claimed = false;
    try {
      claimed = await claimUpdate(env.DB, update.update_id);
      if (!claimed) return json({ ok: true, duplicate: true });

      await handleUpdate(env, update);

      await env.DB.prepare(
        "UPDATE hs_processed_updates SET status = 'processed', processed_at = CURRENT_TIMESTAMP WHERE update_id = ?",
      ).bind(update.update_id).run();

      return json({ ok: true });
    } catch (error) {
      console.error("Webhook update failed:", error?.message || "Unknown error");
      if (claimed) {
        try {
          await env.DB.prepare(
            "UPDATE hs_processed_updates SET status = 'failed' WHERE update_id = ?",
          ).bind(update.update_id).run();
        } catch (markError) {
          console.error("Could not mark Telegram update as failed:", markError?.message || "Unknown error");
        }
      }
      // A 5xx response asks Telegram to retry the update instead of silently dropping it.
      return json({ ok: false, error: "Update processing failed" }, 500);
    }
  },
};

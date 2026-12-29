const API_BASE = "https://api.ilovepdf.com";

function errorText(value) {
  if (typeof value === "string") return value;
  if (value && typeof value === "object") return String(value.message || value.description || value.code || JSON.stringify(value));
  return "";
}

async function parseResponse(response, stage = "API", secret = "") {
  let data;
  try { data = await response.json(); }
  catch {
    throw new Error("[" + stage + "] HTTP " + response.status + ": أعادت الخدمة استجابة غير JSON.");
  }
  if (!response.ok || data.ok === false) {
    const nestedError = data.error;
    const code = data.error_code || data.code || data.type ||
      (nestedError && typeof nestedError === "object" ? nestedError.code : "");
    const description = data.description || data.message || errorText(nestedError) || data.status_message || "رفضت الخدمة الطلب.";
    const requestId = response.headers.get("x-request-id") || response.headers.get("x-correlation-id") || "";
    let detail = String(description).slice(0, 260);
    if (secret) detail = detail.split(secret).join("[REDACTED]");
    const authHint = response.status === 401 || response.status === 403
      ? " | تحقق من Project Secret Key وصلاحيته والمشروع المرتبط به."
      : "";
    throw new Error("[" + stage + "] HTTP " + response.status +
      (code ? " | code: " + String(code).slice(0, 80) : "") +
      (requestId ? " | request_id: " + String(requestId).slice(0, 100) : "") +
      " | " + detail + authHint);
  }
  return data;
}

export async function runILovePdf(env, tool, inputFiles, options = {}) {
  const secret = env.ILOVEAPI_SECRET_KEY || env.ILOVEPDF_SECRET_KEY || "";
  if (!secret) throw new Error("خدمة iLovePDF غير مهيأة. أضف Secret باسم ILOVEAPI_SECRET_KEY في إعدادات Preview.");
  if (!Array.isArray(inputFiles) || !inputFiles.length) throw new Error("لم يتم استلام أي ملف.");
  const headers = { "X-Api-Key": secret };
  const start = await fetch(API_BASE + "/v1/start/" + encodeURIComponent(tool), { headers });
  const taskInfo = await parseResponse(start, "START", secret);
  if (!taskInfo.server || !taskInfo.task) throw new Error("لم تُرجع iLovePDF بيانات المهمة المطلوبة.");

  const uploadedFiles = [];
  for (const file of inputFiles) {
    const form = new FormData();
    form.append("task", taskInfo.task);
    form.append("file", new Blob([file.bytes], { type: file.type || "application/octet-stream" }), file.name || "document");
    const response = await fetch("https://" + taskInfo.server + "/v1/upload", { method: "POST", headers, body: form });
    const uploaded = await parseResponse(response, "UPLOAD", secret);
    if (!uploaded.server_filename) throw new Error("لم يؤكد iLovePDF استلام أحد الملفات.");
    uploadedFiles.push({
      server_filename: uploaded.server_filename,
      filename: file.name || "document",
      ...(file.rotate ? { rotate: file.rotate } : {})
    });
  }

  const process = await fetch("https://" + taskInfo.server + "/v1/process", {
    method: "POST",
    headers: { ...headers, "Content-Type": "application/json" },
    body: JSON.stringify({ task: taskInfo.task, tool, files: uploadedFiles, ...options })
  });
  const processed = await parseResponse(process, "PROCESS", secret);
  if (processed.status && !["TaskSuccess", "TaskSuccessWithWarnings"].includes(processed.status)) {
    throw new Error("[PROCESS] " + String(processed.status_message || "لم تكتمل معالجة الملف لدى iLovePDF.").slice(0, 300));
  }

  const download = await fetch("https://" + taskInfo.server + "/v1/download/" + encodeURIComponent(taskInfo.task), { headers });
  if (!download.ok) await parseResponse(download, "DOWNLOAD", secret);
  const bytes = new Uint8Array(await download.arrayBuffer());
  if (!bytes.length) throw new Error("أعاد iLovePDF ملفاً فارغاً.");
  if (bytes.length > 30 * 1024 * 1024) throw new Error("حجم الناتج أكبر من الحد الآمن للإرسال عبر البوت (30 MB).");
  const isZip = bytes[0] === 0x50 && bytes[1] === 0x4b;
  const isPdf = bytes[0] === 0x25 && bytes[1] === 0x50 && bytes[2] === 0x44 && bytes[3] === 0x46;
  if (!isZip && !isPdf && tool !== "extract") throw new Error("صيغة الملف الناتج من iLovePDF غير متوقعة.");
  const ext = isZip ? "zip" : tool === "extract" ? "txt" : "pdf";
  return { bytes, ext };
}

export async function getTelegramFile(env, fileId) {
  const token = env.TELEGRAM_BOT_TOKEN;
  const metaResponse = await fetch("https://api.telegram.org/bot" + token + "/getFile", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ file_id: fileId })
  });
  const meta = await parseResponse(metaResponse);
  const path = meta.result && meta.result.file_path;
  if (!path) throw new Error("لم أتمكن من تحديد مسار الملف في تيليجرام.");
  const response = await fetch("https://api.telegram.org/file/bot" + token + "/" + path);
  if (!response.ok) throw new Error("تعذر تنزيل الملف من تيليجرام.");
  const bytes = new Uint8Array(await response.arrayBuffer());
  if (!bytes.length) throw new Error("الملف المستلم فارغ.");
  if (bytes.length > 18 * 1024 * 1024) throw new Error("حجم الملف أكبر من الحد الآمن 18 MB.");
  return bytes;
}

export async function sendTelegramDocument(env, chatId, bytes, filename, caption = "") {
  const form = new FormData();
  form.append("chat_id", String(chatId));
  form.append("document", new Blob([bytes]), filename);
  if (caption) form.append("caption", caption.slice(0, 900));
  const response = await fetch("https://api.telegram.org/bot" + env.TELEGRAM_BOT_TOKEN + "/sendDocument", {
    method: "POST", body: form
  });
  const result = await parseResponse(response);
  return result.result;
}

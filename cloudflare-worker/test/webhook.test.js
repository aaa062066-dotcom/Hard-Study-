function homeCallHasStudentPortalButton(calls) {
  return calls.some(call => call.method === "sendMessage" &&
    call.payload.reply_markup?.inline_keyboard?.flat().some(button =>
      /open student portal/i.test(String(button.text || ""))
    ));
}

import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import worker from "../src/index.js";

class D1Statement {
  constructor(database, sql) {
    this.database = database;
    this.sql = sql;
    this.params = [];
  }
  bind(...params) {
    this.params = params;
    return this;
  }
  async run() {
    const result = this.database.prepare(this.sql).run(...this.params);
    return {
      meta: {
        changes: Number(result.changes || 0),
        last_row_id: Number(result.lastInsertRowid || 0)
      }
    };
  }
  async first() {
    return this.database.prepare(this.sql).get(...this.params) ?? null;
  }
  async all() {
    return { results: this.database.prepare(this.sql).all(...this.params) };
  }
}

class D1Memory {
  constructor() {
    this.database = new DatabaseSync(":memory:");
    this.database.exec("PRAGMA foreign_keys = ON");
  }
  prepare(sql) {
    return new D1Statement(this.database, sql);
  }
  async batch(statements) {
    this.database.exec("BEGIN");
    try {
      const results = [];
      for (const statement of statements) results.push(await statement.run());
      this.database.exec("COMMIT");
      return results;
    } catch (error) {
      this.database.exec("ROLLBACK");
      throw error;
    }
  }
}

test("Telegram webhook supports start, task CRUD, filters, and silent reminders", async () => {
  const originalFetch = globalThis.fetch;
  const telegramCalls = [];
  let nextMessageId = 100;
  globalThis.fetch = async (url, init = {}) => {
    const method = String(url).split("/").pop();
    const payload = init.body ? JSON.parse(init.body) : {};
    telegramCalls.push({ method, payload });
    const result = ["sendMessage", "sendRichMessage", "editMessageText"].includes(method)
      ? { message_id: payload.message_id || nextMessageId++, chat: { id: payload.chat_id } }
      : true;
    return new Response(JSON.stringify({ ok: true, result }), {
      status: 200,
      headers: { "content-type": "application/json" }
    });
  };

  const DB = new D1Memory();
  const env = {
    DB,
    TELEGRAM_BOT_TOKEN: "unit-test-token",
    TELEGRAM_WEBHOOK_SECRET: "unit-test-webhook-secret"
  };
  const sendUpdate = async (update) => {
    const backgroundTasks = [];
    const response = await worker.fetch(new Request("https://worker.test/telegram/webhook", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "X-Telegram-Bot-Api-Secret-Token": env.TELEGRAM_WEBHOOK_SECRET
      },
      body: JSON.stringify(update)
    }), env, { waitUntil(task) { backgroundTasks.push(task); } });
    assert.equal(response.status, 200);
    const result = await response.json();
    await Promise.all(backgroundTasks);
    return result;
  };
  const message = (update_id, text) => ({
    update_id,
    message: {
      message_id: update_id,
      chat: { id: 12345 },
      from: { id: 12345, first_name: "Test" },
      text
    }
  });
  const callback = (update_id, data) => ({
    update_id,
    callback_query: {
      id: `callback-${update_id}`,
      from: { id: 12345, first_name: "Test" },
      message: {
        message_id: Number(DB.database.prepare("SELECT message_id FROM hs_user_panels WHERE telegram_user_id=?").get("12345").message_id),
        chat: { id: 12345 }
      },
      data
    }
  });

  try {
    assert.deepEqual(await sendUpdate(message(1, "/start")), { ok: true });
    const configuredCommands = telegramCalls.filter(call => call.method === "setMyCommands");
    assert.ok(configuredCommands.some(call =>
      call.payload.commands?.length === 1 &&
      call.payload.commands[0].command === "start" &&
      call.payload.commands[0].description === "إبدأ"
    ), "the default bot command menu must contain only /start with the Arabic label إبدأ");
    assert.ok(configuredCommands.some(call =>
      call.payload.scope?.type === "all_private_chats" &&
      !call.payload.language_code &&
      call.payload.commands?.length === 1 &&
      call.payload.commands[0].command === "start"
    ), "all private chats must expose only /start regardless of Telegram language");
    assert.ok(configuredCommands.some(call =>
      call.payload.scope?.type === "all_private_chats" &&
      call.payload.language_code === "ar" &&
      call.payload.commands?.length === 1 &&
      call.payload.commands[0].command === "start" &&
      call.payload.commands[0].description === "إبدأ"
    ), "Arabic /start command must be configured for all private chats");
    assert.ok(!homeCallHasStudentPortalButton(telegramCalls), "home keyboard must not expose an Open Student Portal button");
    assert.ok(telegramCalls.some(call =>
      call.method === "setChatMenuButton" && call.payload.menu_button?.type === "commands"
    ), "Telegram chat menu button must open the command list");
    assert.equal(DB.database.prepare("SELECT COUNT(*) AS n FROM hs_users").get().n, 1);
    assert.equal(DB.database.prepare("SELECT COUNT(*) AS n FROM hs_user_panels").get().n, 1);
    const homeCall = telegramCalls.find(call => call.method === "sendMessage" && String(call.payload.text || "").includes("هلا بيك"));
    assert.ok(homeCall?.payload.reply_markup?.inline_keyboard?.flat().some(button =>
      button.text === "منصة معالجة الملفات" && button.web_app?.url?.endsWith("/pdf-editor/") && !button.callback_data
    ), "home keyboard must expose the file processing platform entry");

    const previousPanelId = Number(DB.database.prepare("SELECT message_id FROM hs_user_panels WHERE telegram_user_id=?").get("12345").message_id);
    const beforeSecondStart = telegramCalls.length;
    assert.deepEqual(await sendUpdate(message(99, "/start")), { ok: true });
    const secondStartCalls = telegramCalls.slice(beforeSecondStart);
    const homeSendIndex = secondStartCalls.findIndex(call => call.method === "sendMessage" && String(call.payload.text || "").includes("هلا بيك"));
    const previousPanelDeleteIndex = secondStartCalls.findIndex(call => call.method === "deleteMessage" && Number(call.payload.message_id) === previousPanelId);
    assert.ok(homeSendIndex >= 0 && previousPanelDeleteIndex > homeSendIndex,
      "the refreshed home panel must be sent before the previous panel is deleted");

    assert.deepEqual(await sendUpdate(callback(2, "pdf:menu")), { ok: true });
    const pdfMenuCall = telegramCalls.filter(call => call.method === "editMessageText").at(-1);
    assert.ok(String(pdfMenuCall?.payload.text || "").includes("أدوات PDF"), "PDF callback must open its menu");
    assert.ok(pdfMenuCall?.payload.reply_markup?.inline_keyboard?.flat().some(button => button.callback_data === "pdf:op:compress"),
      "PDF menu must expose the compression action");
    assert.ok(pdfMenuCall?.payload.reply_markup?.inline_keyboard?.flat().some(button => button.callback_data === "pdf:op:merge"),
      "PDF menu must expose the merge action");
    assert.ok(pdfMenuCall?.payload.reply_markup?.inline_keyboard?.flat().some(button => button.callback_data === "pdf:op:split"),
      "PDF menu must expose the split action");

    assert.deepEqual(await sendUpdate(callback(3, "pdf:op:split")), { ok: true });
    assert.equal(await (async () => DB.database.prepare("SELECT state FROM hs_user_states WHERE telegram_user_id=?").get("12345")?.state)(), "pdf:split_range");
    assert.deepEqual(await sendUpdate(message(4, "1-3")), { ok: true });
    assert.equal(DB.database.prepare("SELECT state FROM hs_user_states WHERE telegram_user_id=?").get("12345")?.state, "pdf:split:1:3");
    assert.deepEqual(await sendUpdate(callback(5, "pdf:cancel")), { ok: true });

    assert.deepEqual(await sendUpdate(callback(6, "pdf:op:merge")), { ok: true });
    assert.equal(DB.database.prepare("SELECT files_json FROM hs_pdf_merge_sessions WHERE telegram_user_id=?").get("12345")?.files_json, "[]");
    assert.deepEqual(await sendUpdate(callback(7, "pdf:cancel")), { ok: true });

    const add = message(8, "/add مراجعة نظرية السيطرة / 2027-01-07 09:00 / 4");
    assert.deepEqual(await sendUpdate(add), { ok: true });
    const firstTask = DB.database.prepare("SELECT title,due_text,priority,is_done FROM hs_tasks WHERE id=1").get();
    assert.deepEqual(
      { title: firstTask.title, due: firstTask.due_text, priority: firstTask.priority, done: firstTask.is_done },
      { title: "مراجعة نظرية السيطرة", due: "2027-01-07 09:00", priority: 4, done: 0 }
    );

    const callsBeforeTasks = telegramCalls.length;
    assert.deepEqual(await sendUpdate(message(9, "/tasks")), { ok: true });
    const taskCalls = telegramCalls.slice(callsBeforeTasks);
    const richTaskMessage = taskCalls.find(call => call.method === "sendRichMessage");
    assert.ok(richTaskMessage, "task screen must be sent through Telegram Rich Messages");
    assert.equal(richTaskMessage.payload.rich_message.is_rtl, true);
    const table = richTaskMessage.payload.rich_message.blocks.find(block => block.type === "table");
    assert.ok(table, "task screen must contain a native table block");
    assert.deepEqual(table.cells[0].map(cell => cell.text), ["المهمة", "التاريخ", "الأهمية", "الإجراءات"]);
    assert.ok(table.cells[1][3].text.some(item => item.type === "button" && item.button.callback_data === "task:toggle:1"));
    assert.ok(taskCalls.some(call => call.method === "deleteMessage"), "previous panel should be removed before a new user-facing panel");
    assert.ok(!taskCalls.some(call => call.method === "deleteMyCommands"), "configured bot commands must not be cleared");
    assert.ok(!taskCalls.some(call => call.method === "setChatMenuButton"), "command menu should only be configured once, not reset during later messages");

    assert.deepEqual(await sendUpdate(callback(10, "task:toggle:1")), { ok: true });
    assert.equal(DB.database.prepare("SELECT is_done FROM hs_tasks WHERE id=1").get().is_done, 1);
    assert.ok(telegramCalls.some(call => call.method === "editMessageText" && call.payload.rich_message),
      "task actions should preserve the Rich Message table when updating it");

    assert.deepEqual(await sendUpdate(message(11, "/add تسليم التقرير / 2027-01-08 10:00 / 5")), { ok: true });
    assert.deepEqual(await sendUpdate(callback(12, "task:reminders:2")), { ok: true });
    assert.deepEqual(await sendUpdate(callback(13, "task:reminder-add:2")), { ok: true });
    assert.deepEqual(await sendUpdate(message(14, "15 دقيقة صامت")), { ok: true });

    const reminder = DB.database.prepare(
      "SELECT offset_minutes,disable_notification FROM hs_task_reminder_settings WHERE task_id=2"
    ).get();
    assert.deepEqual(
      { offset: reminder.offset_minutes, silent: reminder.disable_notification },
      { offset: 15, silent: 1 }
    );

    const duplicate = await sendUpdate(add);
    assert.deepEqual(duplicate, { ok: true, duplicate: true });
    assert.equal(DB.database.prepare("SELECT COUNT(*) AS n FROM hs_tasks").get().n, 2);
    assert.ok(telegramCalls.some(call => call.method === "answerCallbackQuery"));
  } finally {
    globalThis.fetch = originalFetch;
    DB.database.close();
  }
});

test("PDF to Word sends the original PDF directly to the free router", async () => {
  const originalFetch = globalThis.fetch;
  const telegramCalls = [];
  const routerCalls = [];
  const pdfBytes = new Uint8Array([0x25,0x50,0x44,0x46,0x2d,0x31,0x2e,0x37]);
  const docxBytes = new Uint8Array(700);
  docxBytes[0] = 0x50; docxBytes[1] = 0x4b;
  let nextMessageId = 500;
  globalThis.fetch = async (input, init = {}) => {
    const url = new URL(String(input));
    if (url.hostname === "hard-study-pdf-router-production.up.railway.app") {
      if (url.pathname === "/health") return new Response(JSON.stringify({ status: "online" }), { status: 200 });
      if (url.pathname === "/v1/pdf-to-word") {
        routerCalls.push({ path: url.pathname, form: init.body });
        return new Response(docxBytes, {
          status: 200,
          headers: {
            "content-type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "content-disposition": 'attachment; filename="converted.docx"'
          }
        });
      }
      routerCalls.push({ path: url.pathname });
      return new Response("unexpected router endpoint", { status: 404 });
    }
    if (url.hostname === "api.telegram.org" && url.pathname.startsWith("/file/")) {
      return new Response(pdfBytes, { status: 200 });
    }
    const method = url.pathname.split("/").pop();
    let payload = {};
    if (typeof init.body === "string") {
      try { payload = JSON.parse(init.body); } catch {}
    } else if (init.body instanceof FormData && method === "sendDocument") {
      const document = init.body.get("document");
      payload = { chat_id: init.body.get("chat_id"), filename: document?.name || "" };
    }
    telegramCalls.push({ method, payload });
    let result = true;
    if (method === "getFile") result = { file_path: "documents/source.pdf" };
    else if (["sendMessage", "sendRichMessage", "editMessageText"].includes(method)) {
      result = { message_id: payload.message_id || nextMessageId++, chat: { id: payload.chat_id } };
    }
    return new Response(JSON.stringify({ ok: true, result }), {
      status: 200, headers: { "content-type": "application/json" }
    });
  };

  const DB = new D1Memory();
  const env = {
    DB,
    TELEGRAM_BOT_TOKEN: "unit-test-token",
    TELEGRAM_WEBHOOK_SECRET: "unit-test-webhook-secret",
    PDF_ROUTER_URL: "https://hard-study-pdf-router-production.up.railway.app",
    PDF_ROUTER_TOKEN: "unit-test-router-secret"
  };
  const sendUpdate = async (update) => {
    const response = await worker.fetch(new Request("https://worker.test/telegram/webhook", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "X-Telegram-Bot-Api-Secret-Token": env.TELEGRAM_WEBHOOK_SECRET
      },
      body: JSON.stringify(update)
    }), env);
    assert.equal(response.status, 200);
    return response.json();
  };
  const callback = (update_id, data) => ({
    update_id,
    callback_query: {
      id: `callback-${update_id}`,
      from: { id: 98765, first_name: "PDF Test" },
      message: {
        message_id: Number(DB.database.prepare("SELECT message_id FROM hs_user_panels WHERE telegram_user_id=?").get("98765").message_id),
        chat: { id: 98765 }
      },
      data
    }
  });

  try {
    await sendUpdate({
      update_id: 100,
      message: { message_id: 100, chat: { id: 98765 }, from: { id: 98765, first_name: "PDF Test" }, text: "/start" }
    });
    assert.deepEqual(await sendUpdate(callback(101, "pdf:op:pdf_to_word")), { ok: true });
    const state = DB.database.prepare("SELECT state FROM hs_user_states WHERE telegram_user_id=?").get("98765")?.state;
    assert.equal(state, "pdf:pdf_to_word", "PDF-to-Word must enter the direct-upload state, not the text-layout wizard");
    assert.deepEqual(await sendUpdate({
      update_id: 102,
      message: {
        message_id: 102,
        chat: { id: 98765 },
        from: { id: 98765, first_name: "PDF Test" },
        document: { file_id: "source-pdf-id", file_name: "source.pdf", file_size: pdfBytes.byteLength, mime_type: "application/pdf" }
      }
    }), { ok: true });
    assert.deepEqual(routerCalls.map(call => call.path), ["/v1/pdf-to-word"]);
    const submitted = routerCalls[0].form.get("file");
    assert.equal(submitted.name, "source.pdf");
    assert.deepEqual(new Uint8Array(await submitted.arrayBuffer()), pdfBytes);
    const sent = telegramCalls.find(call => call.method === "sendDocument");
    assert.equal(sent?.payload.filename, "converted.docx");
    assert.equal(DB.database.prepare("SELECT state FROM hs_user_states WHERE telegram_user_id=?").get("98765")?.state || "", "");
  } finally {
    globalThis.fetch = originalFetch;
    DB.database.close();
  }
});

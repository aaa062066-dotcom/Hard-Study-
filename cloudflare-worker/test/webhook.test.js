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
    assert.equal(DB.database.prepare("SELECT COUNT(*) AS n FROM hs_users").get().n, 1);
    assert.equal(DB.database.prepare("SELECT COUNT(*) AS n FROM hs_user_panels").get().n, 1);

    const add = message(2, "/add مراجعة نظرية السيطرة / 2027-01-07 09:00 / 4");
    assert.deepEqual(await sendUpdate(add), { ok: true });
    const firstTask = DB.database.prepare("SELECT title,due_text,priority,is_done FROM hs_tasks WHERE id=1").get();
    assert.deepEqual(
      { title: firstTask.title, due: firstTask.due_text, priority: firstTask.priority, done: firstTask.is_done },
      { title: "مراجعة نظرية السيطرة", due: "2027-01-07 09:00", priority: 4, done: 0 }
    );

    const callsBeforeTasks = telegramCalls.length;
    assert.deepEqual(await sendUpdate(message(3, "/tasks")), { ok: true });
    const taskCalls = telegramCalls.slice(callsBeforeTasks);
    const richTaskMessage = taskCalls.find(call => call.method === "sendRichMessage");
    assert.ok(richTaskMessage, "task screen must be sent through Telegram Rich Messages");
    assert.equal(richTaskMessage.payload.rich_message.is_rtl, true);
    const table = richTaskMessage.payload.rich_message.blocks.find(block => block.type === "table");
    assert.ok(table, "task screen must contain a native table block");
    assert.deepEqual(table.cells[0].map(cell => cell.text), ["المهمة", "التاريخ", "الأهمية", "الإجراءات"]);
    assert.ok(table.cells[1][3].text.some(item => item.type === "button" && item.button.callback_data === "task:toggle:1"));
    assert.ok(taskCalls.some(call => call.method === "deleteMessage"), "previous panel should be removed before a new user-facing panel");
    assert.ok(!telegramCalls.some(call => call.method === "deleteMyCommands"), "bot commands must never be deleted");
    const commandSetup = telegramCalls.filter(call => call.method === "setMyCommands");
    const menuSetup = telegramCalls.filter(call => call.method === "setChatMenuButton");
    assert.equal(commandSetup.length, 4, "the /start command list should be configured for default and private-chat Arabic scopes");
    for (const call of commandSetup) {
      assert.deepEqual(call.payload.commands, [{ command: "start", description: "قائمة المهام" }], "only /start must remain in every Telegram command scope");
    }
    assert.equal(menuSetup.length, 1, "Telegram menu button should be fixed to commands");
    assert.deepEqual(menuSetup[0].payload, { menu_button: { type: "commands" } });
    const homePanel = telegramCalls.find(call => call.method === "sendMessage" && call.payload.reply_markup?.inline_keyboard);
    assert.ok(homePanel.payload.reply_markup.inline_keyboard.flat().some(button =>
      button.text === "منصة UASE التعليمية" && button.web_app?.url === "https://aaa062066-dotcom-production.up.railway.app/"
    ), "the UASE educational platform must open as a Web App from the original bot welcome message");
    assert.ok(!homePanel.payload.reply_markup.inline_keyboard.flat().some(button =>
      button.text === "منصة معالجة الملفات" || button.web_app?.url?.includes("/liftpdf/")
    ), "LiftPDF must remain off the original bot menu");

    const previousPanelId = Number(DB.database.prepare("SELECT message_id FROM hs_user_panels WHERE telegram_user_id=?").get("12345").message_id);
    const beforeSecondStart = telegramCalls.length;
    assert.deepEqual(await sendUpdate(message(99, "/start")), { ok: true });
    const secondStartCalls = telegramCalls.slice(beforeSecondStart);
    const homeSendIndex = secondStartCalls.findIndex(call => call.method === "sendMessage" && call.payload.reply_markup?.inline_keyboard);
    const oldPanelDeleteIndex = secondStartCalls.findIndex(call => call.method === "deleteMessage" && Number(call.payload.message_id) === previousPanelId);
    assert.ok(homeSendIndex >= 0 && oldPanelDeleteIndex > homeSendIndex,
      "a refreshed /start panel must be sent before the previous panel is deleted");

    assert.deepEqual(await sendUpdate(callback(4, "task:toggle:1")), { ok: true });
    assert.equal(DB.database.prepare("SELECT is_done FROM hs_tasks WHERE id=1").get().is_done, 1);
    assert.ok(telegramCalls.some(call => call.method === "editMessageText" && call.payload.rich_message),
      "task actions should preserve the Rich Message table when updating it");

    assert.deepEqual(await sendUpdate(message(5, "/add تسليم التقرير / 2027-01-08 10:00 / 5")), { ok: true });
    assert.deepEqual(await sendUpdate(callback(6, "task:reminders:2")), { ok: true });
    assert.deepEqual(await sendUpdate(callback(7, "task:reminder-add:2")), { ok: true });
    assert.deepEqual(await sendUpdate(message(8, "15 دقيقة صامت")), { ok: true });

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

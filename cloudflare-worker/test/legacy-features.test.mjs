import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const source = readFileSync(resolve(here, "../src/index.js"), "utf8");
const executableSource = source.replace("export default {", "const worker = {").replace(/\\nexport \\{[\\s\\S]*?\\};\\s*$/, "");
const factory = new Function(executableSource +
  "\\nreturn { worker, parseLegacyTaskInput, parseReminderOffset, reminderWallTime, taskFilterSql, validTaskDue };");
const { parseLegacyTaskInput, parseReminderOffset, reminderWallTime, taskFilterSql, validTaskDue } = factory();

test("legacy task parser supports Arabic digits, dates, and priorities", () => {
  assert.deepEqual(parseLegacyTaskInput("مراجعة السيطرة / 2027-1-7 / 5"), {
    title: "مراجعة السيطرة", due: "2027-01-07", priority: 5,
  });
});

test("legacy task parser supports Arabic and Iraqi month names", () => {
  assert.equal(parseLegacyTaskInput("تسليم التقرير 7 يناير 2027").due, "2027-01-07");
  assert.equal(parseLegacyTaskInput("امتحان 15 كانون الثاني 2027").due, "2027-01-15");
});

test("legacy task parser supports English month names", () => {
  assert.equal(parseLegacyTaskInput("project due 7 January 2027").due, "2027-01-07");
});

test("legacy task parser supports verbal dates", () => {
  assert.equal(parseLegacyTaskInput("مراجعة يوم 7 الشهر 1 سنة 2027").due, "2027-01-07");
});

test("legacy task parser keeps time and explicit priority", () => {
  assert.deepEqual(parseLegacyTaskInput("محاضرة 2027-01-07 الساعة 09:30 / 4"), {
    title: "محاضرة", due: "2027-01-07 09:30", priority: 4,
  });
  assert.equal(parseLegacyTaskInput("قراءة المحاضرة أهمية 3").priority, 3);
});

test("legacy task parser rejects impossible calendar dates", () => {
  assert.throws(() => parseLegacyTaskInput("اختبار 2027-02-31"), /التاريخ غير صحيح/);
});

test("reminder duration parser supports Arabic and English units through years", () => {
  assert.equal(parseReminderOffset("١٥ دقيقة"), 15);
  assert.equal(parseReminderOffset("2 hours"), 120);
  assert.equal(parseReminderOffset("3 أسابيع"), 30240);
  assert.equal(parseReminderOffset("سنة"), 525600);
  assert.equal(parseReminderOffset("2 سنة"), 1051200);
});

test("reminder wall clock uses Baghdad 09:00 default and handles day rollover", () => {
  assert.equal(reminderWallTime("2027-01-07", 60), "2027-01-07 08:00:00");
  assert.equal(reminderWallTime("2027-01-07 00:30", 60), "2027-01-06 23:30:00");
  assert.equal(reminderWallTime("2027-02-31", 10), null);
  assert.equal(reminderWallTime("2027-01-07 27:30", 10), null);
});

test("task filter SQL rejects unknown categories and parameterizes priorities", () => {
  assert.equal(taskFilterSql("open"), " AND is_done=0");
  assert.equal(taskFilterSql("priority:3"), " AND priority=?");
  assert.equal(taskFilterSql("unknown"), null);
});

test("task date validator rejects invalid dates and accepts local date-times", () => {
  assert.equal(validTaskDue("2027-01-07"), true);
  assert.equal(validTaskDue("2027-01-07 09:30"), true);
  assert.equal(validTaskDue("2027-02-31"), false);
});

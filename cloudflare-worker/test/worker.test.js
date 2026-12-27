import test from "node:test";
import assert from "node:assert/strict";
import {
  normalizeDigits,
  parseLegacyTaskInput,
  validTaskDue,
  taskFilterSql,
  parseReminderOffset,
  zonedWallNow,
  reminderWallTime,
  pdfOperationDetails,
  runILoveApiFiles,
  buildTaskRichMessage,
  createDocxFromText,
  extractDocxText,
  validateLegacyAdminSetting,
  parseWatermarkInput,
  uaseStagingBase,
} from "../src/index.js";

test("normalizes Arabic and Persian digits", () => {
  assert.equal(normalizeDigits("١٢٣ ۴۵۶"), "123 456");
});

test("parses Arabic task title, date and priority", () => {
  assert.deepEqual(
    parseLegacyTaskInput("مراجعة السيطرة / 2027-1-7 / 5"),
    { title: "مراجعة السيطرة", due: "2027-01-07", priority: 5 },
  );
});

test("parses a task without a date", () => {
  assert.deepEqual(parseLegacyTaskInput("قراءة المحاضرة"), {
    title: "قراءة المحاضرة",
    due: "",
    priority: 0,
  });
});

test("rejects impossible calendar dates", () => {
  assert.throws(() => parseLegacyTaskInput("مراجعة / 2027-02-31"));
  assert.equal(validTaskDue("2027-02-31"), false);
  assert.equal(validTaskDue("2027-02-28"), true);
});

test("validates supported task filters", () => {
  assert.equal(taskFilterSql("overdue"), " AND is_done=0 AND due_text<>'' AND substr(due_text,1,10) < ?");
  assert.equal(taskFilterSql("priority:5"), " AND priority=?");
  assert.equal(taskFilterSql("not-a-filter"), null);
});

test("parses reminder offsets from minutes through years", () => {
  assert.equal(parseReminderOffset("١٥ دقيقة"), 15);
  assert.equal(parseReminderOffset("2 ساعة"), 120);
  assert.equal(parseReminderOffset("3 أسابيع"), 30240);
  assert.equal(parseReminderOffset("سنة"), 525600);
  assert.equal(parseReminderOffset("2 سنة"), 1051200);
  assert.equal(parseReminderOffset("0 دقيقة"), null);
  assert.equal(parseReminderOffset("وقت لاحق"), null);
});

test("uses the configured default reminder hour", () => {
  assert.equal(reminderWallTime("2027-01-07", 60, 10), "2027-01-07 09:00:00");
  assert.equal(reminderWallTime("2027-01-07 13:30", 30, 10), "2027-01-07 13:00:00");
});

test("handles reminder offsets across midnight and rejects invalid dates", () => {
  assert.equal(reminderWallTime("2027-01-07 00:30", 60), "2027-01-06 23:30:00");
  assert.equal(reminderWallTime("2027-02-31", 10), null);
  assert.equal(reminderWallTime("2027-01-07 27:30", 10), null);
});

test("formats wall time in the requested timezone", () => {
  assert.equal(zonedWallNow("Asia/Baghdad", new Date("2027-01-07T06:00:00Z")), "2027-01-07 09:00:00");
  assert.equal(zonedWallNow("UTC", new Date("2027-01-07T06:00:00Z")), "2027-01-07 06:00:00");
});

test("maps supported PDF actions to documented iLoveAPI tools", () => {
  assert.equal(pdfOperationDetails("compress").tool, "compress");
  assert.equal(pdfOperationDetails("ocr").tool, "pdfocr");
  assert.equal(pdfOperationDetails("images").tool, "pdfjpg");
  assert.equal(pdfOperationDetails("text").tool, "extract");
  assert.equal(pdfOperationDetails("split").tool, "split");
  assert.equal(pdfOperationDetails("repair").tool, "repair");
  assert.equal(pdfOperationDetails("pdfa").tool, "pdfa");
  assert.equal(pdfOperationDetails("pagenum").tool, "pagenumber");
  assert.equal(pdfOperationDetails("markdown").tool, "pdfmarkdown");
  assert.equal(pdfOperationDetails("merge").tool, "merge");
  assert.equal(pdfOperationDetails("merge").batch, true);
  assert.equal(pdfOperationDetails("imagespdf").tool, "imagepdf");
  assert.equal(pdfOperationDetails("imagespdf").options.merge_after, true);
  assert.equal(pdfOperationDetails("rotate").tool, "rotate");
  assert.equal(pdfOperationDetails("watermark").tool, "watermark");
  assert.equal(pdfOperationDetails("header").tool, "watermark");
  assert.equal(pdfOperationDetails("header").options.vertical_position, "top");
  assert.equal(pdfOperationDetails("footer").options.vertical_position, "bottom");
  assert.equal(pdfOperationDetails("watermark").options.layer, "below");
  assert.equal(pdfOperationDetails("remove").tool, "split");
  assert.equal(pdfOperationDetails("remove").options.split_mode, "remove_pages");
  assert.equal(pdfOperationDetails("split").tool, "split");
  assert.equal(pdfOperationDetails("split").options.split_mode, "ranges");
  assert.equal(pdfOperationDetails("reorder").tool, "split");
  assert.equal(pdfOperationDetails("reorder").options.split_mode, "ranges");
  assert.equal(pdfOperationDetails("reorder").options.merge_after, true);
  assert.equal(pdfOperationDetails("unknown"), null);
});

test("uses recommended compression and page-based PDF image export", () => {
  assert.equal(pdfOperationDetails("compress").options.compression_level, "recommended");
  assert.equal(pdfOperationDetails("images").options.pdfjpg_mode, "pages");
  assert.equal(pdfOperationDetails("split").options.split_mode, "ranges");
});

test("uploads every batch file and processes them in order with iLoveAPI", async () => {
  const originalFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    if (String(url).includes("/v1/start/merge")) {
      return new Response(JSON.stringify({ server: "processor.example", task: "task-1" }), { status: 200 });
    }
    if (String(url).endsWith("/v1/upload")) {
      const index = calls.filter((call) => call.url.endsWith("/v1/upload")).length;
      return new Response(JSON.stringify({ server_filename: "server-" + index }), { status: 200 });
    }
    if (String(url).endsWith("/v1/process")) {
      return new Response(JSON.stringify({ status: "TaskSuccess" }), { status: 200 });
    }
    if (String(url).includes("/v1/download/")) {
      return new Response(new Uint8Array([37, 80, 68, 70, 45]), { status: 200 });
    }
    throw new Error("Unexpected mocked URL: " + url);
  };
  try {
    const output = await runILoveApiFiles(
      { ILOVEAPI_SECRET_KEY: "test-secret" },
      "merge",
      [
        { name: "first.pdf", mime: "application/pdf", bytes: new Uint8Array([1]) },
        { name: "second.pdf", mime: "application/pdf", bytes: new Uint8Array([2]) },
      ],
    );
    assert.deepEqual(Array.from(new Uint8Array(output)), [37, 80, 68, 70, 45]);
    const processCall = calls.find((call) => call.url.endsWith("/v1/process"));
    const payload = JSON.parse(processCall.init.body);
    assert.equal(payload.tool, "merge");
    assert.deepEqual(payload.files.map((file) => file.server_filename), ["server-1", "server-2"]);
    assert.equal(calls.filter((call) => call.url.endsWith("/v1/upload")).length, 2);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("builds a native RTL Rich Message table with row action buttons", () => {
  const rich = buildTaskRichMessage(
    [
      { id: 7, title: "مراجعة السيطرة", due_text: "2027-01-07 09:00", priority: 5, is_done: 0 },
      { id: 8, title: "قراءة المحاضرة", due_text: "", priority: 0, is_done: 1 },
    ],
    { filterLabel: "الكل", total: 2, pending: 1, today: "2027-01-01" },
  );
  assert.equal(rich.is_rtl, true);
  const table = rich.blocks.find((block) => block.type === "table");
  assert.equal(table.is_bordered, true);
  assert.equal(table.is_striped, true);
  assert.equal(table.is_compact, true);
  assert.equal(table.cells.length, 3);
  assert.equal(table.cells[0][0].is_header, true);
  const actions = table.cells[1][3].text;
  assert.deepEqual(actions.map((item) => item.button.callback_data), [
    "legacy_toggle:7",
    "legacy_task_edit:7",
    "legacy_task_postpone:7",
    "legacy_reminders:7",
    "legacy_delete:7",
  ]);
});

test("renders an empty rich task table with a four-column message", () => {
  const rich = buildTaskRichMessage([], { filterLabel: "المتأخرة", total: 0, pending: 0 });
  const table = rich.blocks.find((block) => block.type === "table");
  assert.equal(table.cells.length, 2);
  assert.equal(table.cells[1][0].colspan, 4);
});

test("creates a valid ZIP-based DOCX with Arabic RTL text, heading styles and selected font", () => {
  const bytes = createDocxFromText("# عنوان التقرير\nهذا نص عربي & English.", { font: "Times New Roman", size: 14 });
  assert.deepEqual(Array.from(bytes.slice(0, 4)), [80, 75, 3, 4]);
  const packageText = new TextDecoder().decode(bytes);
  assert.ok(packageText.includes("[Content_Types].xml"));
  assert.ok(packageText.includes("word/document.xml"));
  assert.ok(packageText.includes("Heading1"));
  assert.ok(packageText.includes('w:ascii="Times New Roman"'));
  assert.ok(packageText.includes('w:val="28"'));
  assert.ok(packageText.includes("هذا نص عربي &amp; English."));
});

test("extracts Arabic text from a generated DOCX package", async () => {
  const docx = createDocxFromText("# عنوان التقرير\nهذا نص عربي & English.");
  const text = await extractDocxText(docx);
  assert.ok(text.includes("عنوان التقرير"));
  assert.ok(text.includes("هذا نص عربي & English."));
});

test("passes per-file rotation attributes to the iLoveAPI task", async () => {
  const originalFetch = globalThis.fetch;
  let processPayload;
  globalThis.fetch = async (url, init = {}) => {
    if (String(url).includes("/v1/start/rotate")) {
      return new Response(JSON.stringify({ server: "processor.example", task: "rotate-1" }), { status: 200 });
    }
    if (String(url).endsWith("/v1/upload")) {
      return new Response(JSON.stringify({ server_filename: "rotating-file" }), { status: 200 });
    }
    if (String(url).endsWith("/v1/process")) {
      processPayload = JSON.parse(init.body);
      return new Response(JSON.stringify({ status: "TaskSuccess" }), { status: 200 });
    }
    if (String(url).includes("/v1/download/")) return new Response(new Uint8Array([37, 80, 68, 70, 45]), { status: 200 });
    throw new Error("Unexpected mocked URL: " + url);
  };
  try {
    await runILoveApiFiles(
      { ILOVEAPI_SECRET_KEY: "test-secret" },
      "rotate",
      [{ name: "scan.pdf", mime: "application/pdf", bytes: new Uint8Array([1]), rotate: 90 }],
    );
    assert.equal(processPayload.files[0].rotate, 90);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("calculates reminder offsets across daylight-saving transitions", () => {
  assert.equal(reminderWallTime("2027-03-14 02:30", 30, 9, "America/New_York"), null);
  assert.equal(reminderWallTime("2027-03-14 03:30", 60, 9, "America/New_York"), "2027-03-14 01:30:00");
});

test("validates admin settings, timezones, PDF limits and iLovePDF URLs", () => {
  assert.deepEqual(validateLegacyAdminSetting("feature_pdf", "١"), { ok: true, value: "1" });
  assert.equal(validateLegacyAdminSetting("default_reminder_hour", "24").ok, false);
  assert.equal(validateLegacyAdminSetting("max_pdf_mb", "20").ok, false);
  assert.deepEqual(validateLegacyAdminSetting("max_pdf_mb", "19"), { ok: true, value: "19" });
  assert.equal(validateLegacyAdminSetting("timezone", "Not/A_Timezone").ok, false);
  assert.deepEqual(validateLegacyAdminSetting("timezone", "Asia/Baghdad"), { ok: true, value: "Asia/Baghdad" });
  assert.equal(validateLegacyAdminSetting("ilovepdf_url", "https://evililovepdf.com/path").ok, false);
  assert.equal(validateLegacyAdminSetting("ilovepdf_url", "https://www.ilovepdf.com/ar/pdf_to_word").ok, true);
});

test("UASE preview bridge requires HTTPS staging and blocks the known production host", () => {
  assert.equal(uaseStagingBase({}), null);
  assert.equal(uaseStagingBase({ UASE_UPLOAD_API_URL: "https://uase-staging.example.test/" }), "https://uase-staging.example.test");
  assert.throws(
    () => uaseStagingBase({ UASE_UPLOAD_API_URL: "http://uase-staging.example.test" }),
    /must use HTTPS/,
  );
  assert.throws(
    () => uaseStagingBase({ UASE_UPLOAD_API_URL: "https://aaa062066-dotcom-production.up.railway.app" }),
    /production UASE endpoint is blocked/,
  );
});

test("parses safe, configurable PDF watermark settings", () => {
  const defaults = parseWatermarkInput("نسخة تجريبية");
  assert.equal(defaults.text, "نسخة تجريبية");
  assert.equal(defaults.transparency, 35);
  assert.equal(defaults.layer, "below");
  const custom = parseWatermarkInput("سري | 1,3,4-9 | 50 | أسفل | يمين | Arial | 24 | #aabbcc | 30 | فوق");
  assert.equal(custom.pages, "1,3,4-9");
  assert.equal(parseWatermarkInput("سري | 1،3،5-7").pages, "1,3,5-7");
  assert.equal(custom.vertical_position, "bottom");
  assert.equal(custom.horizontal_position, "right");
  assert.equal(custom.font_size, 24);
  assert.equal(custom.font_color, "#aabbcc");
  assert.equal(custom.rotation, 30);
  assert.equal(custom.layer, "above");
  assert.equal(parseWatermarkInput("text | all | 101"), null);
  assert.equal(parseWatermarkInput("text | all | 50 | center"), null);
  assert.equal(parseWatermarkInput("text | all | 50 | middle | center | UnknownFont"), null);
});

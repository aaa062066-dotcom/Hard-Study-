import test from "node:test";
import assert from "node:assert/strict";
import {
  normalizeDigits,
  parseTaskDetails,
  parseDurationMinutes
} from "../src/index.js";

test("normalizes Arabic and Persian digits", () => {
  assert.equal(normalizeDigits("١٢٣ ۴۵۶"), "123 456");
});

test("parses ISO task date and priority", () => {
  assert.deepEqual(
    parseTaskDetails("فاينل ديناميك الطيران / 2027-1-7 / 5"),
    { title: "فاينل ديناميك الطيران", due: "2027-01-07", priority: 5 }
  );
});

test("parses slash dates and star priority", () => {
  assert.deepEqual(
    parseTaskDetails("Aircraft Systems / 2027/01/07 / ⭐⭐⭐"),
    { title: "Aircraft Systems", due: "2027-01-07", priority: 3 }
  );
});

test("parses Arabic month names and time", () => {
  assert.deepEqual(
    parseTaskDetails("امتحان 7 يناير 2027 09:30 5"),
    { title: "امتحان", due: "2027-01-07 09:30", priority: 5 }
  );
});

test("parses English month names and time", () => {
  assert.deepEqual(
    parseTaskDetails("Quiz January 8 2027 10:15 ⭐⭐"),
    { title: "Quiz", due: "2027-01-08 10:15", priority: 2 }
  );
});

test("parses multi-word Arabic month names", () => {
  assert.equal(
    parseTaskDetails("مراجعة 12 كانون الثاني 2027").due,
    "2027-01-12"
  );
});

test("keeps tasks without a date or priority", () => {
  assert.deepEqual(
    parseTaskDetails("قراءة المحاضرة"),
    { title: "قراءة المحاضرة", due: "", priority: 0 }
  );
});

const durationCases = [
  ["15 دقيقة", 15],
  ["ساعتين", 120],
  ["3 أيام", 4320],
  ["يومين", 2880],
  ["أسبوعين", 20160],
  ["شهرين", 86400],
  ["سنتين", 1051200],
  ["2 years", 1051200],
  ["٣ أيام", 4320]
];

for (const [input, expected] of durationCases) {
  test(`parses reminder duration: ${input}`, () => {
    assert.equal(parseDurationMinutes(input), expected);
  });
}

test("rejects invalid reminder durations", () => {
  assert.throws(() => parseDurationMinutes("0 دقيقة"));
  assert.throws(() => parseDurationMinutes("موعد قريب"));
});

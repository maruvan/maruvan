import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { EventParser } from "../src/api/sse.ts";
import { formatBytes, formatDate, formatDuration, formatNumber, localeOf } from "../src/format.ts";

const plain = (text: string) => text.replace(/[\u00a0\u202f]/g, " ");

test("FR-UI-15: numbers and sizes follow the language", () => {
  assert.equal(plain(formatNumber(1240, "ru")), "1 240");
  assert.equal(formatNumber(1240, "en"), "1,240");
  assert.equal(plain(formatBytes(2_100_000_000, "ru")), "2,1 ГБ");
  assert.equal(plain(formatBytes(2_100_000_000, "en")), "2.1 GB");
  assert.equal(plain(formatBytes(500, "ru")), "500 Б");
  assert.equal(plain(formatBytes(999_600, "en")), "1 MB");
  assert.equal(plain(formatBytes(45_678_000, "en")), "46 MB");
});

test("FR-UI-15: times have at most two units", () => {
  assert.equal(plain(formatDuration(12_030, "ru")), "3 ч 20 мин");
  assert.equal(plain(formatDuration(0.2, "en")), "0 sec");
  assert.equal(plain(formatDuration(3600, "en")), "1 hr");
  assert.equal(plain(formatDuration(90_061, "en")), "1 day 1 hr");
});

test("a shortened unit does not end a sentence with two full stops", () => {
  const texts = JSON.parse(
    readFileSync(new URL("../src/locales/ru.json", import.meta.url), "utf8"),
  );
  const month = formatDuration(30 * 86_400, "ru");
  assert.match(month, /\.$/);
  assert.doesNotMatch(texts.jobs.limit_text.replace("{{value}}", month), /\.\./);
});

test("NFR-I18N-03: a date is shown on the clock of the user", () => {
  process.env.TZ = "Asia/Yerevan";
  assert.match(plain(formatDate("2026-12-23T21:30:00Z", "ru")), /^24 дек\. 2026 г\.,? 01:30$/);
  assert.equal(localeOf("en", ["ru-RU", "en-GB"]), "en-GB");
  assert.equal(localeOf("en", ["ru-RU"]), "en");
});

test("events come out of a stream in any pieces", () => {
  const parser = new EventParser();
  assert.deepEqual(parser.push(": maruvan\n\nevent: rea"), []);
  assert.deepEqual(parser.push('dy\ndata: {}\n\nevent: job.log\ndata: {"seq":'), [
    { name: "ready", data: {} },
  ]);
  assert.deepEqual(parser.push("1}\n\n: ping\n\n"), [{ name: "job.log", data: { seq: 1 } }]);
});

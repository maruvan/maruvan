import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { EventParser } from "../src/api/sse.ts";
import { monthName, weekdays } from "../src/calendar.ts";
import {
  formatBytes,
  formatCompact,
  formatDate,
  formatDay,
  formatDuration,
  formatMoment,
  formatNumber,
  type Language,
  localeOf,
} from "../src/format.ts";

const LANGUAGES: Language[] = ["en", "ru", "hy", "fr", "de"];
const plain = (text: string) => text.replace(/[\u00a0\u202f]/g, " ");

test("FR-UI-15: numbers and sizes follow the language", () => {
  assert.equal(plain(formatNumber(1240, "ru")), "1 240");
  assert.equal(formatNumber(1240, "en"), "1,240");
  assert.equal(plain(formatBytes(2_100_000_000, "ru")), "2,1 ГБ");
  assert.equal(plain(formatBytes(2_100_000_000, "en")), "2.1 GB");
  assert.equal(plain(formatBytes(500, "ru")), "500 Б");
  assert.equal(plain(formatBytes(999_600, "en")), "1 MB");
  assert.equal(plain(formatBytes(45_678_000, "en")), "46 MB");
  assert.equal(plain(formatNumber(1240, "fr")), "1 240");
  assert.equal(formatNumber(1240, "de"), "1.240");
  const sizes = LANGUAGES.map((one) => plain(formatBytes(2_100_000_000, one)));
  assert.deepEqual(sizes, ["2.1 GB", "2,1 ГБ", "2,1 ԳԲ", "2,1 Go", "2,1 GB"]);
  const small = LANGUAGES.map((one) => plain(formatBytes(500, one)));
  assert.deepEqual(small, ["500 B", "500 Б", "500 Բ", "500 o", "500 B"]);
});

test("FR-UI-15: times have at most two units", () => {
  assert.equal(plain(formatDuration(12_030, "ru")), "3 ч 20 мин");
  assert.equal(plain(formatDuration(0.2, "en")), "0 sec");
  assert.equal(plain(formatDuration(3600, "en")), "1 hr");
  assert.equal(plain(formatDuration(90_061, "en")), "1 day 1 hr");
  assert.equal(plain(formatDuration(12_030, "hy")), "3 ժ 20 ր");
  assert.equal(plain(formatDuration(12_030, "fr")), "3 h 20 min");
  assert.equal(plain(formatDuration(12_030, "de")), "3 Std. 20 Min.");
});

test("a shortened unit does not end a sentence with two full stops", () => {
  assert.match(formatDuration(30 * 86_400, "ru"), /\.$/);
  for (const language of LANGUAGES) {
    const file = new URL(`../src/locales/${language}.json`, import.meta.url);
    const { jobs } = JSON.parse(readFileSync(file, "utf8"));
    for (const seconds of [45, 1200, 12_030, 30 * 86_400]) {
      const text = jobs.limit_text.replace("{{value}}", formatDuration(seconds, language));
      assert.doesNotMatch(text, /\.\s*[.։]/, text);
    }
  }
});

test("FR-UI-15: Armenian is written as the Unicode data has it, in a browser without it too", () => {
  // Node.js has the data that Chrome and Edge do not have
  assert.deepEqual(Intl.DateTimeFormat.supportedLocalesOf("hy"), ["hy"]);
  const same = (own: string, options: Intl.NumberFormatOptions, value: number) =>
    assert.equal(plain(own), plain(new Intl.NumberFormat("hy", options).format(value)));
  for (const value of [0, 7, 999, 1240, 12_400, 1_234_567]) {
    same(formatNumber(value, "hy"), {}, value);
    same(formatCompact(value, "hy-AM"), { notation: "compact" }, value);
  }
  same(formatCompact(999_600, "hy"), { notation: "compact" }, 999_600);
  same(formatCompact(2_300_000_000, "hy"), { notation: "compact" }, 2_300_000_000);
  same(formatNumber(1234.56, "hy", 2), { maximumFractionDigits: 2 }, 1234.56);
  for (const [unit, seconds] of Object.entries({ second: 5, minute: 300, hour: 18e3, day: 432e3 }))
    same(formatDuration(seconds, "hy"), { style: "unit", unit, unitDisplay: "short" }, 5);
  for (const [n, unit] of ["kilo", "mega", "giga", "tera", "peta"].entries())
    same(formatBytes(5 * 1000 ** (n + 1), "hy"), { style: "unit", unit: `${unit}byte` }, 5);
  for (let month = 1; month <= 12; month++) {
    const date = new Date(2026, month - 1, 5, 7, 8, 9);
    const intl = (options: Intl.DateTimeFormatOptions) =>
      new Intl.DateTimeFormat("hy", options).format(date);
    const [value, day] = [date.toISOString(), `2026-${String(month).padStart(2, "0")}-05`];
    assert.equal(formatDate(value, "hy"), intl({ dateStyle: "medium", timeStyle: "short" }));
    assert.equal(formatMoment(value, "hy"), intl({ dateStyle: "short", timeStyle: "medium" }));
    assert.equal(formatDay(day, "hy"), intl({ dateStyle: "medium" }));
    assert.equal(monthName("hy", month), intl({ month: "long" }));
  }
  const names = weekdays("hy", 1);
  for (const [n, name] of names.entries()) {
    const date = new Date(2026, 5, 1 + n); // 1 June 2026 is a Monday
    for (const weekday of ["short", "long"] as const)
      assert.equal(name[weekday], new Intl.DateTimeFormat("hy", { weekday }).format(date));
  }
  assert.equal(weekdays("hy", 7)[0]?.short, names[6]?.short);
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

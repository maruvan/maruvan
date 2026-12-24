import assert from "node:assert/strict";
import { test } from "node:test";
import { dayOf, firstWeekday, monthNear, weekdays, weeksOf } from "../src/calendar.ts";
import { formatDay, formatLength } from "../src/format.ts";

test("FR-VIEW-21: a month begins at the first day of the week of the user", () => {
  // 1 March 2026 is a Sunday
  assert.deepEqual(weeksOf(2026, 3, 1)[0], [0, 0, 0, 0, 0, 0, 1]);
  assert.deepEqual(weeksOf(2026, 3, 1).at(-1), [30, 31, 0, 0, 0, 0, 0]);
  assert.deepEqual(weeksOf(2026, 3, 7)[0], [1, 2, 3, 4, 5, 6, 7]);
  assert.deepEqual(weeksOf(2026, 3, 7).at(-1), [29, 30, 31, 0, 0, 0, 0]);
  // February of 28 days that begins on a Monday has no empty place
  assert.equal(weeksOf(2027, 2, 1).length, 4);
  assert.equal(weeksOf(2024, 2, 1).flat().filter(Boolean).length, 29);
});

test("FR-VIEW-21: days have the names of the server", () => {
  assert.equal(dayOf(2026, 3, 1), "2026-03-01");
  assert.deepEqual(monthNear(2026, 1, -1), [2025, 12]);
  assert.deepEqual(monthNear(2025, 12, 1), [2026, 1]);
  process.env.TZ = "America/Los_Angeles";
  assert.equal(formatDay("2026-03-01", "en-GB"), "1 Mar 2026");
});

test("FR-UI-15: the names of the days follow the language", () => {
  assert.equal(firstWeekday("ru"), 1);
  assert.equal(firstWeekday("en-US"), 7);
  assert.deepEqual(
    weekdays("en-US", 7).map((day) => day.short),
    ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"],
  );
  assert.equal(weekdays("ru", 1)[0]?.long, "понедельник");
});

test("FR-VIEW-22: how long a voice message is", () => {
  assert.deepEqual([1, 95, 3723].map(formatLength), ["0:01", "1:35", "1:02:03"]);
});

import assert from "node:assert/strict";
import { test } from "node:test";
import { asWords, begunAt, inOrder, spokenAt } from "../src/cues.ts";
import { formatLanguage } from "../src/format.ts";

const cue = (start: number, end: number) => ({ start, end, text: "" });

test("FR-VIEW-50: the chapter and the words of a moment", () => {
  const all = [cue(1, 2), cue(2, 4), cue(8, 9)];
  assert.deepEqual(
    [0, 1, 1.5, 2, 5, 100].map((time) => begunAt(all, time)),
    [-1, 0, 0, 1, 1, 2],
  );
  // nobody speaks before the first one, between two and after the last one
  assert.deepEqual(
    [0, 1, 3, 5, 8.5, 100].map((time) => spokenAt(all, time)),
    [-1, 0, 1, -1, 2, -1],
  );
  assert.equal(spokenAt([], 1), -1);
});

test("FR-VIEW-50: chapters stand in the order of the video", () => {
  const listed = [5, 0, 9].map((start) => ({ start, title: null }));
  assert.deepEqual(
    inOrder(listed).map((one) => one.start),
    [0, 5, 9],
  );
  assert.equal(listed[0]?.start, 5);
});

test("NFR-SEC-02: the words of a subtitle are no marks of the player", () => {
  assert.equal(asWords("<b>1 & 2</b>"), "&lt;b>1 &amp; 2&lt;/b>");
});

test("FR-UI-15: languages have their name in every language of the interface", () => {
  assert.equal(formatLanguage("en", "en"), "English");
  assert.equal(formatLanguage("en", "ru"), "английский");
  assert.equal(formatLanguage("en", "hy"), "անգլերեն");
  assert.equal(formatLanguage("en-GB", "hy"), "անգլերեն (en-GB)");
  assert.equal(formatLanguage("xx", "hy"), "xx");
  assert.equal(formatLanguage("not a language", "de"), "not a language");
});

import assert from "node:assert/strict";
import { test } from "node:test";
import { patchOf, sectionAt, valueAt, withEdit, withSection } from "../src/change.ts";

const FILE = {
  title: "Desk",
  tags: ["a"],
  limits: { max_bytes: "10MB" },
  strategy: { id: "file.http", options: { max_bytes: 5, urls: ["x"] } },
};

test("FR-PRJ-03: only what the user changed is sent", () => {
  let edits = withEdit(FILE, {}, "title", "Door");
  edits = withEdit(FILE, edits, "rights", "CC0");
  edits = withEdit(FILE, edits, "limits/max_bytes", undefined);
  assert.deepEqual(patchOf(FILE, edits), {
    title: "Door",
    rights: "CC0",
    limits: { max_bytes: null },
  });
  assert.equal(valueAt(FILE, edits, "title"), "Door");
  assert.equal(valueAt(FILE, edits, "limits/max_bytes"), undefined);
  assert.equal(valueAt(FILE, edits, "network/proxy"), undefined);
  // typed back as it was, and a field that was empty before
  edits = withEdit(FILE, edits, "title", "Desk");
  edits = withEdit(FILE, edits, "rights", undefined);
  edits = withEdit(FILE, edits, "limits/max_bytes", "10MB");
  assert.deepEqual(edits, {});
  assert.deepEqual(withEdit(FILE, {}, "tags", ["a"]), {});
});

test("FR-PRJ-03: the options change one by one", () => {
  const place = "strategy/options";
  let edits = withSection(FILE, {}, place, { urls: ["x", "y"], pdf: true });
  assert.deepEqual(sectionAt(FILE, edits, place), { urls: ["x", "y"], pdf: true });
  assert.deepEqual(patchOf(FILE, edits), {
    strategy: { options: { max_bytes: null, urls: ["x", "y"], pdf: true } },
  });
  edits = withSection(FILE, edits, place, { max_bytes: 5, urls: ["x"] });
  assert.deepEqual(edits, {});
  assert.deepEqual(sectionAt({}, {}, place), {});
});

test("FR-PRJ-03: the edits stay when the file changes meanwhile", () => {
  const edits = withEdit(FILE, {}, "title", "Door");
  const now = { ...FILE, description: "New" };
  assert.equal(valueAt(now, edits, "description"), "New");
  assert.deepEqual(patchOf(now, edits), { title: "Door" });
  // somebody else made the same change
  assert.deepEqual(patchOf({ ...FILE, title: "Door" }, edits), {});
});

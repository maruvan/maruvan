import assert from "node:assert/strict";
import { test } from "node:test";
import type { BatchLink } from "../src/api/schema.ts";
import {
  isWanted,
  isWorthAnotherTry,
  linksOf,
  NEW_PLAN,
  obstacle,
  sizeOf,
  wayOf,
} from "../src/links.ts";

const way = (strategy_id: string) => ({ candidate_id: "c1", strategy_id, options: {} });

/** A recognized link with two ways to save it. */
const link = (changes: Partial<BatchLink> = {}): BatchLink => ({
  detection_id: "d1",
  url: "https://example.org/",
  line: 1,
  state: "done",
  error: null,
  result: {
    input: "https://example.org/",
    normalized_url: "https://example.org/",
    detected_at: "2027-01-01T00:00:00Z",
    availability: "available",
    candidates: [
      {
        candidate_id: "c1",
        resource_type: "website",
        scope: "site",
        canonical_url: "https://example.org/",
        confidence: 0.9,
        estimate: { bytes: 100 },
        strategies: [
          { strategy_id: "a", applicable: true, recommended: true, estimate: { bytes: 7 } },
          { strategy_id: "b", applicable: true, recommended: false },
        ],
      },
    ],
  } as unknown as BatchLink["result"],
  choices: { recommended: way("a"), warc_only: way("b") },
  project: null,
  known: {},
  ...changes,
});

test("FR-UI-01: the lines of a text are its links", () => {
  assert.deepEqual(linksOf("https://a.org/#top\r\n\n  b.org  # note\n# c.org\r@name\n"), [
    "https://a.org/#top",
    "b.org",
    "@name",
  ]);
  assert.deepEqual(linksOf("https://a.org/\n"), ["https://a.org/"]);
  assert.deepEqual(linksOf(" \n"), []);
});

test("FR-UI-01: a policy holds for every link but those that the user changed", () => {
  const warc = { ...NEW_PLAN, policy: "warc_only" as const };
  assert.equal(wayOf(link(), NEW_PLAN)?.strategy_id, "a");
  assert.equal(wayOf(link(), warc)?.strategy_id, "b");
  assert.equal(wayOf(link(), { ...warc, ways: { d1: way("a") } })?.strategy_id, "a");
  assert.equal(wayOf(link({ choices: null }), NEW_PLAN), null);
});

test("FR-UI-01: what is saved already waits for the user", () => {
  const project = { project_id: "p1", title: "Example" };
  assert.equal(isWanted(link(), NEW_PLAN), true);
  assert.equal(isWanted(link(), { ...NEW_PLAN, wanted: { d1: false } }), false);
  assert.equal(isWanted(link({ known: { c1: project } }), NEW_PLAN), false);
  assert.equal(isWanted(link({ known: { c2: project } }), NEW_PLAN), true);
  const asked = { ...NEW_PLAN, wanted: { d1: true } };
  assert.equal(isWanted(link({ known: { c1: project } }), asked), true);
  assert.equal(isWanted(link({ project }), asked), false);
  assert.equal(isWanted(link({ choices: { recommended: null, warc_only: null } }), asked), false);
});

test("FR-UI-10: only what may change is tried again", () => {
  const nothing = (changes: object) =>
    link({ result: { ...link().result, candidates: [], ...changes } as BatchLink["result"] });
  assert.equal(isWorthAnotherTry(link()), false);
  assert.equal(isWorthAnotherTry(link({ state: "cancelled", result: null })), true);
  assert.equal(isWorthAnotherTry(nothing({ availability: "unreachable" })), true);
  assert.equal(isWorthAnotherTry(nothing({ availability: "not_found" })), false);
  const failed = (code: string) =>
    link({ state: "failed", result: null, error: { code } as BatchLink["error"] });
  assert.equal(isWorthAnotherTry(failed("usage")), false);
  assert.equal(isWorthAnotherTry(failed("error")), true);
});

test("FR-UI-01: the size is that of the chosen ways, and what is unknown is counted", () => {
  const unknown = link({ result: { ...link().result, candidates: [] } as BatchLink["result"] });
  assert.deepEqual(sizeOf([link(), unknown], NEW_PLAN), { bytes: 7, unknown: 1 });
  const other = { ...NEW_PLAN, policy: "warc_only" as const };
  assert.deepEqual(sizeOf([link()], other), { bytes: 100, unknown: 0 }); // of the resource
});

test("FR-UI-03: a login and a missing tool stand in the way", () => {
  assert.equal(obstacle({ requires: ["credential:telegram"] }, { available: true }), "login");
  assert.equal(obstacle({ requires: ["tool:wparc"] }, { available: false }), "tool:wparc");
  assert.equal(obstacle({ requires: ["tool:wparc"] }, { available: true }), null);
  assert.equal(obstacle({ requires: ["browser"] }, { available: false }), "other");
});

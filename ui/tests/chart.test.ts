import assert from "node:assert/strict";
import { test } from "node:test";
import { countTicks, inOrder, shareOf, timeTicks, zonesOf } from "../src/chart.ts";

test("FR-DIFF-04: an axis of counts begins at zero", () => {
  assert.deepEqual(countTicks([2, 3]), [0, 1, 2, 3]);
  assert.deepEqual(countTicks([0, 135, 60]), [0, 50, 100, 150]);
  assert.deepEqual(countTicks([1_000_000, 400_000]), [0, 500_000, 1_000_000]);
  // the same number at each capture, and nothing at all
  assert.deepEqual(countTicks([7, 7]), [0, 2, 4, 6, 8]);
  assert.deepEqual(countTicks([0, 0]), [0, 1]);
});

test("FR-DIFF-04: small changes of a large number can be seen", () => {
  assert.deepEqual(countTicks([10_000, 10_003]), [10_000, 10_001, 10_002, 10_003]);
  assert.deepEqual(countTicks([987, 1010, 1004]), [980, 990, 1000, 1010]);
});

test("FR-DIFF-04: every value is between the ends of its axis", () => {
  for (const values of [[0], [1], [3, 4], [9, 10, 11], [99_999, 100_001], [5, 50_000], [1, 0]]) {
    const ticks = countTicks(values);
    assert.ok(ticks.length >= 2 && ticks.length <= 7, `${values}: ${ticks}`);
    assert.ok(ticks.every(Number.isInteger));
    for (const value of values) {
      const share = shareOf(value, ticks);
      assert.ok(share >= 0 && share <= 1, `${value} of ${ticks}`);
    }
  }
});

test("FR-DIFF-04: times divide the axis, and captures of one moment are in its middle", () => {
  assert.deepEqual(timeTicks(0, 300), [0, 100, 200, 300]);
  assert.deepEqual(timeTicks(5, 5), [5]);
  assert.equal(shareOf(5, [5, 5]), 0.5);
});

test("FR-DIFF-04: the pointer finds the nearest capture at any place", () => {
  assert.deepEqual(zonesOf([0, 0.5, 1]), [
    [0, 0.25],
    [0.25, 0.75],
    [0.75, 1],
  ]);
  assert.deepEqual(zonesOf([0.5]), [[0, 1]]);
  // of two captures at one place the pointer finds the first, the table has both
  assert.deepEqual(zonesOf([0, 1, 1]), [
    [0, 0.5],
    [0.5, 1],
    [1, 1],
  ]);
});

test("FR-DIFF-04: a capture that went on after a later one does not turn the line back", () => {
  assert.deepEqual(inOrder([10, 40, 20, 50]), [10, 40, 40, 50]);
  for (const [from, to] of zonesOf(inOrder([10, 40, 20, 50]).map((time) => (time - 10) / 40))) {
    assert.ok(to >= from);
  }
});

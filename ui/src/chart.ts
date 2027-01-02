// The axes of a chart over time (FR-DIFF-04). Everything is a share from 0 to 1 of the plot, so the
// page stretches it to its width.

/** From zero, unless the values differ by less than this share of the largest one. */
const FROM_ZERO = 0.25;

/** The next larger of 1, 2, 5, 10, 20, 50… Counts have no parts of one. */
function niceStep(value: number): number {
  const power = 10 ** Math.floor(Math.log10(Math.max(value, 1)));
  return [1, 2, 5, 10].map((one) => one * power).find((one) => one >= value) ?? 10 * power;
}

/** The marks of an axis of counts, from the lowest to the highest. */
export function countTicks(values: readonly number[], about = 4): number[] {
  const most = Math.max(...values, 0);
  const least = Math.min(...values);
  const low = most > least && most - least < FROM_ZERO * most ? least : 0;
  const step = niceStep((most - low) / about);
  const first = Math.floor(low / step);
  const last = Math.max(Math.ceil(most / step), first + 1);
  return Array.from({ length: last - first + 1 }, (_, n) => (first + n) * step);
}

/** Where a value is between the ends of an axis. */
export function shareOf(value: number, ticks: readonly number[]): number {
  const [low, high] = [ticks[0] ?? 0, ticks.at(-1) ?? 1];
  return high > low ? (value - low) / (high - low) : 0.5;
}

/** Times that divide an axis into equal parts, with both ends. */
export function timeTicks(first: number, last: number, parts = 3): number[] {
  if (last <= first) return [first];
  return Array.from({ length: parts + 1 }, (_, n) => first + ((last - first) * n) / parts);
}

/** Times that never go back. A capture that was interrupted can be finished after the one that
 * was begun later: both stand at the later time then, and keep their order. */
export function inOrder(times: readonly number[]): number[] {
  let latest = Number.NEGATIVE_INFINITY;
  return times.map((time) => {
    latest = Math.max(latest, time);
    return latest;
  });
}

/** The part of the width that is nearer to each place than to any other: where the pointer finds
 * it, however small its mark is. The places go from left to right. */
export function zonesOf(places: readonly number[]): [number, number][] {
  const between = (n: number) => ((places[n - 1] as number) + (places[n] as number)) / 2;
  return places.map((_, n) => [
    n === 0 ? 0 : between(n),
    n === places.length - 1 ? 1 : between(n + 1),
  ]);
}

// The words of a video with their times, without React: what is said now, and the same words as
// the player of the browser takes them.
import type { VideoChapter, VideoCue } from "./api/schema.ts";

/** The last one that has begun at a time, or -1: cues and chapters come in their order. */
export function begunAt(all: readonly { start: number }[], time: number): number {
  let low = 0;
  let high = all.length;
  while (low < high) {
    const middle = (low + high) >> 1;
    if ((all[middle] as { start: number }).start <= time) low = middle + 1;
    else high = middle;
  }
  return low - 1;
}

/** What is said at a time. Nobody may speak between two cues. */
export function spokenAt(cues: readonly VideoCue[], time: number): number {
  const last = begunAt(cues, time);
  return last >= 0 && time <= (cues[last] as VideoCue).end ? last : -1;
}

/** Chapters in their order: a source may list them in another one. */
export const inOrder = (chapters: readonly VideoChapter[]): VideoChapter[] =>
  [...chapters].sort((a, b) => a.start - b.start);

/** The player reads the marks of WebVTT in a text: these are words. */
export const asWords = (text: string) => text.replaceAll("&", "&amp;").replaceAll("<", "&lt;");

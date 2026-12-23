import { useSyncExternalStore } from "react";
import type { Job, JobProgress } from "./api/schema.ts";

// The progress of running jobs, apart from the other data: it changes every second, and only
// the bars that show it are drawn again.
export interface Live {
  progress: JobProgress;
  /** Items and bytes a second over the last half a minute. */
  rate: number | null;
  speed: number | null;
}
interface Sample {
  at: number;
  done: number | null;
  bytes: number | null;
}
const WINDOW = 30_000;

const known = new Map<string, Live>();
const samples = new Map<string, Sample[]>();
const listeners = new Set<() => void>();

export function progressed(jobId: string, progress: JobProgress, now = Date.now()): void {
  const last = known.get(jobId);
  let kept = samples.get(jobId) ?? [];
  if (last && last.progress.phase !== progress.phase) kept = [];
  kept = [...kept, { at: now, done: progress.done, bytes: progress.bytes }].filter(
    (sample) => now - sample.at <= WINDOW,
  );
  samples.set(jobId, kept);
  known.set(jobId, { progress, rate: perSecond(kept, "done"), speed: perSecond(kept, "bytes") });
  for (const tell of listeners) tell();
}

export function ended(jobId: string): void {
  samples.delete(jobId);
  known.delete(jobId);
}

function perSecond(kept: Sample[], what: "done" | "bytes"): number | null {
  const [first, last] = [kept[0], kept.at(-1)];
  const [from, to] = [first?.[what], last?.[what]];
  if (!first || !last || typeof from !== "number" || typeof to !== "number") return null;
  const seconds = (last.at - first.at) / 1000;
  return seconds < 2 || to < from ? null : (to - from) / seconds;
}

export function useLive(job: Job): Live | null {
  const live = useSyncExternalStore(
    (tell) => {
      listeners.add(tell);
      return () => listeners.delete(tell);
    },
    () => known.get(job.job_id),
  );
  if (live) return live;
  return job.progress && { progress: job.progress, rate: null, speed: null };
}

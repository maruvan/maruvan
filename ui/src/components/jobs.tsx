import { useEffect, useId, useRef, useState } from "react";
import { call } from "../api/client.ts";
import { useJob, useJobAction, useSaved } from "../api/queries.ts";
import type { Job, JobLimit } from "../api/schema.ts";
import { useText } from "../i18n.ts";
import { useLive } from "../live.ts";
import { Link } from "../router.tsx";
import { Badge, Button, Dialog, Loading, Problem } from "./basic.tsx";

const COLORS: Record<string, string> = {
  running: "active",
  completed: "good",
  partial: "warn",
  paused: "warn",
  awaiting_input: "warn",
  failed: "bad",
  interrupted: "bad",
};

export function JobState({ job }: { job: { state: string; stopping?: string | null } }) {
  const { named } = useText();
  const state = job.stopping ? "stopping" : job.state;
  return <Badge kind={COLORS[job.state] ?? "plain"}>{named("state", state)}</Badge>;
}

/** The bar and the numbers of a running job: how much, how fast, how long still. */
export function Progress({ job }: { job: Job }) {
  const { t, named, number, bytes, duration } = useText();
  const live = useLive(job);
  const label = `${t("jobs.progress")}: ${jobName(job, t("jobs.check"))}`;
  if (job.state !== "running") return null;
  if (live === null) return <progress aria-label={label} />;
  const { phase, done, total, current } = live.progress;
  const known = typeof done === "number" && typeof total === "number" && total > 0;
  const facts = [
    phase && named("phase", phase),
    typeof done === "number" &&
      (known
        ? t("jobs.of", { done: number(done), total: number(total) })
        : t("jobs.done", { done: number(done) })),
    typeof live.progress.bytes === "number" && bytes(live.progress.bytes),
    live.speed ? t("jobs.speed", { size: bytes(live.speed) }) : null,
    known && live.rate ? t("jobs.left", { time: duration((total - done) / live.rate) }) : null,
  ].filter(Boolean);
  return (
    <div className="progress">
      <progress
        aria-label={label}
        {...(known ? { value: Math.min(done, total), max: total } : {})}
      />
      <p>{facts.join(" · ")}</p>
      {current && <p className="muted current">{current}</p>}
    </div>
  );
}

export function jobName(job: Job, check: string): string {
  if (job.kind === "verify") return check;
  return job.project_title ?? job.project ?? job.job_id;
}

/** Pause, continue and cancel, with the question what to do with what is saved (FR-JOB-14). */
export function JobActions({ job }: { job: Job }) {
  const { t, bytes } = useText();
  const action = useJobAction();
  const [asking, setAsking] = useState(false);
  const saved = useSaved(job.job_id, asking).data?.saved_bytes ?? null;
  const name = jobName(job, t("jobs.check"));
  const path = { job_id: job.job_id };
  const active = job.state === "queued" || job.state === "running";
  const waiting = job.state === "paused" || job.state === "awaiting_input";
  const label = (text: string) => t("jobs.for", { action: text, name });
  const cancel = (discard: boolean) => {
    setAsking(false);
    action.mutate(() => call("cancel_job", { path, body: { discard } }));
  };
  if (!active && !waiting) return null;
  const busy = action.isPending || job.stopping !== null;
  return (
    <div className="actions">
      {active && job.kind === "capture" && (
        <Button
          disabled={busy}
          aria-label={label(t("jobs.pause"))}
          onClick={() => action.mutate(() => call("pause_job", { path }))}
        >
          {t("jobs.pause")}
        </Button>
      )}
      {job.state === "paused" && (
        <Button
          kind="main"
          disabled={busy}
          aria-label={label(t("jobs.resume"))}
          onClick={() => action.mutate(() => call("resume_job", { path, body: { limit: null } }))}
        >
          {t("jobs.resume")}
        </Button>
      )}
      <Button
        disabled={busy}
        aria-label={label(t("jobs.cancel"))}
        onClick={() => (job.kind === "capture" ? setAsking(true) : cancel(false))}
      >
        {t("jobs.cancel")}
      </Button>
      {action.isError && <Problem error={action.error} />}
      {asking && (
        <Dialog title={t("jobs.cancel_title")} onClose={() => setAsking(false)}>
          <p>{t("jobs.cancel_text", { name })}</p>
          <p aria-live="polite">
            {saved === null
              ? t("loading")
              : saved > 0
                ? t("jobs.cancel_saved", { size: bytes(saved) })
                : t("jobs.cancel_empty")}
          </p>
          <div className="actions">
            <Button kind="main" onClick={() => cancel(false)}>
              {t("jobs.cancel_keep")}
            </Button>
            <Button onClick={() => cancel(true)}>{t("jobs.cancel_discard")}</Button>
            <Button onClick={() => setAsking(false)}>{t("jobs.cancel_no")}</Button>
          </div>
        </Dialog>
      )}
    </div>
  );
}

/** What a job that stopped wants from the user: go on, or a higher limit (FR-JOB-16). */
export function Waiting({ job }: { job: Job }) {
  const { t } = useText();
  const detail = useJob(job.job_id, job.state === "awaiting_input");
  if (job.state === "paused") return <p>{t("jobs.paused_text")}</p>;
  if (job.state !== "awaiting_input") return null;
  if (detail.isPending) return <Loading />;
  if (detail.isError) return <Problem error={detail.error} />;
  if (detail.data.limit === null) return <p lang="en">{job.message}</p>;
  return <RaiseLimit job={job} limit={detail.data.limit} />;
}

function RaiseLimit({ job, limit }: { job: Job; limit: JobLimit }) {
  const { t, named, number, bytes, duration } = useText();
  const action = useJobAction();
  const [value, setValue] = useState(() => twice(limit));
  const id = useId();
  const now =
    limit.value === null
      ? t("choice.no_limit")
      : limit.kind === "count"
        ? number(Number(limit.value))
        : limit.kind === "bytes"
          ? bytes(Number(limit.value))
          : duration(seconds(String(limit.value)));
  const hint = {
    count: null,
    bytes: "option.size_hint",
    duration: "option.duration_hint",
  } as const;
  const key = hint[limit.kind];
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        const wanted = limit.kind === "count" ? Number(value) : value.trim();
        action.mutate(() =>
          call("resume_job", { path: { job_id: job.job_id }, body: { limit: wanted } }),
        );
      }}
    >
      <p>{t("jobs.limit_text", { name: named("limit", limit.option), value: now })}</p>
      <div className="row">
        <label htmlFor={id}>{t("jobs.limit_new")}</label>
        <input
          id={id}
          required
          className="short"
          value={value}
          onChange={(event) => setValue(event.target.value)}
          {...(limit.kind === "count" ? { type: "number", min: 1 } : {})}
          {...(key ? { "aria-describedby": `${id}-hint` } : {})}
        />
        <Button type="submit" kind="main" disabled={action.isPending}>
          {t("jobs.limit_submit")}
        </Button>
        {key && (
          <span id={`${id}-hint`} className="muted">
            {t(key)}
          </span>
        )}
      </div>
      {action.isError && <Problem error={action.error} />}
    </form>
  );
}

const UNITS: Record<string, number> = { s: 1, m: 60, h: 3600, d: 86_400, w: 604_800 };

function seconds(value: string): number {
  return Number.parseFloat(value) * (UNITS[value.slice(-1)] ?? 1);
}

/** Twice the limit, as a first proposal that is usually enough. */
function twice({ kind, value }: JobLimit): string {
  if (kind === "count") return String(Number(value) * 2);
  if (kind === "bytes") {
    const wanted = Number(value) * 2;
    return wanted >= 1e9 ? `${Math.ceil(wanted / 1e8) / 10}GB` : `${Math.ceil(wanted / 1e6)}MB`;
  }
  const text = String(value);
  return `${Number.parseFloat(text) * 2}${text.replace(/^[\d.]+/, "")}`;
}

export function Journal({ job }: { job: Job }) {
  const { t, moment } = useText();
  const detail = useJob(job.job_id);
  const box = useRef<HTMLElement>(null);
  const atEnd = useRef(true);
  const last = detail.data?.events.at(-1)?.seq;
  // the last lines are the ones to see, unless the user reads the earlier ones
  useEffect(() => {
    if (last && box.current && atEnd.current) box.current.scrollTop = box.current.scrollHeight;
  }, [last]);
  if (detail.isPending) return <Loading />;
  if (detail.isError) return <Problem error={detail.error} />;
  const lines = detail.data.events.filter((line) => line.message);
  if (lines.length === 0) return <p className="muted">{t("jobs.journal_empty")}</p>;
  return (
    <section
      ref={box}
      className="journal"
      lang="en"
      // biome-ignore lint/a11y/noNoninteractiveTabindex: a box that scrolls needs the keyboard
      tabIndex={0}
      aria-label={t("jobs.journal")}
      onScroll={({ currentTarget: at }) => {
        atEnd.current = at.scrollTop + at.clientHeight > at.scrollHeight - 20;
      }}
    >
      <ol>
        {lines.map((line) => (
          <li key={line.seq} className={line.level ?? "info"}>
            <time dateTime={line.ts}>{moment(line.ts)}</time> {line.message}
          </li>
        ))}
      </ol>
    </section>
  );
}

export function JobCard({ job }: { job: Job }) {
  const { t, date, error } = useText();
  const action = useJobAction();
  const [open, setOpen] = useState(false);
  const name = jobName(job, t("jobs.check"));
  const ended = !["queued", "running", "paused", "awaiting_input"].includes(job.state);
  const failed = job.state === "failed" || job.state === "interrupted";
  const when = job.finished_at
    ? t("jobs.finished_at", { date: date(job.finished_at) })
    : job.started_at
      ? t("jobs.started", { date: date(job.started_at) })
      : job.not_before
        ? t("jobs.starts", { date: date(job.not_before) })
        : t("jobs.created", { date: date(job.created_at) });
  const reason = typeof job.error?.class === "string" ? error(job.error.class) : error("error");
  return (
    <li className="card" data-job={job.job_id}>
      <div className="head">
        <h3>{job.project_id ? <Link href={`/projects/${job.project_id}`}>{name}</Link> : name}</h3>
        <JobState job={job} />
        <span className="muted">
          {when}
          {job.origin === "schedule" && ` · ${t("schedule.by")}`}
        </span>
      </div>
      <Progress job={job} />
      <Waiting job={job} />
      {failed && (
        <div className="note bad">
          <strong>{reason.title}</strong>
          <p>{reason.action}</p>
          {job.message && (
            <details>
              <summary>{t("action.details")}</summary>
              <p className="wrap" lang="en">
                {job.message}
              </p>
            </details>
          )}
        </div>
      )}
      <div className="actions">
        <JobActions job={job} />
        {ended && job.capture_id && job.project_id && (
          <Link
            className="button plain"
            href={`/projects/${job.project_id}?capture=${job.capture_id}`}
            aria-label={t("jobs.for", { action: t("jobs.view"), name })}
          >
            {t("jobs.view")}
          </Link>
        )}
        {failed && job.project_id && (
          <Button
            disabled={action.isPending}
            aria-label={t("jobs.for", { action: t("jobs.again"), name })}
            onClick={() =>
              action.mutate(() =>
                call("run_project", {
                  path: { project_id: job.project_id as string },
                  body: { fresh: false, incremental: job.incremental },
                }),
              )
            }
          >
            {t("jobs.again")}
          </Button>
        )}
        <Button
          kind="quiet"
          aria-expanded={open}
          aria-label={t("jobs.for", { action: t("jobs.journal"), name })}
          onClick={() => setOpen(!open)}
        >
          {t("jobs.journal")}
        </Button>
      </div>
      {action.isError && <Problem error={action.error} />}
      {open && <Journal job={job} />}
    </li>
  );
}

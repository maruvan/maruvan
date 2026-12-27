import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { call } from "../api/client.ts";
import { useSchedule, useScheduleChange } from "../api/queries.ts";
import type { Schedule, ScheduleRequest, ScheduleSection } from "../api/schema.ts";
import { useText } from "../i18n.ts";
import { Badge, Button, Problem } from "./basic.tsx";

const OFTEN = ["1h", "6h", "12h", "1d", "1w", "1mo"];
const CRON = "cron";
const EVERY = /^(\d+)(mo|[mhdw])$/;

/** "every day", "every 6 hours"; an interval that no text is for stays as it is written. */
function useOften() {
  const { t } = useText();
  return (every: string): string => {
    const [, digits, unit] = EVERY.exec(every) ?? [];
    if (!digits) return every;
    const count = Number(digits);
    const kind = unit as "m" | "h" | "d" | "w" | "mo";
    return count === 1 ? t(`schedule.each_${kind}`) : t(`schedule.every_${kind}`, { count });
  };
}

/** A schedule in words: "every day · only what changed · 22:00–06:00". */
export function ScheduleText({ section }: { section: ScheduleSection }) {
  const { t } = useText();
  const often = useOften();
  const { every, cron, mode, window } = section;
  const more = [
    mode === "incremental" && t("project.only_changes"),
    window && `${window.start}–${window.end}`,
  ].filter(Boolean);
  return (
    <>
      {cron ? <code>{cron}</code> : often(every ?? "")}
      {more.map((one) => ` · ${one}`).join("")}
    </>
  );
}

/** When it runs next, or why it does not. */
export function NextRun({ item }: { item: Schedule }) {
  const { t, date } = useText();
  if (item.problem) return <Badge kind="bad">{t("schedule.broken")}</Badge>;
  if (item.paused) return <Badge kind="warn">{t("schedule.paused")}</Badge>;
  if (!item.next_run_at) return null;
  return <time dateTime={item.next_run_at}>{date(item.next_run_at)}</time>;
}

/** Pause a schedule or let it go on. */
export function ScheduleSwitch({ item }: { item: Schedule }) {
  const { t } = useText();
  const change = useScheduleChange();
  const label = t(item.paused ? "jobs.resume" : "jobs.pause");
  const path = { project_id: item.project_id };
  return (
    <>
      <Button
        kind="quiet"
        disabled={change.isPending}
        aria-label={t("jobs.for", { action: label, name: item.title })}
        onClick={() =>
          change.mutate(() => call(item.paused ? "resume_schedule" : "pause_schedule", { path }))
        }
      >
        {label}
      </Button>
      {change.isError && <Problem error={change.error} />}
    </>
  );
}

/** The schedule of one project, under its title (FR-SCH-01). */
export function ProjectSchedule({ id, changes }: { id: string; changes: boolean }) {
  const { t } = useText();
  const [open, setOpen] = useState(false);
  const change = useRef<HTMLButtonElement>(null);
  const item = useSchedule(id).data;
  const close = () => {
    setOpen(false);
    change.current?.focus();
  };
  if (!item) return null;
  return (
    <section aria-label={t("schedule.title")}>
      <div className="row">
        {item.schedule && (
          <span>
            <strong>{t("schedule.title")}</strong> <ScheduleText section={item.schedule} />{" "}
            {!item.paused && !item.problem && <span className="muted">{t("schedule.next")}</span>}{" "}
            <NextRun item={item} />
          </span>
        )}
        <Button
          ref={change}
          kind="quiet"
          aria-expanded={open}
          onClick={() => (open ? close() : setOpen(true))}
        >
          {t(item.schedule ? "schedule.change" : "schedule.add")}
        </Button>
        {item.schedule && !item.problem && <ScheduleSwitch item={item} />}
      </div>
      {open && <ScheduleForm item={item} changes={changes} onDone={close} />}
    </section>
  );
}

function ScheduleForm({
  item,
  changes,
  onDone,
}: {
  item: Schedule;
  changes: boolean;
  onDone: () => void;
}) {
  const { t } = useText();
  const often = useOften();
  const id = useId();
  const save = useScheduleChange();
  const first = useRef<HTMLSelectElement>(null);
  const now = item.schedule;
  const [how, setHow] = useState(now?.cron ? CRON : (now?.every ?? "1d"));
  const [cron, setCron] = useState(now?.cron ?? "0 3 * * *");
  const [onlyChanges, setOnlyChanges] = useState(now?.mode === "incremental");
  const [limited, setLimited] = useState(Boolean(now?.window));
  const [start, setStart] = useState(now?.window?.start ?? "22:00");
  const [end, setEnd] = useState(now?.window?.end ?? "06:00");
  useEffect(() => first.current?.focus(), []);

  const path = { project_id: item.project_id };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const body: ScheduleRequest = {
      ...(how === CRON ? { cron } : { every: how }),
      // without the choice on the screen the mode stays as the project has it
      mode: changes ? (onlyChanges ? "incremental" : "full") : modeOf(now),
      full_after: now?.full_after ?? null,
      catch_up: now?.catch_up ?? null,
      window: limited ? { start, end } : null,
    };
    save.mutate(() => call("set_schedule", { path, body }), { onSuccess: onDone });
  };
  const choices = OFTEN.includes(how) || how === CRON ? OFTEN : [how, ...OFTEN];
  return (
    <form className="card" onSubmit={submit}>
      <div className="row">
        <label htmlFor={`${id}how`}>{t("schedule.how_often")}</label>
        <select
          ref={first}
          id={`${id}how`}
          value={how}
          onChange={(event) => setHow(event.target.value)}
        >
          {choices.map((one) => (
            <option key={one} value={one}>
              {often(one)}
            </option>
          ))}
          <option value={CRON}>{t("schedule.by_cron")}</option>
        </select>
      </div>
      {how === CRON && (
        <div className="field">
          <label htmlFor={`${id}cron`}>{t("schedule.cron")}</label>
          <input
            id={`${id}cron`}
            className="short"
            required
            spellCheck={false}
            value={cron}
            onChange={(event) => setCron(event.target.value)}
          />
        </div>
      )}
      {changes && (
        <label className="check">
          <input
            type="checkbox"
            checked={onlyChanges}
            onChange={(event) => setOnlyChanges(event.target.checked)}
          />{" "}
          {t("project.again_changes")}
        </label>
      )}
      <div className="row">
        <label className="check">
          <input
            type="checkbox"
            checked={limited}
            onChange={(event) => setLimited(event.target.checked)}
          />{" "}
          {t("schedule.window")}
        </label>
        {limited && (
          <>
            <input
              type="time"
              className="short"
              required
              aria-label={t("schedule.from")}
              value={start}
              onChange={(event) => setStart(event.target.value)}
            />
            <input
              type="time"
              className="short"
              required
              aria-label={t("schedule.to")}
              value={end}
              onChange={(event) => setEnd(event.target.value)}
            />
          </>
        )}
      </div>
      <p className="muted">{t("schedule.text")}</p>
      {save.isError && <Problem error={save.error} />}
      <div className="row">
        <Button type="submit" kind="main" disabled={save.isPending}>
          {t("schedule.save")}
        </Button>
        {now && (
          <Button
            disabled={save.isPending}
            onClick={() =>
              save.mutate(() => call("remove_schedule", { path }), { onSuccess: onDone })
            }
          >
            {t("schedule.remove")}
          </Button>
        )}
        <Button kind="quiet" onClick={onDone}>
          {t("action.cancel")}
        </Button>
      </div>
    </form>
  );
}

function modeOf(section: ScheduleSection | null): "full" | "incremental" | null {
  return section?.mode === "incremental" || section?.mode === "full" ? section.mode : null;
}

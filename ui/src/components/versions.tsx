import { type UseQueryResult, useQueries } from "@tanstack/react-query";
import { createContext, type ReactNode, useContext, useId, useState } from "react";
import { markQuery, useHistory } from "../api/queries.ts";
import type { Capture, DiffVersion, Mark, ObjectName } from "../api/schema.ts";
import { localDay } from "../format.ts";
import { useText } from "../i18n.ts";
import { Link, onlyQuery } from "../router.tsx";
import { Badge, Button, Loading, Problem } from "./basic.tsx";
import { LOOKS, Places, What } from "./differences.tsx";

/** The project whose capture is on the screen. Without one, or with one capture, nothing can be
 * said to have changed. */
export const Opened = createContext<{ project: string; captures: Capture[]; capture: string }>({
  project: "",
  captures: [],
  capture: "",
});

/** A link to a version in the capture that has it, or the words alone when that one is not here. */
export function ToVersion({
  version,
  label,
  children,
}: {
  version: DiffVersion;
  label?: string | undefined;
  children: ReactNode;
}) {
  const { capture_id: capture, entity_id: item } = version;
  if (item === null) return children;
  return (
    <Link href={onlyQuery({ capture, item })} aria-label={label}>
      {children}
    </Link>
  );
}

/** What the captures say of several objects that are one for the reader, such as the messages of
 * an album. It is gone when all of them are; without some of them it has changed. */
function together(results: UseQueryResult<Mark | null>[]) {
  const known = results.flatMap(({ data }, place) => (data ? [{ ...data, place }] : []));
  const states = new Set(known.map(({ state }) => state));
  const last = (dates: (string | null)[]) =>
    dates.reduce((one, other) => ((other ?? "") > (one ?? "") ? other : one), null);
  const lost = !states.has("there");
  const mark: Mark | null =
    known.length === 0
      ? null
      : {
          state: lost ? (states.has("missing") ? "missing" : "gone") : "there",
          changed_at: last(
            known.flatMap((one) => [one.changed_at, lost ? null : one.deleted_detected_at]),
          ),
          deleted_detected_at: last(known.map((one) => one.deleted_detected_at)),
          turns: known.reduce((sum, one) => sum + one.turns, 0),
        };
  // those with something to tell, or else one that says since when it is there
  const told = known.filter((one) => one.turns > 0);
  return { mark, places: (told.length > 0 ? told : known.slice(0, 1)).map(({ place }) => place) };
}

function useMark(objects: ObjectName[]) {
  const { project, captures } = useContext(Opened);
  return useQueries({
    queries: objects.map((one) => ({
      ...markQuery(project, one),
      enabled: captures.length > 1,
    })),
    combine: together,
  });
}

function useWords() {
  const { t, day, named } = useText();
  return (mark: Mark | null): [string, string][] => {
    if (!mark) return [];
    const found: [string, string][] = [];
    const { state, changed_at: changed, deleted_detected_at: gone } = mark;
    if (state === "gone" && gone) {
      found.push([LOOKS.gone, t("versions.gone", { date: day(localDay(gone)) })]);
    } else if (state !== "there") {
      found.push([LOOKS[state], named("change", state)]);
    }
    if (changed) {
      found.push([LOOKS.changed, t("versions.changed", { date: day(localDay(changed)) })]);
    }
    return found;
  };
}

/** The marks "changed" and "gone" of an object, with the day on which a capture found it out
 * (FR-VIEW-24). */
export function useChangeMarks(objects: ObjectName[]): [string, string][] {
  const words = useWords();
  return words(useMark(objects).mark);
}

export function ChangeMarks({ objects }: { objects: ObjectName[] }) {
  const marks = useChangeMarks(objects);
  if (marks.length === 0) return null;
  return (
    <p className="told">
      {marks.map(([kind, words]) => (
        <Badge key={words} kind={kind}>
          {words}
        </Badge>
      ))}
    </p>
  );
}

/** The marks of an object and, behind a button, its versions (FR-VER-06, FR-VIEW-24). */
export function Versions({
  objects,
  always = false,
  marked = true,
}: {
  objects: ObjectName[];
  /** Also for what never changed: then it says since when it is there. */
  always?: boolean;
  /** False where the marks are shown already. */
  marked?: boolean;
}) {
  const { t } = useText();
  const words = useWords();
  const id = useId();
  const [open, setOpen] = useState(false);
  const { mark, places } = useMark(objects);
  if (!mark || (mark.turns === 0 && !always)) return null;
  return (
    <div className="versions">
      <p className="told">
        {marked &&
          words(mark).map(([kind, text]) => (
            <Badge key={text} kind={kind}>
              {text}
            </Badge>
          ))}
        <Button
          kind="quiet"
          aria-expanded={open}
          aria-controls={open ? id : undefined}
          onClick={() => setOpen(!open)}
        >
          {t("versions.history")}
        </Button>
      </p>
      {open && (
        <div id={id}>
          {objects.map((one, place) =>
            places.includes(place) ? (
              <History
                key={`${one.kind} ${one.native_id}`}
                object={one}
                part={objects.length > 1 && places.length > 1 ? place + 1 : null}
              />
            ) : null,
          )}
        </div>
      )}
    </div>
  );
}

/** When an object came, changed and went, the newest first, with every version of it. */
function History({ object, part }: { object: ObjectName; part: number | null }) {
  const { t, named, date } = useText();
  const { project, captures, capture } = useContext(Opened);
  const history = useHistory(project, object);
  if (history.isPending) return <Loading />;
  if (history.isError) return <Problem error={history.error} />;
  const { events, state, last_seen_at: seen, damaged } = history.data;
  // the captures are the newest first too: the one on the screen has the first version that is
  // not from a later capture
  const placeOf = (id: string) => captures.findIndex((one) => one.capture_id === id);
  const here = placeOf(capture);
  const shown = events.find((one) => one.version && placeOf(one.version.capture_id) >= here);
  return (
    <section className="history" aria-label={t("versions.history")}>
      {part !== null && <h4>{t("versions.part", { number: part })}</h4>}
      {seen && <p className="muted">{t("versions.seen", { date: date(seen) })}</p>}
      {state === "missing" && <p className="note">{t("changes.missing_text")}</p>}
      {damaged > 0 && <p className="note bad">{t("changes.damaged", { count: damaged })}</p>}
      <ol>
        {events.map((event, place) => {
          const { version } = event;
          const made = captures[placeOf(event.capture_id)]?.finished_at ?? event.started_at;
          const when = made ? date(made) : event.capture_id;
          return (
            <li key={event.capture_id} aria-current={event === shown ? "true" : undefined}>
              <p className="told">
                <Badge kind={LOOKS[event.event]}>{named("change", event.event)}</Badge>
                <span>{when}</span>
                {event === shown && <span className="muted">{t("versions.open")}</span>}
                {version?.available && event !== shown && (
                  <ToVersion version={version} label={`${t("versions.show")}: ${when}`}>
                    {t("versions.show")}
                  </ToVersion>
                )}
              </p>
              {version && !version.available && (
                <p className="muted">{t("versions.away", { capture: version.capture_id })}</p>
              )}
              <What
                before={events.slice(place + 1).find((one) => one.version)?.version ?? null}
                after={version}
                fields={event.fields}
                attachments={event.attachments}
              >
                <Places places={event.places} />
                {event.cut && <p className="muted">{t("changes.cut")}</p>}
              </What>
            </li>
          );
        })}
      </ol>
    </section>
  );
}

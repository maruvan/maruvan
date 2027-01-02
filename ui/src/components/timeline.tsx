import { useState } from "react";
import { useTimeline } from "../api/queries.ts";
import type { Capture, TimelineCapture } from "../api/schema.ts";
import { countTicks, inOrder, shareOf, timeTicks, zonesOf } from "../chart.ts";
import { localDay } from "../format.ts";
import { useText } from "../i18n.ts";
import { Link, withQuery } from "../router.tsx";
import { Problem } from "./basic.tsx";
import { Field } from "./filter.tsx";

const CHANGES = ["new", "changed", "gone", "returned", "missing"] as const;
/** With more captures than this their marks would run together: only the line is left. */
const MARKED = 60;
/** Captures of fewer days than this need the time of the day at the axis: in milliseconds. */
const SHORT = 3 * 86_400_000;

interface Point {
  id: string;
  /** When the capture was finished: the whole page names captures by this time. */
  at: string | null;
  count: number;
  changes: TimelineCapture["changes"];
  /** The comparison with the capture before; the first one has none. */
  href: string | null;
}

function pointsOf(captures: TimelineCapture[], known: Capture[], kind: string | null): Point[] {
  const times = new Map(known.map((one) => [one.capture_id, one.finished_at]));
  return captures.map((one, n) => {
    const numbers = kind ? one.kinds[kind] : one;
    return {
      id: one.capture_id,
      at: times.get(one.capture_id) ?? one.started_at,
      count: numbers?.counts.there ?? 0,
      changes: numbers?.changes ?? { new: 0, changed: 0, gone: 0, returned: 0, missing: 0 },
      href: n > 0 ? withQuery({ from: null, to: one.capture_id, change: null, kind }) : null,
    };
  });
}

/** How many items a project had at each of its captures (FR-DIFF-04), as
 * `maruvan captures timeline` counts them. The chart is for the eyes and the pointer, the table
 * below it has every number and the same links. */
export function Timeline({
  project,
  captures: known,
  chosen,
}: {
  project: string;
  captures: Capture[];
  /** The later one of the two that are compared. */
  chosen: string;
}) {
  const { t, named } = useText();
  const [wanted, setWanted] = useState<string | null>(null);
  const timeline = useTimeline(project);
  if (timeline.isPending) return <div className="timeline" aria-busy />;
  if (timeline.isError) return <Problem error={timeline.error} />;
  const { captures } = timeline.data;
  if (captures.length < 2) return null;
  const kinds = Object.keys(captures.at(-1)?.kinds ?? {});
  const kind = wanted !== null && kinds.includes(wanted) ? wanted : null;
  const points = pointsOf(captures, known, kind);
  return (
    <section className="timeline" aria-label={t("timeline.title")}>
      <div className="row spread">
        <h2>{t("timeline.title")}</h2>
        {kinds.length > 1 && (
          <Field label={t("timeline.kind")} className="inline">
            {(id) => (
              <select
                id={id}
                value={kind ?? ""}
                onChange={(event) => setWanted(event.target.value || null)}
              >
                <option value="">{t("changes.kind_any")}</option>
                {kinds.map((one) => (
                  <option key={one} value={one}>
                    {named("kind", one)}
                  </option>
                ))}
              </select>
            )}
          </Field>
        )}
      </div>
      <Chart points={points.filter((one) => one.at !== null)} chosen={chosen} />
      <details>
        <summary>{t("timeline.table")}</summary>
        <Table points={points} chosen={chosen} />
      </details>
    </section>
  );
}

const percent = (share: number) => `${100 * share}%`;

function Chart({ points, chosen }: { points: Point[]; chosen: string }) {
  const { t, number, date, day } = useText();
  const [over, setOver] = useState<number | null>(null);
  const times = inOrder(points.map((one) => Date.parse(one.at as string)));
  const [first, last] = [points[0], points.at(-1)];
  if (!first || !last) return null;
  const ends = [times[0] as number, times.at(-1) as number] as const;
  const ticks = countTicks(points.map((one) => one.count));
  const places = times.map((time) => shareOf(time, ends));
  const heights = points.map((one) => shareOf(one.count, ticks));
  const zones = zonesOf(places);
  const dates = timeTicks(...ends);
  const shownTime = (time: number) => {
    const at = new Date(time).toISOString();
    return ends[1] - ends[0] < SHORT ? date(at) : day(localDay(at));
  };
  const line = places.map((left, n) => `${100 * left},${100 * (1 - (heights[n] as number))}`);
  return (
    <div className="chart">
      <div className="scale" aria-hidden="true">
        {ticks.map((one) => (
          <span key={one}>{number(one)}</span>
        ))}
      </div>
      <div className="plot" onPointerLeave={() => setOver(null)}>
        <svg
          viewBox="0 0 100 100"
          preserveAspectRatio="none"
          role="img"
          aria-label={t("timeline.about", {
            first: date(first.at as string),
            last: date(last.at as string),
            from: number(first.count),
            to: number(last.count),
          })}
        >
          {ticks.map((one) => {
            const y = 100 * (1 - shareOf(one, ticks));
            return <line key={one} x1="0" x2="100" y1={y} y2={y} />;
          })}
          <polyline points={line.join(" ")} />
        </svg>
        <div className={points.length > MARKED ? "points many" : "points"} aria-hidden="true">
          {points.map((one, n) => {
            const [from, to] = zones[n] as [number, number];
            const inside = percent(to > from ? ((places[n] as number) - from) / (to - from) : 0.5);
            const marks = (
              <>
                <span className="cross" style={{ left: inside }} />
                <span
                  className="mark"
                  style={{ left: inside, bottom: percent(heights[n] as number) }}
                />
              </>
            );
            return (
              <div
                key={one.id}
                className={one.id === chosen ? "zone chosen" : "zone"}
                style={{ left: percent(from), width: percent(to - from) }}
                onPointerEnter={() => setOver(n)}
              >
                {one.href ? (
                  <Link href={one.href} tabIndex={-1}>
                    {marks}
                  </Link>
                ) : (
                  marks
                )}
              </div>
            );
          })}
        </div>
        {over !== null && points[over] && (
          <Tip point={points[over]} place={places[over] as number} />
        )}
      </div>
      <div className="times" aria-hidden="true">
        {dates.map((one, n) => (
          <span key={one} style={{ left: percent(shareOf(one, ends)) }} data-end={endOf(n, dates)}>
            {shownTime(one)}
          </span>
        ))}
      </div>
    </div>
  );
}

const endOf = (n: number, all: unknown[]) =>
  n === 0 ? "first" : n === all.length - 1 ? "last" : undefined;

/** What the capture under the pointer had and what it found. */
function Tip({ point, place }: { point: Point; place: number }) {
  const { named, number, date } = useText();
  const found = CHANGES.filter((one) => point.changes[one] > 0);
  return (
    <div
      className="tip"
      aria-hidden="true"
      // it stays inside the plot: at the left end it goes to the right, at the right end to the left
      style={{ left: percent(place), transform: `translateX(-${percent(place)})` }}
    >
      <strong>{number(point.count)}</strong>
      <span>{date(point.at as string)}</span>
      {found.map((one) => (
        <span key={one}>{`${named("change", one)}: ${number(point.changes[one])}`}</span>
      ))}
    </div>
  );
}

/** The same numbers, the newest first as in the list of the captures. */
function Table({ points, chosen }: { points: Point[]; chosen: string }) {
  const { t, named, number, date } = useText();
  const columns = CHANGES.filter((one) => points.some((point) => point.changes[one] > 0));
  return (
    <table>
      <thead>
        <tr>
          <th scope="col">{t("project.capture")}</th>
          <th scope="col" className="number">
            {t("timeline.title")}
          </th>
          {columns.map((one) => (
            <th key={one} scope="col" className="number">
              {named("change", one)}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {points.toReversed().map((point) => {
          const name = point.at ? date(point.at) : point.id;
          return (
            <tr key={point.id}>
              <th scope="row">
                {point.href ? (
                  <Link href={point.href} aria-current={point.id === chosen ? "true" : undefined}>
                    {name}
                  </Link>
                ) : (
                  name
                )}
              </th>
              <td className="number" data-label={t("timeline.title")}>
                {number(point.count)}
              </td>
              {columns.map((one) => (
                <td key={one} className="number" data-label={named("change", one)}>
                  {number(point.changes[one])}
                </td>
              ))}
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

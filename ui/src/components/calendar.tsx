import { useQuery } from "@tanstack/react-query";
import { useId, useMemo, useState } from "react";
import { call } from "../api/client.ts";
import type { FeedDay, Operations } from "../api/schema.ts";
import { dayOf, firstWeekday, monthNear, weekdays, weeksOf } from "../calendar.ts";
import { useText } from "../i18n.ts";
import { Button, Dialog, Loading, Problem } from "./basic.tsx";

export type FeedFilter = Operations["feed_days"]["query"];

/** Go to a day of a feed (FR-VIEW-21). Only days that have messages can be chosen. */
export function Calendar({
  capture,
  filter,
  near,
  onPick,
  onClose,
}: {
  capture: string;
  filter: FeedFilter;
  /** The day the user looks at now: the calendar opens at its month. */
  near: string | null;
  onPick: (day: string) => void;
  onClose: () => void;
}) {
  const { t } = useText();
  const days = useQuery({
    queryKey: ["feed", capture, "days", filter],
    queryFn: () => call("feed_days", { path: { capture_id: capture }, query: filter }),
  });
  return (
    <Dialog title={t("feed.calendar")} onClose={onClose}>
      {days.isPending && <Loading />}
      {days.isError && <Problem error={days.error} />}
      {days.data && <Months days={days.data.days} near={near} onPick={onPick} />}
      <Button onClick={onClose}>{t("feed.close")}</Button>
    </Dialog>
  );
}

function Months({
  days,
  near,
  onPick,
}: {
  days: FeedDay[];
  near: string | null;
  onPick: (day: string) => void;
}) {
  const { t, locale, day: dayText } = useText();
  const id = useId();
  const counts = useMemo(() => new Map(days.map((one) => [one.day, one.items])), [days]);
  const [from, to] = [days[0]?.day, days.at(-1)?.day];
  const [[year, month], show] = useState<[number, number]>(() => {
    const [y, m] = (near ?? to ?? "").split("-").map(Number);
    return [y || new Date().getFullYear(), m || 1];
  });
  if (!from || !to) return <p>{t("feed.none_found")}</p>;
  const [firstYear, lastYear] = [Number(from.slice(0, 4)), Number(to.slice(0, 4))];
  const first = firstWeekday(locale);
  const monthName = (m: number) =>
    new Intl.DateTimeFormat(locale, { month: "long", timeZone: "UTC" }).format(
      new Date(Date.UTC(2024, m - 1, 1)),
    );
  const step = (by: number) => {
    const next = monthNear(year, month, by);
    const [y, m] = next;
    const last = dayOf(y, m, 31);
    const outside = by < 0 ? last < from : dayOf(y, m, 1) > to;
    return (
      <Button disabled={outside} onClick={() => show(next)}>
        {t(by < 0 ? "feed.previous_month" : "feed.next_month")}
      </Button>
    );
  };
  return (
    <div className="calendar">
      <div className="row">
        <label htmlFor={`${id}-month`}>{t("feed.month")}</label>
        <select
          id={`${id}-month`}
          value={month}
          onChange={(event) => show([year, Number(event.target.value)])}
        >
          {Array.from({ length: 12 }, (_, n) => n + 1).map((m) => (
            <option key={m} value={m}>
              {monthName(m)}
            </option>
          ))}
        </select>
        <label htmlFor={`${id}-year`}>{t("feed.year")}</label>
        <select
          id={`${id}-year`}
          value={year}
          onChange={(event) => show([Number(event.target.value), month])}
        >
          {Array.from({ length: lastYear - firstYear + 1 }, (_, n) => firstYear + n).map((y) => (
            <option key={y} value={y}>
              {y}
            </option>
          ))}
        </select>
      </div>
      <table aria-label={`${monthName(month)} ${year}`}>
        <thead>
          <tr>
            {weekdays(locale, first).map((name) => (
              <th key={name.long} scope="col" abbr={name.long}>
                {name.short}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {weeksOf(year, month, first).map((week) => (
            <tr key={week.find((day) => day > 0)}>
              {week.map((number, place) => {
                const day = dayOf(year, month, number);
                const count = number ? counts.get(day) : undefined;
                return (
                  // biome-ignore lint/suspicious/noArrayIndexKey: the place is the day of the week
                  <td key={place}>
                    {count ? (
                      <button
                        type="button"
                        aria-label={t("feed.day_items", { count, date: dayText(day) })}
                        aria-current={day === near ? "date" : undefined}
                        onClick={() => onPick(day)}
                      >
                        {number}
                      </button>
                    ) : (
                      <span className="muted">{number || ""}</span>
                    )}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
      <div className="actions">
        {step(-1)}
        {step(1)}
      </div>
    </div>
  );
}

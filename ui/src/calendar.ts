// The days of a month as a calendar shows them. Days are "2026-03-01", as the server has them.
import { armenianMonth, armenianWeekday, isArmenian } from "./armenian.ts";

/** The first day of the week where the user is: 1 is Monday, 7 is Sunday. */
export function firstWeekday(locale: string): number {
  const about = new Intl.Locale(locale) as Intl.Locale & {
    getWeekInfo?: () => { firstDay: number };
    weekInfo?: { firstDay: number };
  };
  return (about.getWeekInfo?.() ?? about.weekInfo)?.firstDay ?? 1;
}

export function dayOf(year: number, month: number, day: number): string {
  const two = (value: number) => String(value).padStart(2, "0");
  return `${String(year).padStart(4, "0")}-${two(month)}-${two(day)}`;
}

/** The weeks of a month, 1 to 12. A place before its first day or after its last one is 0. */
export function weeksOf(year: number, month: number, first: number): number[][] {
  const start = new Date(Date.UTC(year, month - 1, 1)).getUTCDay(); // 0 is Sunday
  const empty = (start - (first % 7) + 7) % 7;
  const count = new Date(Date.UTC(year, month, 0)).getUTCDate();
  const weeks: number[][] = [];
  for (let day = 1 - empty; day <= count; day += 7) {
    weeks.push(
      Array.from({ length: 7 }, (_, n) => (day + n >= 1 && day + n <= count ? day + n : 0)),
    );
  }
  return weeks;
}

/** The month before or after another one, as [year, month]. */
export function monthNear(year: number, month: number, step: number): [number, number] {
  const count = year * 12 + month - 1 + step;
  return [Math.floor(count / 12), (count % 12) + 1];
}

/** The name of a month, 1 to 12. */
export function monthName(locale: string, month: number): string {
  if (isArmenian(locale)) return armenianMonth(month);
  return new Intl.DateTimeFormat(locale, { month: "long", timeZone: "UTC" }).format(
    new Date(Date.UTC(2024, month - 1, 1)),
  );
}

/** Names of the days of the week in their order, the short and the long ones. */
export function weekdays(locale: string, first: number): { short: string; long: string }[] {
  const name = (day: number, weekday: "short" | "long") =>
    isArmenian(locale)
      ? armenianWeekday(day, weekday)
      : new Intl.DateTimeFormat(locale, { weekday, timeZone: "UTC" }).format(
          new Date(Date.UTC(2024, 0, day)), // 1 January 2024 was a Monday
        );
  return Array.from({ length: 7 }, (_, n) => ({
    short: name(first + n, "short"),
    long: name(first + n, "long"),
  }));
}

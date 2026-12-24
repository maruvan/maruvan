// Numbers, sizes, dates and times as the language of the user writes them (FR-UI-15).
export type Language = "ru" | "en";

const SIZES = ["kilobyte", "megabyte", "gigabyte", "terabyte", "petabyte"] as const;
const BYTES = { en: "B", ru: "Б" };

/** The locale of the user for a language: "en-GB" of the browser for "en", if it has one. */
export function localeOf(language: Language, known: readonly string[] = []): string {
  return known.find((one) => one.split("-")[0] === language) ?? language;
}

export function formatNumber(value: number, locale: string, digits = 0): string {
  return new Intl.NumberFormat(locale, { maximumFractionDigits: digits }).format(value);
}

/** Decimal units, as the limits of a project have them: 1 MB is a million bytes. */
export function formatBytes(value: number, locale: string): string {
  if (Math.abs(value) < 1000) {
    const unit = locale.startsWith("ru") ? BYTES.ru : BYTES.en;
    return `${formatNumber(value, locale)}\u00a0${unit}`;
  }
  let size = value;
  let step = -1;
  while (Math.abs(size) >= 999.5 && step < SIZES.length - 1) {
    size /= 1000;
    step += 1;
  }
  return new Intl.NumberFormat(locale, {
    style: "unit",
    unit: SIZES[step] as string,
    maximumFractionDigits: size < 10 ? 1 : 0,
  }).format(size);
}

/** The two largest units of a time in seconds: "3 h 20 min". */
export function formatDuration(seconds: number, locale: string): string {
  const total = Math.max(0, Math.round(seconds));
  const parts: [number, string][] = [
    [Math.floor(total / 86_400), "day"],
    [Math.floor(total / 3600) % 24, "hour"],
    [Math.floor(total / 60) % 60, "minute"],
    [total % 60, "second"],
  ];
  const first = parts.findIndex(([value]) => value > 0);
  const shown = first < 0 ? parts.slice(-1) : parts.slice(first, first + 2);
  return shown
    .filter(([value], index) => value > 0 || index === 0)
    .map(([value, unit]) =>
      new Intl.NumberFormat(locale, { style: "unit", unit, unitDisplay: "short" }).format(value),
    )
    .join(" ");
}

/** A time of the server, UTC, on the clock of the user (NFR-I18N-03). */
export function formatDate(value: string, locale: string): string {
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(
    new Date(value),
  );
}

/** A day of the server, "2026-03-01": it is a day of the user already. */
export function formatDay(value: string, locale: string): string {
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium" }).format(
    new Date(`${value}T12:00:00`),
  );
}

/** A count that need not be exact: "1.2K". */
export function formatCompact(value: number, locale: string): string {
  return new Intl.NumberFormat(locale, { notation: "compact" }).format(value);
}

/** Where a time is on a clock that starts at zero: "1:02:03", "0:05". */
export function formatLength(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  const [hours, minutes, rest] = [
    Math.floor(total / 3600),
    Math.floor(total / 60) % 60,
    total % 60,
  ];
  const two = (value: number) => String(value).padStart(2, "0");
  return hours ? `${hours}:${two(minutes)}:${two(rest)}` : `${minutes}:${two(rest)}`;
}

/** The same with seconds, for the lines of a journal. */
export function formatMoment(value: string, locale: string): string {
  return new Intl.DateTimeFormat(locale, { dateStyle: "short", timeStyle: "medium" }).format(
    new Date(value),
  );
}

/** Seconds between two times of the server. */
export function secondsBetween(from: string, to: string): number {
  return (Date.parse(to) - Date.parse(from)) / 1000;
}

/** The day of a time on the clock of the user, as the server names days. */
export function localDay(value: string): string {
  const time = new Date(value);
  const two = (part: number) => String(part).padStart(2, "0");
  return `${time.getFullYear()}-${two(time.getMonth() + 1)}-${two(time.getDate())}`;
}

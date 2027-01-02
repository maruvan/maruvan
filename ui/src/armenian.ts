// Numbers and dates in Armenian. Chrome and Edge have no data for them, and `Intl` takes the
// language of the browser instead of saying so: an Armenian page would have Russian dates. They
// are written here as the Unicode CLDR has them, the same in every browser.

/** Groups of digits, the comma and four digits without a space are the same in Polish. */
const NUMBERS = "pl";
const MONTHS =
  "հունվար փետրվար մարտ ապրիլ մայիս հունիս հուլիս օգոստոս սեպտեմբեր հոկտեմբեր նոյեմբեր դեկտեմբեր";
const SHORT_MONTHS = "հնվ փտվ մրտ ապր մյս հնս հլս օգս սեպ հոկ նոյ դեկ";
/** From Monday on. */
const DAYS = "երկուշաբթի երեքշաբթի չորեքշաբթի հինգշաբթի ուրբաթ շաբաթ կիրակի";
const SHORT_DAYS = "երկ երք չրք հնգ ուր շբթ կիր";
const UNITS: Record<string, string> = {
  byte: "Բ",
  kilobyte: "կԲ",
  megabyte: "ՄԲ",
  gigabyte: "ԳԲ",
  terabyte: "ՏԲ",
  petabyte: "ՊԲ",
  second: "վրկ",
  minute: "ր",
  hour: "ժ",
  day: "օր",
};
const LARGE: [number, string][] = [
  [1e9, "մլրդ"],
  [1e6, "մլն"],
  [1e3, "հզր"],
];

export const isArmenian = (locale: string) => locale.split("-")[0] === "hy";

/** The locale whose numbers are written as those of this one. */
export const numbersOf = (locale: string) => (isArmenian(locale) ? NUMBERS : locale);

const nth = (names: string, index: number) => names.split(" ")[index] ?? "";
const two = (value: number) => String(value).padStart(2, "0");

export function armenianUnit(value: string, unit: string): string {
  return `${value}\u00a0${UNITS[unit] ?? unit}`;
}

/** "1,2 մլն": two digits of a number below ten of its unit, no fraction above. */
export function armenianCompact(value: number): string {
  const number = (one: number) =>
    new Intl.NumberFormat(NUMBERS, { maximumFractionDigits: one < 10 ? 1 : 0 }).format(one);
  // 999 600 is a million already
  const found = LARGE.find(([size]) => Math.round(value / (size / 1000)) >= 1000);
  return found ? `${number(value / found[0])}\u00a0${found[1]}` : number(value);
}

/** The month in the calendar, 1 to 12. */
export const armenianMonth = (month: number) => nth(MONTHS, month - 1);

/** The day of the week, 1 is Monday. */
export const armenianWeekday = (day: number, style: "short" | "long") =>
  nth(style === "short" ? SHORT_DAYS : DAYS, (day - 1) % 7);

export const armenianDay = (date: Date) =>
  `${date.getFullYear()} թ. ${nth(SHORT_MONTHS, date.getMonth())} ${date.getDate()}`;

export const armenianDate = (date: Date) =>
  `${armenianDay(date)}, ${two(date.getHours())}:${two(date.getMinutes())}`;

export const armenianMoment = (date: Date) =>
  `${two(date.getDate())}.${two(date.getMonth() + 1)}.${two(date.getFullYear() % 100)}, ` +
  `${two(date.getHours())}:${two(date.getMinutes())}:${two(date.getSeconds())}`;

const LANGUAGES: Record<string, string> = {
  ar: "արաբերեն",
  be: "բելառուսերեն",
  de: "գերմաներեն",
  en: "անգլերեն",
  es: "իսպաներեն",
  fa: "պարսկերեն",
  fr: "ֆրանսերեն",
  hy: "հայերեն",
  it: "իտալերեն",
  ja: "ճապոներեն",
  ka: "վրացերեն",
  ko: "կորեերեն",
  pl: "լեհերեն",
  pt: "պորտուգալերեն",
  ru: "ռուսերեն",
  tr: "թուրքերեն",
  uk: "ուկրաիներեն",
  zh: "չինարեն",
};

/** "անգլերեն" for "en", "անգլերեն (en-GB)" for a variant; the code of a rarer language. */
export function armenianLanguage(code: string): string {
  const name = LANGUAGES[code.split("-")[0]?.toLowerCase() ?? ""];
  if (!name) return code;
  return code.includes("-") ? `${name} (${code})` : name;
}

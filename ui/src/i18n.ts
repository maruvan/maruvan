import i18next, { type ParseKeys } from "i18next";
import { useMemo } from "react";
import { initReactI18next, useTranslation } from "react-i18next";
import { call } from "./api/client.ts";
import {
  formatBytes,
  formatCompact,
  formatDate,
  formatDay,
  formatDuration,
  formatLanguage,
  formatMoment,
  formatNumber,
  type Language,
  localeOf,
} from "./format.ts";
import de from "./locales/de.json";
import en from "./locales/en.json";
import fr from "./locales/fr.json";
import hy from "./locales/hy.json";
import ru from "./locales/ru.json";

declare module "i18next" {
  interface CustomTypeOptions {
    defaultNS: "translation";
    resources: { translation: typeof en };
  }
}

/** Every language by its own name, in the order of the list. */
export const LANGUAGES: Record<Language, string> = {
  de: "Deutsch",
  en: "English",
  fr: "Français",
  ru: "Русский",
  hy: "Հայերեն",
};
export type Theme = "system" | "light" | "dark";

/** The language of the browser, for a page that cannot ask Maruvan. */
export function browserLanguage(): Language {
  const code = navigator.language.toLowerCase().split("-")[0] as string;
  return code in LANGUAGES ? (code as Language) : "en";
}

export async function startTexts(language: Language): Promise<void> {
  await i18next.use(initReactI18next).init({
    lng: language,
    fallbackLng: "en",
    resources: {
      de: { translation: de },
      en: { translation: en },
      fr: { translation: fr },
      hy: { translation: hy },
      ru: { translation: ru },
    },
    interpolation: { escapeValue: false }, // React escapes
  });
  // {{count, number}}: Intl alone does not know every language in every browser
  i18next.services.formatter?.add("number", (value: number, lng) =>
    formatNumber(value, lng ?? language),
  );
  document.documentElement.lang = language;
}

/** Change the language at once and keep it for the next run (FR-UI-06). */
export async function setLanguage(language: Language): Promise<void> {
  await i18next.changeLanguage(language);
  document.documentElement.lang = language;
  await call("set_preferences", { body: { language } });
}

export function showTheme(theme: Theme): void {
  document.documentElement.dataset.theme = theme;
}

const plain = (value: string) => value.replace(/[^A-Za-z0-9]+/g, "_");

/** The texts, the numbers and the dates in the language of the user. */
export function useText() {
  const { t, i18n } = useTranslation();
  const language = i18n.language as Language;
  return useMemo(() => {
    const locale = localeOf(language, navigator.languages);
    return {
      t,
      language,
      locale,
      compact: (value: number) => formatCompact(value, locale),
      day: (value: string) => formatDay(value, locale),
      number: (value: number, digits?: number) => formatNumber(value, locale, digits),
      bytes: (value: number) => formatBytes(value, locale),
      duration: (seconds: number) => formatDuration(seconds, locale),
      date: (value: string) => formatDate(value, locale),
      moment: (value: string) => formatMoment(value, locale),
      languageName: (code: string) => formatLanguage(code, locale),
      /** A name that comes from the server, such as a type of a resource. One that this
       * version does not know is shown as it is. */
      named: (group: string, value: string): string => {
        const key = `${group}.${plain(value)}`;
        return i18n.exists(key) ? t(key as ParseKeys) : value;
      },
      /** "5 pages" for a kind of entity. */
      counted: (kind: string, count: number): string => {
        const key = `entities.${plain(kind)}`;
        if (i18n.exists(key, { count })) return t(key as ParseKeys, { count });
        return `${formatNumber(count, locale)} ${kind}`;
      },
      /** The title of an error class and what to do about it (FR-UI-10). */
      error: (code: string): { title: string; action: string } => {
        const key = i18n.exists(`error.${code}.title`) ? code : "error";
        return {
          title: t(`error.${key}.title` as ParseKeys),
          action: t(`error.${key}.action` as ParseKeys),
        };
      },
    };
  }, [t, i18n, language]);
}

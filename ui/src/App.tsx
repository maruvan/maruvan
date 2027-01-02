import { useMutation, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { call } from "./api/client.ts";
import { useEvents, useJobs, useStatus, useUnread } from "./api/queries.ts";
import type { Status } from "./api/schema.ts";
import { Command, Title } from "./components/basic.tsx";
import { DropArea } from "./components/drop.tsx";
import { Quick } from "./components/quick.tsx";
import type { Language } from "./format.ts";
import { LANGUAGES, setLanguage, showTheme, type Theme, useText } from "./i18n.ts";
import { Link, useAddress } from "./router.tsx";
import { Jobs } from "./screens/Jobs.tsx";
import { Library } from "./screens/Library.tsx";
import { Monitoring } from "./screens/Monitoring.tsx";
import { Project } from "./screens/Project.tsx";
import { Save } from "./screens/Save.tsx";
import { Search } from "./screens/Search.tsx";
import { Storage } from "./screens/Storage.tsx";
import { useSignedIn } from "./session.ts";

const NAME = "Maruvan";

export function App() {
  return useSignedIn() ? <Interface /> : <SignedOut />;
}

function screenOf(path: string): ReactNode {
  if (path === "/jobs") return <Jobs key="jobs" />;
  if (path === "/library") return <Library key="library" />;
  if (path === "/monitoring") return <Monitoring key="monitoring" />;
  if (path === "/search") return <Search key="search" />;
  if (path === "/storage") return <Storage key="storage" />;
  const project = /^\/projects\/([^/]+)$/.exec(path)?.[1];
  if (project) return <Project key={project} id={decodeURIComponent(project)} />;
  return <Save key="save" />;
}

function Interface() {
  const { t } = useText();
  const connected = useEvents();
  const { path } = useAddress();
  const wide = path.startsWith("/projects/");
  return (
    <>
      <a className="skip" href="#content">
        {t("app.skip")}
      </a>
      <Top path={path} />
      <Notices connected={connected} />
      <main id="content" tabIndex={-1} className={wide ? "wide" : ""}>
        {screenOf(path)}
      </main>
      <DropArea />
    </>
  );
}

function Top({ path }: { path: string }) {
  const { t, number, language } = useText();
  const client = useQueryClient();
  const theme = useStatus().data?.theme ?? "system";
  const open = useJobs("open").list.data?.pages[0]?.jobs.length ?? 0;
  const waiting = useJobs("attention").list.data?.pages[0]?.jobs.length ?? 0;
  const jobs = open + waiting;
  const unread = useUnread();
  const counter = (count: number) => count > 0 && <span className="counter">{number(count)}</span>;
  const choose = useMutation({
    mutationFn: async (chosen: Theme) => {
      showTheme(chosen);
      return call("set_preferences", { body: { theme: chosen } });
    },
    onSuccess: (now) =>
      client.setQueryData<Status>(["status"], (known) => known && { ...known, ...now }),
  });
  const link = (href: string, text: string, extra?: ReactNode) => (
    <Link href={href} aria-current={path === href ? "page" : undefined}>
      {text} {extra}
    </Link>
  );
  return (
    <header className="top">
      <span className="brand" translate="no">
        {NAME}
      </span>
      <nav aria-label={t("app.sections")}>
        {link("/", t("nav.save"))}
        {link("/jobs", t("nav.jobs"), counter(jobs))}
        {link("/library", t("nav.library"))}
        {link("/monitoring", t("monitoring.title"), counter(unread))}
        {link("/search", t("nav.search"))}
      </nav>
      <div className="settings">
        <Quick />
        <select
          aria-label={t("app.language")}
          value={language}
          onChange={(event) => void setLanguage(event.target.value as Language)}
        >
          {Object.entries(LANGUAGES).map(([code, name]) => (
            <option key={code} value={code} lang={code}>
              {name}
            </option>
          ))}
        </select>
        <select
          aria-label={t("app.theme")}
          value={choose.isPending ? choose.variables : theme}
          onChange={(event) => choose.mutate(event.target.value as Theme)}
        >
          {(["system", "light", "dark"] as const).map((one) => (
            <option key={one} value={one}>
              {t(`theme.${one}`)}
            </option>
          ))}
        </select>
      </div>
    </header>
  );
}

/** What is wrong with Maruvan itself, on every screen. */
function Notices({ connected }: { connected: boolean }) {
  const { t, bytes } = useText();
  const status = useStatus().data;
  const notes: string[] = [];
  const low = connected && status?.storage.low;
  if (!connected) notes.push(t("notice.offline"));
  else if (status) {
    const { storage } = status;
    if (!storage.available) notes.push(t("notice.away", { path: storage.path }));
    else if (!status.worker_running) notes.push(t("notice.queue"));
    if (status.damaged.length) notes.push(t("notice.damaged", { count: status.damaged.length }));
  }
  return (
    <div role="status" className="notices">
      {notes.map((note) => (
        <p key={note} className="note bad">
          {note}
        </p>
      ))}
      {low && (
        <p className="note bad">
          {t("notice.low", { free: bytes(status.storage.free ?? 0) })}{" "}
          <Link href="/storage">{t("usage.title")}</Link>
        </p>
      )}
    </div>
  );
}

function SignedOut() {
  const { t } = useText();
  return (
    <main>
      <Title tab={t("session.title")}>{t("session.title")}</Title>
      <p>{t("session.text")}</p>
      <Command>{"maruvan serve"}</Command>
      <p className="muted">{t("session.note")}</p>
    </main>
  );
}

import { type ReactNode, type RefObject, useEffect, useId, useRef, useState } from "react";
import { call, failureOf } from "../api/client.ts";
import {
  type Mode,
  type Spot,
  useCapture,
  useJobAction,
  useKeep,
  useProject,
  useStrategies,
  useView,
} from "../api/queries.ts";
import type { Capture, CaptureDetail, ProjectDetail, View } from "../api/schema.ts";
import {
  Button,
  Command,
  CopyButton,
  Loading,
  Problem,
  Tabs,
  Title,
} from "../components/basic.tsx";
import { JobActions, JobState, Progress, Waiting } from "../components/jobs.tsx";
import { KeptMark, ProjectKeep } from "../components/keep.tsx";
import { ProjectRules } from "../components/notices.tsx";
import { CaptureStatus } from "../components/projects.tsx";
import { ProjectSchedule } from "../components/schedule.tsx";
import { Opened, Versions } from "../components/versions.tsx";
import { secondsBetween } from "../format.ts";
import { useText } from "../i18n.ts";
import { Link, navigate, onlyQuery, remember, useAddress, withQuery } from "../router.tsx";
import { CHANGES, Changes, captureBefore } from "./Changes.tsx";
import { Feed } from "./Feed.tsx";
import { Files } from "./Files.tsx";
import { awayOf, Gone, GoneLinks } from "./Gone.tsx";
import { Package } from "./Package.tsx";
import { Posts } from "./Posts.tsx";
import { Settings } from "./Settings.tsx";
import { Videos } from "./Videos.tsx";

/** One project (FR-VIEW-04): a look at a capture, all its captures, and what is known of one. */
export function Project({ id }: { id: string }) {
  const { t } = useText();
  const { query } = useAddress();
  const project = useProject(id);
  if (project.isPending) return <Loading />;
  if (project.isError) {
    return (
      <>
        <Title tab={t("project.tabs")}>{t("project.tabs")}</Title>
        <Problem error={project.error} />
        <Link href="/library">{t("library.title")}</Link>
      </>
    );
  }
  const { captures } = project.data;
  const wanted = query.get("capture");
  const capture = captures.find((one) => one.capture_id === wanted) ?? captures[0];
  const empty = (
    <p>{t(project.data.job?.state === "running" ? "project.none_running" : "project.none")}</p>
  );
  const open = query.get("tab") ?? "view";
  // the viewers, the changes and the files of the package use the same parameters, each for its
  // own things
  const away = awayOf(query);
  const hrefOf = (id: string) => {
    const place = { tab: id === "view" ? null : id };
    return [id, open].some((one) => ["package", "changes", "settings"].includes(one))
      ? onlyQuery({ ...place, capture: wanted })
      : withQuery(place);
  };
  return (
    <>
      <Head project={project.data} />
      <Tabs
        label={t("project.tabs")}
        open={open}
        onOpen={(tab) => tab !== open && navigate(hrefOf(tab))}
        tabs={[
          {
            id: "view",
            label: t("project.tab_view"),
            content: capture ? (
              <Opened value={{ project: id, captures, capture: capture.capture_id }}>
                {away ? (
                  <Gone key={away} capture={capture.capture_id} state={away} />
                ) : (
                  <Viewer key={capture.capture_id} capture={capture} project={project.data} />
                )}
              </Opened>
            ) : (
              empty
            ),
          },
          {
            id: "captures",
            label: t("project.tab_captures"),
            content: (
              <>
                <ProjectKeep key={id} id={id} />
                {captures.length > 0 ? <Captures project={id} captures={captures} /> : empty}
              </>
            ),
          },
          {
            id: "changes",
            label: t("project.tab_changes"),
            content: captures.length > 0 ? <Changes project={id} captures={captures} /> : empty,
          },
          {
            id: "package",
            label: t("project.tab_package"),
            content: capture ? (
              <>
                <ChooseCapture captures={captures} capture={capture} />
                <Package key={capture.capture_id} capture={capture.capture_id} />
              </>
            ) : (
              empty
            ),
          },
          {
            id: "details",
            label: t("project.tab_details"),
            content: capture ? (
              <>
                <ChooseCapture captures={captures} capture={capture} />
                <Details key={capture.capture_id} id={capture.capture_id} captures={captures} />
              </>
            ) : (
              empty
            ),
          },
          {
            id: "settings",
            label: t("project.tab_settings"),
            content: <Settings key={id} project={project.data} />,
          },
        ]}
      />
    </>
  );
}

function Head({ project }: { project: ProjectDetail }) {
  const { t, named, bytes, language } = useText();
  const strategies = useStrategies().data?.strategies;
  const action = useJobAction();
  const strategy = strategies?.find((one) => one.id === project.strategy);
  const size = project.captures.reduce((sum, one) => sum + one.bytes, 0);
  const facts = [
    project.resource_type && named("type", project.resource_type),
    strategy?.title[language],
    size > 0 && t("count.captures", { count: project.captures.length }),
    size > 0 && bytes(size),
  ].filter(Boolean);
  const { job } = project;
  const about = useId();
  const usedUp = project.dropped !== null;
  const incremental = strategy?.capabilities.includes("incremental") ?? false;
  // an interrupted capture goes on as it was begun
  const changesOnly =
    job === null && project.unfinished === null && project.captures.length > 0 && incremental;
  const save = (incremental: boolean) =>
    action.mutate(() =>
      call("run_project", {
        path: { project_id: project.project_id },
        body: { fresh: false, incremental },
      }),
    );
  return (
    <header className="project">
      <div className="head">
        <Title tab={project.title}>{project.title}</Title>
        {job === null && !usedUp && (
          <Button kind="main" disabled={action.isPending} onClick={() => save(false)}>
            {t("project.again")}
          </Button>
        )}
        {changesOnly && (
          <Button disabled={action.isPending} aria-describedby={about} onClick={() => save(true)}>
            {t("project.again_changes")}
          </Button>
        )}
      </div>
      {changesOnly && (
        <p id={about} className="muted">
          {t("project.again_changes_text")}
        </p>
      )}
      {project.description && <p>{project.description}</p>}
      <p className="muted">
        {project.url && (
          <a href={project.url} target="_blank" rel="noreferrer noopener" className="wrap">
            {project.url}
          </a>
        )}{" "}
        {facts.join(" · ")}
      </p>
      {!usedUp && (
        <>
          <ProjectSchedule key={project.project_id} id={project.project_id} changes={incremental} />
          <ProjectRules key={`${project.project_id} rules`} id={project.project_id} />
        </>
      )}
      {action.isError && <Problem error={action.error} />}
      {job && (
        <section className="card" aria-label={t("jobs.progress")}>
          <div className="head">
            <JobState job={job} />
            {job.state === "queued" && <span>{t("project.queued")}</span>}
            <Link href="/jobs">{t("jobs.title")}</Link>
          </div>
          <Progress job={job} />
          <Waiting job={job} />
          <JobActions job={job} />
        </section>
      )}
      {job === null && project.dropped !== null && (
        <p className="muted">
          {project.dropped
            ? t("project.dropped", { name: project.dropped })
            : t("project.dropped_files")}
        </p>
      )}
      {job === null && project.unfinished && <p className="note">{t("project.unfinished")}</p>}
    </header>
  );
}

function ChooseCapture({ captures, capture }: { captures: Capture[]; capture: Capture }) {
  const { t, date, named } = useText();
  const id = useId();
  return (
    <div className="row">
      <label htmlFor={id}>{t("project.capture")}</label>
      <select
        id={id}
        value={capture.capture_id}
        onChange={(event) =>
          navigate(withQuery({ capture: event.target.value, record: null, at: null }))
        }
      >
        {captures.map((one) => (
          <option key={one.capture_id} value={one.capture_id}>
            {`${one.finished_at ? date(one.finished_at) : one.capture_id}, ${named(
              "capture_status",
              one.status,
            ).toLowerCase()}`}
          </option>
        ))}
      </select>
    </div>
  );
}

/** The address of the page that is open in a saved site. The page around the site says it, which
 * has the origin of the interface. It heard it from the frame with the saved content, where any
 * saved page can say anything: it is an address to look for, and nothing else. */
function useSavedPage(frame: RefObject<HTMLIFrameElement | null>): string | null {
  const [page, setPage] = useState<string | null>(null);
  useEffect(() => {
    const hear = ({ source, origin, data }: MessageEvent) => {
      if (origin !== location.origin || source !== frame.current?.contentWindow) return;
      if (typeof data?.page === "string") setPage(data.page);
    };
    addEventListener("message", hear);
    return () => removeEventListener("message", hear);
  }, [frame]);
  return page;
}

const MODES: Mode[] = ["feed", "files", "posts", "videos", "replay", "static"];
const modeOf = (asked: string | null): Mode => MODES.find((one) => one === asked) ?? "auto";
const spotOf = (query: URLSearchParams): Spot => ({
  item: query.get("item"),
  page: query.get("url"),
});

/** The saved content in a frame of its own origin (FR-VIEW-01, FR-VIEW-03). */
function Viewer({ capture, project }: { capture: Capture; project: ProjectDetail }) {
  const { t, language } = useText();
  const { query } = useAddress();
  const mode = modeOf(query.get("as"));
  // where to open it (FR-SRCH-05); a viewer of the interface goes on from there by itself, until
  // somebody asks for another one
  const [opened, setOpened] = useState(() => ({ mode, spot: spotOf(query) }));
  const { spot } = opened.mode === mode ? opened : { spot: spotOf(query) };
  if (opened.mode !== mode) setOpened({ mode, spot });
  const view = useView(capture, mode, language, spot);
  // the capture before this one could be shown so, and this one cannot
  const unfit = mode !== "auto" && view.isError && failureOf(view.error).code === "usage";
  useEffect(() => {
    if (unfit) navigate(withQuery({ as: null }), { replace: true });
  }, [unfit]);
  const id = useId();
  const frame = useRef<HTMLIFrameElement>(null);
  const page = useSavedPage(frame);
  useEffect(() => {
    // the address keeps the page, for a link and for the same page in another capture
    if (page) remember(withQuery({ url: page, item: null }));
  }, [page]);
  // what was open in another capture has another id in this one
  const twin = view.data?.item ?? null;
  const moved = twin !== null && twin !== spot.item && query.get("item") === spot.item;
  useEffect(() => {
    if (moved) navigate(withQuery({ item: twin }), { replace: true });
  }, [moved, twin]);
  const shown = moved ? undefined : view.data?.mode;
  // while another view opens the choice stays as it was, or it would lose the focus
  const before = useRef<View>(undefined);
  useEffect(() => {
    if (view.data) before.current = view.data;
  }, [view.data]);
  const known = view.data ?? before.current;
  const modes = (
    [
      ["feed", known?.can_feed],
      ["files", known?.can_files],
      ["posts", known?.can_posts],
      ["videos", known?.can_videos],
      ["replay", known?.can_replay && !known.replay_missing],
      ["static", true],
    ] as const
  ).flatMap(([one, can]) => (can ? [one] : []));
  return (
    <div className="viewer">
      <div className="row">
        <ChooseCapture captures={project.captures} capture={capture} />
        {known && modes.length > 1 && (
          <div className="row">
            <label htmlFor={id}>{t("project.mode")}</label>
            <select
              id={id}
              value={view.data || mode === "auto" ? known.mode : mode}
              onChange={(event) => navigate(withQuery({ as: event.target.value }))}
            >
              {modes.map((one) => (
                <option key={one} value={one}>
                  {t(`project.mode_${one}`)}
                </option>
              ))}
            </select>
          </div>
        )}
        {view.data?.url && (
          <a href={view.data.url} target="_blank" rel="noopener">
            {t("action.new_tab")}
          </a>
        )}
        <GoneLinks capture={capture.capture_id} />
      </div>
      {view.data?.replay_missing && (
        <div className="note">
          <p>{t("project.replay_missing")}</p>
          <Command>{"pip install 'maruvan[view]'"}</Command>
        </div>
      )}
      {view.data?.url && view.data.missing && <p className="note">{t("project.not_here")}</p>}
      {view.isPending && <p role="status">{t("project.opening")}</p>}
      {view.isError && !unfit && <Problem error={view.error} />}
      {shown === "feed" && <Feed capture={capture.capture_id} />}
      {shown === "files" && <Files capture={capture.capture_id} />}
      {shown === "posts" && <Posts capture={capture.capture_id} />}
      {shown === "videos" && <Videos capture={capture.capture_id} />}
      {shown === "replay" && page && (
        <Versions
          key={page}
          objects={["page", "file"].map((kind) => ({ kind, native_id: page }))}
          always
        />
      )}
      {view.data?.url && (
        <iframe
          ref={frame}
          src={view.data.url}
          title={t("project.frame", { title: project.title })}
        />
      )}
    </div>
  );
}

function contentOf(stats: Record<string, unknown>, counted: (k: string, n: number) => string) {
  const entities = (stats.entities ?? {}) as Record<string, number>;
  return Object.entries(entities)
    .filter(([, count]) => count > 0)
    .map(([kind, count]) => counted(kind, count))
    .join(", ");
}

/** How much an incremental capture found as an earlier one has it, so it did not save it. */
function unchangedIn({ mode, stats }: Capture, t: ReturnType<typeof useText>["t"]) {
  if (mode !== "incremental") return null;
  const unchanged = Object.values((stats.unchanged ?? {}) as Record<string, number>);
  return t("project.unchanged", { count: unchanged.reduce((sum, one) => sum + one, 0) });
}

function Captures({ project, captures }: { project: string; captures: Capture[] }) {
  const { t, date, bytes, counted } = useText();
  const kept = useKeep(project).data?.captures;
  return (
    <table aria-label={t("project.tab_captures")}>
      <thead>
        <tr>
          <th scope="col">{t("project.column_date")}</th>
          <th scope="col">{t("project.column_status")}</th>
          <th scope="col">{t("project.column_content")}</th>
          <th scope="col">{t("project.column_changes")}</th>
          <th scope="col" className="number">
            {t("project.column_size")}
          </th>
          <th scope="col">{t("project.column_check")}</th>
          <th scope="col">{t("project.column_open")}</th>
        </tr>
      </thead>
      <tbody>
        {captures.map((capture) => {
          const when = capture.finished_at ? date(capture.finished_at) : capture.capture_id;
          const check = capture.integrity;
          const open = (tab: string | null) => withQuery({ tab, capture: capture.capture_id });
          return (
            <tr key={capture.capture_id}>
              <th scope="row">{when}</th>
              <td>
                <CaptureStatus status={capture.status} />
                {capture.mode === "incremental" && (
                  <span className="muted under">{t("project.only_changes")}</span>
                )}
                <KeptMark kept={kept?.find((one) => one.capture_id === capture.capture_id)} />
              </td>
              <td>
                {[contentOf(capture.stats, counted), unchangedIn(capture, t)]
                  .filter(Boolean)
                  .join(", ")}
              </td>
              <td data-label={t("project.column_changes")}>
                <ChangesOf capture={capture} captures={captures} when={when} />
              </td>
              <td className="number" data-label={t("project.column_size")}>
                {bytes(capture.bytes)}
              </td>
              <td
                className={check && !check.valid ? "bad" : "muted"}
                data-label={t("project.column_check")}
              >
                {check === null
                  ? t("project.check_none")
                  : t(check.valid ? "project.check_ok" : "project.check_bad", {
                      date: date(check.checked_at),
                    })}
              </td>
              <td>
                <Link href={open(null)} aria-label={`${t("project.view")}: ${when}`}>
                  {t("project.view")}
                </Link>{" "}
                <Link href={open("details")} aria-label={`${t("project.details")}: ${when}`}>
                  {t("project.details")}
                </Link>
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

/** How a capture differs from the one before, with a link to the list. */
function ChangesOf({
  capture,
  captures,
  when,
}: {
  capture: Capture;
  captures: Capture[];
  when: string;
}) {
  const { t, named, number } = useText();
  const before = captureBefore(captures, capture);
  if (!before) return <span className="muted">{t("project.changes_first")}</span>;
  const { changes } = capture;
  const counts = changes
    ? CHANGES.filter((one) => changes[one] > 0)
        .map((one) => `${named("change", one)}: ${number(changes[one])}`)
        .join(", ") || t("project.changes_none")
    : t("project.changes_compare");
  const place = { tab: "changes", from: before.capture_id, to: capture.capture_id };
  return (
    <Link href={onlyQuery(place)} aria-label={`${counts}: ${when}`}>
      {counts}
    </Link>
  );
}

function Details({ id, captures }: { id: string; captures: Capture[] }) {
  const { t, date, bytes, duration, counted, language } = useText();
  const capture = useCapture(id);
  const strategies = useStrategies().data?.strategies;
  if (capture.isPending) return <Loading />;
  if (capture.isError) return <Problem error={capture.error} />;
  const about = capture.data;
  const strategy = about.manifest.strategy as { id: string; version: string };
  const title = strategies?.find((one) => one.id === strategy.id)?.title[language];
  const check = about.integrity;
  const parent = captures.find((one) => one.capture_id === about.parent_capture_id);
  return (
    <div className="details">
      {about.personal_data.map((reason) => (
        <p key={reason} className="note">
          {t(`capture.personal_${reason}`)}
        </p>
      ))}
      {about.mode === "incremental" && !parent && about.parent_capture_id && (
        <p className="note bad">{t("capture.parent_away", { capture: about.parent_capture_id })}</p>
      )}
      <section>
        <h2>{t("capture.origin")}</h2>
        <Facts
          facts={[
            [t("capture.address"), about.url],
            [t("capture.strategy"), `${title ?? ""} (${strategy.id} ${strategy.version})`.trim()],
            [t("capture.started"), about.started_at && date(about.started_at)],
            [t("capture.finished"), about.finished_at && date(about.finished_at)],
            [
              t("capture.took"),
              about.started_at &&
                about.finished_at &&
                duration(secondsBetween(about.started_at, about.finished_at)),
            ],
            [
              t("capture.mode"),
              about.mode === "incremental" ? (
                <>
                  {t("capture.mode_incremental")}{" "}
                  {parent ? (
                    <Link href={withQuery({ capture: parent.capture_id })}>
                      {parent.finished_at ? date(parent.finished_at) : parent.capture_id}
                    </Link>
                  ) : (
                    <code>{about.parent_capture_id}</code>
                  )}
                </>
              ) : (
                about.mode && t("capture.mode_full")
              ),
            ],
            [
              t("capture.content"),
              [contentOf(about.stats, counted), unchangedIn(about, t)].filter(Boolean).join(", "),
            ],
            [
              t("capture.size"),
              `${bytes(about.bytes)}, ${t("count.files", { count: about.files })}`,
            ],
            [t("capture.id"), <code key="id">{about.capture_id}</code>],
            [t("capture.folder"), <code key="folder">{about.folder}</code>],
          ]}
        />
      </section>
      <Completeness capture={about} />
      <section>
        <h2>{t("capture.integrity")}</h2>
        <p>{t("capture.integrity_text")}</p>
        <Facts
          facts={[
            [
              t("capture.manifest_sha256"),
              <span key="sum">
                <code className="wrap">{about.manifest_sha256}</code>{" "}
                <CopyButton text={about.manifest_sha256} />
              </span>,
            ],
            [
              t("capture.checked"),
              check === null
                ? t("capture.check_none")
                : check.valid
                  ? t("capture.check_ok", { date: date(check.checked_at) })
                  : t("capture.check_bad", {
                      count: check.problems,
                      date: date(check.checked_at),
                    }),
            ],
          ]}
        />
      </section>
      <section>
        <h2>{t("capture.citation")}</h2>
        <Quote label={t("capture.citation_text")} text={about.citation.text} />
        <Quote label="BibTeX" text={about.citation.bibtex} />
        <Quote label="CSL JSON" text={JSON.stringify(about.citation.csl, null, 2)} />
      </section>
      <details>
        <summary>{t("capture.manifest")}</summary>
        <Code label={t("capture.manifest")}>{JSON.stringify(about.manifest, null, 2)}</Code>
      </details>
    </div>
  );
}

function Completeness({ capture }: { capture: CaptureDetail }) {
  const { t, named, number } = useText();
  const { coverage } = capture;
  const stopped = typeof coverage.stopped_by === "string" ? coverage.stopped_by : null;
  const skipped = (coverage.skipped ?? []) as { reason: string; count?: number }[];
  return (
    <section>
      <h2>{t("capture.completeness")}</h2>
      <p>
        <CaptureStatus status={capture.status} />{" "}
        {t(capture.status === "complete" ? "capture.complete" : "capture.incomplete")}{" "}
        {stopped && t("capture.stopped", { name: named("limit", stopped) })}
      </p>
      {skipped.length > 0 && (
        <>
          <h3>{t("capture.skipped")}</h3>
          <ul>
            {skipped.map((one) => (
              <li key={one.reason}>
                {named("skipped", one.reason)}
                {typeof one.count === "number" && `: ${number(one.count)}`}
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function Facts({ facts }: { facts: [string, ReactNode][] }) {
  return (
    <dl>
      {facts
        .filter(([, value]) => value)
        .map(([name, value]) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd className="wrap">{value}</dd>
          </div>
        ))}
    </dl>
  );
}

function Quote({ label, text }: { label: string; text: string }) {
  return (
    <div className="quote">
      <div className="head">
        <h3>{label}</h3>
        <CopyButton text={text} />
      </div>
      <Code label={label}>{text}</Code>
    </div>
  );
}

function Code({ label, children }: { label: string; children: string }) {
  return (
    // biome-ignore lint/a11y/noNoninteractiveTabindex: a box that scrolls needs the keyboard
    <section className="code" tabIndex={0} aria-label={label}>
      <pre>{children}</pre>
    </section>
  );
}

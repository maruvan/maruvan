import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useCallback } from "react";
import { call, failureOf } from "../api/client.ts";
import type { FileDetail, LogEvent, Operations, RecordEntry, RecordHeader } from "../api/schema.ts";
import { Badge, CopyButton, Problem } from "../components/basic.tsx";
import { Field, WordsField } from "../components/filter.tsx";
import { Content, Preview } from "../components/preview.tsx";
import { type RowProps, type Rows, Stream } from "../components/stream.tsx";
import { useText } from "../i18n.ts";
import { Link, navigate, openRow, useAddress, withQuery } from "../router.tsx";
import { inPackage, PackageFiles } from "./Files.tsx";

const PAGE = 60;

/** What a capture is made of (FR-VIEW-60, ADR-0044): every file of the package with its purpose
 * and its checksum, the job log, and the records of WARC files (FR-VIEW-61). */
export function Package({ capture }: { capture: string }) {
  const { t, named } = useText();
  const { query } = useAddress();
  const about = useQuery({
    queryKey: ["package", capture, "about"],
    queryFn: () => call("package", { path: { capture_id: capture } }),
  });
  const atTop = !query.get("item") && !query.get("q");
  return (
    <>
      {atTop && about.data && about.data.main.length > 0 && (
        <nav className="actions" aria-label={t("package.main")}>
          <span>{t("package.main")}</span>
          {about.data.main.map((one) => (
            <Link key={one.id} href={inPackage(capture, one.id)}>
              {named("role", one.role)}
            </Link>
          ))}
        </nav>
      )}
      <PackageFiles capture={capture} Inside={Inside} Record={OneRecord} />
    </>
  );
}

function Inside({ capture, file }: { capture: string; file: FileDetail }) {
  return file.preview === "log" ? (
    <Log capture={capture} />
  ) : (
    <Records capture={capture} file={file} />
  );
}

// --- the job log --------------------------------------------------------------------------

const PARTS = ["messages", "problems", "all"] as const;
const eventKey = (one: LogEvent) => String(one.seq);
const events = (rows: ReactNode[]) => <ul className="events">{rows}</ul>;

function Log({ capture }: { capture: string }) {
  const { t, number } = useText();
  const { query } = useAddress();
  const part = PARTS.find((one) => one === query.get("part")) ?? "messages";
  const path = { capture_id: capture };
  const about = useQuery({
    queryKey: ["package", capture, "log", "about"],
    queryFn: () => call("package_log", { path, query: { limit: 1 } }),
  });
  const load = useCallback(
    async (offset: number, limit: number): Promise<Rows<LogEvent>> => {
      const page = await call("package_log", {
        path: { capture_id: capture },
        query: { part, offset, limit },
      });
      return { total: page.total, offset: page.offset, rows: page.events };
    },
    [capture, part],
  );
  return (
    <section aria-label={t("role.job_log")}>
      <div className="filter">
        <Field label={t("package.show")}>
          {(id) => (
            <select
              id={id}
              value={part}
              onChange={(event) =>
                navigate(
                  withQuery({ part: event.target.value === PARTS[0] ? null : event.target.value }),
                )
              }
            >
              {PARTS.map((one) => (
                <option key={one} value={one}>
                  {t(`package.log_${one}`)}
                  {about.data && ` (${number(about.data.counts[one] ?? 0)})`}
                </option>
              ))}
            </select>
          )}
        </Field>
      </div>
      <Stream<LogEvent>
        key={part}
        id={["package", capture, "log", part]}
        load={load}
        size={PAGE}
        start={0}
        target={null}
        row={eventRow}
        rowKey={eventKey}
        page={events}
        className="stream"
        role="group"
        aria-label={t("role.job_log")}
        empty={<p>{t(part === "problems" ? "package.no_problems" : "jobs.journal_empty")}</p>}
      />
    </section>
  );
}

const eventRow = (one: LogEvent, props: RowProps) => (
  <Event key={one.seq} event={one} props={props} />
);

function Event({ event, props }: { event: LogEvent; props: RowProps }) {
  const { moment, named } = useText();
  const level = event.event === "blocked" ? "error" : event.level;
  const bad = level === "warning" || level === "error";
  const facts = factsOf(event.data);
  return (
    <li {...props} tabIndex={-1}>
      {event.ts && <time dateTime={event.ts}>{moment(event.ts)}</time>}
      <div lang="en">
        {bad && <Badge kind={level === "error" ? "bad" : "warn"}>{named("level", level)}</Badge>}{" "}
        {event.message ?? event.event}
        {facts && <p className="muted">{facts}</p>}
      </div>
    </li>
  );
}

/** The numbers of an event in one line; what a strategy adds is one level deeper. */
function factsOf({ data, ...own }: Record<string, unknown>): string {
  const added = typeof data === "object" && data !== null ? data : {};
  return Object.entries({ ...own, ...added })
    .filter(([, value]) => value !== null && value !== undefined)
    .map(([name, value]) => `${name}: ${typeof value === "object" ? JSON.stringify(value) : value}`)
    .join(" · ");
}

// --- the records of a WARC file -----------------------------------------------------------

const recordKey = (one: RecordEntry) => one.record;
const lines = (rows: ReactNode[]) => <ul className="lines records">{rows}</ul>;
/** A search is one step of the history, not one for every word. */
const searchFor = (words: string | null) =>
  navigate(withQuery({ at: null, url: words }), {
    replace: new URLSearchParams(location.search).has("url"),
  });

function Records({ capture, file }: { capture: string; file: FileDetail }) {
  const { t, named, number } = useText();
  const { query } = useAddress();
  const [words, kind] = [query.get("url"), query.get("kind")];
  const at = Number(query.get("at") ?? 0) || 0;
  const about = useQuery({
    queryKey: ["package", capture, "records", file.id, "about"],
    queryFn: () =>
      call("record_list", { path: { capture_id: capture }, query: { file: file.id, limit: 1 } }),
  });
  const load = useCallback(
    async (offset: number, limit: number): Promise<Rows<RecordEntry>> => {
      const page = await call("record_list", {
        path: { capture_id: capture },
        query: { file: file.id, q: words, type: kind, offset, limit },
      });
      return { total: page.total, offset: page.offset, rows: page.records };
    },
    [capture, file.id, words, kind],
  );
  if (about.isPending) return <p role="status">{t("package.reading")}</p>;
  if (about.isError) return <Problem error={about.error} />;
  const { types, damaged } = about.data;
  return (
    <section aria-label={t("package.records")}>
      {damaged && <p className="note bad">{t("package.damaged")}</p>}
      <search className="filter">
        <WordsField label={t("package.search")} value={words} apply={searchFor} />
        <Field label={t("package.record_type")}>
          {(id) => (
            <select
              id={id}
              value={kind ?? ""}
              onChange={(event) =>
                navigate(withQuery({ at: null, kind: event.target.value || null }))
              }
            >
              <option value="">{t("package.any_type")}</option>
              {Object.entries(types).map(([one, count]) => (
                <option key={one} value={one}>
                  {`${named("record_type", one)} (${number(count)})`}
                </option>
              ))}
            </select>
          )}
        </Field>
      </search>
      <Stream<RecordEntry>
        key={JSON.stringify([words, kind, at])}
        id={["package", capture, "records", file.id, words, kind]}
        load={load}
        size={PAGE}
        start={at}
        target={at > 0 ? at : null}
        row={recordRow}
        rowKey={recordKey}
        page={lines}
        className="stream"
        role="group"
        aria-label={t("package.records")}
        empty={<p>{t(words || kind ? "package.none_found" : "package.no_records")}</p>}
        bar={(_, __, total) => (
          <p className="muted" role="status">
            {t("package.count", { count: total, shown: number(total) })}
          </p>
        )}
      />
    </section>
  );
}

const recordRow = (one: RecordEntry, props: RowProps, index: number) => (
  <Row key={one.record} record={one} index={index} props={props} />
);

function Row({ record, index, props }: { record: RecordEntry; index: number; props: RowProps }) {
  const { named, bytes, moment } = useText();
  const href = withQuery({ record: record.record, at: null });
  const type = named("record_type", record.type);
  return (
    <li {...props} tabIndex={-1}>
      <a href={href} onClick={(event) => openRow(event, index, href)}>
        <Code record={record} />
        <span className="name">{record.url ?? type}</span>
        <span className="muted">
          {type}
          {record.mime && <span className="block">{record.mime}</span>}
        </span>
        <span className="muted number">{record.size > 0 && bytes(record.size)}</span>
        <span className="muted">{record.date && moment(record.date)}</span>
      </a>
    </li>
  );
}

/** The status of an answer or the method of a request. */
function Code({ record }: { record: RecordEntry }) {
  const bad = (record.status ?? 0) >= 400;
  return (
    <span className="sign" data-type={bad ? "program" : record.type}>
      {record.status ?? record.method}
    </span>
  );
}

/** One record: its content, the headers of HTTP and WARC, and the records that go with it. */
function OneRecord({ capture, file }: { capture: string; file: FileDetail }) {
  const { t, named, date, bytes, number } = useText();
  const { query } = useAddress();
  const asked: Operations["record"]["query"] = {
    file: file.id,
    record: query.get("record") ?? "",
    q: query.get("url"),
    type: query.get("kind"),
  };
  const open = useQuery({
    queryKey: ["package", capture, "record", asked],
    queryFn: () => call("record", { path: { capture_id: capture }, query: asked }),
    retry: false,
  });
  const toList = (at: number | null) =>
    withQuery({ record: null, at: at === null ? null : String(at) });
  const back = (at: number | null) => <Link href={toList(at)}>{t("package.all_records")}</Link>;
  if (open.isPending) return <p role="status">{t("package.reading")}</p>;
  if (open.isError) {
    if (failureOf(open.error).code !== "not_found") return <Problem error={open.error} />;
    return (
      <p className="note">
        {t("package.no_record")} {back(null)}
      </p>
    );
  }
  const record = open.data;
  const hrefOf = (one: RecordEntry) => withQuery({ record: one.record, at: null });
  const type = named("record_type", record.type);
  const name = record.url ?? type;
  const step = (one: RecordEntry | null, words: string) =>
    one && (
      <Link href={hrefOf(one)} title={one.url ?? named("record_type", one.type)}>
        {words}
      </Link>
    );
  const facts = [
    record.status && String(record.status),
    record.method,
    record.mime,
    record.size > 0 && bytes(record.size),
    record.date && date(record.date),
    t("package.offset", { place: number(record.offset) }),
  ].filter(Boolean);
  const { same_as: same } = record;
  return (
    <article className="one-file" aria-label={name}>
      <h2 className="wrap">{name}</h2>
      <p>
        <Badge kind="active">{type}</Badge> <span className="muted">{facts.join(" · ")}</span>
      </p>
      <div className="actions">
        {back(record.place)}
        {record.file_url && (
          <a className="button plain" href={`${record.file_url}?download`} download>
            {t("package.download")}
          </a>
        )}
        {step(record.previous, t("feed.previous"))}
        {step(record.next, t("feed.next"))}
        {record.address && (
          <a href={record.address} target="_blank" rel="noreferrer noopener">
            {t("feed.original")}
          </a>
        )}
        <CopyButton
          text={location.origin + inPackage(capture, file.id, record.record)}
          label={t("feed.copy_link")}
        />
      </div>
      {record.related.length > 0 && (
        <p>
          {t("package.related")}{" "}
          {record.related.map((one, index) => (
            <span key={one.record}>
              {index > 0 && ", "}
              <Link href={hrefOf(one)}>
                {[named("record_type", one.type), one.status ?? one.method]
                  .filter(Boolean)
                  .join(" ")}
              </Link>
            </span>
          ))}
        </p>
      )}
      {record.stored_at && (
        <p className="note">
          {t("package.stored_at")}{" "}
          <Link href={inPackage(capture, record.stored_at)}>{record.stored_at}</Link>
        </p>
      )}
      {same && (
        <p className="note">
          {t("package.same_as")}{" "}
          {same.record ? <Link href={hrefOf(same.record)}>{same.url}</Link> : same.url}
          {same.date && ` (${date(same.date)})`}
        </p>
      )}
      {record.program && record.file_url && <p className="note">{t("feed.program")}</p>}
      {record.file_url && (
        <Preview key={record.record} url={record.file_url} name={name} kind={record.preview}>
          <Content
            id={["package", capture, "record_content", file.id, record.record]}
            load={() =>
              call("record_content", {
                path: { capture_id: capture },
                query: { file: file.id, record: record.record },
              })
            }
            name={name}
          />
        </Preview>
      )}
      {(record.http_line || record.http_headers.length > 0) && (
        <Headers title={t("package.http")} line={record.http_line} headers={record.http_headers} />
      )}
      <Headers title={t("package.warc")} line={null} headers={record.headers} />
    </article>
  );
}

function Headers({
  title,
  line,
  headers,
}: {
  title: string;
  line: string | null;
  headers: RecordHeader[];
}) {
  return (
    <section>
      <h3>{title}</h3>
      {line && (
        <p>
          <code className="wrap">{line}</code>
        </p>
      )}
      <dl>
        {headers.map(({ name, value }, place) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: a name may come twice, and none moves
          <div key={place}>
            <dt className="wrap">{name}</dt>
            <dd className="wrap">{value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

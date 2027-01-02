import { type ReactNode, useEffect, useId, useState } from "react";
import { useCountUsage, useUsage } from "../api/queries.ts";
import type { Usage } from "../api/schema.ts";
import { Button, Command, Loading, Problem, Title } from "../components/basic.tsx";
import { useText } from "../i18n.ts";
import { Link, useAddress } from "../router.tsx";

const SHOWN = 50;

interface Row {
  key: string;
  name: ReactNode;
  note?: ReactNode;
  bytes: number;
}

/** What the storage takes on the disk (FR-STO-10). The numbers of the last count stay while a new
 * one runs; opening the screen asks for one, and the server knows whether it is needed. */
export function Storage() {
  const { t } = useText();
  const known = useUsage();
  const count = useCountUsage();
  const start = count.mutate;
  useEffect(() => start(false), [start]);
  const { state, usage, error, files_seen: seen } = known.data ?? {};
  const counting = state === "counting" || count.isPending;
  return (
    <>
      <Title tab={t("usage.title")}>{t("usage.title")}</Title>
      <p className="muted">{t("usage.text")}</p>
      {known.isPending && <Loading />}
      {(known.isError || count.isError) && <Problem error={known.error ?? count.error} />}
      {state === "failed" && error && <Problem failure={error} />}
      {usage && <Disk usage={usage} />}
      <div className="actions">
        <Button onClick={() => start(true)} disabled={counting}>
          {t("usage.again")}
        </Button>
        <p className="muted" role="status">
          {counting
            ? t("usage.counting", { count: seen ?? 0 })
            : usage && <Counted usage={usage} />}
        </p>
      </div>
      {usage && <Breakdown usage={usage} />}
    </>
  );
}

function Counted({ usage }: { usage: Usage }) {
  const { t, date } = useText();
  return t("usage.counted", { date: date(usage.counted_at), count: usage.files });
}

/** The disk: the storage, everything else on it, and what is free. */
function Disk({ usage }: { usage: Usage }) {
  const { t, bytes } = useText();
  const { free, total } = usage.disk;
  const rest = Math.max(0, total - free - usage.bytes);
  const pieces = [
    { id: "storage", size: usage.bytes, text: t("usage.storage") },
    { id: "rest", size: rest, text: t("usage.rest") },
    { id: "free", size: free, text: t("usage.free") },
  ];
  return (
    <section className="disk" aria-label={t("usage.disk")}>
      <p className="wrap">
        {t("usage.folder")} <code>{usage.storage}</code>
      </p>
      <div className="meter" aria-hidden="true">
        {pieces.map(({ id, size }) => (
          <span key={id} className={id} style={{ flexGrow: size }} />
        ))}
      </div>
      <dl className="legend">
        {pieces.map(({ id, size, text }) => (
          <div key={id}>
            <dt>
              <span className={`dot ${id}`} aria-hidden="true" /> {text}
            </dt>
            <dd>{bytes(size)}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

function Breakdown({ usage }: { usage: Usage }) {
  const { t, named, bytes } = useText();
  const asked = useAddress().query.get("collection") ?? "";
  const chosen = usage.collections.some((one) => one.name === asked) ? asked : "";
  const [shown, setShown] = useState(SHOWN);
  const trash = usage.parts.find((one) => one.part === "trash")?.bytes ?? 0;
  const largest = <T extends { bytes: number }>(list: T[]) =>
    list.filter((one) => one.bytes > 0).sort((one, other) => other.bytes - one.bytes);
  const projects = usage.projects.filter((one) => !chosen || one.collection === chosen);
  return (
    <>
      {usage.shared > 0 && <p>{t("usage.shared", { size: bytes(usage.shared) })}</p>}
      {usage.unread > 0 && <p className="note">{t("usage.unread", { count: usage.unread })}</p>}
      <Sizes
        title={t("usage.parts")}
        rows={largest(usage.parts).map(({ part, bytes: size }) => ({
          key: part,
          name: named("usage_part", part),
          note: part === "derived" && t("usage.derived"),
          bytes: size,
        }))}
      >
        {trash > 0 && (
          <details>
            <summary>{t("usage.trash")}</summary>
            <Command>{"maruvan trash empty"}</Command>
          </details>
        )}
      </Sizes>
      <Sizes
        title={t("usage.kinds")}
        rows={largest(usage.kinds).map(({ kind, bytes: size }) => ({
          key: kind,
          name: named("usage_kind", kind),
          bytes: size,
        }))}
      />
      {usage.collections.length > 1 && (
        <Sizes
          title={t("library.collections")}
          rows={usage.collections.map(({ name, bytes: size }) => ({
            key: name,
            name: (
              <Link
                href={`/storage?${new URLSearchParams({ collection: name })}`}
                aria-current={name === chosen ? "true" : undefined}
              >
                {name}
              </Link>
            ),
            bytes: size,
          }))}
        />
      )}
      <Sizes
        title={chosen ? t("usage.projects_of", { name: chosen }) : t("usage.projects")}
        rows={projects.slice(0, shown).map((one) => ({
          key: `${one.collection}/${one.name}`,
          name: one.listed ? (
            <Link href={`/projects/${one.project_id}`}>{one.title}</Link>
          ) : (
            one.title
          ),
          note: one.unfinished > 0 && t("usage.unfinished", { size: bytes(one.unfinished) }),
          bytes: one.bytes,
        }))}
      >
        {chosen && (
          <p>
            <Link href="/storage">{t("library.all")}</Link>
          </p>
        )}
        {projects.length > shown && (
          <Button onClick={() => setShown(shown + SHOWN)}>{t("action.more")}</Button>
        )}
      </Sizes>
    </>
  );
}

/** Names with their sizes, the largest first. The bars compare them with the largest. */
function Sizes({ title, rows, children }: { title: string; rows: Row[]; children?: ReactNode }) {
  const { t, bytes } = useText();
  const id = useId();
  const most = Math.max(1, ...rows.map((row) => row.bytes));
  return (
    <section aria-labelledby={id}>
      <h2 id={id}>{title}</h2>
      {rows.length === 0 ? (
        <p>{t("usage.nothing")}</p>
      ) : (
        <table className="sizes" aria-labelledby={id}>
          <colgroup>
            <col />
            <col className="size" />
          </colgroup>
          <thead className="unseen">
            <tr>
              <th scope="col">{t("usage.column_what")}</th>
              <th scope="col">{t("usage.column_size")}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.key}>
                <th scope="row">
                  {row.name}
                  {row.note && <span className="muted block">{row.note}</span>}
                  <span className="share" aria-hidden="true">
                    <span style={{ width: `${(100 * row.bytes) / most}%` }} />
                  </span>
                </th>
                <td className="number">{bytes(row.bytes)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {children}
    </section>
  );
}

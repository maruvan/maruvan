import { Fragment, type ReactNode, useState } from "react";
import { type Difference, useDiff, useDiffText, useReadAgain } from "../api/queries.ts";
import type { Capture, CaptureDiff, DiffCounts, DiffItem, DiffRun } from "../api/schema.ts";
import { Badge, Button, Loading, Problem } from "../components/basic.tsx";
import { Field } from "../components/filter.tsx";
import { useText } from "../i18n.ts";
import { Link, navigate, onlyQuery, useAddress, withQuery } from "../router.tsx";

/** In the order of the list. */
export const CHANGES = ["new", "changed", "gone", "returned", "missing"] as const;
const LOOKS: Record<Difference, string> = {
  new: "good",
  changed: "active",
  gone: "bad",
  returned: "good",
  missing: "warn",
};

const isDamaged = (capture: Capture) => capture.integrity?.valid === false;

/** The capture that comes before one, the first undamaged one if there is any. The list of a
 * project has the newest first. */
export function captureBefore(captures: Capture[], later: Capture): Capture | undefined {
  const earlier = captures.slice(captures.indexOf(later) + 1);
  return earlier.find((one) => !isDamaged(one)) ?? earlier[0];
}

/** Which two captures an address names. What is left out or cannot be is chosen here. */
function sidesOf(captures: Capture[], query: URLSearchParams): [Capture, Capture] | null {
  const byId = (name: string) =>
    captures.findIndex((one) => one.capture_id === query.get(name)) as number;
  const last = captures.length - 1;
  let to = byId("to");
  if (to < 0 || to === last) to = captures.findIndex((one) => !isDamaged(one));
  const later = captures[to < 0 || to === last ? 0 : to];
  if (!later) return null;
  const from = byId("from");
  const earlier = from > captures.indexOf(later) ? captures[from] : captureBefore(captures, later);
  return earlier ? [earlier, later] : null;
}

/** What is new, changed and gone between two captures (FR-DIFF-01…03, AC-27), the same lists as
 * those of `maruvan captures diff`. */
export function Changes({ captures }: { captures: Capture[] }) {
  const { t, date } = useText();
  const { query } = useAddress();
  const sides = sidesOf(captures, query);
  if (!sides) return <p>{t("changes.one")}</p>;
  const [earlier, later] = sides;
  const when = (one: Capture) => (one.finished_at ? date(one.finished_at) : one.capture_id);
  const place = captures.indexOf(later);
  const choose = (from: string, to: string) => navigate(withQuery({ from, to }));
  return (
    <div className="changes">
      <div className="row">
        <Field label={t("changes.from")} className="inline">
          {(id) => (
            <select
              id={id}
              value={earlier.capture_id}
              onChange={(event) => choose(event.target.value, later.capture_id)}
            >
              {captures.slice(place + 1).map((one) => (
                <option key={one.capture_id} value={one.capture_id}>
                  {when(one)}
                </option>
              ))}
            </select>
          )}
        </Field>
        <Field label={t("changes.to")} className="inline">
          {(id) => (
            <select
              id={id}
              value={later.capture_id}
              onChange={(event) => choose(earlier.capture_id, event.target.value)}
            >
              {captures.slice(0, -1).map((one) => (
                <option key={one.capture_id} value={one.capture_id}>
                  {when(one)}
                </option>
              ))}
            </select>
          )}
        </Field>
      </div>
      <Compared captures={captures} earlier={earlier.capture_id} later={later.capture_id} />
    </div>
  );
}

function Compared({
  captures,
  earlier,
  later,
}: {
  captures: Capture[];
  earlier: string;
  later: string;
}) {
  const { t, number } = useText();
  const { query } = useAddress();
  const change = CHANGES.find((one) => one === query.get("change")) ?? null;
  const kind = query.get("kind");
  const list = useDiff(earlier, later, change, kind);
  const first = list.data?.pages[0];
  // a capture was deleted or imported between two pages
  const old = useReadAgain(list, "diff", "captures_changed");
  if (list.isPending) return <p role="status">{t("changes.comparing")}</p>;
  if (!first) return <Problem error={list.error} />;
  const items = list.data?.pages.flatMap((page) => page.items) ?? [];
  const any = CHANGES.some((one) => first.counts[one] > 0);
  const missing = first.counts.missing > 0 && (change === null || change === "missing");
  return (
    <div aria-busy={list.isPlaceholderData}>
      {first.later.status === "partial" ? (
        <p className="note">{t("changes.partial")}</p>
      ) : (
        !first.later.checked && <p className="note">{t("changes.unchecked")}</p>
      )}
      {first.damaged > 0 && (
        <p className="note bad">{t("changes.damaged", { count: first.damaged })}</p>
      )}
      {any && <Filters found={first} change={change} kind={kind} />}
      <p role="status">
        {first.total > 0
          ? t("changes.found", { count: first.total })
          : t(any ? "changes.none_chosen" : "changes.none")}
      </p>
      {missing && <p className="note">{t("changes.missing_text")}</p>}
      <ol className="results">
        {items.map((item) => (
          <Item
            key={`${item.kind} ${item.native_id}`}
            item={item}
            captures={captures}
            earlier={earlier}
            later={later}
          />
        ))}
      </ol>
      {list.isFetchNextPageError && !old && <Problem error={list.error} />}
      {list.hasNextPage && (
        <Button disabled={list.isFetching} onClick={() => void list.fetchNextPage()}>
          {t("action.more")}{" "}
          <span className="muted">
            {t("search.shown", { shown: number(items.length), total: number(first.total) })}
          </span>
        </Button>
      )}
    </div>
  );
}

const sumOf = (counts: DiffCounts) => CHANGES.reduce((sum, one) => sum + counts[one], 0);
const NOTHING: DiffCounts = { new: 0, changed: 0, gone: 0, returned: 0, missing: 0 };

/** Each filter shows how many objects it would leave with the other one as it is. */
function Filters({
  found,
  change,
  kind,
}: {
  found: CaptureDiff;
  change: Difference | null;
  kind: string | null;
}) {
  const { t, named, number } = useText();
  const counts = kind ? (found.kinds[kind] ?? NOTHING) : found.counts;
  const kinds = Object.entries(found.kinds);
  const choices = [null, ...CHANGES.filter((one) => found.counts[one] > 0 || one === change)];
  return (
    <div className="row">
      <nav className="chips" aria-label={t("changes.show")}>
        {choices.map((one) => (
          <Link
            key={one ?? "all"}
            href={withQuery({ change: one })}
            aria-current={one === change ? "true" : undefined}
          >
            {one ? named("change", one) : t("changes.all")}{" "}
            <span className="muted">{number(one ? counts[one] : sumOf(counts))}</span>
          </Link>
        ))}
      </nav>
      {(kinds.length > 1 || kind) && (
        <Field label={t("changes.kind")} className="inline">
          {(id) => (
            <select
              id={id}
              value={kind ?? ""}
              onChange={(event) => navigate(withQuery({ kind: event.target.value || null }))}
            >
              <option value="">{t("changes.kind_any")}</option>
              {kinds.map(([name, of]) => (
                <option key={name} value={name}>
                  {`${named("kind", name)}: ${number(change ? of[change] : sumOf(of))}`}
                </option>
              ))}
              {kind && !found.kinds[kind] && <option value={kind}>{named("kind", kind)}</option>}
            </select>
          )}
        </Field>
      )}
    </div>
  );
}

/** One object: what it is, what differs, and both versions of it. */
function Item({
  item,
  captures,
  earlier,
  later,
}: {
  item: DiffItem;
  captures: Capture[];
  earlier: string;
  later: string;
}) {
  const { t, named, date } = useText();
  const { before, after } = item;
  const newest = after ?? before;
  const kind = named("kind", item.kind);
  const title = item.title ?? item.snippet ?? kind;
  const where = item.url ?? item.native_id;
  const version = (side: NonNullable<typeof before>, children: ReactNode, label?: string) => (
    <Link
      href={onlyQuery({ capture: side.capture_id, item: side.entity_id })}
      aria-label={label && `${label}: ${title}`}
    >
      {children}
    </Link>
  );
  const labelOf = (name: "before" | "after", side: NonNullable<typeof before>) => {
    // the version may be from a capture before the compared one, which did not save it again
    const capture = captures.find((one) => one.capture_id === side.capture_id);
    const day = capture?.finished_at;
    return `${t(`changes.${name}`)}${day ? `, ${date(day)}` : ""}`;
  };
  const both = before && after;
  return (
    <li>
      <h2>
        <Badge kind={LOOKS[item.change]}>{named("change", item.change)}</Badge>{" "}
        {newest ? version(newest, title) : title}
      </h2>
      <p className="muted facts">
        {title !== kind && <span>{kind}</span>}
        {item.created_at && (
          <span>
            <time dateTime={item.created_at}>{date(item.created_at)}</time>
          </span>
        )}
        {where !== title && <span className="address">{where}</span>}
      </p>
      <What item={item} earlier={earlier} later={later} />
      {both && (
        <p className="facts">
          {(
            [
              ["before", before],
              ["after", after],
            ] as const
          ).map(([name, side]) => (
            <span key={name}>{version(side, labelOf(name, side), labelOf(name, side))}</span>
          ))}
        </p>
      )}
    </li>
  );
}

function What({ item, earlier, later }: { item: DiffItem; earlier: string; later: string }) {
  const { t, bytes } = useText();
  const { before, after, fields, attachments } = item;
  const size = (side: typeof before) => side?.file?.size ?? null;
  const [was, is] = [size(before), size(after)];
  const names = (list: { title: string | null; native_id: string }[]) =>
    list.map((one) => one.title ?? one.native_id).join(", ");
  return (
    <>
      {fields.includes("title") && (
        <p>
          {before?.title
            ? t("changes.title_was", { title: before.title })
            : t("changes.title_none")}
        </p>
      )}
      {fields.includes("content") && (
        <p>
          {was !== null && is !== null && was !== is
            ? t("changes.content_size", { before: bytes(was), after: bytes(is) })
            : t("changes.content")}
        </p>
      )}
      {attachments && attachments.added.length > 0 && (
        <p>{t("changes.added", { names: names(attachments.added) })}</p>
      )}
      {attachments && attachments.removed.length > 0 && (
        <p>{t("changes.removed", { names: names(attachments.removed) })}</p>
      )}
      {fields.includes("text") && <Words item={item} earlier={earlier} later={later} />}
    </>
  );
}

/** Where the text differs. The list has the beginning; the rest comes with a click. */
function Words({ item, earlier, later }: { item: DiffItem; earlier: string; later: string }) {
  const { t } = useText();
  const [all, setAll] = useState(false);
  const whole = useDiffText(earlier, later, item, all);
  const shown = whole.data ?? item;
  return (
    <div className="words-changed">
      {shown.places.map((place, n) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: a text does not change
        <Place key={n} runs={place} />
      ))}
      {item.cut && !all && (
        <Button kind="quiet" onClick={() => setAll(true)}>
          {t("changes.whole")}
        </Button>
      )}
      {all && whole.isPending && <Loading />}
      {whole.isError && <Problem error={whole.error} />}
      {whole.data?.cut && <p className="muted">{t("changes.cut")}</p>}
    </div>
  );
}

function Place({ runs }: { runs: DiffRun[] }) {
  return (
    <p>
      {runs.map((run, n) => {
        const key = `${n} ${run.op}`;
        if (run.op === "same") return <span key={key}>{run.text}</span>;
        // the space after the last word is not a part of what changed
        const words = run.text.trimEnd();
        const Mark = run.op === "removed" ? "del" : "ins";
        return (
          <Fragment key={key}>
            <Mark>{words}</Mark>
            {run.text.slice(words.length)}
          </Fragment>
        );
      })}
    </p>
  );
}

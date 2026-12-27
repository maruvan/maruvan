import { useObjects, useReadAgain, useStateCounts } from "../api/queries.ts";
import type { StateItem } from "../api/schema.ts";
import { Badge, Button, Loading, Problem } from "../components/basic.tsx";
import { LOOKS } from "../components/differences.tsx";
import { ToVersion } from "../components/versions.tsx";
import { localDay } from "../format.ts";
import { useText } from "../i18n.ts";
import { Link, onlyQuery, useAddress, withQuery } from "../router.tsx";

const AWAY = ["gone", "missing"] as const;
type Away = (typeof AWAY)[number];

/** Which list of what is not there any more an address names. */
export const awayOf = (query: URLSearchParams): Away | null =>
  AWAY.find((one) => one === query.get("state")) ?? null;

/** How much the source did not have any more at the time of a capture, which does not show it. */
export function GoneLinks({ capture }: { capture: string }) {
  const { t, number } = useText();
  const counts = useStateCounts(capture).data?.counts;
  return AWAY.map(
    (one) =>
      counts &&
      counts[one] > 0 && (
        <Link key={one} href={onlyQuery({ capture, state: one })}>
          {t(`gone.link_${one}`, { count: counts[one], shown: number(counts[one]) })}
        </Link>
      ),
  );
}

/** What the source did not have any more at the time of a capture (FR-VER-06, FR-VIEW-24), each
 * with its last saved version. */
export function Gone({ capture, state }: { capture: string; state: Away }) {
  const { t, named, number } = useText();
  const { query } = useAddress();
  const kind = query.get("kind");
  const list = useObjects(capture, state, kind);
  const old = useReadAgain(list, "state", "captures_changed");
  const first = list.data?.pages[0];
  const items = list.data?.pages.flatMap((page) => page.items) ?? [];
  const kinds = Object.entries(first?.kinds ?? {}).filter(([, counts]) => counts[state] > 0);
  return (
    <section className="gone" aria-busy={list.isPlaceholderData}>
      <p>
        <Link href={onlyQuery({ capture })}>{t("gone.back")}</Link>
      </p>
      <h2>{t(`gone.title_${state}`)}</h2>
      <p className="muted">{t(`gone.text_${state}`)}</p>
      {list.isPending && <Loading />}
      {!first && list.isError && <Problem error={list.error} />}
      {first && first.damaged > 0 && (
        <p className="note bad">{t("changes.damaged", { count: first.damaged })}</p>
      )}
      {first && (kinds.length > 1 || kind) && (
        <nav className="chips" aria-label={t("changes.kind")}>
          {[null, ...kinds.map(([name]) => name)].map((one) => (
            <Link
              key={one ?? "all"}
              href={withQuery({ kind: one })}
              aria-current={one === kind ? "true" : undefined}
            >
              {one ? named("kind", one) : t("changes.kind_any")}{" "}
              <span className="muted">
                {number((one ? first.kinds[one] : first.counts)?.[state] ?? 0)}
              </span>
            </Link>
          ))}
        </nav>
      )}
      {first && first.total === 0 && <p role="status">{t("gone.none")}</p>}
      <ol className="results">
        {items.map((item) => (
          <Item key={`${item.kind} ${item.native_id}`} item={item} />
        ))}
      </ol>
      {list.isFetchNextPageError && !old && <Problem error={list.error} />}
      {first && list.hasNextPage && (
        <Button disabled={list.isFetching} onClick={() => void list.fetchNextPage()}>
          {t("action.more")}{" "}
          <span className="muted">
            {t("search.shown", { shown: number(items.length), total: number(first.total) })}
          </span>
        </Button>
      )}
    </section>
  );
}

function Item({ item }: { item: StateItem }) {
  const { t, named, date, day } = useText();
  const { version, state, deleted_detected_at: gone } = item;
  const kind = named("kind", item.kind);
  const title = item.title ?? item.snippet ?? kind;
  const where = item.url ?? item.native_id;
  return (
    <li>
      <h3>
        <Badge kind={LOOKS[state === "there" ? "seen" : state]}>
          {gone
            ? t("versions.gone", { date: day(localDay(gone)) })
            : named("change", state === "there" ? "seen" : state)}
        </Badge>{" "}
        {version ? <ToVersion version={version}>{title}</ToVersion> : title}
      </h3>
      <p className="muted facts">
        {title !== kind && <span>{kind}</span>}
        {item.created_at && (
          <span>
            <time dateTime={item.created_at}>{date(item.created_at)}</time>
          </span>
        )}
        {where !== title && <span className="address">{where}</span>}
        {!version && <span>{t("gone.unsaved")}</span>}
        {version && !version.available && (
          <span>{t("versions.away", { capture: version.capture_id })}</span>
        )}
      </p>
    </li>
  );
}

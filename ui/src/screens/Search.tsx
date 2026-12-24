import { useQueryClient } from "@tanstack/react-query";
import { type FormEvent, type ReactNode, useEffect, useState } from "react";
import { failureOf } from "../api/client.ts";
import { type SearchWords, usePending, useSearch } from "../api/queries.ts";
import type { SearchFacets, SearchPage, SearchResult } from "../api/schema.ts";
import { Button, Loading, Problem, Title } from "../components/basic.tsx";
import { Runs } from "../components/document.tsx";
import { DayField, Field } from "../components/filter.tsx";
import { useDraft } from "../draft.ts";
import { useText } from "../i18n.ts";
import { Link, navigate, useAddress, withQuery } from "../router.tsx";

type Facet = keyof SearchFacets;
type Value = SearchFacets[Facet]["values"][number];

const FACETS: readonly Facet[] = [
  "kind",
  "type",
  "collection",
  "project",
  "platform",
  "author",
  "year",
];
const FILTERS = [
  "collection",
  "project",
  "kind",
  "platform",
  "type",
  "author",
  "since",
  "until",
] as const;
const ORDERS = ["relevance", "newest", "oldest"] as const;
/** As many values of a facet are there before somebody asks for more. */
const FIRST = 6;

/** The narrow screen has the facets closed above the results, not a screen of them. */
const roomy = () => matchMedia("(min-width: 46rem)").matches;

function wordsOf(query: URLSearchParams): SearchWords {
  const given: Record<string, string> = { q: query.get("q") ?? "" };
  for (const name of [...FILTERS, "sort"]) {
    const value = query.get(name);
    if (value) given[name] = value;
  }
  return given as unknown as SearchWords;
}

/** The search in everything that is saved (FR-SRCH-02, FR-SRCH-04, FR-SRCH-05). What is asked
 * is in the address, so "back" from a result finds it again. */
export function Search() {
  const { t } = useText();
  const { query } = useAddress();
  const words = wordsOf(query);
  const [draft, setDraft] = useDraft(words.q);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    navigate(withQuery({ q: draft.trim() || null }));
  };
  return (
    <>
      <Title tab={words.q ? `${words.q} · ${t("search.title")}` : t("search.title")}>
        {t("search.title")}
      </Title>
      <search>
        <form className="link" onSubmit={submit}>
          <label htmlFor="words">{t("search.words")}</label>
          <input
            id="words"
            type="search"
            autoComplete="off"
            aria-describedby="syntax"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
          />
          <Button type="submit" kind="main">
            {t("search.submit")}
          </Button>
        </form>
      </search>
      <p id="syntax" className="muted syntax">
        {t("search.syntax")}
      </p>
      {words.q ? <Found words={words} /> : <p>{t("search.empty")}</p>}
    </>
  );
}

function Found({ words }: { words: SearchWords }) {
  const { t, number } = useText();
  const client = useQueryClient();
  const list = useSearch(words);
  const coming = usePending();
  const first = list.data?.pages[0];
  const changed = list.isFetchNextPageError && failureOf(list.error).code === "search_changed";
  useEffect(() => {
    // a capture came in between two pages: the ones on the screen are read again, and the next
    // one follows them
    if (changed) void client.invalidateQueries({ queryKey: ["search"] });
  }, [changed, client]);
  if (list.isPending) return <Loading />;
  if (!first) {
    const { code, message } = failureOf(list.error);
    if (code !== "usage") return <Problem error={list.error} />;
    return (
      <div className="note bad" role="alert">
        <strong>{t("search.invalid")}</strong>
        <p>{t("search.invalid_action")}</p>
        <details>
          <summary>{t("action.details")}</summary>
          <p className="wrap" lang="en">
            {message}
          </p>
        </details>
      </div>
    );
  }
  const pending = coming ?? { captures: first.pending, documents: first.unread_documents };
  const results = list.data?.pages.flatMap((page) => page.results) ?? [];
  const narrowed = FILTERS.some((name) => words[name]);
  return (
    <div className="library">
      {first.facets && <Facets facets={first.facets} words={words} narrowed={narrowed} />}
      <div aria-busy={list.isPlaceholderData}>
        <div className="row spread">
          <p role="status">
            {first.total > 0
              ? t("search.found", { count: first.total })
              : t(narrowed ? "search.none_narrowed" : "search.none")}
          </p>
          {first.total > 1 && <Order words={words} />}
        </div>
        {pending.captures > 0 && (
          <p className="note" role="status">
            {t("search.pending", { count: pending.captures })}
          </p>
        )}
        {pending.documents > 0 && (
          <p className="note" role="status">
            {t("search.unread", { count: pending.documents })}
          </p>
        )}
        <ol className="results">
          {results.map((one) => (
            <Result key={`${one.capture_id} ${one.entity_id}`} result={one} />
          ))}
        </ol>
        {list.isFetchNextPageError && !changed && <Problem error={list.error} />}
        {list.hasNextPage && (
          <Button disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
            {t("action.more")}{" "}
            <span className="muted">
              {t("search.shown", { shown: number(results.length), total: number(first.total) })}
            </span>
          </Button>
        )}
      </div>
    </div>
  );
}

function Order({ words }: { words: SearchWords }) {
  const { t } = useText();
  return (
    <Field label={t("search.order")} className="inline">
      {(id) => (
        <select
          id={id}
          value={words.sort ?? "relevance"}
          onChange={(event) => {
            const sort = event.target.value;
            navigate(withQuery({ sort: sort === "relevance" ? null : sort }));
          }}
        >
          {ORDERS.map((one) => (
            <option key={one} value={one}>
              {t(`search.order_${one}`)}
            </option>
          ))}
        </select>
      )}
    </Field>
  );
}

// --- one result ---------------------------------------------------------------------------

function Result({ result }: { result: SearchResult }) {
  const { t, named, date, number } = useText();
  const kind = result.type ? named("file_type", result.type) : named("kind", result.kind);
  const about: ReactNode[] = [
    result.title_runs.length > 0 && kind,
    result.author,
    result.created_at && (
      <time key="date" dateTime={result.created_at}>
        {date(result.created_at)}
      </time>
    ),
    result.page && t("search.page", { page: number(result.page) }),
    result.captures > 1 && t("search.captures", { count: result.captures }),
  ].filter(Boolean);
  const title = result.title_runs.length > 0 ? <Runs runs={result.title_runs} /> : kind;
  const place = new URLSearchParams({ capture: result.capture_id, item: result.entity_id });
  if (result.page) place.set("page", String(result.page));
  return (
    <li>
      <h2>
        {result.project_id ? (
          <Link href={`/projects/${result.project_id}?${place}`}>{title}</Link>
        ) : (
          title
        )}
      </h2>
      <p className="muted facts">
        {result.project_id ? (
          <Link href={`/projects/${result.project_id}`}>{result.project_title}</Link>
        ) : (
          result.project_title
        )}
        {about.map((one, place) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: the facts of a result do not change
          <span key={place}>{one}</span>
        ))}
      </p>
      {result.runs.length > 0 && (
        <p>
          <Runs runs={result.runs} />
        </p>
      )}
      {result.url && <p className="muted wrap address">{result.url}</p>}
    </li>
  );
}

// --- what narrows the search --------------------------------------------------------------

function Facets({
  facets,
  words,
  narrowed,
}: {
  facets: NonNullable<SearchPage["facets"]>;
  words: SearchWords;
  narrowed: boolean;
}) {
  const { t } = useText();
  const [open, setOpen] = useState(roomy);
  const none = Object.fromEntries(FILTERS.map((name) => [name, null]));
  return (
    <details className="facets" open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>{t("search.narrow")}</summary>
      {narrowed && (
        <p>
          <Link href={withQuery(none)}>{t("search.all")}</Link>
        </p>
      )}
      {FACETS.map((name) => (
        <Values key={name} name={name} facet={facets[name]} words={words} />
      ))}
      <fieldset>
        <legend>{t("search.period")}</legend>
        <DayField
          label={t("search.since")}
          value={words.since}
          from={null}
          to={words.until ?? null}
          onChange={(day) => navigate(withQuery({ since: day }))}
        />
        <DayField
          label={t("search.until")}
          value={words.until}
          from={words.since ?? null}
          to={null}
          onChange={(day) => navigate(withQuery({ until: day }))}
        />
      </fieldset>
    </details>
  );
}

const yearOf = (value: string) => ({ since: `${value}-01-01`, until: `${value}-12-31` });

/** What a value of a facet changes in the address; the same value again takes it out. */
function changeOf(name: Facet, value: string, chosen: boolean): Record<string, string | null> {
  if (name === "year") return chosen ? { since: null, until: null } : yearOf(value);
  // a project is in one collection
  const more = name === "collection" ? { project: null } : {};
  return { ...more, [name]: chosen ? null : value };
}

function Values({
  name,
  facet,
  words,
}: {
  name: Facet;
  facet: SearchFacets[Facet];
  words: SearchWords;
}) {
  const { t, named, number } = useText();
  const [all, setAll] = useState(false);
  const isChosen = ({ value }: Value) =>
    name === "year"
      ? words.since === yearOf(value).since && words.until === yearOf(value).until
      : words[name] === value;
  const chosen = facet.values.some(isChosen);
  // one value for everything says nothing
  if (facet.values.length < 2 && !chosen) return null;
  const labels: Partial<Record<Facet, string>> = {
    kind: "kind",
    type: "file_type",
    platform: "platform",
  };
  const label = ({ value, title }: Value) => title ?? named(labels[name] ?? "", value);
  const first = facet.values.slice(0, FIRST);
  const shown = all ? facet.values : [...first, ...facet.values.slice(FIRST).filter(isChosen)];
  const rest = facet.total - facet.values.length;
  return (
    <section>
      <h2>{t(`search.facet_${name}`)}</h2>
      <ul>
        {shown.map((one) => (
          <li key={one.value || one.title}>
            <Link
              href={withQuery(changeOf(name, one.value, isChosen(one)))}
              aria-current={isChosen(one) ? "true" : undefined}
            >
              {label(one)} <span className="muted">{number(one.count)}</span>
            </Link>
          </li>
        ))}
      </ul>
      {facet.values.length > shown.length && (
        <Button kind="quiet" onClick={() => setAll(true)}>
          {t("search.facet_all", { count: facet.values.length })}
        </Button>
      )}
      {all && rest > 0 && <p className="muted">{t("search.facet_rest", { count: rest })}</p>}
    </section>
  );
}

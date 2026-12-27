import { keepPreviousData, useInfiniteQuery, useQuery } from "@tanstack/react-query";
import {
  createContext,
  type MouseEvent,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
} from "react";
import { call, failureOf } from "../api/client.ts";
import type {
  FileOwner,
  PostComment,
  PostDetail,
  PostEntry,
  PostsAbout,
  PostTerm,
  PostTitle,
} from "../api/schema.ts";
import { Badge, Button, CopyButton, Loading, Problem } from "../components/basic.tsx";
import { Runs, SavedDocument } from "../components/document.tsx";
import { DayField, Field, PickField, WordsField } from "../components/filter.tsx";
import { type RowProps, type Rows, Stream } from "../components/stream.tsx";
import { ChangeMarks, Versions } from "../components/versions.tsx";
import { useText } from "../i18n.ts";
import { cameBy, Link, navigate, remember, useAddress, withQuery } from "../router.tsx";
import { Library } from "./Files.tsx";

const PAGE = 30;
const COMMENTS = 50;
/** Deeper answers stand where these do. */
const DEEPEST = 6;
const TERMS = ["category", "tag", "author"] as const;
const FILTER = {
  q: null,
  category: null,
  tag: null,
  author: null,
  since: null,
  until: null,
  order: null,
};
/** What an address says about one post, or about the place in a list. */
const PLACE = { item: null, at: null };
/** What it says about the media library. */
const SHELF = { type: null, sort: null, reverse: null, show: null };

type Kind = PostEntry["kind"];
type Part = "posts" | "pages" | "media";
type Term = (typeof TERMS)[number];
type Filter = Partial<Record<"q" | Term | "since" | "until", string>>;

const PART_OF: Record<Kind | "media", Part> = { post: "posts", page: "pages", media: "media" };

const Capture = createContext("");

/** The address of a post, a page, a comment or a medium: it stays (FR-VIEW-05). */
const hrefOf = (capture: string, item: string) =>
  withQuery({ ...FILTER, ...PLACE, ...SHELF, tab: null, part: null, capture, item });
/** The same with the filter, which says what comes before and after the post. */
const inList = (capture: string, item: string) =>
  withQuery({ ...PLACE, tab: null, part: null, capture, item });
const partHref = (part: Part) =>
  withQuery({ ...FILTER, ...PLACE, ...SHELF, part: part === "posts" ? null : part });

/** The posts, the pages and the media of a site from its CMS (FR-VIEW-40, FR-VIEW-41,
 * FR-VIEW-43, ADR-0043). What is open is in the address. */
export function Posts({ capture }: { capture: string }) {
  const { t } = useText();
  const about = useQuery({
    queryKey: ["posts", capture, "about"],
    queryFn: () => call("posts", { path: { capture_id: capture } }),
  });
  if (about.isPending) return <p role="status">{t("project.opening")}</p>;
  if (about.isError) return <Problem error={about.error} />;
  return (
    <Capture value={capture}>
      <Site key={capture} about={about.data} />
    </Capture>
  );
}

function filterOf(address: string): Filter {
  const query = new URLSearchParams(address);
  return Object.fromEntries(
    ["q", ...TERMS, "since", "until"].flatMap((name) => {
      const value = query.get(name);
      return value ? [[name, value]] : [];
    }),
  );
}

function Site({ about }: { about: PostsAbout }) {
  const { t } = useText();
  const capture = useContext(Capture);
  const { query } = useAddress();
  const address = query.toString();
  const filter = useMemo(() => filterOf(address), [address]);
  const oldest = query.get("order") === "oldest";
  const item = query.get("item");
  const asked = query.get("part");
  const library = asked === "media";
  const open = useQuery({
    queryKey: ["posts", capture, "item", item, filter, oldest],
    queryFn: async () => {
      const path = { capture_id: capture };
      const place = await call("post_place", { path, query: { item: item ?? "" } });
      if (place.kind === "media") return { place, post: null };
      const post = await call("post_item", {
        path,
        query: { ...filter, oldest, item: place.item },
      });
      return { place, post };
    },
    enabled: item !== null && !library,
    retry: false,
    placeholderData: keepPreviousData,
  });
  const found = item !== null && !library ? open.data : undefined;
  const medium = found?.place.kind === "media" && !open.isPlaceholderData;
  useEffect(() => {
    // the address of a medium is one of the library, which knows its order and its neighbors
    if (medium) navigate(withQuery({ ...FILTER, part: "media" }), { replace: true });
  }, [medium]);
  const usual = about.posts > 0 || about.pages === 0 ? "posts" : "pages";
  const listed: Part = asked === "pages" || asked === "posts" ? asked : usual;
  const part = library ? "media" : found ? PART_OF[found.place.kind] : listed;
  const postAddress = useCallback((post: FileOwner) => hrefOf(capture, post.id), [capture]);
  return (
    <div className="site">
      <Parts about={about} part={part} />
      {library ? (
        <Library capture={capture} postAddress={postAddress} />
      ) : item === null ? (
        <>
          {part === "posts" ? (
            <PostFilter about={about} filter={filter} oldest={oldest} />
          ) : (
            <search className="filter">
              <WordsField label={t("posts.search_pages")} value={filter.q} apply={searchFor} />
            </search>
          )}
          <List
            kind={part === "posts" ? "post" : "page"}
            filter={filter}
            oldest={oldest}
            at={Number(query.get("at") ?? 0) || 0}
          />
        </>
      ) : open.isError ? (
        failureOf(open.error).code === "not_found" ? (
          <p className="note">
            {t("posts.not_here")} <Link href={partHref(usual)}>{t("posts.back")}</Link>
          </p>
        ) : (
          <Problem error={open.error} />
        )
      ) : found?.post ? (
        <OnePost key={found.post.id} post={found.post} comment={found.place.comment} />
      ) : (
        <Loading />
      )}
    </div>
  );
}

function Parts({ about, part }: { about: PostsAbout; part: Part }) {
  const { t, number } = useText();
  const parts = (["posts", "pages", "media"] as const).filter(
    (one) => about[one] > 0 || one === part,
  );
  if (parts.length < 2) return null;
  return (
    <nav aria-label={t("posts.parts")} className="parts across">
      {parts.map((one) => (
        <Link key={one} href={partHref(one)} aria-current={one === part ? "page" : undefined}>
          {t(`posts.${one}`)} <span className="muted">{number(about[one])}</span>
        </Link>
      ))}
    </nav>
  );
}

// --- the list -----------------------------------------------------------------------------

/** A search is not a step of its own in the history for every word. */
const searchFor = (words: string | null) =>
  navigate(withQuery({ ...PLACE, q: words }), {
    replace: new URLSearchParams(location.search).has("q"),
  });

function PostFilter({
  about,
  filter,
  oldest,
}: {
  about: PostsAbout;
  filter: Filter;
  oldest: boolean;
}) {
  const { t, number } = useText();
  const capture = useContext(Capture);
  const change = (changes: Record<string, string | null>) =>
    navigate(withQuery({ ...PLACE, ...changes }));
  const load = async (kind: Term, q: string | null, chosen: string | null) => {
    const found = await call("post_terms", {
      path: { capture_id: capture },
      query: { kind, q, chosen },
    });
    const choice = ({ id, name, posts, depth }: (typeof found.terms)[number]) => ({
      id,
      name,
      depth,
      note: number(posts),
    });
    return {
      total: found.total,
      choices: found.terms.map(choice),
      chosen: found.chosen && choice(found.chosen),
    };
  };
  return (
    <search className="filter">
      <WordsField label={t("posts.search")} value={filter.q} apply={searchFor} />
      {TERMS.filter((kind) => (about.terms[kind] ?? 0) > 0 || filter[kind]).map((kind) => (
        <PickField
          key={kind}
          id={["posts", capture, "terms", kind]}
          label={t(`posts.${kind}`)}
          any={t(`posts.${kind}_any`)}
          value={filter[kind] ?? null}
          load={(words, chosen) => load(kind, words, chosen)}
          onChange={(id) => change({ [kind]: id })}
        />
      ))}
      {(["since", "until"] as const).map((name) => (
        <DayField
          key={name}
          label={t(`feed.${name}`)}
          value={filter[name]}
          from={about.first_day}
          to={about.last_day}
          onChange={(day) => change({ [name]: day })}
        />
      ))}
      <Field label={t("feed.order")}>
        {(id) => (
          <select
            id={id}
            value={oldest ? "oldest" : "newest"}
            onChange={(event) =>
              change({ order: event.target.value === "oldest" ? "oldest" : null })
            }
          >
            <option value="newest">{t("feed.newest")}</option>
            <option value="oldest">{t("feed.oldest")}</option>
          </select>
        )}
      </Field>
      {Object.keys(filter).length > 0 && (
        <Button kind="quiet" onClick={() => change({ ...FILTER, order: oldest ? "oldest" : null })}>
          {t("feed.clear")}
        </Button>
      )}
    </search>
  );
}

const keyOf = (one: PostEntry) => one.id;

function List({
  kind,
  filter,
  oldest,
  at,
}: {
  kind: Kind;
  filter: Filter;
  oldest: boolean;
  at: number;
}) {
  const { t, number, counted } = useText();
  const capture = useContext(Capture);
  const load = useCallback(
    async (offset: number, limit: number): Promise<Rows<PostEntry>> => {
      const page = await call("post_list", {
        path: { capture_id: capture },
        query: {
          ...(kind === "post" ? filter : { q: filter.q ?? null }),
          kind,
          oldest,
          offset,
          limit,
        },
      });
      return { total: page.total, offset: page.offset, rows: page.posts };
    },
    [capture, kind, filter, oldest],
  );
  const row = useCallback(
    (one: PostEntry, props: RowProps, index: number) => (
      <Entry key={one.id} post={one} props={props} index={index} />
    ),
    [],
  );
  const filtered = Object.keys(filter).length > 0;
  return (
    <Stream<PostEntry>
      key={JSON.stringify([kind, filter, oldest, at])}
      id={["posts", capture, "list", kind, filter, oldest]}
      load={load}
      size={PAGE}
      start={at}
      target={at > 0 ? at : null}
      row={row}
      rowKey={keyOf}
      className="stream entries"
      role="feed"
      aria-label={t(kind === "post" ? "posts.posts" : "posts.pages")}
      empty={<p>{t(filtered ? "posts.none_found" : "posts.none")}</p>}
      bar={(_, __, total) => (
        <p className="muted" role="status">
          {filtered
            ? t("files.found_count", { count: total, shown: number(total) })
            : counted(kind, total)}
        </p>
      )}
    />
  );
}

/** A click that opens the post here, and not a new tab. */
const isPlain = (event: MouseEvent) =>
  event.button === 0 && !(event.metaKey || event.ctrlKey || event.shiftKey || event.altKey);

function Entry({ post, props, index }: { post: PostEntry; props: RowProps; index: number }) {
  const { t, counted } = useText();
  const capture = useContext(Capture);
  const name = useId();
  const href = inList(capture, post.id);
  const follow = (event: MouseEvent) => {
    if (!isPlain(event)) return;
    event.preventDefault();
    remember(withQuery({ at: String(index) })); // "back" returns to this place of the list
    navigate(href);
  };
  const page = post.kind === "page";
  return (
    <article
      {...props}
      tabIndex={-1}
      aria-labelledby={name}
      className="entry"
      data-depth={page && post.path.length === 0 ? Math.min(post.depth, DEEPEST) : 0}
    >
      <div>
        <h3 id={name}>
          <a href={href} onClick={follow}>
            {post.title ? <Runs runs={post.title_runs} /> : t("posts.untitled")}
          </a>
        </h3>
        {post.path.length > 0 && (
          <p className="muted">{post.path.map((one) => one.title ?? "…").join(" / ")}</p>
        )}
        {!page && <About post={post} />}
        <ChangeMarks objects={post.objects} />
        {post.protected && <Badge kind="warn">{t("posts.protected")}</Badge>}
        {post.summary.length > 0 && (
          <p>
            <Runs runs={post.summary} />
          </p>
        )}
        {post.comments > 0 && <p className="muted">{counted("comment", post.comments)}</p>}
      </div>
      {post.picture && <img src={post.picture.url} alt="" loading="lazy" decoding="async" />}
    </article>
  );
}

/** When a post was written, who wrote it and what it is filed under. */
function About({ post, edited = null }: { post: PostEntry; edited?: string | null }) {
  const { t, date } = useText();
  // on a page of a site, the names are no filter: only posts are filtered by them
  const filed = (kind: Term, terms: PostTerm[]) =>
    terms.map((term) =>
      post.kind === "page" ? (
        <span key={term.id}>{term.name}</span>
      ) : (
        <Link key={term.id} href={withQuery({ ...FILTER, ...PLACE, part: null, [kind]: term.id })}>
          {term.name}
        </Link>
      ),
    );
  const rows: [string, ReactNode[]][] = [
    [t("posts.author"), post.author ? filed("author", [post.author]) : []],
    [t("posts.categories"), filed("category", post.categories)],
    [t("posts.tags"), filed("tag", post.tags)],
  ];
  return (
    <div className="about muted">
      <span>
        {post.created_at ? (
          <time dateTime={post.created_at}>{date(post.created_at)}</time>
        ) : (
          t("feed.no_date")
        )}
      </span>
      {edited && edited !== post.created_at && (
        <span>{t("posts.edited", { date: date(edited) })}</span>
      )}
      {rows.map(
        ([name, terms]) =>
          terms.length > 0 && (
            <span key={name} className="terms">
              {`${name}: `}
              {terms}
            </span>
          ),
      )}
    </div>
  );
}

// --- one post -----------------------------------------------------------------------------

function useItemLink() {
  const capture = useContext(Capture);
  return useCallback(
    (item: string, children: ReactNode) => <Link href={hrefOf(capture, item)}>{children}</Link>,
    [capture],
  );
}

function OnePost({ post, comment }: { post: PostDetail; comment: number | null }) {
  const { t } = useText();
  const capture = useContext(Capture);
  const link = useItemLink();
  const name = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const start = useRef(comment);
  useEffect(() => {
    // the reader came by a link, which is gone now; "back" finds the old place itself
    if (start.current === null && cameBy() === "link") heading.current?.focus();
  }, []);
  const part = PART_OF[post.kind];
  const page = post.kind === "page";
  const step = (one: PostTitle | null, words: string) =>
    one && (
      <Link href={inList(capture, one.id)} title={one.title ?? undefined}>
        {words}
      </Link>
    );
  return (
    <article className="one-post" aria-labelledby={name}>
      <nav className="actions" aria-label={t("posts.neighbors")}>
        <Link
          href={withQuery({
            ...PLACE,
            part: page ? part : null,
            at: String(post.place),
          })}
        >
          {t("posts.back")}
        </Link>
        {step(post.previous, t("feed.previous"))}
        {step(post.next, t("feed.next"))}
      </nav>
      {post.path.length > 0 && (
        <nav aria-label={t("files.path")}>
          <ol className="path">
            {post.path.map((one) => (
              <li key={one.id}>
                <Link href={inList(capture, one.id)}>{one.title ?? t("posts.untitled")}</Link>
              </li>
            ))}
          </ol>
        </nav>
      )}
      <h2 id={name} ref={heading} tabIndex={-1} className="wrap">
        {post.title ? <Runs runs={post.title_runs} /> : t("posts.untitled")}
      </h2>
      <About post={post} edited={post.edited_at} />
      <div className="actions">
        {post.url && (
          <a href={post.url} target="_blank" rel="noreferrer noopener">
            {t("feed.original")}
          </a>
        )}
        <CopyButton text={location.origin + hrefOf(capture, post.id)} label={t("feed.copy_link")} />
      </div>
      <Versions key={post.id} objects={post.objects} always />
      {post.protected && <p className="note">{t("posts.protected_text")}</p>}
      {post.cut && <p className="note">{t("posts.cut")}</p>}
      {post.away && <p className="note">{t("posts.away", { capture: post.away })}</p>}
      {post.picture && (
        <Link href={hrefOf(capture, post.picture.id)}>
          <img className="featured" src={post.picture.url} alt={t("posts.picture")} />
        </Link>
      )}
      {post.nodes.length > 0 ? (
        <SavedDocument nodes={post.nodes} link={link} under={1} />
      ) : (
        !post.protected && !post.away && <p className="muted">{t("posts.empty")}</p>
      )}
      {post.inside.length > 0 && (
        <section>
          <h3>{t("posts.inside")}</h3>
          <ul>
            {post.inside.map((one) => (
              <li key={one.id}>
                <Link href={inList(capture, one.id)}>{one.title ?? t("posts.untitled")}</Link>
              </li>
            ))}
          </ul>
        </section>
      )}
      <details>
        <summary>{t("files.fields")}</summary>
        <div className="code">
          <pre>{JSON.stringify(post.entity, null, 2)}</pre>
        </div>
      </details>
      {post.comments > 0 && <Comments key={comment} post={post.id} at={comment} />}
    </article>
  );
}

/** The comments of a post, each after the one that it answers (FR-VIEW-41). */
function Comments({ post, at }: { post: string; at: number | null }) {
  const { t, number } = useText();
  const capture = useContext(Capture);
  const list = useInfiniteQuery({
    queryKey: ["posts", capture, "comments", post, at],
    queryFn: ({ pageParam }) =>
      call("post_comments", {
        path: { capture_id: capture },
        query: { item: post, offset: pageParam, limit: COMMENTS },
      }),
    initialPageParam: Math.floor((at ?? 0) / COMMENTS) * COMMENTS,
    getNextPageParam: (last) =>
      last.offset + COMMENTS < last.total ? last.offset + COMMENTS : undefined,
    getPreviousPageParam: (first) => (first.offset > 0 ? first.offset - COMMENTS : undefined),
  });
  const pages = list.data?.pages ?? [];
  const total = pages[0]?.total ?? 0;
  const before = pages[0]?.offset ?? 0;
  const after = total - before - pages.reduce((sum, page) => sum + page.comments.length, 0);
  const more = (words: string, load: () => unknown) => (
    <Button aria-busy={list.isFetching} onClick={() => list.isFetching || void load()}>
      {words}
    </Button>
  );
  return (
    <section aria-label={t("feed.comments")} className="comments">
      <h3>
        {t("feed.comments")} <span className="muted">{total > 0 && number(total)}</span>
      </h3>
      {list.isPending && <Loading />}
      {list.isError && <Problem error={list.error} />}
      {before > 0 && more(t("posts.earlier", { count: before }), list.fetchPreviousPage)}
      <ol>
        {pages.flatMap((page) =>
          page.comments.map((one, place) => (
            <OneComment key={one.id} comment={one} target={page.offset + place === at} />
          )),
        )}
      </ol>
      {after > 0 && more(t("posts.more", { count: after }), list.fetchNextPage)}
    </section>
  );
}

function OneComment({ comment, target }: { comment: PostComment; target: boolean }) {
  const { t, date } = useText();
  const capture = useContext(Capture);
  const link = useItemLink();
  const element = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (target && cameBy() !== "history") element.current?.focus();
  }, [target]);
  return (
    <li
      ref={element}
      tabIndex={-1}
      className={target ? "comment target" : "comment"}
      data-depth={Math.min(comment.depth, DEEPEST)}
    >
      <p className="about muted">
        <strong>{comment.author ?? t("posts.nameless")}</strong>
        <Link href={hrefOf(capture, comment.id)}>
          {comment.created_at ? (
            <time dateTime={comment.created_at}>{date(comment.created_at)}</time>
          ) : (
            t("feed.no_date")
          )}
        </Link>
        {comment.depth > 0 && (
          <span>{t("posts.answers", { name: comment.answers ?? t("posts.nameless") })}</span>
        )}
      </p>
      {comment.away && <p className="note">{t("posts.away", { capture: comment.away })}</p>}
      <SavedDocument nodes={comment.nodes} link={link} />
      <Versions objects={comment.objects} />
    </li>
  );
}

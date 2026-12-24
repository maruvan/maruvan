import { keepPreviousData, useQuery } from "@tanstack/react-query";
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
  useState,
} from "react";
import { call, failureOf } from "../api/client.ts";
import type {
  FeedAbout,
  FeedBlock,
  FeedItem,
  FeedLink,
  FeedMedia,
  FeedPicture,
  FeedPoll,
  FeedReply,
  FeedRun,
} from "../api/schema.ts";
import { Badge, Button, CopyButton, Loading, Problem } from "../components/basic.tsx";
import { Calendar, type FeedFilter } from "../components/calendar.tsx";
import {
  Enlarge,
  isSeen,
  Lightbox,
  MessageMedia,
  Picture,
  useMediaName,
} from "../components/media.tsx";
import { type RowProps, type Rows, Stream } from "../components/stream.tsx";
import { useText } from "../i18n.ts";
import { Link, navigate, remember, useAddress, withQuery } from "../router.tsx";

const PAGE = 40;
/** Fills whole rows of two to six columns. */
const GALLERY_PAGE = 60;
const TYPING = 400;
const FILTER = { q: null, kind: null, since: null, until: null };
/** What an address says about the place in a feed; without it the feed opens at its start. */
const PLACE = { item: null, day: null, thread: null, show: null };

type Kind = FeedPicture["media"]["kind"];

/** Go to a message of the capture; the reader can come back with the browser. */
const Jump = createContext<(item: string, from: string | null) => void>(() => {});
/** The message of the list that a link is in: "back" returns to it. */
const Here = createContext<string | null>(null);
const Capture = createContext("");

/** The channel as it was (FR-VIEW-20 to FR-VIEW-26, ADR-0041). What is open is in the address:
 * every message has one that stays (FR-VIEW-05). */
export function Feed({ capture }: { capture: string }) {
  const { t } = useText();
  const { query } = useAddress();
  const about = useQuery({
    queryKey: ["feed", capture, "about"],
    queryFn: () => call("feed", { path: { capture_id: capture } }),
  });
  const [film, setFilm] = useState<{ media: FeedMedia[]; index: number } | null>(null);
  const enlarge = useCallback((media: FeedMedia[], index: number) => setFilm({ media, index }), []);
  if (about.isPending) return <p role="status">{t("project.opening")}</p>;
  if (about.isError) return <Problem error={about.error} />;
  const gallery = query.get("show");
  const kinds = Object.keys(about.data.media) as Kind[];
  const kind = kinds.find((one) => one === gallery) ?? kinds[0];
  return (
    <Capture value={capture}>
      <Enlarge value={enlarge}>
        <div className="feed">
          <Channel about={about.data} kind={kind} open={gallery !== null} />
          <div>
            {gallery !== null && kind ? (
              <Gallery key={kind} capture={capture} kind={kind} />
            ) : (
              <Messages capture={capture} about={about.data} />
            )}
          </div>
        </div>
        {film && (
          <Lightbox
            media={film.media[film.index]}
            index={film.index}
            total={film.media.length}
            onMove={(index) => setFilm({ ...film, index })}
            onClose={() => setFilm(null)}
          />
        )}
      </Enlarge>
    </Capture>
  );
}

function hrefOf(capture: string, item: string): string {
  return withQuery({ ...FILTER, ...PLACE, tab: null, order: orderOf(), capture, item });
}

const orderOf = () => new URLSearchParams(location.search).get("order");

/** A link to a message of the same capture. */
function ItemLink({
  item,
  children,
  className,
}: {
  item: string;
  children: ReactNode;
  className?: string;
}) {
  const capture = useContext(Capture);
  const jump = useContext(Jump);
  const here = useContext(Here);
  const follow = (event: MouseEvent) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return;
    }
    event.preventDefault();
    jump(item, here);
  };
  return (
    <a href={hrefOf(capture, item)} onClick={follow} className={className}>
      {children}
    </a>
  );
}

// --- the channel --------------------------------------------------------------------------

function Channel({
  about,
  kind,
  open,
}: {
  about: FeedAbout;
  kind?: Kind | undefined;
  open: boolean;
}) {
  const { t, day, date, named, number, counted } = useText();
  const { first_day: first, last_day: last } = about;
  return (
    <aside className="channel" aria-label={t("feed.about")}>
      <div className="row">
        {about.avatar ? (
          <img className="avatar" src={about.avatar} alt="" />
        ) : (
          <span className="avatar" aria-hidden="true">
            {(about.title ?? "?").trim().slice(0, 1).toUpperCase()}
          </span>
        )}
        <div>
          <h2 className="wrap">{about.title}</h2>
          {about.username && (
            <a href={about.url ?? ""} target="_blank" rel="noreferrer noopener" className="wrap">
              {`@${about.username}`}
            </a>
          )}
        </div>
      </div>
      {about.verified && <Badge kind="good">{t("feed.verified")}</Badge>}
      {about.subscribers !== null && about.captured_at && (
        <p>
          {t("feed.subscribers", {
            count: about.subscribers,
            date: date(about.captured_at),
          })}
        </p>
      )}
      <Text blocks={about.description} />
      <p className="muted">
        {counted("message", about.messages)}
        {first && last && `, ${day(first)} – ${day(last)}`}
        {about.comments > 0 && `; ${counted("comment", about.comments)}`}
      </p>
      <nav aria-label={t("feed.parts")} className="parts">
        <Link href={withQuery(PLACE)} aria-current={open ? undefined : "page"}>
          {t("feed.messages")}
        </Link>
        {(Object.keys(about.media) as Kind[]).map((one) => (
          <Link
            key={one}
            href={withQuery({ ...FILTER, ...PLACE, show: one })}
            aria-current={open && one === kind ? "page" : undefined}
          >
            {named("feed_media", one)}{" "}
            <span className="muted">{number(about.media[one] ?? 0)}</span>
          </Link>
        ))}
      </nav>
    </aside>
  );
}

// --- the messages -------------------------------------------------------------------------

/** What the address asks for; the API checks the values. */
function filterOf(address: string): FeedFilter {
  const query = new URLSearchParams(address);
  return Object.fromEntries(
    ["q", "kind", "since", "until"].flatMap((name) => {
      const value = query.get(name);
      return value ? [[name, value]] : [];
    }),
  );
}

function Messages({ capture, about }: { capture: string; about: FeedAbout }) {
  const { t } = useText();
  const { query } = useAddress();
  // the same place can be asked for again after the reader went away from it
  const [jumps, setJumps] = useState(0);
  const seen = useRef<string | null>(null);
  const [item, day, asked] = [query.get("item"), query.get("day"), query.get("thread")];
  const newest = query.get("order") !== "oldest";
  const address = query.toString();
  const filter = useMemo(() => filterOf(address), [address]);
  const place = useQuery({
    queryKey: ["feed", capture, "place", filter, asked, newest, item, day],
    queryFn: async () => {
      const path = { capture_id: capture };
      const find = (first: boolean) =>
        call("feed_place", {
          path,
          query: { ...(asked ? { thread: asked } : filter), newest: first, item, day },
        });
      const found = await find(newest && !asked);
      // comments go from the first to the last, whatever the order of the messages is
      return found.thread && !asked && newest ? find(false) : found;
    },
    enabled: Boolean(item || day),
    retry: false,
  });
  const thread = item && place.data ? place.data.thread : asked;
  const go = useCallback((to: string, from: string | null = null) => {
    // "back" returns to where the reader is now, with the filter
    remember(withQuery({ item: from ?? seen.current, day: null }));
    setJumps((count) => count + 1);
    navigate(to);
  }, []);
  const jump = useCallback(
    (to: string, from: string | null) => go(hrefOf(capture, to), from),
    [go, capture],
  );
  const onSeen = useCallback((one: string | null) => {
    seen.current = one;
  }, []);
  const missing = failureOf(place.error).code === "not_found";
  const shown = place.data && place.data.offset !== null ? place.data : null;
  return (
    <Jump value={jump}>
      {thread ? (
        <Post capture={capture} item={thread} />
      ) : (
        <Filter about={about} filter={filter} newest={newest} />
      )}
      {place.isError &&
        (missing ? (
          <p className="note">{t(item ? "feed.not_here" : "feed.none_found")}</p>
        ) : (
          <Problem error={place.error} />
        ))}
      {place.isLoading ? (
        <Loading />
      ) : (
        <List
          key={JSON.stringify([thread ?? [filter, newest], item, day, jumps])}
          capture={capture}
          thread={thread}
          filter={filter}
          newest={newest}
          start={shown?.offset ?? 0}
          target={shown?.item ?? null}
          channel={about.title}
          onSeen={onSeen}
          onPick={(to) => go(withQuery({ item: null, day: to, thread }))}
          onStart={() => go(withQuery({ item: null, day: null, thread }))}
        />
      )}
    </Jump>
  );
}

const keyOf = (one: FeedItem) => one.id;

function List({
  capture,
  thread,
  filter: asked,
  newest,
  start,
  target,
  channel,
  onSeen,
  onPick,
  onStart,
}: {
  capture: string;
  thread: string | null;
  filter: FeedFilter;
  newest: boolean;
  start: number;
  target: string | null;
  channel: string | null;
  /** The first message on the screen, or null for the beginning of the list. */
  onSeen: (item: string | null) => void;
  onPick: (day: string) => void;
  onStart: () => void;
}) {
  const { t } = useText();
  const [picking, setPicking] = useState(false);
  const filter = useMemo(() => (thread ? { thread } : asked), [thread, asked]);
  const first = newest && !thread;
  const load = useCallback(
    async (offset: number, limit: number): Promise<Rows<FeedItem>> => {
      const page = await call("feed_items", {
        path: { capture_id: capture },
        query: { ...filter, newest: first, offset, limit },
      });
      return { total: page.total, offset: page.offset, rows: page.items };
    },
    [capture, filter, first],
  );
  const row = useCallback(
    (one: FeedItem, props: RowProps) => (
      <Message key={one.id} item={one} channel={channel} target={one.id === target} props={props} />
    ),
    [channel, target],
  );
  return (
    <Stream<FeedItem>
      id={["feed", capture, "items", filter, first]}
      load={load}
      size={PAGE}
      start={start}
      target={target}
      row={row}
      rowKey={keyOf}
      className="stream"
      role="feed"
      aria-label={t(thread ? "feed.comments" : "feed.messages")}
      empty={<p>{t(Object.keys(asked).length > 0 ? "feed.none_found" : "feed.none")}</p>}
      bar={(top, index, total) => (
        <>
          <Bar
            first={top}
            index={index}
            total={total}
            onSeen={onSeen}
            onStart={onStart}
            onCalendar={() => setPicking(true)}
          />
          {picking && (
            <Calendar
              capture={capture}
              filter={filter}
              near={top?.created_at ? localDay(top.created_at) : null}
              onPick={(day) => {
                setPicking(false);
                onPick(day);
              }}
              onClose={() => setPicking(false)}
            />
          )}
        </>
      )}
    />
  );
}

/** The day of a time on the clock of the user, as the server names days. */
function localDay(value: string): string {
  const time = new Date(value);
  const two = (part: number) => String(part).padStart(2, "0");
  return `${time.getFullYear()}-${two(time.getMonth() + 1)}-${two(time.getDate())}`;
}

function Bar({
  first,
  index,
  total,
  onSeen,
  onStart,
  onCalendar,
}: {
  first: FeedItem | undefined;
  index: number;
  total: number;
  onSeen: (item: string | null) => void;
  onStart: () => void;
  onCalendar: () => void;
}) {
  const { t, day, number } = useText();
  const id = first?.id ?? null;
  useEffect(() => onSeen(index > 0 ? id : null), [index, id, onSeen]);
  if (total === 0) return null;
  return (
    <div className="bar row">
      <Button onClick={onCalendar}>{t("feed.calendar")}</Button>
      {first?.created_at && <strong>{day(localDay(first.created_at))}</strong>}
      <span className="muted">
        {t("jobs.of", { done: number(index + 1), total: number(total) })}
      </span>
      {index > 0 && (
        <Button kind="quiet" onClick={onStart}>
          {t("feed.start")}
        </Button>
      )}
    </div>
  );
}

/** What is typed into a field before it counts. It follows the address when that changes in
 * another way, such as "back". */
function useDraft(applied: string | null | undefined): [string, (value: string) => void] {
  const [draft, setDraft] = useState(applied ?? "");
  const [known, setKnown] = useState(applied);
  if (known !== applied) {
    setKnown(applied);
    if (draft.trim() !== (applied ?? "")) setDraft(applied ?? "");
  }
  return [draft, setDraft];
}

function Filter({
  about,
  filter,
  newest,
}: {
  about: FeedAbout;
  filter: FeedFilter;
  newest: boolean;
}) {
  const { t, named, number } = useText();
  const id = useId();
  const [words, setWords] = useDraft(filter.q);
  const [since, setSince] = useDraft(filter.since);
  const [until, setUntil] = useDraft(filter.until);
  const change = (changes: Record<string, string | null>) =>
    navigate(withQuery({ ...PLACE, ...changes }));
  useEffect(() => {
    if (words.trim() === (filter.q ?? "")) return;
    const timer = setTimeout(
      // not a step of its own in the history for every word
      () => navigate(withQuery({ ...PLACE, q: words.trim() || null }), { replace: true }),
      TYPING,
    );
    return () => clearTimeout(timer);
  }, [words, filter.q]);
  const day = (name: "since" | "until", value: string, set: (value: string) => void) => (
    <div className="field">
      <label htmlFor={`${id}-${name}`}>{t(`feed.${name}`)}</label>
      <input
        id={`${id}-${name}`}
        type="date"
        value={value}
        min={about.first_day ?? undefined}
        max={about.last_day ?? undefined}
        onChange={(event) => {
          const typed = event.target.value;
          set(typed);
          // a year is typed digit by digit: 0002 is on the way to 2026
          if (!typed || typed >= "1970") change({ [name]: typed || null });
        }}
      />
    </div>
  );
  return (
    <search className="filter">
      <div className="field words">
        <label htmlFor={`${id}-q`}>{t("feed.search")}</label>
        <input
          id={`${id}-q`}
          type="search"
          value={words}
          onChange={(event) => setWords(event.target.value)}
        />
      </div>
      <div className="field">
        <label htmlFor={`${id}-kind`}>{t("feed.kind")}</label>
        <select
          id={`${id}-kind`}
          value={filter.kind ?? ""}
          onChange={(event) => change({ kind: event.target.value || null })}
        >
          <option value="">{t("feed.kind_any")}</option>
          {Object.entries(about.counts).map(([kind, count]) => (
            <option
              key={kind}
              value={kind}
            >{`${named("feed_kind", kind)} (${number(count)})`}</option>
          ))}
        </select>
      </div>
      {day("since", since, setSince)}
      {day("until", until, setUntil)}
      <div className="field">
        <label htmlFor={`${id}-order`}>{t("feed.order")}</label>
        <select
          id={`${id}-order`}
          value={newest ? "newest" : "oldest"}
          onChange={(event) => change({ order: event.target.value === "oldest" ? "oldest" : null })}
        >
          <option value="newest">{t("feed.newest")}</option>
          <option value="oldest">{t("feed.oldest")}</option>
        </select>
      </div>
      {Object.keys(filter).length > 0 && (
        <Button kind="quiet" onClick={() => change(FILTER)}>
          {t("feed.clear")}
        </Button>
      )}
    </search>
  );
}

/** The message above its comments (FR-VIEW-23). */
function Post({ capture, item }: { capture: string; item: string }) {
  const { t } = useText();
  const post = useQuery({
    queryKey: ["feed", capture, "post", item],
    queryFn: async () => {
      const path = { capture_id: capture };
      const place = await call("feed_place", { path, query: { item } });
      const page = await call("feed_items", {
        path,
        query: { offset: place.offset ?? 0, limit: 1 },
      });
      return page.items[0] ?? null;
    },
  });
  return (
    <div className="post">
      <ItemLink item={item}>{t("feed.back")}</ItemLink>
      {post.isError && <Problem error={post.error} />}
      {post.data && <Message item={post.data} channel={null} target={false} alone />}
      <h3>{t("feed.comments")}</h3>
    </div>
  );
}

function Message({
  item,
  channel,
  target,
  props,
  alone = false,
}: {
  item: FeedItem;
  /** The name of the channel, which its messages need not repeat. */
  channel: string | null;
  target: boolean;
  props?: RowProps;
  alone?: boolean;
}) {
  const { t, date, compact, named, number } = useText();
  const capture = useContext(Capture);
  const when = useId();
  const time = item.created_at ? date(item.created_at) : t("feed.no_date");
  return (
    <Here value={alone ? null : item.id}>
      <article
        {...props}
        tabIndex={-1}
        aria-labelledby={when}
        className={`message${target ? " target" : ""}${item.service !== null ? " service" : ""}`}
      >
        {(item.pinned || (item.author && item.author !== channel)) && (
          <header>
            {item.author && item.author !== channel && <strong>{item.author}</strong>}{" "}
            {item.pinned && <Badge kind="active">{t("feed.pinned")}</Badge>}
          </header>
        )}
        {item.forwarded && (
          <p className="muted">
            {t("feed.forwarded")}{" "}
            <Target url={item.forwarded.url} item={item.forwarded.item}>
              {item.forwarded.name ?? t("feed.unknown")}
            </Target>
          </p>
        )}
        {item.reply && <Reply reply={item.reply} />}
        {item.service && <p>{named("service", item.service)}</p>}
        <MessageMedia media={item.media} />
        <Text blocks={item.text} />
        {item.poll && <Poll poll={item.poll} />}
        {item.link && <Preview link={item.link} />}
        {item.reactions.length > 0 && (
          <ul className="reactions" aria-label={t("feed.reactions")}>
            {item.reactions.map((one) => (
              <li key={one.name} title={one.name ? undefined : t("feed.own_emoji")}>
                {`${one.name || "✦"} ${number(one.count)}`}
              </li>
            ))}
          </ul>
        )}
        <footer>
          <ItemLink item={item.id}>
            <time id={when} dateTime={item.created_at ?? undefined}>
              {time}
            </time>
          </ItemLink>
          {item.edited && (
            <span title={item.edited_at ? date(item.edited_at) : undefined}>
              {t("feed.edited")}
            </span>
          )}
          {item.views !== null && (
            <span>{t("feed.views", { count: item.views, shown: compact(item.views) })}</span>
          )}
          {item.forwards !== null && item.forwards > 0 && (
            <span>{t("feed.forwards", { count: item.forwards })}</span>
          )}
          {!alone && item.comments > 0 && <Comments item={item} />}
          {item.url && (
            <a href={item.url} target="_blank" rel="noreferrer noopener">
              {t("feed.original")}
            </a>
          )}
          <CopyButton
            text={location.origin + hrefOf(capture, item.id)}
            label={t("feed.copy_link")}
          />
        </footer>
      </article>
    </Here>
  );
}

function Comments({ item }: { item: FeedItem }) {
  const { counted } = useText();
  const capture = useContext(Capture);
  const href = withQuery({ ...FILTER, ...PLACE, capture, thread: item.id });
  return (
    <Link
      href={href}
      onClick={(event) => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey) return;
        event.preventDefault();
        remember(withQuery({ item: item.id, day: null })); // "back" returns to this message
        navigate(href);
      }}
    >
      {counted("comment", item.comments)}
    </Link>
  );
}

/** A link into the capture where it has the message, else to the original. */
function Target({
  url,
  item,
  children,
}: {
  url: string | null;
  item: string | null;
  children: ReactNode;
}) {
  if (item) return <ItemLink item={item}>{children}</ItemLink>;
  if (!url) return children;
  return (
    <a href={url} target="_blank" rel="noreferrer noopener">
      {children}
    </a>
  );
}

function Reply({ reply }: { reply: FeedReply }) {
  const { t, named } = useText();
  const words = reply.text || (reply.kind ? named("medium", reply.kind) : t("feed.message"));
  return (
    <div className="reply">
      <span className="muted">
        {t("feed.reply")}
        {reply.author && ` ${reply.author}`}
        {reply.item === null && ` (${t("feed.reply_missing")})`}
      </span>
      <p>
        <Target url={reply.url} item={reply.item}>
          {words}
        </Target>
      </p>
    </div>
  );
}

function Preview({ link }: { link: FeedLink }) {
  const name = link.title ?? link.url;
  if (!name) return null;
  return (
    <div className="preview">
      {link.image && <img src={link.image} alt="" loading="lazy" />}
      <div>
        {link.site && <p className="muted">{link.site}</p>}
        <p className="wrap">
          <Target url={link.url} item={link.item}>
            {name}
          </Target>
        </p>
        {link.description && <p>{link.description}</p>}
      </div>
    </div>
  );
}

function Poll({ poll }: { poll: FeedPoll }) {
  const { t } = useText();
  return (
    <div className="poll">
      <p>
        <span className="muted">{t("feed.poll")}</span> <strong>{poll.question}</strong>
      </p>
      <ul>
        {poll.options.map((option, place) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: two options can have one text
          <li key={place}>
            <span>{option.text}</span>
            {option.share !== null && (
              <>
                <span className="number">{`${option.share}%`}</span>
                <meter min={0} max={100} value={option.share} aria-label={option.text} />
              </>
            )}
          </li>
        ))}
      </ul>
      {poll.votes !== null && <p className="muted">{t("feed.votes", { count: poll.votes })}</p>}
    </div>
  );
}

// --- text ---------------------------------------------------------------------------------

/** The words of a message. They come as data and never as HTML (NFR-SEC-02). */
function Text({ blocks }: { blocks: FeedBlock[] }) {
  if (blocks.length === 0) return null;
  return (
    <div className="text">
      {blocks.map((block, place) => {
        const runs = block.runs.map((run, n) => {
          // biome-ignore lint/suspicious/noArrayIndexKey: a text does not change
          return <Run key={n} run={run} />;
        });
        const key = `${place} ${block.kind}`;
        if (block.kind === "quote") return <blockquote key={key}>{runs}</blockquote>;
        if (block.kind === "code") return <pre key={key}>{runs}</pre>;
        return <p key={key}>{runs}</p>;
      })}
    </div>
  );
}

function Run({ run }: { run: FeedRun }) {
  let shown: ReactNode = run.text;
  for (const mark of run.marks) {
    if (mark === "bold") shown = <strong>{shown}</strong>;
    else if (mark === "italic") shown = <em>{shown}</em>;
    else if (mark === "underline") shown = <u>{shown}</u>;
    else if (mark === "strike") shown = <s>{shown}</s>;
    else if (mark === "code") shown = <code>{shown}</code>;
    else shown = <mark>{shown}</mark>;
  }
  if (run.href === null) return shown;
  return (
    <Target url={run.href} item={run.item}>
      {shown}
    </Target>
  );
}

// --- the gallery --------------------------------------------------------------------------

const pictureKey = (one: FeedPicture) => `${one.item} ${one.media.id ?? one.media.name}`;
const pictures = (rows: ReactNode[]) => <ul className="gallery">{rows}</ul>;
const files = (rows: ReactNode[]) => <ul className="files">{rows}</ul>;

/** All saved media of a kind, the newest first (FR-VIEW-26). */
function Gallery({ capture, kind }: { capture: string; kind: Kind }) {
  const { t, date, named } = useText();
  const [open, setOpen] = useState<number | null>(null);
  const nameOf = useMediaName();
  const seen = kind === "photo" || kind === "video";
  const load = useCallback(
    async (offset: number, limit: number): Promise<Rows<FeedPicture>> => {
      const page = await call("feed_media", {
        path: { capture_id: capture },
        query: { kind, offset, limit },
      });
      return { total: page.total, offset: page.offset, rows: page.media };
    },
    [capture, kind],
  );
  const row = useCallback(
    (one: FeedPicture, props: RowProps, index: number) => {
      const when = one.created_at ? date(one.created_at) : t("feed.no_date");
      return (
        <li key={pictureKey(one)} {...props}>
          {isSeen(one.media) ? (
            <Enlarge value={() => setOpen(index)}>
              <Picture
                media={one.media}
                among={[one.media]}
                index={0}
                label={`${nameOf(one.media)}, ${when}`}
              />
            </Enlarge>
          ) : (
            <>
              {seen || one.media.url === null ? (
                <span className="muted">{nameOf(one.media)}</span>
              ) : (
                <MessageMedia media={[one.media]} />
              )}
              <ItemLink item={one.item}>{when}</ItemLink>
            </>
          )}
        </li>
      );
    },
    [date, nameOf, seen, t],
  );
  return (
    <Jump value={(item) => navigate(hrefOf(capture, item))}>
      <h3>{named("feed_media", kind)}</h3>
      <Stream<FeedPicture>
        id={["feed", capture, "media", kind]}
        load={load}
        size={GALLERY_PAGE}
        start={0}
        target={null}
        row={row}
        rowKey={pictureKey}
        page={seen || kind === "sticker" ? pictures : files}
        className="stream"
        role="group"
        aria-label={named("feed_media", kind)}
        empty={<p>{t("feed.none")}</p>}
        bar={(_, __, total) =>
          open !== null && (
            <GalleryViewer
              capture={capture}
              kind={kind}
              index={open}
              total={total}
              onMove={setOpen}
              onClose={() => setOpen(null)}
            />
          )
        }
      />
    </Jump>
  );
}

function GalleryViewer({
  capture,
  kind,
  index,
  total,
  onMove,
  onClose,
}: {
  capture: string;
  kind: Kind;
  index: number;
  total: number;
  onMove: (index: number) => void;
  onClose: () => void;
}) {
  const { t, date } = useText();
  const offset = Math.floor(index / GALLERY_PAGE) * GALLERY_PAGE;
  const page = useQuery({
    queryKey: ["feed", capture, "viewer", kind, offset],
    queryFn: () =>
      call("feed_media", {
        path: { capture_id: capture },
        query: { kind, offset, limit: GALLERY_PAGE },
      }),
    placeholderData: keepPreviousData,
  });
  const one = page.data?.offset === offset ? page.data.media[index - offset] : undefined;
  return (
    <Lightbox
      media={one?.media}
      index={index}
      total={total}
      onMove={onMove}
      onClose={onClose}
      caption={
        one && (
          <ItemLink item={one.item}>
            {t("feed.message_of", {
              date: one.created_at ? date(one.created_at) : t("feed.no_date"),
            })}
          </ItemLink>
        )
      }
    />
  );
}

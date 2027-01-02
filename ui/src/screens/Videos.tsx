import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
  createContext,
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
  VideoDetail,
  VideoEntry,
  VideoFile,
  VideoSource,
  VideosAbout,
  VideoTitle,
} from "../api/schema.ts";
import { Badge, Button, CopyButton, Loading, Problem } from "../components/basic.tsx";
import { Comments } from "../components/comments.tsx";
import { Runs, SavedDocument } from "../components/document.tsx";
import { DayField, Field, PickField, WordsField } from "../components/filter.tsx";
import { Player, useWordsName } from "../components/player.tsx";
import { type RowProps, type Rows, Stream } from "../components/stream.tsx";
import { useChangeMarks, Versions } from "../components/versions.tsx";
import { formatLength } from "../format.ts";
import { useText } from "../i18n.ts";
import { cameBy, Link, navigate, openRow, useAddress, withQuery } from "../router.tsx";

const PAGE = 36;
const FILTER = { q: null, list: null, since: null, until: null, sort: null };
/** What an address says about one video, or about the place in a list. */
const PLACE = { item: null, at: null };
/** A longer description of a channel is folded. */
const SHORT = 400;

type Sort = VideosAbout["sort"];
type Filter = Partial<Record<"q" | "list" | "since" | "until", string>> & { sort?: Sort };

const Capture = createContext("");

/** The address of a video or a comment: it stays (FR-VIEW-05). */
const hrefOf = (capture: string, item: string) =>
  withQuery({ ...FILTER, ...PLACE, tab: null, capture, item });
/** The same with the filter, which says what comes before and after the video. */
const inList = (capture: string, item: string) => withQuery({ ...PLACE, tab: null, capture, item });

/** The videos of a channel, a playlist or a page (FR-VIEW-50, ADR-0072). What is open is in the
 * address. */
export function Videos({ capture }: { capture: string }) {
  const { t } = useText();
  const list = useAddress().query.get("list");
  const about = useQuery({
    queryKey: ["videos", capture, "about", list],
    queryFn: () => call("videos", { path: { capture_id: capture }, query: { list } }),
    placeholderData: keepPreviousData,
    retry: false,
  });
  // a list has another id in another capture
  const unknown = list !== null && about.isError && failureOf(about.error).code === "not_found";
  useEffect(() => {
    if (unknown) navigate(withQuery({ list: null, at: null }), { replace: true });
  }, [unknown]);
  if (about.isPending || unknown) return <p role="status">{t("project.opening")}</p>;
  if (about.isError) return <Problem error={about.error} />;
  return (
    <Capture value={capture}>
      <Channel key={capture} about={about.data} />
    </Capture>
  );
}

/** The sorts of the files of a capture are in the same address. */
function filterOf(address: string, about: VideosAbout): Filter {
  const query = new URLSearchParams(address);
  const found: Filter = {};
  for (const name of ["q", "list", "since", "until"] as const) {
    const value = query.get(name);
    if (value) found[name] = value;
  }
  const sort = about.sorts.find((one) => one === query.get("sort"));
  return sort ? { ...found, sort } : found;
}

function Channel({ about }: { about: VideosAbout }) {
  const { t } = useText();
  const capture = useContext(Capture);
  const { query } = useAddress();
  const address = query.toString();
  const filter = useMemo(() => filterOf(address, about), [address, about]);
  const item = query.get("item") ?? about.only;
  const open = useQuery({
    queryKey: ["videos", capture, "item", item, filter],
    queryFn: async () => {
      const path = { capture_id: capture };
      const place = await call("video_place", { path, query: { item: item ?? "" } });
      if (place.kind === "list") return { place, video: null };
      const video = await call("video_item", { path, query: { ...filter, item: place.item } });
      return { place, video };
    },
    enabled: item !== null,
    retry: false,
    placeholderData: keepPreviousData,
  });
  const found = item !== null ? open.data : undefined;
  const list = found?.place.kind === "list" && !open.isPlaceholderData ? found.place.item : null;
  useEffect(() => {
    // a channel or a playlist is a filter, and the whole one is none
    if (list === null) return;
    const whole = about.source?.id === list && !query.has("list");
    navigate(withQuery({ ...FILTER, ...PLACE, list: whole ? null : list }), { replace: true });
  }, [list, about, query]);
  if (item === null) {
    return (
      <div className="site">
        {about.source && <Source key={about.source.id} about={about} source={about.source} />}
        {about.videos > 1 && <VideoFilter about={about} filter={filter} />}
        <Grid filter={filter} at={Number(query.get("at") ?? 0) || 0} />
      </div>
    );
  }
  return (
    <div className="site">
      {open.isError ? (
        failureOf(open.error).code === "not_found" ? (
          <p className="note">
            {t("videos.not_here")} <Link href={withQuery(PLACE)}>{t("posts.back")}</Link>
          </p>
        ) : (
          <Problem error={open.error} />
        )
      ) : found?.video ? (
        <>
          <OneVideo
            key={found.video.id}
            video={found.video}
            comment={found.place.comment}
            only={about.only !== null}
          />
          {about.only !== null && about.source && <Source about={about} source={about.source} />}
        </>
      ) : (
        <Loading />
      )}
    </div>
  );
}

// --- the channel --------------------------------------------------------------------------

/** What is known of the channel or the playlist. */
function Source({ about, source }: { about: VideosAbout; source: VideoSource }) {
  const { t, date, day, compact, counted } = useText();
  const { first_day: first, last_day: last } = about;
  const link = useItemLink();
  const whole = source.videos === about.videos;
  const text = <SavedDocument nodes={source.nodes} link={link} />;
  const length = source.nodes.reduce(
    (sum, node) => sum + node.runs.reduce((all, run) => all + run.text.length, 0),
    0,
  );
  const facts = [
    source.kind === "playlist" && source.author,
    source.followers !== null &&
      about.captured_at &&
      t("feed.subscribers", { count: source.followers, date: date(about.captured_at) }),
    source.views !== null && t("feed.views", { count: source.views, shown: compact(source.views) }),
    counted("video", source.videos),
    source.listed !== null &&
      source.listed > source.videos &&
      t("videos.listed_there", { count: source.listed }),
    whole && first && last && `${day(first)} – ${day(last)}`,
    whole && about.comments > 0 && counted("comment", about.comments),
  ].filter(Boolean);
  return (
    <section className="source" aria-label={t("videos.about")}>
      <h2 className="wrap">{source.title ?? t("posts.untitled")}</h2>
      <p className="about muted">
        {facts.map((one) => (
          <span key={String(one)}>{one}</span>
        ))}
        {source.url && (
          <a href={source.url} target="_blank" rel="noreferrer noopener">
            {t("feed.original")}
          </a>
        )}
      </p>
      {source.away && <p className="note">{t("posts.away", { capture: source.away })}</p>}
      {length > SHORT ? (
        <details>
          <summary>{t("videos.description")}</summary>
          {text}
        </details>
      ) : (
        length > 0 && text
      )}
      <Versions objects={source.objects} />
    </section>
  );
}

// --- the list -----------------------------------------------------------------------------

/** A search is not a step of its own in the history for every word. */
const searchFor = (words: string | null) =>
  navigate(withQuery({ ...PLACE, q: words }), {
    replace: new URLSearchParams(location.search).has("q"),
  });

function VideoFilter({ about, filter }: { about: VideosAbout; filter: Filter }) {
  const { t, number } = useText();
  const capture = useContext(Capture);
  const change = (changes: Record<string, string | null>) =>
    navigate(withQuery({ ...PLACE, ...changes }));
  const load = async (q: string | null, chosen: string | null) => {
    const found = await call("video_lists", {
      path: { capture_id: capture },
      query: { q, chosen },
    });
    const choice = ({ id, name, videos, depth }: (typeof found.lists)[number]) => ({
      id,
      name,
      depth,
      note: number(videos),
    });
    return {
      total: found.total,
      choices: found.lists.map(choice),
      chosen: found.chosen && choice(found.chosen),
    };
  };
  const words: Record<Sort, string> = {
    newest: t("feed.newest"),
    oldest: t("feed.oldest"),
    listed: t("videos.as_listed"),
    views: t("videos.by_views"),
  };
  const { sort, ...narrow } = filter;
  return (
    <search className="filter">
      <WordsField label={t("videos.search")} value={filter.q} apply={searchFor} />
      {about.lists > 1 && (
        <PickField
          id={["videos", capture, "lists"]}
          label={t("videos.list")}
          any={t("videos.list_any")}
          value={filter.list ?? null}
          load={load}
          onChange={(list) => change({ list, sort: null })}
        />
      )}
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
            value={sort ?? about.sort}
            onChange={(event) =>
              change({ sort: event.target.value === about.sort ? null : event.target.value })
            }
          >
            {about.sorts.map((one) => (
              <option key={one} value={one}>
                {words[one]}
              </option>
            ))}
          </select>
        )}
      </Field>
      {Object.keys(narrow).length > 0 && (
        <Button
          kind="quiet"
          onClick={() => change({ ...FILTER, sort: narrow.list ? null : (sort ?? null) })}
        >
          {t("feed.clear")}
        </Button>
      )}
    </search>
  );
}

const keyOf = (one: VideoEntry) => one.id;
const tiles = (rows: ReactNode[]) => <ul className="videos">{rows}</ul>;

function Grid({ filter, at }: { filter: Filter; at: number }) {
  const { t, number, counted } = useText();
  const capture = useContext(Capture);
  const load = useCallback(
    async (offset: number, limit: number): Promise<Rows<VideoEntry>> => {
      const page = await call("video_list", {
        path: { capture_id: capture },
        query: { ...filter, offset, limit },
      });
      return { total: page.total, offset: page.offset, rows: page.videos };
    },
    [capture, filter],
  );
  const row = useCallback(
    (one: VideoEntry, props: RowProps, index: number) => (
      <Tile key={one.id} video={one} props={props} index={index} />
    ),
    [],
  );
  const filtered = Boolean(filter.q || filter.since || filter.until);
  return (
    <Stream<VideoEntry>
      key={JSON.stringify([filter, at])}
      id={["videos", capture, "list", filter]}
      load={load}
      size={PAGE}
      start={at}
      target={at > 0 ? at : null}
      row={row}
      rowKey={keyOf}
      page={tiles}
      className="stream"
      role="group"
      aria-label={t("videos.videos")}
      empty={<p>{t(filtered ? "posts.none_found" : "posts.none")}</p>}
      bar={(_, __, total) => (
        <p className="muted" role="status">
          {filtered
            ? t("files.found_count", { count: total, shown: number(total) })
            : counted("video", total)}
        </p>
      )}
    />
  );
}

/** A video of the list. The whole of it is one link. */
function Tile({ video, props, index }: { video: VideoEntry; props: RowProps; index: number }) {
  const { t, date, compact, counted } = useText();
  const capture = useContext(Capture);
  const [broken, setBroken] = useState(false);
  const href = inList(capture, video.id);
  const marks: [string, string][] = [...useChangeMarks(video.objects)];
  if (video.state === "missing") marks.unshift(["warn", t("videos.no_video")]);
  if (video.state === "away") marks.unshift(["warn", t("files.away")]);
  const facts = [
    video.created_at ? date(video.created_at) : t("feed.no_date"),
    video.views !== null && t("feed.views", { count: video.views, shown: compact(video.views) }),
    video.comments > 0 && counted("comment", video.comments),
  ].filter(Boolean);
  return (
    <li {...props} tabIndex={-1}>
      <a href={href} onClick={(event) => openRow(event, index, href)}>
        <span className="cover">
          {video.picture && !broken && (
            <img
              src={video.picture}
              alt=""
              loading="lazy"
              decoding="async"
              onError={() => setBroken(true)}
            />
          )}
          {video.duration !== null && (
            <span className="length">{formatLength(video.duration)}</span>
          )}
        </span>
        <span className="name">
          {video.title ? <Runs runs={video.title_runs} /> : t("posts.untitled")}
        </span>
        <span className="muted">{facts.join(" · ")}</span>
        {video.summary.length > 0 && (
          <span className="found">
            <Runs runs={video.summary} />
          </span>
        )}
      </a>
      {marks.length > 0 && (
        <ul className="marks" aria-label={t("files.marks")}>
          {marks.map(([kind, words]) => (
            <li key={words}>
              <Badge kind={kind}>{words}</Badge>
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

// --- one video ----------------------------------------------------------------------------

function useItemLink() {
  const capture = useContext(Capture);
  return useCallback(
    (item: string, children: ReactNode) => <Link href={hrefOf(capture, item)}>{children}</Link>,
    [capture],
  );
}

function OneVideo({
  video,
  comment,
  only,
}: {
  video: VideoDetail;
  comment: number | null;
  /** There is no list to go back to. */
  only: boolean;
}) {
  const { t, date, compact, number } = useText();
  const capture = useContext(Capture);
  const link = useItemLink();
  const name = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const start = useRef(comment);
  useEffect(() => {
    // the reader came by a link, which is gone now; "back" finds the old place itself
    if (start.current === null && cameBy() === "link") heading.current?.focus();
  }, []);
  const step = (one: VideoTitle | null, words: string) =>
    one && (
      <Link href={inList(capture, one.id)} title={one.title ?? undefined}>
        {words}
      </Link>
    );
  const { place, listed_in: list, listed_comments: listed } = video;
  return (
    <article className="one-post one-video" aria-labelledby={name}>
      {!only && (
        <nav className="actions" aria-label={t("videos.neighbors")}>
          <Link href={withQuery({ ...PLACE, at: place === null ? null : String(place) })}>
            {t("posts.back")}
          </Link>
          {step(video.previous, t("feed.previous"))}
          {step(video.next, t("feed.next"))}
        </nav>
      )}
      <h2 id={name} ref={heading} tabIndex={-1} className="wrap">
        {video.title ? <Runs runs={video.title_runs} /> : t("posts.untitled")}
      </h2>
      <div className="about muted">
        <span>
          {video.created_at ? (
            <time dateTime={video.created_at}>{date(video.created_at)}</time>
          ) : (
            t("feed.no_date")
          )}
        </span>
        {video.author && <span>{video.author}</span>}
        {list && !only && (
          <span>
            {`${t("videos.list")}: `}
            <Link href={withQuery({ ...FILTER, ...PLACE, list: list.id })}>
              {list.title ?? t("posts.untitled")}
            </Link>
          </span>
        )}
        {video.duration !== null && (
          <span>{t("videos.length", { length: formatLength(video.duration) })}</span>
        )}
        {video.views !== null && (
          <span>{t("feed.views", { count: video.views, shown: compact(video.views) })}</span>
        )}
        {video.likes !== null && (
          <span>{t("videos.likes", { count: video.likes, shown: compact(video.likes) })}</span>
        )}
      </div>
      <Player capture={capture} video={video} />
      <div className="actions">
        {video.url && (
          <a href={video.url} target="_blank" rel="noreferrer noopener">
            {t("feed.original")}
          </a>
        )}
        <CopyButton
          text={location.origin + hrefOf(capture, video.id)}
          label={t("feed.copy_link")}
        />
      </div>
      <Versions key={video.id} objects={video.objects} always />
      {video.away && <p className="note">{t("posts.away", { capture: video.away })}</p>}
      {video.nodes.length > 0 && <SavedDocument nodes={video.nodes} link={link} under={1} />}
      {video.cut && <p className="muted">{t("videos.cut")}</p>}
      <Facts video={video} />
      <Saved files={video.files} />
      <details>
        <summary>{t("files.fields")}</summary>
        <div className="code">
          <pre>{JSON.stringify(video.entity, null, 2)}</pre>
        </div>
      </details>
      {video.comments > 0 && (
        <Comments
          key={comment}
          id={["videos", capture, "comments", video.id]}
          at={comment}
          load={(offset, limit) =>
            call("video_comments", {
              path: { capture_id: capture },
              query: { item: video.id, offset, limit },
            })
          }
          hrefOf={(item) => hrefOf(capture, item)}
          link={link}
        />
      )}
      {listed !== null && listed > video.comments && (
        <p className="muted">
          {t("videos.comments_there", { count: listed, shown: number(listed) })}
        </p>
      )}
    </article>
  );
}

function Facts({ video }: { video: VideoDetail }) {
  const { t, named } = useText();
  const rows: [string, string][] = [
    ...Object.entries(video.facts).map(([name, value]): [string, string] => [
      named("video_fact", name),
      value,
    ]),
    [t("posts.categories"), video.categories.join(", ")],
    [t("posts.tags"), video.tags.join(", ")],
  ];
  const known = rows.filter(([, value]) => value);
  if (known.length === 0) return null;
  return (
    <dl>
      {known.map(([name, value]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd className="wrap">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** The files of a video. They are downloaded, never opened in place (FR-VIEW-33). */
function Saved({ files }: { files: VideoFile[] }) {
  const { t, named, bytes } = useText();
  const wordsName = useWordsName();
  if (files.length === 0) return null;
  const nameOf = (file: VideoFile) =>
    file.role === "subtitles" || file.role === "captions"
      ? `${named("video_role", "subtitles")}: ${wordsName(file)}`
      : named("video_role", file.role);
  return (
    <details>
      <summary>{t("videos.files")}</summary>
      <ul>
        {files.map((file) => (
          <li key={file.id}>
            {file.url ? (
              <a href={`${file.url}?download`} download title={file.name}>
                {nameOf(file)}
              </a>
            ) : (
              nameOf(file)
            )}{" "}
            <span className="muted">
              {[
                file.mime,
                file.size !== null && bytes(file.size),
                file.state === "missing" && t("files.missing"),
                file.state === "away" && t("files.away"),
              ]
                .filter(Boolean)
                .join(", ")}
            </span>
            {file.program && <strong className="block">{t("feed.program")}</strong>}
          </li>
        ))}
      </ul>
    </details>
  );
}

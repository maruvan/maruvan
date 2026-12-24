import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
  createContext,
  type MouseEvent,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useId,
  useState,
} from "react";
import { call, failureOf } from "../api/client.ts";
import type {
  FileContent,
  FileDetail,
  FileEntry,
  FileFolder,
  FilePlace,
  FilesAbout,
} from "../api/schema.ts";
import { Badge, Button, CopyButton, Loading, Problem } from "../components/basic.tsx";
import { SavedDocument } from "../components/document.tsx";
import { type RowProps, type Rows, Stream } from "../components/stream.tsx";
import { TYPING, useDraft } from "../draft.ts";
import { localDay } from "../format.ts";
import { useText } from "../i18n.ts";
import { Link, navigate, remember, useAddress, withQuery } from "../router.tsx";

const PAGE = 60;
/** A bigger picture is drawn only when its file is open. */
const THUMBNAIL = 10_000_000;
const SORTS = ["name", "size", "date", "type"] as const;
const TREE = "";

type Sort = (typeof SORTS)[number];
interface Order {
  sort: Sort;
  reverse: boolean;
}
/** An entry of a list and its place there, which "back" returns to. */
interface Row {
  entry: FileEntry;
  index: number;
}

const Capture = createContext("");

/** The files of a capture as a file manager (FR-VIEW-30 to FR-VIEW-33, ADR-0042). What is open
 * is in the address: every file has one that stays (FR-VIEW-05). */
export function Files({ capture }: { capture: string }) {
  const { t } = useText();
  const about = useQuery({
    queryKey: ["files", capture, "about"],
    queryFn: () => call("files", { path: { capture_id: capture } }),
  });
  if (about.isPending) return <p role="status">{t("project.opening")}</p>;
  if (about.isError) return <Problem error={about.error} />;
  return (
    <Capture value={capture}>
      <Manager key={capture} about={about.data} />
    </Capture>
  );
}

function orderOf(query: URLSearchParams): Order {
  const asked = query.get("sort");
  return {
    sort: SORTS.find((one) => one === asked) ?? "name",
    reverse: query.get("reverse") !== null,
  };
}

/** The address of a file or a folder. */
function hrefOf(capture: string, item: string | null, at: number | null = null): string {
  return withQuery({
    tab: null,
    q: null,
    capture,
    item,
    at: at === null ? null : String(at),
  });
}

/** What the address opens: a folder, a file, or what a search found. */
function Manager({ about }: { about: FilesAbout }) {
  const { t } = useText();
  const capture = useContext(Capture);
  const { query } = useAddress();
  const order = orderOf(query);
  const item = query.get("item") ?? about.start;
  const words = query.get("q");
  const open = useQuery({
    queryKey: ["files", capture, "item", item, order],
    queryFn: () =>
      call("file_item", { path: { capture_id: capture }, query: { item: item ?? "", ...order } }),
    enabled: item !== null,
    retry: false,
    placeholderData: keepPreviousData,
  });
  const detail = item === null ? undefined : open.data;
  const file = !words && detail && detail.type !== "folder" ? detail : null;
  const folder = words ? null : detail?.type === "folder" ? detail : null;
  const missing = failureOf(open.error).code === "not_found";
  const place = detail ? [...detail.path, detail] : [];
  const folders = (file ? file.path : place).map((one) => one.id);
  return (
    <div className={about.folders > 0 ? "files" : undefined}>
      {about.folders > 0 && <Tree about={about} here={words ? [] : folders} />}
      <div className="opened">
        {about.folders + about.files > 1 && (
          <>
            {!words && <Path place={place} at={detail?.place ?? null} top={about.start === null} />}
            {!file && <Bar words={words} order={order} tiles={query.get("show") === "tiles"} />}
          </>
        )}
        {open.isError &&
          (missing ? (
            <p className="note">
              {t("files.not_here")} <Link href={hrefOf(capture, null)}>{t("files.all")}</Link>
            </p>
          ) : (
            <Problem error={open.error} />
          ))}
        {open.isLoading && <Loading />}
        {file && detail?.id === item && <OneFile key={file.id} file={file} />}
        {!file && (words || item === null || folder) && (
          <List
            folder={folder}
            words={words}
            order={order}
            tiles={query.get("show") === "tiles"}
            at={Number(query.get("at") ?? 0) || 0}
          />
        )}
      </div>
    </div>
  );
}

// --- folders ------------------------------------------------------------------------------

/** The folders beside the list. What is inside one is asked for when it opens. */
function Tree({ about, here }: { about: FilesAbout; here: string[] }) {
  const { t } = useText();
  const [toggled, setToggled] = useState<Record<string, boolean>>({});
  // the folders at the top have no folder to open them; one of them can be the whole capture
  const top = useFolders(TREE, true);
  const branch = {
    here,
    isOpen: (id: string) => toggled[id] ?? (here.includes(id) || id === about.start),
    onToggle: (id: string, open: boolean) => setToggled((known) => ({ ...known, [id]: open })),
  };
  if (!top.data) return <div />;
  return (
    <nav aria-label={t("files.folders")} className="tree">
      <Branches folders={top.data.folders} total={top.data.total} {...branch} />
    </nav>
  );
}

interface Branch {
  /** The folders that lead to what is open, from the top. */
  here: string[];
  isOpen: (id: string) => boolean;
  onToggle: (id: string, open: boolean) => void;
}

function useFolders(parent: string, enabled: boolean) {
  const capture = useContext(Capture);
  return useQuery({
    queryKey: ["files", capture, "folders", parent],
    queryFn: () => call("file_folders", { path: { capture_id: capture }, query: { parent } }),
    enabled,
  });
}

function Branches({
  folders,
  total,
  ...branch
}: { folders: FileFolder[]; total: number } & Branch) {
  const { t } = useText();
  return (
    <ul>
      {folders.map((folder) => (
        <OneBranch key={folder.id} folder={folder} {...branch} />
      ))}
      {total > folders.length && (
        <li className="muted">{t("files.more_folders", { count: total - folders.length })}</li>
      )}
    </ul>
  );
}

function OneBranch({ folder, ...branch }: { folder: FileFolder } & Branch) {
  const { t } = useText();
  const capture = useContext(Capture);
  const open = folder.folders > 0 && branch.isOpen(folder.id);
  const inside = useFolders(folder.id, open);
  return (
    <li>
      <div className="branch">
        {folder.folders > 0 ? (
          <button
            type="button"
            aria-expanded={open}
            aria-label={t("files.inside", { name: folder.name })}
            onClick={() => branch.onToggle(folder.id, !open)}
          >
            <span aria-hidden="true" />
          </button>
        ) : (
          <span />
        )}
        <Link
          href={hrefOf(capture, folder.id)}
          aria-current={branch.here.at(-1) === folder.id ? "true" : undefined}
        >
          {folder.name}
        </Link>
      </div>
      {open && inside.isError && <Problem error={inside.error} />}
      {open && inside.data && (
        <Branches folders={inside.data.folders} total={inside.data.total} {...branch} />
      )}
    </li>
  );
}

/** Where the user is, from the top (FR-VIEW-30). */
function Path({
  place,
  at,
  top,
}: {
  place: FilePlace[];
  /** The place of the last one in its folder: a link to the folder opens it there. */
  at: number | null;
  /** The capture has more than one folder or file that is in no folder. */
  top: boolean;
}) {
  const { t } = useText();
  const capture = useContext(Capture);
  const last = place.at(-1);
  return (
    <nav aria-label={t("files.path")}>
      <ol className="path">
        {top && (
          <li>
            {last ? (
              <Link href={hrefOf(capture, null, place.length === 1 ? at : null)}>
                {t("files.all")}
              </Link>
            ) : (
              <span aria-current="page">{t("files.all")}</span>
            )}
          </li>
        )}
        {place.map((one, index) => (
          <li key={one.id}>
            {one === last ? (
              <span aria-current="page">{one.name}</span>
            ) : (
              <Link href={hrefOf(capture, one.id, index === place.length - 2 ? at : null)}>
                {one.name}
              </Link>
            )}
          </li>
        ))}
      </ol>
    </nav>
  );
}

// --- the list -----------------------------------------------------------------------------

function Bar({ words, order, tiles }: { words: string | null; order: Order; tiles: boolean }) {
  const { t } = useText();
  const id = useId();
  const [draft, setDraft] = useDraft(words);
  const change = (changes: Record<string, string | null>) =>
    navigate(withQuery({ at: null, ...changes }));
  useEffect(() => {
    if (draft.trim() === (words ?? "")) return;
    const timer = setTimeout(
      () =>
        // the search is one step of the history, not one for every word
        navigate(withQuery({ at: null, q: draft.trim() || null }), { replace: words !== null }),
      TYPING,
    );
    return () => clearTimeout(timer);
  }, [draft, words]);
  return (
    <search className="filter">
      <div className="field words">
        <label htmlFor={`${id}-q`}>{t("files.search")}</label>
        <input
          id={`${id}-q`}
          type="search"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
        />
      </div>
      <div className="field">
        <label htmlFor={`${id}-sort`}>{t("files.sort")}</label>
        <select
          id={`${id}-sort`}
          value={order.sort}
          onChange={(event) =>
            change({ sort: event.target.value === "name" ? null : event.target.value })
          }
        >
          {SORTS.map((one) => (
            <option key={one} value={one}>
              {t(`files.sort_${one}`)}
            </option>
          ))}
        </select>
      </div>
      <Button
        aria-pressed={order.reverse}
        onClick={() => change({ reverse: order.reverse ? null : "1" })}
      >
        {t("files.reverse")}
      </Button>
      <Button aria-pressed={tiles} onClick={() => change({ show: tiles ? null : "tiles" })}>
        {t("files.tiles")}
      </Button>
    </search>
  );
}

const keyOf = (row: Row) => String(row.index);
const lines = (rows: ReactNode[]) => <ul className="lines">{rows}</ul>;
const squares = (rows: ReactNode[]) => <ul className="tiles">{rows}</ul>;

function List({
  folder,
  words,
  order: { sort, reverse },
  tiles,
  at,
}: {
  /** None: the top, or the results of a search. */
  folder: FileDetail | null;
  words: string | null;
  order: Order;
  tiles: boolean;
  at: number;
}) {
  const { t, number, bytes, counted } = useText();
  const capture = useContext(Capture);
  const id = folder?.id ?? "";
  const load = useCallback(
    async (offset: number, limit: number): Promise<Rows<Row>> => {
      const page = await call("file_list", {
        path: { capture_id: capture },
        query: { ...(words ? { q: words } : { folder: id }), sort, reverse, offset, limit },
      });
      const rows = page.entries.map((entry, place) => ({ entry, index: page.offset + place }));
      return { total: page.total, offset: page.offset, rows };
    },
    [capture, id, words, sort, reverse],
  );
  const row = useCallback(
    (one: Row, props: RowProps) => (
      <Entry key={one.entry.id} row={one} props={props} tiles={tiles} />
    ),
    [tiles],
  );
  return (
    <Stream<Row>
      key={JSON.stringify([id, words, sort, reverse, tiles, at])}
      id={["files", capture, "list", id, words, sort, reverse]}
      load={load}
      size={PAGE}
      start={at}
      target={at > 0 ? String(at) : null}
      row={row}
      rowKey={keyOf}
      page={tiles ? squares : lines}
      className="stream"
      role="group"
      aria-label={words ? t("files.found") : (folder?.name ?? t("files.all"))}
      empty={<p>{t(words ? "files.none_found" : "files.none")}</p>}
      bar={(_, __, total) => (
        <p className="muted" role="status">
          {words
            ? t("files.found_count", { count: total, shown: number(total) })
            : folder
              ? [
                  folder.folders ? counted("folder", folder.folders) : null,
                  counted("file", folder.files ?? 0),
                  folder.size ? bytes(folder.size) : null,
                ]
                  .filter(Boolean)
                  .join(", ")
              : null}
        </p>
      )}
    />
  );
}

/** A file or a folder of the list. The whole of it is one link. */
function Entry({ row, props, tiles }: { row: Row; props: RowProps; tiles: boolean }) {
  const { t, day, bytes, named, counted } = useText();
  const { entry, index } = row;
  const capture = useContext(Capture);
  const href = hrefOf(capture, entry.id);
  const follow = (event: MouseEvent) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return;
    }
    event.preventDefault();
    remember(withQuery({ at: String(index) })); // "back" returns to this place of the list
    navigate(href);
  };
  const size = entry.size === null ? null : bytes(entry.size);
  const folder = entry.type === "folder";
  return (
    <li {...props} tabIndex={-1}>
      <a href={href} onClick={follow}>
        <Sign entry={entry} large={tiles} />
        <span className="name">
          {entry.name}
          {entry.path.length > 0 && (
            <span className="muted block">{entry.path.map((one) => one.name).join(" / ")}</span>
          )}
        </span>
        <span className="muted">
          {folder ? counted("file", entry.files ?? 0) : named("file_type", entry.type)}
        </span>
        <span className="muted number">{size}</span>
        {!tiles && <span className="muted">{entry.date && day(localDay(entry.date))}</span>}
      </a>
      <Marks entry={entry} label={t("files.marks")} />
    </li>
  );
}

function Marks({ entry, label }: { entry: FileEntry; label: string }) {
  const { t } = useText();
  const marks: [string, string][] = [];
  if (entry.state === "missing") marks.push(["warn", t("files.missing")]);
  if (entry.state === "record") marks.push(["active", t("files.record")]);
  if (entry.state === "lost") marks.push(["bad", t("files.lost")]);
  if (entry.differs) marks.push(["bad", t("files.differs")]);
  if (entry.program) marks.push(["warn", t("files.program")]);
  if (marks.length === 0) return null;
  return (
    <ul className="marks" aria-label={label}>
      {marks.map(([kind, words]) => (
        <li key={words}>
          <Badge kind={kind}>{words}</Badge>
        </li>
      ))}
    </ul>
  );
}

/** A picture itself in a tile; else the end of the name, as "PDF". */
function Sign({ entry, large }: { entry: FileEntry; large: boolean }) {
  const [broken, setBroken] = useState(false);
  if (large && entry.picture && !broken && entry.file_url && (entry.size ?? 0) <= THUMBNAIL) {
    return (
      <span className="sign">
        <img
          src={entry.file_url}
          alt=""
          loading="lazy"
          decoding="async"
          onError={() => setBroken(true)}
        />
      </span>
    );
  }
  const end = /\.([^.]{1,5})$/.exec(entry.name)?.[1] ?? "";
  return (
    <span className="sign" data-type={entry.type} aria-hidden="true">
      {entry.type === "folder" ? "" : end.toUpperCase()}
    </span>
  );
}

// --- one file -----------------------------------------------------------------------------

function OneFile({ file }: { file: FileDetail }) {
  const { t, named } = useText();
  const capture = useContext(Capture);
  const step = (one: FilePlace | null, words: string) =>
    one ? (
      <Link href={hrefOf(capture, one.id)} title={one.name}>
        {words}
      </Link>
    ) : null;
  return (
    <article className="one-file" aria-label={file.name}>
      <div className="head">
        <h2 className="wrap">{file.name}</h2>
        <Marks entry={file} label={t("files.marks")} />
      </div>
      <div className="actions">
        {file.file_url && (
          <a className="button plain" href={`${file.file_url}?download`} download>
            {t("files.download")}
          </a>
        )}
        {step(file.previous, t("feed.previous"))}
        {step(file.next, t("feed.next"))}
        {file.url && (
          <a href={file.url} target="_blank" rel="noreferrer noopener">
            {t("feed.original")}
          </a>
        )}
        <CopyButton text={location.origin + hrefOf(capture, file.id)} label={t("feed.copy_link")} />
      </div>
      {file.program && <p className="note">{t("feed.program")}</p>}
      {file.match === false && <p className="note bad">{t("files.differs_text")}</p>}
      {file.state === "missing" && (
        <p className="note">
          {t("files.missing_text")}
          {file.reason && ` (${named("skipped", file.reason)})`}
        </p>
      )}
      {file.state === "record" && <p className="note">{t("files.record_text")}</p>}
      {file.state === "lost" && <p className="note bad">{t("files.lost_text")}</p>}
      <Preview file={file} />
      {file.description && <p className="plain-text">{file.description}</p>}
      {file.others.length > 0 && <Others others={file.others} />}
      <Known file={file} />
    </article>
  );
}

/** The file itself, where a browser or this page can show it (FR-VIEW-31). */
function Preview({ file }: { file: FileDetail }) {
  const { t } = useText();
  const [broken, setBroken] = useState(false);
  const url = file.file_url;
  if (url === null) return null;
  const nothing = <p className="muted">{t("files.no_preview")}</p>;
  if (broken) return nothing;
  const fail = () => setBroken(true);
  switch (file.preview) {
    case "image":
      return (
        <a className="shown" href={url} target="_blank" rel="noopener">
          <img src={url} alt={file.name} onError={fail} />
        </a>
      );
    case "video":
      // biome-ignore lint/a11y/useMediaCaption: the source gives no captions
      return <video className="shown" src={url} controls aria-label={file.name} onError={fail} />;
    case "audio":
      // biome-ignore lint/a11y/useMediaCaption: the source gives no captions
      return <audio src={url} controls aria-label={file.name} onError={fail} />;
    case "pdf":
      // the viewer of the browser; it runs apart from this page
      if (!navigator.pdfViewerEnabled) return nothing;
      return <iframe src={`${url}#navpanes=0`} title={file.name} />;
    case "none":
      return nothing;
    default:
      return <Content item={file.id} name={file.name} />;
  }
}

function Content({ item, name }: { item: string; name: string }) {
  const { t, bytes } = useText();
  const capture = useContext(Capture);
  const content = useQuery({
    queryKey: ["files", capture, "content", item],
    queryFn: () => call("file_content", { path: { capture_id: capture }, query: { item } }),
    gcTime: 60_000,
  });
  if (content.isPending) return <Loading />;
  if (content.isError) return <Problem error={content.error} />;
  const { cut, size, kind } = content.data;
  return (
    <>
      {cut && (
        <p className="note">
          {kind === "table"
            ? t("files.cut_table", { count: content.data.rows.length })
            : t("files.cut", { size: bytes(size) })}
        </p>
      )}
      {/* biome-ignore lint/a11y/noNoninteractiveTabindex: a box that scrolls needs the keyboard */}
      <section className="content" aria-label={t("files.content", { name })} tabIndex={0}>
        <Shown content={content.data} />
      </section>
    </>
  );
}

function Shown({ content }: { content: FileContent }) {
  const { t } = useText();
  const capture = useContext(Capture);
  if (content.kind === "markdown") {
    return (
      <SavedDocument
        nodes={content.nodes}
        link={(item, children) => <Link href={hrefOf(capture, item)}>{children}</Link>}
      />
    );
  }
  if (content.kind === "table") {
    const [head, ...rows] = content.rows;
    if (!head) return <p className="muted">{t("files.empty")}</p>;
    return (
      <table className="cells">
        <thead>
          <tr>
            {head.map((cell, place) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: the cells of a saved table stay
              <th key={place} scope="col">
                {cell}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, line) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: the rows of a saved table stay
            <tr key={line}>
              {row.map((cell, place) => (
                // biome-ignore lint/suspicious/noArrayIndexKey: as above
                <td key={place}>{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    );
  }
  if (!content.text) return <p className="muted">{t("files.empty")}</p>;
  return <pre>{content.text}</pre>;
}

/** The same document in other formats, such as those that Google Drive gives. */
function Others({ others }: { others: FileEntry[] }) {
  const { t, bytes } = useText();
  const capture = useContext(Capture);
  return (
    <section>
      <h3>{t("files.others")}</h3>
      <ul>
        {others.map((one) => (
          <li key={one.id}>
            <Link href={hrefOf(capture, one.id)}>{one.name}</Link>{" "}
            {one.size !== null && <span className="muted">{bytes(one.size)}</span>}
          </li>
        ))}
      </ul>
    </section>
  );
}

/** Everything that is known of the file (FR-VIEW-32). */
function Known({ file }: { file: FileDetail }) {
  const { t, date, bytes, number, named } = useText();
  const exact = (size: number) =>
    `${bytes(size)} (${t("files.bytes", { count: size, shown: number(size) })})`;
  const type = named("file_type", file.type);
  const rows: [string, ReactNode][] = [
    [t("files.type"), file.mime ? `${type}, ${file.mime}` : type],
    [t("files.size"), file.size !== null && exact(file.size)],
    [
      t("files.listed_size"),
      file.listed_size !== null && file.listed_size !== file.size && exact(file.listed_size),
    ],
    // storages give one date, which most of them take from the last change
    [
      file.edited_at ? t("files.created") : t("files.date"),
      file.created_at && date(file.created_at),
    ],
    [t("files.edited"), file.edited_at && date(file.edited_at)],
    [t("files.author"), file.author],
    [t("files.address"), file.address],
    [t("files.sha256"), file.sha256 && <code className="wrap">{file.sha256}</code>],
    ...file.source_checksums.map(({ name, value }): [string, ReactNode] => [
      t("files.source_checksum", { name }),
      <code key={name} className="wrap">
        {value}
      </code>,
    ]),
    [
      t("files.compared"),
      file.state === "saved" &&
        (file.match === true ? (
          <Badge kind="good">{t("files.same")}</Badge>
        ) : file.match === false ? (
          <Badge kind="bad">{t("files.differs")}</Badge>
        ) : (
          t("files.not_compared")
        )),
    ],
    [t("files.saved_as"), file.saved_as],
  ];
  return (
    <section>
      <h3>{t("files.known")}</h3>
      <dl>
        {rows.map(
          ([name, value]) =>
            value && (
              <div key={name}>
                <dt>{name}</dt>
                <dd className="wrap">{value}</dd>
              </div>
            ),
        )}
      </dl>
      <details>
        <summary>{t("files.fields")}</summary>
        <div className="code">
          <pre>{JSON.stringify(file.entity, null, 2)}</pre>
        </div>
      </details>
    </section>
  );
}

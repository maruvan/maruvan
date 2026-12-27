import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
  type ComponentType,
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useMemo,
  useState,
} from "react";
import { call, failureOf } from "../api/client.ts";
import type {
  FileDetail,
  FileEntry,
  FileFolder,
  FileOwner,
  FilePlace,
  FilesAbout,
  Operations,
} from "../api/schema.ts";
import { Badge, Button, CopyButton, Loading, Problem } from "../components/basic.tsx";
import { Field, WordsField } from "../components/filter.tsx";
import { Content, Preview } from "../components/preview.tsx";
import { type RowProps, type Rows, Stream } from "../components/stream.tsx";
import { Opened as OpenedProject, useChangeMarks, Versions } from "../components/versions.tsx";
import { localDay } from "../format.ts";
import { useText } from "../i18n.ts";
import { Link, navigate, onlyQuery, openRow, useAddress, withQuery } from "../router.tsx";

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
type Type = FileEntry["type"];
/** What the address says of a list, or what it need not say. */
interface Look {
  order: Order;
  tiles: boolean;
  type: Type | null;
}

type In = { capture_id: string };

/** What the server says of the files that the source had, and of those of the package. */
const SAVED = {
  about: (path: In): Promise<FilesAbout> => call("files", { path }),
  list: (path: In, query: Operations["file_list"]["query"]) => call("file_list", { path, query }),
  folders: (path: In, query: Operations["file_folders"]["query"]) =>
    call("file_folders", { path, query }),
  item: (path: In, query: Operations["file_item"]["query"]) => call("file_item", { path, query }),
  content: (path: In, query: Operations["file_content"]["query"]) =>
    call("file_content", { path, query }),
};
const PACKAGED: typeof SAVED = {
  about: (path) => call("package", { path }),
  list: (path, query) => call("package_list", { path, query }),
  folders: (path, query) => call("package_folders", { path, query }),
  item: (path, query) => call("package_item", { path, query }),
  content: (path, query) => call("package_content", { path, query }),
};

type Part = ComponentType<{ capture: string; file: FileDetail }>;
interface Shelf {
  capture: string;
  /** The files of the package, which have a tab of their own (FR-VIEW-60). */
  packaged: boolean;
  ask: typeof SAVED;
  /** What opens a WARC file and the job log. */
  Inside?: Part;
  /** One record of a WARC file, which the address names; it stands in the place of the file. */
  Record?: Part;
}

const Shelf = createContext<Shelf>({ capture: "", packaged: false, ask: SAVED });
/** The address of a post that a file belongs to. Only the media library of a site has it. */
const PostAddress = createContext<((post: FileOwner) => string) | null>(null);

/** The files of a capture as a file manager (FR-VIEW-30 to FR-VIEW-33, ADR-0042). What is open
 * is in the address: every file has one that stays (FR-VIEW-05). */
export function Files({ capture }: { capture: string }) {
  const shelf = useMemo(() => ({ capture, packaged: false, ask: SAVED }), [capture]);
  return <Opened shelf={shelf} />;
}

/** The files of the package itself, with what shows those that this page does not know. */
export function PackageFiles({
  capture,
  Inside,
  Record,
}: { capture: string } & Required<Pick<Shelf, "Inside" | "Record">>) {
  const shelf = useMemo(
    () => ({ capture, packaged: true, ask: PACKAGED, Inside, Record }),
    [capture, Inside, Record],
  );
  return <Opened shelf={shelf} />;
}

function Opened({ shelf }: { shelf: Shelf }) {
  const { t } = useText();
  const about = useQuery({
    queryKey: keyIn(shelf, "about"),
    queryFn: () => shelf.ask.about({ capture_id: shelf.capture }),
  });
  if (about.isPending) return <p role="status">{t("project.opening")}</p>;
  if (about.isError) return <Problem error={about.error} />;
  return (
    <Shelf value={shelf}>
      <Manager key={shelf.capture} about={about.data} />
    </Shelf>
  );
}

const keyIn = ({ packaged, capture }: Shelf, ...what: unknown[]) => [
  packaged ? "package" : "files",
  capture,
  ...what,
];

/** The media library of a site from its CMS (FR-VIEW-43, ADR-0043): files without folders,
 * the newest first, as pictures. */
export function Library({
  capture,
  postAddress,
}: {
  capture: string;
  postAddress: (post: FileOwner) => string;
}) {
  return (
    <PostAddress value={postAddress}>
      <Files capture={capture} />
    </PostAddress>
  );
}

const FOLDERS: Look = { order: { sort: "name", reverse: false }, tiles: false, type: null };
const LIBRARY: Look = { order: { sort: "date", reverse: true }, tiles: true, type: null };

function useUsual(): Look {
  return useContext(PostAddress) ? LIBRARY : FOLDERS;
}

function lookOf(query: URLSearchParams, usual: Look, about: FilesAbout): Look {
  const [sort, reverse, show, type] = ["sort", "reverse", "show", "type"].map((name) =>
    query.get(name),
  );
  return {
    order: {
      sort: SORTS.find((one) => one === sort) ?? usual.order.sort,
      reverse: reverse ? reverse !== "0" : usual.order.reverse,
    },
    tiles: show ? show === "tiles" : usual.tiles,
    type: usual === LIBRARY ? (typesOf(about).find((one) => one === type) ?? null) : null,
  };
}

const typesOf = (about: FilesAbout) => Object.keys(about.types) as Type[];

/** The address of a file or a folder. */
function hrefOf(shelf: Shelf, item: string | null, at: number | null = null): string {
  // a page that a search found is of the file that is open
  const place = { capture: shelf.capture, item, page: null, at: at === null ? null : String(at) };
  if (shelf.packaged) {
    // what a WARC file and the log keep there is not for another file
    const inside = { record: null, url: null, kind: null, part: null };
    return withQuery({ ...inside, tab: "package", q: null, ...place });
  }
  return withQuery({ tab: null, q: null, ...place });
}

/** The address of a file of the package, or of a record in it. */
export const inPackage = (capture: string, item: string | null, record: string | null = null) =>
  onlyQuery({ tab: "package", capture, item, record });

/** What the address opens: a folder, a file, or what a search found. */
function Manager({ about }: { about: FilesAbout }) {
  const { t } = useText();
  const shelf = useContext(Shelf);
  const { query } = useAddress();
  const usual = useUsual();
  const look = lookOf(query, usual, about);
  const { order, type } = look;
  const item = query.get("item") ?? about.start;
  const words = query.get("q");
  const record = query.get("record");
  const open = useQuery({
    queryKey: keyIn(shelf, "item", item, order, type),
    queryFn: () =>
      shelf.ask.item({ capture_id: shelf.capture }, { item: item ?? "", ...order, type }),
    enabled: item !== null,
    retry: false,
    placeholderData: keepPreviousData,
  });
  const detail = item === null ? undefined : open.data;
  const file = !words && detail && detail.type !== "folder" ? detail : null;
  const folder = words ? null : detail?.type === "folder" ? detail : null;
  const listed = !file && usual === LIBRARY; // it has one list and nothing above it
  const missing = failureOf(open.error).code === "not_found";
  const place = detail ? [...detail.path, detail] : [];
  const folders = (file ? file.path : place).map((one) => one.id);
  return (
    <div className={about.folders > 0 ? "files" : undefined}>
      {about.folders > 0 && <Tree about={about} here={words ? [] : folders} />}
      <div className="opened">
        {!file &&
          about.away.map((one) => (
            <p key={one.capture_id} className="note">
              {t("files.away_all", { count: one.files, capture: one.capture_id })}
            </p>
          ))}
        {about.folders + about.files > 1 && (
          <>
            {!words && !listed && (
              <Path place={place} at={detail?.place ?? null} top={about.start === null} />
            )}
            {!file && <Bar about={about} words={words} look={look} />}
          </>
        )}
        {open.isError &&
          (missing ? (
            <p className="note">
              {t("files.not_here")} <Link href={hrefOf(shelf, null)}>{t("files.all")}</Link>
            </p>
          ) : (
            <Problem error={open.error} />
          ))}
        {open.isLoading && <Loading />}
        {file &&
          detail?.id === item &&
          (record && shelf.Record && file.preview === "records" ? (
            <shelf.Record capture={shelf.capture} file={file} />
          ) : (
            <OneFile key={file.id} file={file} />
          ))}
        {!file && (words || item === null || folder) && (
          <List
            about={about}
            folder={folder}
            words={words}
            look={look}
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
  const shelf = useContext(Shelf);
  return useQuery({
    queryKey: keyIn(shelf, "folders", parent),
    queryFn: () => shelf.ask.folders({ capture_id: shelf.capture }, { parent }),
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
  const shelf = useContext(Shelf);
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
          href={hrefOf(shelf, folder.id)}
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
  const shelf = useContext(Shelf);
  const last = place.at(-1);
  return (
    <nav aria-label={t("files.path")}>
      <ol className="path">
        {top && (
          <li>
            {last ? (
              <Link href={hrefOf(shelf, null, place.length === 1 ? at : null)}>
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
              <Link href={hrefOf(shelf, one.id, index === place.length - 2 ? at : null)}>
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

/** A search is one step of the history, not one for every word. */
const searchFor = (words: string | null) =>
  navigate(withQuery({ at: null, q: words }), {
    replace: new URLSearchParams(location.search).has("q"),
  });

function Bar({
  about,
  words,
  look: { order, tiles, type },
}: {
  about: FilesAbout;
  words: string | null;
  look: Look;
}) {
  const { t, named, number } = useText();
  const usual = useUsual();
  const shelf = useContext(Shelf);
  const library = usual === LIBRARY;
  const change = (changes: Record<string, string | null>) =>
    navigate(withQuery({ at: null, ...changes }));
  return (
    <search className="filter">
      <WordsField
        label={t(library ? "files.search_name" : "files.search")}
        value={words}
        apply={searchFor}
      />
      {library && (
        <Field label={t("files.type")}>
          {(id) => (
            <select
              id={id}
              value={type ?? ""}
              onChange={(event) => change({ type: event.target.value || null })}
            >
              <option value="">{t("files.type_any")}</option>
              {typesOf(about).map((one) => (
                <option key={one} value={one}>
                  {`${named("file_type", one)} (${number(about.types[one] ?? 0)})`}
                </option>
              ))}
            </select>
          )}
        </Field>
      )}
      <Field label={t("files.sort")}>
        {(id) => (
          <select
            id={id}
            value={order.sort}
            onChange={(event) =>
              change({ sort: event.target.value === usual.order.sort ? null : event.target.value })
            }
          >
            {SORTS.filter((one) => one !== "date" || !shelf.packaged).map((one) => (
              <option key={one} value={one}>
                {t(`files.sort_${one}`)}
              </option>
            ))}
          </select>
        )}
      </Field>
      <Button
        aria-pressed={order.reverse}
        onClick={() =>
          change({
            reverse: !order.reverse === usual.order.reverse ? null : order.reverse ? "0" : "1",
          })
        }
      >
        {t("files.reverse")}
      </Button>
      <Button
        aria-pressed={tiles}
        onClick={() => change({ show: !tiles === usual.tiles ? null : tiles ? "list" : "tiles" })}
      >
        {t("files.tiles")}
      </Button>
    </search>
  );
}

const keyOf = (one: FileEntry) => one.id;
const lines = (rows: ReactNode[]) => <ul className="lines">{rows}</ul>;
const squares = (rows: ReactNode[]) => <ul className="tiles">{rows}</ul>;

function List({
  about,
  folder,
  words,
  look: {
    order: { sort, reverse },
    tiles,
    type,
  },
  at,
}: {
  about: FilesAbout;
  /** None: the top, or the results of a search. */
  folder: FileDetail | null;
  words: string | null;
  look: Look;
  at: number;
}) {
  const { t, number, bytes, counted } = useText();
  const shelf = useContext(Shelf);
  const id = folder?.id ?? "";
  const load = useCallback(
    async (offset: number, limit: number): Promise<Rows<FileEntry>> => {
      const page = await shelf.ask.list(
        { capture_id: shelf.capture },
        { ...(words ? { q: words } : { folder: id }), type, sort, reverse, offset, limit },
      );
      return { total: page.total, offset: page.offset, rows: page.entries };
    },
    [shelf, id, words, type, sort, reverse],
  );
  const row = useCallback(
    (one: FileEntry, props: RowProps, index: number) => (
      <Entry key={one.id} entry={one} index={index} props={props} tiles={tiles} />
    ),
    [tiles],
  );
  const filtered = Boolean(words || type);
  return (
    <Stream<FileEntry>
      key={JSON.stringify([id, words, type, sort, reverse, tiles, at])}
      id={keyIn(shelf, "list", id, words, type, sort, reverse)}
      load={load}
      size={PAGE}
      start={at}
      target={at > 0 ? at : null}
      row={row}
      rowKey={keyOf}
      page={tiles ? squares : lines}
      className="stream"
      role="group"
      aria-label={words ? t("files.found") : (folder?.name ?? t("files.all"))}
      empty={<p>{t(filtered ? "files.none_found" : "files.none")}</p>}
      bar={(_, __, total) => (
        <p className="muted" role="status">
          {filtered
            ? t("files.found_count", { count: total, shown: number(total) })
            : folder
              ? [
                  folder.folders ? counted("folder", folder.folders) : null,
                  counted("file", folder.files ?? 0),
                  folder.size ? bytes(folder.size) : null,
                ]
                  .filter(Boolean)
                  .join(", ")
              : [counted("file", about.files), about.bytes ? bytes(about.bytes) : null]
                  .filter(Boolean)
                  .join(", ")}
        </p>
      )}
    />
  );
}

/** A file or a folder of the list. The whole of it is one link. */
function Entry({
  entry,
  index,
  props,
  tiles,
}: {
  entry: FileEntry;
  /** Its place in the list, which "back" returns to. */
  index: number;
  props: RowProps;
  tiles: boolean;
}) {
  const { t, day, bytes, named, counted } = useText();
  const shelf = useContext(Shelf);
  const href = hrefOf(shelf, entry.id);
  const size = entry.size === null ? null : bytes(entry.size);
  const folder = entry.type === "folder";
  return (
    <li {...props} tabIndex={-1}>
      <a href={href} onClick={(event) => openRow(event, index, href)}>
        <Sign entry={entry} large={tiles} />
        <span className="name">
          {entry.name}
          {entry.path.length > 0 && (
            <span className="muted block">{entry.path.map((one) => one.name).join(" / ")}</span>
          )}
        </span>
        <span className="muted">
          {folder
            ? counted("file", entry.files ?? 0)
            : entry.role
              ? named("role", entry.role)
              : named("file_type", entry.type)}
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
  const changes = useChangeMarks(entry.objects);
  const marks: [string, string][] = [];
  if (entry.state === "missing") marks.push(["warn", t("files.missing")]);
  if (entry.state === "lost") marks.push(["bad", t("files.lost")]);
  if (entry.state === "extra") marks.push(["warn", t("package.extra")]);
  if (entry.state === "away") marks.push(["warn", t("files.away")]);
  if (entry.differs) marks.push(["bad", t("files.differs")]);
  if (entry.program) marks.push(["warn", t("files.program")]);
  marks.push(...changes);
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
  return (
    <span className="sign" data-type={entry.type} aria-hidden="true">
      {entry.ending.length <= 5 && entry.ending.toUpperCase()}
    </span>
  );
}

// --- one file -----------------------------------------------------------------------------

function OneFile({ file }: { file: FileDetail }) {
  const { t, named } = useText();
  const shelf = useContext(Shelf);
  const page = useAddress().query.get("page");
  const step = (one: FilePlace | null, words: string) =>
    one ? (
      <Link href={hrefOf(shelf, one.id)} title={one.name}>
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
        <CopyButton text={location.origin + hrefOf(shelf, file.id)} label={t("feed.copy_link")} />
      </div>
      <Versions key={file.id} objects={file.objects} always marked={false} />
      {file.program && <p className="note">{t("feed.program")}</p>}
      {file.match === false && (
        <p className="note bad">{t(shelf.packaged ? "package.differs" : "files.differs_text")}</p>
      )}
      {file.state === "missing" && (
        <p className="note">
          {t("files.missing_text")}
          {file.reason && ` (${named("skipped", file.reason)})`}
        </p>
      )}
      {file.state === "extra" && <p className="note">{t("package.extra_text")}</p>}
      {file.state === "lost" && <p className="note bad">{t("files.lost_text")}</p>}
      {file.state === "away" && (
        <p className="note">{t("files.away_text", { capture: file.held_by })}</p>
      )}
      {file.file_url &&
        (shelf.Inside && (file.preview === "records" || file.preview === "log") ? (
          <shelf.Inside capture={shelf.capture} file={file} />
        ) : (
          <Preview url={file.file_url} name={file.name} kind={file.preview} page={page}>
            <Content
              id={keyIn(shelf, "content", file.id)}
              load={() => shelf.ask.content({ capture_id: shelf.capture }, { item: file.id })}
              name={file.name}
              link={(item, children) => <Link href={hrefOf(shelf, item)}>{children}</Link>}
            />
          </Preview>
        ))}
      {file.description && <p className="plain-text">{file.description}</p>}
      {file.others.length > 0 && <Others others={file.others} />}
      <Known file={file} />
    </article>
  );
}

/** The same document in other formats, such as those that Google Drive gives. */
function Others({ others }: { others: FileEntry[] }) {
  const { t, bytes } = useText();
  const shelf = useContext(Shelf);
  return (
    <section>
      <h3>{t("files.others")}</h3>
      <ul>
        {others.map((one) => (
          <li key={one.id}>
            <Link href={hrefOf(shelf, one.id)}>{one.name}</Link>{" "}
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
  const postAddress = useContext(PostAddress);
  const { capture, packaged } = useContext(Shelf);
  const { captures } = useContext(OpenedProject);
  // the package that has the content: of an incremental capture it may be one before it
  const holder = file.held_by ?? capture;
  const held = captures.find((one) => one.capture_id === file.held_by);
  const exact = (size: number) =>
    `${bytes(size)} (${t("files.bytes", { count: size, shown: number(size) })})`;
  const type = named("file_type", file.type);
  const notCompared = !packaged
    ? "files.not_compared"
    : file.sha256
      ? "package.not_compared"
      : "package.no_checksum";
  const rows: [string, ReactNode][] = [
    [t("package.role"), file.role && named("role", file.role)],
    [t("files.type"), file.mime ? `${type}, ${file.mime}` : type],
    [t("files.size"), file.size !== null && exact(file.size)],
    [
      t(packaged ? "package.listed_size" : "files.listed_size"),
      file.listed_size !== null && file.listed_size !== file.size && exact(file.listed_size),
    ],
    // storages give one date, which most of them take from the last change
    [
      file.edited_at ? t("files.created") : t("files.date"),
      file.created_at && date(file.created_at),
    ],
    [t("files.edited"), file.edited_at && date(file.edited_at)],
    [t("files.author"), file.author],
    [
      t("files.owner"),
      file.owner && postAddress && (
        <Link href={postAddress(file.owner)}>{file.owner.name ?? t("posts.untitled")}</Link>
      ),
    ],
    [t("files.address"), file.address],
    [t("package.schema"), file.format],
    [
      t(packaged ? "package.sha256" : "files.sha256"),
      file.sha256 && <code className="wrap">{file.sha256}</code>,
    ],
    ...file.source_checksums.map(({ name, value }): [string, ReactNode] => [
      t("files.source_checksum", { name }),
      <code key={name} className="wrap">
        {value}
      </code>,
    ]),
    [
      t("files.compared"),
      (file.state === "saved" || file.state === "extra") &&
        (file.match === true ? (
          <Badge kind="good">{t(packaged ? "package.same" : "files.same")}</Badge>
        ) : file.match === false ? (
          <Badge kind="bad">{t("files.differs")}</Badge>
        ) : (
          t(notCompared)
        )),
    ],
    [
      t("files.held_by"),
      held ? (
        <Link key="held" href={onlyQuery({ capture: held.capture_id, item: file.id })}>
          {held.finished_at ? date(held.finished_at) : held.capture_id}
        </Link>
      ) : (
        file.held_by
      ),
    ],
    [
      t("files.saved_as"),
      file.saved_as &&
        (packaged || file.state !== "saved" ? (
          file.saved_as
        ) : (
          <Link href={inPackage(holder, file.saved_as)}>{file.saved_as}</Link>
        )),
    ],
    [
      t("files.record_of"),
      file.record && (
        <Link href={inPackage(holder, file.record.file, file.record.record)}>
          {t("files.to_record")}
        </Link>
      ),
    ],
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
      {Object.keys(file.entity).length > 0 && (
        <details>
          <summary>{t("files.fields")}</summary>
          <div className="code">
            <pre>{JSON.stringify(file.entity, null, 2)}</pre>
          </div>
        </details>
      )}
    </section>
  );
}

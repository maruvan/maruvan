import { type QueryKey, useQuery } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import type { FileContent } from "../api/schema.ts";
import { useText } from "../i18n.ts";
import { Loading, Problem } from "./basic.tsx";
import { SavedDocument } from "./document.tsx";

/** A saved file itself, where a browser or this page can show it (FR-VIEW-31). */
export function Preview({
  url,
  name,
  kind,
  page = null,
  children,
}: {
  /** Of the server that has only files. */
  url: string;
  name: string;
  kind: string;
  /** Where to open a PDF. */
  page?: string | null;
  /** What shows a text, a document or a table, which come as data. */
  children: ReactNode;
}) {
  const { t } = useText();
  const [broken, setBroken] = useState(false);
  const nothing = <p className="muted">{t("files.no_preview")}</p>;
  if (broken) return nothing;
  const fail = () => setBroken(true);
  const at = page && /^\d+$/.test(page) ? `page=${page}&` : "";
  switch (kind) {
    case "image":
      return (
        <a className="shown" href={url} target="_blank" rel="noopener">
          <img src={url} alt={name} onError={fail} />
        </a>
      );
    case "video":
      // biome-ignore lint/a11y/useMediaCaption: the source gives no captions
      return <video className="shown" src={url} controls aria-label={name} onError={fail} />;
    case "audio":
      // biome-ignore lint/a11y/useMediaCaption: the source gives no captions
      return <audio src={url} controls aria-label={name} onError={fail} />;
    case "pdf":
      // the viewer of the browser; it runs apart from this page
      if (!navigator.pdfViewerEnabled) return nothing;
      return <iframe src={`${url}#${at}navpanes=0`} title={name} />;
    case "none":
      return nothing;
    default:
      return children;
  }
}

/** The beginning of a text, a Markdown document or a table. */
export function Content({
  id,
  load,
  name,
  link = (_, children) => children,
}: {
  /** Names the content for the cache. */
  id: QueryKey;
  load: () => Promise<FileContent>;
  name: string;
  /** A link of a document to another file of the capture. */
  link?: (item: string, children: ReactNode) => ReactNode;
}) {
  const { t, bytes } = useText();
  const content = useQuery({ queryKey: id, queryFn: load, gcTime: 60_000 });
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
        <Shown content={content.data} link={link} />
      </section>
    </>
  );
}

function Shown({
  content,
  link,
}: {
  content: FileContent;
  link: (item: string, children: ReactNode) => ReactNode;
}) {
  const { t } = useText();
  if (content.kind === "markdown") return <SavedDocument nodes={content.nodes} link={link} />;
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

import { Fragment, type ReactNode } from "react";
import type { FeedRun, FileNode } from "../api/schema.ts";
import { useText } from "../i18n.ts";

/** Words with their marks: bold, a link and so on. */
export function marked(run: FeedRun): ReactNode {
  let shown: ReactNode = run.text;
  for (const mark of run.marks) {
    if (mark === "bold") shown = <strong>{shown}</strong>;
    else if (mark === "italic") shown = <em>{shown}</em>;
    else if (mark === "underline") shown = <u>{shown}</u>;
    else if (mark === "strike") shown = <s>{shown}</s>;
    else if (mark === "code") shown = <code>{shown}</code>;
    else shown = <mark>{shown}</mark>;
  }
  return shown;
}

/** A line of words with their marks. */
export function Runs({ runs }: { runs: FeedRun[] }) {
  return runs.map((run, place) => (
    // biome-ignore lint/suspicious/noArrayIndexKey: a text does not change
    <span key={place}>{marked(run)}</span>
  ));
}

/** A link into the capture, made by the screen that shows the document. */
export type ItemLink = (item: string, children: ReactNode) => ReactNode;

/** A saved document. It comes as data and never as HTML (NFR-SEC-02, ADR-0042). */
export function SavedDocument({
  nodes,
  link,
  under = 3,
}: {
  nodes: FileNode[];
  link: ItemLink;
  /** The rank of the heading that the document stands under. */
  under?: 1 | 3;
}) {
  return (
    <div className="document">
      <Nodes nodes={nodes} link={link} under={under} />
    </div>
  );
}

interface Around {
  link: ItemLink;
  under: number;
}

function Nodes({ nodes, ...around }: { nodes: FileNode[] } & Around) {
  return nodes.map((node, place) => (
    // biome-ignore lint/suspicious/noArrayIndexKey: a document does not change
    <Node key={place} node={node} {...around} />
  ));
}

function Node({ node, link, under }: { node: FileNode } & Around) {
  const { t } = useText();
  const words = node.runs.map((run, place) => (
    // biome-ignore lint/suspicious/noArrayIndexKey: a document does not change
    <Fragment key={place}>
      <Words run={run} link={link} />
    </Fragment>
  ));
  const inside = <Nodes nodes={node.children} link={link} under={under} />;
  switch (node.kind) {
    case "heading": {
      // the page has headings of its own above it
      const rank = Math.min(6, Math.max(3, node.level + under));
      const Heading = `h${rank}` as "h3" | "h4" | "h5" | "h6";
      return <Heading data-level={node.level}>{words}</Heading>;
    }
    case "code":
      return <pre>{words}</pre>;
    case "quote":
      return <blockquote>{inside}</blockquote>;
    case "list":
      return node.ordered ? <ol start={node.start}>{inside}</ol> : <ul>{inside}</ul>;
    case "item":
      return <li>{inside}</li>;
    case "table": {
      const rows = node.children.filter((one) => one.kind === "row");
      const others = node.children.filter((one) => one.kind !== "row");
      return (
        <div className="wide-table">
          <Nodes nodes={others} link={link} under={under} />
          <table>
            <tbody>
              <Nodes nodes={rows} link={link} under={under} />
            </tbody>
          </table>
        </div>
      );
    }
    case "row":
      return <tr>{inside}</tr>;
    case "cell": {
      const Cell = node.header ? "th" : "td";
      return (
        <Cell colSpan={node.columns} rowSpan={node.rows}>
          {inside}
        </Cell>
      );
    }
    case "caption":
      return <p className="caption">{words}</p>;
    case "image": {
      const [about] = node.runs;
      const picture = <img src={node.file_url ?? ""} alt={about?.text || t("files.picture")} />;
      // a picture can be a link to something else than itself
      const target = about?.item ?? (about?.href ? null : node.item);
      if (target) return <p>{link(target, picture)}</p>;
      return <p>{about?.href ? <Outside href={about.href}>{picture}</Outside> : picture}</p>;
    }
    case "video":
      return (
        // biome-ignore lint/a11y/useMediaCaption: the source gives no captions
        <video
          src={node.file_url ?? ""}
          controls
          preload="metadata"
          aria-label={node.runs[0]?.text || t("file_type.video")}
        />
      );
    case "audio":
      return (
        // biome-ignore lint/a11y/useMediaCaption: the source gives no captions
        <audio
          src={node.file_url ?? ""}
          controls
          preload="metadata"
          aria-label={node.runs[0]?.text || t("file_type.audio")}
        />
      );
    case "rule":
      return <hr />;
    default:
      return <p>{words}</p>;
  }
}

function Words({ run, link }: { run: FeedRun; link: ItemLink }) {
  const shown = marked(run);
  if (run.item) return link(run.item, shown);
  return run.href ? <Outside href={run.href}>{shown}</Outside> : shown;
}

/** A link out of the capture. */
function Outside({ href, children }: { href: string; children: ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noreferrer noopener">
      {children}
    </a>
  );
}

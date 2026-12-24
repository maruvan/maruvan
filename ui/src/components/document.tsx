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

/** A link into the capture, made by the screen that shows the document. */
export type ItemLink = (item: string, children: ReactNode) => ReactNode;

/** A saved document. It comes as data and never as HTML (NFR-SEC-02, ADR-0042). */
export function SavedDocument({ nodes, link }: { nodes: FileNode[]; link: ItemLink }) {
  return (
    <div className="document">
      <Nodes nodes={nodes} link={link} />
    </div>
  );
}

function Nodes({ nodes, link }: { nodes: FileNode[]; link: ItemLink }) {
  return nodes.map((node, place) => (
    // biome-ignore lint/suspicious/noArrayIndexKey: a document does not change
    <Node key={place} node={node} link={link} />
  ));
}

function Node({ node, link }: { node: FileNode; link: ItemLink }) {
  const { t } = useText();
  const words = node.runs.map((run, place) => (
    // biome-ignore lint/suspicious/noArrayIndexKey: a document does not change
    <Fragment key={place}>
      <Words run={run} link={link} />
    </Fragment>
  ));
  const inside = <Nodes nodes={node.children} link={link} />;
  switch (node.kind) {
    case "heading": {
      // the page has headings of its own above it
      const Heading = `h${Math.min(6, node.level + 3)}` as "h4" | "h5" | "h6";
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
    case "table":
      return (
        <div className="wide-table">
          <table>
            <tbody>{inside}</tbody>
          </table>
        </div>
      );
    case "row":
      return <tr>{inside}</tr>;
    case "cell":
      return node.header ? <th>{inside}</th> : <td>{inside}</td>;
    case "image": {
      const picture = (
        <img src={node.file_url ?? ""} alt={node.runs[0]?.text ?? t("files.picture")} />
      );
      return <p>{node.item ? link(node.item, picture) : picture}</p>;
    }
    case "rule":
      return <hr />;
    default:
      return <p>{words}</p>;
  }
}

function Words({ run, link }: { run: FeedRun; link: ItemLink }) {
  const shown = marked(run);
  if (run.item) return link(run.item, shown);
  if (!run.href) return shown;
  return (
    <a href={run.href} target="_blank" rel="noreferrer noopener">
      {shown}
    </a>
  );
}

import { Fragment, type ReactNode } from "react";
import type { DiffItem, DiffRun, ObjectEvent } from "../api/schema.ts";
import { useText } from "../i18n.ts";

/** How each way to differ looks. */
export const LOOKS: Record<ObjectEvent["event"], string> = {
  new: "good",
  changed: "active",
  gone: "bad",
  returned: "good",
  missing: "warn",
  seen: "plain",
};

/** What differs between two versions of an object. The places in its text are the children. */
export function What({
  before,
  after,
  fields,
  attachments,
  children,
}: Pick<DiffItem, "before" | "after" | "fields" | "attachments"> & { children: ReactNode }) {
  const { t, bytes } = useText();
  const size = (side: typeof before) => side?.file?.size ?? null;
  const [was, is] = [size(before), size(after)];
  const names = (list: { title: string | null; native_id: string }[]) =>
    list.map((one) => one.title ?? one.native_id).join(", ");
  return (
    <>
      {fields.includes("title") && (
        <p>
          {before?.title
            ? t("changes.title_was", { title: before.title })
            : t("changes.title_none")}
        </p>
      )}
      {fields.includes("content") && (
        <p>
          {was !== null && is !== null && was !== is
            ? t("changes.content_size", { before: bytes(was), after: bytes(is) })
            : t("changes.content")}
        </p>
      )}
      {attachments && attachments.added.length > 0 && (
        <p>{t("changes.added", { names: names(attachments.added) })}</p>
      )}
      {attachments && attachments.removed.length > 0 && (
        <p>{t("changes.removed", { names: names(attachments.removed) })}</p>
      )}
      {fields.includes("text") && <div className="words-changed">{children}</div>}
    </>
  );
}

/** Where a text differs, each place with a few words around it. */
export function Places({ places }: { places: DiffRun[][] }) {
  return places.map((runs, n) => (
    // biome-ignore lint/suspicious/noArrayIndexKey: a text does not change
    <p key={n}>
      {runs.map((run, at) => {
        const key = `${at} ${run.op}`;
        if (run.op === "same") return <span key={key}>{run.text}</span>;
        // the space after the last word is not a part of what changed
        const words = run.text.trimEnd();
        const Mark = run.op === "removed" ? "del" : "ins";
        return (
          <Fragment key={key}>
            <Mark>{words}</Mark>
            {run.text.slice(words.length)}
          </Fragment>
        );
      })}
    </p>
  ));
}

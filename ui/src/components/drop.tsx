import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import { call } from "../api/client.ts";
import { useImport } from "../api/queries.ts";
import type { Import, ImportItem } from "../api/schema.ts";
import {
  archivesOf,
  bring,
  type Chosen,
  changeDropped,
  leaveOut,
  stopCopying,
  take,
  useDropped,
} from "../drop.ts";
import { useText } from "../i18n.ts";
import { Link, navigate } from "../router.tsx";
import { Button, Command, Problem } from "./basic.tsx";

/** The files of a drop. A page cannot read a folder as one thing, so it is only noticed. */
function filesOf({ items, files }: DataTransfer): { files: File[]; folders: boolean } {
  const given = [...items].filter((item) => item.kind === "file");
  const folders = given.map((item) => item.webkitGetAsEntry()?.isDirectory ?? false);
  return {
    files: [...files].filter((_, index) => !folders[index]),
    folders: folders.includes(true),
  };
}

/** A drag over the page tells of itself several times a second. Not every end of it is told. */
const SILENCE = 2000;

/** Files can be dropped on any screen (FR-UI-14). Without this the browser would open them in the
 * place of the page. */
export function DropArea() {
  const { t } = useText();
  const [over, setOver] = useState(false);
  useEffect(() => {
    let inside = false; // a picture or a link of the page itself is dragged
    let silence = 0;
    const isFile = (event: DragEvent) =>
      !inside && (event.dataTransfer?.types.includes("Files") ?? false);
    const start = () => {
      inside = true;
    };
    const end = () => {
      inside = false;
      setOver(false);
    };
    const move = (event: DragEvent) => {
      if (!isFile(event)) return;
      event.preventDefault();
      const asked = document.querySelector("dialog[open]") !== null; // a question comes first
      if (event.dataTransfer) event.dataTransfer.dropEffect = asked ? "none" : "copy";
      setOver(!asked);
      clearTimeout(silence);
      silence = window.setTimeout(() => setOver(false), SILENCE);
    };
    const leave = (event: DragEvent) => {
      if (event.relatedTarget === null) setOver(false);
    };
    const drop = (event: DragEvent) => {
      setOver(false);
      if (!isFile(event) || !event.dataTransfer) return;
      event.preventDefault();
      if (document.querySelector("dialog[open]")) return;
      const { files, folders } = filesOf(event.dataTransfer);
      if (location.pathname !== "/") navigate("/");
      take(files, folders);
    };
    addEventListener("pointerdown", end); // a dragged part of the page that is gone has no end
    addEventListener("dragstart", start);
    addEventListener("dragend", end);
    addEventListener("dragenter", move);
    addEventListener("dragover", move);
    addEventListener("dragleave", leave);
    addEventListener("drop", drop);
    return () => {
      clearTimeout(silence);
      removeEventListener("pointerdown", end);
      removeEventListener("dragstart", start);
      removeEventListener("dragend", end);
      removeEventListener("dragenter", move);
      removeEventListener("dragover", move);
      removeEventListener("dragleave", leave);
      removeEventListener("drop", drop);
    };
  }, []);
  // over the whole page: a saved page in it would take the drop for itself
  return over ? (
    <div className="drop" aria-hidden="true">
      <div>
        <strong>{t("drop.here")}</strong>
        <p>{t("drop.what")}</p>
      </div>
    </div>
  ) : null;
}

/** The same without a mouse. */
export function ChooseFiles() {
  const { t } = useText();
  const input = useRef<HTMLInputElement>(null);
  const hint = useId();
  return (
    <div className="row choose">
      <Button aria-describedby={hint} onClick={() => input.current?.click()}>
        {t("drop.choose")}
      </Button>
      <input
        ref={input}
        type="file"
        multiple
        hidden
        onChange={({ target }) => {
          take([...(target.files ?? [])]);
          target.value = ""; // the same file may be chosen again
        }}
      />
      <span id={hint} className="muted">
        {t("drop.hint")}
      </span>
    </div>
  );
}

/** What was dropped, and what became of it. */
export function Dropped() {
  const { t, number } = useText();
  const { chosen, folders, problem, run, lists } = useDropped();
  const id = run?.importId ?? null;
  const going = useImport(id).data;
  const busy = run !== null && going?.state !== "done";
  const names = lists?.names.join(", ") ?? "";
  return (
    <>
      <p role="status" className="muted">
        {lists && t("drop.from_lists", { count: lists.count, shown: number(lists.count), names })}
      </p>
      {folders && (
        <div className="note" role="alert">
          <p>{t("drop.folder")}</p>
          <Command>{"maruvan import FOLDER"}</Command>
        </div>
      )}
      {problem && <Problem failure={problem} />}
      {run && id === null && <Copying sent={run.sent} total={run.total} />}
      {going && <Importing work={going} />}
      {chosen.length > 0 && <Waiting chosen={chosen} busy={busy} />}
    </>
  );
}

function Waiting({ chosen, busy }: { chosen: Chosen[]; busy: boolean }) {
  const { t, bytes } = useText();
  const client = useQueryClient();
  const { space, together } = useDropped();
  const title = useId();
  const good = chosen.some((one) => one.failure === null);
  return (
    <section className="card" aria-labelledby={title}>
      <h2 id={title}>{t("drop.title")}</h2>
      <ul className="given">
        {chosen.map(({ key, file, upload, failure }) => (
          <li key={key}>
            <div className="head">
              <span className="wrap">
                <strong>{file.name}</strong>{" "}
                <span className="muted">
                  {upload.kind && upload.kind !== "links" && `${t(`drop.kind_${upload.kind}`)} · `}
                  {bytes(file.size)}
                </span>
              </span>
              <Button
                kind="quiet"
                aria-label={t("drop.leave_out_file", { name: file.name })}
                onClick={() => leaveOut(key)}
              >
                {t("drop.leave_out")}
              </Button>
            </div>
            {failure && <Problem failure={failure} />}
          </li>
        ))}
      </ul>
      {archivesOf(chosen).length > 1 && (
        <fieldset className="options">
          <legend>{t("drop.archives")}</legend>
          {[false, true].map((all) => (
            <label key={String(all)} className="option">
              <input
                type="radio"
                name="together"
                checked={together === all}
                onChange={() => changeDropped({ together: all })}
              />
              <span>{t(all ? "drop.together" : "drop.apart")}</span>
            </label>
          ))}
        </fieldset>
      )}
      {space && !space.fits && good && (
        <p className="note">
          {t("drop.no_room", { needed: bytes(space.needed), free: bytes(space.free) })}{" "}
          <Link href="/storage">{t("usage.title")}</Link>
        </p>
      )}
      <div className="actions">
        {good && (
          <Button kind="main" disabled={busy} onClick={() => void bring(client)}>
            {t("drop.import")}
          </Button>
        )}
        <Button onClick={() => changeDropped({ chosen: [], space: null })}>
          {t("action.cancel")}
        </Button>
      </div>
    </section>
  );
}

function Copying({ sent, total }: { sent: number; total: number }) {
  const { t, bytes } = useText();
  const label = t("drop.copying", { done: bytes(sent), total: bytes(total) });
  return (
    <section className="card">
      <p>{label}</p>
      <progress aria-label={t("drop.copying_label")} value={sent} max={total} />
      <p className="muted" role="status">
        {t("drop.stay")}
      </p>
      <div className="actions">
        <Button onClick={stopCopying}>{t("action.cancel")}</Button>
      </div>
    </section>
  );
}

function Importing({ work }: { work: Import }) {
  const { t, number } = useText();
  const title = useId();
  const running = work.state === "running";
  const ready = work.items.filter((one) => !["waiting", "running"].includes(one.state)).length;
  const cancel = () =>
    void call("cancel_import", { path: { import_id: work.import_id } }).catch(
      () => {}, // the event or the next look says how it ended
    );
  return (
    <section className="card" aria-labelledby={title}>
      <h2 id={title}>{t(running ? "drop.importing" : "drop.imported")}</h2>
      <p role="status" className="muted">
        {t("drop.ready", { done: number(ready), total: number(work.items.length) })}
      </p>
      <ul className="given">
        {work.items.map((item, index) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: the items of an import keep their order
          <li key={index}>
            <Imported item={item} />
          </li>
        ))}
      </ul>
      <div className="actions">
        {running ? (
          <Button onClick={cancel}>{t("action.cancel")}</Button>
        ) : (
          <Button onClick={() => changeDropped({ run: null })}>{t("drop.close")}</Button>
        )}
      </div>
    </section>
  );
}

function Imported({ item }: { item: ImportItem }) {
  const { t, bytes } = useText();
  const { state, phase, project } = item;
  const size = { done: bytes(item.done), total: bytes(item.total) };
  const told = () => {
    if (state === "waiting") return t("drop.waits");
    if (state === "cancelled") return t("drop.cancelled");
    if (state === "running") {
      if (phase === null) return t("drop.reading");
      return t(phase === "copying" ? "drop.copying" : "drop.checking", size);
    }
    if (item.kind === "archive") return t("drop.queued");
    if (item.present) return t("drop.present");
    return t(item.new_project ? "drop.new_project" : "drop.added");
  };
  return (
    <>
      <p className="wrap">
        <strong>{item.names.join(", ")}</strong>
      </p>
      {state !== "failed" && (
        <p className="muted">
          {told()}{" "}
          {project && <Link href={`/projects/${project.project_id}`}>{project.title}</Link>}
        </p>
      )}
      {state === "running" && phase && (
        <progress aria-label={item.names.join(", ")} value={item.done} max={item.total} />
      )}
      {item.error && <Problem failure={item.error} />}
      {item.warnings.length > 0 && (
        <details>
          <summary>{t("action.details")}</summary>
          <ul lang="en">
            {item.warnings.map((warning) => (
              <li key={warning} className="wrap">
                {warning}
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}

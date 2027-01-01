import { type KeyboardEvent, useEffect, useId, useRef, useState } from "react";
import { failureOf } from "../api/client.ts";
import { useDetect, useDetectBatch, useProjects } from "../api/queries.ts";
import { TYPING } from "../draft.ts";
import { useText } from "../i18n.ts";
import { linksOf } from "../links.ts";
import { navigate } from "../router.tsx";
import { Problem } from "./basic.tsx";

const MAC = /mac|iphone|ipad/i.test(navigator.platform);
export const KEYS = MAC ? "⌘K" : "Ctrl+K";
const PROJECTS = 6;

/** Whether the words can be a link: "https://…", "example.org/page", "t.me/name", "@name". */
export const isLink = (words: string) =>
  /^(?:[a-z][a-z\d+.-]*:\/\/\S+|@\w+|[^\s/:]+\.[^\s/:.]{2,}(?::\d+)?(?:\/\S*)?)$/iu.test(words);

interface Action {
  id: string;
  label: string;
  note?: string;
  run: () => void;
}

/** "Add or find" from any screen (FR-UI-12). */
export function Quick() {
  const { t } = useText();
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const press = (event: globalThis.KeyboardEvent) => {
      const command = MAC ? event.metaKey && !event.ctrlKey : event.ctrlKey && !event.metaKey;
      if (!command || event.altKey || event.shiftKey || event.code !== "KeyK") return;
      event.preventDefault();
      // a question of the page is answered first
      if (!document.querySelector("dialog[open]")) setOpen(true);
    };
    addEventListener("keydown", press);
    return () => removeEventListener("keydown", press);
  }, []);
  return (
    <>
      <button
        type="button"
        className="button quiet"
        aria-keyshortcuts={MAC ? "Meta+K" : "Control+K"}
        title={t("quick.title")}
        onClick={() => setOpen(true)}
      >
        <span className="unseen">{t("quick.title")}</span> <kbd>{KEYS}</kbd>
      </button>
      {open && <Palette onClose={() => setOpen(false)} />}
    </>
  );
}

function Palette({ onClose }: { onClose: () => void }) {
  const { t, number } = useText();
  const box = useRef<HTMLDialogElement>(null);
  const [field, list] = [useId(), useId()];
  const [draft, setDraft] = useState("");
  const [asked, setAsked] = useState("");
  const [at, setAt] = useState(0);
  // a field of one line would make one word of the lines of a pasted list
  const [pasted, setPasted] = useState("");
  const one = useDetect();
  const many = useDetectBatch();
  const detect = many.isIdle ? one : many;
  const words = draft.trim();
  useEffect(() => {
    if (box.current && !box.current.open) box.current.showModal();
  }, []);
  useEffect(() => {
    const timer = setTimeout(() => setAsked(words), TYPING);
    return () => clearTimeout(timer);
  }, [words]);
  const known = useProjects({ q: asked, limit: PROJECTS }).list.data?.pages[0]?.projects ?? [];

  const go = (to: string) => {
    onClose();
    navigate(to);
  };
  const actions: Action[] = [];
  if (pasted) {
    actions.push({
      id: "add-all",
      label: t("quick.add_all", { number: number(linksOf(pasted).length) }),
      run: () => many.mutate(pasted, { onSuccess: ({ batch_id }) => go(`/?batch=${batch_id}`) }),
    });
  } else if (isLink(words)) {
    actions.push({
      id: "add",
      label: t("quick.add", { link: words }),
      run: () =>
        one.mutate(
          { url: words },
          { onSuccess: ({ detection_id }) => go(`/?detection=${detection_id}`) },
        ),
    });
  }
  if (words && !pasted) {
    actions.push({
      id: "find",
      label: t("quick.find", { words }),
      run: () => go(`/search?${new URLSearchParams({ q: words })}`),
    });
  }
  for (const project of known) {
    actions.push({
      id: project.project_id,
      label: project.title,
      note: t("quick.project"),
      run: () => go(`/projects/${project.project_id}`),
    });
  }
  const current = Math.min(at, actions.length - 1);
  const press = (event: KeyboardEvent) => {
    if (event.nativeEvent.isComposing) return;
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (step !== undefined && actions.length > 0) {
      event.preventDefault();
      setAt((current + step + actions.length) % actions.length);
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (!detect.isPending) actions[current]?.run();
    }
  };
  return (
    <dialog ref={box} className="quick" aria-label={t("quick.title")} onClose={onClose}>
      <label htmlFor={field}>{t("quick.title")}</label>
      <input
        id={field}
        type="text"
        role="combobox"
        aria-expanded={actions.length > 0}
        aria-controls={list}
        aria-autocomplete="list"
        aria-activedescendant={actions.length > 0 ? `${list}-${current}` : undefined}
        autoComplete="off"
        spellCheck={false}
        placeholder={t("quick.placeholder")}
        value={draft}
        onKeyDown={press}
        onPaste={(event) => {
          const text = event.clipboardData.getData("text/plain");
          if (linksOf(text).length < 2) return;
          event.preventDefault();
          setDraft(linksOf(text).join(" "));
          setPasted(text);
          setAt(0);
        }}
        onChange={(event) => {
          setDraft(event.target.value);
          setPasted("");
          setAt(0);
          one.reset();
          many.reset();
        }}
      />
      <div id={list} role="listbox" aria-label={t("quick.actions")}>
        {actions.map((action, index) => (
          // biome-ignore lint/a11y/useKeyWithClickEvents: the field has the keys of the list
          <div
            key={action.id}
            id={`${list}-${index}`}
            role="option"
            tabIndex={-1}
            aria-selected={index === current}
            onClick={action.run}
            onMouseMove={() => setAt(index)}
          >
            {action.label} {action.note && <span className="muted">{action.note}</span>}
          </div>
        ))}
      </div>
      {detect.isPending && <p role="status">{t("save.running")}</p>}
      {detect.isError &&
        (failureOf(detect.error).code === "usage" ? (
          <p className="note bad" role="alert">
            {t("save.invalid")}
          </p>
        ) : (
          <Problem error={detect.error} />
        ))}
    </dialog>
  );
}

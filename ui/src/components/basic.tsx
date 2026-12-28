import {
  type ComponentProps,
  type KeyboardEvent,
  type ReactNode,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import { failureOf } from "../api/client.ts";
import type { Failure } from "../api/schema.ts";
import { useText } from "../i18n.ts";

export function Button({
  kind = "plain",
  ...more
}: ComponentProps<"button"> & { kind?: "main" | "plain" | "quiet" }) {
  return <button type="button" className={`button ${kind}`} {...more} />;
}

/** The title of a screen. It takes the focus when the screen opens, so a screen reader says
 * where the user is; the title of the tab says it too. */
export function Title({ children, tab }: { children: ReactNode; tab: string }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const first = useRef(true);
  useEffect(() => {
    document.title = `${tab} · Maruvan`;
  }, [tab]);
  useEffect(() => {
    if (first.current) heading.current?.focus({ preventScroll: true });
    first.current = false;
  }, []);
  return (
    <h1 ref={heading} tabIndex={-1}>
      {children}
    </h1>
  );
}

export function Loading() {
  const { t } = useText();
  return (
    <p className="muted" role="status">
      {t("loading")}
    </p>
  );
}

export function Badge({ kind, children }: { kind: string; children: ReactNode }) {
  return <span className={`badge ${kind}`}>{children}</span>;
}

export function Command({ children }: { children: string }) {
  return (
    <pre className="command">
      <code>{children}</code>
    </pre>
  );
}

/** What went wrong, why and what to do (FR-UI-10). The words of the server are in English and
 * stay under "Details". */
export function Problem({
  error,
  failure,
  children,
  onLine,
}: {
  error?: unknown;
  failure?: Failure;
  children?: ReactNode;
  /** Show a line of the text that the problems are in. */
  onLine?: (line: number) => void;
}) {
  const text = useText();
  const { code, message, problems } = failure ?? failureOf(error);
  const { title, action } = text.error(code);
  return (
    <div className="note bad" role="alert">
      <strong>{title}</strong>
      <p>{action}</p>
      {problems.length > 0 && (
        <ul>
          {problems.map((problem) => (
            <li key={`${problem.line} ${problem.path} ${problem.message}`}>
              {onLine && problem.line !== null && (
                <Button kind="quiet" onClick={() => onLine(problem.line as number)}>
                  {text.t("settings.line", { line: problem.line })}
                </Button>
              )}{" "}
              <code>{problem.path}</code> <span lang="en">{problem.message}</span>
            </li>
          ))}
        </ul>
      )}
      {children}
      {message && (
        <details>
          <summary>{text.t("action.details")}</summary>
          <p className="wrap" lang="en">
            {message}
          </p>
        </details>
      )}
    </div>
  );
}

export function CopyButton({ text, label }: { text: string; label?: string }) {
  const { t } = useText();
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    await navigator.clipboard.writeText(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };
  return (
    <Button kind="quiet" onClick={copy}>
      <span aria-live="polite">{copied ? t("action.copied") : (label ?? t("action.copy"))}</span>
    </Button>
  );
}

export interface Tab {
  id: string;
  label: string;
  content: ReactNode;
}

/** Tabs after the WAI-ARIA pattern: the arrows move between them, Tab goes into the content. */
export function Tabs({
  label,
  tabs,
  open,
  onOpen,
}: {
  label: string;
  tabs: Tab[];
  open: string;
  onOpen: (id: string) => void;
}) {
  const base = useId();
  const list = useRef<HTMLDivElement>(null);
  const current = Math.max(
    0,
    tabs.findIndex((tab) => tab.id === open),
  );
  const move = (event: KeyboardEvent) => {
    const to = { ArrowRight: current + 1, ArrowLeft: current - 1, Home: 0, End: tabs.length - 1 }[
      event.key
    ];
    if (to === undefined) return;
    event.preventDefault();
    const next = (to + tabs.length) % tabs.length;
    onOpen((tabs[next] as Tab).id);
    (list.current?.children[next] as HTMLElement | undefined)?.focus();
  };
  return (
    <>
      <div className="tabs" role="tablist" aria-label={label} ref={list} onKeyDown={move}>
        {tabs.map((tab, index) => (
          <button
            key={tab.id}
            type="button"
            role="tab"
            id={`${base}-${tab.id}`}
            aria-selected={index === current}
            aria-controls={`${base}-panel`}
            tabIndex={index === current ? 0 : -1}
            onClick={() => onOpen(tab.id)}
          >
            {tab.label}
          </button>
        ))}
      </div>
      <div
        className="panel"
        role="tabpanel"
        id={`${base}-panel`}
        aria-labelledby={`${base}-${(tabs[current] as Tab).id}`}
      >
        {tabs[current]?.content}
      </div>
    </>
  );
}

/** A question in the way of everything else. Escape means "no". */
export function Dialog({
  title,
  children,
  onClose,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
}) {
  const box = useRef<HTMLDialogElement>(null);
  const label = useId();
  useEffect(() => {
    const dialog = box.current;
    if (dialog && !dialog.open) dialog.showModal();
  }, []);
  return (
    <dialog ref={box} aria-labelledby={label} onClose={onClose}>
      <h2 id={label}>{title}</h2>
      {children}
    </dialog>
  );
}

import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { call } from "../api/client.ts";
import { useNotices, useNotifyRules, useRead, useRulesChange } from "../api/queries.ts";
import type { Notification, NotifyRules } from "../api/schema.ts";
import { useText } from "../i18n.ts";
import { Link } from "../router.tsx";
import { CHANGES } from "../screens/Changes.tsx";
import { Badge, Button, Loading, Problem } from "./basic.tsx";

/** What happened while nobody looked, the newest first (FR-SCH-04). */
export function News() {
  const { t } = useText();
  const id = useId();
  const list = useNotices();
  const read = useRead();
  const items = list.data?.pages.flatMap((page) => page.notifications) ?? [];
  const unread = list.data?.pages[0]?.unread ?? 0;
  return (
    <section aria-labelledby={id}>
      <div className="head">
        <h2 id={id}>{t("notices.title")}</h2>
        {unread > 0 && (
          <Button kind="quiet" disabled={read.isPending} onClick={() => read.mutate(null)}>
            {t("notices.read_all")}
          </Button>
        )}
      </div>
      {list.isPending && <Loading />}
      {list.isError && <Problem error={list.error} />}
      {read.isError && <Problem error={read.error} />}
      {list.isSuccess && items.length === 0 && <p className="muted">{t("notices.none")}</p>}
      {items.length > 0 && (
        <ol className="results">
          {items.map((item) => (
            <Notice
              key={item.notification_id ?? item.capture_id}
              item={item}
              onRead={() => item.notification_id && read.mutate([item.notification_id])}
            />
          ))}
        </ol>
      )}
      {list.hasNextPage && (
        <Button disabled={list.isFetching} onClick={() => void list.fetchNextPage()}>
          {t("action.more")}
        </Button>
      )}
    </section>
  );
}

function Notice({ item, onRead }: { item: Notification; onRead: () => void }) {
  const { t, date } = useText();
  const read = () => !item.read && onRead();
  return (
    <li>
      <h3>
        {!item.read && <Badge kind="active">{t("notices.unread")}</Badge>}{" "}
        <Link href={placeOf(item)} onOpen={read}>
          {item.title}
        </Link>
      </h3>
      <p>
        <What item={item} />
      </p>
      {item.message && (
        <details>
          <summary>{t("notices.why")}</summary>
          <p className="wrap" lang="en">
            {item.message}
          </p>
        </details>
      )}
      <div className="row muted">
        <time dateTime={item.at}>{date(item.at)}</time>
        {!item.read && (
          <Button
            kind="quiet"
            aria-label={t("jobs.for", { action: t("notices.read"), name: item.title })}
            onClick={onRead}
          >
            {t("notices.read")}
          </Button>
        )}
      </div>
    </li>
  );
}

function What({ item }: { item: Notification }) {
  const { t, named, number, date } = useText();
  const { changes, counted } = item;
  if (item.kind === "damaged") return <Badge kind="bad">{t("notices.damaged")}</Badge>;
  if (changes) {
    const counts = CHANGES.filter((one) => changes[one] > 0).map(
      (one) => `${named("change", one)}: ${number(changes[one])}`,
    );
    if (counted !== null) counts.push(t("notices.counted", { shown: number(counted) }));
    return counts.join(", ");
  }
  if (item.state === "awaiting_input") {
    return <Badge kind="warn">{t("notices.waiting")}</Badge>;
  }
  return (
    <>
      <Badge kind="bad">
        {item.times > 1 ? t("notices.row", { count: item.times }) : t("notices.failed")}
      </Badge>{" "}
      {item.times > 1 && t("notices.since", { date: date(item.since) })}
    </>
  );
}

/** Where to see it: the changes of the capture, or its project. */
function placeOf({ project_id, kind, before, capture_id }: Notification): string {
  const project = `/projects/${project_id}`;
  if (kind === "damaged") return `${project}?tab=captures`;
  if (!before || !capture_id) return project;
  return `${project}?${new URLSearchParams({ tab: "changes", from: before, to: capture_id })}`;
}

const COUNTS = ["new", "changed", "gone"] as const;

/** What one project tells, under its schedule. */
export function ProjectRules({ id }: { id: string }) {
  const { t, number } = useText();
  const [open, setOpen] = useState(false);
  const change = useRef<HTMLButtonElement>(null);
  const rules = useNotifyRules(id).data;
  const close = () => {
    setOpen(false);
    change.current?.focus();
  };
  if (!rules) return null;
  const told = COUNTS.flatMap((one) => {
    const least = rules[one];
    if (least === null) return [];
    const what = t(`notices.tell_${one}`);
    return [least > 1 ? t("notices.at_least", { what, shown: number(least) }) : what];
  });
  return (
    <section aria-label={t("notices.rules")}>
      <div className="row">
        {told.length > 0 && (
          <span>
            <strong>{t("notices.rules")}</strong> {told.join(" · ")}
          </span>
        )}
        <Button
          ref={change}
          kind="quiet"
          aria-expanded={open}
          onClick={() => (open ? close() : setOpen(true))}
        >
          {t(told.length > 0 ? "notices.change" : "notices.add")}
        </Button>
      </div>
      {open && <RulesForm id={id} rules={rules} onDone={close} />}
    </section>
  );
}

function RulesForm({ id, rules, onDone }: { id: string; rules: NotifyRules; onDone: () => void }) {
  const { t } = useText();
  const save = useRulesChange(id);
  const first = useRef<HTMLInputElement>(null);
  // a project that tells of nothing yet gets the choice that most want
  const nothing = COUNTS.every((one) => rules[one] === null);
  const start = (one: (typeof COUNTS)[number]) => (nothing && !rules.own ? 1 : rules[one]);
  const [least, setLeast] = useState({
    new: start("new"),
    changed: start("changed"),
    gone: start("gone"),
  });
  const [share, setShare] = useState(rules.text);
  const [failed, setFailed] = useState(rules.failed);
  useEffect(() => first.current?.focus(), []);
  const path = { project_id: id };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const body = { ...least, text: least.changed ? share : null, failed };
    save.mutate(() => call("set_notify_rules", { path, body }), { onSuccess: onDone });
  };
  return (
    <form className="card" onSubmit={submit}>
      {COUNTS.map((one, place) => {
        const what = t(`notices.tell_${one}`);
        const now = least[one];
        return (
          <div className="row" key={one}>
            <label className="check">
              <input
                ref={place === 0 ? first : undefined}
                type="checkbox"
                checked={now !== null}
                onChange={(event) =>
                  setLeast({ ...least, [one]: event.target.checked ? (rules[one] ?? 1) : null })
                }
              />{" "}
              {what}
            </label>
            {now !== null && (
              <Count
                label={t("notices.from")}
                name={`${what}: ${t("notices.from")}`}
                value={now}
                onChange={(value) => setLeast({ ...least, [one]: value })}
              />
            )}
          </div>
        );
      })}
      {least.changed && (
        <div className="row">
          <label className="check">
            <input
              type="checkbox"
              checked={share !== null}
              onChange={(event) => setShare(event.target.checked ? (rules.text ?? 20) : null)}
            />{" "}
            {t("notices.small")}
          </label>
          {share !== null && (
            <Count
              label={t("notices.share")}
              name={t("notices.share")}
              value={share}
              most={100}
              onChange={setShare}
            />
          )}
        </div>
      )}
      <label className="check">
        <input
          type="checkbox"
          checked={failed}
          onChange={(event) => setFailed(event.target.checked)}
        />{" "}
        {t("notices.tell_failed")}
      </label>
      <p className="muted">{t("notices.text")}</p>
      {save.isError && <Problem error={save.error} />}
      <div className="row">
        <Button type="submit" kind="main" disabled={save.isPending}>
          {t("notices.save")}
        </Button>
        {rules.own && (
          <Button
            disabled={save.isPending}
            onClick={() =>
              save.mutate(() => call("remove_notify_rules", { path }), { onSuccess: onDone })
            }
          >
            {t("notices.default")}
          </Button>
        )}
        <Button kind="quiet" onClick={onDone}>
          {t("action.cancel")}
        </Button>
      </div>
    </form>
  );
}

function Count({
  label,
  name,
  value,
  most,
  onChange,
}: {
  label: string;
  name: string;
  value: number;
  most?: number;
  onChange: (value: number) => void;
}) {
  const id = useId();
  // what is typed may be nothing for a moment
  const [text, setText] = useState(String(value));
  return (
    <>
      <label htmlFor={id}>{label}</label>
      <input
        id={id}
        aria-label={name}
        type="number"
        className="short"
        required
        min={1}
        max={most}
        value={text}
        onChange={(event) => {
          setText(event.target.value);
          const typed = event.target.valueAsNumber;
          if (Number.isInteger(typed) && typed > 0) onChange(typed);
        }}
      />
    </>
  );
}

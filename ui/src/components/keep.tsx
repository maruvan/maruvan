import { type FormEvent, useEffect, useRef, useState } from "react";
import { call } from "../api/client.ts";
import { useKeep, useKeepChange } from "../api/queries.ts";
import type { Keep, KeptCapture } from "../api/schema.ts";
import { useText } from "../i18n.ts";
import { Badge, Button, Problem } from "./basic.tsx";
import { Count } from "./count.tsx";

const PERIODS = ["daily", "weekly", "monthly", "yearly"] as const;
const COUNTS = ["last", ...PERIODS] as const;
/** What most want of a project that keeps everything: thin out what is old. */
const START = { last: 10, daily: 30, weekly: "all", monthly: null, yearly: null } as const;

/** Which captures of a project stay (FR-SCH-06), above the list of them. */
export function ProjectKeep({ id }: { id: string }) {
  const { t, number, bytes } = useText();
  const [open, setOpen] = useState(false);
  const change = useRef<HTMLButtonElement>(null);
  const keep = useKeep(id);
  const close = () => {
    setOpen(false);
    change.current?.focus();
  };
  if (keep.isError) return <Problem error={keep.error} />;
  if (!keep.data) return null;
  const rules = keep.data;
  const said = COUNTS.flatMap((one) => {
    const count = rules[one];
    if (count === null) return [];
    const what = t(`keep.${one}`);
    return [count === "all" ? what : t("keep.counted", { what, shown: number(count) })];
  });
  const going = rules.captures.filter((one) => one.goes).length;
  return (
    <section aria-label={t("keep.rules")}>
      <div className="row">
        <span>
          <strong>{t("keep.rules")}</strong> {rules.own ? said.join(" · ") : t("keep.everything")}
        </span>
        <Button
          ref={change}
          kind="quiet"
          aria-expanded={open}
          onClick={() => (open ? close() : setOpen(true))}
        >
          {t(rules.own ? "keep.change" : "keep.add")}
        </Button>
      </div>
      {going > 0 && <p>{t("keep.goes", { count: going, size: bytes(rules.bytes) })}</p>}
      {rules.blocked && (
        <details>
          <summary>{t("keep.blocked")}</summary>
          <p className="wrap" lang="en">
            {rules.blocked}
          </p>
        </details>
      )}
      {open && <KeepForm id={id} keep={rules} onDone={close} />}
    </section>
  );
}

function KeepForm({ id, keep, onDone }: { id: string; keep: Keep; onDone: () => void }) {
  const { t } = useText();
  const save = useKeepChange(id);
  const first = useRef<HTMLInputElement>(null);
  const [rules, setRules] = useState(() => {
    const { last, daily, weekly, monthly, yearly } = keep.own ? keep : START;
    return { last, daily, weekly, monthly, yearly } as Pick<Keep, (typeof COUNTS)[number]>;
  });
  const [onlyCopies, setOnlyCopies] = useState(keep.only_copies);
  useEffect(() => first.current?.focus(), []);
  const path = { project_id: id };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const body = { ...rules, only_copies: onlyCopies };
    save.mutate(() => call("set_keep", { path, body }), { onSuccess: onDone });
  };
  return (
    <form className="card" onSubmit={submit}>
      {COUNTS.map((one, place) => {
        const what = t(`keep.${one}`);
        const now = rules[one];
        const label = t(one === "last" ? "keep.which" : "keep.which_or_all");
        return (
          <div className="row" key={one}>
            <label className="check">
              <input
                ref={place === 0 ? first : undefined}
                type="checkbox"
                checked={now !== null}
                onChange={(event) =>
                  setRules({
                    ...rules,
                    [one]: event.target.checked ? (keep[one] ?? START[one] ?? "all") : null,
                  })
                }
              />{" "}
              {what}
            </label>
            {now !== null && (
              <Count
                label={label}
                name={`${what}: ${label}`}
                value={now === "all" ? null : now}
                onChange={(value) => setRules({ ...rules, [one]: value })}
                onEmpty={one === "last" ? undefined : () => setRules({ ...rules, [one]: "all" })}
              />
            )}
          </div>
        );
      })}
      <label className="check">
        <input
          type="checkbox"
          checked={onlyCopies}
          onChange={(event) => setOnlyCopies(event.target.checked)}
        />{" "}
        {t("keep.only_copies")}
      </label>
      <p className="muted">{t("keep.text")}</p>
      {save.isError && <Problem error={save.error} />}
      <div className="row">
        <Button
          type="submit"
          kind="main"
          disabled={save.isPending || COUNTS.every((one) => rules[one] === null)}
        >
          {t("keep.save")}
        </Button>
        {keep.own && (
          <Button
            disabled={save.isPending}
            onClick={() => save.mutate(() => call("remove_keep", { path }), { onSuccess: onDone })}
          >
            {t("keep.remove")}
          </Button>
        )}
        <Button kind="quiet" onClick={onDone}>
          {t("action.cancel")}
        </Button>
      </div>
    </form>
  );
}

const BECAUSE = ["only_copies", "annotated", "proof", "needed"] as const;

/** Whether the next capture sends one to the trash, or why it stays when no number says so. */
export function KeptMark({ kept }: { kept: KeptCapture | undefined }) {
  const { t } = useText();
  if (!kept) return null;
  if (kept.goes) return <Badge kind="warn">{t("keep.mark")}</Badge>;
  const why = BECAUSE.find((one) => kept.reasons.includes(one));
  if (!why) return null;
  return (
    <span className="muted under">
      {t(`keep.because_${why}`, { count: Math.max(kept.objects, 1) })}
    </span>
  );
}

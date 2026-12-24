import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect, useId, useRef, useState } from "react";
import { TYPING, useDraft } from "../draft.ts";

/** A field with its label. */
export function Field({
  label,
  className = "",
  children,
}: {
  label: string;
  className?: string;
  children: (id: string) => ReactNode;
}) {
  const id = useId();
  return (
    <div className={`field ${className}`.trim()}>
      <label htmlFor={id}>{label}</label>
      {children(id)}
    </div>
  );
}

/** Words to look for. They count when nobody has typed for a moment. */
export function WordsField({
  label,
  value,
  apply,
}: {
  label: string;
  value: string | null | undefined;
  /** Not made anew for every render, or the words never count. */
  apply: (words: string | null) => void;
}) {
  const [draft, setDraft] = useDraft(value);
  useEffect(() => {
    if (draft.trim() === (value ?? "")) return;
    const timer = setTimeout(() => apply(draft.trim() || null), TYPING);
    return () => clearTimeout(timer);
  }, [draft, value, apply]);
  return (
    <Field label={label} className="words">
      {(id) => (
        <input
          id={id}
          type="search"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
        />
      )}
    </Field>
  );
}

/** The first or the last day of what is wanted. */
export function DayField({
  label,
  value,
  from,
  to,
  onChange,
}: {
  label: string;
  value: string | null | undefined;
  from: string | null;
  to: string | null;
  onChange: (day: string | null) => void;
}) {
  const [draft, setDraft] = useDraft(value);
  return (
    <Field label={label}>
      {(id) => (
        <input
          id={id}
          type="date"
          value={draft}
          min={from ?? undefined}
          max={to ?? undefined}
          onChange={(event) => {
            const typed = event.target.value;
            setDraft(typed);
            // a year is typed digit by digit: 0002 is on the way to 2026
            if (!typed || typed >= "1970") onChange(typed || null);
          }}
        />
      )}
    </Field>
  );
}

export interface Choice {
  id: string;
  name: string;
  /** What a list says after the name, such as how many there are. */
  note: string;
  /** How many others it is inside. */
  depth: number;
}
export interface Choices {
  total: number;
  choices: Choice[];
  chosen: Choice | null;
}

/** One of many: a list, or, when there are too many for one, a field that offers some of them
 * by the letters that are typed. */
export function PickField({
  id: name,
  label,
  any,
  value,
  load,
  onChange,
}: {
  /** Names the choices for the cache. */
  id: readonly unknown[];
  label: string;
  /** The words for "all of them". */
  any: string;
  value: string | null;
  load: (words: string | null, chosen: string | null) => Promise<Choices>;
  onChange: (id: string | null) => void;
}) {
  const all = useQuery({
    queryKey: [...name, "choices", value],
    queryFn: () => load(null, value),
    placeholderData: (before) => before,
  });
  if (!all.data) return null;
  const { total, choices, chosen } = all.data;
  if (total > choices.length) {
    return (
      <Typed
        id={name}
        label={label}
        any={any}
        first={choices}
        chosen={chosen?.id === value ? chosen : null}
        load={load}
        onChange={onChange}
      />
    );
  }
  const shown =
    chosen && !choices.some((one) => one.id === chosen.id) ? [...choices, chosen] : choices;
  return (
    <Field label={label}>
      {(id) => (
        <select
          id={id}
          value={value ?? ""}
          onChange={(event) => onChange(event.target.value || null)}
        >
          <option value="">{any}</option>
          {shown.map((one) => (
            <option key={one.id} value={one.id}>
              {`${"\u2003".repeat(Math.min(one.depth, 6))}${one.name} (${one.note})`}
            </option>
          ))}
        </select>
      )}
    </Field>
  );
}

function Typed({
  id: name,
  label,
  any,
  first,
  chosen,
  load,
  onChange,
}: {
  id: readonly unknown[];
  label: string;
  any: string;
  first: Choice[];
  chosen: Choice | null;
  load: (words: string | null, chosen: string | null) => Promise<Choices>;
  onChange: (id: string | null) => void;
}) {
  const list = useId();
  const [draft, setDraft] = useDraft(chosen?.name);
  const [words, setWords] = useState("");
  const typed = draft.trim();
  const applied = chosen?.name ?? "";
  useEffect(() => {
    // "word 2" is a name too, and on the way to "word 24"
    const timer = setTimeout(() => setWords(typed), TYPING);
    return () => clearTimeout(timer);
  }, [typed]);
  const wanted = words !== "" && words !== applied;
  const found = useQuery({
    queryKey: [...name, "typed", words],
    queryFn: () => load(words, null),
    enabled: wanted,
    placeholderData: (before) => before,
  });
  const offered = (wanted && found.data?.choices) || first;
  const idOf = (one: string) => offered.find((choice) => choice.name === one)?.id;
  const named = wanted && words === typed ? idOf(words) : undefined;
  const latest = useRef(onChange);
  useEffect(() => {
    latest.current = onChange;
  });
  useEffect(() => {
    if (named) latest.current(named);
  }, [named]);
  return (
    <Field label={label}>
      {(id) => (
        <>
          <input
            id={id}
            type="search"
            list={list}
            value={draft}
            placeholder={any}
            autoComplete="off"
            onChange={(event) => {
              setDraft(event.target.value);
              if (!event.target.value && chosen) onChange(null);
            }}
            onBlur={() => {
              const one = idOf(typed);
              if (one && one !== chosen?.id) onChange(one);
              else setDraft(applied); // words that name nothing are no filter
            }}
          />
          <datalist id={list}>
            {offered.map((one) => (
              <option key={one.id} value={one.name}>
                {one.note}
              </option>
            ))}
          </datalist>
        </>
      )}
    </Field>
  );
}

import { useId, useState } from "react";

/** A small number that a rule names. */
export function Count({
  label,
  name,
  value,
  most,
  onChange,
  onEmpty,
}: {
  label: string;
  name: string;
  /** null: the field is empty, which `onEmpty` allows */
  value: number | null;
  most?: number;
  onChange: (value: number) => void;
  onEmpty?: (() => void) | undefined;
}) {
  const id = useId();
  // what is typed may be nothing for a moment
  const [text, setText] = useState(value === null ? "" : String(value));
  return (
    <>
      <label htmlFor={id}>{label}</label>
      <input
        id={id}
        aria-label={name}
        type="number"
        className="short"
        required={!onEmpty}
        min={1}
        max={most}
        value={text}
        onChange={(event) => {
          setText(event.target.value);
          const typed = event.target.valueAsNumber;
          if (Number.isInteger(typed) && typed > 0) onChange(typed);
          else if (event.target.value === "" && event.target.validity.valid) onEmpty?.();
        }}
      />
    </>
  );
}

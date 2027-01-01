import { useId } from "react";
import { useText } from "../i18n.ts";

// The settings of a strategy, from the JSON Schema of its options. The ones a person asks
// for have a name in every language and stand in front; the rest is under one lid.
export type Options = Record<string, unknown>;

interface Schema {
  type?: string;
  enum?: unknown[];
  anyOf?: Schema[];
  items?: Schema;
  default?: unknown;
  description?: string;
  minimum?: number;
  maximum?: number;
}

const FIRST = [
  "max_pages",
  "max_files",
  "max_messages",
  "max_entries",
  "max_videos",
  "max_total_bytes",
  "max_bytes",
  "max_duration",
  "max_file_bytes",
  "date_from",
  "date_to",
  "download_media",
  "history",
  "files",
  "comments",
  "external_requisites",
  "screenshot",
  "pdf",
  "metadata_only",
];
const HINTS = {
  max_total_bytes: "option.size_hint",
  max_bytes: "option.size_hint",
  max_file_bytes: "option.size_hint",
  max_duration: "option.duration_hint",
  date_from: "option.date_hint",
  date_to: "option.date_hint",
} as const;

export function OptionFields({
  schema,
  values,
  onChange,
}: {
  schema: Record<string, unknown>;
  values: Options;
  onChange: (values: Options) => void;
}) {
  const { t } = useText();
  const fields = Object.entries((schema.properties ?? {}) as Record<string, Schema>);
  const first = FIRST.flatMap((name) => fields.filter(([key]) => key === name));
  const rest = fields.filter(([key]) => !FIRST.includes(key));
  const field = ([name, about]: [string, Schema]) => (
    <Field
      key={name}
      name={name}
      schema={about}
      value={values[name]}
      onChange={(value) => {
        const { [name]: _, ...others } = values;
        onChange(value === undefined ? others : { ...others, [name]: value });
      }}
    />
  );
  return (
    <>
      {first.length > 0 && (
        <fieldset>
          <legend>{t("choice.limits")}</legend>
          <p className="muted">{t("choice.limits_note")}</p>
          <div className="fields">{first.map(field)}</div>
        </fieldset>
      )}
      {rest.length > 0 && (
        <details>
          <summary>{t("choice.options")}</summary>
          <p className="muted">{t("choice.options_note")}</p>
          <div className="fields wide">{rest.map(field)}</div>
        </details>
      )}
    </>
  );
}

function kindOf(schema: Schema): string {
  if (schema.enum) return "choice";
  const kinds = schema.anyOf?.map((one) => one.type) ?? [schema.type];
  if (kinds.includes("object")) return "object";
  if (kinds.includes("array")) return kinds.includes("string") ? "text" : "list";
  if (kinds.includes("boolean")) return "boolean";
  if (kinds.includes("string")) return "text";
  return "number";
}

function Field({
  name,
  schema,
  value,
  onChange,
}: {
  name: string;
  schema: Schema;
  value: unknown;
  onChange: (value: unknown) => void;
}) {
  const { t, named, number, bytes, duration } = useText();
  const id = useId();
  const kind = kindOf(schema);
  const known = FIRST.includes(name);
  const label = known ? named("option", name) : name;
  const key = HINTS[name as keyof typeof HINTS];
  const hint = known ? key && t(key) : schema.description;
  if (kind === "object") return null; // only in the project file
  const byDefault = () => {
    const given = schema.default;
    if (given === null || given === undefined) return known ? t("choice.no_limit") : "";
    if (name.endsWith("bytes") && typeof given === "number") return bytes(given);
    if (name === "max_duration" && typeof given === "string") {
      const [amount, unit] = [Number.parseInt(given, 10), given.slice(-1)];
      return duration(amount * ({ s: 1, m: 60, h: 3600, d: 86_400 }[unit] ?? 1));
    }
    return typeof given === "number" ? number(given, 2) : String(given);
  };
  const described = hint ? { "aria-describedby": `${id}-hint` } : {};
  const note = hint && (
    <span id={`${id}-hint`} className="muted" {...(known ? {} : { lang: "en" })}>
      {hint}
    </span>
  );
  if (kind === "boolean") {
    return (
      <div className="field check">
        <input
          type="checkbox"
          id={id}
          checked={Boolean(value ?? schema.default)}
          onChange={(event) =>
            onChange(
              event.target.checked === Boolean(schema.default) ? undefined : event.target.checked,
            )
          }
          {...described}
        />
        <label htmlFor={id}>{label}</label>
        {!known && note}
      </div>
    );
  }
  const text = byDefault();
  const shared = { id, ...described };
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      {kind === "choice" ? (
        <select
          {...shared}
          value={String(value ?? schema.default)}
          onChange={(event) =>
            onChange(event.target.value === schema.default ? undefined : event.target.value)
          }
        >
          {schema.enum?.map((one) => (
            <option key={String(one)}>{String(one)}</option>
          ))}
        </select>
      ) : kind === "list" ? (
        <textarea
          {...shared}
          rows={2}
          placeholder={
            Array.isArray(schema.default) && schema.default.length
              ? schema.default.join("\n")
              : t("choice.lines")
          }
          defaultValue={Array.isArray(value) ? value.join("\n") : ""}
          onChange={(event) => {
            const lines = event.target.value.split("\n").map((line) => line.trim());
            const given = lines.filter(Boolean);
            onChange(
              given.length === 0
                ? undefined
                : schema.items?.type === "integer"
                  ? given.map(Number)
                  : given,
            );
          }}
        />
      ) : (
        <input
          {...shared}
          type={kind === "number" ? "number" : "text"}
          {...(kind === "number" ? { min: schema.minimum, max: schema.maximum, step: "any" } : {})}
          placeholder={text ? t("choice.default", { value: text }) : ""}
          value={typeof value === "string" || typeof value === "number" ? value : ""}
          onChange={(event) => {
            const given = event.target.value;
            if (given === "") onChange(undefined);
            else onChange(kind === "number" ? Number(given) : given);
          }}
        />
      )}
      {note}
    </div>
  );
}

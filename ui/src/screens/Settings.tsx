import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { useProjectEdit, useProjectText, useStrategies } from "../api/queries.ts";
import type { ProjectDetail, ProjectText } from "../api/schema.ts";
import {
  type Edits,
  type Json,
  patchOf,
  sectionAt,
  valueAt,
  withEdit,
  withSection,
} from "../change.ts";
import { Button, Loading, Problem } from "../components/basic.tsx";
import { OptionFields } from "../components/options.tsx";
import { useText } from "../i18n.ts";
import { Link, useAddress, withQuery } from "../router.tsx";

/** What the user changed and did not save, in the form and in the text. */
interface Draft {
  edits: Edits;
  /** With the file that it was made from: a text cannot follow a change of somebody else. */
  text: { text: string; sha256: string } | null;
}
const NOTHING: Draft = { edits: {}, text: null };
/** They stay while the page is open: another tab of the project must not lose what was typed. */
const drafts = new Map<string, Draft>();

const OPTIONS = "strategy/options";
const POLICIES = ["pages", "all", "ignore"] as const;

/** The settings of a project (FR-VIEW-04): a form for what is asked for most, and the whole
 * `project.yaml`. Both write the same file (AC-29). */
export function Settings({ project }: { project: ProjectDetail }) {
  const { t } = useText();
  const id = project.project_id;
  const asText = useAddress().query.get("as") === "text";
  const [draft, setDraft] = useState(drafts.get(id) ?? NOTHING);
  const file = useProjectText(id);
  const change = (next: Partial<Draft>) => {
    const now = { ...draft, ...next };
    drafts.set(id, now);
    setDraft(now);
  };
  const now = file.data;
  const patch = now?.project ? patchOf(now.project, draft.edits) : {};
  const formDirty = Object.keys(patch).length > 0;
  const textDirty = draft.text !== null && draft.text.text !== now?.text;
  const dirty = formDirty || textDirty;
  useEffect(() => {
    if (!dirty) return;
    const ask = (event: BeforeUnloadEvent) => event.preventDefault();
    addEventListener("beforeunload", ask);
    return () => removeEventListener("beforeunload", ask);
  }, [dirty]);
  if (file.isError) return <Problem error={file.error} />;
  if (!now) return <Loading />;
  const shared = { project, file: now };
  return (
    <div className="project-file">
      <nav aria-label={t("settings.how")} className="chips">
        <Link href={withQuery({ as: null })} aria-current={asText ? undefined : "page"}>
          {t("settings.form")}
        </Link>
        <Link href={withQuery({ as: "text" })} aria-current={asText ? "page" : undefined}>
          {t("settings.text")}
        </Link>
      </nav>
      {(asText ? formDirty : textDirty) && (
        <p className="note">{t(asText ? "settings.unsaved_form" : "settings.unsaved_text")}</p>
      )}
      {asText ? (
        <TextEditor
          {...shared}
          draft={textDirty ? draft.text : null}
          onChange={(text) => change({ text })}
        />
      ) : now.project ? (
        <Form
          {...shared}
          saved={now.project}
          edits={draft.edits}
          patch={patch}
          dirty={formDirty}
          onChange={(edits) => change({ edits })}
        />
      ) : (
        <p className="note bad">{t("settings.broken")}</p>
      )}
    </div>
  );
}

interface Shared {
  project: ProjectDetail;
  file: ProjectText;
}

function Form({
  project,
  file,
  saved,
  edits,
  patch,
  dirty,
  onChange: keep,
}: Shared & {
  saved: Json;
  edits: Edits;
  patch: Json;
  dirty: boolean;
  onChange: (edits: Edits) => void;
}) {
  const { t, named } = useText();
  const strategies = useStrategies().data?.strategies;
  const save = useProjectEdit(project.project_id);
  const onChange = (edits: Edits) => {
    save.reset();
    keep(edits);
  };
  // lists keep what is typed themselves: they begin again with another file or without the edits
  const [round, setRound] = useState(0);
  const begin = `${file.sha256} ${round}`;
  const at = (path: string) => valueAt(saved, edits, path);
  const set = (path: string, value: unknown) => onChange(withEdit(saved, edits, path, value));
  const strategy = strategies?.find((one) => one.id === at("strategy/id"));
  const text = (path: string, more: Partial<TextFieldProps> & { label: string }) => (
    <TextField
      key={path}
      value={String(at(path) ?? "")}
      onChange={(value) => set(path, value === "" ? undefined : value)}
      {...more}
    />
  );
  const count = (path: string, label: string, byDefault?: string) => (
    <TextField
      key={path}
      label={label}
      value={String(at(path) ?? "")}
      kind="number"
      placeholder={byDefault ? t("choice.default", { value: byDefault }) : undefined}
      onChange={(value) => set(path, value === "" ? undefined : Number(value))}
    />
  );
  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate({ change: patch, sha256: file.sha256 }, { onSuccess: () => keep({}) });
  };
  return (
    <form onSubmit={submit}>
      <p className="muted">{t("settings.form_note")}</p>
      <fieldset>
        <legend>{t("settings.about")}</legend>
        <div className="fields">
          {text("title", { label: t("choice.name"), required: true, full: true })}
          {text("description", {
            label: t("choice.description"),
            required: true,
            full: true,
            rows: 3,
          })}
          <Lines
            key={begin}
            label={t("settings.tags")}
            value={at("tags")}
            onChange={(tags) => set("tags", tags)}
          />
          {text("language", {
            label: t("settings.language"),
            hint: t("settings.language_hint"),
            pattern: "[a-z]{2,3}(-[A-Za-z0-9]{1,8})*",
          })}
          {text("rights", { label: t("settings.rights"), hint: t("settings.rights_hint") })}
          {text("operator", { label: t("settings.operator") })}
          {text("notes", { label: t("settings.notes"), full: true, rows: 2 })}
        </div>
      </fieldset>
      {saved.limits !== undefined && (
        <fieldset>
          <legend>{t("settings.limits")}</legend>
          <p className="muted">{t("settings.limits_note")}</p>
          <div className="fields">
            {text("limits/max_bytes", {
              label: named("option", "max_bytes"),
              hint: t("option.size_hint"),
            })}
            {count("limits/max_items", t("settings.max_items"))}
            {text("limits/max_duration", {
              label: named("option", "max_duration"),
              hint: t("option.duration_hint"),
            })}
          </div>
        </fieldset>
      )}
      {strategy ? (
        <OptionFields
          key={`${begin} options`}
          schema={strategy.options_schema}
          values={sectionAt(saved, edits, OPTIONS)}
          onChange={(options) => onChange(withSection(saved, edits, OPTIONS, options))}
        />
      ) : (
        strategies && (
          <p className="note">
            {t("settings.no_strategy", { name: String(at("strategy/id") ?? "") })}
          </p>
        )
      )}
      <details>
        <summary>{t("settings.network")}</summary>
        <div className="fields">
          <Policy
            value={String(at("network/robots_policy") ?? POLICIES[0])}
            onChange={(value) => set("network/robots_policy", value)}
          />
          {count("network/per_host_rps", t("settings.rps"), "2")}
          {count("network/per_host_connections", t("settings.connections"), "2")}
        </div>
      </details>
      <Outcome project={project} dirty={dirty} save={save} />
      <div className="actions">
        <Button type="submit" kind="main" disabled={!dirty || save.isPending}>
          {t("settings.save")}
        </Button>
        {dirty && (
          <Button
            onClick={() => {
              onChange({});
              setRound(round + 1);
            }}
          >
            {t("settings.discard")}
          </Button>
        )}
      </div>
    </form>
  );
}

function TextEditor({
  project,
  file,
  draft,
  onChange: keep,
}: Shared & { draft: Draft["text"]; onChange: (text: Draft["text"]) => void }) {
  const { t } = useText();
  const id = useId();
  const field = useRef<HTMLTextAreaElement>(null);
  const save = useProjectEdit(project.project_id);
  const onChange = (text: Draft["text"]) => {
    save.reset();
    keep(text);
  };
  const text = draft?.text ?? file.text;
  // somebody else wrote the file after this text was begun
  const behind = draft !== null && draft.sha256 !== file.sha256;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const body = { text, sha256: draft?.sha256 ?? file.sha256 };
    save.mutate(body, { onSuccess: () => keep(null) });
  };
  const show = (line: number) => {
    const area = field.current;
    if (!area) return;
    const lines = text.split("\n");
    const start = lines.slice(0, line - 1).reduce((sum, one) => sum + one.length + 1, 0);
    area.focus();
    area.setSelectionRange(start, start + (lines[line - 1]?.length ?? 0));
    area.scrollTop = (area.scrollHeight / lines.length) * Math.max(0, line - 4);
  };
  return (
    <form onSubmit={submit}>
      <p className="muted" id={`${id}-note`}>
        {t("settings.text_note")}
      </p>
      <label htmlFor={id}>
        {t("settings.file")} <code className="wrap">{`${project.folder}/project.yaml`}</code>
      </label>
      <textarea
        ref={field}
        id={id}
        className="editor"
        rows={Math.min(30, Math.max(12, text.split("\n").length + 1))}
        wrap="off"
        spellCheck={false}
        autoCapitalize="off"
        aria-describedby={`${id}-note`}
        value={text}
        onChange={({ target }) =>
          onChange({ text: target.value, sha256: draft?.sha256 ?? file.sha256 })
        }
      />
      {!draft && !save.isSuccess && file.problems.length > 0 && (
        <Problem failure={{ ...INVALID, problems: file.problems }} onLine={show} />
      )}
      {behind && (
        <div className="note" role="alert">
          <p>{t("settings.changed")}</p>
          <div className="actions">
            <Button onClick={() => onChange(null)}>{t("settings.show_file")}</Button>
            <Button onClick={() => onChange({ text, sha256: file.sha256 })}>
              {t("settings.keep_mine")}
            </Button>
          </div>
        </div>
      )}
      <Outcome project={project} dirty={draft !== null} save={save} onLine={show} />
      <div className="actions">
        <Button type="submit" kind="main" disabled={!draft || behind || save.isPending}>
          {t("settings.save")}
        </Button>
        {draft && !behind && (
          <Button onClick={() => onChange(null)}>{t("settings.discard")}</Button>
        )}
      </div>
    </form>
  );
}
const INVALID = { code: "invalid", message: "", exit_code: null, details: {} };

/** What came of saving, and what the changes mean for a capture that waits. */
function Outcome({
  project,
  dirty,
  save,
  onLine,
}: {
  project: ProjectDetail;
  dirty: boolean;
  save: ReturnType<typeof useProjectEdit>;
  onLine?: (line: number) => void;
}) {
  const { t } = useText();
  const warnings = save.data?.problems ?? [];
  return (
    <>
      {dirty && project.unfinished && <p className="note">{t("settings.unfinished")}</p>}
      {save.isError && <Problem error={save.error} {...(onLine ? { onLine } : {})} />}
      {save.isSuccess && !dirty && (
        <div className="note" role="status">
          <p>{t("settings.saved")}</p>
          {warnings.map((one) => (
            <p key={`${one.path} ${one.message}`} lang="en">
              <code>{one.path}</code> {one.message}
            </p>
          ))}
        </div>
      )}
    </>
  );
}

interface TextFieldProps {
  label: string;
  value: string;
  onChange: (value: string) => void;
  hint?: string;
  kind?: "text" | "number";
  rows?: number;
  required?: boolean;
  full?: boolean;
  pattern?: string;
  placeholder?: string | undefined;
}

function TextField({ label, value, onChange, hint, kind, rows, full, ...more }: TextFieldProps) {
  const id = useId();
  const shared = {
    id,
    value,
    ...(hint ? { "aria-describedby": `${id}-hint` } : {}),
    onChange: ({ target }: { target: { value: string } }) => onChange(target.value),
  };
  return (
    <div className={`field${full ? " full" : ""}`}>
      <label htmlFor={id}>{label}</label>
      {rows ? (
        <textarea {...shared} rows={rows} required={more.required} />
      ) : (
        <input
          {...shared}
          {...more}
          type={kind ?? "text"}
          {...(kind === "number" ? { min: 0, step: "any" } : {})}
        />
      )}
      {hint && (
        <span id={`${id}-hint`} className="muted">
          {hint}
        </span>
      )}
    </div>
  );
}

function Lines({
  label,
  value,
  onChange,
}: {
  label: string;
  value: unknown;
  onChange: (value: string[] | undefined) => void;
}) {
  const { t } = useText();
  const id = useId();
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <textarea
        id={id}
        rows={2}
        placeholder={t("choice.lines")}
        defaultValue={Array.isArray(value) ? value.join("\n") : ""}
        onChange={({ target }) => {
          const lines = target.value.split("\n").map((line) => line.trim());
          const given = lines.filter(Boolean);
          onChange(given.length > 0 ? given : undefined);
        }}
      />
    </div>
  );
}

function Policy({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  const { t } = useText();
  const id = useId();
  return (
    <div className="field">
      <label htmlFor={id}>{t("settings.robots")}</label>
      <select id={id} value={value} onChange={({ target }) => onChange(target.value)}>
        {POLICIES.map((one) => (
          <option key={one} value={one}>
            {t(`settings.robots_${one}`)}
          </option>
        ))}
      </select>
    </div>
  );
}

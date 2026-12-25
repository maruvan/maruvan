import { type FormEvent, useId, useState } from "react";
import { failureOf } from "../api/client.ts";
import { useCollections, useCreateProject, useStrategies } from "../api/queries.ts";
import type { Assessment, Candidate, Detection, Strategy } from "../api/schema.ts";
import { Badge, Button, Command, Loading, Problem } from "../components/basic.tsx";
import { OptionFields, type Options } from "../components/options.tsx";
import type { Language } from "../format.ts";
import { useText } from "../i18n.ts";
import { Link, navigate } from "../router.tsx";

/** Why a strategy cannot be used from the interface now, or null. */
function obstacle(offer: Assessment, strategy: Strategy | undefined): string | null {
  const needs = offer.requires ?? [];
  if (needs.some((need) => need.startsWith("credential"))) return "login";
  if (strategy === undefined || strategy.available) return null;
  return needs.find((need) => need.startsWith("tool:")) ?? "other";
}

/** The choice card (FR-UI-03, FR-DET-05): what was found, how to save it and what to call it.
 * The technical part is under "Details". */
export function Choice({ detection, onOther }: { detection: Detection; onOther: () => void }) {
  const { t, named, language } = useText();
  const strategies = useStrategies();
  const candidates = detection.result?.candidates ?? [];
  const [chosen, setChosen] = useState(candidates[0]?.candidate_id);
  const candidate = candidates.find((one) => one.candidate_id === chosen) ?? candidates[0];
  if (strategies.isPending) return <Loading />;
  if (strategies.isError) return <Problem error={strategies.error} />;
  if (candidate === undefined) return null;
  return (
    <section aria-label={t("choice.found")} className="choice">
      <div className="head">
        <h2>
          {named("type", candidate.resource_type)}
          {candidate.title ? `: ${candidate.title}` : ""}
        </h2>
        <Button kind="quiet" onClick={onOther}>
          {t("choice.other")}
        </Button>
      </div>
      {candidates.length > 1 && (
        <fieldset className="options">
          <legend>{t("choice.what")}</legend>
          {candidates.map((one) => (
            <label key={one.candidate_id} className="option">
              <input
                type="radio"
                name="candidate"
                checked={one === candidate}
                onChange={() => setChosen(one.candidate_id)}
              />
              <span>
                <strong>{named("scope", one.scope)}</strong>{" "}
                <span className="muted">{named("type", one.resource_type)}</span>
                <span className="muted wrap block">{one.canonical_url}</span>
              </span>
            </label>
          ))}
        </fieldset>
      )}
      <Offer
        key={candidate.candidate_id}
        detection={detection}
        candidate={candidate}
        strategies={strategies.data.strategies}
        language={language}
      />
    </section>
  );
}

function Offer({
  detection,
  candidate,
  strategies,
  language,
}: {
  detection: Detection;
  candidate: Candidate;
  strategies: Strategy[];
  language: Language;
}) {
  const { t } = useText();
  const create = useCreateProject();
  const collections = useCollections();
  const about = (offer: Assessment) => strategies.find((one) => one.id === offer.strategy_id);
  const usable = candidate.strategies.filter((offer) => !obstacle(offer, about(offer)));
  const [chosen, setChosen] = useState(usable[0]?.strategy_id);
  const [options, setOptions] = useState<Record<string, Options>>({});
  // what the user typed; the rest follows the draft, also in another language
  const [typed, setTyped] = useState<Record<string, string>>({});
  const id = useId();
  const draft = detection.drafts[candidate.candidate_id];
  const strategy = strategies.find((one) => one.id === chosen);
  const text = (field: "title" | "description" | "name" | "collection") =>
    typed[field] ?? (field === "collection" ? "" : (draft?.[field] ?? ""));
  const type = (field: string, value: string) => setTyped({ ...typed, [field]: value });

  const save = (name = text("name")) => {
    if (chosen === undefined) return;
    create.mutate(
      {
        detection_id: detection.detection_id,
        candidate_id: candidate.candidate_id,
        strategy_id: chosen,
        options: options[chosen] ?? {},
        name,
        title: text("title"),
        description: text("description"),
        collection: text("collection"),
        language,
        run: true,
      },
      {
        onSuccess: ({ project, run_error }) => {
          if (run_error === null) navigate(`/projects/${project.project_id}`);
        },
      },
    );
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    save();
  };

  if (candidate.strategies.length === 0) return <p>{t("choice.nothing")}</p>;
  const notQueued = create.data?.run_error;
  if (create.data && notQueued) {
    return (
      <Problem failure={notQueued}>
        <p>{t("choice.not_queued")}</p>
        <Link href={`/projects/${create.data.project.project_id}`}>{t("choice.open")}</Link>
      </Problem>
    );
  }
  return (
    <form onSubmit={submit}>
      <fieldset className="options">
        <legend>{t("choice.how")}</legend>
        {candidate.strategies.map((offer) => (
          <StrategyCard
            key={offer.strategy_id}
            offer={offer}
            strategy={about(offer)}
            candidate={candidate}
            language={language}
            checked={offer.strategy_id === chosen}
            onChoose={() => setChosen(offer.strategy_id)}
          />
        ))}
      </fieldset>
      {strategy && (
        <OptionFields
          key={strategy.id}
          schema={strategy.options_schema}
          values={options[strategy.id] ?? {}}
          onChange={(values) => setOptions({ ...options, [strategy.id]: values })}
        />
      )}
      <fieldset>
        <legend>{t("choice.project")}</legend>
        <div className="fields">
          <div className="field full">
            <label htmlFor={`${id}-title`}>{t("choice.name")}</label>
            <input
              id={`${id}-title`}
              required
              value={text("title")}
              onChange={(event) => type("title", event.target.value)}
            />
          </div>
          <div className="field full">
            <label htmlFor={`${id}-description`}>{t("choice.description")}</label>
            <textarea
              id={`${id}-description`}
              rows={2}
              value={text("description")}
              onChange={(event) => type("description", event.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor={`${id}-name`}>{t("choice.folder")}</label>
            <input
              id={`${id}-name`}
              required
              pattern="[a-z0-9]+(-[a-z0-9]+)*"
              maxLength={100}
              aria-describedby={`${id}-name-hint`}
              value={text("name")}
              onChange={(event) => type("name", event.target.value)}
            />
            <span id={`${id}-name-hint`} className="muted">
              {t("choice.folder_note")}
            </span>
          </div>
          <div className="field">
            <label htmlFor={`${id}-collection`}>{t("choice.collection")}</label>
            <input
              id={`${id}-collection`}
              list={`${id}-collections`}
              pattern="[a-z0-9]+(-[a-z0-9]+)*"
              aria-describedby={`${id}-collection-hint`}
              value={text("collection")}
              onChange={(event) => type("collection", event.target.value)}
            />
            <datalist id={`${id}-collections`}>
              {collections.data?.collections.map((one) => (
                <option key={one.name} value={one.name} />
              ))}
            </datalist>
            <span id={`${id}-collection-hint`} className="muted">
              {t("choice.collection_note")}
            </span>
          </div>
        </div>
      </fieldset>
      {create.isError && (
        <Exists
          error={create.error}
          onRename={(name) => {
            type("name", name);
            save(name);
          }}
        />
      )}
      <div className="actions">
        <Button type="submit" kind="main" disabled={create.isPending || chosen === undefined}>
          {t(create.isPending ? "choice.submitting" : "choice.submit")}
        </Button>
      </div>
    </form>
  );
}

/** A refusal; for a name that is taken, with both ways out. */
function Exists({ error, onRename }: { error: unknown; onRename: (name: string) => void }) {
  const { t } = useText();
  const { code, details } = failureOf(error);
  return (
    <Problem error={error}>
      {code === "project_exists" && (
        <div className="actions">
          {typeof details.project_id === "string" && (
            <Link className="button plain" href={`/projects/${details.project_id}`}>
              {t("choice.exists")}
            </Link>
          )}
          {typeof details.free_name === "string" && (
            <Button onClick={() => onRename(details.free_name as string)}>
              {t("choice.rename", { name: details.free_name })}
            </Button>
          )}
        </div>
      )}
    </Problem>
  );
}

function StrategyCard({
  offer,
  strategy,
  candidate,
  language,
  checked,
  onChoose,
}: {
  offer: Assessment;
  strategy: Strategy | undefined;
  candidate: Candidate;
  language: Language;
  checked: boolean;
  onChoose: () => void;
}) {
  const { t, number, bytes, duration } = useText();
  const id = useId();
  const title = strategy?.title[language] ?? strategy?.title.en ?? offer.strategy_id;
  const blocked = obstacle(offer, strategy);
  const size = { ...candidate.estimate, ...offer.estimate };
  const facts = [
    typeof size.duration_s === "number" && t("choice.takes", { time: duration(size.duration_s) }),
    typeof size.requests === "number" && t("count.requests", { count: size.requests }),
    typeof size.bytes === "number" && t("choice.size", { size: bytes(size.bytes) }),
  ].filter(Boolean);
  const points = (texts: string[] | undefined, mark: string, kind: string, label: string) =>
    texts?.map((text) => (
      <li key={text} className={kind}>
        <span role="img" aria-label={label}>
          {mark}
        </span>
        {text}
      </li>
    ));
  return (
    <div className={`option strategy${checked ? " chosen" : ""}`}>
      <input
        type="radio"
        name="strategy"
        id={id}
        checked={checked}
        disabled={blocked !== null}
        onChange={onChoose}
        aria-describedby={`${id}-about`}
      />
      <div>
        <label htmlFor={id}>
          <strong>{title}</strong>
        </label>{" "}
        {offer.recommended && <Badge kind="good">{t("choice.recommended")}</Badge>}
        <div id={`${id}-about`}>
          <ul className="points">
            {points(offer.pros, "+", "pro", t("choice.for"))}
            {points(offer.cons, "−", "con", t("choice.against"))}
            {points(offer.warnings, "!", "mind", t("choice.warning"))}
          </ul>
          {facts.length > 0 && (
            <p className="muted">{`${t("choice.estimate")}: ${facts.join(", ")}`}</p>
          )}
          <Obstacle what={blocked} reason={strategy?.unavailable_reason ?? null} />
        </div>
        <details>
          <summary>{t("choice.details")}</summary>
          <dl>
            <dt>{t("choice.evidence")}</dt>
            <dd lang="en">
              <ul>
                {candidate.evidence?.map((line) => (
                  <li key={line} className="wrap">
                    {line}
                  </li>
                ))}
              </ul>
            </dd>
            <dt>{t("choice.confidence")}</dt>
            <dd>{number(candidate.confidence, 2)}</dd>
            {offer.rating && (
              <>
                <dt>{t("choice.rating")}</dt>
                <dd>
                  {(["completeness", "speed", "access", "reliability"] as const)
                    .map((one) => `${t(`choice.${one}`)} ${number(offer.rating?.[one] ?? 0, 2)}`)
                    .join(", ")}
                </dd>
              </>
            )}
            <dt>{t("choice.strategy")}</dt>
            <dd>
              <code>{offer.strategy_id}</code> {strategy?.version}
              <span className="block">{strategy?.description[language]}</span>
            </dd>
            <dt>{t("choice.address")}</dt>
            <dd className="wrap">{candidate.canonical_url}</dd>
            {candidate.platform && (
              <>
                <dt>{t("choice.platform")}</dt>
                <dd>{candidate.platform}</dd>
              </>
            )}
          </dl>
        </details>
      </div>
    </div>
  );
}

function Obstacle({ what, reason }: { what: string | null; reason: string | null }) {
  const { t } = useText();
  if (what === null) return null;
  if (what === "login") return <p className="note">{t("choice.needs_login")}</p>;
  if (what === "other") {
    return (
      <p className="note">
        {t("choice.unusable")} <span lang="en">{reason}</span>
      </p>
    );
  }
  const name = what.slice("tool:".length);
  return (
    <div className="note">
      <p>{t("choice.needs_tool", { name })}</p>
      <Command>{`maruvan tools install ${name}`}</Command>
    </div>
  );
}

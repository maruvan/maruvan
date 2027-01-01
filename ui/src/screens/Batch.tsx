import { useQueryClient } from "@tanstack/react-query";
import { type FormEvent, memo, useId } from "react";
import { call } from "../api/client.ts";
import { useAgain, useCollections, useStrategies } from "../api/queries.ts";
import type { Batch, BatchLink, Failure, Strategy } from "../api/schema.ts";
import { changeWork, saveLinks, stopSaving, useWork } from "../batch.ts";
import { Button, Problem } from "../components/basic.tsx";
import { useText } from "../i18n.ts";
import {
  candidateOf,
  isWanted,
  isWorthAnotherTry,
  knownOf,
  obstacle,
  type Policy,
  reasonOf,
  sizeOf,
  type Way,
  wayOf,
} from "../links.ts";
import { Link, withQuery } from "../router.tsx";

const POLICIES: Policy[] = ["recommended", "warc_only"];

/** A list of links (FR-UI-01): what each of them is, one way to save for all of them and another
 * one where the user wants it, and a project for each. */
export function BatchTable({ batch, onOther }: { batch: Batch; onOther: () => void }) {
  const text = useText();
  const { t, bytes, language } = text;
  const client = useQueryClient();
  const strategies = useStrategies().data?.strategies ?? [];
  const work = useWork(batch.batch_id);
  const again = useAgain(batch.batch_id);
  const { links, batch_id } = batch;
  const ready = links.filter((link) => link.state !== "running").length;
  const running = batch.state === "running";
  const possible = links.filter((link) => link.project === null && wayOf(link, work) !== null);
  const wanted = links.filter((link) => isWanted(link, work));
  const failed = links.filter(isWorthAnotherTry);
  const size = sizeOf(wanted, work);
  const { saving } = work;
  const cancel = () =>
    void call("cancel_batch", { path: { batch_id } }).catch(
      () => {}, // the event or the next look says how it ended
    );
  const submit = (event: FormEvent) => {
    event.preventDefault();
    void saveLinks(client, batch, language);
  };
  return (
    <section aria-label={t("batch.title")} className="choice">
      <div className="head">
        <h2>{t("batch.title")}</h2>
        <Button kind="quiet" onClick={onOther}>
          {t("batch.other")}
        </Button>
      </div>
      <p role="status">
        {t("batch.recognized", { done: text.number(ready), total: text.number(links.length) })}
      </p>
      {running && (
        <div>
          <progress aria-label={t("batch.recognizing")} value={ready} max={links.length} />
          <div className="actions">
            <Button onClick={cancel}>{t("action.cancel")}</Button>
          </div>
        </div>
      )}
      <form onSubmit={submit}>
        <ForAll batchId={batch_id} disabled={saving !== null} />
        <div className="scroll">
          <table aria-label={t("batch.title")} className="links">
            <thead>
              <tr>
                <td>
                  <input
                    type="checkbox"
                    aria-label={t("batch.all")}
                    checked={possible.length > 0 && wanted.length === possible.length}
                    disabled={possible.length === 0 || saving !== null}
                    onChange={({ target }) =>
                      changeWork(batch_id, () => ({
                        wanted: Object.fromEntries(
                          possible.map((link) => [link.detection_id, target.checked]),
                        ),
                      }))
                    }
                  />
                </td>
                <th scope="col">{t("save.link")}</th>
                <th scope="col">{t("batch.what")}</th>
                <th scope="col">{t("choice.how")}</th>
                <th scope="col">{t("batch.mind")}</th>
              </tr>
            </thead>
            <tbody>
              {links.map((link) => (
                <Row
                  key={link.detection_id}
                  batchId={batch_id}
                  link={link}
                  strategies={strategies}
                  way={wayOf(link, work)}
                  wanted={isWanted(link, work)}
                  failure={work.failures[link.detection_id]}
                  disabled={saving !== null}
                />
              ))}
            </tbody>
          </table>
        </div>
        {again.isError && <Problem error={again.error} />}
        {wanted.length > 0 && (
          <p className="muted">
            {`${t("choice.estimate")}: `}
            {[
              size.bytes > 0 && t("choice.size", { size: bytes(size.bytes) }),
              size.unknown > 0 && t("batch.unknown", { number: text.number(size.unknown) }),
            ]
              .filter(Boolean)
              .join(", ")}
          </p>
        )}
        {saving && (
          <>
            <p role="status">
              {t("batch.saving", {
                done: text.number(saving.done),
                total: text.number(saving.total),
              })}
            </p>
            <progress aria-label={t("choice.submitting")} value={saving.done} max={saving.total} />
          </>
        )}
        <div className="actions">
          {saving ? (
            <Button onClick={() => stopSaving(batch_id)}>{t("batch.stop")}</Button>
          ) : (
            <Button type="submit" kind="main" disabled={wanted.length === 0}>
              {t("batch.save", { number: text.number(wanted.length) })}
            </Button>
          )}
          {failed.length > 0 && !running && !saving && (
            <Button
              disabled={again.isPending}
              onClick={() =>
                again.mutate({ detection_ids: failed.map((link) => link.detection_id) })
              }
            >
              {t("batch.again", { number: text.number(failed.length) })}
            </Button>
          )}
        </div>
      </form>
    </section>
  );
}

/** What holds for the whole list. */
function ForAll({ batchId, disabled }: { batchId: string; disabled: boolean }) {
  const { t } = useText();
  const id = useId();
  const { policy, collection } = useWork(batchId);
  const collections = useCollections().data?.collections ?? [];
  return (
    <fieldset disabled={disabled}>
      <legend>{t("batch.for_all")}</legend>
      <div className="fields">
        <div className="field">
          <label htmlFor={`${id}-policy`}>{t("choice.how")}</label>
          <select
            id={`${id}-policy`}
            aria-describedby={`${id}-policy-hint`}
            value={policy}
            onChange={({ target }) =>
              changeWork(batchId, () => ({ policy: target.value as Policy, ways: {} }))
            }
          >
            {POLICIES.map((one) => (
              <option key={one} value={one}>
                {t(`batch.${one}`)}
              </option>
            ))}
          </select>
          <span id={`${id}-policy-hint`} className="muted">
            {t("batch.policy_note")}
          </span>
        </div>
        <div className="field">
          <label htmlFor={`${id}-collection`}>{t("choice.collection")}</label>
          <input
            id={`${id}-collection`}
            list={`${id}-collections`}
            pattern="[a-z0-9]+(-[a-z0-9]+)*"
            aria-describedby={`${id}-collection-hint`}
            value={collection}
            onChange={({ target }) => changeWork(batchId, () => ({ collection: target.value }))}
          />
          <datalist id={`${id}-collections`}>
            {collections.map((one) => (
              <option key={one.name} value={one.name} />
            ))}
          </datalist>
          <span id={`${id}-collection-hint`} className="muted">
            {`${t("choice.collection_note")} ${t("choice.folder_note")}`}
          </span>
        </div>
      </div>
    </fieldset>
  );
}

const key = (way: Pick<Way, "candidate_id" | "strategy_id">) =>
  `${way.candidate_id} ${way.strategy_id}`;

// a list of hundreds of links is drawn again with every project that is made
const Row = memo(function Row({
  batchId,
  link,
  strategies,
  way,
  wanted,
  failure,
  disabled,
}: {
  batchId: string;
  link: BatchLink;
  strategies: Strategy[];
  way: Way | null;
  wanted: boolean;
  failure: Failure | undefined;
  disabled: boolean;
}) {
  const { t, named, language } = useText();
  const candidates = (link.result?.candidates ?? []).filter((one) => one.strategies.length > 0);
  const candidate = candidateOf(link, way);
  const name = candidate?.title || link.url;
  const id = link.detection_id;
  const titleOf = (strategy: string) => {
    const title = strategies.find((one) => one.id === strategy)?.title;
    return title?.[language] ?? title?.en ?? strategy;
  };
  const choose = (chosen: string) =>
    changeWork(batchId, ({ ways, policy }) => {
      const own = link.choices?.[policy];
      const [candidate_id = "", strategy_id = ""] = chosen.split(" ");
      // the way of the policy comes with its options
      const next = own && key(own) === chosen ? own : { candidate_id, strategy_id, options: {} };
      return { ways: { ...ways, [id]: next } };
    });
  return (
    <tr>
      <td>
        <input
          type="checkbox"
          aria-label={t("batch.save_link", { name })}
          checked={wanted}
          disabled={disabled || way === null || link.project !== null}
          onChange={({ target }) =>
            changeWork(batchId, (work) => ({ wanted: { ...work.wanted, [id]: target.checked } }))
          }
        />
      </td>
      <th scope="row">
        <span className="wrap">{name}</span>
        {name !== link.url && <span className="muted wrap block">{link.url}</span>}
      </th>
      <td>
        {candidate && (
          <>
            {named("type", candidate.resource_type)}
            <span className="muted block">{named("scope", candidate.scope)}</span>
          </>
        )}
      </td>
      <td>
        {candidates.length > 0 && link.project === null && (
          <>
            <select
              aria-label={t("batch.how_link", { name })}
              value={way ? key(way) : ""}
              disabled={disabled}
              onChange={({ target }) => choose(target.value)}
            >
              {way === null && <option value="">{t("batch.no_way")}</option>}
              {candidates.map((one) => (
                <optgroup
                  key={one.candidate_id}
                  label={`${named("scope", one.scope)}: ${named("type", one.resource_type)}`}
                >
                  {one.strategies.map((offer) => (
                    <option
                      key={offer.strategy_id}
                      value={key({ ...one, ...offer })}
                      disabled={
                        obstacle(
                          offer,
                          strategies.find((strategy) => strategy.id === offer.strategy_id),
                        ) !== null
                      }
                    >
                      {titleOf(offer.strategy_id)}
                    </option>
                  ))}
                </optgroup>
              ))}
            </select>
            <Link
              className="under"
              href={withQuery({ detection: id })}
              aria-label={t("batch.settings_link", { name })}
            >
              {t("batch.settings")}
            </Link>
          </>
        )}
      </td>
      <td>
        <Notes link={link} way={way} strategies={strategies} titleOf={titleOf} />
        {failure && <NotSaved failure={failure} />}
      </td>
    </tr>
  );
});

/** What the user should know of a link before it is saved, or why it cannot be. */
function Notes({
  link,
  way,
  strategies,
  titleOf,
}: {
  link: BatchLink;
  way: Way | null;
  strategies: Strategy[];
  titleOf: (strategy: string) => string;
}) {
  const text = useText();
  const { t } = text;
  const { state, result, project, error } = link;
  if (project) {
    return (
      <>
        {`${t("batch.project")} `}
        <Link href={`/projects/${project.project_id}`}>{project.title}</Link>
      </>
    );
  }
  if (state === "running") return <span className="muted">{t("batch.waiting")}</span>;
  if (state === "cancelled") return t("save.cancelled");
  if (error) return error.code === "usage" ? t("save.invalid") : text.error(error.code).title;
  if (!result) return null;
  if (result.candidates.length === 0) {
    return (
      <>
        {t(`unavailable.${reasonOf(result)}.title`)}{" "}
        <Link className="under" href={withQuery({ detection: link.detection_id })}>
          {t("batch.what_to_do")}
        </Link>
      </>
    );
  }
  const candidate = candidateOf(link, way);
  const known = knownOf(link, way);
  const offer = candidate?.strategies.find((one) => one.strategy_id === way?.strategy_id);
  const best = candidate?.strategies.find((one) => one.recommended);
  const missing =
    best &&
    best !== offer &&
    obstacle(
      best,
      strategies.find((one) => one.id === best.strategy_id),
    );
  const notes = [
    known && (
      <>
        {`${t("batch.known")} `}
        <Link href={`/projects/${known.project_id}`}>{known.title}</Link>
      </>
    ),
    result.tls_verify === false && t("batch.no_check"),
    !candidate?.strategies.length && t("choice.nothing"),
    best &&
      missing &&
      (missing === "login"
        ? t("batch.needs_login", { name: titleOf(best.strategy_id) })
        : missing === "other"
          ? t("batch.needs_away", { name: titleOf(best.strategy_id) })
          : t("batch.needs_tool", {
              name: titleOf(best.strategy_id),
              tool: missing.slice("tool:".length),
            })),
    ...(offer?.warnings ?? []),
  ].filter(Boolean);
  if (notes.length === 0) return null;
  return (
    <ul className="notes">
      {notes.map((note, index) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: the notes of a link have no other name
        <li key={index}>{note}</li>
      ))}
    </ul>
  );
}

function NotSaved({ failure }: { failure: Failure }) {
  const { t, error } = useText();
  const { title, action } = error(failure.code);
  return (
    <div role="alert">
      <strong>{title}</strong> {action}
      <details>
        <summary>{t("action.details")}</summary>
        <p className="wrap" lang="en">
          {[failure.message, ...failure.problems.map((one) => `${one.path}: ${one.message}`)].join(
            "; ",
          )}
        </p>
      </details>
    </div>
  );
}

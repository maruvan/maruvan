import { type FormEvent, type KeyboardEvent, useEffect, useRef, useState } from "react";
import { call, failureOf } from "../api/client.ts";
import {
  useAgain,
  useBatch,
  useDetect,
  useDetectBatch,
  useDetection,
  useJobs,
  useProjects,
  useStatus,
} from "../api/queries.ts";
import type { Batch, Detection } from "../api/schema.ts";
import { useWork } from "../batch.ts";
import { Button, Problem, Title } from "../components/basic.tsx";
import { ChooseFiles, Dropped } from "../components/drop.tsx";
import { JobCard } from "../components/jobs.tsx";
import { ProjectTable } from "../components/projects.tsx";
import { changeDropped, takeLinks, useDropped } from "../drop.ts";
import { useText } from "../i18n.ts";
import { linksOf, reasonOf, wayOf } from "../links.ts";
import { Link, navigate, useAddress, withQuery } from "../router.tsx";
import { BatchTable } from "./Batch.tsx";
import { Choice, type FromList } from "./Choice.tsx";

/** As many lines of a list as the field shows while it is written, and above its table. */
const [LINES, LINES_ABOVE] = [8, 3];

/** From a link to a project (FR-UI-02, FR-UI-03), or from a list of them to many (FR-UI-01). What
 * was recognized is in the address of the screen, so reloading the page does not ask the site
 * again. */
export function Save() {
  const { t, language } = useText();
  const { query } = useAddress();
  const [id, batchId] = [query.get("detection"), query.get("batch")];
  const detection = useDetection(id, language);
  const batch = useBatch(batchId, language);
  const one = useDetect();
  const many = useDetectBatch();
  const detect = many.isIdle ? one : many;
  const form = useRef<HTMLFormElement>(null);
  const [link, setLink] = useState("");
  const [invalid, setInvalid] = useState(false);
  // a new link that was refused, or is on its way, takes the place of the last result
  const asked = detect.isIdle || detect.isSuccess;
  const latest = id !== null && detection.data?.detection_id === id ? detection.data : null;
  const found = asked ? latest : null;
  const list = asked && batchId !== null && batch.data?.batch_id === batchId ? batch.data : null;
  const given = list ? list.links.map((one) => one.url).join("\n") : latest?.url;
  useEffect(() => {
    if (given) setLink(given);
  }, [given]);
  const { lists } = useDropped();
  useEffect(() => {
    const links = lists ? takeLinks() : [];
    if (links.length === 0) return;
    // behind the links that are not recognized yet
    setLink((now) => [...(now === given ? [] : [now.trim()]), ...links].filter(Boolean).join("\n"));
    document.getElementById("link")?.focus();
  }, [lists, given]);

  const start = (url: string, tls_verify = true) => {
    many.reset();
    one.mutate(
      { url, tls_verify },
      { onSuccess: ({ detection_id }) => navigate(`/?detection=${detection_id}`) },
    );
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const links = linksOf(link);
    changeDropped({ lists: null });
    if (links.length > 1) {
      many.mutate(link, { onSuccess: ({ batch_id }) => navigate(`/?batch=${batch_id}`) });
    } else if (links[0]) start(links[0]);
    else setInvalid(true);
  };
  // one link is sent with Enter, as in any field of an address; a list has Enter for its lines
  const press = (event: KeyboardEvent) => {
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    if (link.includes("\n") && !event.ctrlKey && !event.metaKey) return;
    event.preventDefault();
    if (!running) form.current?.requestSubmit();
  };
  const running =
    detect.isPending || found?.state === "running" || (id === null && list?.state === "running");
  const other = () => {
    setLink("");
    navigate("/");
    document.getElementById("link")?.focus();
  };

  return (
    <>
      <Title tab={t("save.title")}>{t("save.title")}</Title>
      <p className="lead">{t("save.lead")}</p>
      <form className="link" ref={form} onSubmit={submit} noValidate>
        <label htmlFor="link">{t("save.link")}</label>
        <textarea
          id="link"
          rows={Math.min(link.split("\n").length, link === given ? LINES_ABOVE : LINES)}
          inputMode="url"
          autoComplete="off"
          spellCheck={false}
          placeholder={t("save.placeholder")}
          aria-describedby="link-hint"
          value={link}
          aria-invalid={invalid && !link}
          onKeyDown={press}
          onChange={(event) => setLink(event.target.value)}
        />
        <Button type="submit" kind="main" disabled={running}>
          {t("save.submit")}
        </Button>
        <span id="link-hint" className="muted">
          {t("save.several")}
        </span>
      </form>
      <ChooseFiles />
      <Dropped />
      {detect.isError &&
        (failureOf(detect.error).code === "usage" ? (
          <div className="note bad" role="alert">
            <strong>{t("save.invalid")}</strong>
            <p>{t("save.invalid_action")}</p>
          </div>
        ) : (
          <Problem error={detect.error} />
        ))}
      {asked && id !== null && detection.isError && <Problem error={detection.error} />}
      {asked && batchId !== null && batch.isError && <Problem error={batch.error} />}
      {list && id !== null && (
        <p>
          <Link href={withQuery({ detection: null })}>{t("batch.back")}</Link>
        </p>
      )}
      {list && id === null && <BatchTable batch={list} onOther={other} />}
      {found?.state === "running" && <Running detection={found} />}
      {found?.state === "cancelled" && <p role="status">{t("save.cancelled")}</p>}
      {found?.state === "failed" && found.error && <Problem failure={found.error} />}
      {found?.state === "done" &&
        (list ? (
          <FoundInList detection={found} batch={list} onOther={other} />
        ) : (
          <Found detection={found} onWithoutCheck={() => start(found.url, false)} onOther={other} />
        ))}
      {list === null && found?.state !== "done" && <Overview />}
    </>
  );
}

function Running({ detection }: { detection: Detection }) {
  const { t, duration } = useText();
  const limit = useStatus().data?.detect_timeout_s;
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const elapsed = Math.max(0, (now - Date.parse(detection.started_at)) / 1000);
  const cancel = () =>
    void call("cancel_detection", { path: { detection_id: detection.detection_id } }).catch(
      () => {}, // the event or the next look says how it ended
    );
  return (
    <section className="card">
      <p role="status">{t("save.running")}</p>
      <progress
        aria-label={t("save.running")}
        {...(limit ? { value: Math.min(elapsed, limit * 0.95), max: limit } : {})}
      />
      <div className="actions">
        {limit && (
          <span className="muted">
            {t("save.elapsed", { elapsed: duration(elapsed), limit: duration(limit) })}
          </span>
        )}
        <Button onClick={cancel}>{t("action.cancel")}</Button>
      </div>
    </section>
  );
}

/** The card of one link of a list: it starts with what the table has, and ends there. */
function FoundInList({
  detection,
  batch,
  onOther,
}: {
  detection: Detection;
  batch: Batch;
  onOther: () => void;
}) {
  const again = useAgain(batch.batch_id);
  const work = useWork(batch.batch_id);
  const link = batch.links.find((one) => one.detection_id === detection.detection_id);
  return (
    <>
      {again.isError && <Problem error={again.error} />}
      <Found
        detection={detection}
        list={{
          way: link ? wayOf(link, work) : null,
          collection: work.collection,
          onBack: () => navigate(withQuery({ detection: null })),
        }}
        onWithoutCheck={() =>
          again.mutate({ detection_ids: [detection.detection_id], tls_verify: false })
        }
        onOther={onOther}
      />
    </>
  );
}

function Found({
  detection,
  list,
  onWithoutCheck,
  onOther,
}: {
  detection: Detection;
  list?: FromList;
  onWithoutCheck: () => void;
  onOther: () => void;
}) {
  const { t } = useText();
  const result = detection.result;
  if (result === null) return null;
  if (result.candidates.length > 0) {
    // the key: another detection starts with fresh fields
    return (
      <Choice key={detection.detection_id} detection={detection} list={list} onOther={onOther} />
    );
  }
  const reason = reasonOf(result);
  return (
    <div className="note bad" role="alert">
      <strong>{t(`unavailable.${reason}.title`)}</strong>
      <p>{t(`unavailable.${reason}.action`)}</p>
      {reason === "tls_error" && (
        <>
          <p className="wrap" lang="en">
            {result.tls_problem}
          </p>
          <Button onClick={onWithoutCheck}>{t("unavailable.without_check")}</Button>
        </>
      )}
    </div>
  );
}

/** What there is already: jobs of now, the last projects, the storage. */
function Overview() {
  const { t, bytes } = useText();
  const status = useStatus().data;
  const running = useJobs("open", 5).list.data?.pages[0]?.jobs ?? [];
  const recent = useProjects({ limit: 6 }).list;
  const projects = recent.data?.pages[0]?.projects;
  return (
    <>
      {running.length > 0 && (
        <section>
          <h2>{t("save.active")}</h2>
          <ul className="cards">
            {running.map((job) => (
              <JobCard key={job.job_id} job={job} />
            ))}
          </ul>
        </section>
      )}
      <section>
        <h2>{t("save.recent")}</h2>
        {recent.isError && <Problem error={recent.error} />}
        {projects &&
          (projects.length > 0 ? (
            <ProjectTable projects={projects} label={t("save.recent")} />
          ) : (
            <p className="muted">{t("save.recent_none")}</p>
          ))}
      </section>
      {status && (
        <footer className="muted">
          <span>
            {`${t("save.storage")}: `}
            <code>{status.storage.path}</code>
          </span>
          {status.storage.free !== null && status.storage.total !== null && (
            <span>
              {t("save.storage_free", {
                free: bytes(status.storage.free),
                total: bytes(status.storage.total),
              })}
            </span>
          )}
          <span>{t("save.version", { version: status.version })}</span>
        </footer>
      )}
    </>
  );
}

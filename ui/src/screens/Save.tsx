import { type FormEvent, useEffect, useState } from "react";
import { call, failureOf } from "../api/client.ts";
import { useDetect, useDetection, useJobs, useProjects, useStatus } from "../api/queries.ts";
import type { Detection, DetectionResult } from "../api/schema.ts";
import { Button, Problem, Title } from "../components/basic.tsx";
import { JobCard } from "../components/jobs.tsx";
import { ProjectTable } from "../components/projects.tsx";
import { useText } from "../i18n.ts";
import { navigate, useAddress, withQuery } from "../router.tsx";
import { Choice } from "./Choice.tsx";

const open = (id: string | null) => navigate(id === null ? "/" : withQuery({ detection: id }));

/** From a link to a project (FR-UI-02, FR-UI-03). The detection is in the address of the
 * screen, so reloading the page does not ask the site again. */
export function Save() {
  const { t, language } = useText();
  const id = useAddress().query.get("detection");
  const detection = useDetection(id, language);
  const detect = useDetect();
  const [link, setLink] = useState("");
  const [invalid, setInvalid] = useState(false);
  // a new link that was refused, or is on its way, takes the place of the last result
  const asked = detect.isIdle || detect.isSuccess;
  const latest = id !== null && detection.data?.detection_id === id ? detection.data : null;
  const found = asked ? latest : null;
  const url = latest?.url;
  useEffect(() => {
    if (url) setLink(url);
  }, [url]);

  const start = (wanted: string, tls_verify = true) =>
    detect.mutate(
      { url: wanted, tls_verify },
      { onSuccess: ({ detection_id }) => open(detection_id) },
    );
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (link.trim()) start(link.trim());
    else setInvalid(true);
  };
  const running = detect.isPending || found?.state === "running";

  return (
    <>
      <Title tab={t("save.title")}>{t("save.title")}</Title>
      <p className="lead">{t("save.lead")}</p>
      <form className="link" onSubmit={submit} noValidate>
        <label htmlFor="link">{t("save.link")}</label>
        <input
          id="link"
          type="url"
          inputMode="url"
          autoComplete="off"
          spellCheck={false}
          placeholder={t("save.placeholder")}
          value={link}
          aria-invalid={invalid && !link}
          onChange={(event) => setLink(event.target.value)}
        />
        <Button type="submit" kind="main" disabled={running}>
          {t("save.submit")}
        </Button>
      </form>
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
      {found?.state === "running" && <Running detection={found} />}
      {found?.state === "cancelled" && <p role="status">{t("save.cancelled")}</p>}
      {found?.state === "failed" && found.error && <Problem failure={found.error} />}
      {found?.state === "done" && (
        <Found
          detection={found}
          onWithoutCheck={() => start(found.url, false)}
          onOther={() => {
            setLink("");
            open(null);
            document.getElementById("link")?.focus();
          }}
        />
      )}
      {(found === null || found.state !== "done") && <Overview />}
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

const REASONS = ["not_found", "gone", "blocked", "unreachable", "tls_error"] as const;

/** Why there is nothing to save. Only a certificate that failed the check is `tls_error` here: a
 * connection that broke off says nothing about it, and going on without the check would not help. */
function reasonOf(result: DetectionResult) {
  if (result.connection_lost) return "connection_lost";
  if (result.availability === "tls_error" && !result.tls_problem) return "tls_failed";
  return REASONS.find((one) => one === result.availability) ?? "none";
}

function Found({
  detection,
  onWithoutCheck,
  onOther,
}: {
  detection: Detection;
  onWithoutCheck: () => void;
  onOther: () => void;
}) {
  const { t } = useText();
  const result = detection.result;
  if (result === null) return null;
  if (result.candidates.length > 0) {
    // the key: another detection starts with fresh fields
    return <Choice key={detection.detection_id} detection={detection} onOther={onOther} />;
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

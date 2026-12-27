import { useId } from "react";
import { useSchedules } from "../api/queries.ts";
import { Loading, Problem, Title } from "../components/basic.tsx";
import { News } from "../components/notices.tsx";
import { NextRun, ScheduleSwitch, ScheduleText } from "../components/schedule.tsx";
import { useText } from "../i18n.ts";
import { Link } from "../router.tsx";

/** What happened while nobody looked, and what Maruvan saves by itself (FR-SCH-01, FR-SCH-04). */
export function Monitoring() {
  const { t, date } = useText();
  const id = useId();
  const list = useSchedules();
  const items = list.data?.schedules ?? [];
  return (
    <>
      <Title tab={t("monitoring.title")}>{t("monitoring.title")}</Title>
      <News />
      <section aria-labelledby={id}>
        <h2 id={id}>{t("monitoring.schedules")}</h2>
        <p className="muted">{t("schedule.text")}</p>
        {list.isPending && <Loading />}
        {list.isError && <Problem error={list.error} />}
        {list.isSuccess && items.length === 0 && (
          <p>
            {t("monitoring.none")} <Link href="/library">{t("library.title")}</Link>
          </p>
        )}
        {items.length > 0 && (
          <table aria-labelledby={id}>
            <thead>
              <tr>
                <th scope="col">{t("library.column_project")}</th>
                <th scope="col">{t("schedule.title")}</th>
                <th scope="col">{t("schedule.next")}</th>
                <th scope="col">{t("monitoring.last")}</th>
                <th scope="col">
                  <span className="unseen">{t("monitoring.action")}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.project_id}>
                  <th scope="row">
                    <Link href={`/projects/${item.project_id}`}>{item.title}</Link>
                  </th>
                  <td>
                    {item.schedule && <ScheduleText section={item.schedule} />}
                    {(item.problem ?? item.note) && (
                      <details>
                        <summary>
                          {t(item.problem ? "schedule.broken_why" : "schedule.skipped")}
                        </summary>
                        <p className="wrap" lang="en">
                          {item.problem ?? item.note}
                        </p>
                      </details>
                    )}
                  </td>
                  <td data-label={t("schedule.next")}>
                    <NextRun item={item} />
                  </td>
                  <td data-label={t("monitoring.last")}>
                    {item.last_run_at ? (
                      <time dateTime={item.last_run_at}>{date(item.last_run_at)}</time>
                    ) : (
                      <span className="muted">{t("library.never")}</span>
                    )}
                  </td>
                  <td>{!item.problem && <ScheduleSwitch item={item} />}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </>
  );
}

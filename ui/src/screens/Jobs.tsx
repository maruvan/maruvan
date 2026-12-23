import { type Group, useJobs } from "../api/queries.ts";
import { Button, Loading, Problem, Title } from "../components/basic.tsx";
import { JobCard } from "../components/jobs.tsx";
import { useText } from "../i18n.ts";

export function Jobs() {
  const { t } = useText();
  return (
    <>
      <Title tab={t("jobs.title")}>{t("jobs.title")}</Title>
      <List group="attention" title={t("jobs.attention")} none={null} />
      <List group="open" title={t("jobs.open")} none={t("jobs.open_none")} />
      <List group="finished" title={t("jobs.finished")} none={t("jobs.finished_none")} />
    </>
  );
}

/** Jobs of one group; without a text for "none" an empty group is not shown at all. */
function List({ group, title, none }: { group: Group; title: string; none: string | null }) {
  const { t } = useText();
  const list = useJobs(group);
  const jobs = list.data?.pages.flatMap((page) => page.jobs) ?? [];
  if (none === null && jobs.length === 0 && !list.isError) return null;
  return (
    <section aria-label={title}>
      <h2>{title}</h2>
      {list.isPending && <Loading />}
      {list.isError && <Problem error={list.error} />}
      {list.isSuccess && jobs.length === 0 && <p className="muted">{none}</p>}
      <ul className="cards">
        {jobs.map((job) => (
          <JobCard key={job.job_id} job={job} />
        ))}
      </ul>
      {list.hasNextPage && (
        <Button disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
          {t("action.more")}
        </Button>
      )}
    </section>
  );
}

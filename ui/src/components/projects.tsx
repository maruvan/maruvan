import type { ProjectItem } from "../api/schema.ts";
import { useText } from "../i18n.ts";
import { Link } from "../router.tsx";
import { Badge } from "./basic.tsx";
import { JobState } from "./jobs.tsx";

const KINDS: Record<string, string> = { complete: "good", partial: "warn", failed: "bad" };

export function CaptureStatus({ status }: { status: string }) {
  const { named } = useText();
  return <Badge kind={KINDS[status] ?? "plain"}>{named("capture_status", status)}</Badge>;
}

export function ProjectTable({ projects, label }: { projects: ProjectItem[]; label: string }) {
  const { t, named, number, bytes, date } = useText();
  return (
    <table aria-label={label}>
      <thead>
        <tr>
          <th scope="col">{t("library.column_project")}</th>
          <th scope="col">{t("library.column_type")}</th>
          <th scope="col">{t("library.column_last")}</th>
          <th scope="col" className="number">
            {t("library.column_captures")}
          </th>
          <th scope="col" className="number">
            {t("library.column_size")}
          </th>
        </tr>
      </thead>
      <tbody>
        {projects.map((project) => (
          <tr key={project.project_id}>
            <th scope="row">
              <Link href={`/projects/${project.project_id}`}>{project.title}</Link>
              {project.url && <span className="muted wrap block">{project.url}</span>}
            </th>
            <td>{project.resource_type && named("type", project.resource_type)}</td>
            <td>
              {project.latest?.finished_at ? (
                <>
                  <time dateTime={project.latest.finished_at}>
                    {date(project.latest.finished_at)}
                  </time>{" "}
                  <CaptureStatus status={project.latest.status} />
                </>
              ) : (
                <span className="muted">{t("library.never")}</span>
              )}{" "}
              {project.job && <JobState job={project.job} />}
            </td>
            <td className="number" data-label={t("library.column_captures")}>
              {number(project.captures)}
            </td>
            <td className="number" data-label={t("library.column_size")}>
              {bytes(project.bytes)}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

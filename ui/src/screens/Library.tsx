import { useEffect, useState } from "react";
import { useCollections, useProjects } from "../api/queries.ts";
import { Button, Loading, Problem, Title } from "../components/basic.tsx";
import { ProjectTable } from "../components/projects.tsx";
import { useText } from "../i18n.ts";
import { Link, navigate, useAddress, withQuery } from "../router.tsx";

const TYPING = 250;

export function Library() {
  const { t, number } = useText();
  const { query } = useAddress();
  const [collection, asked] = [query.get("collection") ?? "", query.get("q") ?? ""];
  const [words, setWords] = useState(asked);
  const collections = useCollections().data?.collections ?? [];
  const { list, more } = useProjects({ q: asked, collection });
  const projects = list.data?.pages.flatMap((page) => page.projects) ?? [];

  useEffect(() => {
    const timer = setTimeout(
      () => navigate(withQuery({ q: words.trim() }), { replace: true }),
      TYPING,
    );
    return () => clearTimeout(timer);
  }, [words]);

  const total = collections.reduce((sum, one) => sum + one.projects, 0);
  const choices = [{ name: "", projects: total }, ...collections];
  return (
    <div className="library">
      <div>
        <nav aria-label={t("library.collections")}>
          <h2>{t("library.collections")}</h2>
          <ul>
            {choices.map(({ name, projects: count }) => (
              <li key={name}>
                <Link
                  href={`/library${name ? `?${new URLSearchParams({ collection: name })}` : ""}`}
                  aria-current={name === collection ? "page" : undefined}
                >
                  {name || t("library.all")} <span className="muted">{number(count)}</span>
                </Link>
              </li>
            ))}
          </ul>
        </nav>
        <p>
          <Link href="/storage">{t("usage.title")}</Link>
        </p>
      </div>
      <div>
        <Title tab={t("library.title")}>{t("library.title")}</Title>
        <input
          type="search"
          className="search"
          aria-label={t("library.search")}
          placeholder={t("library.search")}
          value={words}
          onChange={(event) => setWords(event.target.value)}
        />
        {list.isPending && <Loading />}
        {list.isError && <Problem error={list.error} />}
        {list.isSuccess &&
          (projects.length > 0 ? (
            <ProjectTable projects={projects} label={t("library.title")} />
          ) : asked ? (
            <p role="status">{t("library.not_found")}</p>
          ) : (
            <p>
              {t("library.none")} <Link href="/">{t("library.none_action")}</Link>
            </p>
          ))}
        {list.hasNextPage && <Button {...more}>{t("action.more")}</Button>}
      </div>
    </div>
  );
}

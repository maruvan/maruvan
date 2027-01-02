import { useState } from "react";
import type { PagePictures } from "../api/schema.ts";
import { useText } from "../i18n.ts";
import { Field } from "./filter.tsx";

/** What a page looked like in two captures (FR-DIFF-05). Both pictures are in one box that
 * scrolls, so the same place of the page stays side by side. */
export function Screenshots({
  pages,
  before,
  after,
}: {
  pages: PagePictures[];
  /** When the two captures were made. */
  before: string | null;
  after: string | null;
}) {
  const { t } = useText();
  // the first one that looks different is what somebody came for
  const [place, setPlace] = useState(() =>
    Math.max(
      pages.findIndex((one) => !one.same),
      0,
    ),
  );
  const page = pages[place];
  if (!page) return null;
  const nameOf = (one: PagePictures) => one.title ?? one.url ?? "";
  const groups = [false, true].map((same) => ({
    same,
    pages: pages.flatMap((one, n) => (one.same === same ? [{ n, name: nameOf(one) }] : [])),
  }));
  return (
    <section className="screenshots" aria-label={t("screenshots.title")}>
      <h2>{t("screenshots.title")}</h2>
      {pages.length > 1 ? (
        <Field label={t("screenshots.page")} className="inline">
          {(id) => (
            <select
              id={id}
              value={place}
              onChange={(event) => setPlace(Number(event.target.value))}
            >
              {groups.map(
                (group) =>
                  group.pages.length > 0 && (
                    <optgroup
                      key={String(group.same)}
                      label={t(group.same ? "screenshots.same_group" : "screenshots.other_group")}
                    >
                      {group.pages.map((one) => (
                        <option key={one.n} value={one.n}>
                          {one.name}
                        </option>
                      ))}
                    </optgroup>
                  ),
              )}
            </select>
          )}
        </Field>
      ) : (
        <p className="wrap">{nameOf(page)}</p>
      )}
      {page.same && <p className="note">{t("screenshots.same")}</p>}
      {/* biome-ignore lint/a11y/noNoninteractiveTabindex: a box that scrolls needs the keyboard */}
      <section key={place} className="pair" aria-label={nameOf(page)} tabIndex={0}>
        <Side name={t("changes.before")} day={before} picture={page.before} page={nameOf(page)} />
        <Side name={t("changes.after")} day={after} picture={page.after} page={nameOf(page)} />
      </section>
    </section>
  );
}

function Side({
  name,
  day,
  picture,
  page,
}: {
  name: string;
  day: string | null;
  picture: PagePictures["before"];
  page: string;
}) {
  const { t } = useText();
  const [broken, setBroken] = useState(false);
  const title = day ? `${name}, ${day}` : name;
  return (
    <figure>
      <figcaption>{title}</figcaption>
      {picture && !broken ? (
        <>
          <a href={picture.file_url} target="_blank" rel="noopener">
            <img
              src={picture.file_url}
              alt={`${title}: ${page}`}
              width={picture.width}
              height={picture.height}
              onError={() => setBroken(true)}
            />
          </a>
          {!picture.whole && <p className="muted">{t("screenshots.cut")}</p>}
        </>
      ) : (
        <p className="muted">{t(broken ? "files.no_preview" : "screenshots.none")}</p>
      )}
    </figure>
  );
}

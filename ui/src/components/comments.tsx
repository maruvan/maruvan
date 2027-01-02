import { useInfiniteQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import type { Comment, Comments as Page } from "../api/schema.ts";
import { useText } from "../i18n.ts";
import { cameBy, Link } from "../router.tsx";
import { Badge, Button, Loading, Problem } from "./basic.tsx";
import { type ItemLink, SavedDocument } from "./document.tsx";
import { Versions } from "./versions.tsx";

const PAGE = 50;
/** Deeper answers stand where these do. */
export const DEEPEST = 6;

interface Around {
  /** The address of a comment. */
  hrefOf: (item: string) => string;
  link: ItemLink;
}

/** The comments on something, each after the one that it answers (FR-VIEW-41, FR-VIEW-50). */
export function Comments({
  id,
  load,
  at,
  ...around
}: {
  /** Names the list for the cache. */
  id: readonly unknown[];
  load: (offset: number, limit: number) => Promise<Page>;
  /** The place of the one that the page was opened for. */
  at: number | null;
} & Around) {
  const { t, number } = useText();
  const list = useInfiniteQuery({
    queryKey: [...id, at],
    queryFn: ({ pageParam }) => load(pageParam, PAGE),
    initialPageParam: Math.floor((at ?? 0) / PAGE) * PAGE,
    getNextPageParam: (last) => (last.offset + PAGE < last.total ? last.offset + PAGE : undefined),
    getPreviousPageParam: (first) => (first.offset > 0 ? first.offset - PAGE : undefined),
  });
  const pages = list.data?.pages ?? [];
  const total = pages[0]?.total ?? 0;
  const before = pages[0]?.offset ?? 0;
  const after = total - before - pages.reduce((sum, page) => sum + page.comments.length, 0);
  const more = (words: string, go: () => unknown) => (
    <Button aria-busy={list.isFetching} onClick={() => list.isFetching || void go()}>
      {words}
    </Button>
  );
  return (
    <section aria-label={t("feed.comments")} className="comments">
      <h3>
        {t("feed.comments")} <span className="muted">{total > 0 && number(total)}</span>
      </h3>
      {list.isPending && <Loading />}
      {list.isError && <Problem error={list.error} />}
      {before > 0 && more(t("posts.earlier", { count: before }), list.fetchPreviousPage)}
      <ol>
        {pages.flatMap((page) =>
          page.comments.map((one, place) => (
            <OneComment
              key={one.id}
              comment={one}
              target={page.offset + place === at}
              {...around}
            />
          )),
        )}
      </ol>
      {after > 0 && more(t("posts.more", { count: after }), list.fetchNextPage)}
    </section>
  );
}

function OneComment({
  comment,
  target,
  hrefOf,
  link,
}: { comment: Comment; target: boolean } & Around) {
  const { t, date, compact } = useText();
  const element = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (target && cameBy() !== "history") element.current?.focus();
  }, [target]);
  return (
    <li
      ref={element}
      tabIndex={-1}
      className={target ? "comment target" : "comment"}
      data-depth={Math.min(comment.depth, DEEPEST)}
    >
      <p className="about muted">
        <strong>{comment.author ?? t("posts.nameless")}</strong>
        {comment.by_owner && <Badge kind="active">{t("videos.by_owner")}</Badge>}
        {comment.pinned && <Badge kind="">{t("feed.pinned")}</Badge>}
        <Link href={hrefOf(comment.id)}>
          {comment.created_at ? (
            <time dateTime={comment.created_at}>{date(comment.created_at)}</time>
          ) : (
            t("feed.no_date")
          )}
        </Link>
        {comment.depth > 0 && (
          <span>{t("posts.answers", { name: comment.answers ?? t("posts.nameless") })}</span>
        )}
        {comment.likes !== null && comment.likes > 0 && (
          <span>{t("videos.likes", { count: comment.likes, shown: compact(comment.likes) })}</span>
        )}
      </p>
      {comment.away && <p className="note">{t("posts.away", { capture: comment.away })}</p>}
      <SavedDocument nodes={comment.nodes} link={link} />
      <Versions objects={comment.objects} />
    </li>
  );
}

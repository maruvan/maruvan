import { type QueryKey, useInfiniteQuery } from "@tanstack/react-query";
import {
  type ComponentProps,
  memo,
  type ReactNode,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useText } from "../i18n.ts";
import { Button, Loading, Problem } from "./basic.tsx";

/** Rows of a long list from the place `offset` on. */
export interface Rows<T> {
  total: number;
  offset: number;
  rows: T[];
}

/** What a row has to put on its element, so that the list finds it again. */
export interface RowProps {
  "data-row": string;
  "data-index": number;
  "aria-posinset": number;
  "aria-setsize": number;
}

/** Pages on the screen at the same time. */
const KEPT = 6;
/** How much there should be above and below what is seen, in heights of the list. */
const AHEAD = 1.5;

let openings = 0;
const asIs = (rows: ReactNode[]): ReactNode => rows;

/**
 * A list of any length that opens at any place (FR-VIEW-21, ADR-0041). Only a few pages of it
 * are on the screen; as the user scrolls, one is added at one end and one goes at the other.
 *
 * What is added or goes above must not move what the user reads: the list remembers the first
 * row that is seen and where it is, and puts it back there after every change. The browser
 * could do it too, but not every browser does (`overflow-anchor`).
 */
export function Stream<T>({
  id,
  load,
  size,
  start,
  target,
  row,
  rowKey,
  page = asIs,
  bar,
  empty,
  ...box
}: {
  /** Names the list for the cache. Give another list, or another place, another `key` too. */
  id: QueryKey;
  load: (offset: number, limit: number) => Promise<Rows<T>>;
  size: number;
  start: number;
  /** The row to open at, by its key or its place; without it, the list opens at its beginning. */
  target: string | number | null;
  row: (one: T, props: RowProps, index: number) => ReactNode;
  rowKey: (one: T) => string;
  page?: (rows: ReactNode[]) => ReactNode;
  /** What stands above the list, with the row the user sees first and its place. */
  bar?: (first: T | undefined, index: number, total: number) => ReactNode;
  empty: ReactNode;
} & Omit<ComponentProps<"div">, "id" | "ref" | "onScroll">) {
  const { t } = useText();
  // the pages of a list that was open before are where the user left it, not at `start`
  const [opening] = useState(() => {
    openings += 1;
    return openings;
  });
  const element = useRef<HTMLDivElement>(null);
  const seen = useRef<{ key: string; top: number } | null>(null);
  const [first, setFirst] = useState(start);
  const list = useInfiniteQuery({
    queryKey: [...id, opening],
    queryFn: ({ pageParam }) => load(pageParam, size),
    initialPageParam: Math.floor(start / size) * size,
    getNextPageParam: (last) => (last.offset + size < last.total ? last.offset + size : undefined),
    getPreviousPageParam: (before) =>
      before.offset > 0 ? Math.max(0, before.offset - size) : undefined,
    maxPages: KEPT,
    gcTime: 0,
  });
  const { data, hasNextPage, hasPreviousPage, isFetching, fetchNextPage, fetchPreviousPage } = list;
  const pages = data?.pages;

  const look = useCallback(() => {
    const view = element.current;
    if (!view) return;
    const top = view.getBoundingClientRect().top;
    for (const one of view.querySelectorAll<HTMLElement>("[data-row]")) {
      const place = one.getBoundingClientRect();
      if (place.bottom > top + 1) {
        seen.current = { key: one.dataset.row as string, top: place.top - top };
        setFirst(Number(one.dataset.index));
        break;
      }
    }
  }, []);

  const fill = useCallback(() => {
    const view = element.current;
    if (!view || isFetching) return;
    const margin = AHEAD * view.clientHeight;
    if (hasNextPage && view.scrollHeight - view.scrollTop - view.clientHeight < margin) {
      void fetchNextPage();
    } else if (hasPreviousPage && view.scrollTop < margin) {
      void fetchPreviousPage();
    }
  }, [isFetching, hasNextPage, hasPreviousPage, fetchNextPage, fetchPreviousPage]);

  // before the browser paints: the row the user looks at stays where it was
  const opened = useRef(false);
  useLayoutEffect(() => {
    const view = element.current;
    if (!view || !pages) return;
    const find = (key: string) =>
      view.querySelector<HTMLElement>(`[data-row="${CSS.escape(key)}"]`) ?? null;
    if (!opened.current) {
      opened.current = true;
      const wanted =
        typeof target === "number"
          ? view.querySelector<HTMLElement>(`[data-index="${target}"]`)
          : target && find(target);
      if (wanted) {
        view.scrollTop += wanted.getBoundingClientRect().top - view.getBoundingClientRect().top;
        wanted.focus({ preventScroll: true });
        view.scrollIntoView({ block: "nearest" });
      }
    } else if (seen.current) {
      const known = find(seen.current.key);
      const top = view.getBoundingClientRect().top;
      if (known) view.scrollTop += known.getBoundingClientRect().top - top - seen.current.top;
    }
    look();
  }, [pages, target, look]);

  // a page can be shorter than the screen, so look again after each one; after an error, only
  // when the user asks
  const failed = list.isFetchNextPageError || list.isFetchPreviousPageError;
  useEffect(() => {
    if (pages && !failed) fill();
  }, [pages, failed, fill]);

  const total = pages?.[0]?.total ?? 0;
  const shown = pages?.find((one) => first >= one.offset && first < one.offset + one.rows.length);
  if (list.isPending) return <Loading />;
  if (list.isError && !pages) return <Problem error={list.error} />;
  return (
    <>
      {bar?.(shown?.rows[first - shown.offset], first, total)}
      {total === 0 ? (
        empty
      ) : (
        <div
          {...box}
          ref={element}
          // biome-ignore lint/a11y/noNoninteractiveTabindex: a box that scrolls needs the keyboard
          tabIndex={0}
          aria-busy={isFetching}
          onScroll={() => {
            look();
            fill();
          }}
        >
          {pages?.map((one) => (
            <Page key={one.offset} rows={one} row={row} rowKey={rowKey} page={page} />
          ))}
        </div>
      )}
      {failed && (
        <Problem error={list.error}>
          <Button
            onClick={() => void (list.isFetchNextPageError ? fetchNextPage() : fetchPreviousPage())}
          >
            {t("action.more")}
          </Button>
        </Problem>
      )}
    </>
  );
}

const Page = memo(function Page<T>({
  rows,
  row,
  rowKey,
  page,
}: {
  rows: Rows<T>;
  row: (one: T, props: RowProps, index: number) => ReactNode;
  rowKey: (one: T) => string;
  page: (rows: ReactNode[]) => ReactNode;
}) {
  const shown = useMemo(
    () =>
      rows.rows.map((one, n) => {
        const index = rows.offset + n;
        const props = {
          "data-row": rowKey(one),
          "data-index": index,
          "aria-posinset": index + 1,
          "aria-setsize": rows.total,
        };
        return row(one, props, index);
      }),
    [rows, row, rowKey],
  );
  return page(shown);
}) as <T>(props: {
  rows: Rows<T>;
  row: (one: T, props: RowProps, index: number) => ReactNode;
  rowKey: (one: T) => string;
  page: (rows: ReactNode[]) => ReactNode;
}) => ReactNode;

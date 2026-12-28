import type { Query, QueryClient, QueryKey } from "@tanstack/react-query";

type FetchMeta = NonNullable<Query["state"]["fetchMeta"]>;
const NEXT: FetchMeta = { fetchMore: { direction: "forward" } };

/** Ask for the next page of a list. While the list is read again, the page comes after that: the
 * `fetchNextPage` of TanStack Query would stop the reading, and the pages that are there would stay
 * as they were. A page that is on its way already is not asked for twice, and none is asked for
 * when nobody looks at the list any more. */
export function askForMore(query: Query, meta: FetchMeta = NEXT): Promise<unknown> {
  const { fetchStatus, fetchMeta } = query.state;
  if (fetchStatus === "idle") return query.fetch(undefined, { meta });
  if (fetchMeta?.fetchMore) return query.fetch(); // gives the request that is on its way
  const next = () => (query.isActive() ? askForMore(query, meta) : undefined);
  return query.fetch().then(next, next);
}

/** Whether the next page of a list was asked for and is not there: it is on its way, or it was
 * refused and nobody has seen that yet. */
const wantsMore = ({ state }: Query) =>
  state.fetchMeta?.fetchMore !== undefined &&
  (state.fetchStatus === "fetching" || state.status === "error");

/** Ask again for what the server says has changed; every query without a key. The promise is for
 * what was asked first.
 *
 * `invalidateQueries` does not repeat the first request of a query while it is on its way, it only
 * waits for it. That answer may be older than the change, and nothing would ask again after it.
 *
 * It also takes the place of the request for the next page of a list, and reads only the pages
 * that are there already: "Show more" would do nothing. So the next page is asked for after them. */
export function askAgain(client: QueryClient, queryKey: QueryKey = []): Promise<void> {
  const cache = client.getQueryCache();
  const first = cache
    .findAll({ queryKey })
    .filter(({ state }) => state.data === undefined && state.fetchStatus === "fetching");
  const more = cache
    .findAll({ queryKey, type: "active" })
    .filter(wantsMore)
    .map((query) => ({ query, meta: query.state.fetchMeta }));
  const asked = client.invalidateQueries({ queryKey });
  for (const query of first) {
    const ask = () => client.invalidateQueries({ queryKey: query.queryKey, exact: true });
    void ask().then(ask);
  }
  for (const { query, meta } of more) {
    askForMore(query, meta ?? NEXT).catch(() => {}); // the list has the error
  }
  return asked;
}

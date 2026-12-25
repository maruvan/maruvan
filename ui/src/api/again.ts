import type { QueryClient } from "@tanstack/react-query";

/** Ask again for what the server says has changed; every query without a key.
 *
 * `invalidateQueries` does not repeat the first request of a query while it is on its way, it only
 * waits for it. That answer may be older than the change, and nothing would ask again after it. */
export function askAgain(client: QueryClient, queryKey: readonly string[] = []): void {
  const first = client
    .getQueryCache()
    .findAll({ queryKey })
    .filter(({ state }) => state.data === undefined && state.fetchStatus === "fetching");
  void client.invalidateQueries({ queryKey });
  for (const query of first) {
    const ask = () => client.invalidateQueries({ queryKey: query.queryKey, exact: true });
    void ask().then(ask);
  }
}

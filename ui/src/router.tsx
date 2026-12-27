import { type AnchorHTMLAttributes, type MouseEvent, useSyncExternalStore } from "react";

// Five screens need no library: the path names the screen, the query what is open on it.
const CHANGED = "maruvan:address";

function watch(tell: () => void): () => void {
  addEventListener("popstate", tell);
  addEventListener(CHANGED, tell);
  return () => {
    removeEventListener("popstate", tell);
    removeEventListener(CHANGED, tell);
  };
}

/** How the page came to its address: a link, or "back" and the like, where the browser finds
 * the place on the page itself. */
let arrival: "start" | "link" | "history" = "start";
addEventListener("popstate", () => {
  arrival = "history";
});

export const cameBy = () => arrival;

export function useAddress(): { path: string; query: URLSearchParams } {
  const address = useSyncExternalStore(watch, () => location.pathname + location.search);
  const [path = "/", query] = address.split("?");
  return { path, query: new URLSearchParams(query) };
}

export function navigate(to: string, { replace = false } = {}): void {
  if (to === location.pathname + location.search) return;
  if (replace) history.replaceState(null, "", to);
  else history.pushState(null, "", to);
  arrival = "link";
  dispatchEvent(new Event(CHANGED));
}

/** Change the address of the page the user is about to leave, so that "back" returns to the
 * place where they were. The page itself does not hear of it. */
export function remember(here: string): void {
  history.replaceState(null, "", here);
}

/** The address with some parameters changed; null takes one out. */
export function withQuery(changes: Record<string, string | null>): string {
  const query = new URLSearchParams(location.search);
  for (const [key, value] of Object.entries(changes)) {
    if (value) query.set(key, value);
    else query.delete(key);
  }
  return location.pathname + (query.size ? `?${query}` : "");
}

/** The address of this page with these parameters and no others. */
export function onlyQuery(query: Record<string, string | null>): string {
  const given = Object.entries(query).flatMap(([key, value]) => (value ? [[key, value]] : []));
  return `${location.pathname}?${new URLSearchParams(given)}`;
}

/** Open a row of a long list, so that "back" returns to its place in the list. A click for a new
 * tab is left to the browser. */
export function openRow(event: MouseEvent, index: number, href: string): void {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
    return;
  }
  event.preventDefault();
  remember(withQuery({ at: String(index) }));
  navigate(href);
}

export function Link({
  href,
  onOpen,
  ...more
}: AnchorHTMLAttributes<HTMLAnchorElement> & { href: string; onOpen?: () => void }) {
  const follow = (event: MouseEvent) => {
    if (event.defaultPrevented || event.button !== 0) return;
    onOpen?.();
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(href);
  };
  return <a href={href} onClick={follow} {...more} />;
}

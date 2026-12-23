import { useSyncExternalStore } from "react";
import { call } from "./api/client.ts";

// The token of this run of maruvan serve (ADR-0039). It comes with the address, after "#",
// or for the one-time code there. It is kept for this origin only: the saved pages have
// another one. The next run has another token, so an old one opens nothing.
const KEY = "maruvan.token";
const listeners = new Set<() => void>();
let current: string | null = localStorage.getItem(KEY);

export function token(): string | null {
  return current;
}

function keep(value: string | null): void {
  current = value;
  if (value === null) localStorage.removeItem(KEY);
  else localStorage.setItem(KEY, value);
  for (const tell of listeners) tell();
}

/** The server does not know our token: it was started again, or the address was not complete. */
export function dropSession(): void {
  keep(null);
}

/** Take the token out of the address, so that it is not in the history or on the screen. */
export async function openSession(): Promise<void> {
  const given = new URLSearchParams(location.hash.slice(1));
  const [value, code] = [given.get("token"), given.get("code")];
  if (value === null && code === null) return;
  history.replaceState(null, "", location.pathname + location.search);
  if (value !== null) keep(value);
  else if (code !== null) keep((await call("session", { body: { code } })).token);
}

export function useSignedIn(): boolean {
  return useSyncExternalStore(
    (tell) => {
      listeners.add(tell);
      return () => listeners.delete(tell);
    },
    () => current !== null,
  );
}

import { dropSession } from "../session.ts";
import { authorization, PREFIX } from "./client.ts";
import { EventParser, type ServerEvent } from "./sse.ts";

const LONGEST_WAIT = 10_000;

/** Follow what happens in the storage (FR-UI-05). A hidden tab closes its stream: a browser
 * opens only six connections to one server (ADR-0039). Every new stream starts with the event
 * "ready", after which the current state is asked again. Returns a function that ends it. */
export function follow(
  onEvent: (event: ServerEvent) => void,
  onConnection: (connected: boolean) => void,
): () => void {
  let ended = false;
  let stream = new AbortController();
  let wake: () => void = () => {};

  const look = () => {
    if (document.hidden) stream.abort();
    else wake();
  };
  document.addEventListener("visibilitychange", look);

  const wait = (time: number | null) =>
    new Promise<void>((resolve) => {
      const timer = time === null ? undefined : setTimeout(resolve, time);
      wake = () => {
        clearTimeout(timer);
        resolve();
      };
    });

  const read = async () => {
    const answer = await fetch(`${PREFIX}/events`, {
      headers: authorization(),
      signal: stream.signal,
    });
    if (answer.status === 401) {
      dropSession();
      ended = true;
      return;
    }
    if (!answer.ok || answer.body === null) throw new Error(`HTTP ${answer.status}`);
    onConnection(true);
    const reader = answer.body.pipeThrough(new TextDecoderStream()).getReader();
    const parser = new EventParser();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) return;
      for (const event of parser.push(value)) onEvent(event);
    }
  };

  const run = async () => {
    let failed = 0;
    while (!ended) {
      if (document.hidden) {
        await wait(null);
        continue;
      }
      stream = new AbortController();
      const started = Date.now();
      try {
        await read();
      } catch {
        // the server went away, or this tab was hidden
      }
      if (ended || document.hidden) continue;
      onConnection(false);
      failed = Date.now() - started > LONGEST_WAIT ? 0 : failed + 1;
      await wait(Math.min(500 * 2 ** failed, LONGEST_WAIT));
    }
  };
  void run();

  return () => {
    ended = true;
    document.removeEventListener("visibilitychange", look);
    stream.abort();
    wake();
  };
}

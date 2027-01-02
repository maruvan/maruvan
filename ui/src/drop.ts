import type { QueryClient } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { call, failureOf } from "./api/client.ts";
import type { Failure, Import, Upload, Uploads } from "./api/schema.ts";
import { sendFile } from "./api/upload.ts";

// Files that the user dropped or chose (FR-UI-14, ADR-0073), apart from a screen: a file may be
// dropped on any of them, and it is copied while another one is open.

export interface Chosen {
  key: number;
  file: File;
  upload: Upload;
  failure: Failure | null;
}

interface Run {
  /** Bytes that are copied, of all files together. */
  sent: number;
  total: number;
  /** Once the files are copied. */
  importId: string | null;
}

interface Work {
  chosen: Chosen[];
  space: Pick<Uploads, "needed" | "free" | "fits"> | null;
  /** All web archives as one project. */
  together: boolean;
  folders: boolean;
  /** Why the server did not look at the files, or did not import them. */
  problem: Failure | null;
  run: Run | null;
  /** The lists whose links went into the field. */
  lists: { names: string[]; count: number } | null;
}

const NEW: Work = {
  chosen: [],
  space: null,
  together: false,
  folders: false,
  problem: null,
  run: null,
  lists: null,
};
let work = NEW;
let links: string[] = [];
let stop = new AbortController();
let last = 0;
let turn = Promise.resolve();
const listeners = new Set<() => void>();

export function changeDropped(change: Partial<Work>): void {
  work = { ...work, ...change };
  for (const tell of listeners) tell();
}

export const useDropped = (): Work =>
  useSyncExternalStore(
    (tell) => {
      listeners.add(tell);
      return () => listeners.delete(tell);
    },
    () => work,
  );

/** The links of the lists, once: the field has them then. */
export function takeLinks(): string[] {
  const taken = links;
  links = [];
  return taken;
}

const isGood = (one: Chosen) => one.failure === null;
export const archivesOf = (chosen: Chosen[]): Chosen[] =>
  chosen.filter((one) => isGood(one) && one.upload.kind === "archive");

/** Add files to those that wait. One after another: two drops may come in a second. */
export function take(files: File[], folders = false): void {
  turn = turn.then(async () => {
    changeDropped({ folders, problem: null });
    if (files.length === 0) return;
    await look([...work.chosen.filter(isGood).map((one) => one.file), ...files]);
  });
}

export function leaveOut(key: number): void {
  turn = turn.then(async () => {
    const rest = work.chosen.filter((one) => one.key !== key);
    changeDropped({ chosen: rest, problem: null });
    const good = rest.filter(isGood).map((one) => one.file);
    await look(
      good,
      rest.filter((one) => !isGood(one)),
    );
  });
}

const announce = (files: File[]) =>
  call("announce_files", {
    body: { files: files.map(({ name, size }) => ({ name, bytes: size })) },
  });

/** Ask the server what the files are for. A list gives its links at once. */
async function look(files: File[], failed: Chosen[] = []): Promise<void> {
  if (files.length === 0) {
    changeDropped({ chosen: failed, space: null });
    return;
  }
  try {
    const { files: uploads, needed, free, fits } = await announce(files);
    const chosen: Chosen[] = [];
    const names: string[] = [];
    const found = new Set<string>();
    for (const [index, upload] of uploads.entries()) {
      const file = files[index] as File;
      const read = upload.kind === "links" && !upload.error ? await readList(upload, file) : null;
      if (read?.links) {
        names.push(file.name);
        for (const link of read.links) found.add(link);
      } else {
        last += 1;
        chosen.push({ key: last, file, upload, failure: read ? read.failure : upload.error });
      }
    }
    if (names.length > 0) {
      links = [...found];
      changeDropped({ lists: { names, count: found.size } });
    }
    changeDropped({ chosen: [...chosen, ...failed], space: { needed, free, fits } });
  } catch (error) {
    changeDropped({ problem: failureOf(error) });
  }
}

async function readList(
  { upload_id }: Upload,
  file: File,
): Promise<{ links: string[] | null; failure: Failure | null }> {
  try {
    const { links, error } = await sendFile(
      upload_id,
      file,
      () => {},
      new AbortController().signal,
    );
    return { links: error ? null : links, failure: error };
  } catch (error) {
    return { links: null, failure: failureOf(error) };
  }
}

const stay = (event: BeforeUnloadEvent) => event.preventDefault();
const forget = (upload_id: string) =>
  void call("remove_file", { path: { upload_id } }).catch(() => {}); // it goes by itself later

/** Copy the files to the storage and import them. What cannot be copied stays in the list. */
export async function bring(client: QueryClient): Promise<void> {
  const files = work.chosen.filter(isGood);
  if (files.length === 0 || (work.run && work.run.importId === null)) return;
  const together = work.together && archivesOf(files).length > 1;
  const total = files.reduce((sum, one) => sum + one.file.size, 0);
  const run = (sent: number, importId: string | null = null) => ({ sent, total, importId });
  stop = new AbortController();
  const { signal } = stop;
  const back = (...chosen: Chosen[]) => [...chosen, ...work.chosen]; // more may be dropped meanwhile
  changeDropped({ chosen: [], folders: false, problem: null, run: run(0) });
  addEventListener("beforeunload", stay); // the files come from this page
  const failures = new Map<number, Failure>();
  const sent: string[] = [];
  try {
    const { files: uploads } = await announce(files.map((one) => one.file));
    let before = 0;
    for (const [index, one] of files.entries()) {
      const { upload_id } = uploads[index] as Upload;
      const tell = (bytes: number) => changeDropped({ run: run(Math.min(before + bytes, total)) });
      try {
        await sendFile(upload_id, one.file, tell, signal);
        sent.push(upload_id);
      } catch (error) {
        if (signal.aborted) break;
        const failure = failureOf(error);
        failures.set(one.key, failure);
        // a project from a part of the files would look whole
        if (together || ["offline", "storage", "unauthorized"].includes(failure.code)) break;
      }
      before += one.file.size;
      tell(0);
    }
    const left = files.flatMap((one) => {
      const failure = failures.get(one.key);
      return failure ? [{ ...one, failure }] : [];
    });
    if (signal.aborted || sent.length === 0 || (together && left.length > 0)) {
      sent.forEach(forget);
      const again = files.filter((one) => !failures.has(one.key));
      changeDropped({ run: null, chosen: back(...again, ...left) });
      return;
    }
    const started = await call("import_files", { body: { upload_ids: sent, together } });
    client.setQueryData<Import>(["import", started.import_id], started);
    changeDropped({ run: run(total, started.import_id), chosen: back(...left), space: null });
  } catch (error) {
    sent.forEach(forget);
    changeDropped({ run: null, chosen: back(...files), problem: failureOf(error) });
  } finally {
    removeEventListener("beforeunload", stay);
  }
}

/** Stop while the files are copied: they stay in the list. */
export const stopCopying = (): void => stop.abort();

import type { QueryClient } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { call, failureOf } from "./api/client.ts";
import type { Batch, BatchLink, Failure } from "./api/schema.ts";
import type { Language } from "./format.ts";
import { isWanted, NEW_PLAN, type Plan, wayOf } from "./links.ts";

// What the user chose for a list of links, apart from its screen: the card of one link takes the
// place of the table, and the list is saved while another screen is open.

interface Work extends Plan {
  saving: { done: number; total: number } | null;
  /** Why a link was not saved, by detection. */
  failures: Record<string, Failure>;
}

const NEW: Work = { ...NEW_PLAN, saving: null, failures: {} };
const known = new Map<string, Work>();
const stopped = new Set<string>();
const listeners = new Set<() => void>();

const workOf = (batchId: string): Work => known.get(batchId) ?? NEW;

export function changeWork(batchId: string, change: (work: Work) => Partial<Work>): void {
  const work = workOf(batchId);
  known.set(batchId, { ...work, ...change(work) });
  for (const tell of listeners) tell();
}

export const useWork = (batchId: string): Work =>
  useSyncExternalStore(
    (tell) => {
      listeners.add(tell);
      return () => listeners.delete(tell);
    },
    () => workOf(batchId),
  );

/** Stop after the project that is being made. Those that were made stay. */
export const stopSaving = (batchId: string): void => void stopped.add(batchId);

const stay = (event: BeforeUnloadEvent) => event.preventDefault();

/** Make a project for every link that is wanted, one after another, and start to save it. */
export async function saveLinks(
  client: QueryClient,
  { batch_id, links }: Batch,
  language: Language,
): Promise<void> {
  const work = workOf(batch_id);
  const wanted = links.filter((link) => isWanted(link, work));
  const total = wanted.length;
  if (work.saving !== null || total === 0) return;
  stopped.delete(batch_id);
  changeWork(batch_id, () => ({ saving: { done: 0, total }, failures: {} }));
  addEventListener("beforeunload", stay); // a closed page would leave the rest of the list
  for (const [index, link] of wanted.entries()) {
    if (stopped.has(batch_id)) break;
    const failure = await saveLink(client, batch_id, link, work, language);
    changeWork(batch_id, ({ failures }) => ({
      saving: { done: index + 1, total },
      failures: failure ? { ...failures, [link.detection_id]: failure } : failures,
    }));
    if (failure?.code === "offline" || failure?.code === "storage") break;
  }
  removeEventListener("beforeunload", stay);
  changeWork(batch_id, () => ({ saving: null }));
  for (const key of ["projects", "collections"]) {
    void client.invalidateQueries({ queryKey: [key] });
  }
}

async function saveLink(
  client: QueryClient,
  batchId: string,
  link: BatchLink,
  plan: Plan,
  language: Language,
): Promise<Failure | null> {
  const { detection_id } = link;
  const way = wayOf(link, plan);
  if (way === null) return null;
  try {
    const { project, run_error } = await call("create_project", {
      body: {
        detection_id,
        ...way,
        collection: plan.collection.trim() || null,
        language,
        run: true,
        free_name: true,
      },
    });
    const { project_id, title } = project;
    client.setQueriesData<Batch>({ queryKey: ["batch", batchId] }, (batch) => {
      const links = batch?.links.map((one) =>
        one.detection_id === detection_id ? { ...one, project: { project_id, title } } : one,
      );
      return batch && links && { ...batch, links };
    });
    return run_error;
  } catch (error) {
    return failureOf(error);
  }
}

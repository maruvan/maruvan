import {
  hashKey,
  type InfiniteData,
  keepPreviousData,
  QueryClient,
  type QueryKey,
  type UseInfiniteQueryOptions,
  type UseInfiniteQueryResult,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useCallback, useEffect, useState } from "react";
import type { Language } from "../format.ts";
import { ended, progressed } from "../live.ts";
import { askAgain, askForMore } from "./again.ts";
import { ApiError, call, failureOf } from "./client.ts";
import { follow } from "./events.ts";
import type {
  Capture,
  DiffItem,
  Job,
  JobDetail,
  JobEvent,
  JobProgress,
  Keep,
  Mark,
  NotifyRules,
  ObjectName,
  Operations,
  ProjectChange,
  ProjectRequest,
  ProjectTextRequest,
  Schedule,
  StateItem,
  View,
} from "./schema.ts";
import type { ServerEvent } from "./sse.ts";

export type Group = "open" | "attention" | "finished";
const JOURNAL = 500;
const PENDING = ["search_pending"];

/** The server says what changed, so nothing gets old by itself and nothing is asked twice. */
export function newClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: Number.POSITIVE_INFINITY,
        refetchOnWindowFocus: false,
        refetchOnReconnect: false,
        networkMode: "always", // this computer answers without a network too
        retry: (failed, error) =>
          failed < 2 && error instanceof ApiError && error.failure.code === "offline",
      },
      mutations: { networkMode: "always" },
    },
  });
}

/** Keep the data as the server has it (FR-UI-05). Gives whether Maruvan answers. */
export function useEvents(): boolean {
  const client = useQueryClient();
  const [connected, setConnected] = useState(true);
  useEffect(() => follow((event) => take(client, event), setConnected), [client]);
  return connected;
}

function take(client: QueryClient, { name, data }: ServerEvent): void {
  const again = (...key: string[]) => void askAgain(client, key);
  const jobId = String(data.job_id ?? "");
  switch (name) {
    case "ready":
      again();
      break;
    case "job.progress":
      progressed(jobId, data.progress as JobProgress);
      break;
    case "job.state": {
      const job = data as unknown as Job;
      if (job.state !== "running") ended(jobId);
      again("jobs");
      again("job", jobId);
      again("projects");
      if (job.project_id) again("project", job.project_id);
      again("schedules"); // a run by a schedule was queued
      break;
    }
    case "job.log": {
      const line = data as unknown as JobEvent;
      client.setQueryData<JobDetail>(["job", jobId], (known) => {
        if (!known || (known.events.at(-1)?.seq ?? 0) >= line.seq) return known;
        return { ...known, events: [...known.events, line].slice(-JOURNAL) };
      });
      break;
    }
    case "capture.finished":
    case "project.updated":
      again("projects");
      again("collections");
      again("project", ...(data.project_id ? [String(data.project_id)] : []));
      for (const told of ["diff", "marks", "history", "state", "timeline", "notices"]) again(told);
      break;
    case "schedule.updated":
      again("schedules");
      break;
    case "notifications.updated":
      again("notices");
      break;
    case "capture.compared":
      again("project", String(data.project_id));
      again("notices");
      break;
    case "detect.finished":
      again("detection", String(data.detection_id));
      break;
    case "detect.batch":
      again("batch", String(data.batch_id));
      if (data.state === "done") again("detection"); // the card of one of its links
      break;
    case "import.updated":
      again("import", String(data.import_id));
      break;
    case "search.updated":
      client.setQueryData<Pending>(PENDING, {
        captures: Number(data.pending),
        documents: Number(data.unread_documents),
      });
      if (data.ready) again("search");
      break;
    case "usage.updated":
      again("usage");
      break;
    case "storage.warning":
      again("status");
      if (data.kind === "damaged") again("project");
      break;
  }
}

export const useStatus = () =>
  useQuery({ queryKey: ["status"], queryFn: () => call("status"), refetchInterval: 60_000 });

export const useStrategies = () =>
  useQuery({ queryKey: ["strategies"], queryFn: () => call("strategies") });

export const useTemplates = () =>
  useQuery({ queryKey: ["templates"], queryFn: () => call("templates") });

export const useCollections = () =>
  useQuery({ queryKey: ["collections"], queryFn: () => call("collections") });

/** What the storage takes on the disk, as it was counted last (FR-STO-10). */
export const useUsage = () => useQuery({ queryKey: ["usage"], queryFn: () => call("usage") });

/** Count it, unless the last count still holds; `again` counts anyway. */
export function useCountUsage() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (again: boolean) => call("count_usage", { body: { again } }),
    onSuccess: () => askAgain(client, ["usage"]),
  });
}

export const useDetection = (id: string | null, language: Language) =>
  useQuery({
    queryKey: ["detection", id, language],
    queryFn: () =>
      call("get_detection", { path: { detection_id: id as string }, query: { language } }),
    enabled: id !== null,
    placeholderData: keepPreviousData, // while the texts come in another language
    refetchInterval: ({ state }) => (state.data?.state === "running" ? 2000 : false),
  });

type PagesOptions<Page> = UseInfiniteQueryOptions<
  Page,
  Error,
  InfiniteData<Page, string | null>,
  QueryKey,
  string | null
>;

/** A list that comes in pages, and `more`, what its button for the next page needs. The button works
 * while an event has the list read again: the page comes after that (`askForMore`). */
function usePages<Page extends { next_cursor: string | null }>(
  options: Pick<PagesOptions<Page>, "queryKey" | "queryFn" | "placeholderData" | "retry">,
) {
  const client = useQueryClient();
  const list = useInfiniteQuery({
    ...options,
    initialPageParam: null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const hash = hashKey(options.queryKey);
  const [asked, setAsked] = useState<string | null>(null); // the list whose page is waited for
  const onClick = useCallback(() => {
    const query = client.getQueryCache().get(hash);
    if (!query) return;
    const done = () => setAsked((now) => (now === hash ? null : now));
    setAsked(hash);
    askForMore(query).then(done, done); // the list has the error
  }, [client, hash]);
  const disabled = asked === hash || list.isFetchingNextPage || list.isPlaceholderData;
  return { list, more: { disabled, onClick } };
}

export const useProjects = (query: { q?: string; collection?: string; limit?: number }) =>
  usePages({
    queryKey: ["projects", query],
    queryFn: ({ pageParam }) => call("projects", { query: { ...query, cursor: pageParam } }),
    placeholderData: keepPreviousData,
  });

export const useProject = (id: string) =>
  useQuery({
    queryKey: ["project", id],
    queryFn: () => call("project", { path: { project_id: id } }),
  });

export const useCapture = (id: string) =>
  useQuery({
    queryKey: ["capture", id],
    queryFn: () => call("capture", { path: { capture_id: id } }),
  });

export type SearchWords = Omit<Operations["search"]["query"], "cursor" | "limit">;

/** The search in all captures. Its first page has the facets. */
export const useSearch = (words: SearchWords) =>
  usePages({
    queryKey: ["search", words],
    queryFn: ({ pageParam }) => call("search", { query: { ...words, cursor: pageParam } }),
    placeholderData: keepPreviousData,
    retry: false, // a search that takes long would only take longer
  });

/** The pages of a list belong together. When the storage changed between two of them, the server
 * refuses the next one with `code`: those on the screen are read again, and then the one that was
 * asked for. Gives whether the list is in that state, which is no error for the user. */
export function useReadAgain(
  {
    list,
    more,
  }: {
    list: Pick<UseInfiniteQueryResult, "error" | "errorUpdatedAt" | "isFetchNextPageError">;
    more: { onClick: () => void };
  },
  key: string,
  code: string,
): boolean {
  const client = useQueryClient();
  const { error, errorUpdatedAt, isFetchNextPageError } = list;
  const ask = more.onClick;
  const old = isFetchNextPageError && failureOf(error).code === code;
  // biome-ignore lint/correctness/useExhaustiveDependencies: the same error can come twice
  useEffect(() => {
    if (!old) return;
    void client.invalidateQueries({ queryKey: [key] });
    ask(); // waits for it
  }, [old, errorUpdatedAt, client, key, ask]);
  return old;
}

/** What the search does not know yet: captures, and documents that it finds by name only. */
interface Pending {
  captures: number;
  documents: number;
}

/** The same as the last event says it; null before the first one. */
export const usePending = () =>
  useQuery<Pending | null>({
    queryKey: PENDING,
    queryFn: () => null, // only events say it
    initialData: null,
    enabled: false,
  }).data;

export type Difference = DiffItem["change"];

/** What differs between two captures of a project. */
export const useDiff = (
  earlier: string,
  later: string,
  change: Difference | null,
  kind: string | null,
) =>
  usePages({
    queryKey: ["diff", earlier, later, change, kind],
    queryFn: ({ pageParam }) =>
      call("diff", {
        path: { capture_id: earlier, other_id: later },
        query: { change, kind, cursor: pageParam },
      }),
    // the filters change in place; the lists of other captures are something else
    placeholderData: (before, query) =>
      query?.queryKey[1] === earlier && query.queryKey[2] === later ? before : undefined,
  });

/** All places where the text of one object differs. */
export const useDiffText = (earlier: string, later: string, item: DiffItem, enabled: boolean) =>
  useQuery({
    queryKey: ["diff", earlier, later, "text", item.kind, item.native_id],
    queryFn: () =>
      call("diff_text", {
        path: { capture_id: earlier, other_id: later },
        query: { kind: item.kind, native_id: item.native_id },
      }),
    enabled,
  });

/** As many objects as one request asks about. */
const MARKS = 100;
interface Asking {
  object: ObjectName;
  done: (mark: Mark | null) => void;
  failed: (error: unknown) => void;
}
const asking = new Map<string, Asking[]>();

/** Every message on the screen has a mark of its own, and one request brings them all. */
function markOf(project: string, object: ObjectName): Promise<Mark | null> {
  return new Promise((done, failed) => {
    const waiting = asking.get(project);
    if (waiting) {
      waiting.push({ object, done, failed });
      return;
    }
    asking.set(project, [{ object, done, failed }]);
    setTimeout(() => {
      const all = asking.get(project) ?? [];
      asking.delete(project);
      for (let start = 0; start < all.length; start += MARKS) {
        const some = all.slice(start, start + MARKS);
        call("marks", {
          path: { project_id: project },
          body: { objects: some.map((one) => one.object) },
        }).then(
          ({ marks }) => {
            for (const [place, one] of some.entries()) one.done(marks[place] ?? null);
          },
          (error) => {
            for (const one of some) one.failed(error);
          },
        );
      }
    });
  });
}

/** What the captures of a project together say of an object: changed, gone, and since when. */
export const markQuery = (project: string, { kind, native_id }: ObjectName) => ({
  queryKey: ["marks", project, kind, native_id],
  queryFn: () => markOf(project, { kind, native_id }),
});

/** When an object came, changed and went, and its versions. */
export const useHistory = (project: string, { kind, native_id }: ObjectName) =>
  useQuery({
    queryKey: ["history", project, kind, native_id],
    queryFn: () => call("history", { path: { project_id: project }, query: { kind, native_id } }),
  });

/** How many objects a project had at each of its captures. */
export const useTimeline = (project: string) =>
  useQuery({
    queryKey: ["timeline", project],
    queryFn: () => call("timeline", { path: { project_id: project } }),
  });

/** How much a project had at the time of a capture, and how much of it was gone. */
export const useStateCounts = (capture: string) =>
  useQuery({
    queryKey: ["state", capture, "counts"],
    queryFn: () => call("state", { path: { capture_id: capture }, query: { limit: 0 } }),
  });

/** What was there, missing or gone at the time of a capture. */
export const useObjects = (capture: string, state: StateItem["state"], kind: string | null) =>
  usePages({
    queryKey: ["state", capture, state, kind],
    queryFn: ({ pageParam }) =>
      call("state", {
        path: { capture_id: capture },
        query: { state, kind, cursor: pageParam },
      }),
    placeholderData: (before, query) => (query?.queryKey[1] === capture ? before : undefined),
  });

export type Mode = "auto" | View["mode"];
/** Where to open a capture: at an entity, or a saved site at an address. */
export interface Spot {
  item: string | null;
  page: string | null;
}
export const useView = (capture: Capture, mode: Mode, language: Language, spot: Spot) =>
  useQuery<View>({
    queryKey: ["view", capture.capture_id, mode, language, spot],
    queryFn: () =>
      call("view", { path: { capture_id: capture.capture_id }, body: { mode, language, ...spot } }),
    gcTime: 0, // the server closes captures that were not looked at for long
  });

export const useJobs = (group: Group, limit = 50) =>
  usePages({
    queryKey: ["jobs", group, limit],
    queryFn: ({ pageParam }) => call("jobs", { query: { group, limit, cursor: pageParam } }),
  });

export const useJob = (id: string, enabled = true) =>
  useQuery({
    queryKey: ["job", id],
    queryFn: () => call("job", { path: { job_id: id }, query: { limit: JOURNAL } }),
    enabled,
  });

/** The size of what a job saved so far, counted anew for every question (FR-UI-13). */
export const useSaved = (id: string, enabled: boolean) =>
  useQuery({
    queryKey: ["saved", id],
    queryFn: () => call("job", { path: { job_id: id }, query: { limit: 1, saved: true } }),
    enabled,
    gcTime: 0,
  });

export const useImport = (id: string | null) =>
  useQuery({
    queryKey: ["import", id],
    queryFn: () => call("get_import", { path: { import_id: id as string } }),
    enabled: id !== null,
  });

export const useDetect = () =>
  useMutation({
    mutationFn: (body: { url: string; tls_verify?: boolean }) =>
      call("detect", { body: { tls_verify: true, ...body } }),
  });

/** A list of links (FR-UI-01). */
export const useBatch = (id: string | null, language: Language) =>
  useQuery({
    queryKey: ["batch", id, language],
    queryFn: () => call("get_batch", { path: { batch_id: id as string }, query: { language } }),
    enabled: id !== null,
    placeholderData: keepPreviousData, // while the texts come in another language
    refetchInterval: ({ state }) => (state.data?.state === "running" ? 5000 : false),
  });

export const useDetectBatch = () =>
  useMutation({ mutationFn: (text: string) => call("detect_batch", { body: { text } }) });

/** Recognize some links of a list once more. */
export function useAgain(batchId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { detection_ids: string[]; tls_verify?: boolean }) =>
      call("detect_again", { path: { batch_id: batchId }, body }),
    onSuccess: () => {
      void askAgain(client, ["batch", batchId]);
      void askAgain(client, ["detection"]);
    },
  });
}

export function useCreateProject() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: ProjectRequest) => call("create_project", { body }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["projects"] });
      void client.invalidateQueries({ queryKey: ["collections"] });
      void askAgain(client, ["batch"]); // the link may be one of a list
    },
  });
}

/** The projects that are saved by themselves, the next one first. */
export const useSchedules = () =>
  useQuery({ queryKey: ["schedules"], queryFn: () => call("schedules") });

export const useSchedule = (project: string) =>
  useQuery({
    queryKey: ["schedules", project],
    queryFn: () => call("schedule", { path: { project_id: project } }),
  });

export function useScheduleChange() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (change: () => Promise<Schedule>) => change(),
    onSuccess: () => client.invalidateQueries({ queryKey: ["schedules"] }),
  });
}

/** What happened while nobody looked, and the changes that no rule names. */
export const useNotices = () =>
  usePages({
    queryKey: ["notices", "list"],
    queryFn: ({ pageParam }) =>
      call("notifications", { query: { every: true, limit: 10, cursor: pageParam } }),
  });

/** How many notifications are not read. */
export const useUnread = () =>
  useQuery({
    queryKey: ["notices", "unread"],
    queryFn: () => call("notifications", { query: { unread: true, limit: 1 } }),
  }).data?.unread ?? 0;

/** Mark some notifications as read; null: all of them. */
export function useRead() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (ids: string[] | null) => call("read_notifications", { body: { ids } }),
    onSuccess: () => askAgain(client, ["notices"]),
  });
}

/** What a project tells. The default changes with its schedule. */
export const useNotifyRules = (project: string) =>
  useQuery({
    queryKey: ["schedules", project, "notify"],
    queryFn: () => call("notify_rules", { path: { project_id: project } }),
  });

export function useRulesChange(project: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (change: () => Promise<NotifyRules>) => change(),
    onSuccess: (rules) => client.setQueryData(["schedules", project, "notify"], rules),
  });
}

/** Which captures of a project stay; asked again with the project, after every capture. */
export const useKeep = (project: string) =>
  useQuery({
    queryKey: ["project", project, "keep"],
    queryFn: () => call("keep", { path: { project_id: project } }),
  });

export function useKeepChange(project: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (change: () => Promise<Keep>) => change(),
    onSuccess: (keep) => client.setQueryData(["project", project, "keep"], keep),
  });
}

export const useProjectText = (project: string) =>
  useQuery({
    queryKey: ["project", project, "yaml"],
    queryFn: () => call("project_text", { path: { project_id: project } }),
  });

/** Write the file of a project: some fields of it, or another text. */
export function useProjectEdit(project: string) {
  const client = useQueryClient();
  const path = { project_id: project };
  const key = ["project", project, "yaml"];
  return useMutation({
    mutationFn: (body: ProjectChange | ProjectTextRequest) =>
      "text" in body
        ? call("replace_project", { path, body })
        : call("change_project", { path, body }),
    onSuccess: (file) => client.setQueryData(key, file),
    onError: (error) => {
      // somebody else wrote it: show what it says now
      if (failureOf(error).code === "file_changed") void askAgain(client, key);
    },
  });
}

/** What the user does with a job or a project; the lists follow through events. */
export function useJobAction() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (action: () => Promise<{ job: Job }>) => action(),
    onSuccess: ({ job }) => {
      for (const key of [["jobs"], ["job", job.job_id], ["project", job.project_id]]) {
        void askAgain(client, key);
      }
    },
  });
}

import {
  keepPreviousData,
  QueryClient,
  type UseInfiniteQueryResult,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useEffect, useState } from "react";
import type { Language } from "../format.ts";
import { ended, progressed } from "../live.ts";
import { askAgain } from "./again.ts";
import { ApiError, call, failureOf } from "./client.ts";
import { follow } from "./events.ts";
import type {
  Capture,
  DiffItem,
  Job,
  JobDetail,
  JobEvent,
  JobProgress,
  Operations,
  ProjectRequest,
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
  const again = (...key: string[]) => askAgain(client, key);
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
      again("diff");
      break;
    case "capture.compared":
      again("project", String(data.project_id));
      break;
    case "detect.finished":
      again("detection", String(data.detection_id));
      break;
    case "search.updated":
      client.setQueryData<Pending>(PENDING, {
        captures: Number(data.pending),
        documents: Number(data.unread_documents),
      });
      if (data.ready) again("search");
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

export const useCollections = () =>
  useQuery({ queryKey: ["collections"], queryFn: () => call("collections") });

export const useDetection = (id: string | null, language: Language) =>
  useQuery({
    queryKey: ["detection", id, language],
    queryFn: () =>
      call("get_detection", { path: { detection_id: id as string }, query: { language } }),
    enabled: id !== null,
    placeholderData: keepPreviousData, // while the texts come in another language
    refetchInterval: ({ state }) => (state.data?.state === "running" ? 2000 : false),
  });

export const useProjects = (query: { q?: string; collection?: string; limit?: number }) =>
  useInfiniteQuery({
    queryKey: ["projects", query],
    queryFn: ({ pageParam }) => call("projects", { query: { ...query, cursor: pageParam } }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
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
  useInfiniteQuery({
    queryKey: ["search", words],
    queryFn: ({ pageParam }) => call("search", { query: { ...words, cursor: pageParam } }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    placeholderData: keepPreviousData,
    retry: false, // a search that takes long would only take longer
  });

/** The pages of a list belong together. When the storage changed between two of them, the server
 * refuses the next one with `code`: those on the screen are read again, and then the one that was
 * asked for. Gives whether the list is in that state, which is no error for the user. */
export function useReadAgain(
  list: Pick<
    UseInfiniteQueryResult,
    "error" | "errorUpdatedAt" | "isFetchNextPageError" | "fetchNextPage"
  >,
  key: string,
  code: string,
): boolean {
  const client = useQueryClient();
  const { error, errorUpdatedAt, isFetchNextPageError, fetchNextPage } = list;
  const old = isFetchNextPageError && failureOf(error).code === code;
  // biome-ignore lint/correctness/useExhaustiveDependencies: the same error can come twice
  useEffect(() => {
    if (!old) return;
    void client.invalidateQueries({ queryKey: [key] }).then(() => fetchNextPage());
  }, [old, errorUpdatedAt, client, key, fetchNextPage]);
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
  useInfiniteQuery({
    queryKey: ["diff", earlier, later, change, kind],
    queryFn: ({ pageParam }) =>
      call("diff", {
        path: { capture_id: earlier, other_id: later },
        query: { change, kind, cursor: pageParam },
      }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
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

export type Mode = "auto" | View["mode"];
export const useView = (capture: Capture, mode: Mode, language: Language, item: string | null) =>
  useQuery<View>({
    queryKey: ["view", capture.capture_id, mode, language, item],
    queryFn: () =>
      call("view", { path: { capture_id: capture.capture_id }, body: { mode, language, item } }),
    gcTime: 0, // the server closes captures that were not looked at for long
  });

export const useJobs = (group: Group, limit = 50) =>
  useInfiniteQuery({
    queryKey: ["jobs", group, limit],
    queryFn: ({ pageParam }) => call("jobs", { query: { group, limit, cursor: pageParam } }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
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

export const useDetect = () =>
  useMutation({
    mutationFn: (body: { url: string; tls_verify?: boolean }) =>
      call("detect", { body: { tls_verify: true, ...body } }),
  });

export function useCreateProject() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: ProjectRequest) => call("create_project", { body }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["projects"] });
      void client.invalidateQueries({ queryKey: ["collections"] });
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
        void client.invalidateQueries({ queryKey: key });
      }
    },
  });
}

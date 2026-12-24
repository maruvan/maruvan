import { dropSession, token } from "../session.ts";
import { type ErrorDocument, type Failure, OPERATIONS, type Operations } from "./schema.ts";

export const PREFIX = "/api/v1";

type Name = keyof Operations;
type Needs<O> = {
  [K in Exclude<keyof O, "answer"> as O[K] extends undefined ? never : K]: O[K];
};
type Given<N extends Name> = keyof Needs<Operations[N]> extends never
  ? []
  : [given: Needs<Operations[N]>];
type Loose = {
  path?: Record<string, string>;
  query?: Record<string, string | number | boolean | null | undefined>;
  body?: unknown;
};

/** An error of the API, or a server that does not answer (code "offline"). */
export class ApiError extends Error {
  readonly failure: Failure;

  constructor(failure: Partial<Failure> & { code: string }) {
    super(failure.message ?? failure.code);
    this.failure = { message: "", exit_code: null, problems: [], details: {}, ...failure };
  }
}

export function failureOf(error: unknown): Failure {
  if (error instanceof ApiError) return error.failure;
  return new ApiError({ code: "error", message: String(error) }).failure;
}

export function authorization(): Record<string, string> {
  const value = token();
  return value === null ? {} : { Authorization: `Bearer ${value}` };
}

/** Ask the server. The names, the paths and the types are those of its own description. */
export async function call<N extends Name>(
  name: N,
  ...[given]: Given<N>
): Promise<Operations[N]["answer"]> {
  const { path = {}, query = {}, body } = (given ?? {}) as Loose;
  const [method, template] = OPERATIONS[name];
  const where = template.replace(/\{(\w+)\}/g, (_, key) => encodeURIComponent(path[key] ?? ""));
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== null && value !== undefined && value !== "") search.set(key, String(value));
  }
  let answer: Response;
  let data: unknown;
  try {
    answer = await fetch(`${PREFIX}${where}${search.size ? `?${search}` : ""}`, {
      method,
      headers: {
        ...authorization(),
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    data = await answer.json();
  } catch (error) {
    throw new ApiError({ code: "offline", message: String(error) });
  }
  if (answer.ok) return data as Operations[N]["answer"];
  if (answer.status === 401) dropSession();
  throw new ApiError((data as ErrorDocument).error);
}

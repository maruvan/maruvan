import type {
  Assessment,
  BatchChoice,
  BatchChoices,
  BatchLink,
  Candidate,
  DetectionResult,
  KnownProject,
  Strategy,
} from "./api/schema.ts";

// What the page makes of recognized links, one or a list of them (FR-UI-01, FR-UI-03).

/** The links of a text, one in a line, as the server will read them: without empty lines and
 * comments. */
export const linksOf = (text: string): string[] =>
  text
    .split(/\r\n|\r|\n/)
    .map((line) => line.replace(/\s+#.*$/, "").trim())
    .filter((line) => line !== "" && !line.startsWith("#"));

/** Why a strategy cannot be used from the interface now, or null. */
export function obstacle(
  offer: Pick<Assessment, "requires">,
  strategy: Pick<Strategy, "available"> | undefined,
): string | null {
  const needs = offer.requires ?? [];
  if (needs.some((need) => need.startsWith("credential"))) return "login";
  if (strategy === undefined || strategy.available) return null;
  return needs.find((need) => need.startsWith("tool:")) ?? "other";
}

const REASONS = ["not_found", "gone", "blocked", "unreachable", "tls_error"] as const;

/** Why there is nothing to save. Only a certificate that failed the check is `tls_error` here: a
 * connection that broke off says nothing about it, and going on without the check would not help. */
export function reasonOf(result: DetectionResult) {
  if (result.connection_lost) return "connection_lost";
  if (result.availability === "tls_error" && !result.tls_problem) return "tls_failed";
  return REASONS.find((one) => one === result.availability) ?? "none";
}

// --- a list ------------------------------------------------------------------------------

export type Policy = keyof BatchChoices;
export type Way = BatchChoice;

/** What the user chose for a list: how to save all of it, and what differs for a link. */
export interface Plan {
  policy: Policy;
  collection: string;
  ways: Record<string, Way>;
  /** Whether to save a link, where the user said so. */
  wanted: Record<string, boolean>;
}

export const NEW_PLAN: Plan = { policy: "recommended", collection: "", ways: {}, wanted: {} };

/** How a link will be saved, or null when there is no such way. */
export const wayOf = (link: BatchLink, plan: Plan): Way | null =>
  plan.ways[link.detection_id] ?? link.choices?.[plan.policy] ?? null;

/** The candidate that is shown for a link: the one to save, else the first that was found. */
export const candidateOf = (link: BatchLink, way: Way | null): Candidate | undefined => {
  const found = link.result?.candidates ?? [];
  return found.find((one) => one.candidate_id === way?.candidate_id) ?? found[0];
};

/** The project that saves the same address already. */
export const knownOf = (link: BatchLink, way: Way | null): KnownProject | undefined =>
  way === null ? undefined : link.known[way.candidate_id];

/** Whether a link will be saved. One that is saved already waits for the user to say so. */
export function isWanted(link: BatchLink, plan: Plan): boolean {
  const way = wayOf(link, plan);
  if (link.project !== null || way === null) return false;
  return plan.wanted[link.detection_id] ?? knownOf(link, way) === undefined;
}

/** Whether recognizing a link once more may give another answer. */
export function isWorthAnotherTry(link: BatchLink): boolean {
  if (link.state === "cancelled") return true;
  if (link.state === "failed") return link.error?.code !== "usage";
  if (link.result === null || link.result.candidates.length > 0) return false;
  return ["connection_lost", "blocked", "unreachable"].includes(reasonOf(link.result));
}

/** What the links take together, as far as it is known. */
export function sizeOf(links: BatchLink[], plan: Plan): { bytes: number; unknown: number } {
  let [bytes, unknown] = [0, 0];
  for (const link of links) {
    const way = wayOf(link, plan);
    const candidate = candidateOf(link, way);
    const offer = candidate?.strategies.find((one) => one.strategy_id === way?.strategy_id);
    const size = offer?.estimate?.bytes ?? candidate?.estimate?.bytes;
    if (typeof size === "number") bytes += size;
    else unknown += 1;
  }
  return { bytes, unknown };
}

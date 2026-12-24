import { useState } from "react";

/** How long nobody types before the words count, in milliseconds. */
export const TYPING = 400;

/** What is typed into a field before it counts. It follows the address when that changes in
 * another way, such as "back". */
export function useDraft(applied: string | null | undefined): [string, (value: string) => void] {
  const [draft, setDraft] = useState(applied ?? "");
  const [known, setKnown] = useState(applied);
  if (known !== applied) {
    setKnown(applied);
    if (draft.trim() !== (applied ?? "")) setDraft(applied ?? "");
  }
  return [draft, setDraft];
}

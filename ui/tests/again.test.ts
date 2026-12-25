import assert from "node:assert/strict";
import { test } from "node:test";
import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { askAgain } from "../src/api/again.ts";

const settled = () => new Promise((resolve) => setTimeout(resolve, 20));

/** A query on the screen whose answers come when the test gives them. */
function shown(client: QueryClient, queryKey: string[]) {
  const answers: ((value: string) => void)[] = [];
  const queryFn = () => new Promise<string>((resolve) => answers.push(resolve));
  const observer = new QueryObserver(client, {
    queryKey,
    queryFn,
    staleTime: Number.POSITIVE_INFINITY,
  });
  observer.subscribe(() => {});
  return { answers, data: () => observer.getCurrentResult().data };
}

for (const key of [["search"], []]) {
  test(`FR-UI-05: a change during the first request is asked for after it (${key})`, async () => {
    const client = new QueryClient();
    const search = shown(client, ["search", "words"]);
    askAgain(client, key);
    await settled();
    assert.equal(search.answers.length, 1); // the first request goes on
    search.answers[0]?.("old");
    await settled();
    assert.equal(search.answers.length, 2);
    search.answers[1]?.("new");
    await settled();
    assert.equal(search.data(), "new");
    assert.equal(search.answers.length, 2);
    client.clear();
  });
}

test("FR-UI-05: what is there already is asked for once, and nothing else is", async () => {
  const client = new QueryClient();
  const search = shown(client, ["search", "words"]);
  const jobs = shown(client, ["jobs"]);
  search.answers[0]?.("old");
  await settled();
  askAgain(client, ["search"]);
  await settled();
  assert.deepEqual([search.answers.length, jobs.answers.length], [2, 1]);
  search.answers[1]?.("new");
  jobs.answers[0]?.("jobs");
  await settled();
  assert.equal(search.data(), "new");
  assert.deepEqual([search.answers.length, jobs.answers.length], [2, 1]);
  client.clear();
});

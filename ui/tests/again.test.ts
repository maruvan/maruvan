import assert from "node:assert/strict";
import { test } from "node:test";
import { InfiniteQueryObserver, QueryClient, QueryObserver } from "@tanstack/react-query";
import { askAgain, askForMore } from "../src/api/again.ts";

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

/** A list on the screen with two pages, the first of which is there; `click` is its button for the
 * next one. A page says which one it is and how often the list was changed before it. */
async function listed(client: QueryClient) {
  const requests: { page: number; answer: (change: number) => void; refuse: () => void }[] = [];
  const observer = new InfiniteQueryObserver(client, {
    queryKey: ["diff", "list"],
    queryFn: ({ pageParam }) =>
      new Promise<string>((resolve, reject) => {
        requests.push({
          page: pageParam,
          answer: (change) => resolve(`page ${pageParam}, change ${change}`),
          refuse: () => reject(new Error("captures_changed")),
        });
      }),
    initialPageParam: 1,
    getNextPageParam: (_last, _all, page) => (page < 2 ? page + 1 : null),
    staleTime: Number.POSITIVE_INFINITY,
    retry: false,
  });
  const leave = observer.subscribe(() => {});
  requests[0]?.answer(0);
  await settled();
  return {
    requests,
    leave,
    click: async () => {
      askForMore(observer.getCurrentQuery()).catch(() => {});
      await settled();
    },
    asked: () => requests.map((one) => one.page),
    pages: () => observer.getCurrentResult().data?.pages,
  };
}

test("FR-UI-05: a change while the next page is on its way does not lose that page", async () => {
  const client = new QueryClient();
  const { requests, click, asked, pages } = await listed(client);
  await click();
  askAgain(client, ["diff"]);
  await settled();
  assert.deepEqual(asked(), [1, 2, 1]); // the page that is there is read again
  requests[1]?.answer(0); // too late, and older than the change
  await settled();
  assert.deepEqual(pages(), ["page 1, change 0"]);
  askAgain(client); // another change before the answer
  await settled();
  requests[2]?.answer(1);
  requests[3]?.answer(2);
  await settled();
  assert.deepEqual(asked(), [1, 2, 1, 1, 2]);
  requests[4]?.answer(2);
  await settled();
  assert.deepEqual(pages(), ["page 1, change 2", "page 2, change 2"]);
  askAgain(client); // nobody waits for a page now
  await settled();
  assert.deepEqual(asked(), [1, 2, 1, 1, 2, 1]);
  client.clear();
});

test("FR-UI-05: a change right after the next page was refused does not lose it either", async () => {
  const client = new QueryClient();
  const { requests, click, asked, pages } = await listed(client);
  await click();
  requests[1]?.refuse();
  await settled();
  askAgain(client, ["diff"]);
  await settled();
  requests[2]?.answer(1);
  await settled();
  requests[3]?.answer(1);
  await settled();
  assert.deepEqual(asked(), [1, 2, 1, 2]);
  assert.deepEqual(pages(), ["page 1, change 1", "page 2, change 1"]);
  client.clear();
});

test("FR-UI-05: a click while the list is read again waits, and then the next page comes", async () => {
  const client = new QueryClient();
  const { requests, click, asked, pages } = await listed(client);
  askAgain(client, ["diff"]);
  await click();
  assert.deepEqual(asked(), [1, 1]); // the reading goes on
  requests[1]?.answer(1);
  await settled();
  assert.deepEqual(asked(), [1, 1, 2]);
  requests[2]?.answer(1);
  await settled();
  assert.deepEqual(pages(), ["page 1, change 1", "page 2, change 1"]);
  client.clear();
});

test("FR-UI-05: more clicks and one more change bring the next page once", async () => {
  const client = new QueryClient();
  const { requests, click, asked, pages } = await listed(client);
  askAgain(client, ["diff"]);
  await click();
  await click();
  askAgain(client); // takes the place of the first reading
  await click();
  requests[1]?.answer(1);
  await settled();
  assert.deepEqual(asked(), [1, 1, 1]);
  requests[2]?.answer(2);
  await settled();
  await click(); // the page is on its way
  assert.deepEqual(asked(), [1, 1, 1, 2]);
  requests[3]?.answer(2);
  await settled();
  assert.deepEqual(pages(), ["page 1, change 2", "page 2, change 2"]);
  assert.deepEqual(asked(), [1, 1, 1, 2]);
  client.clear();
});

test("FR-UI-05: a click is not lost when the list cannot be read again", async () => {
  const client = new QueryClient();
  const { requests, click, asked, pages } = await listed(client);
  askAgain(client, ["diff"]);
  await click();
  requests[1]?.refuse();
  await settled();
  assert.deepEqual(asked(), [1, 1, 2]);
  requests[2]?.answer(1);
  await settled();
  assert.deepEqual(pages(), ["page 1, change 0", "page 2, change 1"]);
  client.clear();
});

test("FR-UI-05: a list that nobody looks at any more does not get the next page", async () => {
  const client = new QueryClient();
  const { requests, click, leave, asked } = await listed(client);
  askAgain(client, ["diff"]);
  await click();
  leave(); // another filter was chosen
  requests[1]?.answer(1);
  await settled();
  assert.deepEqual(asked(), [1, 1]);
  client.clear();
});

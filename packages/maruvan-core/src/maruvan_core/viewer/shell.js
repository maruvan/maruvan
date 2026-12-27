"use strict";
// The list of pages next to a replayed site (FR-VIEW-12). Everything saved is put in as text.
// Of the frame only the address of the open page is taken, for the interface around this page.
(() => {
  const byId = (id) => document.getElementById(id);
  const side = byId("side");
  if (!side) return;
  const [toggle, query, status, list, more, frame] = [
    "toggle", "query", "status", "pages", "more", "content",
  ].map(byId);
  const player = frame.src.split("#")[0];
  let run = 0;
  let timer;

  function open(page) {
    const hash = new URLSearchParams({ url: page.url });
    if (page.ts) hash.set("ts", page.ts);
    frame.src = `${player}#${hash}`;
  }

  function item(page) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = page.title || page.url;
    if (page.title) {
      const url = document.createElement("span");
      url.textContent = page.url;
      button.append(url);
    }
    if (page.thumbnail) {
      const picture = document.createElement("img");
      picture.src = page.thumbnail;
      picture.alt = ""; // the title is next to it
      picture.loading = "lazy";
      button.prepend(picture);
    }
    button.addEventListener("click", () => open(page));
    const row = document.createElement("li");
    row.append(button);
    return row;
  }

  async function load(offset) {
    const mine = ++run;
    let found;
    try {
      const answer = await fetch(`pages.json?${new URLSearchParams({ q: query.value, offset })}`);
      if (!answer.ok) throw new Error(answer.status);
      found = await answer.json();
    } catch {
      if (mine === run) status.textContent = status.dataset.error;
      return;
    }
    if (mine !== run) return;
    if (!offset) list.replaceChildren();
    list.append(...found.pages.map(item));
    more.hidden = !found.more;
    status.textContent = list.childElementCount ? "" : status.dataset.none;
  }

  // Saved pages share the origin of the player and can say the same: whoever gets the address
  // looks for it in the captures and trusts it with nothing else (FR-VIEW-13).
  addEventListener("message", ({ data, origin, source }) => {
    if (parent === window || source !== frame.contentWindow) return;
    if (origin !== new URL(frame.src).origin || data?.type !== "urlchange") return;
    if (typeof data.url !== "string" || !/^https?:/i.test(data.url) || data.url.length > 4000) {
      return;
    }
    parent.postMessage({ page: data.url }, location.origin);
  });

  toggle.addEventListener("click", () => {
    side.hidden = !side.hidden;
    toggle.setAttribute("aria-expanded", String(!side.hidden));
    if (side.hidden) return;
    query.focus();
    if (!list.childElementCount) load(0);
  });
  query.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => load(0), 200);
  });
  more.addEventListener("click", () => load(list.childElementCount));
})();

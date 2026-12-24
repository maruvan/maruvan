// Part of every saved page in the replay: links that open in another frame of the site, such
// as the contents of a library beside its text. The iframe with the capture has `sandbox`,
// and a browser lets no page in there change a frame beside or above its own, nor open a
// window: the click does nothing. A frame may always change itself, so the link is followed
// from inside the frame it names. A link to a new window opens in place of the whole page,
// and so does a window that a script opens when the reader clicks. A place that the address of a
// page of frames names (`#place`) is looked for in its frames, where the text is.
"use strict";

(() => {
  // wabac.js gives the outermost frame of the saved page this name, and itself as its parent
  const OUTERMOST = "___wb_replay_top_frame";

  function outermost() {
    let frame = window;
    while (frame.name !== OUTERMOST && frame.parent !== frame) frame = frame.parent;
    return frame.name === OUTERMOST ? frame : null;
  }

  function named(frame, name) {
    try {
      if (frame.name === name) return frame;
    } catch {
      return null; // a frame of another origin, such as data:
    }
    for (let i = 0; i < frame.length; i++) {
      const found = named(frame[i], name);
      if (found) return found;
    }
    return null;
  }

  // the frame of a link that the browser would not reach, or null when it can do it itself
  function beyond(target) {
    const keyword = target.toLowerCase();
    if (!target || keyword === "_self" || named(window, target)) return null;
    const top = outermost();
    if (!top || top === window) return keyword === "_parent" || keyword === "_top" ? null : top;
    if (keyword === "_parent") return window.parent;
    return named(top, target) ?? top;
  }

  function follow(link, frame) {
    // the full address: a relative one begins at this page, not at the one in the other frame
    const here = document.createElement("a");
    here.href = link.href;
    // the attribute itself: wabac.js shows scripts the address before it was rewritten
    const address = here.attributes.getNamedItem("href").cloneNode();
    const inside = frame.document.createElement("a");
    inside.attributes.setNamedItem(address);
    inside.target = "_self"; // the page in there may have a <base target> of its own
    inside.click();
  }

  // wabac.js makes some addresses full ones and takes each byte of a letter for a letter of its
  // own there: in a page of another encoding the place gets a wrong name
  function mendPlace(link) {
    try {
      const place = decodeURIComponent(link.hash.slice(1));
      if (document.characterSet === "UTF-8" || !/^[\0-\xff]*[\x80-\xff][\0-\xff]*$/.test(place)) return;
      const bytes = Uint8Array.from(place, (letter) => letter.charCodeAt(0));
      link.hash = new TextDecoder(document.characterSet).decode(bytes);
    } catch {
      // not a place in letters
    }
  }

  // the first to hear of a click, before a script of the page reads the address
  window.addEventListener(
    "click",
    (event) => {
      const link = event.target.closest?.("a[href], area[href]");
      if (link) mendPlace(link);
    },
    true,
  );

  // the last to hear of a click: the page may have refused it
  window.addEventListener("click", (event) => {
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const link = event.target.closest?.("a[href], area[href]");
    if (!link || link.hasAttribute("download")) return;
    const target = link.target || document.querySelector("base[target]")?.target || "";
    const frame = beyond(target);
    if (!frame) return;
    event.preventDefault();
    follow(link, frame);
  });

  // A script may ask the site for the place that a link names, page.html?hash=place in place of
  // page.html#place. No crawl has seen that address, but the link itself says the same.
  function sameWithPlace(link, address) {
    const [page, place] = link.split("#");
    const [path, query = ""] = address.split("?");
    const moved = query.split("&").some((argument) => argument.endsWith(`=${place}`));
    return Boolean(place) && path === page.split("?")[0] && moved;
  }

  // the one of wabac.js: it names the outermost frame, which only that frame itself can change
  const open = window.open;
  window.open = function (url, name, ...rest) {
    const link = document.createElement("a");
    link.href = String(url ?? "");
    // a browser opens no window that nobody asked for, such as an advertisement
    const asked = url && /^https?:/.test(link.href) && navigator.userActivation?.isActive;
    const frame = asked && beyond(String(name || "_blank"));
    if (!frame) return open.call(this, url, name, ...rest);
    const clicked = window.event?.target?.closest?.("a[href], area[href]");
    follow(clicked && sameWithPlace(clicked.href, link.href) ? clicked : link, frame);
    return frame._WB_wombat_obj_proxy ?? frame; // what wabac.js gives to scripts for a window
  };

  function showPlace(frame, place) {
    try {
      const { document } = frame;
      const found = document.getElementById(place) ?? document.getElementsByName(place)[0];
      found?.scrollIntoView();
    } catch {
      return; // a frame of another origin
    }
    for (let i = 0; i < frame.length; i++) showPlace(frame[i], place);
  }

  // a <frameset> has no text of its own, so the browser finds no place in it; the page has
  // loaded when all its frames have
  window.addEventListener("load", () => {
    if (!document.querySelector("frameset")) return;
    let place = window.location.hash.slice(1);
    try {
      place = decodeURIComponent(place);
    } catch {
      // letters of another encoding: as they are
    }
    if (place) showPlace(window, place);
  });
})();

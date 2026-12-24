// Part of every saved page in the replay: links that open in another frame of the site, such
// as the contents of a library beside its text. The iframe with the capture has `sandbox`,
// and a browser lets no page in there change a frame beside or above its own, nor open a
// window: the click does nothing. A frame may always change itself, so the link is followed
// from inside the frame it names. A link to a new window opens in place of the whole page.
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
})();

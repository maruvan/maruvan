// The service worker of the replay origin. It runs wabac.js as it is, looks for what wabac.js
// does not find under the other scheme, lets nothing stand for another page that is saved or
// for one that is not, and adds the policy of Maruvan to every answer.
// wabac.js has a policy of its own, but it leaves WebSockets to any host open, does not cover
// the page of the player, and a saved page can ask for another one: it shares the origin, so
// it can send messages to the worker. POLICY comes from the server.
"use strict";

function harden(answer) {
  // no document is made of an error or a redirect, and neither can be copied
  if (answer.status < 200 || (answer.status >= 300 && answer.status < 400)) return answer;
  const headers = new Headers(answer.headers);
  headers.append("Content-Security-Policy", POLICY); // the strictest of all policies holds
  return new Response(answer.body, {
    status: answer.status,
    statusText: answer.statusText,
    headers,
  });
}

// a saved address in the path of the replay: /w/<archive>/:<hash>/<time>mp_/<address>
const SAVED = /\/w\/[^/]+\/(?::[^/]+\/)?(\d*)[a-z]+_\/(https?:\/\/.*)$/;

// wabac.js finds a page saved under https when a link says http, but not the other way round.
// And for a query that is not saved it takes the page with the query most alike: good for a
// script with a number against caches, but a reader gets another page and is not told. The
// server looks in the index, and the browser goes to the address that is saved.
async function findSaved(request, ask) {
  const answer = await ask();
  if (request.method !== "GET") return answer;
  const [address] = request.url.split("#"); // the browser keeps the fragment in a redirect
  const [, time, url] = SAVED.exec(address) ?? [];
  if (!url) return answer;
  const given = SAVED.exec(answer.headers.get("Content-Location") ?? "")?.[2];
  const other = given && given !== url ? given : "";
  const near = request.mode === "navigate" ? other : "";
  // without a query, the other address is that of the same content, which is saved once
  if (answer.status !== 404 && !near && !(other && url.includes("?"))) return answer;
  try {
    const found = await (await fetch(`saved?${new URLSearchParams({ url, near })}`)).json();
    if (found.url === url) return near ? answer : await askAsPage(request, ask);
    if (other && !near) return answer;
    if (found.url) return Response.redirect(address.slice(0, -url.length) + found.url);
    return near ? notSaved(url, time) : answer;
  } catch {
    return answer;
  }
}

// Of an index in blocks, wabac.js reads the one with the address only for a page. For anything
// else it reads the blocks of the whole path, seven at a time from the first one, and answers
// with the query most alike in what it has read, although the right one is saved.
async function askAsPage(request, ask) {
  const { destination } = request;
  showDestination(request, "iframe");
  await ask(); // now it has read the block
  showDestination(request, destination);
  return ask();
}

function showDestination(request, value) {
  Object.defineProperty(request, "destination", { value, configurable: true });
}

// what wabac.js says about a page that it does not find
function notSaved(url, time) {
  const message = { wb_type: "archive-not-found", reason: "notFound", url, ts: time };
  const page = `<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><title>Archived Page Not Found</title></head>
<body style="font-family: sans-serif">
<h2>Archived Page Not Found</h2>
<p>Sorry, this page was not found in this archive:</p>
<p><code id="url" style="word-break: break-all; font-size: larger"></code></p>
<script>
const message = ${JSON.stringify(message).replaceAll("<", "\\u003c")};
document.querySelector("#url").textContent = message.url;
if (!window.parent._WB_wombat_location) window.parent.postMessage(message, "*");
</script>
</body>
</html>
`;
  const headers = { "Content-Type": "text/html; charset=utf-8" };
  return new Response(page, { status: 404, statusText: "Not Found", headers });
}

// wabac.js puts this address into every saved page (`injectScripts` of the player), but does
// not know the file
const FRAMES = new URL("static/proxy/frames.js", self.location.href).href;

const listen = self.addEventListener.bind(self);
self.addEventListener = (type, listener, options) => {
  if (type !== "fetch") return listen(type, listener, options);
  return listen(
    type,
    (event) => {
      if (event.request.url === FRAMES) {
        event.respondWith(fetch("frames.js").then(harden));
        return;
      }
      // the frame of a <frameset> is a page as well, but wabac.js knows only <iframe>
      if (event.request.destination === "frame") showDestination(event.request, "iframe");
      const respond = event.respondWith.bind(event);
      const ask = () =>
        new Promise((resolve) => {
          event.respondWith = resolve;
          listener(event);
        });
      respond(findSaved(event.request, ask).then(harden));
    },
    options,
  );
};

// wabac.js reads the address of a link as UTF-8. In a page of another encoding every other letter
// became U+FFFD, and the link lost the place or the query that it names. The bytes of such an
// address stay as they are: wabac.js writes them into the page, and the browser reads them in the
// encoding of the page.
const Decoder = self.TextDecoder;
self.TextDecoder = class extends Decoder {
  decode(bytes, options) {
    const text = super.decode(bytes, options);
    // the same decoder reads whole files too, and an address has no tags and lines
    if (this.encoding !== "utf-8" || !text.includes("\uFFFD") || /[<\n]/.test(text)) return text;
    try {
      new Decoder("utf-8", { fatal: true }).decode(bytes);
      return text; // the character itself
    } catch {
      return asBytes(bytes);
    }
  }
};

function asBytes(bytes) {
  let part = "";
  let text = "";
  for (const byte of bytes) {
    const char = String.fromCharCode(byte);
    if (char === "#" || (char === "?" && !part)) part = char;
    // what a browser makes of a letter in the query of a link; it would be lost in a full address
    text += part === "?" && byte > 127 ? `%${byte.toString(16).toUpperCase()}` : char;
  }
  return text;
}

importScripts("wabac.js");
self.TextDecoder = Decoder; // wabac.js has made the decoder of the addresses

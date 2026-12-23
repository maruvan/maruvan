// The service worker of the replay origin. It runs wabac.js as it is, looks for what wabac.js
// does not find under the other scheme, and adds the policy of Maruvan to every answer.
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
const SAVED = /\/w\/[^/]+\/(?::[^/]+\/)?\d*[a-z]+_\/(https?:\/\/.*)$/;

// wabac.js finds a page saved under https when a link says http, but not the other way round.
// The server looks in the index, and the browser goes to the address that is saved.
async function findSaved(request, answer) {
  if (answer.status !== 404 || request.method !== "GET") return answer;
  const [address] = request.url.split("#"); // the browser keeps the fragment in a redirect
  const url = SAVED.exec(address)?.[1];
  if (!url) return answer;
  try {
    const found = await (await fetch(`saved?${new URLSearchParams({ url })}`)).json();
    return found.url ? Response.redirect(address.slice(0, -url.length) + found.url) : answer;
  } catch {
    return answer;
  }
}

const listen = self.addEventListener.bind(self);
self.addEventListener = (type, listener, options) => {
  if (type !== "fetch") return listen(type, listener, options);
  return listen(
    type,
    (event) => {
      const respond = event.respondWith.bind(event);
      event.respondWith = (answer) =>
        respond(
          Promise.resolve(answer)
            .then((found) => findSaved(event.request, found))
            .then(harden),
        );
      listener(event);
    },
    options,
  );
};

importScripts("wabac.js");

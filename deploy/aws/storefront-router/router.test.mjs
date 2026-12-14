// Run: node --test deploy/aws/storefront-router/
import assert from "node:assert/strict";
import http from "node:http";
import { after, before, beforeEach, test } from "node:test";

import { createRouter } from "./router.mjs";

const listen = (server) =>
  new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve(server.address().port)));
const close = (server) => new Promise((resolve) => server.close(resolve));

/** A fake template container: answers with what it received, as JSON. */
function fakeTemplate(name) {
  return http.createServer((req, res) => {
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify({ name, host: req.headers.host, path: req.url, headers: req.headers }));
  });
}

let apiHits;
let apiMode; // "ok" | "down"
let stores;
const SECRET = "s3cret";

const api = http.createServer((req, res) => {
  apiHits.push({ url: req.url, secret: req.headers["x-edge-secret"] });
  if (apiMode === "down") {
    res.writeHead(503);
    return res.end();
  }
  const host = new URL(req.url, "http://x").searchParams.get("host");
  const store = stores[host];
  if (req.headers["x-edge-secret"] !== SECRET || !store) {
    res.writeHead(404);
    return res.end();
  }
  res.writeHead(200, { "content-type": "application/json" });
  res.end(JSON.stringify(store));
});

let servers = [];
let router;
let routerPort;

async function start(overrides = {}) {
  const aurora = fakeTemplate("aurora");
  const bazaar = fakeTemplate("bazaar");
  const auroraPort = await listen(aurora);
  const bazaarPort = await listen(bazaar);
  const apiPort = await listen(api);
  servers = [aurora, bazaar, api];
  router = createRouter({
    apiUrl: `http://127.0.0.1:${apiPort}`,
    secret: SECRET,
    templates: { aurora: `127.0.0.1:${auroraPort}`, bazaar: `127.0.0.1:${bazaarPort}`, ghost: "127.0.0.1:1" },
    previewHosts: { "theme-bazaar.softunebd.com": "bazaar" },
    log: () => {},
    ...overrides,
  });
  routerPort = await listen(router);
  servers.push(router);
}

const get = (host, { path = "/", headers = {} } = {}) =>
  new Promise((resolve, reject) => {
    http
      .get({ host: "127.0.0.1", port: routerPort, path, headers: { host, ...headers } }, (res) => {
        let body = "";
        res.on("data", (c) => (body += c));
        res.on("end", () =>
          resolve({ status: res.statusCode, headers: res.headers, body, json: () => JSON.parse(body) }),
        );
      })
      .on("error", reject);
  });

beforeEach(async () => {
  for (const s of servers) if (s.listening) await close(s);
  servers = [];
  apiHits = [];
  apiMode = "ok";
  stores = {
    "shop.softunebd.com": { template: "aurora", blocked_ips: ["203.0.113.9"] },
    "mart.softunebd.com": { template: "bazaar", blocked_ips: [] },
    "orphan.softunebd.com": { template: "ghost", blocked_ips: [] },
  };
  await start();
});
after(async () => {
  for (const s of servers) if (s.listening) await close(s);
});

test("sends each host to the template that owns it, with its own Host header", async () => {
  const a = (await get("shop.softunebd.com", { path: "/shop?x=1" })).json();
  assert.equal(a.name, "aurora");
  assert.equal(a.host, "shop.softunebd.com");
  assert.equal(a.path, "/shop?x=1");
  assert.equal((await get("mart.softunebd.com")).json().name, "bazaar");
});

test("asks the API with the shared secret, once per host within the cache window", async () => {
  await get("shop.softunebd.com");
  await get("shop.softunebd.com");
  await get("SHOP.softunebd.com:443");
  assert.equal(apiHits.length, 1);
  assert.equal(apiHits[0].secret, SECRET);
});

test("an unknown store is a 404, and that answer is cached briefly too", async () => {
  assert.equal((await get("nobody.softunebd.com")).status, 404);
  assert.equal((await get("nobody.softunebd.com")).status, 404);
  assert.equal(apiHits.length, 1);
});

test("a locked store shows the closed page and never reaches its template", async () => {
  stores["shop.softunebd.com"] = { template: "aurora", blocked_ips: [], locked: true };
  const res = await get("shop.softunebd.com", { path: "/shop/item" });
  assert.equal(res.status, 503);
  assert.equal(res.headers["cache-control"], "no-store");
  assert.match(res.body, /temporarily closed/);
  assert.equal((await get("mart.softunebd.com")).status, 200);
});

test("flags a blocked visitor IP for the template, and not other visitors", async () => {
  const blocked = (await get("shop.softunebd.com", { headers: { "x-forwarded-for": "203.0.113.9" } })).json();
  assert.equal(blocked.headers["x-edge-blocked"], "1");
  const mappedV4 = (await get("shop.softunebd.com", { headers: { "x-forwarded-for": "::ffff:203.0.113.9" } })).json();
  assert.equal(mappedV4.headers["x-edge-blocked"], "1");
  const other = (await get("shop.softunebd.com", { headers: { "x-forwarded-for": "198.51.100.7" } })).json();
  assert.equal(other.headers["x-edge-blocked"], "0");
});

test("a visitor cannot forge the block flag", async () => {
  const res = (await get("mart.softunebd.com", { headers: { "x-edge-blocked": "0", "x-edge-template": "evil" } })).json();
  assert.equal(res.headers["x-edge-blocked"], "0");
  assert.equal(res.headers["x-edge-template"], "bazaar");
  stores["mart.softunebd.com"].blocked_ips = ["198.51.100.1"];
  const forged = (await get("shop.softunebd.com", { headers: { "x-forwarded-for": "203.0.113.9", "x-edge-blocked": "0" } })).json();
  assert.equal(forged.headers["x-edge-blocked"], "1");
});

test("keeps serving the last known route when the API is down", async () => {
  await stop();
  apiMode = "down";
  await start({ ttlMs: 1 });
  stores["shop.softunebd.com"] = { template: "aurora", blocked_ips: [] };
  apiMode = "ok";
  assert.equal((await get("shop.softunebd.com")).status, 200);
  apiMode = "down";
  await new Promise((r) => setTimeout(r, 5)); // let the 1ms cache entry lapse
  assert.equal((await get("shop.softunebd.com")).json().name, "aurora");
});

test("with no cached answer and the API down it is a 502, not a wrong store", async () => {
  apiMode = "down";
  assert.equal((await get("mart.softunebd.com")).status, 502);
});

test("editor-preview hosts go to their template without asking the API", async () => {
  const res = (await get("theme-bazaar.softunebd.com", { path: "/?__site=mart.softunebd.com" })).json();
  assert.equal(res.name, "bazaar");
  assert.equal(res.headers["x-edge-blocked"], "0");
  assert.equal(apiHits.length, 0);
});

test("a store on a template with no container is a 502", async () => {
  assert.equal((await get("orphan.softunebd.com")).status, 502);
});

test("a dead template container is a 502 and the router keeps running", async () => {
  assert.equal((await get("orphan.softunebd.com")).status, 502);
  assert.equal((await get("shop.softunebd.com")).status, 200);
});

test("health check answers without touching the API", async () => {
  const res = await get("anything", { path: "/__router/health" });
  assert.equal(res.status, 200);
  // app/edge_check.py looks for this to prove a domain reaches this edge.
  assert.equal(res.headers["x-softune-edge"], "1");
  assert.equal(apiHits.length, 0);
});

test("the cache is capped so made-up subdomains cannot grow it forever", async () => {
  await stop();
  await start({ maxEntries: 3 });
  for (let i = 0; i < 6; i++) await get(`junk${i}.softunebd.com`);
  const hitsBefore = apiHits.length;
  await get("junk0.softunebd.com"); // evicted, so asked again
  assert.equal(apiHits.length, hitsBefore + 1);
});

async function stop() {
  for (const s of servers) if (s.listening) await close(s);
  servers = [];
}

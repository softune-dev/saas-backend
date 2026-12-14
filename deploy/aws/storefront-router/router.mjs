// Storefront router: picks which template container serves a store's hostname.
//
// Vercel used to do this by attaching each store's hostname to a template's
// project. Self-hosted, Caddy (TLS) forwards every storefront request here; we
// ask the API "which template owns this host?" (cached), then proxy to that
// template's container. One tiny hop on the same machine, and the API is asked
// once per host per minute, not once per page view.
//
// It also answers the per-visitor IP-block check the templates' middleware used
// to do through Vercel Edge Config: we pass `x-edge-blocked: 1|0` upstream and the
// template trusts it. That is only safe because (a) we delete any copy of the
// header the visitor sent, and (b) the template containers publish no ports, so
// this process is the only thing that can reach them.
//
// No dependencies on purpose: it is ~150 lines, runs on the stock node image,
// and has nothing to keep patched.

import http from "node:http";

const STRIP = ["x-edge-blocked", "x-edge-template"];

/** "::ffff:1.2.3.4" (how Node shows an IPv4 peer on a dual-stack socket) -> "1.2.3.4". */
export function normalizeIp(ip) {
  return (ip || "").trim().replace(/^::ffff:/i, "");
}

export function bareHost(raw) {
  return (raw || "").toLowerCase().split(":")[0].replace(/\.$/, "");
}

// What a shopper sees when a store's free month has ended. It never says why:
// that is between us and the merchant.
export const CLOSED_PAGE = `<!doctype html>
<html lang="bn"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>Shop temporarily closed</title>
<style>body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;text-align:center;font-family:system-ui,sans-serif;background:#fafafa;color:#18181b;padding:24px}h1{font-size:22px;margin:0 0 8px}p{margin:0;color:#71717a}</style>
</head><body><main><h1>এই দোকানটি আপাতত বন্ধ</h1><p>This shop is temporarily closed. Please check back later.</p></main></body></html>`;

export function createRouter({
  apiUrl,
  secret,
  templates, // { aurora: "storefront-aurora:3081", ... } template key -> host:port
  previewHosts = {}, // { "theme-aurora.softunebd.com": "aurora" } editor-preview hosts
  ttlMs = 60_000,
  missTtlMs = 30_000,
  maxEntries = 5000,
  lookupTimeoutMs = 5000,
  fetchImpl = fetch,
  log = (...a) => console.log(...a),
}) {
  // host -> { value: {template, blockedIps} | null, expires }
  // Insertion-ordered Map doubles as a cheap size cap: *.softunebd.com is a
  // wildcard, so scanners can ask for endless made-up subdomains.
  const cache = new Map();
  const inflight = new Map();

  function remember(host, value, ttl) {
    cache.delete(host);
    cache.set(host, { value, expires: Date.now() + ttl });
    while (cache.size > maxEntries) cache.delete(cache.keys().next().value);
  }

  async function lookupFresh(host) {
    const url = `${apiUrl}/edge/route?host=${encodeURIComponent(host)}`;
    const res = await fetchImpl(url, {
      headers: { "x-edge-secret": secret },
      signal: AbortSignal.timeout(lookupTimeoutMs),
    });
    if (res.status === 404) return null; // not a published store
    if (!res.ok) throw new Error(`api answered ${res.status}`);
    const body = await res.json();
    return { template: body.template, locked: body.locked === true, blockedIps: new Set((body.blocked_ips || []).map(normalizeIp)) };
  }

  /** Returns {template, blockedIps}, null (no such store), or throws (can't tell). */
  async function resolve(host) {
    const hit = cache.get(host);
    if (hit && hit.expires > Date.now()) return hit.value;
    if (inflight.has(host)) return inflight.get(host);

    const work = (async () => {
      try {
        const value = await lookupFresh(host);
        remember(host, value, value ? ttlMs : missTtlMs);
        return value;
      } catch (err) {
        // The API being down must not take every store down with it: keep
        // serving the last known answer, even if it is past its time.
        if (hit) {
          log(`route lookup failed for ${host} (${err.message}); serving stale`);
          remember(host, hit.value, 10_000);
          return hit.value;
        }
        throw err;
      } finally {
        inflight.delete(host);
      }
    })();
    inflight.set(host, work);
    return work;
  }

  function plain(res, status, text) {
    res.writeHead(status, { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store" });
    res.end(text);
  }

  function proxy(req, res, target, headers) {
    const [targetHost, targetPort] = target.split(":");
    const upstream = http.request(
      { host: targetHost, port: Number(targetPort), method: req.method, path: req.url, headers },
      (up) => {
        res.writeHead(up.statusCode, up.headers);
        up.pipe(res);
      },
    );
    upstream.on("error", (err) => {
      log(`upstream ${target} failed: ${err.message}`);
      if (!res.headersSent) plain(res, 502, "This store is temporarily unavailable.");
      else res.destroy();
    });
    // A visitor who leaves mid-request must not leave the upstream hanging.
    res.on("close", () => upstream.destroy());
    req.pipe(upstream);
  }

  return http.createServer(async (req, res) => {
    if (req.url === "/__router/health") {
      // The marker lets the API prove a merchant's domain really reaches THIS
      // edge (app/edge_check.py): a 200 "ok" from some other server would not
      // carry it.
      res.writeHead(200, {
        "content-type": "text/plain; charset=utf-8",
        "cache-control": "no-store",
        "x-softune-edge": "1",
      });
      return res.end("ok");
    }

    const host = bareHost(req.headers.host);
    const headers = { ...req.headers };
    for (const h of STRIP) delete headers[h];

    let templateKey = previewHosts[host];
    let blocked = false;

    if (!templateKey) {
      let route;
      try {
        route = await resolve(host);
      } catch (err) {
        log(`route lookup failed for ${host}: ${err.message}`);
        return plain(res, 502, "This store is temporarily unavailable.");
      }
      if (!route) return plain(res, 404, "This store is not available.");
      if (route.locked) {
        // 503 and no-store: search engines treat it as temporary, and nothing
        // keeps the page once the merchant has paid.
        res.writeHead(503, {
          "content-type": "text/html; charset=utf-8",
          "cache-control": "no-store",
          "retry-after": "3600",
        });
        return res.end(CLOSED_PAGE);
      }
      templateKey = route.template;
      // Caddy sets X-Forwarded-For to the real visitor (see deploy/aws/Caddyfile),
      // so the first entry is the visitor, not a proxy.
      const visitor = normalizeIp((req.headers["x-forwarded-for"] || req.socket.remoteAddress || "").split(",")[0]);
      blocked = route.blockedIps.has(visitor);
    }

    const target = templates[templateKey];
    if (!target) {
      log(`no container for template "${templateKey}" (host ${host})`);
      return plain(res, 502, "This store is temporarily unavailable.");
    }
    headers["x-edge-blocked"] = blocked ? "1" : "0";
    headers["x-edge-template"] = templateKey;
    proxy(req, res, target, headers);
  });
}

// Run directly (not imported by the tests): configuration comes from the environment.
if (process.argv[1]?.endsWith("router.mjs")) {
  const need = (name) => {
    const v = process.env[name];
    if (!v) throw new Error(`${name} is required`);
    return v;
  };
  const server = createRouter({
    apiUrl: need("API_URL").replace(/\/$/, ""),
    secret: need("EDGE_SECRET"),
    templates: JSON.parse(need("TEMPLATES")),
    previewHosts: JSON.parse(process.env.PREVIEW_HOSTS || "{}"),
  });
  const port = Number(process.env.PORT || 3080);
  server.listen(port, process.env.BIND || "0.0.0.0", () => console.log(`storefront router on :${port}`));
}

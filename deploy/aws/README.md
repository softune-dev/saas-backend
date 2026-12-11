# Self-hosted frontends (AWS Lightsail, Singapore)

Everything the AWS server runs besides the backend (which stays on the GCP VPS
next to Redis and RabbitMQ). Replaces Vercel.

| Hostname | Served by | Proxied by Cloudflare |
|---|---|---|
| `www` / apex | `softune-landing` container (:3060) | yes (needs it for the Bangladesh `/bn` redirect) |
| `dashboard` | `softune-dashboard` (:3070) | yes |
| `analytics` | Umami (:3100, `~/umami`) | yes |
| `{store}.softunebd.com`, `theme-*.softunebd.com` | Caddy → `router` (:3080) → one template container | yes |
| a merchant's own domain | same as above, certificate issued on first visit | no (their DNS) |

## How a store request flows

```
visitor → Cloudflare → Caddy (:443) → router (:3080) → storefront-<template> (:308x)
                                          │
                                          └─ GET api.softunebd.com/edge/route?host=…   (cached 60 s)
                                             → {template, blocked_ips}
```

The router (`storefront-router/router.mjs`) needs nothing installed:
`node --test deploy/aws/storefront-router/` runs its tests.

## Files here

- `docker-compose.yml`: live copy at `~/frontends/docker-compose.yml`.
- `Caddyfile`: live copy at `/etc/caddy/Caddyfile`.
- Secrets live in `~/frontends/.env` on the server (`EDGE_SECRET`,
  `REVALIDATE_SECRET`), chmod 600. `EDGE_SECRET` must equal the backend's
  `EDGE_SECRET` setting.

## Building the template images

Each template repo has a `Dockerfile` (branch `self-host-aws`). On the server:

```bash
docker build \
  --build-arg NEXT_PUBLIC_API_URL=https://api.softunebd.com \
  --build-arg NEXT_PUBLIC_RECAPTCHA_SITE_KEY=… \
  --build-arg NEXT_PUBLIC_RECAPTCHA_V2_SITE_KEY=… \
  -t softune-storefront-aurora:latest ~/storefront-aurora
```

## Adding a template

1. Build `softune-storefront-<key>`, add a service to `docker-compose.yml` on its own port.
2. Add `"<key>": "storefront-<key>:<port>"` to the router's `TEMPLATES`, and a
   `theme-<key>.softunebd.com` entry to `PREVIEW_HOSTS`.
3. `<key>` must equal `templates.key` in the database.

## The wildcard certificate

`*.softunebd.com` is covered by one Cloudflare Origin CA certificate at
`/etc/caddy/origin/softunebd.{pem,key}`. Generate the key and a CSR on the
server, paste only the CSR into Cloudflare (SSL/TLS → Origin Server → Create
Certificate → "Use my private key and CSR"), and save the returned certificate
as the `.pem`. The private key never leaves the server.

## Deploying

`deploy/aws/deploy.sh` does it from Git Bash on your PC (commit first; it
ships the last commit, not working files):

```bash
deploy/aws/deploy.sh landing          # dashboard, aurora, bazaar, fashion-classic
deploy/aws/deploy.sh frontends        # all five
deploy/aws/deploy.sh backend          # push to GitHub first; the VPS pulls
deploy/aws/deploy.sh status           # deployed commit vs your local commit
```

Frontends are built on the server as `:next`, swapped in as `:latest` with the
old image kept as `:previous`, and rolled back automatically if the new
container does not answer. Backend deploys have no automatic rollback.

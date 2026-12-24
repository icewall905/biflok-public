# Biflok Traefik routing (v3 file provider)

This replaces the former nginx redirect snippet. The deployment runs Traefik v3 with the file
provider watching `/opt/traefik/dynamic/` (`watch: true`); the observed live router pattern is
`biflok-router@file` / `retinue-router@file` from the same provider. Drop this route group in as its
own dynamic file and keep unrelated route files and aliases untouched.

## Change (candidate)

| Item | Before | After |
| --- | --- | --- |
| `biflok-canonical-web` | — | `Host(biflok.example)` on `web` -> `biflok-https-redirect` -> `noop@internal` |
| `biflok-canonical-secure` | — | `Host(biflok.example)` on `websecure` + `tls: {}` -> service `biflok` (`http://192.0.2.166:5992`) |
| `biflok-legacy-host-redirect-web` | direct old-host router | `Host(retinue.example)` on `web` -> `biflok-legacy-host-redirect` -> `noop@internal` |
| `biflok-legacy-host-redirect-secure` | direct old-host router | `Host(retinue.example)` on `websecure` + `tls: {}` -> `biflok-legacy-host-redirect` -> `noop@internal` |
| `biflok-https-redirect` | — | `redirectScheme` `https`, permanent |
| `biflok-legacy-host-redirect` | — | `redirectRegex` `^https?://retinue\.example(:[0-9]+)?(.*)$` -> `https://biflok.example$2`, permanent |
| service `biflok` | backend `http://192.0.2.166:5992` | unchanged backend URL |

The old-host routers previously routed the legacy host directly to the backend. Remove those direct
old-host definitions while deploying this file, or narrow them to preserve unrelated aliases. The
redirect routers carry `priority: 100` so an existing shared old-host router cannot win for the
authorized legacy host; unrelated aliases such as other domains stay out of this route group. Do not
point `legacy-host-redirect` at a live backend: its middleware is terminal and the upstream is a
no-op service. Separate web and secure routers are used because a single router with both HTTP and
HTTPS entry points plus `tls: {}` was not reliable in rehearsal. Traefik `Host` matching is
hostname-based; the regex also tolerates an explicit `:port`.

## Commands (disposable rehearsal)

Run from the repo with the server environment (Docker and a Traefik v3 image are required):

```bash
cd server && uv run --offline python ../tools/rehearse_traefik_redirect.py \
  --artifact-dir /tmp/sw-r03-traefik
```

The tool generates fixture certificates for the canonical and legacy hosts, starts a loopback
synthetic upstream (health/API/SSE/WebSocket), and runs a disposable `traefik:v3` container on host
networking with the same file provider. It applies `deploy/traefik/biflok.yml` unchanged except for
the synthetic upstream URL, then checks HTTP/HTTPS redirect-once behavior, encoded path/query
preservation, canonical health/API/SSE/WebSocket routing, no redirect loop, and rollback through
`biflok.rollback.yml`. It recorded Traefik `3.8.2` from the `traefik:v3` image; the live deployment is
the same v3 major (`3.7.20` observed read-only). No live DNS/ingress/TLS or Traefik instance is touched.

## Rollback

Swap `biflok.yml` for `biflok.rollback.yml` in `/opt/traefik/dynamic/` (or restore the previous dynamic
directory backup) and remove the redirect middleware/router file. The rollback file restores direct
old-host access and canonical direct service without redirects; it deliberately does not touch
unrelated alias files. Verify the Traefik API (`/api/http/routers`) reports no router errors and check
`/healthz` through the canonical router.

## Home Assistant clients

This redirect is for HTTP clients that follow redirects. Existing Home Assistant installations whose
configured base URL used the legacy host must explicitly change it to `https://biflok.example`; they
do not follow this redirect. The HA migration entry point preserves the configured base URL, so update
it in Home Assistant after migrating if it used the legacy host.

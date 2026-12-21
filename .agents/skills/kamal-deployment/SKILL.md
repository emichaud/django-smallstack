---
name: kamal-deployment
description: "Kamal deployment configuration, VPS setup, SSL, commands"
license: MIT
metadata:
  source: "docs/skills/kamal-deployment.md"
  section: "Available Skills"
  generated-by: "smallstack-skills-index"
---

> Generated from `docs/skills/kamal-deployment.md` by `make skills-index` — edit the source, not this file.

# Skill: Kamal Deployment

This skill describes how to configure and deploy SmallStack applications using Kamal, an optional zero-downtime deployment tool.

## Overview

Kamal is an optional deployment utility included with SmallStack. It deploys Docker containers to VPS servers with zero-downtime updates via SSH. It is **not required** — SmallStack works with any deployment method.

### Requirements

- **VPS with SSH access** — Any provider (Digital Ocean, Linode, Hetzner, etc.) running Ubuntu 22.04+ or Debian 12+
- **SSH key authentication** — Root or sudo access to the VPS
- **Docker Desktop** — Must be running locally during deployments (builds images and transfers via SSH)
- **Kamal installed locally** — `brew install kamal` or `gem install kamal`. **Kamal 2.x** (verified against 2.10–2.12). Kamal **2.11+ requires kamal-proxy v0.9.2+**; the proxy upgrades on your next `kamal deploy` / `kamal proxy reboot`. See [Keeping Kamal updated](#keeping-kamal-updated).
- **Domain name** (optional but recommended) — Required for HTTPS. When configured, Kamal provides free, automatic SSL certificates via Let's Encrypt with seamless renewal.

Without a domain name, the app is accessible via the VPS IP address over HTTP only.

## Key Files

```
smallstack/
├── config/
│   └── deploy.yml           # Main Kamal deployment configuration
├── .kamal/
│   ├── secrets              # Environment secrets (gitignored)
│   ├── secrets.example      # Template for secrets file
│   └── hooks/               # Deploy lifecycle hooks (run locally during deploy)
│       ├── pre-deploy       # Fix volume perms; optionally open a maintenance window
│       └── post-deploy      # Optionally close the maintenance window
├── Dockerfile               # Production container build
├── docker-entrypoint.sh     # Container startup script
├── gunicorn.conf            # Gunicorn production settings (access log redacts reset/invite tokens)
└── Makefile                 # make deploy, make logs shortcuts
```

## Configuration

### config/deploy.yml

The main deployment configuration. Key sections to update for a new project:

```yaml
service: myapp              # App name (lowercase, no spaces)
image: myapp                # Docker image name (usually same as service)

servers:
  web:
    - 123.45.67.89          # VPS IP address
  worker:
    hosts:
      - 123.45.67.89        # Same VPS as web
    cmd: python manage.py db_worker --queue-name "*"

volumes:
  - /root/myapp_data/media:/app/media   # Persistent media uploads
  - /root/myapp_data/db:/app/data       # Persistent SQLite database

proxy:
  ssl: true                 # Enable Let's Encrypt HTTPS (requires domain)
  app_port: 8000            # Gunicorn port (container runs as non-root, can't use 80)
  hosts:
    - myapp.com             # Domain name
    - www.myapp.com         # www subdomain
  healthcheck:
    path: /health/
    interval: 3
    timeout: 5

# Local registry - no Docker Hub account needed
registry:
  server: localhost:5555

builder:
  arch: amd64               # VPS architecture (usually amd64)
```

### .kamal/secrets

Environment secrets — never committed to version control:

```bash
# SECRET_KEY is auto-generated on first deploy — only set if you want a specific key
ALLOWED_HOSTS=myapp.com,www.myapp.com,123.45.67.89,localhost,127.0.0.1
CSRF_TRUSTED_ORIGINS=https://myapp.com,https://www.myapp.com
```

Do **not** add `*` to `ALLOWED_HOSTS` — it disables Django's Host-header
validation site-wide (Host-header poisoning). kamal-proxy's `/health/` check
sends an unpredictable container-IP Host, but `HealthCheckMiddleware` answers
`/health/` *before* Host validation runs, so no wildcard is needed.

## Common Commands

### Make Shortcuts

```bash
make deploy       # Deploy to production (runs kamal deploy)
make logs         # View production logs (runs kamal app logs)
```

### Full Kamal Commands

```bash
# First-time server setup (installs Docker, creates network)
kamal setup

# Deploy latest changes
kamal deploy

# Rollback to previous version
kamal rollback

# View logs
kamal app logs
kamal app logs -n 200

# View worker logs
kamal app logs --role worker

# Check status
kamal app details
kamal proxy status

# Shell into production container
kamal app exec -i bash

# Run Django management commands in production
kamal app exec "python manage.py migrate"
kamal app exec "python manage.py createsuperuser"
kamal app exec "python manage.py shell"

# Open/close a maintenance window manually (SLA-excluded planned downtime)
kamal app exec "python manage.py maintenance open --minutes 15 --title 'Manual maintenance'"
kamal app exec "python manage.py maintenance close"

# Release a stuck deploy lock
kamal lock release
```

## Deployment Flow

When `make deploy` (or `kamal deploy`) runs:

1. Docker image is built locally using Docker Desktop
2. Image transfers to VPS via SSH tunnel (no external registry needed)
3. **`.kamal/hooks/pre-deploy`** runs locally (fixes volume perms; optionally opens a maintenance window)
4. New container starts alongside the old one
5. Kamal waits for `/health/` endpoint to return 200
6. kamal-proxy routes traffic to new container
7. Old container is stopped and removed
8. **`.kamal/hooks/post-deploy`** runs locally (optionally closes the maintenance window)

The old container **continues serving traffic** until the new one passes health checks. If the new container fails, deployment aborts and the old container keeps running.

## Deploy Hooks & Maintenance Windows

Hooks live in `.kamal/hooks/` and run **locally on the deploy machine** (not in the container) at deploy lifecycle points. SmallStack ships two:

- **`pre-deploy`** — always fixes volume ownership (uid 1000) on each host; *optionally* opens a maintenance window covering the swap.
- **`post-deploy`** — *optionally* closes that window once the new container is healthy.

### SLA-excluding the container swap

A brief blip is normal during the swap. To stop it counting against your SLA, have the deploy wrap itself in a [maintenance window](status-monitors.md#maintenance-windows-from-the-cli) so `/status/` reads "Under maintenance" instead of "Down". **Opt in** by setting in `.kamal/secrets`:

```bash
MAINTENANCE_ON_DEPLOY=true
MAINTENANCE_WINDOW_MINUTES=15   # optional; default 15
```

Then `pre-deploy` runs `kamal app exec --reuse "python manage.py maintenance open --minutes 15 --title 'Deploy <version>'"` and `post-deploy` runs `... maintenance close`.

Key properties (why this is safe to ship enabled or disabled):

- **No extra token/secret to manage** — the hook reaches the live container over the **SSH channel Kamal already authenticates**, via `kamal app exec`. (The window is written by the *old* container in pre-deploy; the SQLite DB is on a shared volume, so it persists across the swap.)
- **Self-healing** — the window is *bounded* by `--minutes`. If a deploy aborts before `post-deploy`, the window simply expires; it never leaves the status page stuck in maintenance.
- **No-op when unset** — left unconfigured, both hooks exit 0 and the deploy is unchanged. Safe default for the base template.

> Caveat: `kamal app exec` invoked from inside a hook works in common setups but is environment-dependent (the hook env must carry `MAINTENANCE_ON_DEPLOY`, and behavior varies slightly by Kamal version). Dry-run it on your VPS before relying on it. Because the window is bounded, a failure here degrades safely.

See [`status-monitors.md`](status-monitors.md) for the `manage.py maintenance` command itself (open/close/list, `--monitor`, `--start/--end`).

## SSL / HTTPS

When `ssl: true` is set in deploy.yml and a domain name is configured:

- Kamal automatically obtains Let's Encrypt certificates
- HTTPS is configured for all listed domains
- HTTP requests redirect to HTTPS
- Certificates auto-renew before expiration
- **No manual certificate management required**

Requirements for SSL:
- Domain DNS must point to VPS IP address
- Ports 80 and 443 must be open on the VPS
- At least one domain listed in `proxy.hosts`

Without a domain (IP-only access), set `ssl: false`.

## Compression

kamal-proxy doesn't compress responses, so the app does it:

- **Static files:** WhiteNoise serves the gzipped copies that `collectstatic` writes (`CompressedManifestStaticFilesStorage`).
- **HTML and JSON:** `apps.smallstack.middleware.CompressionMiddleware` (Django's `GZipMiddleware`, minus file downloads and already-compressed formats) sits in `MIDDLEWARE` below WhiteNoise and gzips any response a client accepts gzip for. A 100 KB dashboard page goes out at about 15 KB. A `FileResponse` (a backup download) keeps its `Content-Length`, so the browser shows progress, and PNG/JPEG/WebP, video, audio, WOFF and archives go out as they are.

That's safe from BREACH (a secret in a compressed page leaking through its size): Django masks the CSRF token per response, gzip output is padded with random bytes (Django 4.2+), and `SameSite=Lax` session cookies stop another site from sending the signed-in requests the attack needs.

If you put a CDN or proxy in front that compresses (Cloudflare, nginx, Caddy), you can keep the middleware: the proxy sees `Content-Encoding` already set and passes the response through. To compress only at the proxy, remove the line from `MIDDLEWARE`.

Check it: `curl -s -o /dev/null -D - -H 'Accept-Encoding: gzip' https://your-domain/ | grep -i content-encoding` should print `content-encoding: gzip`.

## Response Headers

Besides the CSP (`CONTENT_SECURITY_POLICY`) and the HSTS, `X-Frame-Options` and `nosniff` headers in `config/settings/production.py`:

- **Permissions-Policy:** every response carries `SMALLSTACK_PERMISSIONS_POLICY` (`apps.smallstack.middleware.PermissionsPolicyMiddleware`). The default turns off the camera, microphone, geolocation, payment, USB and motion sensors, which SmallStack never uses; fullscreen and the clipboard stay allowed. Allow a feature your own pages use (e.g. `SMALLSTACK_PERMISSIONS_POLICY=...geolocation=(self)...` in `.env`), or set it blank to send none.
- **No `Server` header:** the shipped `gunicorn.conf` drops gunicorn's `Server: gunicorn` line (gunicorn has no setting for it, so the config patches the headers it writes; `GUNICORN_SERVER_HEADER=1` keeps it). If you run gunicorn with a config of your own, copy that block. A proxy or CDN in front may add its own `Server` header; remove it there.

Check them: `curl -s -o /dev/null -D - https://your-domain/ | grep -iE '^(server|permissions-policy):'` should print only the `permissions-policy` line.

## Data Persistence

SmallStack uses SQLite by default, stored in a mounted volume:

```yaml
volumes:
  - /root/myapp_data/media:/app/media   # Uploaded files
  - /root/myapp_data/db:/app/data       # SQLite database
```

The container is ephemeral but data persists on the VPS filesystem across deployments. VPS provider backups automatically include the database.

## Creating a Production Superuser

### Option 1: Environment Variables (automatic)

Add to `.kamal/secrets`:

```bash
DJANGO_SUPERUSER_USERNAME=admin
DJANGO_SUPERUSER_PASSWORD=secure-password
DJANGO_SUPERUSER_EMAIL=admin@example.com
```

The entrypoint script creates the user on container start.

### Option 2: Manual

```bash
kamal app exec "python manage.py createsuperuser"
```

## Background Worker

By default, the web container runs `db_worker` inline as a background process (controlled by `WORKER_INLINE`, which defaults to `true`). No separate worker role is needed — background tasks process automatically within the web container.

For high-traffic sites or heavy background workloads, you can split the worker into a separate container by setting `WORKER_INLINE: "false"` in `env > clear` and uncommenting the `worker` role in `deploy.yml`:

```yaml
env:
  clear:
    WORKER_INLINE: "false"

servers:
  web:
    - 123.45.67.89
  worker:
    hosts:
      - 123.45.67.89
    cmd: python manage.py db_worker --queue-name "*"
    proxy: false
    options:
      health-cmd: "true"
```

The separate worker uses the same Docker image as web with a different `cmd`. No proxy is configured since it has no HTTP traffic.

- Deploys automatically with `kamal deploy`
- Shares the same volumes and environment as web
- Logs: `kamal app logs --role worker`
- Exec: `kamal app exec --role worker "python manage.py shell"`

## Small VPS Cautions

**IMPORTANT:** SmallStack is often deployed to low-powered VPS instances (1GB RAM). Follow these rules strictly to avoid outages.

### Always Deploy Synchronously

- **Never run concurrent deploys.** Each deploy temporarily doubles memory usage (old + new container). On a 1GB VPS, two simultaneous deploys will exhaust memory.
- **Deploy one service at a time.** If the VPS hosts multiple apps, fully complete one deploy before starting the next.
- **Never run `kamal deploy` in the background** or launch multiple deploy processes.

### Never Rapid-Retry Failed Deploys

Each `kamal deploy` opens 5-10 SSH connections. Stacking retries floods the server with connections and triggers SSH rate limiting (fail2ban), which **locks out SSH access entirely**. If a deploy fails:

1. Wait for the process to fully exit
2. Read the error output — diagnose the root cause
3. Fix the issue locally
4. Deploy exactly once

If SSH gets locked out, the user must access the VPS provider's web console to unban their IP. Do not keep retrying SSH — it extends the ban.

### Pre-Flight Checks

Before running `kamal deploy`, verify:

1. **SSH connectivity**: `ssh root@<VPS_IP> "echo ok"` — if this fails, do not deploy
2. **No orphan containers**: `ssh root@<VPS_IP> "docker ps -a"` — clean up stopped containers from failed deploys
3. **Volume permissions**: Data dirs must be owned by uid 1000 (the non-root `app` user in the container). If owned by root, migrations will fail with `OperationalError: attempt to write a readonly database`

```bash
# Fix permissions (one-time, after upgrading from root containers)
ssh root@<VPS_IP> "chown -R 1000:1000 /root/myapp_data/db /root/myapp_data/media"
```

### Workers: when to run more than one

`gunicorn.conf` runs **one worker process with 4 threads** unless `WEB_CONCURRENCY`
says otherwise. Set it in `config/deploy.yml` under `env.clear`
(`WEB_CONCURRENCY: "2"`) and redeploy; no file to edit. (`GUNICORN_CMD_ARGS`
overrides anything else in the file, e.g. `"--threads 8"`.) A value that isn't a
whole number runs 1 worker with a warning in the log, and more than 4 per CPU
core the container may use is cut to that.

**Why one is the default.** Each worker is a whole copy of the app in memory:
about 75 MB at start, more once it has served dashboards and exports. Its
threads share that copy. And a deploy runs the old and the new container side by
side, so whatever the workers use is briefly doubled. On a 1 GB VPS with a
background worker beside it, one web worker is the safe number.

**What a second worker buys.** Threads handle requests that mostly *wait* (on
the database, a file, another service): 4 threads serve 4 of those at once. But
one Python process runs Python on one core at a time, so requests that
*compute* (a dashboard drawing many cards, a CSV export, rendering a long
markdown page) queue behind each other inside a worker. A second worker is a
second core's worth of Python.

**Raise it when all of these hold:**
- the server has at least 2 CPU cores (workers beyond the core count don't help);
- under load, pages slow down while the container sits near 100% CPU (one core
  busy), e.g. several people opening busy dashboards at once
  (`ssh root@<VPS_IP> docker stats --no-stream`);
- memory has room: (workers × what one uses in `docker stats`) × 2 for the
  deploy overlap, plus the background worker and the OS, fits in RAM.

Rough guide: 1 GB / 1 core: 1 · 2 GB / 2 cores: 2 · 4 GB / 4 cores: 3–4.
**Lower it** (or don't raise it) if containers restart, the kernel kills
processes for memory, or the VPS swaps.

**What more workers don't change.** SQLite takes one write at a time whatever
the worker count (WAL lets reads go on meanwhile), so they don't speed up
writes and can make writers wait longer. Per-process memory isn't shared: each
worker warms its own caches (a dataset's shape, the API rate limits' copy),
while counts that must be shared, like the rate limits', are kept in the
database. On Postgres, each worker × thread can hold a connection; mind
`max_connections` (see `postgres/production.md`).

### Key deploy.yml Settings for Small VPS

```yaml
# At root level — give slow containers time to start
deploy_timeout: 90

proxy:
  app_port: 8000          # Required: gunicorn binds to 8000, not 80
  healthcheck:
    interval: 3           # Check every 3s (faster detection)
    timeout: 5            # Per-request timeout
```

- `app_port: 8000` is required because the container runs as non-root and cannot bind port 80
- `deploy_timeout: 90` gives enough time for migrations + collectstatic on slow hardware
- **Logs carry one-time links.** Gunicorn's access log redacts reset, invite and newsletter tokens
  (`gunicorn.conf`'s `logger_class`), but kamal-proxy logs each request's path itself. Treat
  `kamal proxy logs` (and any shipper reading the proxy container) as holding live password-reset
  links: limit who reads them and keep retention short. See `logging-audit.md`.

## Troubleshooting

### Common Issues

| Problem | Solution |
|---------|----------|
| Deploy lock stuck | `kamal lock release` |
| Container unhealthy | Check `kamal app logs -n 200` for errors |
| SSH connection failed | Verify `ssh root@your-vps-ip` works, run `ssh-add` |
| Docker errors during deploy | Ensure Docker Desktop is running (`docker info`) |
| SSL not working | Verify domain DNS points to VPS IP, ports 80/443 open |
| Health check failing | Ensure the `/health/` endpoint exists and returns 200 (it answers *before* Host validation, so **no** `*` in `ALLOWED_HOSTS` is needed — see the `.kamal/secrets` note above) |
| Missing env vars | Check `.kamal/secrets` has all required variables |

### Modifying deploy.yml

When making changes to deploy.yml:

- **service/image name:** Must be lowercase, no spaces. Changing this on an existing deployment requires cleanup on the VPS.
- **servers:** Add/remove VPS IPs. Kamal deploys to all listed servers.
- **volumes:** Ensure VPS directories exist or Kamal will create them.
- **proxy.hosts:** Update domain names. SSL certs are provisioned per-domain.
- **env.secret:** Any variable listed here must exist in `.kamal/secrets`.

### Health Check Endpoint

SmallStack includes a health check at `/health/` in `config/urls.py`:

```python
path("health/", health_check, name="health_check"),
```

This returns a simple 200 response. Kamal uses this to verify the container is ready before routing traffic to it. Do not remove or break this endpoint.

## Keeping Kamal updated

Kamal is a system gem (no Gemfile pins it in this repo), so it updates independently of the app:

```bash
gem update kamal      # or: gem install kamal
kamal version         # confirm
gem cleanup kamal     # optional: prune old gem versions
```

Check the latest release before updating:

```bash
gem list -r -e kamal                                      # latest on RubyGems
curl -s https://rubygems.org/api/v1/versions/kamal/latest.json
```

### Upgrade notes (2.10 → 2.12)

- ⚠️ **Kamal 2.11+ requires kamal-proxy v0.9.2+.** After `gem update kamal`, your next `kamal deploy` (or `kamal proxy reboot`) rolls the proxy to a compatible version — do it during a quiet window. Convenient with `manage.py maintenance open --minutes 15`.
- **2.11** added secret loading for the pre-connect phase and configurable hook-output verbosity (both relevant to `.kamal/hooks/`), plus `--skip-commit` fixes for pre-connect hooks.
- **2.12** added `kamal app exec --raw` (unmodified stdout — handy if a hook parses command output), `stop_timeout`, `--lock-wait` (retry deploy-lock acquisition), `forward_agent` SSH option, and a UTF-8 deploy-lock-file fix.
- None of these are **required** for SmallStack's deploy hooks or the maintenance-on-deploy feature — those rely on long-stable `kamal app exec` + hook mechanics.

## Multi-App VPS

Kamal supports multiple apps on a single VPS. Each app gets its own container and domain routing via kamal-proxy:

```
VPS ($10/month)
├── kamal-proxy (:80/:443)
│   ├── myapp.com      → Django app container
│   ├── api.myapp.com  → API container
│   └── other.com      → Another app entirely
```

Each app has its own `config/deploy.yml` pointing to the same VPS IP but with different service names and domains.

## Further Reading

- SmallStack docs: `/smallstack/help/smallstack/kamal-deployment/`
- SmallStack docs: `/smallstack/help/smallstack/make-commands/`
- Kamal official docs: https://kamal-deploy.org
- Kamal GitHub: https://github.com/basecamp/kamal

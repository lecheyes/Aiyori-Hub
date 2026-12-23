# Headless Docker Guide

Run Aiyori Hub on a Linux server, homelab, or NAS with Docker and Docker Compose. The container runs as a non-root user (`aiyori`), bundles `ffmpeg` and `aria2`, and disables desktop-only actions automatically via `AIYORI_HEADLESS=1`.

## Quick Start

```bash
docker compose up -d
```

Open `http://<server-ip>:18770/` or check container health:

```bash
curl http://127.0.0.1:18770/api/health
```

## Volumes

| Host Path | Container Path | Purpose |
| --- | --- | --- |
| `./data` | `/data` | Configuration, SQLite database, caches, provider settings, and pairing keys |
| `./media` | `/media` | Local media library (append `:ro` in `docker-compose.yml` for read-only mounts) |

Back up `./data` regularly or export a keyless ZIP from **Settings > Data & Backup**.

## Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `AIYORI_HUB_HOST` | `0.0.0.0` | Bind address inside the container |
| `AIYORI_HUB_PORT` | `18770` | HTTP server port (used by `HEALTHCHECK` as well) |
| `AIYORI_HUB_DATA` | `/data` | Persistent data directory |
| `AIYORI_HEADLESS` | `1` | Disables local browser launch, folder explorer, clipboard, and external player actions |
| `AIYORI_ALLOWED_HOSTS` | *(empty)* | Optional comma-separated LAN hostnames or IPs accepted in the `Host` header (wildcards such as `*` are rejected) |

## Mobile Remote Access (`#/remote`)

1. Enable **Settings > Mobile Access (LAN)** from a local session on the host (or via SSH port-forward to `127.0.0.1:18770`).
2. Pair your phone using the QR code or `/pair` endpoint.
3. Access the mobile remote UI at `http://<server-ip>:18770/#/remote`.
4. To revoke access, rotate the pairing token in **Settings > Mobile Access**.

## Backup and Restore

- **Export:** `GET /api/backup/export` (keyless by default; add `?include_keys=1` only when migrating to another trusted machine).
- **Restore:** `POST /api/backup/restore` with the exported ZIP archive.
- **Cold backup:** stop the container (`docker compose down`), copy `./data`, then start it again (`docker compose up -d`).

## Healthcheck

Docker checks `GET /api/health` every 30 seconds using Python's standard library (`urllib.request`). The endpoint requires no pairing cookie and returns `{"ok": true, "app": "Aiyori Hub", "version": "...", "headless": true}`.

See [Migration Guide](MIGRATION.md) when upgrading from earlier desktop releases.

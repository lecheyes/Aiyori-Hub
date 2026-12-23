# Security Policy

## Supported Versions

| Version | Supported |
| --- | --- |
| `3.0.x` | Yes (active) |
| `< 3.0` | No |

Upgrade through the in-app updater or the latest release before reporting. See [docs/MIGRATION.md](docs/MIGRATION.md).

## Reporting a Vulnerability

**Do not open a public issue for security vulnerabilities.**

Report privately through GitHub Security Advisories:
https://github.com/lecheyes/Aiyori-Hub/security/advisories/new

Include:

1. Affected version and environment (desktop installer, source run, or mobile remote).
2. Reproduction steps or a minimal proof of concept.
3. Impact (e.g., secret disclosure, SSRF, LAN pairing bypass, CSP bypass, IPC escalation).

Expect an acknowledgment within 7 days. Confirmed issues are fixed in a patch release, followed by a coordinated advisory.

Issues in the companion browser extension belong in [lecheyes/aiyori-extension](https://github.com/lecheyes/aiyori-extension) (use its Security Advisories as well).

## Security Model (local-first)

- **Loopback by default.** The FastAPI sidecar binds to `127.0.0.1:18770`. LAN access (`lan_enabled`) is off by default; when enabled, `TrustedHostMiddleware` only accepts loopback and the machine's LAN IPs, devices must pair through `/pair` (`aiyori_lan` cookie), and admin routes (`/api/backup/`, `/api/system/`, `/api/srs/sync`, ...) remain loopback-only.
- **Restricted Tauri IPC.** IPC permissions (`src-tauri/capabilities/default.json`) are granted only to `http://127.0.0.1:*` / `http://localhost:*`. The updater commands reject non-loopback origins, and `open_external_url` only accepts public `http`/`https` URLs.
- **BYOK secrets stay local.** User API keys and tokens live in the local data directory, are masked in `GET /api/config`, and are never transmitted over `/ws/remote`. The broker validates every message against action/value allowlists.
- **Strict CSP.** `script-src 'self'` in the web UI and desktop shell; no inline scripts, no `innerHTML` with external data. Outbound redirects are validated by `check_url` (anti-SSRF).
- **Opaque media paths.** Local files are served via `/api/files/{id}/...`; filesystem paths never reach the browser.
- **Safe backups.** `GET /api/backup/export` produces a ZIP **without keys by default** (`include_keys=0`); restore rejects unexpected entries, oversized payloads and suspicious compression ratios.
- **Signed updates.** Desktop releases are signed with the Tauri updater key and published with `latest.json` and `SHA256SUMS.txt`.

### Out of Scope

- Vulnerabilities in third-party services or user-configured providers/addons.
- Attacks requiring physical access or full administrator control of the host.
- Exposure caused by manually forwarding the Hub port to the public internet.

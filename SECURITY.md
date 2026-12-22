# Security Policy

## Supported Versions

| Version | Supported |
| --- | --- |
| `2.0.x` | Yes |
| `< 2.0.0` | No |

## Security Model & Scope

Aiyori Hub is a local-first desktop application designed around the following boundaries:

- **Loopback by default:** The FastAPI backend binds to `127.0.0.1:18770`. LAN access (`lan_enabled`) is off by default (`false`).
- **Opt-in LAN pairing:** When LAN mode is enabled, `TrustedHostMiddleware` restricts allowed hosts to loopback and configured LAN IPs (never `*`). Devices must pair via `/pair` (server-rendered, no JS) and receive the `aiyori_lan` cookie.
- **Zero secret leakage over `/ws/remote`:** WebSocket messages between the companion browser extension, the Hub, and the mobile remote (`#/remote`) contain only sanitized state (`ext_state`). API keys, bearer tokens, and cookies are never transmitted over `/ws/remote`.
- **Local secrets and opaque paths:** User API keys and tokens are stored solely in the local `data/` directory and masked in `GET /api/config`. Local filesystem paths are never exposed to the browser or URLs — media endpoints use opaque IDs (`/api/files/{id}/...`).
- **SSRF & CSP protections:** Outbound requests and redirects are validated with `check_url`. The web UI enforces a strict Content Security Policy (`script-src 'self'`), avoiding inline scripts and untrusted `innerHTML`.
- **Signed desktop updates:** Windows releases are signed with Tauri's updater key and accompanied by `latest.json` and `SHA256SUMS.txt`.

### Out of Scope
- Vulnerabilities in third-party services or user-configured external providers/addons.
- Attacks requiring physical access or full administrative control over the host machine.

## Reporting a Vulnerability

Please **do not** report security vulnerabilities through public GitHub issues.

Report them privately via **GitHub Security Advisories**:
https://github.com/lecheyes/Aiyori-Hub/security/advisories/new

Include:
1. Affected version (`v2.0.x`, installer vs. source).
2. Clear reproduction steps or a minimal proof of concept.
3. Impact assessment (e.g., secret disclosure, SSRF, LAN auth bypass, CSP bypass).

You can expect an initial acknowledgment within 7 days. Once confirmed and patched, we will coordinate a fix release and advisory disclosure.

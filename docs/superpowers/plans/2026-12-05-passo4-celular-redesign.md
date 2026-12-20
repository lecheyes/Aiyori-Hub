# Passo 4 — Modo Celular + Redesign Seanime — Plano

**Goal:** Hub acessível no celular via Wi-Fi (opt-in, pareado por QR/PIN) com visual estilo Seanime e UI touch.
**Architecture:** `hub/network.py` (IP privado, pareamento HMAC, QR SVG puro) + middleware LAN em `server.py`; CSS puro com tokens Seanime; JS puro para gestos/bottom sheets.
**Tech Stack:** FastAPI/Starlette, HTML/CSS/JS sem bundler, unittest.

## Global Constraints
- Só editar `AiyoriHub`; nunca `..\TradutorAnime`. Sem npm/bundler/React/Tailwind; sem pacote Python novo.
- CSP `script-src 'self'; style-src 'self'`: sem `<script>`/`<style>` inline nem `style=`/`on*=` no HTML.
- `lan_enabled` padrão `false`; `127.0.0.1` sem atrito; os 70 testes atuais continuam passando.

## Task 1 — Modo Rede Local
- Create `hub/network.py`: `is_local_client(host)`, `lan_ips() -> list[str]`, `Pairing(path)` (`load/rotate/session_value/valid_session/check_token/check_pin`), `qr_svg(text) -> str`.
- `config.py`: `DEFAULTS["lan_enabled"] = False`. Token/PIN em `data/lan_pairing.json` (fora do `/api/config`).
- `server.py`: middleware `lan_guard` (local livre; LAN desligada → 403; não pareado → `/api/*` 401, páginas → 303 `/pair`; pareado sem acesso a `POST /api/config`, `/api/network/qr|rotate-token`), `GET/POST /pair` (cookie `aiyori_lan` HttpOnly SameSite=Lax), `GET /api/network/info|qr`, `POST /api/network/rotate-token`; TrustedHost recebe IPs LAN quando ligado; `main()` liga em `0.0.0.0` se `lan_enabled`.
- `web/pair.html` (formulário PIN sem JS). `2_Iniciar_Hub.bat`: aviso do modo celular.
- Testes: padrão desligado; 401 não-loopback; `/pair?token` → cookie HttpOnly; PIN; rotação invalida; QR `<svg`; info sem chaves.

## Task 2 — Redesign (styles.css, index.html, app.js)
- Tokens Seanime: bg `#070707`, paper `#0B0B0B`, border `rgba(255,255,255,.10)`, subtle `.06`, muted `.40`, gray 50–950, brand violeta `#6152DF` (400 `#9F92FF`), radius 8px, easing `cubic-bezier(.22,1,.36,1)`, 0.15–0.3 s.
- Sidebar rail colapsável + topbar translúcida; hero “Continuar estudando” na Biblioteca; página da obra com backdrop (gradiente to-top do bg), pôster sobreposto, pílulas, abas; cards com hover lift + barra de progresso; skeleton shimmer; transição de view; animações de modal/painéis/toasts; flip 3D nos flashcards; `prefers-reduced-motion`.

## Task 3 — Mobile/touch
- `<768px`: bottom nav (`env(safe-area-inset-bottom)`, alvos ≥44px), sem overflow horizontal.
- Player: toque alterna HUD; duplo toque laterais ±10 s com indicador; palavra → pausa + bottom sheet (🔊, salvar, fechar retoma); `Aa`/Legendas como sheets.
- Flashcards: cartão largo, botões no rodapé.

## Review Focus
- QR legível (validar matriz contra implementação de referência em scratch).
- Rebinding DNS: TrustedHost nunca `*`.
- PIN força bruta: bloqueio por IP.
- Player em tela cheia: sheets dentro de `#player`.
- Overflow horizontal em 390px nas 5 telas.

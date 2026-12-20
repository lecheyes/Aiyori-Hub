# Início rápido de vídeo (remux por codec + NVENC + HLS progressivo) — Plano

> Execução: inline (executing-plans), tarefa a tarefa.

**Goal:** episódio abre em 2–5 s (Desktop e LAN/Mobile) sem esperar conversão completa.
**Architecture:** cascata `direct` → `remux` (-c:v copy se o cliente declara o codec) → `hls` (transcode H.264 progressivo, segmentos ~4 s, playlist EVENT) → MP4 completo (fallback atual). Cliente envia `caps` (h264,av1,hevc) via `canPlayType`.
**Tech Stack:** FFmpeg (NVENC/CUDA), FastAPI, JS puro, CSP `'self'`.

## Restrições
`CREATE_NO_WINDOW` sempre; sem `shell=True`; sem ffmpeg órfão; sem CDN; `sys.frozen` via `hub/paths.py`; i18n nos 4 idiomas se houver texto; testes existentes preservados; não tocar `..\TradutorAnime`.

## Review Focus
- cliente sem `caps` (antigo/mobile) → comportamento atual (H.264).
- nome de segmento com `..`/`\` → 404.
- seek para trecho não gerado → reinício do ffmpeg em `-ss`.
- sair do episódio → ffmpeg encerrado.
- hls.js ausente em `web/vendor/` → fallback para MP4 completo.

## Tarefas
1. `media.py`: `play_mode(info, caps)` + `cache_key` com perfil (`-vcopy`/sem sufixo); regex do cache aceita sufixo. Teste: AV1+caps av1 → remux copy; sem caps → transcode; chaves distintas.
2. `media.py`: `encoder_args`/`hwaccel_args` (NVENC `-preset p2 -tune ll`, `-hwaccel cuda`), cascata hw-decode → CPU-decode → CPU-encode. Teste: linha de comando e fallback.
3. `hub/hls.py` (novo): `HlsSessions` (start/seek-restart/stop/close, pasta temporária, `ready` com 2 segmentos, `safe_segment`). Rotas `/api/files/{id}/hls/start|stop`, `/hls/{sid}/index.m3u8|seg`. Teste: segmento traversal, stop mata processo.
4. `player.js`: `caps`, uso do HLS (nativo ou `web/vendor/hls.min.js` se existir), `stop` ao sair/trocar. Empacotamento no spec (`web/` já incluído).
5. Validação: `node --check`, `tests\test_hub.py`, `git status`.

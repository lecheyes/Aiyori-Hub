# Pré-preparo do próximo episódio

**Arquivos:** `hub/prewarm.py` (novo, orquestrador), `hub/media.py`, `hub/server.py`, `hub/hls.py`, `hub/config.py`,
`web/player.js`, `web/player.css`, `web/prefs.js`, `web/app.js`, `web/lang/*.js`, `tests/test_hub.py`.
Substitui o antigo `preprepare-next` / `preprepare_next_episode` (um `false` antigo é migrado).

**Contrato**
- `POST /api/player/prewarm` `{file_id, caps, audio_pref, target}` → `{file_id, state, percent}`
- `GET /api/player/prewarm/status?file_id=` → idem; `state`: `idle|waiting|video|subtitles|ready|error|disabled`
- `POST /api/player/prewarm/cancel?file_id=` (query, compatível com `sendBeacon`)

**Join:** mesma chave de cache do player. `/prepare` na chave em segundo plano promove o job (prioridade normal, deixa de
ser cancelável pelo prewarm). `/hls/start` devolve 409 (join) se o MP4 está pronto, é remux ou o transcode está ≥80% / a ≤15 s do fim; transcode de fundo mais atrasado é descartado e abre HLS.
Legendas: trava por arquivo na extração e por (arquivo, faixa, idioma) na tradução.

**Sem impacto:** 1 job; espera enquanto houver HLS ou preparo ativo; `BELOW_NORMAL_PRIORITY_CLASS`; preparo em primeiro
plano de outra chave derruba o de fundo (que volta para a fila). Cache: mesmo LRU, em uso protegido.
IA só com chave configurada, trilha `ai` e `downloads.pretranslate` ligado.

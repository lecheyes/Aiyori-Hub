# Cinema estilo Stremio: plano curto

## Causas raiz (reproduzidas)
- Vazamento: tela lenta do Cinema chamava `setBackdrop` global depois de o usuário já ter saído; `reapply()`
  antes de `/api/config` gravava os padrões por cima do tema salvo.
- `Failed to fetch`: erro cru do `fetch` quando o Hub não responde.

## Addons
`hub/stremio.py` + tabelas `stremio_addons`/`stremio_cache`; só o Cinemeta pré-instalado; URLs ficam no servidor.

## Reprodução
`hub/cinema_stream.py`: sessão com id de arquivo (player, legendas e HLS reaproveitados). HTTP com proxy Range,
TorrServer local ou aria2 (cabeça/cauda + espera por peça). Download usa o `DownloadManager`.

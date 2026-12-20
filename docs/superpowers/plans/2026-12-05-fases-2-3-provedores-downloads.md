# Fases 2 e 3 — Provedores de busca + downloads via aria2c — Plano

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** buscar episódios em provedores cadastrados pelo usuário, baixar episódio a episódio com `aria2c` e deixar o episódio pronto para estudar (biblioteca + legenda pré-traduzida).

**Architecture:** drivers genéricos de protocolo (`json_feed`, `rss_xml`, `torznab`) instanciados a partir de perfis JSON em `data/providers/`; agregador que enriquece/ranqueia com `scanner.parse_release`; `aria2c` sob demanda via JSON-RPC; `DownloadManager` persistido na tabela `downloads`, com laço de monitoramento que só roda com itens ativos e pipeline pós-download injetado pelo `server.py`.

**Tech Stack:** FastAPI, httpx, `xml.etree.ElementTree`, SQLite, aria2c JSON-RPC, JS puro.

**Spec:** pedido do usuário nesta sessão (Fases 2 e 3).

## Global Constraints
- Só editar dentro de `AiyoriHub`; nunca tocar `..\TradutorAnime`.
- Nenhuma URL de site de torrent no código, testes, docs ou UI (fixtures usam `feed.example`/`127.0.0.1`).
- Sem pacotes novos; CSP intacto; `Cache-Control` atual; `CREATE_NO_WINDOW`; Hub só em `127.0.0.1:18770`.
- `apikey` de Torznab nunca sai da API (GET devolve `has_apikey`).
- `data/` e `bin/` ignorados pelo Git.

## Review Focus
- Perfil com URL `http://127.0.0.1`/`10.x`/`192.168.x` sem `local: true` → 400 (também em redirecionamentos e no download por link http).
- Feed fora do ar/XML inválido em um provedor → os outros provedores continuam respondendo; erro listado por provedor.
- `aria2c` ausente → Hub sobe normal; `/api/downloads` diz `available: false` e POST responde 503 com instrução.
- Pack com vários vídeos e episódio ambíguo → estado `choose` (usuário escolhe), nunca baixa o pack inteiro sem pedir.
- Hub reiniciado com downloads ativos → itens viram `interrupted` e “Retomar” re-adiciona a URI.

---

### Task 1: Drivers e registro de provedores
**Files:** Create `hub/providers/base.py`, `hub/providers/drivers.py`, `hub/providers/registry.py`; Modify `hub/providers/__init__.py` (ProviderResult ampliado, `SearchProvider = BaseProvider`).
**Interfaces (produz):**
- `ProviderResult(title, uri, size=0, seeders=None, leechers=None, info_hash="", published="", link="", provider="", episode=None, resolution=None, group=None, is_batch=False, extra={})`.
- `BaseProvider(profile: dict, transport=None)`; `async search(query, episode=None) -> list[ProviderResult]`; `async test(query) -> dict`.
- `DRIVERS = {"json_feed", "rss_xml", "torznab"}`; `TEMPLATES` (perfis vazios por driver).
- `check_url(url, allow_local) -> None` (ValueError); `ProviderRegistry(folder, transport=None)`: `list_public()`, `get(id)`, `save(raw, replace=True) -> dict`, `set_enabled(id, bool)`, `remove(id)`, `build(id) -> BaseProvider`, `uri_allowed(uri) -> bool`.
- [ ] Testes: fixtures JSON/RSS(nyaa-like ns)/Torznab → títulos, seeders, size em bytes, infoHash do magnet; CRUD em `data/providers/`; GET sem `apikey`; URL privada → erro.

### Task 2: Agregador e ranqueamento
**Files:** Create `hub/providers/search.py`.
- `enrich(r) -> r` (parse_release: episode/resolution/group/is_batch), `dedupe(list)` por infoHash (mantém maior seeders, junta provedores), `rank(list, episode)`: (seeders>0, ep exato, avulso, resolução 1080>720>…, seeders) desc; `async aggregate(registry, media, episode=None, provider_ids=None) -> {"results", "errors", "queries"}` (romaji+english, ≤2 consultas por provedor, episódio diferente descartado, packs mantidos).
- [ ] Testes: dedupe, pack vs avulso, ordem.

### Task 3: aria2c JSON-RPC
**Files:** Create `hub/downloaders/aria2.py`, `tools/instalar_aria2.py`; Modify `.gitignore` (`bin/`), `1_Instalar.bat` (passo opcional `/aria2`).
- `find_aria2() -> Path|None` (`bin/aria2c.exe`, depois PATH); `Aria2RPC(url, secret, transport=None)` com `call`, `add_uri`, `tell_status`, `get_files`, `pause`, `unpause`, `remove`, `remove_result`, `change_option`, `version`, `shutdown`; `Aria2Process(exe, dl_dir)`: `async start() -> Aria2RPC` (porta livre, `--rpc-secret` aleatório, `--pause-metadata=true`, `--bt-save-metadata=true`, `--seed-time=0`, `CREATE_NO_WINDOW`), `async stop()`.
- [ ] Testes contra servidor HTTP JSON-RPC mock local (addUri, tellStatus, pause/unpause, remove, select-file).

### Task 4: DownloadManager + pipeline
**Files:** Create `hub/downloaders/pipeline.py`; Modify `hub/db.py` (tabela `downloads` + `dl_*`), `hub/config.py` (`downloads: {dir, pretranslate}`).
- `DownloadManager(db, rpc_provider, finisher, interval=1.0)`: `add(...)`, `action(id, "pause"|"resume"|"cancel")`, `select(id, indexes)`, `remove(id)`, `clear()`, `refresh()`, `ensure_loop()`, `close()`. Estados: `metadata → (choose) → downloading → registering → translating → ready|downloaded`; `paused`, `error`, `canceled`, `interrupted`.
- `finisher(row, paths) -> status` vem do server: registra arquivos (`file_upsert` + `set_match(locked)`), pré-traduz faixa texto via mesma função das cues.
- [ ] Teste: `.mkv` sintético + mock RPC → `ready`, arquivo vinculado ao `anilist_id`, cache de cues traduzido.

### Task 5: Rotas e UI
**Files:** Modify `hub/server.py`, `web/index.html`, `web/styles.css`, `web/app.js`; Create `web/downloads.js`.
- Rotas: `GET/POST /api/providers`, `PATCH/DELETE /api/providers/{id}`, `POST /api/providers/{id}/test`, `GET /api/media/{id}/sources`, `GET/POST /api/downloads`, `POST /api/downloads/{id}/{pause|resume|cancel|select}`, `DELETE /api/downloads/{id}`, `POST /api/downloads/clear`, `/api/downloaders` com status do aria2c.
- UI: abas Downloads (badge) e Provedores; seção “Buscar episódios” na obra; painel Downloads em Configurações; botões “Estudar”.
- [ ] `node --check`, suíte completa, navegador sem erros de console/CSP.

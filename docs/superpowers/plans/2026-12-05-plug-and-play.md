# Aiyori Hub “pegar e usar” — Plano

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** instalar e começar a baixar/estudar sem configurar nada: aria2c no instalador, `data/downloads` como pasta padrão, catálogo de provedores em 1 clique, formulário sem JSON, links para os sites e guia de primeiros passos.

**Architecture:** presets de sites vivem só em `hub/providers/catalog.json` (dados); drivers continuam genéricos. Registro ganha detecção de driver, `{query}` automático, `site_url` derivado e importação por URL (mesma proteção anti-SSRF do `fetch`). UI em `web/downloads.js` + card em `web/app.js`.

**Tech Stack:** FastAPI, httpx, JS puro.

**Spec:** pedido do usuário nesta sessão (plug-and-play).

## Global Constraints
- Só editar em `AiyoriHub`; nunca `..\TradutorAnime`.
- Domínios de sites só em `hub/providers/catalog.json`; nada nos drivers/testes.
- CSP intacto; links externos com `target="_blank" rel="noopener noreferrer"`; anti-SSRF ativo; `CREATE_NO_WINDOW`.

## Review Focus
- Ativar o mesmo item do catálogo duas vezes → um perfil só (reativa, não duplica).
- Preset Torznab (`requires_setup`) → não instala direto; abre o formulário pré-preenchido.
- `import-url` apontando para 127.0.0.1/rede privada ou resposta não-JSON → 400 com mensagem clara.
- Usuário que já tem pastas na biblioteca → `data/downloads` não é imposta; quem removeu a pasta padrão não a vê voltar.
- Instalador offline → aviso amigável, instalação do Hub conclui.

---

### Task 1: Instalação e pasta padrão
- `1_Instalar.bat`: instala aria2c por padrão; `/sem-aria2` pula; falha só avisa. `tools/instalar_aria2.py`: erros de rede viram mensagem, código 1.
- `config.DEFAULTS["library"] = {"paths": [], "default_added": False}`; `ensure_default_library() -> list[str]` (chamada no `create_app`): sem pastas e `default_added` falso → cria `data/downloads`, salva como pasta e marca `default_added`.
- [ ] Teste `test_default_library_folder`.

### Task 2: Catálogo, formulário, import-url, site_url
- `catalog.json`: `[{id, name, description, driver, url, site_url, tags, requires_setup, filter_local?, local?}]`.
- `registry`: `load_catalog() -> list[dict]`, `detect_driver(url) -> str`, `fill_query(url) -> str` (`q=` vazio → `q={query}`), `site_url_for(profile) -> str`; `validate_profile` aceita `site_url` (http/https) e `filter_local`; `save()` sem `driver` detecta, sem `id` gera slug único; torznab em loopback → `local: true`; `public()` inclui `site_url`.
- `ProviderRegistry.install(cid) -> (perfil, criado)`; `async fetch_profiles(url) -> list[dict]` (via `BaseProvider.fetch`).
- `RssXmlDriver`: `filter_local` → não envia busca, filtra itens por todos os termos.
- Rotas: `GET /api/providers/catalog`, `POST /api/providers/catalog/{id}/install`, `POST /api/providers/import-url`.
- [ ] Testes: catálogo + instalar 2× sem duplicar, preset torznab 400; detecção/`{query}`/`site_url`; import-url ok, SSRF e não-JSON; `filter_local`.

### Task 3: UI
- Provedores: Catálogo (Ativar / Ativado ✓ / Configurar, Abrir site ↗), Seus provedores (+ Abrir site ↗), formulário (Nome, URL, Chave API só p/ Torznab), Importar por URL, `.json`, `<details>` “Modo avançado (JSON)”.
- Busca: “Ver no site ↗” quando o item tem página http(s).
- Biblioteca: card “Primeiros passos” enquanto não houver provedor ativo e não dispensado (`localStorage['aiyori-hub-onboarding']`).
- Downloads: refresh in-place (já feito: cards só recriados quando muda status/erro/arquivo).
- [ ] `node --check`, suíte, navegador sem erros/CSP.

"""Motor próprio do Hub: tradução de falas e explicação via planos gratuitos de LLM (httpx puro).

Provedores: Gemini (API nativa), Groq, OpenRouter (somente modelos `:free`) e xAI (compatíveis com OpenAI).
A chave vem do usuário, vai só no cabeçalho e nunca aparece em mensagens de erro.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from collections import OrderedDict
from urllib.parse import urlsplit

import httpx
from .httpclient import async_client

BATCH = 50            # falas por chamada (alinhamento por id)
MAX_FAILURES = 20     # respostas ruins toleradas por lote antes de desistir (poupa a cota gratuita)
CONTEXT = 6           # falas anteriores enviadas como contexto
MEMO_MAX = 200        # lotes concluídos guardados para retomar após erro (limite de taxa)
USER_AGENT = "AiyoriHub/1.0"
DEFAULT_LOCAL_AI_URL = "http://127.0.0.1:11434/v1"
LOCAL_TIMEOUT = 180.0
NEXT_MODEL_STATUS = {404, 408, 429, 500, 502, 503, 504}

PROVIDERS: dict[str, dict] = {
    "gemini": {"label": "Gemini", "base": "https://generativelanguage.googleapis.com/v1beta",
               "model": "gemini-3.5-flash-lite",
               "fallbacks": ["gemini-flash-lite-latest", "gemini-3.1-flash-lite", "gemini-3.5-flash"]},
    "groq": {"label": "Groq", "base": "https://api.groq.com/openai/v1", "model": "openai/gpt-oss-120b",
             "fallbacks": ["openai/gpt-oss-20b", "qwen/qwen3.8-27b"]},
    "openrouter": {"label": "OpenRouter (:free)", "base": "https://openrouter.ai/api/v1",
                   "model": "meta-llama/llama-3.3-70b-instruct:free", "fallbacks": []},
    "xai": {"label": "xAI", "base": "https://api.x.ai/v1", "model": "grok-3-mini", "fallbacks": []},
    "local": {"label": "IA Local", "base": DEFAULT_LOCAL_AI_URL, "model": "", "fallbacks": []},
}

LANG_NAMES = {"pt-BR": "português do Brasil", "en": "inglês", "es": "espanhol", "ja": "japonês",
              "fr": "francês", "de": "alemão", "it": "italiano", "ko": "coreano",
              "zh-CN": "chinês simplificado", "ru": "russo"}

TRANSLATE_PROMPT = """Você é um tradutor profissional de legendas. Traduza cada fala de {src} para {tgt}.
Regras:
- Tradução natural e fiel, sem censura, mantendo o registro do original.
- Não junte, não divida e não omita falas: cada id de entrada tem exatamente um item na saída.
- Preserve nomes próprios; use honoríficos somente se existirem no original.
- "contexto_anterior" serve só de referência: não o traduza.
- Se houver "glossario" (termo original → tradução), use exatamente essas traduções.
Responda somente com um array JSON: [{{"id":1,"texto":"..."}}]"""

EXPLAIN_PROMPT = """Você é um professor de idiomas. Explique a palavra ou expressão no contexto da frase.
Idioma estudado: {src}. Escreva as explicações em {tgt}.
Responda somente com um objeto JSON com os campos de texto:
"traducao" (sentido neste contexto), "pronunciation" (leitura/pronúncia), "literal" (sentido literal),
"funcional" (como e quando se usa), "exemplo" (frase curta em {src}), "exemplo_traducao"."""


class EngineError(RuntimeError):
    def __init__(self, message: str, status: int = 0, split: bool = False):
        super().__init__(message)
        self.status = status
        self.split = split      # True: vale subdividir o lote (bloqueio, desalinhamento, resposta ilegível)


def normalize_local_url(raw: str) -> str:
    """Valida e normaliza a URL base da IA local (http/https, sem credenciais, query ou barra final)."""
    url = str(raw or "").strip()
    if not url or len(url) > 300 or any(c.isspace() for c in url):
        return ""
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return ""
    try:
        _ = parsed.port
    except ValueError:
        return ""
    path = (parsed.path or "").rstrip("/")
    if path.lower().endswith("/chat/completions"):
        path = path[:-len("/chat/completions")].rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def _extract_model_ids(payload) -> list[str]:
    items = []
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            items = payload["data"]
        elif isinstance(payload.get("models"), list):
            items = payload["models"]
    elif isinstance(payload, list):
        items = payload
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        raw = item if isinstance(item, str) else (
            item.get("id") or item.get("name") or item.get("model") if isinstance(item, dict) else ""
        )
        name = str(raw or "").strip()
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    return out


async def list_local_models(
    base_url: str,
    api_key: str = "",
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = 10.0,
) -> dict:
    """Consulta modelos em endpoint OpenAI-compatible (/models) com fallback para Ollama (/api/tags)."""
    norm = normalize_local_url(base_url)
    if not norm:
        return {
            "ok": False,
            "models": [],
            "latency_ms": 0,
            "error": "URL da IA local inválida (use http:// ou https://).",
        }
    key = (api_key or "").strip()
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    t0 = time.perf_counter()

    def elapsed() -> int:
        return int(round((time.perf_counter() - t0) * 1000))

    async with async_client(
        transport=transport,
        timeout=httpx.Timeout(timeout, connect=5.0),
        follow_redirects=False,
    ) as client:
        try:
            r = await client.get(f"{norm}/models", headers=headers)
        except httpx.HTTPError as e:
            return {
                "ok": False,
                "models": [],
                "latency_ms": elapsed(),
                "error": f"Servidor local inacessível ({e.__class__.__name__}).",
            }
        if 200 <= r.status_code < 300:
            try:
                data = r.json()
            except ValueError:
                data = None
            models = _extract_model_ids(data)
            if (isinstance(data, dict) and isinstance(data.get("data"), list)) or models:
                return {"ok": True, "models": models, "latency_ms": elapsed(), "error": ""}
        if r.status_code in (401, 403):
            return {
                "ok": False,
                "models": [],
                "latency_ms": elapsed(),
                "error": f"Autenticação recusada pelo servidor local (HTTP {r.status_code}).",
            }

        if norm.lower().endswith("/v1"):
            ollama_root = norm[:-3]
        else:
            parsed = urlsplit(norm)
            ollama_root = f"{parsed.scheme}://{parsed.netloc}"
        try:
            r2 = await client.get(f"{ollama_root}/api/tags", headers=headers)
        except httpx.HTTPError as e:
            return {
                "ok": False,
                "models": [],
                "latency_ms": elapsed(),
                "error": f"Servidor local inacessível ({e.__class__.__name__}).",
            }
        if 200 <= r2.status_code < 300:
            try:
                data2 = r2.json()
            except ValueError:
                data2 = None
            if isinstance(data2, dict) and isinstance(data2.get("models"), list):
                models = _extract_model_ids(data2)
                return {"ok": True, "models": models, "latency_ms": elapsed(), "error": ""}
        return {
            "ok": False,
            "models": [],
            "latency_ms": elapsed(),
            "error": f"Servidor local respondeu HTTP {r.status_code} em /models e HTTP {r2.status_code} em /api/tags.",
        }


def default_model(provider: str) -> str:
    return (PROVIDERS.get(provider) or {}).get("model", "")


def valid_model(provider: str, model: str) -> bool:
    if not model:
        return True
    if ".." in model:
        return False
    if provider == "local":
        return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,159}", model))
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}", model):
        return False
    return provider != "openrouter" or model.endswith(":free")


def _lang(code: str) -> str:
    return LANG_NAMES.get(code) or LANG_NAMES.get((code or "").split("-")[0]) or code or "idioma original"


def _strip_fences(text: str) -> str:
    return re.sub(r"```(?:json)?", "", text or "", flags=re.I).strip()


def _json_between(text: str, opening: str, closing: str):
    text = _strip_fences(text)
    i, j = text.find(opening), text.rfind(closing)
    if i < 0 or j <= i:
        return None
    try:
        return json.loads(text[i:j + 1])
    except ValueError:
        return None


def parse_aligned(text: str, n: int) -> list[str]:
    """Exige exatamente os ids 1..n, sem repetição; senão o lote é considerado desalinhado."""
    data = _json_between(text, "[", "]")
    got: dict[int, str] = {}
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                i = int(item.get("id"))
            except (TypeError, ValueError):
                continue
            value = str(item.get("texto") or item.get("text") or item.get("traducao") or "").strip()
            if i in got or not 1 <= i <= n or not value:
                got = {}
                break
            got[i] = value
    if len(got) != n:
        raise EngineError("tradução desalinhada (quantidade de falas diferente)", split=True)
    return [got[i] for i in range(1, n + 1)]


class StandaloneEngine:
    def __init__(self, provider: str, api_key: str, model: str = "",
                 transport: httpx.AsyncBaseTransport | None = None, memo: OrderedDict | None = None,
                 timeout: float | None = None, retry_delay: float = 1.5, base_url: str = ""):
        self.provider = provider if provider in PROVIDERS else "gemini"
        self.api_key = (api_key or "").strip()
        self.model = (model or "").strip()
        self.base_url = normalize_local_url(base_url) if self.provider == "local" else ""
        self._transport = transport
        self._memo = memo if memo is not None else OrderedDict()
        self._timeout = float(timeout) if timeout is not None else (LOCAL_TIMEOUT if self.provider == "local" else 90.0)
        self._retry_delay = retry_delay

    @property
    def ready(self) -> bool:
        if self.provider == "local":
            return bool(self.base_url and self.model)
        return bool(self.api_key)

    @property
    def is_ready(self) -> bool:
        return self.ready

    @property
    def model_name(self) -> str:
        return self.model or default_model(self.provider)

    @property
    def label(self) -> str:
        name = PROVIDERS[self.provider]["label"]
        return f"{name} · {self.model_name}" if self.model_name else name

    def _require_key(self) -> None:
        if not self.ready:
            if self.provider == "local":
                raise EngineError("IA local incompleta: informe a URL e o modelo em Configurações.")
            raise EngineError("Motor do Hub sem chave: adicione uma chave gratuita em Configurações.")

    # ---- transporte ---------------------------------------------------
    def _request(self, model: str, system: str, user: str, max_tokens: int) -> tuple[str, dict, dict]:
        base = self.base_url if self.provider == "local" else PROVIDERS[self.provider]["base"]
        headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT}
        if self.provider == "gemini":
            headers["x-goog-api-key"] = self.api_key
            body = {"systemInstruction": {"parts": [{"text": system}]},
                    "contents": [{"role": "user", "parts": [{"text": user}]}],
                    "generationConfig": {"temperature": 0.3, "maxOutputTokens": max_tokens,
                                         "responseMimeType": "application/json"}}
            return f"{base}/models/{model}:generateContent", headers, body
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if self.provider == "openrouter":
            headers["X-Title"] = "Aiyori Hub"
        body = {"model": model, "temperature": 0.3, "stream": False, "max_tokens": max_tokens,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        return f"{base}/chat/completions", headers, body

    def _content(self, data: dict) -> str:
        try:
            if self.provider == "gemini":
                cand = data["candidates"][0]
                text = "".join(p.get("text", "") for p in cand["content"]["parts"] if not p.get("thought"))
            else:
                text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError, AttributeError):
            text = ""
        if not text:
            raise EngineError("o provedor devolveu resposta vazia ou bloqueada", split=True)
        return str(text)

    def _error(self, r: httpx.Response) -> EngineError:
        name = PROVIDERS[self.provider]["label"]
        if r.status_code in (401, 403):
            return EngineError(f"{name}: chave de API recusada (HTTP {r.status_code}).", r.status_code)
        if r.status_code == 429:
            return EngineError(f"{name}: limite do plano gratuito atingido; tente novamente em instantes.", 429)
        try:
            err = r.json().get("error")
            detail = err.get("message") if isinstance(err, dict) else err
        except (ValueError, AttributeError):
            detail = r.text
        detail = str(detail or "")
        if self.api_key:
            detail = detail.replace(self.api_key, "***")
        detail = detail[:200]
        return EngineError(f"{name}: HTTP {r.status_code} {detail}".strip(), r.status_code)

    async def _chat(self, system: str, user: str, max_tokens: int) -> tuple[str, str]:
        """(texto, modelo). Reenvia uma vez em falha de rede/429 curto e troca de modelo quando faz sentido."""
        self._require_key()
        models = [self.model_name] + [m for m in PROVIDERS[self.provider]["fallbacks"] if m != self.model_name]
        last = EngineError("provedor indisponível")
        async with async_client(transport=self._transport,
                                timeout=httpx.Timeout(self._timeout, connect=8.0),
                                follow_redirects=False) as client:
            for model in models:
                url, headers, body = self._request(model, system, user, max_tokens)
                for attempt in (0, 1):
                    try:
                        r = await client.post(url, headers=headers, json=body)
                    except httpx.HTTPError as e:
                        last = EngineError(f"{PROVIDERS[self.provider]['label']} inacessível "
                                           f"({e.__class__.__name__})")
                        if attempt == 0:
                            await asyncio.sleep(self._retry_delay)
                            continue
                        raise last from e
                    if r.status_code == 429 and attempt == 0:
                        try:
                            wait = float(r.headers.get("retry-after", ""))
                        except ValueError:
                            wait = -1.0
                        if 0 <= wait <= 8:
                            await asyncio.sleep(wait)
                            continue
                    if r.status_code >= 400:
                        last = self._error(r)
                        if r.status_code in NEXT_MODEL_STATUS:
                            break
                        raise last
                    try:
                        data = r.json()
                    except ValueError as e:
                        raise EngineError("resposta inválida do provedor", split=True) from e
                    return self._content(data), model
        raise last

    # ---- tradução -----------------------------------------------------
    async def _batch(self, texts: list[str], context: list[str], source: str, target: str,
                     budget: list[int], glossary: list[tuple[str, str]] | None = None) -> list[str]:
        # compacto: só os termos que aparecem neste lote vão para o prompt
        joined = "\n".join(texts).casefold()
        terms = {s: t for s, t in (glossary or []) if s and s.casefold() in joined}
        key = (self.provider, self.base_url, self.model, source, target, tuple(texts), tuple(sorted(terms.items())))
        if key in self._memo:
            return list(self._memo[key])
        system = TRANSLATE_PROMPT.format(src=_lang(source), tgt=_lang(target))
        payload = {"idioma_origem": source, "idioma_destino": target, "contexto_anterior": context}
        if terms:
            payload["glossario"] = terms
        user = json.dumps({**payload, "total_de_falas": len(texts),
                           "falas": [{"id": i, "texto": t} for i, t in enumerate(texts, 1)]}, ensure_ascii=False)
        if budget[0] <= 0:
            return [""] * len(texts)
        try:
            raw, _ = await self._chat(system, user, min(8192, 1500 + 60 * len(texts)))
            out = parse_aligned(raw, len(texts))
        except EngineError as e:
            if not e.split:
                raise
            budget[0] -= 1
            if len(texts) == 1:
                return [""] * len(texts)
            mid = len(texts) // 2
            left = await self._batch(texts[:mid], context, source, target, budget, glossary)
            right = await self._batch(texts[mid:], (context + texts[:mid])[-CONTEXT:], source, target, budget,
                                      glossary)
            return left + right
        self._memo[key] = tuple(out)      # só respostas alinhadas entram no memo
        while len(self._memo) > MEMO_MAX:
            self._memo.popitem(last=False)
        return out

    async def translate_batch(self, texts: list[str], context: list[str], source: str, target: str,
                              glossary: list[tuple[str, str]] | None = None) -> list[str]:
        """Um lote (até `BATCH` falas) com orçamento de falhas próprio; "" nas falas não entregues."""
        self._require_key()
        return await self._batch(texts, context, source, target, [MAX_FAILURES], glossary)

    async def translate(self, texts: list[str], source: str, target: str,
                        glossary: list[tuple[str, str]] | None = None) -> list[str]:
        """Uma tradução por fala, na mesma ordem; "" nas falas que o provedor não conseguiu entregar.

        `glossary`: pares (termo original, tradução) da obra, aplicados de forma consistente."""
        self._require_key()
        out = [""] * len(texts)
        todo = [i for i, t in enumerate(texts) if str(t).strip()]
        for start in range(0, len(todo), BATCH):
            idx = todo[start:start + BATCH]
            context = [texts[i] for i in todo[max(0, start - CONTEXT):start]]
            part = await self.translate_batch([texts[i] for i in idx], context, source, target, glossary)
            if start == 0 and not any(part):
                raise EngineError("o provedor não devolveu uma tradução utilizável; tente outro modelo.")
            for i, value in zip(idx, part):
                out[i] = value
        return out

    # ---- explicação ---------------------------------------------------
    async def explain(self, word: str, sentence: str = "", translation: str = "", source: str = "en",
                      target: str = "pt-BR") -> dict:
        system = EXPLAIN_PROMPT.format(src=_lang(source), tgt=_lang(target))
        user = json.dumps({"palavra_ou_expressao": word, "frase_original": sentence,
                           "traducao_da_frase": translation}, ensure_ascii=False)
        raw, model = await self._chat(system, user, 900)
        data = _json_between(raw, "{", "}")
        if not isinstance(data, dict):
            raise EngineError("explicação em formato inesperado; tente novamente.")
        keys = ("traducao", "literal", "funcional", "exemplo", "exemplo_traducao")
        out = {k: str(data.get(k) or "").strip() for k in keys}
        out["pronunciation"] = str(data.get("pronunciation") or data.get("pronuncia") or "").strip()
        out["traducao"] = out["traducao"] or out["funcional"]
        if not out["traducao"]:
            raise EngineError("o provedor não explicou o termo; tente novamente.")
        out["nota"] = out["funcional"]
        out["engine"] = f"{PROVIDERS[self.provider]['label']} · {model}"
        return out

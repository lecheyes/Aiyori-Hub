"""Sincronização bidirecional opcional com o AniList (OAuth Implicit/PIN, GraphQL e fila offline).

Segurança:
- Nenhum `client_secret` é embutido ou armazenado.
- O access token fica apenas em `app_settings` (`anilist_token`), fora de `_DIAG_TABLES`,
  excluído de backups ZIP sem `include_keys=1`, redigido em diagnósticos e nunca emitido em
  `/api/config`, `/api/anilist/status` ou `/ws/remote`.
- Toda requisição GraphQL valida o endpoint via `check_url` (anti-SSRF) e desativa redirects.
"""
from __future__ import annotations

import logging
import re
import time

import httpx

from . import __version__
from .db import Database
from .httpclient import async_client
from .imghosts import safe_img
from .providers.base import check_url

log = logging.getLogger("aiyori.anilist_sync")

ENDPOINT = "https://graphql.anilist.co"
OAUTH_DEV_URL = "https://anilist.co/settings/developer"
OAUTH_AUTHORIZE_BASE = "https://anilist.co/api/v2/oauth/authorize"
VALID_STATUSES = ("CURRENT", "PLANNING", "COMPLETED", "PAUSED", "DROPPED", "REPEATING")
AUTO_SYNC_THRESHOLD = 0.85
BASE_BACKOFF_SECONDS = 30.0
MAX_BACKOFF_SECONDS = 3600.0
CLIENT_ID_RX = re.compile(r"^\d{1,12}$")

KEY_TOKEN = "anilist_token"
KEY_CLIENT_ID = "anilist_client_id"
KEY_USER = "anilist_user"
KEY_AUTO_SYNC = "anilist_auto_sync"
KEY_ALLOW_DOWNGRADE = "anilist_allow_downgrade"
KEY_TOKEN_EXPIRED = "anilist_token_expired"
KEY_LAST_SYNC = "anilist_last_sync_at"

Q_VIEWER = """query {
  Viewer {
    id
    name
    avatar { medium large }
  }
}"""

Q_COLLECTION = """query ($userId: Int) {
  MediaListCollection(userId: $userId, type: ANIME) {
    lists {
      entries {
        mediaId
        status
        progress
        score(format: POINT_100)
        updatedAt
        media {
          id
          episodes
          title { romaji english native }
          coverImage { large medium }
        }
      }
    }
  }
}"""

M_SAVE_ENTRY = """mutation ($mediaId: Int, $progress: Int, $status: MediaListStatus, $scoreRaw: Int) {
  SaveMediaListEntry(mediaId: $mediaId, progress: $progress, status: $status, scoreRaw: $scoreRaw) {
    id
    mediaId
    status
    progress
    score(format: POINT_100)
    updatedAt
    media {
      id
      episodes
      title { romaji english native }
      coverImage { large medium }
    }
  }
}"""


class AniListSyncError(RuntimeError):
    pass


class AniListAuthError(AniListSyncError):
    pass


class AniListRateLimitError(AniListSyncError):
    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


def _redact_token(text: str, token: str) -> str:
    out = str(text or "")
    tok = (token or "").strip()
    if tok and len(tok) >= 4:
        out = out.replace(tok, "<REDACTED>")
    return out


def _pick_title(media: dict | None) -> str:
    t = (media or {}).get("title") or {}
    return str(t.get("english") or t.get("romaji") or t.get("native") or "")


def _pick_cover(media: dict | None) -> str:
    c = (media or {}).get("coverImage") or {}
    raw = c.get("large") or c.get("medium") or ""
    return safe_img(raw) or ""


def _parse_retry_after(header_val: str | None) -> float | None:
    if not header_val:
        return None
    raw = str(header_val).strip()
    try:
        secs = float(raw)
        return max(1.0, min(MAX_BACKOFF_SECONDS, secs)) if secs > 0 else None
    except ValueError:
        return None


def oauth_authorize_url(client_id: str) -> str:
    cid = str(client_id or "").strip()
    if cid and CLIENT_ID_RX.fullmatch(cid):
        return f"{OAUTH_AUTHORIZE_BASE}?client_id={cid}&response_type=token"
    return OAUTH_DEV_URL


def _is_auth_gql_error(errors: list) -> bool:
    for err in errors:
        if not isinstance(err, dict):
            continue
        if int(err.get("status") or 0) == 401:
            return True
        msg = str(err.get("message") or "").lower()
        if "invalid token" in msg or "unauthenticated" in msg or "unauthorized" in msg:
            return True
    return False


class AniListSyncService:
    def __init__(self, db: Database, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 10.0):
        self.db = db
        self._transport = transport
        self._timeout = timeout

    def _headers(self, token: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {token}",
            "User-Agent": f"AiyoriHub/{__version__}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    async def _graphql(self, token: str, query: str, variables: dict | None = None) -> dict:
        tok = (token or "").strip()
        if not tok:
            raise AniListAuthError("token ausente")
        try:
            check_url(ENDPOINT, allow_local=False, resolve=False)
        except Exception as e:
            raise AniListSyncError(f"endpoint bloqueado: {e}") from e

        payload = {"query": query, "variables": variables or {}}
        try:
            if self._transport is not None:
                async with httpx.AsyncClient(
                    transport=self._transport,
                    timeout=self._timeout,
                    follow_redirects=False,
                ) as client:
                    resp = await client.post(ENDPOINT, json=payload, headers=self._headers(tok))
            else:
                async with async_client() as client:
                    resp = await client.post(
                        ENDPOINT,
                        json=payload,
                        headers=self._headers(tok),
                        timeout=self._timeout,
                        follow_redirects=False,
                    )
        except httpx.HTTPError as e:
            raise AniListSyncError(_redact_token(f"falha de rede: {e.__class__.__name__}", tok)) from e

        if resp.status_code == 401:
            raise AniListAuthError("token do AniList expirado ou inválido")
        if resp.status_code == 429:
            retry_after = _parse_retry_after(resp.headers.get("retry-after"))
            raise AniListRateLimitError("limite de requisições do AniList atingido", retry_after=retry_after)
        if resp.status_code >= 500:
            raise AniListSyncError(f"erro do servidor AniList ({resp.status_code})")
        if resp.status_code >= 400:
            raise AniListSyncError(f"erro HTTP do AniList ({resp.status_code})")

        try:
            body = resp.json()
        except ValueError as e:
            raise AniListSyncError("resposta JSON inválida do AniList") from e

        if not isinstance(body, dict):
            raise AniListSyncError("resposta inesperada do AniList")
        errors = body.get("errors")
        if isinstance(errors, list) and errors:
            if _is_auth_gql_error(errors):
                raise AniListAuthError("token do AniList expirado ou inválido")
            first_msg = str(errors[0].get("message") or "erro GraphQL") if isinstance(errors[0], dict) else "erro GraphQL"
            raise AniListSyncError(_redact_token(first_msg[:200], tok))
        data = body.get("data")
        if not isinstance(data, dict):
            raise AniListSyncError("resposta sem campo data do AniList")
        return data

    async def fetch_viewer(self, token: str) -> dict:
        data = await self._graphql(token, Q_VIEWER)
        viewer = data.get("Viewer")
        if not isinstance(viewer, dict) or not viewer.get("id"):
            raise AniListAuthError("não foi possível validar o usuário no AniList")
        avatar = viewer.get("avatar") or {}
        avatar_url = safe_img(avatar.get("medium") or avatar.get("large") or "") or ""
        return {
            "id": int(viewer["id"]),
            "name": str(viewer.get("name") or ""),
            "avatar_url": avatar_url,
        }

    async def pull_media_list(self, token: str, user_id: int) -> int:
        data = await self._graphql(token, Q_COLLECTION, {"userId": int(user_id)})
        coll = data.get("MediaListCollection") or {}
        lists = coll.get("lists") or []
        by_id: dict[int, dict] = {}
        now = time.time()
        for lst in lists:
            for entry in (lst or {}).get("entries") or []:
                if not isinstance(entry, dict):
                    continue
                media = entry.get("media") or {}
                aid = int(entry.get("mediaId") or media.get("id") or 0)
                if aid <= 0:
                    continue
                status = str(entry.get("status") or "CURRENT").upper()
                if status not in VALID_STATUSES:
                    status = "CURRENT"
                tot = media.get("episodes")
                updated = float(entry.get("updatedAt") or now)
                candidate = {
                    "anilist_id": aid,
                    "status": status,
                    "progress": max(0, int(entry.get("progress") or 0)),
                    "score": float(entry.get("score") or 0),
                    "total_episodes": int(tot) if tot is not None else None,
                    "title": _pick_title(media),
                    "cover": _pick_cover(media),
                    "updated_at": updated,
                }
                prev = by_id.get(aid)
                if not prev or candidate["updated_at"] >= prev["updated_at"]:
                    by_id[aid] = candidate
        count = self.db.anilist_list_replace_preserving_pending(list(by_id.values()))
        self.db.setting_set(KEY_LAST_SYNC, now)
        return count

    async def push_entry(
        self,
        token: str,
        anilist_id: int,
        *,
        progress: int | None = None,
        status: str | None = None,
        score: int | None = None,
    ) -> dict:
        variables: dict = {"mediaId": int(anilist_id)}
        if progress is not None:
            variables["progress"] = max(0, int(progress))
        if status is not None:
            st = str(status).upper()
            if st not in VALID_STATUSES:
                raise AniListSyncError(f"status inválido: {status}")
            variables["status"] = st
        if score is not None:
            variables["scoreRaw"] = max(0, min(100, int(score)))

        data = await self._graphql(token, M_SAVE_ENTRY, variables)
        saved = data.get("SaveMediaListEntry")
        if not isinstance(saved, dict):
            raise AniListSyncError("SaveMediaListEntry não retornou dados")
        media = saved.get("media") or {}
        existing = self.db.anilist_list_get(int(anilist_id)) or {}
        tot = media.get("episodes") if media.get("episodes") is not None else existing.get("total_episodes")
        return self.db.anilist_list_upsert(
            int(saved.get("mediaId") or anilist_id),
            str(saved.get("status") or variables.get("status") or existing.get("status") or "CURRENT"),
            int(saved.get("progress") if saved.get("progress") is not None else (variables.get("progress") or existing.get("progress") or 0)),
            float(saved.get("score") if saved.get("score") is not None else (variables.get("scoreRaw") or existing.get("score") or 0)),
            int(tot) if tot is not None else None,
            _pick_title(media) or existing.get("title") or "",
            _pick_cover(media) or existing.get("cover") or "",
            float(saved.get("updatedAt") or time.time()),
        )

    def _get_token(self) -> str:
        return str(self.db.setting_get(KEY_TOKEN, "") or "").strip()

    def status(self) -> dict:
        token = self._get_token()
        client_id = str(self.db.setting_get(KEY_CLIENT_ID, "") or "").strip()
        user = self.db.setting_get(KEY_USER, None)
        if not isinstance(user, dict):
            user = None
        auto_sync = bool(self.db.setting_get(KEY_AUTO_SYNC, True))
        allow_downgrade = bool(self.db.setting_get(KEY_ALLOW_DOWNGRADE, False))
        expired = bool(self.db.setting_get(KEY_TOKEN_EXPIRED, False))
        last_sync_at = self.db.setting_get(KEY_LAST_SYNC, None)
        return {
            "connected": bool(token and user and user.get("id")),
            "token_expired": expired if token else False,
            "user": user if token else None,
            "client_id": client_id,
            "auto_sync": auto_sync,
            "allow_downgrade": allow_downgrade,
            "list_count": len(self.db.anilist_list_all()),
            "pending_count": self.db.anilist_queue_count(),
            "last_sync_at": float(last_sync_at) if last_sync_at else None,
            "oauth_url": oauth_authorize_url(client_id),
        }

    async def connect(
        self,
        token: str,
        client_id: str | None = None,
        auto_sync: bool | None = None,
        allow_downgrade: bool | None = None,
    ) -> dict:
        tok = str(token or "").strip()
        if not tok:
            raise AniListSyncError("cole o token de acesso do AniList")
        cid = str(client_id if client_id is not None else (self.db.setting_get(KEY_CLIENT_ID, "") or "")).strip()
        if cid and not CLIENT_ID_RX.fullmatch(cid):
            raise AniListSyncError("Client ID inválido (use apenas dígitos)")

        viewer = await self.fetch_viewer(tok)
        self.db.setting_set(KEY_TOKEN, tok)
        self.db.setting_set(KEY_CLIENT_ID, cid)
        self.db.setting_set(KEY_USER, viewer)
        self.db.setting_set(KEY_TOKEN_EXPIRED, False)
        if auto_sync is not None:
            self.db.setting_set(KEY_AUTO_SYNC, bool(auto_sync))
        elif self.db.setting_get(KEY_AUTO_SYNC, None) is None:
            self.db.setting_set(KEY_AUTO_SYNC, True)
        if allow_downgrade is not None:
            self.db.setting_set(KEY_ALLOW_DOWNGRADE, bool(allow_downgrade))
        elif self.db.setting_get(KEY_ALLOW_DOWNGRADE, None) is None:
            self.db.setting_set(KEY_ALLOW_DOWNGRADE, False)

        flush_res = await self.flush_queue(force=True)
        if not flush_res.get("token_expired"):
            try:
                await self.pull_media_list(tok, viewer["id"])
            except AniListAuthError:
                self.db.setting_set(KEY_TOKEN_EXPIRED, True)
            except AniListSyncError as e:
                log.debug("anilist initial pull skipped: %s", _redact_token(str(e), tok))
        return self.status()

    def disconnect(self, clear_cache: bool = False) -> dict:
        self.db.setting_delete(KEY_TOKEN)
        self.db.setting_delete(KEY_USER)
        self.db.setting_delete(KEY_TOKEN_EXPIRED)
        if clear_cache:
            self.db.anilist_list_clear()
            self.db.anilist_queue_clear()
            self.db.setting_delete(KEY_LAST_SYNC)
        return self.status()

    def update_settings(
        self,
        *,
        auto_sync: bool | None = None,
        allow_downgrade: bool | None = None,
        client_id: str | None = None,
    ) -> dict:
        if client_id is not None:
            cid = str(client_id).strip()
            if cid and not CLIENT_ID_RX.fullmatch(cid):
                raise AniListSyncError("Client ID inválido (use apenas dígitos)")
            self.db.setting_set(KEY_CLIENT_ID, cid)
        if auto_sync is not None:
            self.db.setting_set(KEY_AUTO_SYNC, bool(auto_sync))
        if allow_downgrade is not None:
            self.db.setting_set(KEY_ALLOW_DOWNGRADE, bool(allow_downgrade))
        return self.status()

    async def _try_push_item(self, token: str, item: dict) -> tuple[bool, bool, str]:
        """Retorna (ok, token_expired, err_msg)."""
        aid = int(item["anilist_id"])
        payload = item.get("payload") or {}
        attempts = int(item.get("attempts") or 0) + 1
        try:
            await self.push_entry(
                token,
                aid,
                progress=payload.get("progress"),
                status=payload.get("status"),
                score=payload.get("score"),
            )
            self.db.anilist_queue_remove(aid)
            self.db.setting_set(KEY_TOKEN_EXPIRED, False)
            return True, False, ""
        except AniListAuthError:
            self.db.setting_set(KEY_TOKEN_EXPIRED, True)
            self.db.anilist_queue_mark_retry(aid, attempts, time.time() + MAX_BACKOFF_SECONDS, "token_expired")
            return False, True, "token_expired"
        except AniListRateLimitError as e:
            delay = e.retry_after if e.retry_after else min(MAX_BACKOFF_SECONDS, BASE_BACKOFF_SECONDS * (2 ** min(attempts - 1, 8)))
            msg = _redact_token(str(e), token)
            self.db.anilist_queue_mark_retry(aid, attempts, time.time() + delay, msg)
            return False, False, msg
        except AniListSyncError as e:
            delay = min(MAX_BACKOFF_SECONDS, BASE_BACKOFF_SECONDS * (2 ** min(attempts - 1, 8)))
            msg = _redact_token(str(e), token)
            self.db.anilist_queue_mark_retry(aid, attempts, time.time() + delay, msg)
            return False, False, msg

    async def flush_queue(self, force: bool = False) -> dict:
        token = self._get_token()
        if not token:
            return {"flushed": 0, "failed": 0, "pending": self.db.anilist_queue_count(), "token_expired": False}
        items = self.db.anilist_queue_all() if force else self.db.anilist_queue_due()
        flushed = 0
        failed = 0
        token_expired = False
        for item in items:
            ok, expired, _ = await self._try_push_item(token, item)
            if ok:
                flushed += 1
            else:
                failed += 1
                if expired:
                    token_expired = True
                    break
        return {
            "flushed": flushed,
            "failed": failed,
            "pending": self.db.anilist_queue_count(),
            "token_expired": token_expired,
        }

    async def sync_now(self) -> dict:
        token = self._get_token()
        user = self.db.setting_get(KEY_USER, None)
        if not token or not isinstance(user, dict) or not user.get("id"):
            raise AniListSyncError("conta do AniList não conectada")
        flush_res = await self.flush_queue(force=True)
        pulled = 0
        error = ""
        if flush_res.get("token_expired"):
            error = "token_expired"
        else:
            try:
                pulled = await self.pull_media_list(token, int(user["id"]))
            except AniListAuthError:
                self.db.setting_set(KEY_TOKEN_EXPIRED, True)
                error = "token_expired"
            except AniListSyncError as e:
                error = _redact_token(str(e), token)
        return {
            "ok": not error,
            "error": error,
            "pulled": pulled,
            "flushed": flush_res["flushed"],
            "failed": flush_res["failed"],
            "status": self.status(),
        }

    def list_payload(self) -> dict:
        entries = self.db.anilist_list_all()
        pending_map = {q["anilist_id"]: q for q in self.db.anilist_queue_all()}
        out = []
        for e in entries:
            q = pending_map.get(e["anilist_id"])
            out.append({
                **e,
                "pending": q is not None,
                "pending_error": q["last_error"] if q else "",
            })
        return {"items": out, "status": self.status()}

    def entry_payload(self, anilist_id: int) -> dict:
        aid = int(anilist_id)
        entry = self.db.anilist_list_get(aid)
        pending = self.db.anilist_queue_get(aid)
        st = self.status()
        return {
            "connected": st["connected"],
            "token_expired": st["token_expired"],
            "anilist_id": aid,
            "entry": entry,
            "pending": pending is not None,
            "pending_error": pending["last_error"] if pending else "",
        }

    async def update_entry_manual(
        self,
        anilist_id: int,
        *,
        progress: int | None = None,
        status: str | None = None,
        score: int | None = None,
    ) -> dict:
        aid = int(anilist_id)
        if aid <= 0:
            raise AniListSyncError("anilist_id inválido")
        token = self._get_token()
        if not token:
            raise AniListSyncError("conta do AniList não conectada")

        patch: dict = {}
        if progress is not None:
            patch["progress"] = max(0, int(progress))
        if status is not None:
            st = str(status).upper()
            if st not in VALID_STATUSES:
                raise AniListSyncError("status do AniList inválido")
            patch["status"] = st
        if score is not None:
            patch["score"] = max(0, min(100, int(score)))
        if not patch:
            raise AniListSyncError("nenhum campo para atualizar")

        existing = self.db.anilist_list_get(aid) or {}
        media = self.db.media_get(aid) or {}
        tot = existing.get("total_episodes") if existing.get("total_episodes") is not None else media.get("episodes")
        new_prog = patch.get("progress", existing.get("progress", 0))
        new_status = patch.get("status", existing.get("status") or "CURRENT")
        new_score = patch.get("score", existing.get("score", 0))

        self.db.anilist_list_upsert(
            aid,
            new_status,
            int(new_prog),
            float(new_score),
            int(tot) if tot is not None else None,
            existing.get("title") or _pick_title(media),
            existing.get("cover") or _pick_cover(media),
        )
        queued_item = self.db.anilist_queue_enqueue(aid, patch, allow_downgrade=True)
        ok, expired, err = await self._try_push_item(token, queued_item)
        return {
            "ok": True,
            "synced": ok,
            "queued": not ok,
            "token_expired": expired,
            "error": err,
            **self.entry_payload(aid),
        }

    async def handle_playback_progress(
        self,
        file_id: str,
        position: float,
        duration: float,
        *,
        stream_info: dict | None = None,
    ) -> dict:
        if not duration or duration <= 0 or (position / duration) < AUTO_SYNC_THRESHOLD:
            return {"triggered": False, "reason": "below_threshold"}

        # Isolamento absoluto do Modo Cinema
        if self.db.tmdb_link_get(file_id) or (stream_info and not stream_info.get("anime")):
            return {"triggered": False, "reason": "cinema_ignored"}

        token = self._get_token()
        if not token:
            return {"triggered": False, "reason": "not_connected"}
        if not bool(self.db.setting_get(KEY_AUTO_SYNC, True)):
            return {"triggered": False, "reason": "auto_sync_disabled"}

        anilist_id: int | None = None
        episode: int | None = None
        total_episodes: int | None = None
        media_title = ""
        media_cover = ""

        f = self.db.file_get(file_id)
        if f and f.get("media_id") and f.get("episode") is not None:
            anilist_id = int(f["media_id"])
            episode = int(f["episode"])
        elif stream_info and stream_info.get("anime") and stream_info.get("episode") is not None:
            anime = stream_info["anime"]
            if anime.get("anilist_id"):
                anilist_id = int(anime["anilist_id"])
                episode = int(stream_info["episode"])

        if not anilist_id or anilist_id <= 0 or episode is None or episode <= 0:
            return {"triggered": False, "reason": "not_linked"}

        media = self.db.media_get(anilist_id) or {}
        if media.get("episodes") is not None:
            total_episodes = int(media["episodes"])
        media_title = _pick_title(media)
        media_cover = _pick_cover(media)

        existing = self.db.anilist_list_get(anilist_id)
        pending = self.db.anilist_queue_get(anilist_id)
        if total_episodes is None and existing and existing.get("total_episodes") is not None:
            total_episodes = int(existing["total_episodes"])

        cur_progress = int(existing["progress"]) if existing else 0
        if pending and isinstance(pending["payload"].get("progress"), (int, float)):
            cur_progress = max(cur_progress, int(pending["payload"]["progress"]))

        allow_downgrade = bool(self.db.setting_get(KEY_ALLOW_DOWNGRADE, False))
        if not allow_downgrade and episode <= cur_progress:
            return {"triggered": False, "reason": "no_downgrade", "anilist_id": anilist_id, "progress": cur_progress}

        cur_status = str((pending["payload"].get("status") if pending else None) or (existing["status"] if existing else "") or "").upper()
        if cur_status == "REPEATING":
            new_status = "REPEATING"
        elif total_episodes and total_episodes > 0 and episode >= total_episodes:
            new_status = "COMPLETED"
        elif cur_status in ("", "PLANNING") and episode >= 1:
            new_status = "CURRENT"
        else:
            new_status = cur_status or "CURRENT"

        score_val = existing.get("score", 0) if existing else 0
        self.db.anilist_list_upsert(
            anilist_id,
            new_status,
            episode,
            float(score_val),
            total_episodes,
            (existing.get("title") if existing else "") or media_title,
            (existing.get("cover") if existing else "") or media_cover,
        )
        queued_item = self.db.anilist_queue_enqueue(
            anilist_id,
            {"progress": episode, "status": new_status},
            allow_downgrade=allow_downgrade,
        )
        ok, expired, err = await self._try_push_item(token, queued_item)
        return {
            "triggered": True,
            "synced": ok,
            "queued": not ok,
            "token_expired": expired,
            "error": err,
            "anilist_id": anilist_id,
            "progress": episode,
            "status": new_status,
        }

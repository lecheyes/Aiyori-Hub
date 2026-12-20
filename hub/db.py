"""SQLite (data/hub.db): cache AniList, obras, arquivos locais, progresso, cues e Caderno."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS anilist_cache (
    key TEXT PRIMARY KEY, data TEXT NOT NULL, fetched_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS media (
    id INTEGER PRIMARY KEY, title TEXT, data TEXT NOT NULL, updated_at REAL);
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY, path TEXT UNIQUE NOT NULL, size INTEGER, mtime REAL,
    parsed_title TEXT, episode INTEGER, season INTEGER, grp TEXT, resolution TEXT,
    media_id INTEGER, locked INTEGER DEFAULT 0, score REAL, scanned_at REAL);
CREATE INDEX IF NOT EXISTS files_media ON files(media_id);
CREATE TABLE IF NOT EXISTS progress (
    file_id TEXT PRIMARY KEY, media_id INTEGER, episode INTEGER,
    position REAL, duration REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS cues (
    file_id TEXT, track TEXT, target TEXT, data TEXT NOT NULL, created_at REAL,
    PRIMARY KEY (file_id, track, target));
CREATE TABLE IF NOT EXISTS vocab (
    id TEXT PRIMARY KEY, key TEXT UNIQUE NOT NULL, data TEXT NOT NULL,
    created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS downloads (
    id TEXT PRIMARY KEY, gid TEXT, anilist_id INTEGER, episode_number INTEGER, title TEXT,
    source_uri TEXT NOT NULL, dest_dir TEXT, status TEXT NOT NULL, progress REAL DEFAULT 0,
    speed_bps INTEGER DEFAULT 0, eta_seconds INTEGER, selected_files TEXT, file_path TEXT, error TEXT,
    mode TEXT, files TEXT, file_id TEXT, total_bytes INTEGER DEFAULT 0,
    created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS glossary (
    id INTEGER PRIMARY KEY AUTOINCREMENT, anilist_id INTEGER NOT NULL, source_term TEXT NOT NULL,
    target_term TEXT NOT NULL, note TEXT, category TEXT DEFAULT '', created_at REAL NOT NULL,
    UNIQUE (anilist_id, source_term COLLATE NOCASE));
CREATE TABLE IF NOT EXISTS sub_store (
    id INTEGER PRIMARY KEY AUTOINCREMENT, file_id TEXT NOT NULL, lang TEXT, source TEXT NOT NULL,
    label TEXT, data TEXT NOT NULL, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS sub_store_file ON sub_store(file_id);
CREATE TABLE IF NOT EXISTS sub_choice (
    file_id TEXT PRIMARY KEY, original TEXT, aux TEXT, audio INTEGER, updated_at REAL);
CREATE TABLE IF NOT EXISTS study_review_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, card_id TEXT NOT NULL, rating TEXT NOT NULL, reviewed_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS study_review_log_at ON study_review_log(reviewed_at);
CREATE TABLE IF NOT EXISTS favorites (
    anilist_id INTEGER PRIMARY KEY, title TEXT, cover TEXT, last_seen_ep INTEGER DEFAULT 0, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS cinema_favorites (
    id TEXT PRIMARY KEY, type TEXT NOT NULL, title TEXT, year INTEGER, poster TEXT, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tmdb_cache (
    key TEXT PRIMARY KEY, data TEXT NOT NULL, fetched_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tmdb_media (
    key TEXT PRIMARY KEY, media_type TEXT NOT NULL, tmdb_id INTEGER NOT NULL,
    title TEXT, year INTEGER, imdb_id TEXT, data TEXT NOT NULL, updated_at REAL);
CREATE TABLE IF NOT EXISTS tmdb_file_links (
    file_id TEXT PRIMARY KEY, tmdb_key TEXT NOT NULL, season INTEGER, episode INTEGER,
    linked_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS tmdb_file_links_key ON tmdb_file_links(tmdb_key);
CREATE TABLE IF NOT EXISTS stremio_addons (
    id TEXT PRIMARY KEY, url TEXT NOT NULL, manifest TEXT NOT NULL,
    enabled INTEGER DEFAULT 1, position INTEGER NOT NULL,
    scope TEXT NOT NULL DEFAULT 'cinema', UNIQUE (url, scope));
CREATE TABLE IF NOT EXISTS anime_ids (
    anilist_id INTEGER PRIMARY KEY, kitsu INTEGER, mal INTEGER, imdb TEXT, fetched_at REAL);
CREATE TABLE IF NOT EXISTS anime_progress (
    anilist_id INTEGER NOT NULL, episode INTEGER NOT NULL, position REAL, duration REAL, updated_at REAL NOT NULL,
    PRIMARY KEY (anilist_id, episode));
CREATE TABLE IF NOT EXISTS stremio_cache (
    key TEXT PRIMARY KEY, data TEXT NOT NULL, fetched_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS cinema_progress (
    vid TEXT PRIMARY KEY, base_id TEXT NOT NULL, file_id TEXT, data TEXT NOT NULL,
    position REAL, duration REAL, updated_at REAL NOT NULL);
"""

# colunas de revisão espaçada (SRS) acrescentadas ao Caderno em bancos antigos
VOCAB_SRS = {"review_count": "INTEGER DEFAULT 0", "interval_days": "REAL DEFAULT 0", "ease": "REAL DEFAULT 2.5",
             "next_review_at": "REAL", "last_reviewed_at": "REAL",
             "deleted_at": "REAL", "srs_state": "TEXT DEFAULT 'new'", "lapses": "INTEGER DEFAULT 0"}
SRS_RATINGS = ("again", "good", "easy")
SRS_STATES = ("new", "learning", "review", "relearning")
SRS_SYNC_MAX_ITEMS = 2000


def norm_sync_lang(raw: str | None) -> str:
    low = str(raw or "").strip().replace("_", "-").lower()
    if not low:
        return ""
    if low.startswith("pt"):
        return "pt-BR"
    if low.startswith("zh"):
        return "zh-CN"
    return low.split("-", 1)[0][:12]


def srs_sync_key(word: str, lang: str) -> str:
    norm_word = re.sub(r"\s+", " ", str(word or "")).strip().casefold()
    return f"{norm_word}\x1f{norm_sync_lang(lang).lower()}"


def _ms_to_sec(val) -> float:
    try:
        n = float(val or 0)
    except (TypeError, ValueError):
        return 0.0
    if not (n > 0):
        return 0.0
    return n / 1000.0 if n > 1e11 else n


def _sec_to_ms(val) -> int:
    try:
        n = float(val or 0)
    except (TypeError, ValueError):
        return 0
    if not (n > 0):
        return 0
    return int(round(n * 1000.0)) if n < 1e11 else int(round(n))


def merge_srs_record(local: dict, incoming: dict) -> tuple[bool, dict]:
    """Merge determinístico: vence maior updatedAt; empate favorece mais revisões/intervalo; respeita deletedAt."""
    l_upd = int(local.get("updatedAt") or 0)
    i_upd = int(incoming.get("updatedAt") or 0)
    i_del = int(incoming.get("deletedAt") or 0)
    l_del = int(local.get("deletedAt") or 0)
    if i_upd > l_upd:
        return True, incoming
    if i_upd < l_upd:
        return False, local
    # Empate exato de timestamp: tombstone vence; senão maior progresso SRS vence
    if i_del > 0 and l_del == 0:
        return True, incoming
    if l_del > 0 and i_del == 0:
        return False, local
    i_reps = int(incoming.get("reps") or 0)
    l_reps = int(local.get("reps") or 0)
    i_int = float(incoming.get("intervalDays") or 0)
    l_int = float(local.get("intervalDays") or 0)
    if i_reps > l_reps or (i_reps == l_reps and i_int > l_int):
        return True, incoming
    return False, local
MAX_SUBS_PER_FILE = 10

DL_COLUMNS = ("id", "gid", "anilist_id", "episode_number", "title", "source_uri", "dest_dir", "status",
              "progress", "speed_bps", "eta_seconds", "selected_files", "file_path", "error", "mode", "files",
              "file_id", "total_bytes", "created_at", "updated_at", "error_code", "error_detail",
              "tmdb_key", "season_number")
DL_JSON = ("selected_files", "files")

VOCAB_FIELDS = ("termo", "frase", "traducao", "traducao_frase", "nota", "literal", "exemplo",
                "exemplo_traducao", "idioma_origem", "idioma_destino", "pronunciacao", "fonte",
                "titulo", "tempo", "imdb_id", "temporada", "episodio", "anilist_id")


def file_id(path: str | Path) -> str:
    """Id estável e opaco de um arquivo (o caminho nunca vai para a URL)."""
    norm = str(Path(path).resolve()).lower()
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:20]


class Database:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)
            self._migrate()
            self._conn.commit()

    def _migrate(self) -> None:
        """ALTER TABLE idempotente: só acrescenta colunas que faltam; nenhum dado é apagado."""
        have = {r["name"] for r in self._conn.execute("PRAGMA table_info(vocab)")}
        for col, decl in VOCAB_SRS.items():
            if col not in have:
                self._conn.execute(f"ALTER TABLE vocab ADD COLUMN {col} {decl}")
        have = {r["name"] for r in self._conn.execute("PRAGMA table_info(downloads)")}
        for col, decl in (("error_code", "INTEGER"), ("error_detail", "TEXT"),
                          ("tmdb_key", "TEXT"), ("season_number", "INTEGER")):
            if col not in have:
                self._conn.execute(f"ALTER TABLE downloads ADD COLUMN {col} {decl}")
        have = {r["name"] for r in self._conn.execute("PRAGMA table_info(sub_choice)")}
        if "audio" not in have:
            self._conn.execute("ALTER TABLE sub_choice ADD COLUMN audio INTEGER")
        have = {r["name"] for r in self._conn.execute("PRAGMA table_info(glossary)")}
        if "category" not in have:
            self._conn.execute("ALTER TABLE glossary ADD COLUMN category TEXT DEFAULT ''")
        have = {r["name"] for r in self._conn.execute("PRAGMA table_info(stremio_addons)")}
        if "scope" not in have:   # a mesma URL pode existir no Cinema e em Animes: UNIQUE passa a ser (url, scope)
            self._conn.executescript("""
                BEGIN;
                CREATE TABLE stremio_addons_new (
                    id TEXT PRIMARY KEY, url TEXT NOT NULL, manifest TEXT NOT NULL,
                    enabled INTEGER DEFAULT 1, position INTEGER NOT NULL,
                    scope TEXT NOT NULL DEFAULT 'cinema', UNIQUE (url, scope));
                INSERT INTO stremio_addons_new (id, url, manifest, enabled, position)
                    SELECT id, url, manifest, enabled, position FROM stremio_addons;
                DROP TABLE stremio_addons;
                ALTER TABLE stremio_addons_new RENAME TO stremio_addons;
                COMMIT;""")

    def snapshot(self, dest: str | Path) -> None:
        """Cópia consistente do banco (API de backup do SQLite) para `dest`."""
        with self._lock:
            out = sqlite3.connect(str(dest))
            try:
                self._conn.backup(out)
            finally:
                out.close()

    def restore_from(self, src: str | Path) -> None:
        """Substitui o conteúdo do banco ativo pelo de `src` (já validado) e reaplica schema/migrações."""
        with self._lock:
            src_con = sqlite3.connect(str(src))
            try:
                src_con.backup(self._conn)
            finally:
                src_con.close()
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)
            self._migrate()
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    _DIAG_TABLES = (
        "media", "files", "progress", "cues", "vocab", "downloads",
        "glossary", "sub_store", "favorites", "tmdb_media", "stremio_addons",
    )

    def table_counts(self, tables: tuple[str, ...] | None = None) -> dict[str, int]:
        """Contagem segura de registros por tabela permitida (para pacote de diagnóstico)."""
        allowed = set(self._DIAG_TABLES)
        wanted = [t for t in (tables or self._DIAG_TABLES) if t in allowed]
        out: dict[str, int] = {}
        with self._lock:
            for tbl in wanted:
                try:
                    row = self._conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()
                    out[tbl] = int(row[0]) if row else 0
                except sqlite3.OperationalError:
                    continue
        return out

    def _exec(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            cur = self._conn.execute(sql, args)
            rows = cur.fetchall()
            self._conn.commit()
            return rows

    # ---- cache AniList -------------------------------------------------
    def cache_get(self, key: str, ttl: float | None = None):
        rows = self._exec("SELECT data, fetched_at FROM anilist_cache WHERE key=?", (key,))
        if not rows:
            return None
        if ttl is not None and time.time() - rows[0]["fetched_at"] > ttl:
            return None
        return json.loads(rows[0]["data"])

    def cache_put(self, key: str, data) -> None:
        self._exec("INSERT OR REPLACE INTO anilist_cache VALUES (?,?,?)",
                   (key, json.dumps(data, ensure_ascii=False), time.time()))

    # ---- addons Stremio -------------------------------------------------
    def stremio_seed(self, aid: str, url: str, manifest: dict) -> None:
        """Pré-instala o addon uma única vez: se o usuário removê-lo, não volta."""
        if self._exec("SELECT 1 FROM stremio_cache WHERE key='seeded'"):
            return
        self.stremio_upsert(aid, url, manifest)
        self.stremio_cache_put("seeded", True)

    def stremio_upsert(self, aid: str, url: str, manifest: dict, scope: str = "cinema") -> None:
        self._exec("INSERT INTO stremio_addons (id, url, manifest, enabled, position, scope) "
                   "VALUES (?,?,?,1,(SELECT COALESCE(MAX(position),0)+1 FROM stremio_addons),?) "
                   "ON CONFLICT(id) DO UPDATE SET manifest=excluded.manifest",
                   (aid, url, json.dumps(manifest), scope))

    def stremio_addons(self, scope: str = "cinema") -> list[dict]:
        return [{**dict(r), "manifest": json.loads(r["manifest"])}
                for r in self._exec("SELECT * FROM stremio_addons WHERE scope=? ORDER BY position, id", (scope,))]

    def stremio_set_enabled(self, aid: str, enabled: bool) -> None:
        self._exec("UPDATE stremio_addons SET enabled=? WHERE id=?", (int(enabled), aid))

    def stremio_reorder(self, ids: list[str]) -> None:
        for pos, aid in enumerate(ids, 1):
            self._exec("UPDATE stremio_addons SET position=? WHERE id=?", (pos, aid))

    def stremio_delete(self, aid: str, scope: str = "cinema") -> bool:
        return bool(self._exec("DELETE FROM stremio_addons WHERE id=? AND scope=? RETURNING id", (aid, scope)))

    # ---- mapa de IDs e progresso de streaming de Animes ------------------
    def anime_ids_age(self) -> float:
        rows = self._exec("SELECT fetched_at FROM anime_ids WHERE anilist_id=0")
        return time.time() - rows[0]["fetched_at"] if rows else float("inf")

    def anime_ids_replace(self, rows: list[tuple]) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM anime_ids")
            self._conn.executemany("INSERT OR REPLACE INTO anime_ids VALUES (?,?,?,?,NULL)", rows)
            self._conn.execute("INSERT INTO anime_ids VALUES (0,NULL,NULL,NULL,?)", (time.time(),))
            self._conn.commit()

    def anime_ids_get(self, anilist_id: int) -> dict | None:
        rows = self._exec("SELECT * FROM anime_ids WHERE anilist_id=? AND anilist_id>0", (anilist_id,))
        return dict(rows[0]) if rows else None

    def anime_progress_put(self, anilist_id: int, episode: int | None, position: float, duration: float) -> None:
        self._exec("INSERT OR REPLACE INTO anime_progress VALUES (?,?,?,?,?)",
                   (anilist_id, episode or 0, float(position), float(duration), time.time()))

    def anime_progress_get(self, anilist_id: int, episode: int | None) -> dict | None:
        rows = self._exec("SELECT * FROM anime_progress WHERE anilist_id=? AND episode=?", (anilist_id, episode or 0))
        return dict(rows[0]) if rows else None

    def anime_continue(self, limit: int = 20) -> list[dict]:
        """Último ponto assistido por streaming de cada anime, se não terminado."""
        seen, out = set(), []
        for r in self._exec("SELECT * FROM anime_progress ORDER BY updated_at DESC"):
            if r["anilist_id"] in seen:
                continue
            seen.add(r["anilist_id"])
            if r["duration"] > 0 and r["position"] > 5 and r["position"] / r["duration"] < 0.92:
                out.append(dict(r))
        return out[:limit]

    def stremio_cache_get(self, key: str, max_age: float | None = None):
        rows = self._exec("SELECT data, fetched_at FROM stremio_cache WHERE key=?", (key,))
        if not rows or (max_age is not None and time.time() - rows[0]["fetched_at"] > max_age):
            return None
        return json.loads(rows[0]["data"])

    def stremio_cache_put(self, key: str, data) -> None:
        self._exec("INSERT OR REPLACE INTO stremio_cache VALUES (?,?,?)",
                   (key, json.dumps(data, ensure_ascii=False), time.time()))
        self._exec("DELETE FROM stremio_cache WHERE key!='seeded' AND fetched_at<?", (time.time() - 14 * 86400,))

    # ---- cache e metadados TMDB ----------------------------------------
    def tmdb_cache_get(self, key: str, max_age: float | None = None):
        rows = self._exec("SELECT data, fetched_at FROM tmdb_cache WHERE key=?", (key,))
        if not rows:
            return None
        if max_age is not None and time.time() - rows[0]["fetched_at"] > max_age:
            return None
        return json.loads(rows[0]["data"])

    def tmdb_cache_put(self, key: str, data) -> None:
        self._exec("INSERT OR REPLACE INTO tmdb_cache VALUES (?,?,?)",
                   (key, json.dumps(data, ensure_ascii=False), time.time()))

    def tmdb_cache_clear(self) -> int:
        return len(self._exec("DELETE FROM tmdb_cache RETURNING key"))

    def cinema_cache_clear(self) -> int:
        """Catálogos e metadados do Cinema (regeneráveis); addons e vínculos de arquivos ficam."""
        stremio = self._exec("DELETE FROM stremio_cache WHERE key!='seeded' RETURNING key")
        return len(stremio) + self.tmdb_cache_clear()

    def tmdb_media_upsert(self, meta: dict) -> None:
        if not meta or not meta.get("tmdb_key"):
            return
        self._exec(
            "INSERT OR REPLACE INTO tmdb_media (key, media_type, tmdb_id, title, year, imdb_id, data, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (str(meta["tmdb_key"]), str(meta.get("media_type") or ""), int("".join(c for c in str(meta.get("id") or 0) if c.isdigit()) or 0),
             str(meta.get("title") or meta.get("original_title") or ""),
             meta.get("year"), meta.get("imdb_id") or "", json.dumps(meta, ensure_ascii=False), time.time()))

    def tmdb_media_get(self, tmdb_key: str) -> dict | None:
        rows = self._exec("SELECT data FROM tmdb_media WHERE key=?", (str(tmdb_key),))
        return json.loads(rows[0]["data"]) if rows else None

    def tmdb_media_all(self) -> list[dict]:
        return [json.loads(r["data"]) for r in self._exec("SELECT data FROM tmdb_media ORDER BY updated_at DESC")]

    def tmdb_link_file(self, fid: str, tmdb_key: str, season: int | None = None, episode: int | None = None) -> None:
        self._exec("INSERT OR REPLACE INTO tmdb_file_links (file_id, tmdb_key, season, episode, linked_at) VALUES (?,?,?,?,?)",
                   (fid, str(tmdb_key), season, episode, time.time()))

    def tmdb_unlink_file(self, fid: str) -> bool:
        return bool(self._exec("DELETE FROM tmdb_file_links WHERE file_id=? RETURNING file_id", (fid,)))

    def tmdb_links_for(self, tmdb_key: str) -> list[dict]:
        return [dict(r) for r in self._exec(
            "SELECT l.*, f.path, f.size, f.parsed_title, f.resolution, f.grp "
            "FROM tmdb_file_links l JOIN files f ON f.id = l.file_id "
            "WHERE l.tmdb_key=? ORDER BY COALESCE(l.season, 0), COALESCE(l.episode, 0), f.path",
            (str(tmdb_key),))]

    def tmdb_links_all(self) -> list[dict]:
        return [dict(r) for r in self._exec(
            "SELECT l.*, f.path, f.size, f.parsed_title, f.resolution, f.grp "
            "FROM tmdb_file_links l JOIN files f ON f.id = l.file_id "
            "ORDER BY l.linked_at DESC")]

    def tmdb_link_get(self, fid: str) -> dict | None:
        rows = self._exec("SELECT * FROM tmdb_file_links WHERE file_id=?", (fid,))
        return dict(rows[0]) if rows else None

    # ---- obras ---------------------------------------------------------
    def media_put(self, media: dict) -> None:
        if not media or not media.get("id"):
            return
        t = media.get("title") or {}
        title = t.get("english") or t.get("romaji") or t.get("native") or ""
        self._exec("INSERT OR REPLACE INTO media VALUES (?,?,?,?)",
                   (int(media["id"]), title, json.dumps(media, ensure_ascii=False), time.time()))

    def media_get(self, media_id: int) -> dict | None:
        rows = self._exec("SELECT data FROM media WHERE id=?", (int(media_id),))
        return json.loads(rows[0]["data"]) if rows else None

    # ---- arquivos ------------------------------------------------------
    def file_upsert(self, path: Path, info: dict) -> str:
        fid = file_id(path)
        st = path.stat()
        prev = self.file_get(fid)
        media_id = prev["media_id"] if prev and prev["locked"] else info.get("media_id")
        if prev and not prev["locked"] and media_id is None:
            media_id = prev["media_id"]
        self._exec(
            "INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (fid, str(path), st.st_size, st.st_mtime, info.get("title"), info.get("episode"),
             info.get("season"), info.get("group"), info.get("resolution"), media_id,
             1 if prev and prev["locked"] else 0, info.get("score"), time.time()))
        return fid

    def file_get(self, fid: str) -> dict | None:
        rows = self._exec("SELECT * FROM files WHERE id=?", (fid,))
        return dict(rows[0]) if rows else None

    def files_all(self) -> list[dict]:
        return [dict(r) for r in self._exec("SELECT * FROM files ORDER BY parsed_title, episode")]

    def files_siblings(self, media_id: int | None, parsed_title: str) -> list[dict]:
        """Arquivos da mesma obra: pelo anilist_id ou, sem associação, pelo título extraído do nome."""
        if media_id:
            rows = self._exec("SELECT * FROM files WHERE media_id=?", (media_id,))
        else:
            rows = self._exec("SELECT * FROM files WHERE media_id IS NULL AND parsed_title=?", (parsed_title,))
        return [dict(r) for r in rows]

    def file_for_episode(self, media_id: int, episode: int) -> dict | None:
        rows = self._exec("SELECT * FROM files WHERE media_id=? AND episode=? "
                          "ORDER BY mtime DESC, scanned_at DESC LIMIT 1", (media_id, episode))
        return dict(rows[0]) if rows else None

    def files_prune(self, keep_ids: set[str]) -> int:
        gone = [r["id"] for r in self._exec("SELECT id FROM files") if r["id"] not in keep_ids]
        for fid in gone:
            self._exec("DELETE FROM files WHERE id=?", (fid,))
            self._exec("DELETE FROM tmdb_file_links WHERE file_id=?", (fid,))
        return len(gone)

    def file_delete(self, fid: str) -> bool:
        """Remove apenas o registro do arquivo local, preservando o histórico em `progress`."""
        rows = self._exec("DELETE FROM files WHERE id=? RETURNING id", (fid,))
        self._exec("DELETE FROM tmdb_file_links WHERE file_id=?", (fid,))
        return bool(rows)

    def watched_files(self, threshold: float = 0.90) -> list[dict]:
        """Arquivos locais cujo progresso registrado atingiu >= `threshold` (ex.: 90%)."""
        rows = self._exec(
            "SELECT f.id, f.path, f.media_id, f.episode, p.position, p.duration "
            "FROM files f JOIN progress p ON p.file_id = f.id "
            "WHERE p.duration > 0 AND (p.position / p.duration) >= ?",
            (float(threshold),),
        )
        return [dict(r) for r in rows]

    def watched_episodes(self, media_id: int, threshold: float = 0.90) -> list[int]:
        """Episódios assistidos de uma obra (preservados mesmo após limpar o arquivo local)."""
        rows = self._exec(
            "SELECT DISTINCT episode FROM progress "
            "WHERE media_id=? AND episode IS NOT NULL AND duration > 0 AND (position / duration) >= ? "
            "ORDER BY episode",
            (int(media_id), float(threshold)),
        )
        return [int(r["episode"]) for r in rows]

    def set_match(self, fid: str, media_id: int | None, locked: bool = True, score: float | None = None) -> bool:
        rows = self._exec("UPDATE files SET media_id=?, locked=?, score=? WHERE id=? RETURNING id",
                          (media_id, 1 if locked else 0, score, fid))
        return bool(rows)

    # ---- progresso -----------------------------------------------------
    def progress_put(self, fid: str, position: float, duration: float) -> None:
        f = self.file_get(fid) or {}
        self._exec("INSERT OR REPLACE INTO progress VALUES (?,?,?,?,?,?)",
                   (fid, f.get("media_id"), f.get("episode"), float(position), float(duration), time.time()))

    def progress_merge(self, fid: str, position: float, duration: float, updated_at: float) -> bool:
        """Grava o progresso vindo do celular só se for mais recente que o salvo (sync offline)."""
        f = self.file_get(fid) or {}
        ts = min(float(updated_at), time.time())
        with self._lock:
            cur = self._exec("SELECT updated_at FROM progress WHERE file_id=?", (fid,))
            if cur and float(cur[0]["updated_at"] or 0) >= ts:
                return False
            self._exec("INSERT OR REPLACE INTO progress VALUES (?,?,?,?,?,?)",
                       (fid, f.get("media_id"), f.get("episode"), float(position), float(duration), ts))
        return True

    def progress_get(self, fid: str) -> dict | None:
        rows = self._exec("SELECT * FROM progress WHERE file_id=?", (fid,))
        return dict(rows[0]) if rows else None

    def continue_watching(self, limit: int = 20) -> list[dict]:
        """Último arquivo tocado por obra, ainda não terminado (< 92%)."""
        rows = self._exec(
            "SELECT p.*, f.path, f.parsed_title FROM progress p JOIN files f ON f.id = p.file_id "
            "WHERE p.duration > 0 AND p.position / p.duration < 0.92 AND p.position > 5 "
            "ORDER BY p.updated_at DESC", ())
        seen, out = set(), []
        for r in rows:
            key = r["media_id"] or r["parsed_title"]
            if key in seen:
                continue
            seen.add(key)
            out.append(dict(r))
            if len(out) >= limit:
                break
        return out

    # ---- progresso do Cinema (por título/episódio, não por fonte) -------
    def cinema_progress_put(self, origin: dict, fid: str, position: float, duration: float) -> None:
        self._exec("INSERT OR REPLACE INTO cinema_progress VALUES (?,?,?,?,?,?,?)",
                   (origin["vid"], origin["vid"].split(":")[0], fid, json.dumps(origin, ensure_ascii=False),
                    float(position), float(duration), time.time()))

    def cinema_progress_get(self, vid: str) -> dict | None:
        rows = self._exec("SELECT * FROM cinema_progress WHERE vid=?", (vid,))
        return dict(rows[0]) if rows else None

    def cinema_continue(self, base_id: str | None = None, limit: int = 20) -> list[dict]:
        """O último ponto de cada filme/série, se ainda não terminado. `file_id` só quando é arquivo local."""
        rows = self._exec("SELECT * FROM cinema_progress ORDER BY updated_at DESC", ())
        seen, out = set(), []
        for r in rows:
            if r["base_id"] in seen or (base_id and r["base_id"] != base_id):
                continue
            seen.add(r["base_id"])
            if not (r["duration"] > 0 and r["position"] > 5 and r["position"] / r["duration"] < 0.92):
                continue
            f = self.file_get(r["file_id"])
            out.append({**json.loads(r["data"]), "position": r["position"], "duration": r["duration"],
                        "file_id": r["file_id"] if f and Path(f["path"]).is_file() else None})
            if len(out) >= limit:
                break
        return out

    # ---- caderno de estudos --------------------------------------------
    def vocab_save(self, item: dict) -> dict:
        """Insere ou atualiza (mesmo termo + frase, sem diferenciar maiúsculas)."""
        data = {k: str(item.get(k) or "").strip()[:2000] for k in VOCAB_FIELDS}
        data["fonte"] = data["fonte"] or "Aiyori Hub"
        key = f"{data['termo'].casefold()}\x1f{data['frase'].casefold()}"
        now = time.time()
        with self._lock:
            self._exec("INSERT INTO vocab (id, key, data, created_at, updated_at, deleted_at) VALUES (?,?,?,?,?,NULL) "
                       "ON CONFLICT(key) DO UPDATE SET "
                       "data=excluded.data, updated_at=excluded.updated_at, deleted_at=NULL",
                       (uuid.uuid4().hex[:12], key, json.dumps(data, ensure_ascii=False), now, now))
            row = self._exec("SELECT * FROM vocab WHERE key=?", (key,))[0]
        return self._vocab_view(row)

    @staticmethod
    def _vocab_view(row: sqlite3.Row) -> dict:
        return {**json.loads(row["data"]), "id": row["id"], "criado": int(row["created_at"]),
                "srs": {"review_count": row["review_count"] or 0, "interval_days": row["interval_days"] or 0,
                        "ease": row["ease"] or 2.5, "next_review_at": row["next_review_at"],
                        "last_reviewed_at": row["last_reviewed_at"]}}

    def vocab_list(self) -> list[dict]:
        return [self._vocab_view(r) for r in self._exec(
            "SELECT * FROM vocab WHERE deleted_at IS NULL ORDER BY updated_at DESC, rowid DESC"
        )]

    def vocab_delete(self, vocab_id: str) -> bool:
        now = time.time()
        return bool(self._exec(
            "UPDATE vocab SET deleted_at=?, updated_at=? WHERE id=? AND deleted_at IS NULL RETURNING id",
            (now, now, vocab_id),
        ))

    def vocab_due(self, limit: int = 100, now: float | None = None) -> tuple[list[dict], int]:
        """Cartões vencidos (nunca revisados primeiro) e o total pendente."""
        now = time.time() if now is None else now
        where = "deleted_at IS NULL AND (next_review_at IS NULL OR next_review_at <= ?)"
        total = self._exec(f"SELECT COUNT(*) AS n FROM vocab WHERE {where}", (now,))[0]["n"]
        rows = self._exec(f"SELECT * FROM vocab WHERE {where} ORDER BY next_review_at IS NOT NULL, "
                          "next_review_at, created_at LIMIT ?", (now, max(1, min(int(limit), 500))))
        return [self._vocab_view(r) for r in rows], total

    def vocab_reviewed_today(self, now: float | None = None) -> int:
        """Cartões distintos revisados desde a meia-noite local (guardamos só a última revisão de cada um)."""
        t = time.localtime(time.time() if now is None else now)
        midnight = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
        return self._exec("SELECT COUNT(*) AS n FROM vocab WHERE deleted_at IS NULL AND last_reviewed_at >= ?",
                          (midnight,))[0]["n"]

    def vocab_review(self, vocab_id: str, rating: str, now: float | None = None) -> dict | None:
        """SM-2 simplificado: again = 10 min; good = 1 d → 6 d → intervalo × facilidade; easy = mais longo."""
        if rating not in SRS_RATINGS:
            raise ValueError("avaliação inválida (again, good ou easy)")
        now = time.time() if now is None else now
        with self._lock:
            rows = self._exec("SELECT * FROM vocab WHERE id=? AND deleted_at IS NULL", (vocab_id,))
            if not rows:
                return None
            r = rows[0]
            prev, ease = float(r["interval_days"] or 0), float(r["ease"] or 2.5)
            lapses = int(r["lapses"] or 0)
            if rating == "again":
                ease, interval, due = max(1.3, ease - 0.2), 0.0, now + 600
                srs_state = "relearning"
                lapses += 1
            else:
                if rating == "good":
                    interval = 1.0 if prev < 1 else 6.0 if prev < 6 else round(prev * ease, 1)
                else:
                    ease = min(3.5, ease + 0.15)
                    interval = 4.0 if prev < 1 else round(max(prev * ease * 1.3, prev + 1), 1)
                due = now + interval * 86400
                srs_state = "review"
            self._exec("UPDATE vocab SET review_count=COALESCE(review_count,0)+1, interval_days=?, ease=?, "
                       "next_review_at=?, last_reviewed_at=?, updated_at=?, srs_state=?, lapses=? WHERE id=?",
                       (interval, round(ease, 2), due, now, now, srs_state, lapses, vocab_id))
            self._exec("INSERT INTO study_review_log (card_id, rating, reviewed_at) VALUES (?,?,?)",
                       (vocab_id, rating, now))
            return self._vocab_view(self._exec("SELECT * FROM vocab WHERE id=?", (vocab_id,))[0])

    @staticmethod
    def _row_to_sync_item(row: sqlite3.Row) -> dict:
        data = json.loads(row["data"])
        word = str(data.get("termo") or data.get("frase") or "").strip()
        lang = norm_sync_lang(data.get("idioma_origem"))
        reps = int(row["review_count"] or 0)
        interval = float(row["interval_days"] or 0)
        raw_state = str(row["srs_state"] or "").strip()
        state = raw_state if raw_state in SRS_STATES else ("review" if interval >= 1 else ("learning" if reps > 0 else "new"))
        return {
            "id": row["id"],
            "syncKey": srs_sync_key(word, lang),
            "word": word,
            "lang": lang,
            "supportLang": norm_sync_lang(data.get("idioma_destino")),
            "sentence": str(data.get("frase") or ""),
            "translation": str(data.get("traducao") or ""),
            "sentenceTranslation": str(data.get("traducao_frase") or ""),
            "pronunciation": str(data.get("pronunciacao") or ""),
            "literal": str(data.get("literal") or ""),
            "notes": str(data.get("nota") or ""),
            "example": str(data.get("exemplo") or ""),
            "exampleTranslation": str(data.get("exemplo_traducao") or ""),
            "title": str(data.get("titulo") or ""),
            "timestamp": str(data.get("tempo") or ""),
            "source": str(data.get("fonte") or "Aiyori Hub"),
            "state": state,
            "reps": reps,
            "lapses": int(row["lapses"] or 0),
            "intervalDays": interval,
            "ease": float(row["ease"] or 2.5),
            "dueAt": _sec_to_ms(row["next_review_at"]),
            "lastReviewedAt": _sec_to_ms(row["last_reviewed_at"]),
            "createdAt": _sec_to_ms(row["created_at"]),
            "updatedAt": _sec_to_ms(row["updated_at"]),
            "deletedAt": _sec_to_ms(row["deleted_at"]),
        }

    def vocab_sync(self, incoming_items: list[dict]) -> dict:
        """Merge bidirecional idempotente por (word, lang), updatedAt e tombstone deletedAt."""
        now_sec = time.time()
        now_ms = int(round(now_sec * 1000.0))
        added = updated = deleted = 0
        with self._lock:
            rows = self._exec("SELECT * FROM vocab")
            by_sync: dict[str, dict] = {}
            id_by_sync: dict[str, str] = {}
            key_by_sync: dict[str, str] = {}
            for r in rows:
                item = self._row_to_sync_item(r)
                if not item["word"]:
                    continue
                sk = item["syncKey"]
                prev = by_sync.get(sk)
                if prev is None or merge_srs_record(prev, item)[0]:
                    by_sync[sk] = item
                    id_by_sync[sk] = r["id"]
                    key_by_sync[sk] = r["key"]

            for raw in (incoming_items or [])[:SRS_SYNC_MAX_ITEMS]:
                if not isinstance(raw, dict):
                    continue
                word = str(raw.get("word") or raw.get("termo") or "").strip()[:500]
                if not word:
                    continue
                lang = norm_sync_lang(raw.get("lang") or raw.get("idioma_origem"))
                sk = srs_sync_key(word, lang)
                raw_del = int(raw.get("deletedAt") or 0) if str(raw.get("deletedAt") or "").replace(".", "", 1).isdigit() else 0
                raw_upd = int(raw.get("updatedAt") or 0) if str(raw.get("updatedAt") or "").replace(".", "", 1).isdigit() else 0
                inc_upd = max(raw_upd, raw_del) if raw_del > 0 else (raw_upd or now_ms)
                raw_state = str(raw.get("state") or "new").strip()
                inc = {
                    "syncKey": sk,
                    "word": word,
                    "lang": lang,
                    "supportLang": norm_sync_lang(raw.get("supportLang") or raw.get("idioma_destino")),
                    "sentence": str(raw.get("sentence") or "")[:2000],
                    "translation": str(raw.get("translation") or "")[:2000],
                    "sentenceTranslation": str(raw.get("sentenceTranslation") or "")[:2000],
                    "pronunciation": str(raw.get("pronunciation") or "")[:600],
                    "literal": str(raw.get("literal") or "")[:2000],
                    "notes": str(raw.get("notes") or "")[:2000],
                    "example": str(raw.get("example") or "")[:2000],
                    "exampleTranslation": str(raw.get("exampleTranslation") or "")[:2000],
                    "title": str(raw.get("title") or "")[:300],
                    "timestamp": str(raw.get("timestamp") or "")[:64],
                    "source": str(raw.get("source") or "Aiyori Extension")[:120],
                    "state": raw_state if raw_state in SRS_STATES else "new",
                    "reps": max(0, int(raw.get("reps") or 0)) if isinstance(raw.get("reps"), (int, float)) and not isinstance(raw.get("reps"), bool) else 0,
                    "lapses": max(0, int(raw.get("lapses") or 0)) if isinstance(raw.get("lapses"), (int, float)) and not isinstance(raw.get("lapses"), bool) else 0,
                    "intervalDays": max(0.0, float(raw.get("intervalDays") or 0)) if isinstance(raw.get("intervalDays"), (int, float)) and not isinstance(raw.get("intervalDays"), bool) else 0.0,
                    "ease": max(1.3, min(5.0, float(raw.get("ease") or 2.5))) if isinstance(raw.get("ease"), (int, float)) and not isinstance(raw.get("ease"), bool) else 2.5,
                    "dueAt": max(0, int(raw.get("dueAt") or 0)) if isinstance(raw.get("dueAt"), (int, float)) and not isinstance(raw.get("dueAt"), bool) else 0,
                    "lastReviewedAt": max(0, int(raw.get("lastReviewedAt") or 0)) if isinstance(raw.get("lastReviewedAt"), (int, float)) and not isinstance(raw.get("lastReviewedAt"), bool) else 0,
                    "createdAt": max(0, int(raw.get("createdAt") or inc_upd)) if isinstance(raw.get("createdAt"), (int, float)) and not isinstance(raw.get("createdAt"), bool) else inc_upd,
                    "updatedAt": inc_upd,
                    "deletedAt": raw_del if raw_del > 0 else 0,
                }
                existing = by_sync.get(sk)
                if existing is not None:
                    wins, _ = merge_srs_record(existing, inc)
                    if not wins:
                        continue
                    vid = id_by_sync[sk]
                    data = {
                        "termo": inc["word"],
                        "frase": inc["sentence"] or existing["sentence"],
                        "traducao": inc["translation"] or existing["translation"],
                        "traducao_frase": inc["sentenceTranslation"] or existing["sentenceTranslation"],
                        "nota": inc["notes"] or existing["notes"],
                        "literal": inc["literal"] or existing["literal"],
                        "exemplo": inc["example"] or existing["example"],
                        "exemplo_traducao": inc["exampleTranslation"] or existing["exampleTranslation"],
                        "idioma_origem": inc["lang"] or existing["lang"],
                        "idioma_destino": inc["supportLang"] or existing["supportLang"],
                        "pronunciacao": inc["pronunciation"] or existing["pronunciation"],
                        "fonte": inc["source"] or existing["source"] or "Aiyori Hub",
                        "titulo": inc["title"] or existing["title"],
                        "tempo": inc["timestamp"] or existing["timestamp"],
                        "imdb_id": "", "temporada": "", "episodio": "", "anilist_id": "",
                    }
                    del_sec = _ms_to_sec(inc["deletedAt"]) or None
                    due_sec = _ms_to_sec(inc["dueAt"]) or None
                    last_sec = _ms_to_sec(inc["lastReviewedAt"]) or None
                    upd_sec = _ms_to_sec(inc["updatedAt"]) or now_sec
                    self._exec(
                        "UPDATE vocab SET data=?, updated_at=?, deleted_at=?, review_count=?, interval_days=?, "
                        "ease=?, next_review_at=?, last_reviewed_at=?, srs_state=?, lapses=? WHERE id=?",
                        (json.dumps(data, ensure_ascii=False), upd_sec, del_sec, inc["reps"], inc["intervalDays"],
                         round(inc["ease"], 2), due_sec, last_sec, inc["state"], inc["lapses"], vid),
                    )
                    if inc["deletedAt"] > 0 and existing["deletedAt"] == 0:
                        deleted += 1
                    else:
                        updated += 1
                else:
                    vid = uuid.uuid4().hex[:12]
                    data = {
                        "termo": inc["word"],
                        "frase": inc["sentence"],
                        "traducao": inc["translation"],
                        "traducao_frase": inc["sentenceTranslation"],
                        "nota": inc["notes"],
                        "literal": inc["literal"],
                        "exemplo": inc["example"],
                        "exemplo_traducao": inc["exampleTranslation"],
                        "idioma_origem": inc["lang"],
                        "idioma_destino": inc["supportLang"],
                        "pronunciacao": inc["pronunciation"],
                        "fonte": inc["source"] or "Aiyori Extension",
                        "titulo": inc["title"],
                        "tempo": inc["timestamp"],
                        "imdb_id": "", "temporada": "", "episodio": "", "anilist_id": "",
                    }
                    vkey = f"{inc['word'].casefold()}\x1f{inc['sentence'].casefold()}"
                    del_sec = _ms_to_sec(inc["deletedAt"]) or None
                    due_sec = _ms_to_sec(inc["dueAt"]) or None
                    last_sec = _ms_to_sec(inc["lastReviewedAt"]) or None
                    cre_sec = _ms_to_sec(inc["createdAt"]) or now_sec
                    upd_sec = _ms_to_sec(inc["updatedAt"]) or now_sec
                    self._exec(
                        "INSERT INTO vocab (id, key, data, created_at, updated_at, deleted_at, review_count, "
                        "interval_days, ease, next_review_at, last_reviewed_at, srs_state, lapses) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(key) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at, "
                        "deleted_at=excluded.deleted_at, review_count=excluded.review_count, "
                        "interval_days=excluded.interval_days, ease=excluded.ease, "
                        "next_review_at=excluded.next_review_at, last_reviewed_at=excluded.last_reviewed_at, "
                        "srs_state=excluded.srs_state, lapses=excluded.lapses",
                        (vid, vkey, json.dumps(data, ensure_ascii=False), cre_sec, upd_sec, del_sec,
                         inc["reps"], inc["intervalDays"], round(inc["ease"], 2), due_sec, last_sec,
                         inc["state"], inc["lapses"]),
                    )
                    if inc["deletedAt"] > 0:
                        deleted += 1
                    else:
                        added += 1

                # Atualiza mapa em memória para deduplicação dentro do próprio lote
                by_sync[sk] = inc
                id_by_sync[sk] = vid

            all_rows = self._exec("SELECT * FROM vocab ORDER BY updated_at DESC, rowid DESC")
            all_items = [self._row_to_sync_item(r) for r in all_rows]
            total_active = sum(1 for it in all_items if it["deletedAt"] == 0)
        return {
            "ok": True,
            "serverTime": now_ms,
            "items": all_items,
            "stats": {"added": added, "updated": updated, "deleted": deleted, "total": total_active},
        }

    def vocab_stats(self, now: float | None = None) -> dict:
        """Estatísticas reais do Caderno: streak de dias, taxa de acerto %, revisados hoje e dominadas."""
        now = time.time() if now is None else now
        t = time.localtime(now)
        today_ord = int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1)))
        midnight = float(today_ord)
        rows = self._exec("SELECT card_id, rating, reviewed_at FROM study_review_log ORDER BY reviewed_at DESC")
        total_cards = self._exec("SELECT COUNT(*) AS n FROM vocab WHERE deleted_at IS NULL")[0]["n"]
        mastered = self._exec("SELECT COUNT(*) AS n FROM vocab WHERE deleted_at IS NULL AND COALESCE(interval_days, 0) >= 14")[0]["n"]
        if not rows:
            return {"reviewed_today": self.vocab_reviewed_today(now), "streak_days": 0,
                    "accuracy_pct": None, "total_reviews": 0, "mastered": mastered, "total_cards": total_cards}
        reviewed_today = len({r["card_id"] for r in rows if r["reviewed_at"] >= midnight})
        hits = sum(1 for r in rows if r["rating"] in ("good", "easy"))
        accuracy = round((hits * 100.0) / len(rows))
        days: set[tuple[int, int, int]] = set()
        for r in rows:
            lt = time.localtime(r["reviewed_at"])
            days.add((lt.tm_year, lt.tm_mon, lt.tm_mday))
        from datetime import date, timedelta
        cur = date(t.tm_year, t.tm_mon, t.tm_mday)
        if (cur.year, cur.month, cur.day) not in days:
            cur = cur - timedelta(days=1)
        streak = 0
        while (cur.year, cur.month, cur.day) in days:
            streak += 1
            cur = cur - timedelta(days=1)
        return {"reviewed_today": reviewed_today, "streak_days": streak, "accuracy_pct": accuracy,
                "total_reviews": len(rows), "mastered": mastered, "total_cards": total_cards}

    # ---- glossário por obra ----------------------------------------------
    @staticmethod
    def _gloss_view(row: sqlite3.Row) -> dict:
        keys = row.keys()
        return {"id": row["id"], "anilist_id": row["anilist_id"], "source_term": row["source_term"],
                "target_term": row["target_term"], "note": row["note"] or "",
                "category": (row["category"] or "") if "category" in keys else "",
                "created_at": int(row["created_at"])}

    def glossary_list(self, anilist_id: int) -> list[dict]:
        return [self._gloss_view(r) for r in self._exec(
            "SELECT * FROM glossary WHERE anilist_id=? ORDER BY source_term COLLATE NOCASE", (int(anilist_id),))]

    def glossary_save(self, anilist_id: int, source: str, target: str, note: str = "", category: str = "") -> dict:
        with self._lock:
            self._exec("INSERT INTO glossary (anilist_id, source_term, target_term, note, category, created_at) "
                       "VALUES (?,?,?,?,?,?) ON CONFLICT (anilist_id, source_term COLLATE NOCASE) DO UPDATE SET "
                       "target_term=excluded.target_term, note=excluded.note, category=excluded.category",
                       (int(anilist_id), source, target, note, category, time.time()))
            row = self._exec("SELECT * FROM glossary WHERE anilist_id=? AND source_term=? COLLATE NOCASE",
                             (int(anilist_id), source))[0]
        return self._gloss_view(row)

    def glossary_import_pack(
        self,
        anilist_id: int,
        entries: list[tuple[str, str, str, str]],
        mode: str = "merge",
        max_items: int = 500,
    ) -> dict:
        """Importa pacote de glossário de forma atômica (`merge` ou `replace`)."""
        aid = int(anilist_id)
        now = time.time()
        added = updated = skipped = 0
        deduped: list[tuple[str, str, str, str]] = []
        seen: set[str] = set()
        for src, tgt, note, cat in entries:
            cf = src.casefold()
            if cf in seen:
                skipped += 1
                continue
            seen.add(cf)
            deduped.append((src, tgt, note, cat))
        with self._lock:
            cur = self._conn.cursor()
            if mode == "replace":
                cur.execute("DELETE FROM glossary WHERE anilist_id=?", (aid,))
                for src, tgt, note, cat in deduped:
                    if added >= max_items:
                        skipped += 1
                        continue
                    cur.execute(
                        "INSERT INTO glossary (anilist_id, source_term, target_term, note, category, created_at) "
                        "VALUES (?,?,?,?,?,?)",
                        (aid, src, tgt, note, cat, now),
                    )
                    added += 1
            else:
                existing = {
                    r["source_term"].casefold()
                    for r in cur.execute("SELECT source_term FROM glossary WHERE anilist_id=?", (aid,)).fetchall()
                }
                for src, tgt, note, cat in deduped:
                    cf = src.casefold()
                    if cf in existing:
                        cur.execute(
                            "UPDATE glossary SET target_term=?, note=?, category=? "
                            "WHERE anilist_id=? AND source_term=? COLLATE NOCASE",
                            (tgt, note, cat, aid, src),
                        )
                        updated += 1
                    elif len(existing) >= max_items:
                        skipped += 1
                    else:
                        cur.execute(
                            "INSERT INTO glossary (anilist_id, source_term, target_term, note, category, created_at) "
                            "VALUES (?,?,?,?,?,?)",
                            (aid, src, tgt, note, cat, now),
                        )
                        existing.add(cf)
                        added += 1
            self._conn.commit()
            rows = cur.execute(
                "SELECT * FROM glossary WHERE anilist_id=? ORDER BY source_term COLLATE NOCASE",
                (aid,),
            ).fetchall()
        return {
            "added": added,
            "updated": updated,
            "skipped": skipped,
            "items": [self._gloss_view(r) for r in rows],
        }

    def glossary_delete(self, anilist_id: int, item_id: int) -> bool:
        return bool(self._exec("DELETE FROM glossary WHERE anilist_id=? AND id=? RETURNING id",
                               (int(anilist_id), int(item_id))))

    def glossary_pairs(self, anilist_id: int | None) -> list[tuple[str, str]]:
        if not anilist_id:
            return []
        return [(g["source_term"], g["target_term"]) for g in self.glossary_list(anilist_id)]

    # ---- legendas prontas / upload e escolha de trilhas -----------------
    def sub_add(self, fid: str, lang: str, source: str, label: str, cues: list) -> int:
        with self._lock:
            new = self._exec("INSERT INTO sub_store (file_id, lang, source, label, data, created_at) "
                             "VALUES (?,?,?,?,?,?) RETURNING id",
                             (fid, lang, source, label, json.dumps(cues, ensure_ascii=False), time.time()))[0]["id"]
            self._exec("DELETE FROM sub_store WHERE file_id=? AND id NOT IN (SELECT id FROM sub_store "
                       "WHERE file_id=? ORDER BY id DESC LIMIT ?)", (fid, fid, MAX_SUBS_PER_FILE))
        return new

    def sub_list(self, fid: str) -> list[dict]:
        return [dict(r) for r in self._exec(
            "SELECT id, lang, source, label, created_at FROM sub_store WHERE file_id=? ORDER BY id", (fid,))]

    def sub_cues(self, fid: str, sub_id: int) -> tuple[dict, list] | None:
        rows = self._exec("SELECT * FROM sub_store WHERE file_id=? AND id=?", (fid, int(sub_id)))
        if not rows:
            return None
        r = dict(rows[0])
        return {k: r[k] for k in ("id", "lang", "source", "label")}, json.loads(r["data"])

    def choice_get(self, fid: str) -> dict:
        rows = self._exec("SELECT original, aux, audio FROM sub_choice WHERE file_id=?", (fid,))
        return dict(rows[0]) if rows else {}

    def choice_set(self, fid: str, **fields) -> dict:
        cur = {**self.choice_get(fid), **{k: v for k, v in fields.items() if k in ("original", "aux", "audio")}}
        self._exec("INSERT OR REPLACE INTO sub_choice (file_id, original, aux, audio, updated_at) VALUES (?,?,?,?,?)",
                   (fid, cur.get("original"), cur.get("aux"), cur.get("audio"), time.time()))
        return cur

    # ---- downloads -----------------------------------------------------
    @staticmethod
    def _dl_view(row: sqlite3.Row) -> dict:
        d = dict(row)
        for k in DL_JSON:
            d[k] = json.loads(d[k]) if d[k] else []
        return d

    def dl_insert(self, item: dict) -> dict:
        now = time.time()
        row = {k: item.get(k) for k in DL_COLUMNS}
        row.update(id=item.get("id") or uuid.uuid4().hex[:12], created_at=now, updated_at=now,
                   progress=item.get("progress") or 0, speed_bps=0, total_bytes=0)
        for k in DL_JSON:
            row[k] = json.dumps(item.get(k) or [])
        self._exec(f"INSERT INTO downloads ({','.join(DL_COLUMNS)}) VALUES ({','.join('?' * len(DL_COLUMNS))})",
                   tuple(row[k] for k in DL_COLUMNS))
        return self.dl_get(row["id"])

    def dl_update(self, dl_id: str, **fields) -> dict | None:
        fields = {k: (json.dumps(v) if k in DL_JSON else v) for k, v in fields.items()
                  if k in DL_COLUMNS and k not in ("id", "created_at")}
        fields["updated_at"] = time.time()
        sets = ", ".join(f"{k}=?" for k in fields)
        self._exec(f"UPDATE downloads SET {sets} WHERE id=?", (*fields.values(), dl_id))
        return self.dl_get(dl_id)

    def dl_get(self, dl_id: str) -> dict | None:
        rows = self._exec("SELECT * FROM downloads WHERE id=?", (dl_id,))
        return self._dl_view(rows[0]) if rows else None

    def dl_list(self) -> list[dict]:
        return [self._dl_view(r) for r in self._exec("SELECT * FROM downloads ORDER BY created_at DESC, rowid DESC")]

    def dl_delete(self, dl_id: str) -> bool:
        return bool(self._exec("DELETE FROM downloads WHERE id=? RETURNING id", (dl_id,)))

    def dl_clear(self, statuses: tuple[str, ...]) -> int:
        marks = ",".join("?" * len(statuses))
        return len(self._exec(f"DELETE FROM downloads WHERE status IN ({marks}) RETURNING id", statuses))

    # ---- cues ----------------------------------------------------------
    def cues_get(self, fid: str, track: str, target: str):
        rows = self._exec("SELECT data FROM cues WHERE file_id=? AND track=? AND target=?", (fid, track, target))
        return json.loads(rows[0]["data"]) if rows else None

    def cues_put(self, fid: str, track: str, target: str, cues: list) -> None:
        self._exec("INSERT OR REPLACE INTO cues VALUES (?,?,?,?,?)",
                   (fid, track, target, json.dumps(cues, ensure_ascii=False), time.time()))

    # ---- favoritos e notificações de lançamento ------------------------
    def fav_list(self) -> list[dict]:
        return [dict(r) for r in self._exec("SELECT * FROM favorites ORDER BY created_at DESC")]

    def fav_ids(self) -> set[int]:
        return {int(r["anilist_id"]) for r in self._exec("SELECT anilist_id FROM favorites")}

    def fav_add(self, anilist_id: int, title: str = "", cover: str = "", last_seen_ep: int = 0) -> dict:
        aid = int(anilist_id)
        now = time.time()
        with self._lock:
            existing = self._exec("SELECT * FROM favorites WHERE anilist_id=?", (aid,))
            if existing:
                seen = max(int(existing[0]["last_seen_ep"] or 0), int(last_seen_ep or 0))
                self._exec("UPDATE favorites SET title=?, cover=?, last_seen_ep=? WHERE anilist_id=?",
                           (title or existing[0]["title"] or "", cover or existing[0]["cover"] or "", seen, aid))
            else:
                self._exec("INSERT INTO favorites (anilist_id, title, cover, last_seen_ep, created_at) VALUES (?,?,?,?,?)",
                           (aid, title, cover, int(last_seen_ep or 0), now))
            return dict(self._exec("SELECT * FROM favorites WHERE anilist_id=?", (aid,))[0])

    def fav_remove(self, anilist_id: int) -> bool:
        return bool(self._exec("DELETE FROM favorites WHERE anilist_id=? RETURNING anilist_id", (int(anilist_id),)))

    def fav_mark_seen(self, anilist_id: int, episode: int) -> dict | None:
        aid, ep = int(anilist_id), max(0, int(episode))
        with self._lock:
            rows = self._exec("SELECT * FROM favorites WHERE anilist_id=?", (aid,))
            if not rows:
                return None
            new_ep = max(int(rows[0]["last_seen_ep"] or 0), ep)
            self._exec("UPDATE favorites SET last_seen_ep=? WHERE anilist_id=?", (new_ep, aid))
            return dict(self._exec("SELECT * FROM favorites WHERE anilist_id=?", (aid,))[0])

    def cinema_fav_list(self) -> list[dict]:
        return [dict(r) for r in self._exec("SELECT id, type, title, year, poster FROM cinema_favorites ORDER BY created_at DESC")]

    def cinema_fav_has(self, vid: str) -> bool:
        return bool(self._exec("SELECT 1 FROM cinema_favorites WHERE id=?", (vid,)))

    def cinema_fav_add(self, vid: str, mtype: str, title: str, year: int | None, poster: str) -> None:
        self._exec("INSERT OR REPLACE INTO cinema_favorites (id, type, title, year, poster, created_at) VALUES (?,?,?,?,?,?)",
                   (vid, mtype, title, year, poster, time.time()))

    def cinema_fav_remove(self, vid: str) -> None:
        self._exec("DELETE FROM cinema_favorites WHERE id=?", (vid,))

    def cached_schedule_entries(self) -> list[dict]:
        """Lê apenas entradas de calendário já cacheadas no SQLite (zero chamadas externas)."""
        rows = self._exec("SELECT data FROM anilist_cache WHERE key LIKE 'sched:%'")
        out: list[dict] = []
        for r in rows:
            try:
                items = json.loads(r["data"])
                if isinstance(items, list):
                    out.extend(items)
            except ValueError:
                continue
        return out

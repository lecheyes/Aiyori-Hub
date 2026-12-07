"""SQLite (data/hub.db): cache AniList, obras, arquivos locais, progresso, cues e Caderno."""
from __future__ import annotations

import hashlib
import json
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
    target_term TEXT NOT NULL, note TEXT, created_at REAL NOT NULL,
    UNIQUE (anilist_id, source_term COLLATE NOCASE));
CREATE TABLE IF NOT EXISTS sub_store (
    id INTEGER PRIMARY KEY AUTOINCREMENT, file_id TEXT NOT NULL, lang TEXT, source TEXT NOT NULL,
    label TEXT, data TEXT NOT NULL, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS sub_store_file ON sub_store(file_id);
CREATE TABLE IF NOT EXISTS sub_choice (
    file_id TEXT PRIMARY KEY, original TEXT, aux TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS study_review_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, card_id TEXT NOT NULL, rating TEXT NOT NULL, reviewed_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS study_review_log_at ON study_review_log(reviewed_at);
CREATE TABLE IF NOT EXISTS favorites (
    anilist_id INTEGER PRIMARY KEY, title TEXT, cover TEXT, last_seen_ep INTEGER DEFAULT 0, created_at REAL NOT NULL);
"""

# colunas de revisão espaçada (SRS) acrescentadas ao Caderno em bancos antigos
VOCAB_SRS = {"review_count": "INTEGER DEFAULT 0", "interval_days": "REAL DEFAULT 0", "ease": "REAL DEFAULT 2.5",
             "next_review_at": "REAL", "last_reviewed_at": "REAL"}
SRS_RATINGS = ("again", "good", "easy")
MAX_SUBS_PER_FILE = 10

DL_COLUMNS = ("id", "gid", "anilist_id", "episode_number", "title", "source_uri", "dest_dir", "status",
              "progress", "speed_bps", "eta_seconds", "selected_files", "file_path", "error", "mode", "files",
              "file_id", "total_bytes", "created_at", "updated_at", "error_code", "error_detail")
DL_JSON = ("selected_files", "files")

VOCAB_FIELDS = ("termo", "frase", "traducao", "traducao_frase", "nota", "literal", "exemplo",
                "exemplo_traducao", "idioma_origem", "idioma_destino", "pronunciacao", "fonte",
                "titulo", "tempo")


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
        for col, decl in (("error_code", "INTEGER"), ("error_detail", "TEXT")):
            if col not in have:
                self._conn.execute(f"ALTER TABLE downloads ADD COLUMN {col} {decl}")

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

    def files_prune(self, keep_ids: set[str]) -> int:
        gone = [r["id"] for r in self._exec("SELECT id FROM files") if r["id"] not in keep_ids]
        for fid in gone:
            self._exec("DELETE FROM files WHERE id=?", (fid,))
        return len(gone)

    def set_match(self, fid: str, media_id: int | None, locked: bool = True, score: float | None = None) -> bool:
        rows = self._exec("UPDATE files SET media_id=?, locked=?, score=? WHERE id=? RETURNING id",
                          (media_id, 1 if locked else 0, score, fid))
        return bool(rows)

    # ---- progresso -----------------------------------------------------
    def progress_put(self, fid: str, position: float, duration: float) -> None:
        f = self.file_get(fid) or {}
        self._exec("INSERT OR REPLACE INTO progress VALUES (?,?,?,?,?,?)",
                   (fid, f.get("media_id"), f.get("episode"), float(position), float(duration), time.time()))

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

    # ---- caderno de estudos --------------------------------------------
    def vocab_save(self, item: dict) -> dict:
        """Insere ou atualiza (mesmo termo + frase, sem diferenciar maiúsculas)."""
        data = {k: str(item.get(k) or "").strip()[:2000] for k in VOCAB_FIELDS}
        data["fonte"] = data["fonte"] or "Aiyori Hub"
        key = f"{data['termo'].casefold()}\x1f{data['frase'].casefold()}"
        now = time.time()
        with self._lock:
            self._exec("INSERT INTO vocab (id, key, data, created_at, updated_at) VALUES (?,?,?,?,?) "
                       "ON CONFLICT(key) DO UPDATE SET "
                       "data=excluded.data, updated_at=excluded.updated_at",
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
        return [self._vocab_view(r) for r in self._exec("SELECT * FROM vocab ORDER BY updated_at DESC, rowid DESC")]

    def vocab_delete(self, vocab_id: str) -> bool:
        return bool(self._exec("DELETE FROM vocab WHERE id=? RETURNING id", (vocab_id,)))

    def vocab_due(self, limit: int = 100, now: float | None = None) -> tuple[list[dict], int]:
        """Cartões vencidos (nunca revisados primeiro) e o total pendente."""
        now = time.time() if now is None else now
        where = "next_review_at IS NULL OR next_review_at <= ?"
        total = self._exec(f"SELECT COUNT(*) AS n FROM vocab WHERE {where}", (now,))[0]["n"]
        rows = self._exec(f"SELECT * FROM vocab WHERE {where} ORDER BY next_review_at IS NOT NULL, "
                          "next_review_at, created_at LIMIT ?", (now, max(1, min(int(limit), 500))))
        return [self._vocab_view(r) for r in rows], total

    def vocab_reviewed_today(self, now: float | None = None) -> int:
        """Cartões distintos revisados desde a meia-noite local (guardamos só a última revisão de cada um)."""
        t = time.localtime(time.time() if now is None else now)
        midnight = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
        return self._exec("SELECT COUNT(*) AS n FROM vocab WHERE last_reviewed_at >= ?", (midnight,))[0]["n"]

    def vocab_review(self, vocab_id: str, rating: str, now: float | None = None) -> dict | None:
        """SM-2 simplificado: again = 10 min; good = 1 d → 6 d → intervalo × facilidade; easy = mais longo."""
        if rating not in SRS_RATINGS:
            raise ValueError("avaliação inválida (again, good ou easy)")
        now = time.time() if now is None else now
        with self._lock:
            rows = self._exec("SELECT * FROM vocab WHERE id=?", (vocab_id,))
            if not rows:
                return None
            r = rows[0]
            prev, ease = float(r["interval_days"] or 0), float(r["ease"] or 2.5)
            if rating == "again":
                ease, interval, due = max(1.3, ease - 0.2), 0.0, now + 600
            else:
                if rating == "good":
                    interval = 1.0 if prev < 1 else 6.0 if prev < 6 else round(prev * ease, 1)
                else:
                    ease = min(3.5, ease + 0.15)
                    interval = 4.0 if prev < 1 else round(max(prev * ease * 1.3, prev + 1), 1)
                due = now + interval * 86400
            self._exec("UPDATE vocab SET review_count=COALESCE(review_count,0)+1, interval_days=?, ease=?, "
                       "next_review_at=?, last_reviewed_at=? WHERE id=?",
                       (interval, round(ease, 2), due, now, vocab_id))
            self._exec("INSERT INTO study_review_log (card_id, rating, reviewed_at) VALUES (?,?,?)",
                       (vocab_id, rating, now))
            return self._vocab_view(self._exec("SELECT * FROM vocab WHERE id=?", (vocab_id,))[0])

    def vocab_stats(self, now: float | None = None) -> dict:
        """Estatísticas reais do Caderno: streak de dias, taxa de acerto %, revisados hoje e dominadas."""
        now = time.time() if now is None else now
        t = time.localtime(now)
        today_ord = int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1)))
        midnight = float(today_ord)
        rows = self._exec("SELECT card_id, rating, reviewed_at FROM study_review_log ORDER BY reviewed_at DESC")
        total_cards = self._exec("SELECT COUNT(*) AS n FROM vocab")[0]["n"]
        mastered = self._exec("SELECT COUNT(*) AS n FROM vocab WHERE COALESCE(interval_days, 0) >= 14")[0]["n"]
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
        return {"id": row["id"], "anilist_id": row["anilist_id"], "source_term": row["source_term"],
                "target_term": row["target_term"], "note": row["note"] or "", "created_at": int(row["created_at"])}

    def glossary_list(self, anilist_id: int) -> list[dict]:
        return [self._gloss_view(r) for r in self._exec(
            "SELECT * FROM glossary WHERE anilist_id=? ORDER BY source_term COLLATE NOCASE", (int(anilist_id),))]

    def glossary_save(self, anilist_id: int, source: str, target: str, note: str = "") -> dict:
        with self._lock:
            self._exec("INSERT INTO glossary (anilist_id, source_term, target_term, note, created_at) "
                       "VALUES (?,?,?,?,?) ON CONFLICT (anilist_id, source_term COLLATE NOCASE) DO UPDATE SET "
                       "target_term=excluded.target_term, note=excluded.note",
                       (int(anilist_id), source, target, note, time.time()))
            row = self._exec("SELECT * FROM glossary WHERE anilist_id=? AND source_term=? COLLATE NOCASE",
                             (int(anilist_id), source))[0]
        return self._gloss_view(row)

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
        rows = self._exec("SELECT original, aux FROM sub_choice WHERE file_id=?", (fid,))
        return dict(rows[0]) if rows else {}

    def choice_set(self, fid: str, **fields) -> dict:
        cur = {**self.choice_get(fid), **{k: v for k, v in fields.items() if k in ("original", "aux")}}
        self._exec("INSERT OR REPLACE INTO sub_choice VALUES (?,?,?,?)",
                   (fid, cur.get("original"), cur.get("aux"), time.time()))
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

"""Manutenção do Hub: backup/restauração, uso de espaço e verificação de atualização (tudo local/offline-safe)."""
from __future__ import annotations

import copy
import io
import json
import re
import sqlite3
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import httpx

BACKUP_FORMAT = 1
MAX_BACKUP_BYTES = 256 * 1024 * 1024          # teto do .zip enviado e do banco descompactado
MAX_RATIO = 200                                # razão máx. descompactado/compactado (zip bomb)
ALLOWED_MEMBERS = ("hub.db", "config.json", "metadata.json")
REQUIRED_TABLES = ("media", "files", "progress", "vocab")
# config que nunca é importada de um backup (segurança/ambiente da máquina)
NEVER_RESTORE = ("host", "port", "lan_enabled")


class BackupError(ValueError):
    """Backup inválido ou inseguro (mensagem segura para mostrar ao usuário)."""


# ------------------------------------------------------------------ backup / restore
def strip_secrets(cfg: dict) -> dict:
    """Cópia da config sem chaves de LLM e de legendas (as chaves somem, não ficam vazias) nem chaves legadas."""
    out = copy.deepcopy(cfg)
    for legacy in ("aiyori", "engine"):
        out.pop(legacy, None)
    if isinstance(out.get("llm"), dict):
        out["llm"].pop("keys", None)
    if isinstance(out.get("subtitles"), dict):
        for k in [k for k in out["subtitles"] if k.endswith("_key")]:
            out["subtitles"].pop(k)
    return out


def build_backup(db, cfg: dict, version: str, include_keys: bool = False) -> bytes:
    """.zip em memória: hub.db (snapshot consistente), config.json e metadata.json."""
    with tempfile.TemporaryDirectory(prefix="aiyori-bk-") as td:
        snap = Path(td) / "hub.db"
        db.snapshot(snap)
        db_bytes = snap.read_bytes()
    meta = {"app": "aiyori-hub", "format": BACKUP_FORMAT, "version": version,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "includes_keys": bool(include_keys)}
    cfg_out = cfg if include_keys else strip_secrets(cfg)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("hub.db", db_bytes)
        z.writestr("config.json", json.dumps(cfg_out, ensure_ascii=False, indent=2))
        z.writestr("metadata.json", json.dumps(meta, ensure_ascii=False, indent=2))
    return buf.getvalue()


def _safe_member(name: str) -> bool:
    return name in ALLOWED_MEMBERS


def read_backup(raw: bytes) -> tuple[bytes, dict, dict]:
    """Valida o .zip e devolve (hub.db, config, metadata). Levanta BackupError."""
    if not raw or len(raw) > MAX_BACKUP_BYTES:
        raise BackupError("arquivo vazio ou grande demais")
    if not zipfile.is_zipfile(io.BytesIO(raw)):
        raise BackupError("não é um backup .zip válido")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            infos = z.infolist()
            for info in infos:                              # Zip Slip / caminhos: só os 3 nomes exatos
                if not _safe_member(info.filename):
                    raise BackupError(f"entrada não permitida no backup: {info.filename[:60]!r}")
                if info.file_size > MAX_BACKUP_BYTES or \
                        (info.compress_size and info.file_size / info.compress_size > MAX_RATIO and info.file_size > 1 << 20):
                    raise BackupError("backup suspeito (razão de compressão)")
            names = {i.filename for i in infos}
            if "hub.db" not in names or "metadata.json" not in names:
                raise BackupError("backup incompleto (faltam hub.db ou metadata.json)")
            db_bytes = z.read("hub.db")
            meta = json.loads(z.read("metadata.json").decode("utf-8"))
            cfg = json.loads(z.read("config.json").decode("utf-8")) if "config.json" in names else {}
    except (zipfile.BadZipFile, ValueError, UnicodeDecodeError) as e:
        if isinstance(e, BackupError):
            raise
        raise BackupError("backup corrompido") from e
    if not isinstance(meta, dict) or meta.get("app") != "aiyori-hub" or meta.get("format") != BACKUP_FORMAT:
        raise BackupError("backup de outro aplicativo ou versão incompatível")
    if not isinstance(cfg, dict):
        raise BackupError("config.json inválido")
    if len(db_bytes) > MAX_BACKUP_BYTES:
        raise BackupError("banco grande demais")
    return db_bytes, cfg, meta


def check_sqlite(db_bytes: bytes) -> None:
    """PRAGMA integrity_check + tabelas esperadas, num arquivo temporário (nunca no banco ativo)."""
    with tempfile.TemporaryDirectory(prefix="aiyori-rs-") as td:
        p = Path(td) / "candidate.db"
        p.write_bytes(db_bytes)
        try:
            con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
            try:
                rows = con.execute("PRAGMA integrity_check").fetchall()
                tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            finally:
                con.close()
        except sqlite3.DatabaseError as e:
            raise BackupError("banco do backup corrompido") from e
    if [r[0] for r in rows] != ["ok"]:
        raise BackupError("banco do backup falhou na verificação de integridade")
    missing = [t for t in REQUIRED_TABLES if t not in tables]
    if missing:
        raise BackupError("banco do backup não parece do Aiyori Hub")


def restore_backup(db, data_dir: Path, raw: bytes, save_config) -> dict:
    """Restaura banco (com cópia de segurança do atual) e config não sensível. Devolve um resumo."""
    db_bytes, cfg, meta = read_backup(raw)
    check_sqlite(db_bytes)
    safety_dir = Path(data_dir) / "backups"
    safety_dir.mkdir(parents=True, exist_ok=True)
    safety = safety_dir / f"hub-pre-restore-{time.strftime('%Y%m%d-%H%M%S')}.db"
    db.snapshot(safety)
    with tempfile.TemporaryDirectory(prefix="aiyori-rs-") as td:
        p = Path(td) / "restore.db"
        p.write_bytes(db_bytes)
        db.restore_from(p)
    patch = {k: v for k, v in cfg.items() if k not in NEVER_RESTORE}
    if patch:
        save_config(patch)
    return {"ok": True, "safety_backup": safety.name, "version": meta.get("version", ""),
            "created_at": meta.get("created_at", "")}


# ------------------------------------------------------------------ espaço em disco
def dir_size(path: Path) -> int:
    total = 0
    try:
        for p in Path(path).rglob("*"):
            try:
                if p.is_file() and not p.is_symlink():
                    total += p.stat().st_size
            except OSError:
                continue
    except OSError:
        pass
    return total


def storage_stats(data_dir: Path, cache_dir: Path) -> dict:
    return {
        "video_cache": dir_size(cache_dir / "play"),
        "tts_cache": dir_size(cache_dir / "tts"),
        "kokoro_models": dir_size(data_dir / "models" / "kokoro"),
        "logs": dir_size(data_dir / "logs"),
    }


# ------------------------------------------------------------------ atualização
_SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)")
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
CACHE_TTL = 6 * 3600


def parse_semver(text: str) -> tuple[int, int, int] | None:
    m = _SEMVER.match((text or "").strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


async def check_update(repo: str, current: str, transport, cache: dict) -> dict:
    """Consulta a release mais recente no GitHub. Falha sempre em silêncio (available=False)."""
    base = {"available": False, "current": current, "latest": "", "url": ""}
    if not repo or not _REPO.match(repo) or any(part in (".", "..") for part in repo.split("/")):
        return base
    now = time.time()
    hit = cache.get(repo)
    if hit and now - hit[0] < CACHE_TTL:
        return hit[1]
    result = base
    try:
        async with httpx.AsyncClient(transport=transport, timeout=4.0, follow_redirects=False,
                                     headers={"Accept": "application/vnd.github+json", "User-Agent": "aiyori-hub"}) as c:
            r = await c.get(f"https://api.github.com/repos/{repo}/releases/latest")
        if r.status_code == 200:
            data = r.json()
            tag = str(data.get("tag_name", ""))
            latest, cur = parse_semver(tag), parse_semver(current)
            url = str(data.get("html_url", ""))
            if latest and cur and latest > cur and url.startswith("https://github.com/"):
                result = {"available": True, "current": current, "latest": tag.lstrip("v"), "url": url}
    except Exception:                                       # offline, timeout, JSON ruim: silêncio
        result = base
    cache[repo] = (now, result)
    return result

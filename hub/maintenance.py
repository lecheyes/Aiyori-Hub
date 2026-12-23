"""Manutenção do Hub: backup/restauração, uso de espaço e verificação de atualização (tudo local/offline-safe)."""
from __future__ import annotations

import copy
import io
import json
import os
import platform
import re
import sqlite3
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from .httpclient import async_client

BACKUP_FORMAT = 1
MAX_BACKUP_BYTES = 256 * 1024 * 1024          # teto do .zip enviado e do banco descompactado
MAX_RATIO = 200                                # razão máx. descompactado/compactado (zip bomb)
ALLOWED_MEMBERS = ("hub.db", "config.json", "metadata.json")
PROVIDER_MEMBER_RX = re.compile(r"^providers/[a-z0-9][a-z0-9_-]{1,39}\.json$")
MAX_PROVIDER_FILES = 100
MAX_PROVIDER_BYTES = 256 * 1024
REQUIRED_TABLES = ("media", "files", "progress", "vocab")
# config que nunca é importada de um backup (segurança/ambiente da máquina)
NEVER_RESTORE = ("host", "port", "lan_enabled")


class BackupError(ValueError):
    """Backup inválido ou inseguro (mensagem segura para mostrar ao usuário)."""


# ------------------------------------------------------------------ backup / restore
def strip_secrets(cfg: dict) -> dict:
    """Cópia da config sem chaves de LLM, legendas, TMDB e Discord client_id nem chaves legadas."""
    out = copy.deepcopy(cfg)
    for legacy in ("aiyori", "engine"):
        out.pop(legacy, None)
    if isinstance(out.get("llm"), dict):
        out["llm"].pop("keys", None)
        out["llm"].pop("local_ai_api_key", None)
    if isinstance(out.get("subtitles"), dict):
        for k in [k for k in out["subtitles"] if k.endswith("_key")]:
            out["subtitles"].pop(k)
    if isinstance(out.get("tmdb"), dict):
        out["tmdb"].pop("api_key", None)
    if isinstance(out.get("anilist"), dict):
        out["anilist"].pop("token", None)
        out["anilist"].pop("client_id", None)
    if isinstance(out.get("discord_rpc"), dict):
        out["discord_rpc"].pop("client_id", None)
    return out


def _collect_providers(providers_dir: Path | None, include_keys: bool) -> list[tuple[str, bytes]]:
    if not providers_dir or not providers_dir.is_dir() or providers_dir.is_symlink():
        return []
    out: list[tuple[str, bytes]] = []
    for p in sorted(providers_dir.glob("*.json"))[:MAX_PROVIDER_FILES]:
        member = f"providers/{p.name}"
        if p.is_symlink() or not p.is_file() or not PROVIDER_MEMBER_RX.fullmatch(member):
            continue
        try:
            raw = p.read_bytes()
            if len(raw) > MAX_PROVIDER_BYTES:
                continue
            data = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        if not include_keys:
            data = copy.deepcopy(data)
            data.pop("apikey", None)
        out.append((member, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")))
    return out


def _redact_addons(snap: Path) -> None:
    """URL de addon configurado carrega o token no caminho: fica fora do backup sem segredos."""
    from .plugins import is_tokenized_url, strip_manifest_secrets

    con = sqlite3.connect(str(snap))
    try:
        for aid, url in con.execute("SELECT id, url FROM stremio_addons").fetchall():
            parts = urlsplit(url)
            if parts.path != "/manifest.json" or parts.query:
                con.execute("DELETE FROM stremio_addons WHERE id=?", (aid,))
        con.execute("DELETE FROM stremio_cache WHERE key!='seeded'")
        try:
            con.execute("DELETE FROM app_settings WHERE key IN ('anilist_token', 'anilist_client_id')")
        except sqlite3.OperationalError:
            pass
        try:
            rows = con.execute("SELECT id, manifest_url, manifest_json FROM installed_plugins").fetchall()
            for pid, murl, mjson in rows:
                try:
                    mdata = json.loads(mjson or "{}")
                    if not isinstance(mdata, dict):
                        mdata = {}
                except ValueError:
                    mdata = {}
                adapter = str(mdata.get("adapter") or "")
                clean_m = strip_manifest_secrets(mdata)
                clean_url = "" if is_tokenized_url(murl or "", adapter) else (murl or "")
                con.execute(
                    "UPDATE installed_plugins SET manifest_url=?, manifest_json=? WHERE id=?",
                    (clean_url, json.dumps(clean_m, ensure_ascii=False), pid),
                )
        except sqlite3.OperationalError:
            pass
        con.commit()
        con.execute("VACUUM")
    finally:
        con.close()


def build_backup(db, cfg: dict, version: str, include_keys: bool = False,
                 providers_dir: Path | None = None) -> bytes:
    """.zip em memória: hub.db (snapshot consistente), config.json, metadata.json e providers/*.json."""
    with tempfile.TemporaryDirectory(prefix="aiyori-bk-") as td:
        snap = Path(td) / "hub.db"
        db.snapshot(snap)
        if not include_keys:
            _redact_addons(snap)
        db_bytes = snap.read_bytes()
    meta = {"app": "aiyori-hub", "format": BACKUP_FORMAT, "version": version,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "includes_keys": bool(include_keys)}
    cfg_out = cfg if include_keys else strip_secrets(cfg)
    provs = _collect_providers(providers_dir, include_keys)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("hub.db", db_bytes)
        z.writestr("config.json", json.dumps(cfg_out, ensure_ascii=False, indent=2))
        z.writestr("metadata.json", json.dumps(meta, ensure_ascii=False, indent=2))
        for member, payload in provs:
            z.writestr(member, payload)
    return buf.getvalue()


def _safe_member(name: str) -> bool:
    return name in ALLOWED_MEMBERS or bool(PROVIDER_MEMBER_RX.fullmatch(name))


def _read_backup_full(raw: bytes) -> tuple[bytes, dict, dict, dict[str, dict]]:
    """Valida o .zip e devolve (hub.db, config, metadata, providers). Levanta BackupError."""
    if not raw or len(raw) > MAX_BACKUP_BYTES:
        raise BackupError("arquivo vazio ou grande demais")
    if not zipfile.is_zipfile(io.BytesIO(raw)):
        raise BackupError("não é um backup .zip válido")
    providers: dict[str, dict] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            infos = z.infolist()
            prov_count = 0
            for info in infos:                              # Zip Slip / caminhos: só nomes permitidos
                if not _safe_member(info.filename):
                    raise BackupError(f"entrada não permitida no backup: {info.filename[:60]!r}")
                is_prov = info.filename.startswith("providers/")
                if is_prov:
                    prov_count += 1
                    if prov_count > MAX_PROVIDER_FILES or info.file_size > MAX_PROVIDER_BYTES:
                        raise BackupError("provedores demais ou grandes demais no backup")
                if info.file_size > MAX_BACKUP_BYTES or \
                        (info.compress_size and info.file_size / info.compress_size > MAX_RATIO and info.file_size > 1 << 20):
                    raise BackupError("backup suspeito (razão de compressão)")
            names = {i.filename for i in infos}
            if "hub.db" not in names or "metadata.json" not in names:
                raise BackupError("backup incompleto (faltam hub.db ou metadata.json)")
            db_bytes = z.read("hub.db")
            meta = json.loads(z.read("metadata.json").decode("utf-8"))
            cfg = json.loads(z.read("config.json").decode("utf-8")) if "config.json" in names else {}
            for name in sorted(n for n in names if n.startswith("providers/")):
                pdata = json.loads(z.read(name).decode("utf-8"))
                if not isinstance(pdata, dict):
                    raise BackupError(f"provedor inválido no backup: {name}")
                providers[Path(name).name] = pdata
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
    return db_bytes, cfg, meta, providers


def read_backup(raw: bytes) -> tuple[bytes, dict, dict]:
    """Valida o .zip e devolve (hub.db, config, metadata). Levanta BackupError."""
    db_bytes, cfg, meta, _ = _read_backup_full(raw)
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
    """Restaura banco (com cópia de segurança do atual), config não sensível e provedores. Devolve um resumo."""
    db_bytes, cfg, meta, providers = _read_backup_full(raw)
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
    restored_providers = 0
    if providers:
        pdir = Path(data_dir) / "providers"
        pdir.mkdir(parents=True, exist_ok=True)
        for fname, pdata in providers.items():
            dst = pdir / fname
            if dst.is_symlink():
                continue
            tmp = pdir / f".{fname}.tmp"
            tmp.write_text(json.dumps(pdata, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(dst)
            restored_providers += 1
    return {"ok": True, "safety_backup": safety.name, "version": meta.get("version", ""),
            "created_at": meta.get("created_at", ""), "providers": restored_providers}


# ------------------------------------------------------------------ limpeza de assistidos
def _has_symlink_to_root(path: Path, root: Path) -> bool:
    """True se `path` ou qualquer pasta pai até `root` for symlink (bloqueia escape da pasta de downloads)."""
    cur = path
    while True:
        try:
            if cur.is_symlink():
                return True
        except OSError:
            return True
        if cur == root or cur.parent == cur:
            break
        cur = cur.parent
    return False


def watched_download_candidates(db, downloads_root: Path, busy_fids: set[str] | None = None,
                                busy_paths: set[Path] | None = None, threshold: float = 0.90) -> list[dict]:
    """Arquivos assistidos (>= 90%) estritamente dentro de `downloads_root`, sem symlinks e fora de uso."""
    if not downloads_root or downloads_root.is_symlink() or not downloads_root.is_dir():
        return []
    try:
        root = downloads_root.resolve(strict=True)
    except OSError:
        return []
    bfids = busy_fids or set()
    bpaths = busy_paths or set()
    out: list[dict] = []
    for row in db.watched_files(threshold):
        fid = row["id"]
        if fid in bfids:
            continue
        raw_p = Path(row["path"])
        try:
            if not raw_p.exists() or raw_p.is_symlink() or not raw_p.is_file():
                continue
            real = raw_p.resolve(strict=True)
            if not real.is_relative_to(root) or real == root:
                continue
            # verifica symlinks no caminho absoluto original e relativo até root
            if _has_symlink_to_root(raw_p, downloads_root) or _has_symlink_to_root(raw_p, root):
                continue
            if real in bpaths:
                continue
            size = real.stat().st_size
        except OSError:
            continue
        out.append({"id": fid, "path": real, "size": size})
    return out


def watched_cleanup_preview(db, downloads_root: Path, busy_fids: set[str] | None = None,
                            busy_paths: set[Path] | None = None, threshold: float = 0.90) -> dict:
    cands = watched_download_candidates(db, downloads_root, busy_fids, busy_paths, threshold)
    return {"count": len(cands), "bytes": sum(c["size"] for c in cands)}


def clean_watched_downloads(db, downloads_root: Path, busy_fids: set[str] | None = None,
                            busy_paths: set[Path] | None = None, threshold: float = 0.90) -> dict:
    """Apaga arquivos assistidos dentro de `downloads_root`, preservando `progress` no SQLite."""
    cands = watched_download_candidates(db, downloads_root, busy_fids, busy_paths, threshold)
    removed = freed = skipped = 0
    root = downloads_root.resolve(strict=False)
    for c in cands:
        p: Path = c["path"]
        try:
            p.unlink()
            db.file_delete(c["id"])
            removed += 1
            freed += c["size"]
            # remove subpasta vazia do anime estritamente dentro de downloads_root
            parent = p.parent
            while parent != root and parent.is_relative_to(root):
                try:
                    parent.rmdir()
                    parent = parent.parent
                except OSError:
                    break
        except OSError:
            skipped += 1
    rem = watched_cleanup_preview(db, downloads_root, busy_fids, busy_paths, threshold)
    return {"removed": removed, "freed_bytes": freed, "skipped": skipped,
            "count": rem["count"], "bytes": rem["bytes"]}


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


# ------------------------------------------------------------------ pacote de diagnóstico sanitizado
_SENSITIVE_KEY_RX = re.compile(r"(key|token|secret|password|passwd|cookie|pin|client_id|auth)", re.I)
_LOG_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{6,}"), r"\1<REDACTED>"),
    (re.compile(r"""(?i)((?:api[_-]?key|apikey|token|secret|password|passwd|pin|cookie|aiyori_lan)\s*[=:]\s*["']?)([^\s&;,"']+)"""), r"\1<REDACTED>"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{16,}\b"), "<REDACTED>"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"), "<REDACTED>"),
    (re.compile(r"\bgsk_[A-Za-z0-9_-]{12,}\b"), "<REDACTED>"),
    (re.compile(r"\bxai-[A-Za-z0-9_-]{12,}\b"), "<REDACTED>"),
    (re.compile(r"\bghp_[A-Za-z0-9_-]{12,}\b"), "<REDACTED>"),
)


def _default_home_paths() -> tuple[str, ...]:
    cands: list[str] = []
    for raw in (str(Path.home()), os.environ.get("USERPROFILE", ""), os.environ.get("HOME", "")):
        p = str(raw or "").strip().rstrip("\\/")
        if len(p) >= 4 and p not in cands:
            cands.append(p)
    cands.sort(key=len, reverse=True)
    return tuple(cands)


def redact_text(
    text: str,
    *,
    home_paths: tuple[str, ...] | None = None,
    extra_secrets: tuple[str, ...] = (),
) -> str:
    """Mascara tokens, chaves, segredos extras e diretórios do usuário em texto/logs."""
    out = str(text or "")
    if not out:
        return ""
    for sec in sorted({s for s in extra_secrets if isinstance(s, str) and len(s) >= 4}, key=len, reverse=True):
        out = out.replace(sec, "<REDACTED>")
    for rx, repl in _LOG_SECRET_PATTERNS:
        out = rx.sub(repl, out)
    homes = _default_home_paths() if home_paths is None else tuple(
        sorted({str(h).strip().rstrip("\\/") for h in home_paths if h and len(str(h).strip().rstrip("\\/")) >= 4},
               key=len, reverse=True)
    )
    for home in homes:
        for variant in {home, home.replace("\\", "/"), home.replace("/", "\\")}:
            out = re.sub(re.escape(variant), "<HOME>", out, flags=re.I)
    return out


def _collect_secret_values(obj, *, key_hint: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            ks = str(k)
            found.extend(_collect_secret_values(v, key_hint=ks if (_SENSITIVE_KEY_RX.search(ks) or ks.lower() == "lan_https_url") else key_hint))
    elif isinstance(obj, list):
        for item in obj:
            found.extend(_collect_secret_values(item, key_hint=key_hint))
    elif isinstance(obj, str) and key_hint and len(obj.strip()) >= 4:
        found.append(obj.strip())
    return found


def sanitize_config_for_diagnostics(cfg: dict, *, home_paths: tuple[str, ...] | None = None) -> dict:
    """Cópia recursivamente sanitizada de `config.json` (sem chaves, tokens, PINs, URLs privadas nem `<HOME>`)."""
    def _clean(val, key: str = ""):
        kl = key.lower()
        if kl == "lan_https_url":
            return "<REDACTED_URL>" if val else ""
        if key and _SENSITIVE_KEY_RX.search(key):
            if isinstance(val, dict):
                return {str(k): ("<REDACTED>" if v not in ("", None, False, [], {}) else v) for k, v in val.items()}
            if isinstance(val, list):
                return ["<REDACTED>" if x not in ("", None) else x for x in val]
            return "<REDACTED>" if val not in ("", None, False) else val
        if isinstance(val, dict):
            return {str(k): _clean(v, str(k)) for k, v in val.items()}
        if isinstance(val, list):
            return [_clean(x) for x in val]
        if isinstance(val, str):
            return redact_text(val, home_paths=home_paths)
        return val

    return _clean(cfg if isinstance(cfg, dict) else {})


def _read_tail_lines(path: Path, max_lines: int) -> str:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = raw.splitlines()
    if max_lines > 0 and len(lines) > max_lines:
        lines = lines[-max_lines:]
    return "\n".join(lines) + ("\n" if lines else "")


def build_diagnostics_zip(
    *,
    db,
    cfg: dict,
    version: str,
    data_dir: Path,
    cache_dir: Path,
    tools: dict[str, dict] | None = None,
    log_file: Path | None = None,
    max_log_lines: int = 1000,
    home_paths: tuple[str, ...] | None = None,
) -> bytes:
    """Gera pacote `.zip` sanitizado (sem `hub.db`, `lan_pairing.json`, mídias ou segredos)."""
    data_dir = Path(data_dir)
    cache_dir = Path(cache_dir)
    extra_secrets: list[str] = _collect_secret_values(cfg)
    try:
        for skey in ("anilist_token", "anilist_client_id"):
            sval = str(db.setting_get(skey) or "").strip()
            if len(sval) >= 4:
                extra_secrets.append(sval)
    except Exception:  # noqa: BLE001
        pass
    try:
        from .plugins import extract_manifest_secrets

        for p in db.plugins_list():
            m = p.get("manifest") if isinstance(p.get("manifest"), dict) else {}
            extra_secrets.extend(extract_manifest_secrets(m))
    except Exception:  # noqa: BLE001
        pass

    pairing_path = data_dir / "lan_pairing.json"
    if pairing_path.is_file() and not pairing_path.is_symlink():
        try:
            pdata = json.loads(pairing_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(pdata, dict):
                for key in ("token", "pin"):
                    val = str(pdata.get(key) or "").strip()
                    if len(val) >= 4:
                        extra_secrets.append(val)
                sessions = pdata.get("sessions")
                if isinstance(sessions, dict):
                    for sid in sessions:
                        sval = str(sid or "").strip()
                        if len(sval) >= 4:
                            extra_secrets.append(sval)
                elif isinstance(sessions, list):
                    for item in sessions:
                        if isinstance(item, str) and len(item.strip()) >= 4:
                            extra_secrets.append(item.strip())
                        elif isinstance(item, dict):
                            extra_secrets.extend(_collect_secret_values(item, key_hint="token"))
        except (OSError, ValueError):
            pass

    sec_tuple = tuple(extra_secrets)

    safe_tools: dict[str, dict] = {}
    for name, info in (tools or {}).items():
        if not isinstance(info, dict):
            continue
        safe_tools[str(name)] = {
            str(k): (redact_text(v, home_paths=home_paths, extra_secrets=sec_tuple) if isinstance(v, str) else v)
            for k, v in info.items()
        }

    try:
        db_counts = db.table_counts()
    except Exception:  # noqa: BLE001
        db_counts = {}

    system_info = {
        "app": "aiyori-hub",
        "version": version,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "python": platform.python_version(),
        "os": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
        },
        "tools": safe_tools,
        "db_counts": db_counts,
        "storage": storage_stats(data_dir, cache_dir),
    }

    cfg_sanitized = sanitize_config_for_diagnostics(cfg, home_paths=home_paths)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("system.json", json.dumps(system_info, ensure_ascii=False, indent=2))
        z.writestr("config_sanitized.json", json.dumps(cfg_sanitized, ensure_ascii=False, indent=2))
        target_log = Path(log_file) if log_file is not None else (data_dir / "logs" / "hub.log")
        if target_log.is_file() and not target_log.is_symlink():
            tail = _read_tail_lines(target_log, max_log_lines)
            if tail:
                z.writestr("logs/hub.log", redact_text(tail, home_paths=home_paths, extra_secrets=sec_tuple))
    return buf.getvalue()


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
        async with async_client(transport=transport, timeout=4.0, follow_redirects=False,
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

"""Consolidates multi-OS Tauri v2 release artifacts into latest.json and SHA256SUMS.txt.

Usage:
    python scripts/build_release_manifest.py \
        --input-dir raw-artifacts \
        --output-dir release-artifacts \
        --repo owner/repo \
        --version 3.0.0 \
        --tag v3.0.0
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

ARTIFACT_SUFFIXES: tuple[str, ...] = (
    "-setup.exe",
    ".AppImage.tar.gz",
    ".AppImage",
    ".deb",
    ".dmg",
    ".app.tar.gz",
)

PLATFORM_PRIORITY: dict[str, tuple[str, ...]] = {
    "windows-x86_64": ("-setup.exe",),
    "linux-x86_64": (".AppImage.tar.gz", ".AppImage"),
    "darwin-aarch64": (".app.tar.gz",),
}


def normalize_artifact_name(name: str) -> str:
    """Replaces whitespace runs with dots and rejects any remaining whitespace or %20."""
    raw = Path(name).name.strip()
    if not raw:
        raise ValueError("Artifact filename cannot be empty.")
    normalized = re.sub(r"\s+", ".", raw)
    normalized = re.sub(r"\.{2,}", ".", normalized)
    if any(ch.isspace() for ch in normalized) or "%20" in normalized:
        raise ValueError(f"Normalized artifact filename is invalid: {normalized!r}")
    return normalized


def is_release_artifact(filename: str) -> bool:
    """Returns True when filename matches a supported desktop bundle or its .sig file."""
    base = filename[:-4] if filename.endswith(".sig") else filename
    return any(base.endswith(suffix) for suffix in ARTIFACT_SUFFIXES)


def detect_updater_platform(filename: str) -> str | None:
    """Maps a bundle artifact filename to its Tauri v2 updater platform key."""
    if filename.endswith(".sig"):
        return None
    if filename.endswith("-setup.exe"):
        return "windows-x86_64"
    if filename.endswith(".AppImage.tar.gz") or filename.endswith(".AppImage"):
        return "linux-x86_64"
    if filename.endswith(".app.tar.gz"):
        return "darwin-aarch64"
    return None


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().lower()


def _pick_preferred_artifact(platform: str, candidates: list[str]) -> str | None:
    if not candidates:
        return None
    preferred_suffixes = PLATFORM_PRIORITY.get(platform, ())
    for suffix in preferred_suffixes:
        matches = sorted(c for c in candidates if c.endswith(suffix))
        if matches:
            return matches[0]
    return sorted(candidates)[0]


def build_manifest(
    *,
    input_dir: Path,
    output_dir: Path,
    repo: str,
    version: str,
    tag: str,
    pub_date: str | None = None,
) -> dict:
    """Copies normalized artifacts to output_dir and writes latest.json and SHA256SUMS.txt."""
    if not input_dir.is_dir():
        raise FileNotFoundError(f"Input directory not found: {input_dir}")
    clean_repo = repo.strip().strip("/")
    clean_version = version.strip()
    clean_tag = tag.strip()
    if not clean_repo or "/" not in clean_repo:
        raise ValueError(f"Invalid repository identifier: {repo!r}")
    if not clean_version:
        raise ValueError("Version cannot be empty.")
    if not clean_tag:
        clean_tag = f"v{clean_version}"

    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    copied_names: set[str] = set()
    for src in sorted(p for p in input_dir.rglob("*") if p.is_file()):
        if not is_release_artifact(src.name):
            continue
        norm = normalize_artifact_name(src.name)
        dest = output_dir / norm
        shutil.copy2(src, dest)
        copied_names.add(norm)

    if not copied_names:
        raise FileNotFoundError(f"No release artifacts found under {input_dir}")

    signed_by_platform: dict[str, list[str]] = {}
    for name in sorted(copied_names):
        platform = detect_updater_platform(name)
        if not platform:
            continue
        sig_name = f"{name}.sig"
        if sig_name not in copied_names:
            continue
        signed_by_platform.setdefault(platform, []).append(name)

    timestamp = pub_date or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    platforms: dict[str, dict[str, str]] = {}
    for platform in ("windows-x86_64", "linux-x86_64", "darwin-aarch64"):
        chosen = _pick_preferred_artifact(platform, signed_by_platform.get(platform, []))
        if not chosen:
            continue
        sig_text = (output_dir / f"{chosen}.sig").read_text(encoding="utf-8").strip()
        if not sig_text:
            raise ValueError(f"Signature file is empty: {chosen}.sig")
        url = f"https://github.com/{clean_repo}/releases/download/{clean_tag}/{chosen}"
        if any(ch.isspace() for ch in url) or "%20" in url:
            raise ValueError(f"Download URL contains invalid whitespace encoding: {url!r}")
        platforms[platform] = {
            "signature": sig_text,
            "url": url,
        }

    latest: dict | None = None
    if platforms:
        latest = {
            "version": clean_version,
            "notes": f"Aiyori Hub {clean_tag}",
            "pub_date": timestamp,
            "platforms": platforms,
        }
        (output_dir / "latest.json").write_text(
            json.dumps(latest, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    sum_lines: list[str] = []
    for path in sorted(p for p in output_dir.iterdir() if p.is_file() and p.name != "SHA256SUMS.txt"):
        sum_lines.append(f"{_sha256_file(path)}  {path.name}")
    (output_dir / "SHA256SUMS.txt").write_text("\n".join(sum_lines) + "\n", encoding="utf-8")

    return {
        "files": sorted(p.name for p in output_dir.iterdir() if p.is_file()),
        "latest": latest,
        "checksums": sum_lines,
    }


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Consolidate multi-OS release artifacts, latest.json and SHA256SUMS.txt.")
    ap.add_argument("--input-dir", required=True, type=Path)
    ap.add_argument("--output-dir", required=True, type=Path)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--version", required=True)
    ap.add_argument("--tag", default="")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    tag = args.tag or f"v{args.version}"
    result = build_manifest(
        input_dir=args.input_dir,
        output_dir=args.output_dir,
        repo=args.repo,
        version=args.version,
        tag=tag,
    )
    print(f"Generated {len(result['files'])} release files.")
    if result["latest"]:
        print(f"Updater platforms: {', '.join(result['latest']['platforms'].keys())}")
    else:
        print("No signed updater artifacts found; latest.json skipped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Baixa o aria2c.exe oficial (release mais recente de github.com/aria2/aria2) para bin/aria2c.exe.

Uso: venv\\Scripts\\python.exe tools\\instalar_aria2.py
Só Windows 64 bits. Nada é executado: o zip é lido em memória e apenas o aria2c.exe é gravado.
"""
from __future__ import annotations

import io
import re
import shutil
import sys
import zipfile
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.github.com/repos/aria2/aria2/releases/latest"
ASSET = re.compile(r"^aria2-[\d.]+-win-64bit-build\d+\.zip$")


def main() -> int:
    dest = ROOT / "bin" / "aria2c.exe"
    if dest.is_file() and "--force" not in sys.argv:
        print(f"aria2c já instalado em {dest} (use --force para baixar de novo)")
        return 0
    with httpx.Client(timeout=60, follow_redirects=True, headers={"User-Agent": "AiyoriHub-installer"}) as c:
        rel = c.get(API)
        rel.raise_for_status()
        assets = [a for a in rel.json().get("assets", []) if ASSET.match(a.get("name", ""))]
        if not assets:
            print("Nenhum pacote win-64bit encontrado na release mais recente.")
            return 1
        url = assets[0]["browser_download_url"]
        if not url.startswith("https://github.com/aria2/aria2/releases/download/"):
            print("URL de download inesperada; abortado.")
            return 1
        print(f"Baixando {assets[0]['name']}…")
        data = c.get(url).content
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        member = next((n for n in z.namelist() if n.lower().endswith("/aria2c.exe") or n.lower() == "aria2c.exe"), None)
        if not member:
            print("aria2c.exe não está no pacote.")
            return 1
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".part")
        tmp.write_bytes(z.read(member))
        tmp.replace(dest)
    print(f"OK: {dest}")
    return 0


def run() -> int:
    """Falha amigável (sem traceback): o instalador do Hub segue mesmo offline."""
    if shutil.which("aria2c") and "--force" not in sys.argv:
        print(f"aria2c já disponível no PATH ({shutil.which('aria2c')}); nada a fazer.")
        return 0
    try:
        return main()
    except (httpx.HTTPError, OSError, zipfile.BadZipFile, ValueError, KeyError) as e:
        print(f"Não foi possível baixar o aria2c agora ({e.__class__.__name__}). "
              "Verifique a internet e rode de novo: venv\\Scripts\\python.exe tools\\instalar_aria2.py")
        return 1


if __name__ == "__main__":
    sys.exit(run())

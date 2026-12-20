"""Cria atalho nativo ``.lnk`` do Aiyori Hub apontando para ``pythonw.exe -m hub.tray`` (sem CMD)."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hub import tray as traymod

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _get_special_folder(name: str, fallback: Path) -> Path:
    if sys.platform != "win32":
        return fallback
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", f"[Environment]::GetFolderPath('{name}')"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
            creationflags=_NO_WINDOW,
        )
        out = res.stdout.strip()
        if out:
            return Path(out)
    except (OSError, subprocess.SubprocessError):
        pass
    return fallback


def resolve_desktop_dir() -> Path:
    return _get_special_folder("Desktop", Path.home() / "Desktop")


def resolve_start_menu_dir() -> Path:
    return _get_special_folder(
        "Programs",
        Path(os.environ.get("APPDATA") or Path.home()) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    )


def create_shortcut(
    lnk_path: Path,
    target: Path,
    arguments: str,
    working_dir: Path,
    icon_path: Path,
    description: str = "Aiyori Hub",
) -> Path:
    """Cria ou atualiza um atalho ``.lnk`` usando ``WScript.Shell`` sem interpolar caminhos no script."""
    lnk_path = Path(lnk_path)
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update(
        {
            "AIYORI_LNK_PATH": str(lnk_path),
            "AIYORI_LNK_TARGET": str(target),
            "AIYORI_LNK_ARGS": arguments,
            "AIYORI_LNK_WORKDIR": str(working_dir),
            "AIYORI_LNK_ICON": str(icon_path),
            "AIYORI_LNK_DESC": description,
        }
    )
    ps_script = (
        "$ErrorActionPreference='Stop';"
        "$ws=New-Object -ComObject WScript.Shell;"
        "$sc=$ws.CreateShortcut($env:AIYORI_LNK_PATH);"
        "$sc.TargetPath=$env:AIYORI_LNK_TARGET;"
        "$sc.Arguments=$env:AIYORI_LNK_ARGS;"
        "$sc.WorkingDirectory=$env:AIYORI_LNK_WORKDIR;"
        "$sc.IconLocation=$env:AIYORI_LNK_ICON + ',0';"
        "$sc.Description=$env:AIYORI_LNK_DESC;"
        "$sc.WindowStyle=7;"
        "$sc.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        env=env,
        check=True,
        timeout=15,
        creationflags=_NO_WINDOW,
    )
    return lnk_path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Cria atalho nativo do Aiyori Hub")
    ap.add_argument("--output", default="", help="Caminho exato do arquivo .lnk a criar")
    ap.add_argument("--desktop", action="store_true", help="Criar atalho na Área de Trabalho")
    ap.add_argument("--start-menu", action="store_true", help="Criar atalho também no Menu Iniciar")
    args = ap.parse_args(argv)

    if sys.platform != "win32":
        print("[Aiyori Hub] Atalho .lnk disponível apenas no Windows.")
        return 0

    pythonw = ROOT / "venv" / "Scripts" / "pythonw.exe"
    if not pythonw.is_file():
        print(f"ERRO: {pythonw} nao encontrado. Execute 1_Instalar.bat primeiro.")
        return 1

    icon_path = traymod.ensure_ico()
    targets: list[Path] = []
    if args.output:
        targets.append(Path(args.output))
    else:
        targets.append(resolve_desktop_dir() / "Aiyori Hub.lnk")
        if args.start_menu:
            targets.append(resolve_start_menu_dir() / "Aiyori Hub.lnk")

    for lnk in targets:
        created = create_shortcut(
            lnk_path=lnk,
            target=pythonw,
            arguments="-m hub.tray",
            working_dir=ROOT,
            icon_path=icon_path,
            description="Aiyori Hub",
        )
        print(f"[Aiyori Hub] Atalho criado: {created}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

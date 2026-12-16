#!/usr/bin/env python3
"""Pokretanje aplikacije jednom naredbom: python3 pokreni.py

Skripta sama:
  1. stvori virtualno okruženje .venv (ako ne postoji),
  2. instalira aplikaciju i ovisnosti (prvi put i nakon promjene pyproject.toml),
  3. napravi probnu bazu demo.db s izvodima (ako ne postoji),
  4. pokrene sučelje u pregledniku (http://localhost:8501).

Mogućnosti:
  python3 pokreni.py                 sučelje nad probnom bazom demo.db
  python3 pokreni.py --novi-demo     obriši demo.db i demo_izvodi/ pa ih napravi ponovno
  python3 pokreni.py --baza moja.db  sučelje nad drugom bazom (bez probnih podataka)
  python3 pokreni.py --testovi       samo pokreni automatske testove
  python3 pokreni.py --port 8502     drugi port

Radi na Linuxu, macOS-u i Windowsima (python umjesto python3).
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
STAMP = VENV / ".instalirano"
DEMO_DB = ROOT / "demo.db"
DEMO_FOLDER = ROOT / "demo_izvodi"


def say(text: str) -> None:
    print(f"==> {text}", flush=True)


def venv_python() -> Path:
    if os.name == "nt":
        return VENV / "Scripts" / "python.exe"
    return VENV / "bin" / "python"


def clean_env() -> dict:
    """Okruženje bez PYTHONPATH-a (npr. ROS ga postavlja, a njegovi paketi smetaju)."""
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    return env


def run(*args, check: bool = True) -> int:
    result = subprocess.run([str(a) for a in args], cwd=ROOT, env=clean_env())
    if check and result.returncode != 0:
        sys.exit(f"Greška: naredba nije uspjela ({' '.join(str(a) for a in args[:4])} ...)")
    return result.returncode


def ensure_venv() -> None:
    if venv_python().exists():
        return
    say("Stvaram virtualno okruženje .venv")
    run(sys.executable, "-m", "venv", VENV)


def ensure_installed() -> None:
    """Instalira ako još nije ili ako se pyproject.toml promijenio od zadnje instalacije."""
    pyproject = ROOT / "pyproject.toml"
    if STAMP.exists() and STAMP.stat().st_mtime >= pyproject.stat().st_mtime:
        return
    say("Instaliram aplikaciju i ovisnosti (prvi put može potrajati minutu-dvije)")
    run(venv_python(), "-m", "pip", "install", "--quiet", "--upgrade", "pip")
    run(venv_python(), "-m", "pip", "install", "--quiet", "-e", ".[dev]")
    STAMP.touch()


def fin(*args) -> int:
    return run(venv_python(), "-m", "financije", *args, check=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="Pokreće aplikaciju Money-Manager.")
    parser.add_argument("--baza", type=Path, help="Baza nad kojom se otvara sučelje (zadano: demo.db).")
    parser.add_argument("--novi-demo", action="store_true", help="Ponovno napravi probnu bazu i izvode.")
    parser.add_argument("--testovi", action="store_true", help="Samo pokreni automatske testove.")
    parser.add_argument("--port", type=int, default=8501, help="Port sučelja (zadano 8501).")
    args = parser.parse_args()

    if sys.version_info < (3, 12):
        sys.exit(f"Potreban je Python 3.12 ili noviji (pokrenut je {sys.version.split()[0]}).")

    ensure_venv()
    ensure_installed()

    if args.testovi:
        say("Pokrećem testove")
        sys.exit(run(venv_python(), "-m", "pytest", check=False))

    db = args.baza.resolve() if args.baza else DEMO_DB
    if db == DEMO_DB:
        if args.novi_demo:
            say("Brišem staru probnu bazu i izvode")
            DEMO_DB.unlink(missing_ok=True)
            shutil.rmtree(DEMO_FOLDER, ignore_errors=True)
        if not DEMO_DB.exists():
            say("Stvaram probnu bazu demo.db s izvodima za zadnjih 6 mjeseci")
            if fin("--db", DEMO_DB, "demo", "--mapa", DEMO_FOLDER) != 0:
                sys.exit("Greška: probni podaci nisu napravljeni.")

    say(f"Pokrećem sučelje: http://localhost:{args.port}  (zaustavljanje: Ctrl+C)")
    try:
        fin("--db", db, "ui", "--port", args.port)
    except KeyboardInterrupt:
        pass
    say("Sučelje je zaustavljeno.")


if __name__ == "__main__":
    main()

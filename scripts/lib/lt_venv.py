"""The Python environment for Locust: .venv with the pinned packages of requirements.txt.

Purpose
    The export, review, prepare and report steps need only the Python
    standard library. The run needs Locust and its packages. This module
    creates .venv in the repository and installs requirements.txt into it,
    once, and again only when requirements.txt changes (a hash in .venv
    records what is installed).

    Offline install: when vendor/wheels/ holds .whl files, pip installs from
    there only (--no-index). Fill it on a machine with internet access and
    the same OS and Python version:
        python3 -m pip download -r requirements.txt -d vendor/wheels

Inputs
    requirements.txt, vendor/wheels/ (optional).

Outputs
    .venv/ and .venv/requirements.sha256.

Run
    Imported by scripts/loadtest.py (`loadtest setup`, `check`, `run`, `smoke`).
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import _env

REPO_ROOT = _env.REPO_ROOT
VENV_DIR = REPO_ROOT / ".venv"
REQUIREMENTS = REPO_ROOT / "requirements.txt"
WHEELS_DIR = REPO_ROOT / "vendor" / "wheels"
STAMP = VENV_DIR / "requirements.sha256"
PIP_TIMEOUT_SEC = 1800
PROBE_TIMEOUT_SEC = 120


class VenvError(Exception):
    """.venv could not be created or the packages could not be installed."""


def venv_python() -> Path:
    if os.name == "nt":
        return VENV_DIR / "Scripts" / "python.exe"
    return VENV_DIR / "bin" / "python"


def requirements_hash() -> str:
    return hashlib.sha256(REQUIREMENTS.read_bytes()).hexdigest()


def is_ready() -> bool:
    """True when .venv exists and holds exactly the packages of requirements.txt."""
    try:
        return venv_python().is_file() and STAMP.read_text(encoding="utf-8").strip() == requirements_hash()
    except OSError:
        return False


def offline_wheels() -> bool:
    return WHEELS_DIR.is_dir() and any(WHEELS_DIR.glob("*.whl"))


def _call(cmd: list[str], what: str) -> None:
    print(f"> {' '.join(cmd)}", flush=True)
    try:
        code = subprocess.call(cmd, cwd=REPO_ROOT, timeout=PIP_TIMEOUT_SEC)
    except subprocess.TimeoutExpired as exc:
        raise VenvError(f"{what} did not finish within {PIP_TIMEOUT_SEC // 60} minutes") from exc
    except OSError as exc:
        raise VenvError(f"{what} failed: {exc}") from exc
    if code != 0:
        raise VenvError(f"{what} failed with exit code {code}")


def ensure(force: bool = False) -> Path:
    """Create or update .venv when needed; return its Python. Raises VenvError."""
    if is_ready() and not force:
        return venv_python()
    if not REQUIREMENTS.is_file():
        raise VenvError("requirements.txt is missing: download the repository again")
    if not venv_python().is_file():
        print("Creating .venv for Locust (only the first time) ...", flush=True)
        try:
            _call([sys.executable, "-m", "venv", str(VENV_DIR)], "python -m venv")
        except VenvError as exc:
            hint = " On Debian and Ubuntu, install the python3-venv package first." if sys.platform.startswith("linux") else ""
            raise VenvError(f"{exc}.{hint}") from exc
    pip = [str(venv_python()), "-m", "pip", "install", "--disable-pip-version-check", "-r", str(REQUIREMENTS)]
    if offline_wheels():
        print(f"Installing Locust from {WHEELS_DIR.relative_to(REPO_ROOT)}/ (offline) ...", flush=True)
        pip += ["--no-index", "--find-links", str(WHEELS_DIR)]
    else:
        print("Installing Locust from PyPI (needs internet access, or PIP_INDEX_URL for a mirror) ...", flush=True)
        pip += ["--timeout", "60", "--retries", "2"]
    _call(pip, "pip install")
    STAMP.write_text(requirements_hash() + "\n", encoding="utf-8")
    return venv_python()


def locust_version() -> str | None:
    """Locust version in .venv, or None when it is missing or broken."""
    if not venv_python().is_file():
        return None
    try:
        out = subprocess.run([str(venv_python()), "-c", "import locust; print(locust.__version__)"],
                             capture_output=True, text=True, timeout=PROBE_TIMEOUT_SEC, cwd=REPO_ROOT)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None

#!/usr/bin/env python3
"""Validate computer-use-mini prerequisites for the DSH bundle."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

MIN_PYTHON = (3, 10, 0)
MIN_DRIVER = (0, 88, 0)


def _executable(path: str | None) -> bool:
    return bool(path and os.path.isfile(path) and os.access(path, os.X_OK))


def _find_executable(value: str | None) -> str | None:
    if not value:
        return None
    if os.path.sep in value or (os.path.altsep and os.path.altsep in value):
        return value if _executable(value) else None
    return shutil.which(value)


def _version(executable: str, argument: str, pattern: str):
    try:
        proc = subprocess.run([executable, argument], capture_output=True,
                              text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    match = re.search(pattern, proc.stdout + proc.stderr)
    if not match:
        return None
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch or 0)


def validate(environ=None) -> list[str]:
    """Return human-readable prerequisite errors; never changes the system."""
    env = os.environ if environ is None else environ
    errors: list[str] = []
    root = Path(env.get("COMPUTER_USE_MINI_ROOT") or os.getcwd()).expanduser().resolve()
    if not (root / "cu_mini.py").is_file():
        errors.append(f"No existe cu_mini.py en {root}")
    if not (root / "start-daemon.sh").is_file():
        errors.append(f"No existe start-daemon.sh en {root}")

    python = _find_executable(env.get("PYTHON") or "python3")
    if not python:
        errors.append("No se encontró Python 3 en PATH o PYTHON")
    else:
        version = _version(python, "--version", r"Python\s+(\d+)\.(\d+)(?:\.(\d+))?")
        if version is None:
            errors.append(f"No se pudo leer la versión de Python: {python}")
        elif version < MIN_PYTHON:
            errors.append(f"Se requiere Python 3.10 o posterior: {python}")

    driver = _find_executable(env.get("CU_DRIVER") or "cua-driver")
    if not driver:
        for candidate in (
            "/Applications/CuaDriver.app/Contents/MacOS/cua-driver",
            str(Path.home() / "Applications/CuaDriver.app/Contents/MacOS/cua-driver"),
        ):
            if _executable(candidate):
                driver = candidate
                break
    if not driver:
        errors.append("No se encontró CuaDriver; instala el driver o define CU_DRIVER")
    else:
        version = _version(driver, "--version", r"cua-driver\s+(\d+)\.(\d+)(?:\.(\d+))?")
        if version is None:
            errors.append(f"No se pudo leer la versión de CuaDriver: {driver}")
        elif version < MIN_DRIVER:
            errors.append(f"Se requiere CuaDriver 0.88 o posterior: {driver}")

    socket_value = env.get("CU_SOCKET")
    if socket_value:
        socket_path = Path(socket_value).expanduser()
        if not socket_path.is_absolute():
            errors.append("CU_SOCKET debe ser una ruta absoluta")
        elif socket_path.parent.exists() and not os.access(socket_path.parent, os.W_OK):
            errors.append(f"No se puede escribir en el directorio del socket: {socket_path.parent}")
    return errors


def main() -> int:
    errors = validate()
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print("Requisitos de computer-use-mini para DSH: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

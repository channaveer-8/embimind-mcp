# -*- coding: utf-8 -*-
"""embimind_mcp configuration.

Resolves user application directories (Windows ``%LOCALAPPDATA%\\EmbiMind`` by
default) and locates the ARM GNU Toolchain and OpenOCD executables.
"""

from __future__ import annotations

import importlib.resources as resources
import os
from pathlib import Path

try:
    from platformdirs import user_data_dir as _user_data_dir
except ImportError:  # pragma: no cover - optional fallback when platformdirs is absent
    _user_data_dir = None


def _resource_path(*parts: str) -> Path:
    """Return an absolute :class:`Path` to a resource inside the package."""
    return Path(resources.files("embimind_mcp").joinpath(*parts))


# Base directory – points to repository root when running from a source checkout.
BASE_DIR = Path(__file__).resolve().parents[2]
_BUNDLED_TOOLCHAIN = _resource_path("binaries", "toolchain")


def get_app_dir() -> Path:
    """Return the per-user EmbiMind application data directory.

    Honors ``EMBIMIND_APP_DIR`` if set; otherwise uses ``platformdirs`` or
    ``%LOCALAPPDATA%\\EmbiMind`` on Windows.
    """
    override = os.environ.get("EMBIMIND_APP_DIR")
    if override:
        return Path(override).expanduser().resolve()

    if _user_data_dir is not None:
        return Path(_user_data_dir("EmbiMind", appauthor=False)).resolve()

    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
        return (base / "EmbiMind").resolve()

    xdg_data = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data) if xdg_data else (Path.home() / ".local" / "share")
    return (base / "EmbiMind").resolve()


def _has_toolchain_layout(candidate: Path) -> bool:
    """Return True if *candidate* looks like a populated toolchain root."""
    try:
        if not candidate.is_dir():
            return False
        suffix = ".exe" if os.name == "nt" else ""
        gcc = candidate / "arm-gnu-toolchain" / "bin" / f"arm-none-eabi-gcc{suffix}"
        openocd = candidate / "openocd" / "bin" / f"openocd{suffix}"
        return gcc.is_file() or openocd.is_file()
    except OSError:
        return False


def resolve_toolchain_dir() -> Path:
    """Resolve the active toolchain directory without side effects."""
    env_toolchain = os.environ.get("EMBIMIND_TOOLCHAIN_DIR")
    if env_toolchain:
        try:
            env_path = Path(env_toolchain).expanduser().resolve()
            if env_path.is_dir():
                return env_path
        except OSError:
            pass

    app_toolchain = get_app_dir() / "toolchain"
    if _has_toolchain_layout(app_toolchain):
        return app_toolchain

    cwd_toolchain = Path.cwd() / "toolchain"
    if _has_toolchain_layout(cwd_toolchain):
        return cwd_toolchain

    src_toolchain = BASE_DIR / "toolchain"
    if _has_toolchain_layout(src_toolchain):
        return src_toolchain

    if _has_toolchain_layout(_BUNDLED_TOOLCHAIN):
        return _BUNDLED_TOOLCHAIN

    return app_toolchain


def _exe(toolchain_dir: Path, name: str) -> Path:
    """Return the full path to an ARM GNU executable inside *toolchain_dir*."""
    suffix = ".exe" if os.name == "nt" else ""
    return toolchain_dir / "arm-gnu-toolchain" / "bin" / f"{name}{suffix}"


def _resolve_openocd_scripts(openocd_dir: Path) -> Path:
    """Return the OpenOCD scripts directory, supporting nested or flat layouts."""
    nested = openocd_dir / "openocd" / "scripts"
    try:
        if nested.is_dir():
            return nested
        flat = openocd_dir / "scripts"
        if flat.is_dir():
            return flat
    except OSError:
        pass
    return nested


APP_DIR: Path = get_app_dir()
CONFIG_DIR: Path = APP_DIR / "config"
LOGS_DIR: Path = APP_DIR / "logs"
CACHE_DIR: Path = APP_DIR / "cache"
CONFIG_FILE: Path = CONFIG_DIR / "config.json"

TOOLCHAIN_DIR: Path = resolve_toolchain_dir()
GDB_EXE: Path = _exe(TOOLCHAIN_DIR, "arm-none-eabi-gdb")
OPENOCD_DIR: Path = TOOLCHAIN_DIR / "openocd"
OPENOCD_EXE: Path = OPENOCD_DIR / "bin" / ("openocd.exe" if os.name == "nt" else "openocd")
OPENOCD_SCRIPTS: Path = _resolve_openocd_scripts(OPENOCD_DIR)


def refresh_paths() -> None:
    """Recompute module-level path constants after runtime provisioning."""
    global APP_DIR, CONFIG_DIR, LOGS_DIR, CACHE_DIR, CONFIG_FILE
    global TOOLCHAIN_DIR, GDB_EXE, OPENOCD_DIR, OPENOCD_EXE, OPENOCD_SCRIPTS

    APP_DIR = get_app_dir()
    CONFIG_DIR = APP_DIR / "config"
    LOGS_DIR = APP_DIR / "logs"
    CACHE_DIR = APP_DIR / "cache"
    CONFIG_FILE = CONFIG_DIR / "config.json"

    TOOLCHAIN_DIR = resolve_toolchain_dir()
    GDB_EXE = _exe(TOOLCHAIN_DIR, "arm-none-eabi-gdb")
    OPENOCD_DIR = TOOLCHAIN_DIR / "openocd"
    OPENOCD_EXE = OPENOCD_DIR / "bin" / ("openocd.exe" if os.name == "nt" else "openocd")
    OPENOCD_SCRIPTS = _resolve_openocd_scripts(OPENOCD_DIR)

"""Runtime toolchain provisioning and archive verification for EmbiMind MCP."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Tuple

from . import config

logger = logging.getLogger(__name__)

# URL of the GitHub release asset (update tag and sha256 if version changes).
# SHA-256 below was computed from the repository release archive
# `toolchain-full-v0.1.0.zip` (302,920,281 bytes).
TOOLCHAIN_ZIP_URL = (
    "https://github.com/channaveer-8/embimind-mcp/releases/download/v0.1.0/"
    "toolchain-full-v0.1.0.zip"
)
TOOLCHAIN_ZIP_SHA256 = "ca4968f2211890f43eecdfdc1adbf9be553aff14684f9005fd9f2ada52548703"


@dataclass(frozen=True)
class DependencyManifest:
    """Pinned release metadata and validation rules for the bundled toolchain."""

    tool_name: str
    version: str
    platform: str
    download_url: str
    sha256: str
    expected_archive_structure: Tuple[str, ...]
    required_executables: Tuple[str, ...]
    required_directories: Tuple[str, ...]
    version_commands: Tuple[Tuple[str, str], ...]


TOOLCHAIN_MANIFEST = DependencyManifest(
    tool_name="embimind-toolchain",
    version="0.1.0",
    platform="windows-x86_64",
    download_url=TOOLCHAIN_ZIP_URL,
    sha256=TOOLCHAIN_ZIP_SHA256,
    expected_archive_structure=(
        "toolchain/arm-gnu-toolchain/bin/arm-none-eabi-gcc.exe",
        "toolchain/openocd/bin/openocd.exe",
        "toolchain/openocd/openocd/scripts",
    ),
    required_executables=(
        "arm-gnu-toolchain/bin/arm-none-eabi-gcc.exe",
        "arm-gnu-toolchain/bin/arm-none-eabi-g++.exe",
        "arm-gnu-toolchain/bin/arm-none-eabi-gdb.exe",
        "arm-gnu-toolchain/bin/arm-none-eabi-objcopy.exe",
        "arm-gnu-toolchain/bin/arm-none-eabi-size.exe",
        "openocd/bin/openocd.exe",
    ),
    required_directories=(
        "openocd/openocd/scripts",
    ),
    version_commands=(
        ("arm-gnu-toolchain/bin/arm-none-eabi-gcc.exe", "--version"),
        ("arm-gnu-toolchain/bin/arm-none-eabi-gdb.exe", "--version"),
        ("openocd/bin/openocd.exe", "--version"),
    ),
)


def ensure_app_directories(base_dir: Path | None = None) -> Path:
    """Create the standard EmbiMind user application directory tree."""
    root = (base_dir or config.get_app_dir()).resolve()
    for subdir in ("config", "logs", "cache"):
        (root / subdir).mkdir(parents=True, exist_ok=True)

    config_file = root / "config" / "config.json"
    if not config_file.exists():
        default_config = {
            "toolchain_version": TOOLCHAIN_MANIFEST.version,
            "platform": TOOLCHAIN_MANIFEST.platform,
            "toolchain_dir": str(root / "toolchain"),
        }
        config_file.write_text(json.dumps(default_config, indent=2), encoding="utf-8")

    return root


def compute_sha256(file_path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of *file_path*."""
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """Extract *zip_path* into *dest_dir*, rejecting any path traversal entries."""
    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            member_name = member.filename
            # Reject Windows drive letters or absolute paths explicitly.
            if member_name.startswith(("/", "\\")) or (
                len(member_name) >= 2 and member_name[1] == ":"
            ):
                raise RuntimeError(f"Unsafe absolute path in archive: {member_name!r}")

            target_path = (dest_root / member_name).resolve()
            try:
                target_path.relative_to(dest_root)
            except ValueError as exc:
                raise RuntimeError(
                    f"Unsafe path traversal entry in archive: {member_name!r}"
                ) from exc

        zf.extractall(dest_root)


def validate_toolchain_layout(
    tc_dir: Path,
    manifest: DependencyManifest = TOOLCHAIN_MANIFEST,
    run_version_checks: bool = True,
) -> None:
    """Validate that *tc_dir* contains all required files and runnable tools."""
    if not tc_dir.is_dir():
        raise RuntimeError(f"Toolchain directory does not exist: {tc_dir}")

    for rel_dir in manifest.required_directories:
        dir_path = tc_dir / rel_dir
        if not dir_path.is_dir():
            raise RuntimeError(f"Required toolchain directory missing: {dir_path}")

    for rel_exe in manifest.required_executables:
        exe_path = tc_dir / rel_exe
        if not exe_path.is_file():
            raise RuntimeError(f"Required toolchain executable missing: {exe_path}")

    if not run_version_checks:
        return

    for rel_exe, arg in manifest.version_commands:
        exe_path = tc_dir / rel_exe
        try:
            result = subprocess.run(
                [str(exe_path), arg],
                capture_output=True,
                text=True,
                timeout=15,
                shell=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(
                f"Toolchain executable timed out during version check: {exe_path}"
            ) from exc
        except OSError as exc:
            raise RuntimeError(
                f"Unable to execute toolchain binary {exe_path}: {exc}"
            ) from exc

        if result.returncode != 0:
            stderr = (result.stderr or result.stdout).strip()
            raise RuntimeError(
                f"Toolchain executable {exe_path} exited with {result.returncode}: {stderr}"
            )


def download_file(
    url: str,
    dest_path: Path,
    expected_sha256: str | None = None,
    timeout: int = 60,
    chunk_size: int = 1024 * 1024,
) -> Path:
    """Download *url* over HTTPS to *dest_path* using a temporary .part file."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"Insecure or unsupported download URL scheme: {url!r}")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=dest_path.name + ".", suffix=".part", dir=dest_path.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)

    try:
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "embimind-mcp/0.1.0"},
        )
        hasher = hashlib.sha256()
        total_bytes = 0

        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if status != 200:
                raise RuntimeError(f"HTTP {status} while downloading {url}")

            content_length_hdr = response.headers.get("Content-Length")
            expected_size = int(content_length_hdr) if content_length_hdr and content_length_hdr.isdigit() else None

            with tmp_path.open("wb") as out_file:
                while chunk := response.read(chunk_size):
                    out_file.write(chunk)
                    hasher.update(chunk)
                    total_bytes += len(chunk)

        if total_bytes == 0:
            raise RuntimeError(f"Downloaded file is empty: {url}")
        if expected_size is not None and total_bytes != expected_size:
            raise RuntimeError(
                f"Incomplete download: expected {expected_size} bytes, got {total_bytes} bytes"
            )

        actual_sha256 = hasher.hexdigest().lower()
        if expected_sha256:
            normalized_expected = expected_sha256.strip().lower()
            if actual_sha256 != normalized_expected:
                raise RuntimeError(
                    f"SHA-256 checksum mismatch for {url}: "
                    f"expected {normalized_expected}, got {actual_sha256}"
                )

        shutil.move(str(tmp_path), str(dest_path))
        return dest_path
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _resolve_extracted_payload(staging_dir: Path) -> Path:
    """Return the directory containing ``arm-gnu-toolchain`` and ``openocd``."""
    nested = staging_dir / "toolchain"
    if nested.is_dir() and (nested / "arm-gnu-toolchain").is_dir():
        return nested
    return staging_dir


def _atomic_install_directory(source_dir: Path, target_dir: Path) -> None:
    """Atomically replace *target_dir* with *source_dir* on the same filesystem."""
    backup_dir: Path | None = None
    if target_dir.exists():
        backup_dir = target_dir.parent / f"{target_dir.name}.old-{os.getpid()}"
        if backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)
        os.replace(target_dir, backup_dir)

    try:
        os.replace(source_dir, target_dir)
    except Exception:
        if backup_dir and backup_dir.exists() and not target_dir.exists():
            try:
                os.replace(backup_dir, target_dir)
            except OSError:
                pass
        raise
    else:
        if backup_dir and backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)


def _ensure_toolchain(force: bool = False) -> Path:
    """Ensure a validated ARM GNU + OpenOCD toolchain is available at runtime.

    1. Checks if an already-configured toolchain directory is valid (using
       required-file checks and ``--version`` execution).
    2. Otherwise downloads the pinned archive over HTTPS into ``cache/``,
       verifies its SHA-256 checksum, safely extracts it into a temporary
       staging directory, validates all binaries, and atomically moves it into
       ``%LOCALAPPDATA%\\EmbiMind\\toolchain``.
    """
    app_dir = ensure_app_directories()
    config.refresh_paths()

    current_tc = config.TOOLCHAIN_DIR
    if not force:
        try:
            validate_toolchain_layout(current_tc, run_version_checks=True)
            return current_tc
        except RuntimeError as exc:
            logger.info("Toolchain validation at %s failed (%s); provisioning...", current_tc, exc)

    url = os.environ.get("EMBIMIND_TOOLCHAIN_URL", TOOLCHAIN_MANIFEST.download_url)
    expected_sha = os.environ.get("EMBIMIND_TOOLCHAIN_SHA256", TOOLCHAIN_MANIFEST.sha256)

    cache_dir = app_dir / "cache"
    zip_path = cache_dir / f"toolchain-full-v{TOOLCHAIN_MANIFEST.version}.zip"
    target_tc_dir = app_dir / "toolchain"
    staging_dir = Path(tempfile.mkdtemp(prefix="toolchain-staging-", dir=app_dir))

    try:
        if zip_path.is_file() and expected_sha:
            if compute_sha256(zip_path) != expected_sha.strip().lower():
                zip_path.unlink(missing_ok=True)

        if not zip_path.is_file():
            logger.info("Downloading EmbiMind toolchain from %s ...", url)
            download_file(url, zip_path, expected_sha256=expected_sha, timeout=60)

        logger.info("Extracting toolchain archive ...")
        safe_extract_zip(zip_path, staging_dir)

        payload_dir = _resolve_extracted_payload(staging_dir)
        validate_toolchain_layout(payload_dir, run_version_checks=True)

        _atomic_install_directory(payload_dir, target_tc_dir)
        config.refresh_paths()
        logger.info("EmbiMind toolchain ready at %s", target_tc_dir)
        return target_tc_dir
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)
        zip_path.unlink(missing_ok=True)

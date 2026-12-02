"""Runtime toolchain provisioning and archive verification for EmbiMind MCP."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Tuple

from . import __version__, config

logger = logging.getLogger(__name__)

# Release tag and asset metadata for EmbiMind v1.0.0 toolchains.
TOOLCHAIN_VERSION = "1.0.0"
TOOLCHAIN_RELEASE_BASE_URL = (
    f"https://github.com/channaveer-8/embimind-mcp/releases/download/v{TOOLCHAIN_VERSION}/"
)

TOOLCHAIN_WIN_URL = f"{TOOLCHAIN_RELEASE_BASE_URL}toolchain-full-windows-x86_64-v{TOOLCHAIN_VERSION}.zip"
TOOLCHAIN_WIN_SHA256 = "63bf79c38dd16bdc6820fe1c711ca6096798b970a5cadaebe02f1601b6f0ba30"

TOOLCHAIN_LINUX_URL = f"{TOOLCHAIN_RELEASE_BASE_URL}toolchain-full-linux-x86_64-v{TOOLCHAIN_VERSION}.tar.gz"
TOOLCHAIN_LINUX_SHA256 = "213fbae5ba3cbfb5d8a0a2329e841aad99aac9350749652db6a2169e4382f609"

# Legacy aliases retained for backward compatibility.
TOOLCHAIN_ZIP_URL = TOOLCHAIN_WIN_URL
TOOLCHAIN_ZIP_SHA256 = TOOLCHAIN_WIN_SHA256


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
    archive_ext: str = ".zip"


TOOLCHAIN_MANIFESTS: Dict[str, DependencyManifest] = {
    "windows-x86_64": DependencyManifest(
        tool_name="embimind-toolchain",
        version=TOOLCHAIN_VERSION,
        platform="windows-x86_64",
        download_url=TOOLCHAIN_WIN_URL,
        sha256=TOOLCHAIN_WIN_SHA256,
        archive_ext=".zip",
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
    ),
    "linux-x86_64": DependencyManifest(
        tool_name="embimind-toolchain",
        version=TOOLCHAIN_VERSION,
        platform="linux-x86_64",
        download_url=TOOLCHAIN_LINUX_URL,
        sha256=TOOLCHAIN_LINUX_SHA256,
        archive_ext=".tar.gz",
        expected_archive_structure=(
            "toolchain/arm-gnu-toolchain/bin/arm-none-eabi-gcc",
            "toolchain/openocd/bin/openocd",
            "toolchain/openocd/openocd/scripts",
        ),
        required_executables=(
            "arm-gnu-toolchain/bin/arm-none-eabi-gcc",
            "arm-gnu-toolchain/bin/arm-none-eabi-g++",
            "arm-gnu-toolchain/bin/arm-none-eabi-gdb",
            "arm-gnu-toolchain/bin/arm-none-eabi-objcopy",
            "arm-gnu-toolchain/bin/arm-none-eabi-size",
            "openocd/bin/openocd",
        ),
        required_directories=(
            "openocd/openocd/scripts",
        ),
        version_commands=(
            ("arm-gnu-toolchain/bin/arm-none-eabi-gcc", "--version"),
            ("arm-gnu-toolchain/bin/arm-none-eabi-gdb", "--version"),
            ("openocd/bin/openocd", "--version"),
        ),
    ),
}


def get_host_platform() -> str:
    """Return normalized ``<os>-<arch>`` key for the current host."""
    sys_name = platform.system().strip().lower()
    machine = platform.machine().strip().lower()

    os_map = {
        "windows": "windows",
        "linux": "linux",
    }
    arch_map = {
        "amd64": "x86_64",
        "x86_64": "x86_64",
        "x64": "x86_64",
    }

    norm_os = os_map.get(sys_name)
    norm_arch = arch_map.get(machine)
    if norm_os and norm_arch:
        key = f"{norm_os}-{norm_arch}"
        if key in TOOLCHAIN_MANIFESTS:
            return key

    supported = ", ".join(sorted(TOOLCHAIN_MANIFESTS))
    raise RuntimeError(
        f"Unsupported host platform {platform.system()}-{platform.machine()}. "
        f"Supported platforms: {supported}. "
        "You can still point EMBIMIND_TOOLCHAIN_DIR to a local ARM GNU + OpenOCD installation."
    )


def get_toolchain_manifest(host_platform: str | None = None) -> DependencyManifest:
    """Return the :class:`DependencyManifest` for *host_platform* (or current host)."""
    key = host_platform or get_host_platform()
    if key not in TOOLCHAIN_MANIFESTS:
        supported = ", ".join(sorted(TOOLCHAIN_MANIFESTS))
        raise RuntimeError(
            f"Unsupported toolchain platform {key!r}. Supported: {supported}."
        )
    return TOOLCHAIN_MANIFESTS[key]


try:
    TOOLCHAIN_MANIFEST = get_toolchain_manifest()
except RuntimeError:
    TOOLCHAIN_MANIFEST = TOOLCHAIN_MANIFESTS["windows-x86_64"]


def ensure_app_directories(base_dir: Path | None = None) -> Path:
    """Create the standard EmbiMind user application directory tree."""
    root = (base_dir or config.get_app_dir()).resolve()
    for subdir in ("config", "logs", "cache"):
        (root / subdir).mkdir(parents=True, exist_ok=True)

    config_file = root / "config" / "config.json"
    if not config_file.exists():
        try:
            manifest = get_toolchain_manifest()
        except RuntimeError:
            manifest = TOOLCHAIN_MANIFEST
        default_config = {
            "toolchain_version": manifest.version,
            "platform": manifest.platform,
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


def safe_extract_tar(archive_path: Path, dest_dir: Path) -> None:
    """Extract a ``.tar.gz`` / ``.tar.xz`` archive into *dest_dir* safely."""
    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)

    with tarfile.open(archive_path, "r:*") as tf:
        for member in tf.getmembers():
            member_name = member.name
            if member_name.startswith(("/", "\\")) or (
                len(member_name) >= 2 and member_name[1] == ":"
            ):
                raise RuntimeError(f"Unsafe absolute path in archive: {member_name!r}")

            if ".." in Path(member_name).parts:
                raise RuntimeError(f"Unsafe path traversal entry in archive: {member_name!r}")

        tf.extractall(dest_root, filter="data")


def safe_extract_archive(archive_path: Path, dest_dir: Path) -> None:
    """Extract a ``.zip`` or ``.tar.*`` archive into *dest_dir* safely."""
    name_lower = archive_path.name.lower()
    if name_lower.endswith(".zip"):
        safe_extract_zip(archive_path, dest_dir)
    elif name_lower.endswith((".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar")):
        safe_extract_tar(archive_path, dest_dir)
    else:
        raise RuntimeError(f"Unsupported toolchain archive format: {archive_path.name}")


def validate_toolchain_layout(
    tc_dir: Path,
    manifest: DependencyManifest | None = None,
    run_version_checks: bool = True,
) -> None:
    """Validate that *tc_dir* contains all required files and runnable tools."""
    if manifest is None:
        manifest = get_toolchain_manifest()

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
            headers={"User-Agent": f"embimind-mcp/{__version__}"},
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


def _archive_extension_for_url(url: str, default_ext: str) -> str:
    """Infer archive extension from *url*, falling back to *default_ext*."""
    path_lower = urllib.parse.urlparse(url).path.lower()
    for ext in (".tar.gz", ".tar.xz", ".tgz", ".txz", ".zip", ".tar"):
        if path_lower.endswith(ext):
            return ext
    return default_ext


def _ensure_toolchain(force: bool = False) -> Path:
    """Ensure a validated ARM GNU + OpenOCD toolchain is available at runtime.

    1. Checks if an already-configured toolchain directory is valid (using
       required-file checks and ``--version`` execution).
    2. Otherwise downloads the pinned platform archive over HTTPS into
       ``cache/``, verifies its SHA-256 checksum, safely extracts it into a
       temporary staging directory, validates all binaries, and atomically
       moves it into ``<app_dir>/toolchain``.
    """
    app_dir = ensure_app_directories()
    config.refresh_paths()
    manifest = get_toolchain_manifest()

    current_tc = config.TOOLCHAIN_DIR
    if not force:
        try:
            validate_toolchain_layout(current_tc, manifest=manifest, run_version_checks=True)
            return current_tc
        except RuntimeError as exc:
            logger.info("Toolchain validation at %s failed (%s); provisioning...", current_tc, exc)

    url = os.environ.get("EMBIMIND_TOOLCHAIN_URL", manifest.download_url)
    expected_sha = os.environ.get("EMBIMIND_TOOLCHAIN_SHA256", manifest.sha256)
    archive_ext = _archive_extension_for_url(url, manifest.archive_ext)

    cache_dir = app_dir / "cache"
    archive_path = cache_dir / f"toolchain-full-{manifest.platform}-v{manifest.version}{archive_ext}"
    target_tc_dir = app_dir / "toolchain"
    staging_dir = Path(tempfile.mkdtemp(prefix="toolchain-staging-", dir=app_dir))

    try:
        if archive_path.is_file() and expected_sha:
            if compute_sha256(archive_path) != expected_sha.strip().lower():
                archive_path.unlink(missing_ok=True)

        if not archive_path.is_file():
            logger.info("Downloading EmbiMind toolchain (%s) from %s ...", manifest.platform, url)
            download_file(url, archive_path, expected_sha256=expected_sha, timeout=60)

        logger.info("Extracting toolchain archive ...")
        safe_extract_archive(archive_path, staging_dir)

        payload_dir = _resolve_extracted_payload(staging_dir)
        validate_toolchain_layout(payload_dir, manifest=manifest, run_version_checks=True)

        _atomic_install_directory(payload_dir, target_tc_dir)
        config.refresh_paths()
        logger.info("EmbiMind toolchain ready at %s", target_tc_dir)
        return target_tc_dir
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)
        archive_path.unlink(missing_ok=True)

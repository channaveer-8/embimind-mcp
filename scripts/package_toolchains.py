"""Build normalized Windows (.zip) and Linux (.tar.gz) toolchain release archives.

Reads the upstream archives from ``toolchain/embimind-toolchain-win`` and
``toolchain/embimind-toolchain-linux`` and writes:
  - ``dist/toolchains/toolchain-full-windows-x86_64-v<version>.zip``
  - ``dist/toolchains/toolchain-full-linux-x86_64-v<version>.tar.gz``

Linux tarballs are repacked directly from the upstream tar streams so POSIX
executable permissions and symlinks are preserved even when built on Windows.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import posixpath
import shutil
import tarfile
import zipfile
from pathlib import Path

DEFAULT_VERSION = "0.2.0"

WIN_GCC_GLOB = "arm-gnu-toolchain-*-arm-none-eabi.zip"
WIN_OPENOCD_GLOB = "xpack-openocd-*-win32-x64.zip"
LINUX_GCC_GLOB = "arm-gnu-toolchain-*-arm-none-eabi.tar.xz"
LINUX_OPENOCD_GLOB = "xpack-openocd-*-linux-x64.tar.gz"


def _find_single(directory: Path, pattern: str) -> Path:
    matches = sorted(directory.glob(pattern))
    if len(matches) != 1:
        raise FileNotFoundError(
            f"Expected 1 match for {pattern!r} in {directory}, found {len(matches)}: {matches}"
        )
    return matches[0]


def _compute_sha256(path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(chunk_size):
            h.update(chunk)
    return h.hexdigest()


def _detect_single_root_zip(zf: zipfile.ZipFile) -> str | None:
    roots = {
        name.split("/", 1)[0]
        for name in zf.namelist()
        if name and not name.startswith("/")
    }
    if len(roots) == 1:
        root = next(iter(roots))
        # Only treat as a wrapper directory if entries are nested inside it.
        if any("/" in name.rstrip("/") for name in zf.namelist() if name):
            return root
    return None


def _copy_zip_into(src_zip: Path, out_zf: zipfile.ZipFile, dest_prefix: str) -> None:
    with zipfile.ZipFile(src_zip, "r") as in_zf:
        wrapper = _detect_single_root_zip(in_zf)
        for info in in_zf.infolist():
            rel = info.filename.lstrip("/")
            if not rel:
                continue
            if wrapper:
                if rel == wrapper or rel == f"{wrapper}/":
                    continue
                if rel.startswith(f"{wrapper}/"):
                    rel = rel[len(wrapper) + 1 :]
            if not rel:
                continue

            new_info = zipfile.ZipInfo(
                filename=f"{dest_prefix}/{rel}",
                date_time=info.date_time,
            )
            new_info.compress_type = zipfile.ZIP_DEFLATED
            new_info.external_attr = info.external_attr
            new_info.create_system = info.create_system
            if info.is_dir():
                if not new_info.filename.endswith("/"):
                    new_info.filename += "/"
                out_zf.writestr(new_info, b"")
            else:
                with in_zf.open(info, "r") as src_f:
                    out_zf.writestr(new_info, src_f.read())


def _detect_single_root_tar(tf: tarfile.TarFile) -> str | None:
    roots = set()
    for member in tf.getmembers():
        clean = member.name.lstrip("./")
        if clean:
            roots.add(clean.split("/", 1)[0])
    if len(roots) == 1:
        return next(iter(roots))
    return None


def _rewrite_tar_relpath(name: str, wrapper: str | None) -> str:
    clean = name.lstrip("./")
    if wrapper:
        if clean == wrapper:
            return ""
        if clean.startswith(f"{wrapper}/"):
            clean = clean[len(wrapper) + 1 :]
    return clean


def _copy_tar_into(src_tar: Path, out_tf: tarfile.TarFile, dest_prefix: str) -> None:
    with tarfile.open(src_tar, "r:*") as in_tf:
        wrapper = _detect_single_root_tar(in_tf)
        for member in in_tf.getmembers():
            rel = _rewrite_tar_relpath(member.name, wrapper)
            if not rel:
                continue

            new_member = tarfile.TarInfo(name=posixpath.join(dest_prefix, rel))
            new_member.type = member.type
            new_member.mode = member.mode
            new_member.uid = 0
            new_member.gid = 0
            new_member.uname = "root"
            new_member.gname = "root"
            new_member.mtime = member.mtime
            new_member.size = member.size

            if member.issym():
                new_member.linkname = member.linkname
                out_tf.addfile(new_member)
            elif member.islnk():
                link_rel = _rewrite_tar_relpath(member.linkname, wrapper)
                new_member.linkname = posixpath.join(dest_prefix, link_rel)
                out_tf.addfile(new_member)
            elif member.isdir():
                out_tf.addfile(new_member)
            elif member.isfile():
                file_obj = in_tf.extractfile(member)
                if file_obj is None:
                    continue
                with file_obj:
                    out_tf.addfile(new_member, file_obj)


def build_windows_archive(toolchain_root: Path, out_dir: Path, version: str) -> Path:
    win_dir = toolchain_root / "embimind-toolchain-win"
    gcc_zip = _find_single(win_dir, WIN_GCC_GLOB)
    openocd_zip = _find_single(win_dir, WIN_OPENOCD_GLOB)

    out_path = out_dir / f"toolchain-full-windows-x86_64-v{version}.zip"
    tmp_path = out_path.with_suffix(".zip.part")
    tmp_path.unlink(missing_ok=True)

    with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as out_zf:
        _copy_zip_into(gcc_zip, out_zf, "toolchain/arm-gnu-toolchain")
        _copy_zip_into(openocd_zip, out_zf, "toolchain/openocd")

    shutil.move(str(tmp_path), str(out_path))
    return out_path


def build_linux_archive(toolchain_root: Path, out_dir: Path, version: str) -> Path:
    linux_dir = toolchain_root / "embimind-toolchain-linux"
    gcc_tar = _find_single(linux_dir, LINUX_GCC_GLOB)
    openocd_tar = _find_single(linux_dir, LINUX_OPENOCD_GLOB)

    out_path = out_dir / f"toolchain-full-linux-x86_64-v{version}.tar.gz"
    tmp_path = out_path.with_suffix(".gz.part")
    tmp_path.unlink(missing_ok=True)

    with tarfile.open(tmp_path, "w:gz", compresslevel=6) as out_tf:
        _copy_tar_into(gcc_tar, out_tf, "toolchain/arm-gnu-toolchain")
        _copy_tar_into(openocd_tar, out_tf, "toolchain/openocd")

    shutil.move(str(tmp_path), str(out_path))
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Package EmbiMind Windows & Linux toolchains.")
    parser.add_argument("--version", default=DEFAULT_VERSION, help="Toolchain release version (default: 0.2.0)")
    parser.add_argument(
        "--toolchain-root",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "toolchain",
        help="Path to toolchain/ containing embimind-toolchain-win and embimind-toolchain-linux",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "dist" / "toolchains",
        help="Output directory for packaged archives",
    )
    args = parser.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)

    print(f"Packaging toolchains v{args.version} from {args.toolchain_root} ...")
    win_archive = build_windows_archive(args.toolchain_root, args.out_dir, args.version)
    win_sha = _compute_sha256(win_archive)
    print(f"  Windows: {win_archive} ({win_archive.stat().st_size:,} bytes)")
    print(f"           SHA-256: {win_sha}")

    linux_archive = build_linux_archive(args.toolchain_root, args.out_dir, args.version)
    linux_sha = _compute_sha256(linux_archive)
    print(f"  Linux:   {linux_archive} ({linux_archive.stat().st_size:,} bytes)")
    print(f"           SHA-256: {linux_sha}")


if __name__ == "__main__":
    main()

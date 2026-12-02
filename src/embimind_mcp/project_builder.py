"""Project discovery and incremental build helpers for EmbiMind MCP."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

from . import arm_toolchain, compiler, elf_inspector, linker

PathLike = Union[str, Path]

_IGNORED_DIRS = {
    ".git",
    ".settings",
    ".metadata",
    "Debug",
    "Release",
    "build",
    "cmake-build-debug",
    "cmake-build-release",
    "__pycache__",
}


def _should_ignore(path: Path, root: Path) -> bool:
    try:
        rel_parts = path.relative_to(root).parts
    except ValueError:
        return True
    return any(part in _IGNORED_DIRS for part in rel_parts)


def _parse_cproject(cproject_path: Path, project_root: Path) -> Dict[str, Any]:
    """Extract include dirs, defines, FPU, float ABI, and CPU hints from STM32CubeIDE .cproject XML."""
    includes: List[str] = []
    defines: List[str] = []
    mcu_name: Optional[str] = None
    fpu: Optional[str] = None
    float_abi: Optional[str] = None

    try:
        tree = ET.parse(cproject_path)
        root = tree.getroot()
    except ET.ParseError:
        return {
            "includes": includes,
            "defines": defines,
            "mcu": mcu_name,
            "fpu": fpu,
            "float_abi": float_abi,
        }

    for option in root.iter("option"):
        opt_id = (option.attrib.get("id") or "").lower()
        opt_val = option.attrib.get("value") or ""
        opt_val_type = (option.attrib.get("valueType") or "").lower()

        if (
            (".option.mcu." in opt_id or "target.mcu" in opt_id)
            and opt_val
            and ".value." not in opt_val
            and not mcu_name
        ):
            mcu_name = opt_val

        if "option.fpu." in opt_id and ".value." in opt_val and not fpu:
            val = opt_val.split(".value.")[-1].strip()
            if val and val != "none":
                fpu = val

        if "option.floatabi." in opt_id and ".value." in opt_val and not float_abi:
            val = opt_val.split(".value.")[-1].strip()
            if val:
                float_abi = val

        if opt_val_type == "includepath" or "include.paths" in opt_id or "includepaths" in opt_id:
            for item in option.findall("listOptionValue"):
                val = (item.attrib.get("value") or "").strip()
                if not val:
                    continue
                cleaned = val.replace("../", "").strip('"')
                candidate = (project_root / cleaned).resolve()
                if candidate.is_dir() and str(candidate) not in includes:
                    includes.append(str(candidate))

        if opt_val_type == "definedsymbols" or "def.symbols" in opt_id or "definedsymbols" in opt_id:
            for item in option.findall("listOptionValue"):
                val = (item.attrib.get("value") or "").strip()
                if val and val not in defines:
                    defines.append(val)

    return {
        "includes": includes,
        "defines": defines,
        "mcu": mcu_name,
        "fpu": fpu,
        "float_abi": float_abi,
    }


def _infer_cpu_flags(
    mcu_hint: Optional[str],
    fpu: Optional[str] = None,
    float_abi: Optional[str] = None,
) -> List[str]:
    """Infer baseline ARM GCC CPU/Thumb/FPU flags from an MCU name and .cproject metadata."""
    abi = float_abi or "soft"
    if not mcu_hint:
        flags = ["-mcpu=cortex-m4", "-mthumb", f"-mfloat-abi={abi}"]
        if fpu:
            flags.append(f"-mfpu={fpu}")
        return flags
    upper = mcu_hint.upper()
    if any(tag in upper for tag in ("STM32F0", "STM32G0", "STM32L0", "C0")):
        return ["-mcpu=cortex-m0plus", "-mthumb"]
    if any(tag in upper for tag in ("STM32F1", "STM32F2", "STM32L1")):
        return ["-mcpu=cortex-m3", "-mthumb"]
    if any(tag in upper for tag in ("STM32F7", "STM32H7")):
        flags = ["-mcpu=cortex-m7", "-mthumb", f"-mfloat-abi={abi}"]
    elif any(tag in upper for tag in ("STM32L5", "STM32U5", "STM32H5")):
        flags = ["-mcpu=cortex-m33", "-mthumb", f"-mfloat-abi={abi}"]
    else:
        flags = ["-mcpu=cortex-m4", "-mthumb", f"-mfloat-abi={abi}"]
    if fpu:
        flags.append(f"-mfpu={fpu}")
    return flags


def inspect_project(project_dir: PathLike) -> Dict[str, Any]:
    """Discover sources, includes, startup files, linker scripts, and build metadata."""
    root = Path(project_dir).expanduser().resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"Project directory not found: {root}")

    build_systems: List[str] = []
    cproject = root / ".cproject"
    if cproject.is_file():
        build_systems.append("stm32cubeide")
    if (root / "CMakeLists.txt").is_file():
        build_systems.append("cmake")
    if (root / "Makefile").is_file() or (root / "makefile").is_file():
        build_systems.append("make")
    if not build_systems:
        build_systems.append("bare-metal-scan")

    c_sources: List[str] = []
    cpp_sources: List[str] = []
    asm_sources: List[str] = []
    linker_scripts: List[str] = []
    include_dirs: List[str] = []
    defines: List[str] = []
    mcu_hint: Optional[str] = None

    fpu: Optional[str] = None
    float_abi: Optional[str] = None

    if cproject.is_file():
        parsed = _parse_cproject(cproject, root)
        include_dirs.extend(parsed["includes"])
        defines.extend(parsed["defines"])
        mcu_hint = parsed["mcu"]
        fpu = parsed.get("fpu")
        float_abi = parsed.get("float_abi")

    seen_inc = set(include_dirs)
    for path in sorted(root.rglob("*")):
        if _should_ignore(path, root) or not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix == ".c":
            c_sources.append(str(path))
        elif suffix in {".cpp", ".cc", ".cxx"}:
            cpp_sources.append(str(path))
        elif suffix in {".s"} or path.suffix == ".S":
            asm_sources.append(str(path))
        elif suffix == ".ld":
            linker_scripts.append(str(path))
        elif suffix in {".h", ".hpp"}:
            inc = str(path.parent)
            if inc not in seen_inc:
                seen_inc.add(inc)
                include_dirs.append(inc)

    # Prefer *_FLASH.ld if multiple linker scripts exist.
    selected_ld: Optional[str] = None
    if linker_scripts:
        flash_lds = [ld for ld in linker_scripts if "flash" in Path(ld).name.lower()]
        selected_ld = flash_lds[0] if flash_lds else linker_scripts[0]

    if not mcu_hint:
        # Try matching STM32xxxx in directory name or linker script name.
        for text in [root.name] + [Path(ld).name for ld in linker_scripts]:
            m = re.search(r"(STM32[A-Z0-9]+)", text, re.IGNORECASE)
            if m:
                mcu_hint = m.group(1).upper()
                break

    return {
        "project_dir": str(root),
        "build_systems": build_systems,
        "mcu_hint": mcu_hint,
        "recommended_flags": _infer_cpu_flags(mcu_hint, fpu=fpu, float_abi=float_abi) + ["-O0", "-g3", "-ffunction-sections", "-fdata-sections"],
        "c_sources": c_sources,
        "cpp_sources": cpp_sources,
        "asm_sources": asm_sources,
        "include_dirs": include_dirs,
        "defines": defines,
        "linker_scripts": linker_scripts,
        "selected_linker_script": selected_ld,
    }


def build_project(
    project_dir: PathLike,
    output_elf: Optional[PathLike] = None,
    build_dir: Optional[PathLike] = None,
    flags: Optional[Sequence[str]] = None,
    include_dirs: Optional[Sequence[PathLike]] = None,
    defines: Optional[Sequence[str]] = None,
    linker_script: Optional[PathLike] = None,
    clean: bool = False,
    user_approved: bool = False,
) -> Dict[str, Any]:
    """Compile and link an embedded project using EmbiMind's bundled ARM toolchain."""
    if not user_approved:
        return {
            "success": False,
            "requires_approval": True,
            "error": "Building with EmbiMind's bundled ARM toolchain requires explicit user approval.",
            "hint": (
                "It is usually better to build the ELF in your firmware IDE (e.g., STM32CubeIDE) "
                "so all IDE-managed flags, startup files, and standard headers match. "
                "If you still want to build using EmbiMind's bundled ARM toolchain, ask the user "
                "for approval and call build_project(..., user_approved=True)."
            ),
        }

    try:
        tc_info = arm_toolchain.check_builtin_headers()
    except Exception:
        tc_info = {}
    if tc_info and not tc_info.get("has_builtin_headers", True):
        missing = tc_info.get("missing_builtin_headers", [])
        return {
            "success": False,
            "error_code": "INCOMPLETE_TOOLCHAIN",
            "error": (
                f"Active ARM toolchain is missing GCC builtin headers ({', '.join(missing)})."
            ),
            "hint": (
                "Build the ELF in your firmware IDE (e.g., STM32CubeIDE) and pass the resulting "
                ".elf path directly, or set EMBIMIND_TOOLCHAIN_DIR to a complete ARM GNU toolchain."
            ),
        }

    info = inspect_project(project_dir)
    root = Path(info["project_dir"])
    out_dir = Path(build_dir).expanduser().resolve() if build_dir else (root / "build")
    out_dir.mkdir(parents=True, exist_ok=True)

    elf_path = (
        Path(output_elf).expanduser().resolve()
        if output_elf
        else (out_dir / f"{root.name}.elf")
    )
    map_path = elf_path.with_suffix(".map")

    compile_flags = list(flags) if flags is not None else list(info["recommended_flags"])
    inc_dirs = list(include_dirs) if include_dirs is not None else list(info["include_dirs"])
    macro_defs = list(defines) if defines is not None else list(info["defines"])
    ld_script = str(Path(linker_script).expanduser().resolve()) if linker_script else info["selected_linker_script"]

    object_files: List[str] = []
    compiled_count = 0
    skipped_count = 0
    errors: List[Dict[str, Any]] = []

    def _needs_rebuild(src: Path, obj: Path) -> bool:
        if clean or not obj.is_file():
            return True
        return src.stat().st_mtime > obj.stat().st_mtime

    def _obj_path(src: Path) -> Path:
        try:
            rel = src.relative_to(root).with_suffix(".o")
        except ValueError:
            rel = Path(src.stem + ".o")
        return out_dir / "obj" / rel

    for src_str in info["c_sources"]:
        src = Path(src_str)
        obj = _obj_path(src)
        object_files.append(str(obj))
        if not _needs_rebuild(src, obj):
            skipped_count += 1
            continue
        res = compiler.compile_c(
            source=src,
            output=obj,
            flags=compile_flags,
            include_dirs=inc_dirs,
            defines=macro_defs,
        )
        if res["success"]:
            compiled_count += 1
        else:
            errors.append({"file": str(src), "stderr": res["stderr"]})

    for src_str in info["cpp_sources"]:
        src = Path(src_str)
        obj = _obj_path(src)
        object_files.append(str(obj))
        if not _needs_rebuild(src, obj):
            skipped_count += 1
            continue
        res = compiler.compile_cpp(
            source=src,
            output=obj,
            flags=compile_flags,
            include_dirs=inc_dirs,
            defines=macro_defs,
        )
        if res["success"]:
            compiled_count += 1
        else:
            errors.append({"file": str(src), "stderr": res["stderr"]})

    asm_flags = [f for f in compile_flags if f.startswith(("-mcpu=", "-mthumb", "-mfloat-abi=", "-mfpu=", "-g"))]
    asm_flags.extend(["-x", "assembler-with-cpp"])
    for src_str in info["asm_sources"]:
        src = Path(src_str)
        obj = _obj_path(src)
        object_files.append(str(obj))
        if not _needs_rebuild(src, obj):
            skipped_count += 1
            continue
        res = compiler._compile(
            "gcc",
            source=src,
            output=obj,
            flags=asm_flags,
            include_dirs=inc_dirs,
            defines=macro_defs,
        )
        if res["success"]:
            compiled_count += 1
        else:
            errors.append({"file": str(src), "stderr": res["stderr"]})

    if errors:
        return {
            "success": False,
            "project_dir": str(root),
            "compiled_count": compiled_count,
            "skipped_count": skipped_count,
            "errors": errors,
        }

    if not object_files:
        return {
            "success": False,
            "project_dir": str(root),
            "error": "No C, C++, or assembly source files found to build.",
        }

    link_flags = [f for f in compile_flags if f.startswith(("-mcpu=", "-mthumb", "-mfloat-abi=", "-mfpu="))]
    link_flags.extend(["-specs=nosys.specs", "-specs=nano.specs"])

    link_res = linker.link_elf(
        object_files=object_files,
        output=elf_path,
        linker_script=ld_script,
        flags=link_flags,
        map_file=map_path,
        gc_sections=True,
        print_memory_usage=True,
    )
    if not link_res["success"]:
        return {
            "success": False,
            "project_dir": str(root),
            "compiled_count": compiled_count,
            "skipped_count": skipped_count,
            "link_error": link_res["stderr"],
        }

    mem = elf_inspector.inspect_memory_usage(elf_path)
    return {
        "success": True,
        "project_dir": str(root),
        "elf_path": str(elf_path),
        "map_path": str(map_path),
        "linker_script": ld_script,
        "compiled_count": compiled_count,
        "skipped_count": skipped_count,
        "memory": mem.get("memory"),
    }

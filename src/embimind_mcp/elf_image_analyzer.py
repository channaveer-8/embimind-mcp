"""ELF load-image analyzer for EmbiMind MCP.

Parses ELF32/ELF64 headers, program headers (PT_LOAD), and section headers
to validate the actual loadable firmware image and runtime memory footprint
against a target hardware profile, without misclassifying non-allocatable
debug/metadata sections (.debug_*, .comment, .ARM.attributes) as target memory.
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import hardware_profiles

# ELF identification constants
_ELF_MAGIC = b"\x7fELF"
_ELFCLASS32 = 1
_ELFCLASS64 = 2
_ELFDATA2LSB = 1
_ELFDATA2MSB = 2

# ELF machine types
_EM_ARM = 40

# Program header types & flags
_PT_LOAD = 1
_PF_X = 0x1
_PF_W = 0x2
_PF_R = 0x4

# Section header types & flags
_SHT_NULL = 0
_SHT_PROGBITS = 1
_SHT_NOBITS = 8
_SHT_INIT_ARRAY = 14
_SHT_FINI_ARRAY = 15
_SHF_ALLOC = 0x2

_MACHINE_MAP = {
    _EM_ARM: "ARM",
}


class ELFAnalysisError(ValueError):
    """Raised when an ELF file is malformed, incompatible, or out of range."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        details: Optional[Dict[str, Any]] = None,
        recovery_suggestion: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.details = details or {}
        self.recovery_suggestion = recovery_suggestion


def _format_permissions(p_flags: int) -> str:
    r = "R" if (p_flags & _PF_R) else " "
    w = "W" if (p_flags & _PF_W) else " "
    x = "E" if (p_flags & _PF_X) else " "
    return f"{r} {w} {x}".strip()


def _read_cstr(strtab: bytes, offset: int) -> str:
    if offset < 0 or offset >= len(strtab):
        return ""
    end = strtab.find(b"\x00", offset)
    if end == -1:
        return strtab[offset:].decode("utf-8", errors="replace")
    return strtab[offset:end].decode("utf-8", errors="replace")


def _in_range(start: int, end: int, region_origin: int, region_end: int) -> bool:
    return region_origin <= start and end <= region_end


def _check_interval_overflow(start: int, size: int, max_addr: int, label: str) -> int:
    if start < 0 or size < 0:
        raise ELFAnalysisError(
            "ELF_INVALID",
            f"Negative address or size in {label}.",
        )
    end = start + size
    if end > max_addr:
        raise ELFAnalysisError(
            "ELF_INVALID",
            f"Address range overflow in {label}: {hex(start)} + {size} exceeds address space.",
        )
    return end


def analyze_elf_load_image(
    elf_path: str | Path,
    target_profile: Dict[str, Any],
    *,
    bootloader_end: Optional[int] = None,
) -> Dict[str, Any]:
    """Parse an ELF binary and validate its loadable image against *target_profile*.

    Uses PT_LOAD program headers for initialized load bytes (respecting p_paddr as
    LMA and p_vaddr as runtime VMA) and SHF_ALLOC / SHT_NOBITS section headers for
    runtime memory validation. Non-allocatable sections (.debug_*, .comment,
    .ARM.attributes, etc.) are recorded in ``ignored_non_alloc_sections`` and are
    never checked against target Flash/RAM bounds.
    """
    path = Path(elf_path)
    data = path.read_bytes()
    file_size = len(data)

    if file_size < 52 or data[:4] != _ELF_MAGIC:
        raise ELFAnalysisError(
            "ELF_INVALID",
            f"File is not a valid ELF binary: {path}",
        )

    ei_class = data[4]
    ei_data = data[5]
    if ei_class not in (_ELFCLASS32, _ELFCLASS64):
        raise ELFAnalysisError("ELF_INVALID", f"Unsupported ELF class: {ei_class}")
    if ei_data not in (_ELFDATA2LSB, _ELFDATA2MSB):
        raise ELFAnalysisError("ELF_INVALID", f"Unsupported ELF endianness: {ei_data}")

    endian_prefix = "<" if ei_data == _ELFDATA2LSB else ">"
    elf_class_name = "ELF32" if ei_class == _ELFCLASS32 else "ELF64"
    endianness_name = "little" if ei_data == _ELFDATA2LSB else "big"
    max_addr = 0x1_0000_0000 if ei_class == _ELFCLASS32 else 0x1_0000_0000_0000_0000

    if ei_class == _ELFCLASS32:
        (
            _e_type,
            e_machine,
            _e_version,
            e_entry,
            e_phoff,
            e_shoff,
            _e_flags,
            e_ehsize,
            e_phentsize,
            e_phnum,
            e_shentsize,
            e_shnum,
            e_shstrndx,
        ) = struct.unpack_from(f"{endian_prefix}HHIIIIIHHHHHH", data, 16)
    else:
        if file_size < 64:
            raise ELFAnalysisError("ELF_INVALID", "Truncated ELF64 header.")
        (
            _e_type,
            e_machine,
            _e_version,
            e_entry,
            e_phoff,
            e_shoff,
            _e_flags,
            e_ehsize,
            e_phentsize,
            e_phnum,
            e_shentsize,
            e_shnum,
            e_shstrndx,
        ) = struct.unpack_from(f"{endian_prefix}HHIQQQIHHHHHH", data, 16)

    machine_name = _MACHINE_MAP.get(e_machine, f"UNKNOWN({e_machine})")
    expected_machine = target_profile.get("elf_machine", "ARM")
    if ei_class != _ELFCLASS32 or machine_name != expected_machine:
        raise ELFAnalysisError(
            "ELF_INVALID",
            f"Incompatible ELF architecture: got class={elf_class_name}, machine={machine_name}; expected ELF32/{expected_machine}.",
            details={"class": elf_class_name, "machine": machine_name},
        )

    if e_phnum == 0 or e_phoff == 0:
        raise ELFAnalysisError(
            "ELF_INVALID",
            "ELF contains no program headers (PT_LOAD).",
            recovery_suggestion="Link the firmware with a valid linker script (.ld) so PT_LOAD segments are emitted.",
        )

    min_ph_size = 32 if ei_class == _ELFCLASS32 else 56
    if e_phentsize < min_ph_size or e_phoff + e_phnum * e_phentsize > file_size:
        raise ELFAnalysisError(
            "ELF_INVALID",
            "ELF program header table is malformed or truncated.",
        )

    flash_origin = target_profile["flash"]["origin"]
    flash_end = target_profile["flash"]["end"]
    ram_origin = target_profile["ram"]["origin"]
    ram_end = target_profile["ram"]["end"]
    mcu_name = target_profile["mcu"]

    load_segments: List[Dict[str, Any]] = []
    flash_load_intervals: List[Tuple[int, int]] = []
    all_load_intervals: List[Tuple[int, int]] = []
    affected_sectors: set[int] = set()

    for idx in range(e_phnum):
        off = e_phoff + idx * e_phentsize
        p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_flags, _p_align = struct.unpack_from(
            f"{endian_prefix}IIIIIIII", data, off
        )
        if p_type != _PT_LOAD:
            continue

        if p_filesz > p_memsz:
            raise ELFAnalysisError(
                "ELF_INVALID",
                f"Malformed PT_LOAD segment #{idx}: p_filesz ({p_filesz}) exceeds p_memsz ({p_memsz}).",
            )
        if p_offset + p_filesz > file_size:
            raise ELFAnalysisError(
                "ELF_INVALID",
                f"Truncated PT_LOAD segment #{idx}: file offset {p_offset} + size {p_filesz} exceeds file size {file_size}.",
            )

        vaddr_end = _check_interval_overflow(p_vaddr, p_memsz, max_addr, f"PT_LOAD#{idx}.vaddr")
        load_addr = p_paddr
        load_end = _check_interval_overflow(load_addr, p_filesz, max_addr, f"PT_LOAD#{idx}.paddr")

        # Validate runtime range (vaddr..vaddr+memsz) if memsz > 0
        if p_memsz > 0:
            v_in_flash = _in_range(p_vaddr, vaddr_end, flash_origin, flash_end)
            v_in_ram = _in_range(p_vaddr, vaddr_end, ram_origin, ram_end)
            if not (v_in_flash or v_in_ram):
                raise ELFAnalysisError(
                    "MEMORY_RANGE_INVALID",
                    f"PT_LOAD segment #{idx} runtime range ({hex(p_vaddr)}..{hex(vaddr_end)}) lies outside {mcu_name} flash ({hex(flash_origin)}..{hex(flash_end)}) and RAM ({hex(ram_origin)}..{hex(ram_end)}).",
                    details={"segment_index": idx, "vaddr": hex(p_vaddr), "memsz": p_memsz},
                    recovery_suggestion="Check your linker script (.ld) MEMORY origins and lengths.",
                )

        if p_filesz == 0:
            continue

        # Validate initialized load range (paddr..paddr+filesz)
        l_in_flash = _in_range(load_addr, load_end, flash_origin, flash_end)
        l_in_ram = _in_range(load_addr, load_end, ram_origin, ram_end)
        if not (l_in_flash or l_in_ram):
            raise ELFAnalysisError(
                "MEMORY_RANGE_INVALID",
                f"PT_LOAD segment #{idx} load range ({hex(load_addr)}..{hex(load_end)}) lies outside {mcu_name} flash ({hex(flash_origin)}..{hex(flash_end)}) and RAM ({hex(ram_origin)}..{hex(ram_end)}).",
                details={"segment_index": idx, "load_address": hex(load_addr), "filesz": p_filesz},
                recovery_suggestion="Check your linker script (.ld) AT> / LMA placement.",
            )

        # Detect overlapping load ranges across PT_LOAD segments
        for prev_start, prev_end in all_load_intervals:
            if load_addr < prev_end and load_end > prev_start:
                raise ELFAnalysisError(
                    "ELF_INVALID",
                    f"Overlapping PT_LOAD segments detected: {hex(load_addr)}..{hex(load_end)} overlaps {hex(prev_start)}..{hex(prev_end)}.",
                    details={"segment_index": idx},
                )
        all_load_intervals.append((load_addr, load_end))

        seg_sectors: List[int] = []
        if l_in_flash:
            if bootloader_end is not None and load_addr < bootloader_end:
                raise ELFAnalysisError(
                    "MEMORY_RANGE_INVALID",
                    f"PT_LOAD segment #{idx} at {hex(load_addr)} overlaps protected bootloader region (< {hex(bootloader_end)}).",
                    details={"segment_index": idx, "load_address": hex(load_addr), "bootloader_end": hex(bootloader_end)},
                )
            seg_sectors = hardware_profiles.find_affected_sectors(target_profile, load_addr, p_filesz)
            affected_sectors.update(seg_sectors)
            flash_load_intervals.append((load_addr, load_end))

        load_segments.append(
            {
                "index": idx,
                "file_offset": hex(p_offset),
                "load_address": hex(load_addr),
                "load_end_exclusive": hex(load_end),
                "runtime_address": hex(p_vaddr),
                "runtime_end_exclusive": hex(vaddr_end),
                "file_size": p_filesz,
                "memory_size": p_memsz,
                "permissions": _format_permissions(p_flags),
                "target_region": "flash" if l_in_flash else "ram",
                "sectors": seg_sectors,
            }
        )

    if not flash_load_intervals:
        raise ELFAnalysisError(
            "ELF_INVALID",
            "ELF contains no initialized PT_LOAD segments targeting flash.",
            recovery_suggestion="Ensure the ELF was linked with startup code and a valid flash linker script.",
        )

    # Parse section headers for runtime (SHF_ALLOC / SHT_NOBITS) and metadata classification
    runtime_sections: List[Dict[str, Any]] = []
    ignored_non_alloc_sections: List[str] = []

    if e_shnum > 0 and e_shoff > 0:
        min_sh_size = 40
        if e_shentsize < min_sh_size or e_shoff + e_shnum * e_shentsize > file_size:
            raise ELFAnalysisError(
                "ELF_INVALID",
                "ELF section header table is malformed or truncated.",
            )

        shstrtab = b""
        if e_shstrndx < e_shnum:
            str_off = e_shoff + e_shstrndx * e_shentsize
            _sn, _st, _sf, _sa, sh_offset, sh_size, _sl, _si, _sal, _se = struct.unpack_from(
                f"{endian_prefix}IIIIIIIIII", data, str_off
            )
            if sh_offset + sh_size <= file_size:
                shstrtab = data[sh_offset : sh_offset + sh_size]

        for s_idx in range(e_shnum):
            s_off = e_shoff + s_idx * e_shentsize
            sh_name_idx, sh_type, sh_flags, sh_addr, _sh_offset, sh_size, _sh_link, _sh_info, _sh_addralign, _sh_entsize = (
                struct.unpack_from(f"{endian_prefix}IIIIIIIIII", data, s_off)
            )
            if sh_type == _SHT_NULL or sh_size == 0:
                continue

            sec_name = _read_cstr(shstrtab, sh_name_idx) or f"<section_{s_idx}>"

            if not (sh_flags & _SHF_ALLOC):
                ignored_non_alloc_sections.append(sec_name)
                continue

            sec_end = _check_interval_overflow(sh_addr, sh_size, max_addr, f"section '{sec_name}'")
            in_flash = _in_range(sh_addr, sec_end, flash_origin, flash_end)
            in_ram = _in_range(sh_addr, sec_end, ram_origin, ram_end)

            if sh_type == _SHT_NOBITS:
                if not in_ram:
                    raise ELFAnalysisError(
                        "MEMORY_RANGE_INVALID",
                        f"NOBITS section '{sec_name}' ({hex(sh_addr)}..{hex(sec_end)}) lies outside {mcu_name} RAM ({hex(ram_origin)}..{hex(ram_end)}).",
                        details={"section": sec_name, "address": hex(sh_addr), "size": sh_size},
                        recovery_suggestion="Check your linker script (.ld) RAM placement for .bss.",
                    )
                runtime_sections.append(
                    {
                        "name": sec_name,
                        "address": hex(sh_addr),
                        "size": sh_size,
                        "type": "NOBITS",
                        "region": "ram",
                    }
                )
            else:
                if not (in_flash or in_ram):
                    raise ELFAnalysisError(
                        "MEMORY_RANGE_INVALID",
                        f"Allocated section '{sec_name}' ({hex(sh_addr)}..{hex(sec_end)}) lies outside {mcu_name} flash ({hex(flash_origin)}..{hex(flash_end)}) and RAM ({hex(ram_origin)}..{hex(ram_end)}).",
                        details={"section": sec_name, "address": hex(sh_addr), "size": sh_size},
                        recovery_suggestion="Check your linker script (.ld) MEMORY origins and lengths.",
                    )
                runtime_sections.append(
                    {
                        "name": sec_name,
                        "address": hex(sh_addr),
                        "size": sh_size,
                        "type": "PROGBITS" if sh_type == _SHT_PROGBITS else str(sh_type),
                        "region": "flash" if in_flash else "ram",
                    }
                )

    sorted_load_ranges = [
        {"start": hex(s), "end_exclusive": hex(e)}
        for s, e in sorted(flash_load_intervals)
    ]

    return {
        "success": True,
        "architecture": machine_name,
        "elf_class": elf_class_name,
        "endianness": endianness_name,
        "entry_point": hex(e_entry),
        "load_segments": load_segments,
        "load_ranges": sorted_load_ranges,
        "affected_sectors": sorted(affected_sectors),
        "runtime_sections": runtime_sections,
        "ignored_non_alloc_sections": ignored_non_alloc_sections,
        "diagnostics": [],
    }

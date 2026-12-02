"""Hardware profiles and memory-map definitions for EmbiMind MCP."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

STM32F411_SECTORS: List[Dict[str, Any]] = [
    {"sector": 0, "start": 0x08000000, "size": 16 * 1024},
    {"sector": 1, "start": 0x08004000, "size": 16 * 1024},
    {"sector": 2, "start": 0x08008000, "size": 16 * 1024},
    {"sector": 3, "start": 0x0800C000, "size": 16 * 1024},
    {"sector": 4, "start": 0x08010000, "size": 64 * 1024},
    {"sector": 5, "start": 0x08020000, "size": 128 * 1024},
    {"sector": 6, "start": 0x08040000, "size": 128 * 1024},
    {"sector": 7, "start": 0x08060000, "size": 128 * 1024},
]

HARDWARE_PROFILES: Dict[str, Dict[str, Any]] = {
    "STM32F411VETx": {
        "mcu": "STM32F411VETx",
        "family": "STM32F4",
        "arch": "ARM Cortex-M4",
        "elf_machine": "ARM",
        "cpuid_expected": 0x410FC241,
        "dbgmcu_idcode_addr": 0xE0042000,
        "expected_dev_id": 0x431,
        "interface_config": "interface/stlink.cfg",
        "target_config": "target/stm32f4x.cfg",
        "transport": "swd",
        "reset_config": "srst_only",
        "flash": {
            "origin": 0x08000000,
            "size": 512 * 1024,
            "end": 0x08080000,
            "sectors": STM32F411_SECTORS,
        },
        "ram": {
            "origin": 0x20000000,
            "size": 128 * 1024,
            "end": 0x20020000,
        },
        "reserved_regions": [
            {"name": "System Memory (Bootloader)", "origin": 0x1FFF0000, "end": 0x1FFF7A10},
            {"name": "Option Bytes", "origin": 0x1FFFC000, "end": 0x1FFFC010},
        ],
        "capabilities": ["swd", "hardware_breakpoints", "watchpoints", "rtt", "swo"],
    },
    "STM32F411RE": {
        "mcu": "STM32F411RE",
        "family": "STM32F4",
        "arch": "ARM Cortex-M4",
        "elf_machine": "ARM",
        "cpuid_expected": 0x410FC241,
        "dbgmcu_idcode_addr": 0xE0042000,
        "expected_dev_id": 0x431,
        "interface_config": "interface/stlink.cfg",
        "target_config": "target/stm32f4x.cfg",
        "transport": "swd",
        "reset_config": "srst_only",
        "flash": {
            "origin": 0x08000000,
            "size": 512 * 1024,
            "end": 0x08080000,
            "sectors": STM32F411_SECTORS,
        },
        "ram": {
            "origin": 0x20000000,
            "size": 128 * 1024,
            "end": 0x20020000,
        },
        "reserved_regions": [
            {"name": "System Memory (Bootloader)", "origin": 0x1FFF0000, "end": 0x1FFF7A10},
            {"name": "Option Bytes", "origin": 0x1FFFC000, "end": 0x1FFFC010},
        ],
        "capabilities": ["swd", "hardware_breakpoints", "watchpoints", "rtt", "swo"],
    },
}

_ALIASES: Dict[str, str] = {
    "stm32f411vetx": "STM32F411VETx",
    "stm32f411_test": "STM32F411VETx",
    "stm32f411-discovery": "STM32F411VETx",
    "stm32f4discovery": "STM32F411VETx",
    "stm32f411re": "STM32F411RE",
    "stm32f411retx": "STM32F411RE",
    "stm32f4x": "STM32F411VETx",
}


def get_profile(name_or_board: Optional[str]) -> Optional[Dict[str, Any]]:
    """Resolve a hardware profile by MCU name or registered board alias."""
    if not name_or_board:
        return None
    key = name_or_board.strip()
    if key in HARDWARE_PROFILES:
        return HARDWARE_PROFILES[key]
    alias = _ALIASES.get(key.lower())
    if alias:
        return HARDWARE_PROFILES[alias]
    if "stm32f411" in key.lower():
        return HARDWARE_PROFILES["STM32F411VETx"]
    return None


def resolve_target_profile(board_or_mcu: Optional[str]) -> Optional[Dict[str, Any]]:
    """Resolve a registered board name, target config, or MCU name to a hardware profile."""
    profile = get_profile(board_or_mcu)
    if profile:
        return profile
    if not board_or_mcu:
        return None

    try:
        from . import target_database

        targets = target_database.load_targets()
        key_lower = board_or_mcu.strip().lower()
        entry = targets.get(board_or_mcu.strip())
        if entry is None:
            for name, cfg in targets.items():
                if name.lower() == key_lower:
                    entry = cfg
                    break
        if isinstance(entry, dict):
            for candidate in (
                entry.get("mcu"),
                Path(str(entry.get("target", ""))).stem,
            ):
                if candidate:
                    resolved = get_profile(str(candidate))
                    if resolved:
                        return resolved
    except Exception:
        pass
    return None


def get_memory_map(target_name: str) -> Dict[str, Any]:
    """Return formatted flash, RAM, and reserved regions for a target."""
    profile = get_profile(target_name)
    if not profile:
        return {
            "success": False,
            "error_code": "TARGET_NOT_FOUND",
            "message": f"No hardware profile found for '{target_name}'.",
            "supported_targets": sorted(HARDWARE_PROFILES.keys()),
        }

    flash = profile["flash"]
    ram = profile["ram"]
    return {
        "success": True,
        "target": profile["mcu"],
        "arch": profile["arch"],
        "flash": {
            "origin": hex(flash["origin"]),
            "end": hex(flash["end"]),
            "size_bytes": flash["size"],
            "sectors": [
                {
                    "sector": s["sector"],
                    "start": hex(s["start"]),
                    "end": hex(s["start"] + s["size"]),
                    "size_bytes": s["size"],
                }
                for s in flash["sectors"]
            ],
        },
        "ram": {
            "origin": hex(ram["origin"]),
            "end": hex(ram["end"]),
            "size_bytes": ram["size"],
        },
        "reserved_regions": [
            {
                "name": r["name"],
                "origin": hex(r["origin"]),
                "end": hex(r["end"]),
            }
            for r in profile["reserved_regions"]
        ],
    }


def find_affected_sectors(profile: Dict[str, Any], start: int, size: int) -> List[int]:
    """Return flash sector indices touched by [start, start + size)."""
    if size <= 0:
        return []
    end = start + size
    affected: List[int] = []
    for sec in profile["flash"]["sectors"]:
        sec_start = sec["start"]
        sec_end = sec_start + sec["size"]
        if start < sec_end and end > sec_start:
            affected.append(sec["sector"])
    return affected

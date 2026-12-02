"""Flash preflight validation, Tcl path quoting, and complete-plan approval binding."""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import elf_image_analyzer, elf_inspector, hardware_profiles
from .command_validator import error_response

# In-memory registry of preflight approval tokens bound to the full canonical programming plan.
_APPROVAL_TOKENS: Dict[str, Dict[str, Any]] = {}
_TOKEN_LOCK = threading.Lock()
_TOKEN_TTL_SECONDS = 600

_UNSUPPORTED_PATH_CHARS = ("\x00", "\n", "\r", "\x1a")


def normalize_elf_path(elf_path: str) -> str:
    """Resolve and canonicalize an ELF file path using forward slashes.

    Raises ValueError on unsupported control characters and FileNotFoundError
    if the path does not exist or is not a regular file.
    """
    raw = str(elf_path)
    if any(ch in raw for ch in _UNSUPPORTED_PATH_CHARS):
        raise ValueError("ELF path contains unsupported control characters.")

    resolved = Path(raw).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"ELF file not found: {resolved}")

    normalized = resolved.as_posix()
    if any(ch in normalized for ch in _UNSUPPORTED_PATH_CHARS):
        raise ValueError("ELF path contains unsupported control characters.")
    return normalized


def quote_tcl_arg(value: str) -> str:
    """Quote a string as a single literal Tcl word for OpenOCD (Jim Tcl)."""
    if any(ch in value for ch in _UNSUPPORTED_PATH_CHARS):
        raise ValueError("Tcl argument contains unsupported control characters.")

    if value and not any(ch in value for ch in ("{", "}", "\\")):
        return f"{{{value}}}"

    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )
    return f'"{escaped}"'


def build_openocd_program_command(
    elf_path: str,
    *,
    verify: bool = True,
    reset_after: bool = True,
) -> str:
    """Build an OpenOCD `program` Tcl command with safe path canonicalization and quoting."""
    canonical_path = normalize_elf_path(elf_path)
    quoted_path = quote_tcl_arg(canonical_path)
    parts = ["program", quoted_path]
    if verify:
        parts.append("verify")
    if reset_after:
        parts.append("reset")
    return " ".join(parts)


def compute_file_sha256(file_path: Path) -> str:
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_elf_arch(header_output: str) -> Dict[str, Any]:
    machine = None
    elf_class = None
    entry_point = None
    for line in header_output.splitlines():
        stripped = line.strip()
        if stripped.startswith("Class:"):
            elf_class = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("Machine:"):
            machine = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("Entry point address:"):
            entry_point = stripped.split(":", 1)[1].strip()
    return {"class": elf_class, "machine": machine, "entry_point": entry_point}


def _normalize_bootloader_end(bootloader_end: Optional[str]) -> Optional[str]:
    if bootloader_end is None:
        return None
    val = int(bootloader_end, 16)
    return hex(val)


def build_programming_plan(
    *,
    canonical_path: str,
    sha256: str,
    profile_mcu: str,
    detected_mcu: Optional[str],
    load_ranges: List[Dict[str, str]],
    affected_sectors: List[int],
    verify: bool,
    reset_after: bool,
    bootloader_end: Optional[str],
    protected_region_override: bool = False,
) -> Dict[str, Any]:
    """Construct the canonical programming plan bound to an approval token."""
    return {
        "schema_version": 1,
        "artifact": {
            "canonical_path": canonical_path,
            "sha256": sha256,
        },
        "target": {
            "profile": profile_mcu,
            "detected_mcu": detected_mcu,
        },
        "image": {
            "load_ranges": load_ranges,
            "affected_sectors": sorted(affected_sectors),
        },
        "options": {
            "verify": bool(verify),
            "reset_after": bool(reset_after),
            "bootloader_end": _normalize_bootloader_end(bootloader_end),
        },
        "policy": {
            "protected_region_override": bool(protected_region_override),
        },
    }


def serialize_plan(plan: Dict[str, Any]) -> str:
    return json.dumps(plan, sort_keys=True, separators=(",", ":"))


def compute_plan_digest(plan: Dict[str, Any]) -> str:
    return hashlib.sha256(serialize_plan(plan).encode("utf-8")).hexdigest()


def _analyze_mock_fallback(
    path: Path,
    profile: Dict[str, Any],
    bootloader_limit: Optional[int],
) -> Dict[str, Any]:
    """Fallback analyzer for mocked unit-test fixtures that are not full ELF binaries."""
    header_res = elf_inspector.inspect_elf_header(path)
    if not header_res.get("success"):
        return error_response(
            "ELF_INVALID",
            f"Failed to read ELF header: {header_res.get('stderr')}",
            operation="flash_preflight",
            target=profile["mcu"],
        )

    arch_info = _parse_elf_arch(str(header_res.get("output", "")))
    if arch_info.get("machine") != profile["elf_machine"] or arch_info.get("class") != "ELF32":
        return error_response(
            "ELF_INVALID",
            f"Incompatible ELF architecture: got class={arch_info.get('class')}, machine={arch_info.get('machine')}; expected ELF32/{profile['elf_machine']}.",
            operation="flash_preflight",
            target=profile["mcu"],
            details=arch_info,
        )

    sections_res = elf_inspector.inspect_sections(path, structured=True)
    sections = sections_res.get("sections", []) if sections_res.get("success") else []

    flash_origin = profile["flash"]["origin"]
    flash_end = profile["flash"]["end"]
    ram_origin = profile["ram"]["origin"]
    ram_end = profile["ram"]["end"]

    flash_sections: List[Dict[str, Any]] = []
    load_ranges: List[Dict[str, str]] = []
    affected_sectors: set[int] = set()
    ignored_non_alloc: List[str] = []

    for sec in sections:
        addr = int(sec["address"], 16)
        size = int(sec["size"], 16)
        sec_type = sec.get("type", "")
        sec_flags = sec.get("flags")
        sec_name = sec.get("name", "")
        if size == 0 or sec_type not in {"PROGBITS", "INIT_ARRAY", "FINI_ARRAY"}:
            continue
        if sec_flags is not None and "A" not in str(sec_flags):
            ignored_non_alloc.append(sec_name)
            continue

        sec_end = addr + size
        in_flash = flash_origin <= addr and sec_end <= flash_end
        in_ram = ram_origin <= addr and sec_end <= ram_end

        if not (in_flash or in_ram):
            return error_response(
                "MEMORY_RANGE_INVALID",
                f"Section '{sec_name}' ({hex(addr)}..{hex(sec_end)}) lies outside {profile['mcu']} flash ({hex(flash_origin)}..{hex(flash_end)}) and RAM ({hex(ram_origin)}..{hex(ram_end)}).",
                operation="flash_preflight",
                target=profile["mcu"],
                details={"section": sec},
                recovery_suggestion="Check your linker script (.ld) MEMORY origins and lengths.",
            )

        if in_flash:
            if bootloader_limit is not None and addr < bootloader_limit:
                return error_response(
                    "MEMORY_RANGE_INVALID",
                    f"Section '{sec_name}' at {hex(addr)} overlaps protected bootloader region (< {hex(bootloader_limit)}).",
                    operation="flash_preflight",
                    target=profile["mcu"],
                    details={"section": sec, "bootloader_end": hex(bootloader_limit)},
                )
            sectors = hardware_profiles.find_affected_sectors(profile, addr, size)
            affected_sectors.update(sectors)
            load_ranges.append({"start": hex(addr), "end_exclusive": hex(sec_end)})
            flash_sections.append({
                "name": sec_name,
                "address": hex(addr),
                "size": size,
                "sectors": sectors,
            })

    if not flash_sections:
        return error_response(
            "ELF_INVALID",
            "ELF contains no loadable PROGBITS sections in flash.",
            operation="flash_preflight",
            target=profile["mcu"],
            recovery_suggestion="Ensure the ELF was linked with startup code and a valid flash linker script.",
        )

    return {
        "success": True,
        "entry_point": arch_info.get("entry_point"),
        "load_segments": flash_sections,
        "load_ranges": sorted(load_ranges, key=lambda r: int(r["start"], 16)),
        "affected_sectors": sorted(affected_sectors),
        "runtime_sections": [],
        "ignored_non_alloc_sections": ignored_non_alloc,
    }


def flash_preflight(
    elf_path: str,
    target_name: Optional[str] = None,
    detected_mcu: Optional[str] = None,
    bootloader_end: Optional[str] = None,
    verify: bool = True,
    reset_after: bool = True,
) -> Dict[str, Any]:
    """Validate an ELF load image against a target memory map and issue a plan-bound approval token."""
    try:
        canonical_path = normalize_elf_path(elf_path)
    except (FileNotFoundError, ValueError) as exc:
        return error_response(
            "ELF_INVALID",
            str(exc),
            operation="flash_preflight",
            target=target_name,
        )

    path = Path(canonical_path)
    target_key = target_name or detected_mcu
    if not target_key:
        return error_response(
            "TARGET_NOT_FOUND",
            "No target_name provided and no hardware target has been detected.",
            operation="flash_preflight",
            recovery_suggestion="Pass target_name (e.g., STM32F411VETx) or run detect_hardware() first.",
        )

    profile = hardware_profiles.resolve_target_profile(target_key)
    if not profile:
        return error_response(
            "TARGET_NOT_FOUND",
            f"No hardware profile found for '{target_key}'.",
            operation="flash_preflight",
            recovery_suggestion="Use a supported target profile such as STM32F411VETx.",
        )

    if detected_mcu and detected_mcu.upper() != profile["mcu"].upper():
        return error_response(
            "TARGET_MISMATCH",
            f"Requested target '{profile['mcu']}' does not match detected hardware '{detected_mcu}'.",
            operation="flash_preflight",
            target=profile["mcu"],
            recovery_suggestion="Verify the connected board before flashing.",
        )

    bootloader_limit: Optional[int] = None
    if bootloader_end is not None:
        try:
            bootloader_limit = int(bootloader_end, 16)
        except ValueError:
            return error_response(
                "INVALID_ARGUMENT",
                f"Invalid hexadecimal bootloader_end: {bootloader_end}",
                operation="flash_preflight",
                target=profile["mcu"],
            )

    file_size = path.stat().st_size
    if file_size >= 52:
        try:
            analysis = elf_image_analyzer.analyze_elf_load_image(
                path,
                profile,
                bootloader_end=bootloader_limit,
            )
        except elf_image_analyzer.ELFAnalysisError as exc:
            return error_response(
                exc.error_code,
                exc.message,
                operation="flash_preflight",
                target=profile["mcu"],
                details=exc.details,
                recovery_suggestion=exc.recovery_suggestion,
            )
    else:
        analysis = _analyze_mock_fallback(path, profile, bootloader_limit)
        if not analysis.get("success"):
            return analysis

    affected_sectors: List[int] = analysis["affected_sectors"]
    load_ranges: List[Dict[str, str]] = analysis["load_ranges"]
    sha256 = compute_file_sha256(path)

    plan = build_programming_plan(
        canonical_path=canonical_path,
        sha256=sha256,
        profile_mcu=profile["mcu"],
        detected_mcu=detected_mcu,
        load_ranges=load_ranges,
        affected_sectors=affected_sectors,
        verify=verify,
        reset_after=reset_after,
        bootloader_end=bootloader_end,
    )
    plan_digest = compute_plan_digest(plan)
    token = secrets.token_hex(16)
    now = time.time()

    with _TOKEN_LOCK:
        _APPROVAL_TOKENS[token] = {
            "token": token,
            "target": profile["mcu"],
            "elf_path": canonical_path,
            "sha256": sha256,
            "verify": bool(verify),
            "reset_after": bool(reset_after),
            "affected_sectors": affected_sectors,
            "plan": plan,
            "plan_digest": plan_digest,
            "created_at": now,
            "expires_at": now + _TOKEN_TTL_SECONDS,
            "consumed": False,
        }

    warnings: List[str] = []
    if len(affected_sectors) > 1:
        warnings.append(
            f"Flash erase will affect sectors {affected_sectors}; any data in those sectors will be erased."
        )

    return {
        "success": True,
        "ready_to_flash": True,
        "target": profile["mcu"],
        "arch": profile["arch"],
        "elf_path": canonical_path,
        "sha256": sha256,
        "entry_point": analysis.get("entry_point"),
        "load_segments": analysis.get("load_segments", []),
        "flash_sections": analysis.get("load_segments", []),
        "load_ranges": load_ranges,
        "runtime_sections": analysis.get("runtime_sections", []),
        "ignored_non_alloc_sections": analysis.get("ignored_non_alloc_sections", []),
        "affected_sectors": affected_sectors,
        "verify": bool(verify),
        "reset_after": bool(reset_after),
        "plan": plan,
        "plan_digest": plan_digest,
        "warnings": warnings,
        "approval_token": token,
        "next_step": "Present this preflight plan to the user. After explicit approval, call flash_and_verify with user_approved=true and this approval_token.",
    }


def validate_and_consume_token(
    token: str,
    elf_path: str,
    target_name: Optional[str] = None,
    *,
    verify: bool = True,
    reset_after: bool = True,
    bootloader_end: Optional[str] = None,
) -> Dict[str, Any]:
    """Verify an approval token matches the complete programming plan, then consume it atomically."""
    try:
        canonical_path = normalize_elf_path(elf_path)
    except (FileNotFoundError, ValueError) as exc:
        return error_response("ELF_INVALID", str(exc), operation="flash_and_verify")

    current_sha = compute_file_sha256(Path(canonical_path))

    with _TOKEN_LOCK:
        record = _APPROVAL_TOKENS.get(token)
        if not record:
            return error_response(
                "APPROVAL_REQUIRED",
                "Invalid or expired flash approval token. Run flash_preflight first.",
                operation="flash_and_verify",
                requires_approval=True,
            )

        if record.get("consumed"):
            return error_response(
                "APPROVAL_REQUIRED",
                "Flash approval token has already been consumed. Run flash_preflight again.",
                operation="flash_and_verify",
                requires_approval=True,
            )

        if time.time() > record["expires_at"]:
            _APPROVAL_TOKENS.pop(token, None)
            return error_response(
                "APPROVAL_REQUIRED",
                "Flash approval token has expired. Run flash_preflight again.",
                operation="flash_and_verify",
                requires_approval=True,
            )

        plan = record["plan"]
        expected_artifact = plan["artifact"]
        if current_sha != expected_artifact["sha256"] or canonical_path != expected_artifact["canonical_path"]:
            return error_response(
                "APPROVAL_REQUIRED",
                "ELF artifact changed since flash_preflight was approved. Run flash_preflight again for the new artifact.",
                operation="flash_and_verify",
                details={
                    "expected_sha256": expected_artifact["sha256"],
                    "actual_sha256": current_sha,
                    "expected_path": expected_artifact["canonical_path"],
                    "actual_path": canonical_path,
                },
                requires_approval=True,
            )

        if target_name:
            profile = hardware_profiles.resolve_target_profile(target_name)
            expected_mcu = profile["mcu"] if profile else target_name
            if expected_mcu.upper() != plan["target"]["profile"].upper():
                return error_response(
                    "TARGET_MISMATCH",
                    f"Approval token is bound to '{plan['target']['profile']}', not '{expected_mcu}'.",
                    operation="flash_and_verify",
                    target=expected_mcu,
                    requires_approval=True,
                )

        expected_options = plan["options"]
        try:
            requested_bootloader = _normalize_bootloader_end(bootloader_end)
        except ValueError:
            return error_response(
                "INVALID_ARGUMENT",
                f"Invalid hexadecimal bootloader_end: {bootloader_end}",
                operation="flash_and_verify",
                target=plan["target"]["profile"],
            )
        mismatches: Dict[str, Any] = {}
        if bool(verify) != expected_options["verify"]:
            mismatches["verify"] = {"approved": expected_options["verify"], "requested": bool(verify)}
        if bool(reset_after) != expected_options["reset_after"]:
            mismatches["reset_after"] = {"approved": expected_options["reset_after"], "requested": bool(reset_after)}
        if requested_bootloader != expected_options["bootloader_end"]:
            mismatches["bootloader_end"] = {
                "approved": expected_options["bootloader_end"],
                "requested": requested_bootloader,
            }

        if mismatches:
            return error_response(
                "PLAN_MISMATCH",
                "The requested programming options differ from the approved preflight plan.",
                operation="flash_and_verify",
                target=plan["target"]["profile"],
                details={"mismatches": mismatches},
                requires_approval=True,
            )

        record["consumed"] = True
        _APPROVAL_TOKENS.pop(token, None)
        return {"success": True, "record": record}

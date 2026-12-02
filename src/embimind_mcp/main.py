"""EmbiMind MCP server.

The MCP layer exposes ARM GNU toolchain build and ELF-inspection tools,
alongside the existing OpenOCD and GDB managers.
"""

from __future__ import annotations

import argparse
import atexit
import functools
import json
import logging
import re
import sys
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Any

logging.basicConfig(
    level=logging.INFO,
    format="[embimind] %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger(__name__)

from mcp.server.mcpserver import MCPServer

from embimind_mcp import __version__, config, target_database
from embimind_mcp.gdb_manager import GDBManager, GDBResult
from embimind_mcp.openocd_manager import openocd_manager
from embimind_mcp.session_manager import TargetLockError, session_manager
from embimind_mcp.toolchain_manager import validate_toolchain
from embimind_mcp.utils import _ensure_toolchain

from embimind_mcp import (
    arm_toolchain,
    binary_generator,
    command_validator,
    compiler,
    elf_inspector,
    flash_manager,
    hardware_profiles,
    linker,
    project_builder,
)


EMBIMIND_INSTRUCTIONS = """EmbiMind MCP connects AI assistants to ARM GNU build tools, OpenOCD, and ARM GDB.
Key operating rules:
1. Build preference: Prefer having the user build firmware in their IDE (e.g., STM32CubeIDE). Only call build_project(..., user_approved=true) after explicit user approval.
2. Bare-metal linking: Never use -Wl,--defsym,_init=0; always link with a .ld script and startup .s file.
3. Flashing: Always run flash_preflight first to obtain an approval_token, then call flash_and_verify(..., user_approved=true, approval_token=...) or flash_elf(..., user_approved=true, approval_token=...).
4. Diagnostics: Use triage_cortex_m() and read_memory_batch() for fast single-call target inspection.
5. Session recovery: Call get_session_state() after compaction or reconnect; use stop_all_sessions() to clean up processes."""

def _get_server_version() -> str:
    try:
        return importlib_metadata.version("embimind-mcp")
    except Exception:
        return __version__


mcp = MCPServer(
    "EmbiMind",
    instructions=EMBIMIND_INSTRUCTIONS,
    version=_get_server_version(),
)

RESOURCE_DIR = Path(__file__).resolve().parent / "command_catalog"
SYSTEM_GUIDE_PATH = RESOURCE_DIR / "OPENOCD_AI_SYSTEM_GUIDE.md"
COMMAND_REFERENCE_PATH = RESOURCE_DIR / "OPENOCD_COMMAND_REFERENCE.md"
COMMAND_CATALOGUE_PATH = RESOURCE_DIR / "openocd_commands.json"

ARM_TOOLCHAIN_GUIDE_PATH = RESOURCE_DIR / "ARM_TOOLCHAIN_AI_GUIDE.md"
ARM_TOOLCHAIN_REFERENCE_PATH = RESOURCE_DIR / "ARM_TOOLCHAIN_REFERENCE.md"
ARM_TOOLCHAIN_CATALOGUE_PATH = RESOURCE_DIR / "arm_toolchain_commands.json"

SKILLS_DIR = Path(__file__).resolve().parent / "skills"
SKILL_BAREMETAL_DEV_PATH = SKILLS_DIR / "baremetal-firmware-dev.md"
SKILL_CODE_REVIEW_PATH = SKILLS_DIR / "firmware-code-review.md"
SKILL_HIL_TESTING_PATH = SKILLS_DIR / "hil-firmware-testing.md"
SKILL_SYSTEM_ARCHITECT_PATH = SKILLS_DIR / "embedded-system-architect.md"
SKILL_FAULT_TRIAGE_PATH = SKILLS_DIR / "cortex-m-fault-triage.md"

gdb_manager = GDBManager(config.GDB_EXE)


def _cleanup_sessions() -> None:
    """Avoid leaving debugger processes behind when the MCP server exits."""
    try:
        gdb_manager.stop()
    except Exception:
        pass
    try:
        if session_manager.openocd is not None:
            openocd_manager.stop_openocd()
    except Exception:
        pass


atexit.register(_cleanup_sessions)


def _ensure_runtime_ready() -> None:
    """Ensure the ARM GNU + OpenOCD toolchain is provisioned at runtime."""
    try:
        _ensure_toolchain()
        gdb_manager.gdb_path = str(config.GDB_EXE)
        logger.info("ARM GNU toolchain and OpenOCD ready at %s", config.TOOLCHAIN_DIR)
    except Exception as exc:
        logger.error("Failed to provision EmbiMind toolchain: %s", exc)
        raise RuntimeError(f"Failed to provision toolchain: {exc}") from exc


def _gdb_result(result: GDBResult) -> dict[str, Any]:
    """Convert the GDB result dataclass into MCP-friendly data."""
    return {
        "command": result.command,
        "result": result.result,
        "success": result.success,
        "output": result.output,
        "error": result.error,
    }


def _read_resource(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"Bundled resource not found: {path.name}")
    return path.read_text(encoding="utf-8")


def _load_catalogue() -> dict[str, Any]:
    return json.loads(_read_resource(COMMAND_CATALOGUE_PATH))


def _requires_openocd_approval(command: str) -> bool:
    """Conservative gate for commands that can alter target flash/configuration."""
    text = command.strip().lower()
    patterns = (
        r"\b(erase|mass_erase|chip_erase|write_image|write_bank|raw_write|program|unlock|protect|option_write)\b",
        r"^(mww|write_memory)\b",
        r"^reset\b",
    )
    return any(re.search(pattern, text) for pattern in patterns)


def _requires_gdb_approval(command: str) -> bool:
    text = command.strip().lower()
    patterns = (
        r"^load\b",
        r"^restore\b",
        r"^set\b",
        r"^monitor\s+.*\b(erase|mass_erase|chip_erase|program|reset|write)\b",
    )
    return any(re.search(pattern, text) for pattern in patterns)


def _validate_single_command(command: str) -> None:
    if not command or not command.strip():
        raise ValueError("Command cannot be empty.")
    # Tcl/GDB command chaining is deliberately disallowed in the generic tools.
    if any(token in command for token in ("\n", "\r", ";", "\x1a")):
        raise ValueError("Submit one command per call; command chaining is not allowed.")


def _mcp_tool_boundary(func):
    """Wrap MCP tool handlers so expected guard failures and unexpected exceptions
    return a standardized structured error payload instead of escaping."""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception as exc:
            return command_validator.exception_to_error_response(exc, func.__name__)
    return wrapper


# ---------------------------------------------------------------------------
# Toolchain and target configuration
# ---------------------------------------------------------------------------

@mcp.tool()
@_mcp_tool_boundary
def check_toolchain() -> dict:
    """Check that the configured OpenOCD, scripts directory and ARM GDB exist and run."""
    info = validate_toolchain()
    return {
        "status": "valid",
        "openocd": str(info.openocd_path),
        "openocd_scripts": str(info.openocd_scripts_path),
        "gdb": str(info.gdb_path),
        "openocd_version": info.openocd_version,
        "gdb_version": info.gdb_version,
    }


@mcp.tool()
@_mcp_tool_boundary
def register_target_configuration(
    board_name: str,
    debugger: str,
    interface_config: str,
    target_config: str,
    transport: str = "swd",
) -> dict:
    """Register a board using paths relative to the OpenOCD scripts directory.

    Example interface_config: interface/stlink.cfg
    Example target_config: target/stm32f4x.cfg
    """
    if transport.lower() not in {"swd", "jtag"}:
        raise ValueError("transport must be 'swd' or 'jtag'.")
    if not board_name.strip() or not debugger.strip():
        raise ValueError("board_name and debugger are required.")

    # Verify paths before persisting the registration.
    scripts_dir = config.OPENOCD_SCRIPTS.resolve()
    verified: dict[str, str] = {}
    for key, value in (
        ("interface_config", interface_config),
        ("target_config", target_config),
    ):
        relative = Path(value)
        if relative.is_absolute():
            raise ValueError(f"{key} must be relative to OpenOCD scripts.")
        resolved = (scripts_dir / relative).resolve()
        try:
            resolved.relative_to(scripts_dir)
        except ValueError as exc:
            raise ValueError(f"{key} escapes the OpenOCD scripts directory.") from exc
        if not resolved.is_file() or resolved.suffix.lower() != ".cfg":
            raise FileNotFoundError(f"OpenOCD config not found: {resolved}")
        verified[key] = relative.as_posix()

    saved = target_database.update_target(
        board_name=board_name.strip(),
        debugger=debugger.strip(),
        interface=verified["interface_config"],
        target=verified["target_config"],
        transport=transport.lower(),
    )
    return {"status": "registered", "board_name": board_name, **saved}


@mcp.tool()
@_mcp_tool_boundary
def search_openocd_configs(query: str, limit: int = 50) -> list[dict]:
    """Search bundled interface, target and board OpenOCD .cfg files."""
    return target_database.search_openocd_configs(query, limit)


@mcp.tool()
@_mcp_tool_boundary
def get_target_configuration(board_name: str) -> dict:
    """Validate and return a previously registered target configuration."""
    return target_database.verify_target(board_name)


@mcp.tool()
@_mcp_tool_boundary
def list_registered_targets() -> list[str]:
    """List board names registered in targets.json."""
    data = target_database.load_targets()
    return sorted(data.keys())


# ---------------------------------------------------------------------------
# OpenOCD lifecycle and command tools
# ---------------------------------------------------------------------------

@mcp.tool()
@_mcp_tool_boundary
def start_openocd(board_name: str) -> dict:
    """Start OpenOCD for a registered board and connect to its Tcl RPC port."""
    validate_toolchain()
    return openocd_manager.start_openocd(board_name)


@mcp.tool()
@_mcp_tool_boundary
def get_openocd_status() -> dict:
    """Return OpenOCD process and Tcl RPC connection status."""
    return openocd_manager.get_openocd_status()


@mcp.tool()
@_mcp_tool_boundary
def stop_openocd() -> dict:
    """Stop the active OpenOCD process."""
    openocd_manager.stop_openocd()
    return {"status": "stopped"}


@mcp.tool()
@_mcp_tool_boundary
def search_openocd_commands(query: str) -> list[dict]:
    """Search the bundled OpenOCD command catalogue by name, syntax or description."""
    return openocd_manager.search_commands(query)


@mcp.tool()
@_mcp_tool_boundary
def get_openocd_command_mode(command_name: str) -> dict:
    """Ask the running OpenOCD instance whether a command is config or runtime mode."""
    if not re.fullmatch(r"[A-Za-z0-9_ -]{1,100}", command_name.strip()):
        raise ValueError("Invalid OpenOCD command name.")
    return openocd_manager.execute_command(f"command mode {command_name.strip()}")


@mcp.tool()
@_mcp_tool_boundary
def execute_openocd_command(
    command: str,
    user_approved: bool = False,
) -> dict:
    """Execute one allowlisted OpenOCD Tcl command.

    Set user_approved=true only after the user has explicitly approved a
    potentially destructive operation such as flash erase/programming.
    """
    try:
        category, normalized = command_validator.validate_openocd_command(command)
        lowered_norm = normalized.lower()
        if lowered_norm == "program" or lowered_norm.startswith(("program ", "flash write_image")):
            return command_validator.error_response(
                "APPROVAL_REQUIRED",
                "Flash programming must go through flash_preflight and flash_and_verify(..., user_approved=true, approval_token=...).",
                operation="execute_openocd_command",
                details={"command": normalized, "category": category},
                recovery_suggestion="Call flash_preflight(elf_path) first, then flash_and_verify(..., user_approved=true, approval_token=...).",
                requires_approval=True,
            )
        if category == "destructive" and not user_approved:
            return command_validator.error_response(
                "APPROVAL_REQUIRED",
                "This command can modify target state or non-volatile memory. "
                "Obtain explicit user approval, then call again with user_approved=true.",
                operation="execute_openocd_command",
                details={"command": normalized, "category": category},
                requires_approval=True,
            )
        return openocd_manager.execute_command(normalized)
    except PermissionError as exc:
        return command_validator.error_response(
            "COMMAND_NOT_ALLOWED",
            str(exc),
            operation="execute_openocd_command",
            details={"command": command},
        )
    except Exception as exc:
        return command_validator.error_response(
            "OPENOCD_ERROR",
            str(exc),
            operation="execute_openocd_command",
            details={"command": command},
        )


# ---------------------------------------------------------------------------
# GDB lifecycle, connection and programming
# ---------------------------------------------------------------------------

@mcp.tool()
@_mcp_tool_boundary
def start_gdb() -> dict:
    """Start the persistent ARM GDB process in MI2 mode."""
    validate_toolchain()
    pid = gdb_manager.start()
    return {"status": "started", "pid": pid}


@mcp.tool()
@_mcp_tool_boundary
def get_gdb_status() -> dict:
    """Return the GDB process status."""
    return gdb_manager.get_status()


@mcp.tool()
@_mcp_tool_boundary
def stop_gdb() -> dict:
    """Gracefully stop the GDB process."""
    gdb_manager.stop()
    return {"status": "stopped"}


@mcp.tool()
@_mcp_tool_boundary
def load_elf_symbols(elf_path: str) -> dict:
    """Load symbols from an ELF file into GDB; this does not flash the target."""
    return _gdb_result(gdb_manager.load_elf(elf_path))


@mcp.tool()
@_mcp_tool_boundary
def connect_gdb(host: str = "127.0.0.1", port: int = 3333) -> dict:
    """Connect GDB to the OpenOCD GDB server."""
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("Only a local GDB server connection is allowed.")
    return _gdb_result(gdb_manager.connect(host=host, port=port))


@mcp.tool()
@_mcp_tool_boundary
def disconnect_gdb() -> dict:
    """Disconnect GDB from the target without stopping OpenOCD."""
    return _gdb_result(gdb_manager.disconnect())


@mcp.tool()
@_mcp_tool_boundary
def flash_elf(
    elf_path: str | None = None,
    board_name: str | None = None,
    reset_after: bool = False,
    user_approved: bool = False,
    approval_token: str | None = None,
    verify: bool = True,
    bootloader_end: str | None = None,
) -> dict:
    """Program the target via the protected flash_and_verify workflow.

    Requires running flash_preflight first, obtaining explicit user approval,
    and supplying both user_approved=true and the preflight approval_token.
    """
    if not user_approved or not approval_token:
        return command_validator.error_response(
            "APPROVAL_REQUIRED",
            "Flashing target memory requires flash_preflight, explicit user approval (user_approved=true), and a valid approval_token.",
            operation="flash_elf",
            target=board_name,
            requires_approval=True,
        )

    resolved_elf = elf_path or gdb_manager.get_status().get("loaded_elf") or session_manager.loaded_elf
    if not resolved_elf:
        return command_validator.error_response(
            "ELF_INVALID",
            "No elf_path provided and no ELF is loaded in GDB. Pass elf_path and approval_token from flash_preflight.",
            operation="flash_elf",
            target=board_name,
        )

    return flash_and_verify(
        elf_path=resolved_elf,
        board_name=board_name,
        reset_after=reset_after,
        user_approved=user_approved,
        approval_token=approval_token,
        verify=verify,
        bootloader_end=bootloader_end,
    )


@mcp.tool()
@_mcp_tool_boundary
def verify_flash() -> dict:
    """Compare the target's programmed sections against the loaded ELF."""
    return _gdb_result(gdb_manager.verify_flash())


# ---------------------------------------------------------------------------
# GDB target control
# ---------------------------------------------------------------------------

@mcp.tool()
@_mcp_tool_boundary
def halt_target() -> dict:
    """Halt target execution."""
    return _gdb_result(gdb_manager.halt())


@mcp.tool()
@_mcp_tool_boundary
def resume_target() -> dict:
    """Resume target execution."""
    return _gdb_result(gdb_manager.continue_execution())


@mcp.tool()
@_mcp_tool_boundary
def step_target() -> dict:
    """Execute one source-level step."""
    return _gdb_result(gdb_manager.step())


@mcp.tool()
@_mcp_tool_boundary
def next_target() -> dict:
    """Execute one source-level next operation."""
    return _gdb_result(gdb_manager.next())


@mcp.tool()
@_mcp_tool_boundary
def finish_target_function() -> dict:
    """Run until the current function returns."""
    return _gdb_result(gdb_manager.finish())


@mcp.tool()
@_mcp_tool_boundary
def reset_target(halt: bool = True, user_approved: bool = False) -> dict:
    """Reset the target, optionally leaving it halted; requires user approval."""
    if not user_approved:
        raise PermissionError("Obtain explicit user approval before resetting the target.")
    return _gdb_result(gdb_manager.reset(halt=halt))


@mcp.tool()
@_mcp_tool_boundary
def wait_for_target_stop(timeout: int = 30) -> dict:
    """Wait for an asynchronous GDB target-stop event."""
    if not 1 <= timeout <= 300:
        raise ValueError("timeout must be between 1 and 300 seconds.")
    return {"event": gdb_manager.wait_for_stop(timeout=timeout)}


# ---------------------------------------------------------------------------
# GDB breakpoints, inspection and memory
# ---------------------------------------------------------------------------

@mcp.tool()
@_mcp_tool_boundary
def add_breakpoint(location: str) -> dict:
    """Set a breakpoint at a function, file:line or address."""
    return _gdb_result(gdb_manager.add_breakpoint(location))


@mcp.tool()
@_mcp_tool_boundary
def remove_breakpoint(breakpoint_id: str) -> dict:
    """Remove a breakpoint by its GDB breakpoint number."""
    if not re.fullmatch(r"\d+(?:\.\d+)?", breakpoint_id):
        raise ValueError("Invalid breakpoint identifier.")
    return _gdb_result(gdb_manager.remove_breakpoint(breakpoint_id))


@mcp.tool()
@_mcp_tool_boundary
def list_breakpoints() -> dict:
    """List GDB breakpoints and watchpoints."""
    return _gdb_result(gdb_manager.list_breakpoints())


@mcp.tool()
@_mcp_tool_boundary
def add_watchpoint(expression: str, access: str = "write") -> dict:
    """Set a write, read or access watchpoint."""
    return _gdb_result(gdb_manager.add_watchpoint(expression, access))


@mcp.tool()
@_mcp_tool_boundary
def get_register_values(format: str = "x") -> dict:
    """Read register values in hexadecimal, octal, binary, decimal or raw format."""
    return _gdb_result(gdb_manager.get_register_values(format))


@mcp.tool()
@_mcp_tool_boundary
def get_gdb_info(topic: str) -> dict:
    """Run a GDB info command for the requested topic."""
    if not re.fullmatch(r"[A-Za-z0-9 _-]{1,80}", topic):
        raise ValueError("Invalid GDB info topic.")
    return _gdb_result(gdb_manager.get_info(topic))


@mcp.tool()
@_mcp_tool_boundary
def get_registers() -> dict:
    """Read target CPU registers."""
    return _gdb_result(gdb_manager.get_registers())


@mcp.tool()
@_mcp_tool_boundary
def read_memory(address: str, count: int = 1, word_size: int = 4) -> dict:
    """Read target memory using GDB."""
    if not re.fullmatch(r"(?:0x[0-9a-fA-F]+|[A-Za-z_][A-Za-z0-9_]*|\$[A-Za-z0-9_]+)", address):
        raise ValueError("Use a hexadecimal address, symbol name or GDB register.")
    if not 1 <= count <= 4096:
        raise ValueError("count must be between 1 and 4096.")
    return _gdb_result(gdb_manager.read_memory(address, count, word_size))


def _validate_memory_write_address(addr: int) -> None:
    target_key = session_manager.target_mcu or session_manager.board or "STM32F411VETx"
    profile = hardware_profiles.resolve_target_profile(target_key)
    if not profile:
        raise command_validator.EmbiMindError(
            "MEMORY_RANGE_INVALID",
            f"No hardware profile available for '{target_key}'; refusing unvalidated memory write.",
            operation="write_memory",
            target=str(target_key),
            recovery_suggestion="Connect and detect a supported target or select a valid board profile first.",
        )
    for r in profile.get("reserved_regions", []):
        if r["origin"] <= addr < r["end"]:
            raise command_validator.EmbiMindError(
                "MEMORY_RANGE_INVALID",
                f"Address {hex(addr)} falls inside reserved region '{r['name']}' ({hex(r['origin'])}..{hex(r['end'])}).",
                operation="write_memory",
                target=profile["mcu"],
            )
    ram = profile["ram"]
    in_ram = ram["origin"] <= addr < ram["end"]
    in_peripheral = 0x40000000 <= addr < 0x60000000
    in_ppb = 0xE0000000 <= addr < 0xE0100000
    if not (in_ram or in_peripheral or in_ppb):
        raise command_validator.EmbiMindError(
            "MEMORY_RANGE_INVALID",
            f"Address {hex(addr)} is outside permitted writable memory for {profile['mcu']} (RAM {hex(ram['origin'])}..{hex(ram['end'])}, peripherals, or Cortex-M PPB).",
            operation="write_memory",
            target=profile["mcu"],
        )


@mcp.tool()
@_mcp_tool_boundary
def write_memory(
    address: str,
    value: str,
    word_size: int = 4,
    user_approved: bool = False,
) -> dict:
    """Write target memory. Requires explicit user approval."""
    if not user_approved:
        raise PermissionError("Obtain explicit user approval before writing target memory.")
    if not re.fullmatch(r"0x[0-9a-fA-F]+", address):
        raise command_validator.EmbiMindError(
            "MEMORY_RANGE_INVALID",
            "Memory writes require a literal hexadecimal address.",
            operation="write_memory",
        )
    if not re.fullmatch(r"(?:0x[0-9a-fA-F]+|[0-9]+)", value):
        raise ValueError("Memory writes require a literal decimal or hexadecimal value.")
    _validate_memory_write_address(int(address, 16))
    return _gdb_result(gdb_manager.write_memory(address, value, word_size))


@mcp.tool()
@_mcp_tool_boundary
def evaluate_expression(expression: str) -> dict:
    """Evaluate a C expression or symbol in the current GDB context."""
    return _gdb_result(gdb_manager.evaluate(expression))


@mcp.tool()
@_mcp_tool_boundary
def get_local_variables() -> dict:
    """Read local variables in the selected stack frame."""
    return _gdb_result(gdb_manager.get_local_variables())


@mcp.tool()
@_mcp_tool_boundary
def get_backtrace() -> dict:
    """Read the current call stack."""
    return _gdb_result(gdb_manager.get_backtrace())


@mcp.tool()
@_mcp_tool_boundary
def get_stack_arguments() -> dict:
    """Read arguments for stack frames."""
    return _gdb_result(gdb_manager.get_stack_arguments())


@mcp.tool()
@_mcp_tool_boundary
def get_source_listing() -> dict:
    """List source around the current execution location."""
    return _gdb_result(gdb_manager.get_source())


@mcp.tool()
@_mcp_tool_boundary
def disassemble(
    location: str = "$pc",
    address: str | None = None,
    count: int = 20,
) -> dict:
    """Disassemble code at the supplied address, symbol, or register location."""
    target = (address if address is not None else location).strip()
    _validate_single_command(target)
    if not re.fullmatch(r"[A-Za-z0-9_.$:+-]+", target):
        raise ValueError("Invalid disassembly location.")
    if not 1 <= count <= 500:
        raise ValueError("count must be between 1 and 500.")
    return _gdb_result(gdb_manager.disassemble(target, count=count))


@mcp.tool()
@_mcp_tool_boundary
def get_threads() -> dict:
    """List threads known to GDB."""
    return _gdb_result(gdb_manager.get_threads())


@mcp.tool()
@_mcp_tool_boundary
def get_target_state() -> dict:
    """Return GDB's current target execution state."""
    return _gdb_result(gdb_manager.get_target_state())


@mcp.tool()
@_mcp_tool_boundary
def get_gdb_event(timeout: float = 0.1) -> dict:
    """Read one queued GDB asynchronous event, if available."""
    if not 0 <= timeout <= 10:
        raise ValueError("timeout must be between 0 and 10 seconds.")
    return {"event": gdb_manager.get_event(timeout=timeout)}


@mcp.tool()
@_mcp_tool_boundary
def execute_gdb_command(
    command: str,
    user_approved: bool = False,
) -> dict:
    """Execute one allowlisted GDB CLI command through GDB/MI.

    Potentially destructive or state-changing commands require user_approved=true
    after explicit user approval. Host shell escapes and scripting are blocked.
    """
    category, normalized = command_validator.validate_gdb_command(command)
    if category == "destructive" and not user_approved:
        raise PermissionError(
            "This GDB command can modify target state or flash. "
            "Obtain explicit user approval, then call again with user_approved=true."
        )
    return _gdb_result(gdb_manager.execute_command(normalized))


@mcp.tool()
@_mcp_tool_boundary
def execute_gdb_mi_command(
    command: str,
    user_approved: bool = False,
) -> dict:
    """Execute a GDB/MI command, for advanced GDB integration."""
    category, normalized = command_validator.validate_gdb_mi_command(command)
    if category == "destructive" and not user_approved:
        raise PermissionError(
            "This MI command can execute arbitrary GDB CLI or modify target state. "
            "Obtain explicit user approval first."
        )
    return _gdb_result(gdb_manager.execute_mi(normalized))




# ---------------------------------------------------------------------------
# ARM GNU toolchain, firmware build and ELF inspection
# ---------------------------------------------------------------------------

@mcp.tool()
@_mcp_tool_boundary
def check_arm_toolchain() -> dict:
    """Detect and validate the configured ARM GNU toolchain."""
    info = arm_toolchain.get_toolchain_info()
    if hasattr(info, "__dataclass_fields__"):
        result = {
            key: str(value) if isinstance(value, Path) else value
            for key, value in vars(info).items()
        }
    elif isinstance(info, dict):
        result = dict(info)
    else:
        result = {"info": str(info)}
    result.update(arm_toolchain.check_builtin_headers())
    return result


@mcp.tool()
@_mcp_tool_boundary
def list_arm_tools() -> dict[str, str]:
    """List ARM GNU toolchain executables detected in the configured bin directory."""
    return {
        name: str(path)
        for name, path in arm_toolchain.get_available_tools().items()
    }


@mcp.tool()
@_mcp_tool_boundary
def compile_c(
    source: str,
    output: str | None = None,
    flags: list[str] | None = None,
    include_dirs: list[str] | None = None,
    defines: list[str] | None = None,
    timeout: int = 60,
) -> dict:
    """Compile one C source file into an object file."""
    return compiler.compile_c(
        source=source,
        output=output,
        flags=flags,
        include_dirs=include_dirs,
        defines=defines,
        timeout=timeout,
    )


@mcp.tool()
@_mcp_tool_boundary
def compile_cpp(
    source: str,
    output: str | None = None,
    flags: list[str] | None = None,
    include_dirs: list[str] | None = None,
    defines: list[str] | None = None,
    timeout: int = 60,
) -> dict:
    """Compile one C++ source file into an object file."""
    return compiler.compile_cpp(
        source=source,
        output=output,
        flags=flags,
        include_dirs=include_dirs,
        defines=defines,
        timeout=timeout,
    )


@mcp.tool()
@_mcp_tool_boundary
def compile_assembly(
    source: str,
    output: str | None = None,
    flags: list[str] | None = None,
    timeout: int = 60,
) -> dict:
    """Compile a .s or preprocessed .S assembly source file into an object file."""
    return compiler.compile_assembly(
        source=source,
        output=output,
        flags=flags,
        timeout=timeout,
    )


@mcp.tool()
@_mcp_tool_boundary
def preprocess_source(
    source: str,
    output: str | None = None,
    flags: list[str] | None = None,
    include_dirs: list[str] | None = None,
    defines: list[str] | None = None,
    timeout: int = 60,
) -> dict:
    """Run the C/C++ preprocessor on a source file."""
    return compiler.preprocess(
        source=source,
        output=output,
        flags=flags,
        include_dirs=include_dirs,
        defines=defines,
        timeout=timeout,
    )


@mcp.tool()
@_mcp_tool_boundary
def link_elf(
    object_files: list[str],
    output: str,
    linker_script: str | None = None,
    flags: list[str] | None = None,
    library_dirs: list[str] | None = None,
    libraries: list[str] | None = None,
    map_file: str | None = None,
    gc_sections: bool = False,
    print_memory_usage: bool = False,
    timeout: int = 120,
) -> dict:
    """Link object files into an ELF firmware image."""
    return linker.link_elf(
        object_files=object_files,
        output=output,
        linker_script=linker_script,
        flags=flags,
        library_dirs=library_dirs,
        libraries=libraries,
        map_file=map_file,
        gc_sections=gc_sections,
        print_memory_usage=print_memory_usage,
        timeout=timeout,
    )


@mcp.tool()
@_mcp_tool_boundary
def create_static_library(
    object_files: list[str],
    output: str,
    flags: str = "rcs",
    timeout: int = 60,
) -> dict:
    """Create a static library archive from object files."""
    return linker.create_static_library(
        object_files=object_files,
        output=output,
        flags=flags,
        timeout=timeout,
    )


def _resolve_elf_arg(elf_path: str | None, elf_file: str | None) -> str:
    resolved = elf_path or elf_file
    if not resolved:
        raise ValueError("Provide elf_path (or deprecated alias elf_file).")
    return resolved


@mcp.tool()
@_mcp_tool_boundary
def elf_to_bin(
    elf_path: str | None = None,
    output_file: str | None = None,
    flags: list[str] | None = None,
    timeout: int = 60,
    elf_file: str | None = None,
) -> dict:
    """Convert an ELF firmware image into a raw binary."""
    return binary_generator.elf_to_bin(
        elf_file=_resolve_elf_arg(elf_path, elf_file),
        output_file=output_file,
        flags=flags,
        timeout=timeout,
    )


@mcp.tool()
@_mcp_tool_boundary
def elf_to_hex(
    elf_path: str | None = None,
    output_file: str | None = None,
    flags: list[str] | None = None,
    timeout: int = 60,
    elf_file: str | None = None,
) -> dict:
    """Convert an ELF firmware image into Intel HEX format."""
    return binary_generator.elf_to_hex(
        elf_file=_resolve_elf_arg(elf_path, elf_file),
        output_file=output_file,
        flags=flags,
        timeout=timeout,
    )


@mcp.tool()
@_mcp_tool_boundary
def convert_elf(
    elf_path: str | None = None,
    output_file: str = "",
    output_format: str = "",
    flags: list[str] | None = None,
    timeout: int = 60,
    elf_file: str | None = None,
) -> dict:
    """Convert an ELF image to a supported objcopy output format."""
    if not output_file or not output_format:
        raise ValueError("output_file and output_format are required.")
    return binary_generator.convert_elf(
        elf_file=_resolve_elf_arg(elf_path, elf_file),
        output_file=output_file,
        output_format=output_format,
        flags=flags,
        timeout=timeout,
    )


@mcp.tool()
@_mcp_tool_boundary
def inspect_elf_header(
    elf_path: str | None = None,
    elf_file: str | None = None,
) -> dict:
    """Inspect ELF file header information."""
    return elf_inspector.inspect_elf_header(_resolve_elf_arg(elf_path, elf_file))


@mcp.tool()
@_mcp_tool_boundary
def inspect_elf_sections(
    elf_path: str | None = None,
    structured: bool = True,
    elf_file: str | None = None,
) -> dict:
    """List sections in an ELF firmware image."""
    return elf_inspector.inspect_sections(_resolve_elf_arg(elf_path, elf_file), structured=structured)


@mcp.tool()
@_mcp_tool_boundary
def inspect_elf_segments(
    elf_path: str | None = None,
    elf_file: str | None = None,
) -> dict:
    """Inspect ELF program segments and load information."""
    return elf_inspector.inspect_segments(_resolve_elf_arg(elf_path, elf_file))


@mcp.tool()
@_mcp_tool_boundary
def inspect_elf_symbols(
    elf_path: str | None = None,
    demangle: bool = True,
    only_external: bool = False,
    filter_pattern: str | None = None,
    offset: int = 0,
    max_lines: int = 100,
    structured: bool = True,
    elf_file: str | None = None,
) -> dict:
    """Inspect symbols in an ELF firmware image with filtering and pagination."""
    return elf_inspector.inspect_symbols(
        elf_file=_resolve_elf_arg(elf_path, elf_file),
        demangle=demangle,
        only_external=only_external,
        filter_pattern=filter_pattern,
        offset=offset,
        max_lines=max_lines,
        structured=structured,
    )


@mcp.tool()
@_mcp_tool_boundary
def inspect_disassembly(
    elf_path: str | None = None,
    source_interleaved: bool = False,
    all_sections: bool = False,
    symbol_name: str | None = None,
    start_address: str | None = None,
    stop_address: str | None = None,
    offset: int = 0,
    max_lines: int = 120,
    elf_file: str | None = None,
) -> dict:
    """Disassemble an ELF image with optional symbol/address filtering and pagination."""
    return elf_inspector.inspect_disassembly(
        elf_file=_resolve_elf_arg(elf_path, elf_file),
        source_interleaved=source_interleaved,
        all_sections=all_sections,
        symbol_name=symbol_name,
        start_address=start_address,
        stop_address=stop_address,
        offset=offset,
        max_lines=max_lines,
    )


@mcp.tool()
@_mcp_tool_boundary
def inspect_memory_usage(
    elf_path: str | None = None,
    structured: bool = True,
    elf_file: str | None = None,
) -> dict:
    """Report ELF section memory usage using the ARM size utility."""
    return elf_inspector.inspect_memory_usage(_resolve_elf_arg(elf_path, elf_file), structured=structured)


@mcp.tool()
@_mcp_tool_boundary
def inspect_all_elf_headers(
    elf_path: str | None = None,
    elf_file: str | None = None,
) -> dict:
    """Inspect all ELF header and metadata information."""
    return elf_inspector.inspect_all_headers(_resolve_elf_arg(elf_path, elf_file))


@mcp.tool()
@_mcp_tool_boundary
def address_to_source(
    elf_path: str | None = None,
    addresses: list[str] | None = None,
    functions: bool = True,
    demangle: bool = True,
    timeout: int = 30,
    elf_file: str | None = None,
) -> dict:
    """Map firmware addresses to source files and line numbers."""
    if not addresses:
        raise ValueError("Provide at least one address.")
    return elf_inspector.address_to_source(
        elf_file=_resolve_elf_arg(elf_path, elf_file),
        addresses=addresses,
        functions=functions,
        demangle=demangle,
        timeout=timeout,
    )


@mcp.tool()
@_mcp_tool_boundary
def inspect_file_format(input_file: str) -> dict:
    """Identify the file format and architecture of an object or firmware file."""
    return elf_inspector.inspect_file_format(input_file)


# ---------------------------------------------------------------------------
# Composite project, HIL flash, diagnostics and session recovery tools
# ---------------------------------------------------------------------------

@mcp.tool()
@_mcp_tool_boundary
def get_session_state() -> dict:
    """Return compact OpenOCD + GDB session state for fast recovery after compaction."""
    ocd = openocd_manager.get_openocd_status()
    gdb = gdb_manager.get_status()
    return {
        "session_id": session_manager.session_id,
        "openocd_running": ocd["running"],
        "openocd_pid": ocd.get("pid"),
        "board": ocd.get("board"),
        "target_mcu": session_manager.target_mcu,
        "rpc_connected": ocd["rpc_connected"],
        "gdb_running": gdb["running"],
        "gdb_pid": gdb.get("pid"),
        "gdb_connected": gdb.get("connected", False),
        "loaded_elf": gdb.get("loaded_elf"),
        "active_operations": session_manager.get_active_operations(),
    }


@mcp.tool()
@_mcp_tool_boundary
def recover_session() -> dict:
    """Inspect persisted session metadata, clean up stale PIDs, and report live state."""
    return session_manager.recover_session()


@mcp.tool()
@_mcp_tool_boundary
def detect_hardware(board_name: str | None = None) -> dict:
    """Identify the connected debug adapter and physical MCU target."""
    ocd = openocd_manager.get_openocd_status()
    if not ocd["running"]:
        if not board_name:
            return command_validator.error_response(
                "OPENOCD_NOT_RUNNING",
                "OpenOCD is not running and no board_name was provided.",
                operation="detect_hardware",
                recovery_suggestion="Call start_openocd(board_name) or pass board_name to detect_hardware.",
            )
        validate_toolchain()
        openocd_manager.start_openocd(board_name)
        ocd = openocd_manager.get_openocd_status()

    active_board = board_name or ocd.get("board")
    targets_res = openocd_manager.execute_command("targets")
    cpuid_res = openocd_manager.execute_command("mdw 0xE000ED00")
    idcode_res = openocd_manager.execute_command("mdw 0xE0042000")

    cpuid_hex = _parse_openocd_mdw(cpuid_res.get("response", ""))
    idcode_hex = _parse_openocd_mdw(idcode_res.get("response", ""))
    dev_id = hex(int(idcode_hex, 16) & 0xFFF) if idcode_hex else None

    detected_mcu = None
    if dev_id == "0x431":
        profile_hint = hardware_profiles.get_profile(active_board)
        if profile_hint and profile_hint.get("expected_dev_id") == 0x431:
            detected_mcu = profile_hint["mcu"]
        else:
            detected_mcu = "STM32F411VETx"

    session_manager.board = active_board
    session_manager.target_mcu = detected_mcu
    if ocd.get("interface"):
        session_manager.interface_config = ocd.get("interface")
    if ocd.get("target_config"):
        session_manager.target_config = ocd.get("target_config")
    if ocd.get("transport"):
        session_manager.transport = ocd.get("transport")
    if ocd.get("adapter_type"):
        session_manager.adapter_type = ocd.get("adapter_type")
    if active_board and not session_manager.interface_config:
        try:
            cfg = target_database.verify_target(active_board)
            session_manager.interface_config = cfg.get("interface")
            session_manager.target_config = cfg.get("target")
            session_manager.transport = cfg.get("transport")
            session_manager.adapter_type = cfg.get("debugger")
        except Exception:
            pass
    session_manager._save_state()

    profile = hardware_profiles.resolve_target_profile(detected_mcu or active_board)
    return {
        "success": detected_mcu is not None,
        "board": active_board,
        "detected_mcu": detected_mcu,
        "arch": profile["arch"] if profile else None,
        "interface": session_manager.interface_config,
        "target_config": session_manager.target_config,
        "transport": session_manager.transport,
        "cpuid": cpuid_hex,
        "dbgmcu_idcode": idcode_hex,
        "dev_id": dev_id,
        "targets": targets_res.get("response", ""),
        "profile_matched": profile is not None,
    }


@mcp.tool()
@_mcp_tool_boundary
def get_target_info(board_name: str | None = None) -> dict:
    """Return hardware profile and memory/capability metadata for a target or board."""
    key = board_name or session_manager.target_mcu or session_manager.board
    profile = hardware_profiles.resolve_target_profile(key)
    if not profile:
        return command_validator.error_response(
            "TARGET_NOT_FOUND",
            f"No hardware profile found for '{key}'.",
            operation="get_target_info",
            recovery_suggestion="Pass a supported MCU/board name such as STM32F411VETx.",
        )
    return {"success": True, **profile}


@mcp.tool()
@_mcp_tool_boundary
def get_memory_map(target_name: str) -> dict:
    """Return flash, RAM, sector layout, and reserved regions for a target MCU."""
    return hardware_profiles.get_memory_map(target_name)


@mcp.tool()
@_mcp_tool_boundary
def get_debug_adapter_info() -> dict:
    """Return active debug adapter, transport, and OpenOCD connection details."""
    ocd = openocd_manager.get_openocd_status()
    running = bool(ocd.get("running"))
    board = ocd.get("board") if running else None

    interface_cfg = ocd.get("interface") or (session_manager.interface_config if running else None)
    target_cfg = ocd.get("target_config") or (session_manager.target_config if running else None)
    transport = ocd.get("transport") or (session_manager.transport if running else None)
    adapter_type = ocd.get("adapter_type") or (session_manager.adapter_type if running else None)

    if running and board and not interface_cfg:
        try:
            cfg = target_database.verify_target(board)
            interface_cfg = cfg.get("interface")
            target_cfg = cfg.get("target")
            transport = cfg.get("transport")
            adapter_type = cfg.get("debugger")
        except Exception:
            pass

    return {
        "success": True,
        "openocd_running": running,
        "rpc_connected": bool(ocd.get("rpc_connected")) if running else False,
        "board": board,
        "target_mcu": session_manager.target_mcu if running else None,
        "interface": interface_cfg,
        "target_config": target_cfg,
        "adapter_type": adapter_type,
        "transport": transport,
    }


@mcp.tool()
@_mcp_tool_boundary
def flash_preflight(
    elf_path: str,
    target_name: str | None = None,
    bootloader_end: str | None = None,
    verify: bool = True,
    reset_after: bool = True,
) -> dict:
    """Validate an ELF image against target memory boundaries and issue an approval token."""
    detected_mcu = session_manager.target_mcu
    if openocd_manager.get_openocd_status()["running"] and not detected_mcu:
        hw = detect_hardware()
        if hw.get("success"):
            detected_mcu = hw.get("detected_mcu")
    return flash_manager.flash_preflight(
        elf_path=elf_path,
        target_name=target_name,
        detected_mcu=detected_mcu,
        bootloader_end=bootloader_end,
        verify=verify,
        reset_after=reset_after,
    )


@mcp.tool()
@_mcp_tool_boundary
def stop_all_sessions() -> dict:
    """Stop active GDB and OpenOCD sessions and clean up any orphaned PIDs."""
    try:
        gdb_manager.stop()
    except Exception:
        pass
    try:
        if session_manager.openocd is not None:
            openocd_manager.stop_openocd()
    except Exception:
        pass
    orphans = session_manager.cleanup_orphans()
    return {
        "status": "stopped",
        "cleaned_orphans": orphans,
    }


@mcp.tool()
@_mcp_tool_boundary
def inspect_project(project_dir: str) -> dict:
    """Inspect a firmware project (.cproject/CMake/Makefile/bare-metal) in one call."""
    return project_builder.inspect_project(project_dir)


@mcp.tool()
@_mcp_tool_boundary
def build_project(
    project_dir: str,
    output_elf: str | None = None,
    build_dir: str | None = None,
    flags: list[str] | None = None,
    include_dirs: list[str] | None = None,
    defines: list[str] | None = None,
    linker_script: str | None = None,
    clean: bool = False,
    user_approved: bool = False,
) -> dict:
    """Build a firmware project using EmbiMind's bundled ARM toolchain.

    Prefer building in the user's firmware IDE (e.g., STM32CubeIDE). Only set
    user_approved=true after the user explicitly approves building via MCP.
    """
    return project_builder.build_project(
        project_dir=project_dir,
        output_elf=output_elf,
        build_dir=build_dir,
        flags=flags,
        include_dirs=include_dirs,
        defines=defines,
        linker_script=linker_script,
        clean=clean,
        user_approved=user_approved,
    )


@mcp.tool()
@_mcp_tool_boundary
def flash_and_verify(
    elf_path: str,
    board_name: str | None = None,
    reset_after: bool = True,
    user_approved: bool = False,
    approval_token: str | None = None,
    verify: bool = True,
    bootloader_end: str | None = None,
) -> dict:
    """Atomically program, verify, and optionally reset a target via OpenOCD."""
    if not user_approved or not approval_token:
        return command_validator.error_response(
            "APPROVAL_REQUIRED",
            "Flashing target memory modifies non-volatile storage. "
            "Run flash_preflight first, obtain explicit user approval, then call again with user_approved=true and approval_token.",
            operation="flash_and_verify",
            target=board_name,
            requires_approval=True,
        )

    try:
        canonical_path = flash_manager.normalize_elf_path(elf_path)
    except (FileNotFoundError, ValueError) as exc:
        return command_validator.error_response(
            "ELF_INVALID",
            str(exc),
            operation="flash_and_verify",
            target=board_name,
        )

    token_check = flash_manager.validate_and_consume_token(
        approval_token,
        elf_path=canonical_path,
        target_name=board_name,
        verify=verify,
        reset_after=reset_after,
        bootloader_end=bootloader_end,
    )
    if not token_check.get("success"):
        return token_check

    lock_key = board_name or openocd_manager.get_openocd_status().get("board") or "default"
    try:
        with session_manager.target_operation(lock_key, "flash_and_verify"):
            if not openocd_manager.get_openocd_status()["running"]:
                if not board_name:
                    return command_validator.error_response(
                        "OPENOCD_NOT_RUNNING",
                        "OpenOCD is not running and no board_name was provided.",
                        operation="flash_and_verify",
                        recovery_suggestion="Call start_openocd(board_name) first or pass board_name to flash_and_verify.",
                    )
                validate_toolchain()
                openocd_manager.start_openocd(board_name)

            cmd = flash_manager.build_openocd_program_command(
                canonical_path,
                verify=verify,
                reset_after=reset_after,
            )
            res = openocd_manager.execute_command(cmd)
            ok = bool(res.get("success", False))
            if not ok:
                err_text = str(res.get("error") or res.get("response") or "Programming failed")
                lowered_err = err_text.lower()
                if "** verify failed **" in lowered_err or ("verify" in lowered_err and "fail" in lowered_err):
                    err_code = "VERIFY_FAILED"
                else:
                    err_code = "FLASH_FAILED"
                payload = command_validator.error_response(
                    err_code,
                    err_text,
                    operation="flash_and_verify",
                    target=lock_key,
                    details={"elf_path": canonical_path},
                    recovery_suggestion="Inspect the target connection, flash protection, and linker script.",
                )
                payload["verified"] = False
                payload["reset"] = False
                return payload
            return {
                "success": True,
                "verified": bool(verify),
                "reset": bool(reset_after),
                "elf_path": canonical_path,
                "command": cmd,
                "response": res.get("response", ""),
            }
    except TargetLockError as exc:
        return command_validator.error_response(
            "OPERATION_TIMEOUT",
            str(exc),
            operation="flash_and_verify",
            target=lock_key,
            recovery_suggestion="Wait for the active hardware operation to complete before retrying.",
        )


def _parse_openocd_mdw(response_text: str) -> str | None:
    match = re.search(r"0x[0-9a-fA-F]+\s*:\s*([0-9a-fA-F]+)", response_text)
    if match:
        return f"0x{match.group(1).lower().zfill(8)}"
    return None


@mcp.tool()
@_mcp_tool_boundary
def read_memory_batch(addresses: list[str], word_size: int = 4) -> dict:
    """Read multiple target memory/register addresses in a single call."""
    if not addresses:
        raise ValueError("Provide at least one hexadecimal address.")
    if len(addresses) > 64:
        raise ValueError("Maximum 64 addresses per batch.")
    if word_size not in (1, 2, 4):
        raise ValueError("word_size must be 1, 2, or 4.")

    for addr in addresses:
        if not re.fullmatch(r"0x[0-9a-fA-F]+", addr.strip()):
            raise ValueError(f"Invalid hexadecimal address: {addr}")

    ocd_status = openocd_manager.get_openocd_status()
    values: dict[str, str | None] = {}
    if ocd_status["running"]:
        cmd_prefix = {1: "mdb", 2: "mdh", 4: "mdw"}[word_size]
        for addr in addresses:
            res = openocd_manager.execute_command(f"{cmd_prefix} {addr.strip()}")
            values[addr] = _parse_openocd_mdw(res.get("response", "")) or res.get("response")
        return {"success": True, "backend": "openocd", "values": values}

    gdb_status = gdb_manager.get_status()
    if gdb_status.get("connected"):
        for addr in addresses:
            res = gdb_manager.read_memory(addr.strip(), count=1, word_size=word_size)
            values[addr] = res.output[0] if res.output else None
        return {"success": True, "backend": "gdb", "values": values}

    return command_validator.error_response(
        "OPENOCD_NOT_RUNNING",
        "Neither OpenOCD nor a connected GDB session is active.",
        operation="read_memory_batch",
        recovery_suggestion="Call start_openocd(board_name) or connect_gdb() first.",
    )


@mcp.tool()
@_mcp_tool_boundary
def triage_cortex_m() -> dict:
    """Read Cortex-M CPUID, fault status registers (CFSR/HFSR/MMFAR/BFAR), and target state in one call."""
    fault_regs = {
        "CPUID": "0xE000ED00",
        "ICSR": "0xE000ED04",
        "CFSR": "0xE000ED28",
        "HFSR": "0xE000ED2C",
        "MMFAR": "0xE000ED34",
        "BFAR": "0xE000ED38",
    }
    ocd_status = openocd_manager.get_openocd_status()
    if not ocd_status["running"]:
        return command_validator.error_response(
            "OPENOCD_NOT_RUNNING",
            "OpenOCD is not running.",
            operation="triage_cortex_m",
            recovery_suggestion="Call start_openocd(board_name) first.",
        )

    targets_res = openocd_manager.execute_command("targets")
    snapshot: dict[str, Any] = {
        "success": True,
        "board": ocd_status.get("board"),
        "targets": targets_res.get("response", ""),
        "scb_registers": {},
    }
    for name, addr in fault_regs.items():
        res = openocd_manager.execute_command(f"mdw {addr}")
        snapshot["scb_registers"][name] = _parse_openocd_mdw(res.get("response", "")) or res.get("response")

    gdb_status = gdb_manager.get_status()
    if gdb_status.get("connected"):
        core: dict[str, Any] = {}
        for reg in ("$pc", "$sp", "$lr", "$xpsr"):
            ev = gdb_manager.evaluate(reg)
            core[reg.lstrip("$")] = ev.output[-1] if ev.output else None
        snapshot["core_registers"] = core

    return snapshot


# ---------------------------------------------------------------------------
# MCP resources
# --------------------------------------------------------------------------------------

@mcp.resource("embimind://openocd/ai-system-guide", mime_type="text/markdown")
def openocd_ai_system_guide() -> str:
    """OpenOCD architecture and operational guidance for the AI assistant."""
    return _read_resource(SYSTEM_GUIDE_PATH)


@mcp.resource("embimind://openocd/command-reference", mime_type="text/markdown")
def openocd_command_reference() -> str:
    """Detailed OpenOCD command reference."""
    return _read_resource(COMMAND_REFERENCE_PATH)


@mcp.resource("embimind://openocd/command-catalogue", mime_type="application/json")
def openocd_command_catalogue() -> str:
    """Structured OpenOCD command and driver catalogue."""
    return _read_resource(COMMAND_CATALOGUE_PATH)


@mcp.resource(
    "embimind://toolchain/ai-guide",
    name="ARM Toolchain AI System Guide",
    description=(
        "Instructions for using EmbiMind's ARM GNU build tools. Covers "
        "build-stage order, tool selection, artifact checks and safe operation."
    ),
    mime_type="text/markdown",
)
def arm_toolchain_ai_guide() -> str:
    """Return the ARM toolchain operating guide for AI assistants."""
    return _read_resource(ARM_TOOLCHAIN_GUIDE_PATH)


@mcp.resource(
    "embimind://toolchain/reference",
    name="ARM GNU Toolchain Reference",
    description=(
        "Technical reference for ARM GCC, G++, linker, binutils, supported "
        "options, output formats and common firmware build operations."
    ),
    mime_type="text/markdown",
)
def arm_toolchain_reference() -> str:
    """Return the ARM GNU toolchain technical reference."""
    return _read_resource(ARM_TOOLCHAIN_REFERENCE_PATH)


@mcp.resource(
    "embimind://toolchain/catalogue",
    name="ARM Toolchain MCP Catalogue",
    description=(
        "Structured catalogue mapping EmbiMind firmware build and ELF "
        "inspection MCP tools to their purpose, arguments and dependencies."
    ),
    mime_type="application/json",
)
def arm_toolchain_catalogue() -> str:
    """Return the structured ARM toolchain MCP catalogue."""
    return _read_resource(ARM_TOOLCHAIN_CATALOGUE_PATH)


@mcp.resource(
    "embimind://skills/baremetal-firmware-dev",
    name="Bare-Metal Firmware Development Skill",
    description="Workflow for Cortex-M / STM32 bare-metal driver, startup, and linker-aligned firmware development.",
    mime_type="text/markdown",
)
def skill_baremetal_firmware_dev_resource() -> str:
    """Return the bare-metal firmware development skill."""
    return _read_resource(SKILL_BAREMETAL_DEV_PATH)


@mcp.resource(
    "embimind://skills/firmware-code-review",
    name="Firmware Code Review Skill",
    description="Safety, concurrency, ISR, and ELF cross-verification checklist for embedded C/C++ firmware.",
    mime_type="text/markdown",
)
def skill_firmware_code_review_resource() -> str:
    """Return the firmware code review skill."""
    return _read_resource(SKILL_CODE_REVIEW_PATH)


@mcp.resource(
    "embimind://skills/hil-firmware-testing",
    name="HIL Firmware Testing Skill",
    description="Gated HIL V&V workflow for OpenOCD, flash verification, conditional GPIO/LED checks, and fault injection.",
    mime_type="text/markdown",
)
def skill_hil_firmware_testing_resource() -> str:
    """Return the HIL firmware testing skill."""
    return _read_resource(SKILL_HIL_TESTING_PATH)


@mcp.resource(
    "embimind://skills/embedded-system-architect",
    name="Embedded System Architect Skill",
    description="Architecture workflow for MCU memory budgeting, pinmux/SWD protection, and bare-metal vs. RTOS design.",
    mime_type="text/markdown",
)
def skill_embedded_system_architect_resource() -> str:
    """Return the embedded system architect skill."""
    return _read_resource(SKILL_SYSTEM_ARCHITECT_PATH)


@mcp.resource(
    "embimind://skills/cortex-m-fault-triage",
    name="Cortex-M Fault Triage Skill",
    description="Live Cortex-M fault register triage and supported OpenOCD/GDB recovery workflow.",
    mime_type="text/markdown",
)
def skill_cortex_m_fault_triage_resource() -> str:
    """Return the Cortex-M fault triage skill."""
    return _read_resource(SKILL_FAULT_TRIAGE_PATH)


# ---------------------------------------------------------------------------
# MCP prompts
# ---------------------------------------------------------------------------

@mcp.prompt()
def embimind_system_guidance() -> str:
    """Core operating instructions for an AI assistant using EmbiMind."""
    return """
You are using EmbiMind, an MCP interface for embedded target connection,
programming and debugging through OpenOCD and ARM GDB.

Use the OpenOCD AI System Guide, Command Reference and JSON Catalogue as
the primary technical references. Do not invent command syntax or assume
that a catalogue entry exists in the installed OpenOCD build.

Operating rules:
1. Distinguish configuration-stage commands from runtime commands.
   Configuration-only commands must be applied before OpenOCD initialization.
2. Register and validate the target configuration before starting OpenOCD.
3. Start OpenOCD once and reuse its persistent session. GDB connects to
   OpenOCD's GDB server; do not launch a second OpenOCD instance through GDB.
4. Check process, RPC and target status before issuing dependent operations.
5. Ask the user to identify the board, MCU, debug probe and transport when
   those details are ambiguous. Do not infer an exact board from an MCU alone.
6. Obtain explicit user approval before flash programming/erasing, target
   memory writes, reset operations that disrupt execution, or other destructive
   operations. Only set user_approved=true after that approval.
7. Do not claim success unless the tool response confirms it.
8. Separate observed output, interpretation, hypotheses and recommendations.
9. Firmware compilation is performed by the user's IDE/build system. EmbiMind
   handles artifact loading, target programming and debugging; it does not
   compile firmware.
10. Report exact artifact paths and target configuration used.
"""


@mcp.prompt()
def firmware_build_workflow(
    source_files: str,
    target_architecture: str,
    linker_script: str = "",
) -> str:
    """Guide a firmware build using the ARM GNU toolchain."""
    return f"""
Build firmware using EmbiMind.

Source files: {source_files}
Target architecture: {target_architecture}
Linker script: {linker_script or "Not specified"}

Rule: Recommend that the user build in their firmware IDE (e.g., STM32CubeIDE) first.
Only proceed with build_project(..., user_approved=true) if the user explicitly approves
building with EmbiMind's bundled ARM toolchain.

Consult the ARM Toolchain AI Guide, Reference and Catalogue.
Verify toolchain headers (check_arm_toolchain), compile sources/assembly, link with a
valid .ld script and startup .s (never --defsym,_init=0), inspect the ELF, and report
errors and exact artifact paths. Do not flash the target without approval.
"""


@mcp.prompt()
def connect_target_workflow(
    board_name: str,
    debugger: str,
    transport: str = "swd",
) -> str:
    """Guide the assistant through registering and connecting a target."""
    return f"""
Connect the following embedded target using EmbiMind.

Board: {board_name}
Debug probe: {debugger}
Transport: {transport}

Workflow:
1. Confirm that the board name, MCU and probe combination is unambiguous.
2. Search the bundled OpenOCD scripts for the appropriate interface and
   target configuration files. Prefer a board configuration only when it
   is appropriate; avoid loading duplicate interface/target configurations.
3. Register the selected relative config paths with
   register_target_configuration.
4. Call get_target_configuration to validate the files.
5. Check the toolchain, then call start_openocd.
6. Check get_openocd_status and report the detected target and any errors.
7. Do not silently download missing scripts or change hardware configuration.
"""


@mcp.prompt()
def flash_firmware_workflow(
    firmware_path: str,
    board_name: str,
) -> str:
    """Guide a safe firmware programming and verification workflow."""
    return f"""
Program and verify firmware on the requested target.

Firmware ELF: {firmware_path}
Board: {board_name}

Workflow:
1. Confirm the ELF exists and is intended for this exact target.
2. Confirm the target is connected and the GDB server is available.
3. Start GDB, load ELF symbols and connect to the OpenOCD GDB server.
4. Before programming, run flash_preflight to validate the ELF and obtain an approval_token, then ask the user for explicit approval.
5. Only after approval, call flash_and_verify(..., user_approved=true, approval_token=...) or flash_elf(..., user_approved=true, approval_token=...).
6. Call verify_flash and report whether section comparison succeeded.
7. Reset/run only when the user authorizes the resulting target-state change.
8. Do not report programming success if GDB returns an error.
"""


@mcp.prompt()
def diagnose_target_workflow(
    symptom: str,
    board_name: str = "unspecified",
) -> str:
    """Guide evidence-based diagnosis of an embedded target."""
    return f"""
Diagnose the reported embedded target issue.

Board: {board_name}
Symptom: {symptom}

Collect evidence before concluding:
1. Check OpenOCD and GDB process status.
2. Check Tcl RPC/GDB connection and target state.
3. Inspect relevant OpenOCD output, registers, backtrace, breakpoints,
   memory and source context as appropriate.
4. Consult the OpenOCD system guide and command catalogue before selecting
   OpenOCD-specific commands.
5. Distinguish observed facts from interpretations and hypotheses.
6. Recommend the next diagnostic action and explain its expected result.
7. Do not issue destructive commands without explicit user approval.
"""


@mcp.prompt()
def openocd_command_guidance(topic: str) -> str:
    """Explain OpenOCD commands using the bundled reference resources."""
    return f"""
The user wants guidance about this OpenOCD topic: {topic}

Search the bundled command catalogue and consult the command reference.
Explain exact syntax, purpose, execution class and preconditions. Identify
whether the command is configuration-only or suitable for runtime Tcl RPC.
A runtime-candidate entry is not proof that the installed build supports it.
Do not execute commands unless the user requests execution. Require explicit
approval for operations that modify flash, target memory or hardware state.
"""


def _format_prompt_arg(value: str, label: str) -> str:
    """Validate and normalize an optional skill prompt context argument."""
    if any(ord(ch) < 32 for ch in value):
        raise ValueError(f"{label} must not contain control characters.")
    cleaned = value.strip()
    return cleaned if cleaned else "Not supplied (do not assume; inspect or ask user)"


@mcp.prompt()
def skill_baremetal_firmware_dev(
    mcu: str = "",
    project_dir: str = "",
    elf_path: str = "",
) -> str:
    """Apply the bare-metal firmware development skill with validated context."""
    return (
        f"Context:\n"
        f"- MCU: {_format_prompt_arg(mcu, 'mcu')}\n"
        f"- Project Dir: {_format_prompt_arg(project_dir, 'project_dir')}\n"
        f"- ELF Path: {_format_prompt_arg(elf_path, 'elf_path')}\n\n"
        + _read_resource(SKILL_BAREMETAL_DEV_PATH)
    )


@mcp.prompt()
def skill_firmware_code_review(
    project_dir: str = "",
    elf_path: str = "",
) -> str:
    """Apply the firmware code review skill with validated context."""
    return (
        f"Context:\n"
        f"- Project Dir: {_format_prompt_arg(project_dir, 'project_dir')}\n"
        f"- ELF Path: {_format_prompt_arg(elf_path, 'elf_path')}\n\n"
        + _read_resource(SKILL_CODE_REVIEW_PATH)
    )


@mcp.prompt()
def skill_hil_firmware_testing(
    board_name: str = "",
    mcu: str = "",
    project_dir: str = "",
    elf_path: str = "",
) -> str:
    """Apply the HIL firmware testing (V&V) skill with validated context."""
    return (
        f"Context:\n"
        f"- Board Name: {_format_prompt_arg(board_name, 'board_name')}\n"
        f"- MCU: {_format_prompt_arg(mcu, 'mcu')}\n"
        f"- Project Dir: {_format_prompt_arg(project_dir, 'project_dir')}\n"
        f"- ELF Path: {_format_prompt_arg(elf_path, 'elf_path')}\n\n"
        + _read_resource(SKILL_HIL_TESTING_PATH)
    )


@mcp.prompt()
def skill_embedded_system_architect(
    mcu: str = "",
    project_dir: str = "",
) -> str:
    """Apply the embedded system architect skill with validated context."""
    return (
        f"Context:\n"
        f"- MCU: {_format_prompt_arg(mcu, 'mcu')}\n"
        f"- Project Dir: {_format_prompt_arg(project_dir, 'project_dir')}\n\n"
        + _read_resource(SKILL_SYSTEM_ARCHITECT_PATH)
    )


@mcp.prompt()
def skill_cortex_m_fault_triage(
    board_name: str = "",
    mcu: str = "",
    elf_path: str = "",
) -> str:
    """Apply the Cortex-M fault triage skill with validated context."""
    return (
        f"Context:\n"
        f"- Board Name: {_format_prompt_arg(board_name, 'board_name')}\n"
        f"- MCU: {_format_prompt_arg(mcu, 'mcu')}\n"
        f"- ELF Path: {_format_prompt_arg(elf_path, 'elf_path')}\n\n"
        + _read_resource(SKILL_FAULT_TRIAGE_PATH)
    )


def main(argv: list[str] | None = None) -> None:
    """Run the EmbiMind MCP server over stdio."""
    parser = argparse.ArgumentParser(
        prog="embimind-mcp",
        description="EmbiMind MCP server for ARM embedded firmware compilation, ELF inspection, OpenOCD flashing, and GDB/MI2 debugging.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"embimind-mcp {_get_server_version()}",
    )
    parser.parse_args(argv)
    _ensure_runtime_ready()
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

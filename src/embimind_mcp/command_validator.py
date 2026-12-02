"""OpenOCD command allowlisting, argument validation, and structured error helpers."""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

READ_ONLY_COMMANDS = {
    "targets",
    "version",
    "halt",
    "reg",
    "mdw",
    "mdh",
    "mdb",
    "command",
    "dap",
    "flash",
}

STATE_CHANGING_COMMANDS = {
    "resume",
    "reset",
    "step",
    "bp",
    "rbp",
    "wp",
    "rwp",
}

DESTRUCTIVE_COMMANDS = {
    "program",
    "mww",
    "mwh",
    "mwb",
}

_FLASH_READ_SUBCOMMANDS = {"banks", "probe", "info", "list"}
_FLASH_DESTRUCTIVE_SUBCOMMANDS = {"write_image", "erase_sector", "erase_address", "erase_check"}

_FORBIDDEN_CHARS = ("\n", "\r", ";", "\x1a", "[", "]", "$", "{", "}")


def error_response(
    error_code: str,
    message: str,
    *,
    operation: Optional[str] = None,
    target: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
    recovery_suggestion: Optional[str] = None,
    requires_approval: bool = False,
) -> Dict[str, Any]:
    """Build a standardized structured error payload for MCP tools."""
    payload: Dict[str, Any] = {
        "success": False,
        "error_code": error_code,
        "message": message,
        "error": message,
    }
    if operation:
        payload["operation"] = operation
    if target:
        payload["target"] = target
    if details:
        payload["details"] = details
    if recovery_suggestion:
        payload["recovery_suggestion"] = recovery_suggestion
    if requires_approval:
        payload["requires_approval"] = True
    return payload


class EmbiMindError(Exception):
    """Typed exception for expected MCP tool guard and operational failures."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        operation: Optional[str] = None,
        target: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
        recovery_suggestion: Optional[str] = None,
        requires_approval: bool = False,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.operation = operation
        self.target = target
        self.details = details
        self.recovery_suggestion = recovery_suggestion
        self.requires_approval = requires_approval


def exception_to_error_response(exc: Exception, operation: str) -> Dict[str, Any]:
    """Convert an exception raised by a tool handler or manager into a structured error payload."""
    if isinstance(exc, EmbiMindError):
        return error_response(
            exc.error_code,
            exc.message,
            operation=exc.operation or operation,
            target=exc.target,
            details=exc.details,
            recovery_suggestion=exc.recovery_suggestion,
            requires_approval=exc.requires_approval,
        )

    if isinstance(exc, PermissionError):
        return error_response(
            "APPROVAL_REQUIRED",
            str(exc),
            operation=operation,
            requires_approval=True,
        )

    if isinstance(exc, ValueError):
        return error_response(
            "INVALID_ARGUMENT",
            str(exc),
            operation=operation,
        )

    if isinstance(exc, (FileNotFoundError, NotADirectoryError)):
        return error_response(
            "FILE_NOT_FOUND",
            str(exc),
            operation=operation,
        )

    if isinstance(exc, KeyError):
        return error_response(
            "TARGET_NOT_FOUND",
            str(exc),
            operation=operation,
        )

    if isinstance(exc, TimeoutError):
        return error_response(
            "OPERATION_TIMEOUT",
            str(exc),
            operation=operation,
        )

    if isinstance(exc, ConnectionError):
        return error_response(
            "OPENOCD_NOT_RUNNING",
            str(exc),
            operation=operation,
        )

    if isinstance(exc, RuntimeError):
        msg = str(exc)
        lower = msg.lower()
        if "not connected" in lower or "gdb is not started" in lower or "gdb process has exited" in lower:
            return error_response(
                "GDB_NOT_CONNECTED",
                msg,
                operation=operation,
                recovery_suggestion="Call start_gdb, load_elf_symbols, and connect_gdb first.",
            )
        if "openocd is not running" in lower or "openocd has not been started" in lower or "openocd process terminated" in lower:
            return error_response(
                "OPENOCD_NOT_RUNNING",
                msg,
                operation=operation,
                recovery_suggestion="Call start_openocd(board_name) first.",
            )
        return error_response(
            "OPERATION_FAILED",
            msg,
            operation=operation,
        )

    logger.exception("Unexpected MCP tool failure in %s", operation)
    return error_response(
        "INTERNAL_ERROR",
        "An unexpected internal error occurred. Check the server log.",
        operation=operation,
    )


def validate_openocd_command(command: str) -> Tuple[str, str]:
    """Validate an OpenOCD Tcl command against the strict allowlist.

    Returns (category, normalized_command) where category is one of
    'read_only', 'state_changing', or 'destructive'.
    Raises ValueError or PermissionError when invalid or disallowed.
    """
    if not command or not command.strip():
        raise ValueError("Command cannot be empty.")

    if any(tok in command for tok in _FORBIDDEN_CHARS):
        raise ValueError("Tcl command chaining, braces, or substitution characters are not allowed.")

    parts = command.strip().split()
    head = parts[0].lower()

    if head in READ_ONLY_COMMANDS:
        if head == "flash":
            sub = parts[1].lower() if len(parts) > 1 else ""
            if sub in _FLASH_READ_SUBCOMMANDS:
                return "read_only", command.strip()
            if sub in _FLASH_DESTRUCTIVE_SUBCOMMANDS:
                return "destructive", command.strip()
            raise PermissionError(f"OpenOCD 'flash {sub}' subcommand is not in the allowlist.")
        if head == "command" and (len(parts) < 2 or parts[1].lower() != "mode"):
            raise PermissionError("Only 'command mode <name>' is permitted for 'command'.")
        if head in {"mdw", "mdh", "mdb"}:
            if len(parts) < 2 or not re.fullmatch(r"0x[0-9a-fA-F]+", parts[1]):
                raise ValueError(f"'{head}' requires a literal hexadecimal address.")
        return "read_only", command.strip()

    if head in STATE_CHANGING_COMMANDS:
        if head == "reset" and len(parts) > 1 and parts[1].lower() not in {"halt", "run", "init"}:
            raise ValueError("reset argument must be 'halt', 'run', or 'init'.")
        return "state_changing", command.strip()

    if head in DESTRUCTIVE_COMMANDS:
        if head in {"mww", "mwh", "mwb"}:
            if len(parts) < 3 or not re.fullmatch(r"0x[0-9a-fA-F]+", parts[1]) or not re.fullmatch(r"(?:0x[0-9a-fA-F]+|[0-9]+)", parts[2]):
                raise ValueError(f"'{head}' requires a literal hex address and numeric value.")
        return "destructive", command.strip()

    raise PermissionError(
        f"OpenOCD command '{head}' is not in the EmbiMind allowlist. "
        "Use typed tools (halt_target, reset_target, read_memory_batch, flash_and_verify) or allowlisted commands."
    )


_GDB_READ_ONLY_COMMANDS = {
    "info",
    "backtrace",
    "bt",
    "where",
    "frame",
    "up",
    "down",
    "list",
    "l",
    "disassemble",
    "disas",
    "x",
    "print",
    "p",
    "ptype",
    "whatis",
    "show",
    "compare-sections",
    "thread",
    "threads",
}

_GDB_APPROVAL_COMMANDS = {
    "load",
    "restore",
    "set",
    "continue",
    "c",
    "step",
    "s",
    "next",
    "n",
    "finish",
    "stepi",
    "si",
    "nexti",
    "ni",
    "break",
    "b",
    "hbreak",
    "watch",
    "rwatch",
    "awatch",
    "delete",
    "d",
    "clear",
    "enable",
    "disable",
    "jump",
}

_GDB_BLOCKED_COMMANDS = {
    "shell",
    "!",
    "python",
    "pi",
    "python-interactive",
    "source",
    "compile",
    "eval",
    "dump",
    "append",
    "save",
    "target",
    "file",
    "exec-file",
    "symbol-file",
    "add-symbol-file",
    "core-file",
}


def validate_gdb_command(command: str) -> Tuple[str, str]:
    """Validate a GDB CLI command against an allowlist.

    Returns (category, normalized_command) where category is
    'read_only', 'state_changing', or 'destructive'.
    Raises ValueError or PermissionError when invalid or disallowed.
    """
    if not command or not command.strip():
        raise ValueError("Command cannot be empty.")

    if any(tok in command for tok in ("\n", "\r", ";", "\x1a")):
        raise ValueError("Submit one command per call; command chaining is not allowed.")

    stripped = command.strip()
    if stripped.startswith("!"):
        raise PermissionError("GDB host shell escape '!' is not allowed.")

    parts = stripped.split()
    head = parts[0].lower()

    if head in _GDB_BLOCKED_COMMANDS:
        raise PermissionError(
            f"GDB command '{head}' is not allowed for security reasons."
        )

    if head == "monitor":
        if len(parts) < 2:
            raise ValueError("'monitor' requires an OpenOCD subcommand.")
        sub_cat, _ = validate_openocd_command(" ".join(parts[1:]))
        return sub_cat, stripped

    if head in _GDB_READ_ONLY_COMMANDS or head.startswith("x/"):
        return "read_only", stripped

    if head in _GDB_APPROVAL_COMMANDS:
        return "destructive", stripped

    raise PermissionError(
        f"GDB command '{head}' is not in the EmbiMind allowlist. "
        "Use typed GDB tools or allowlisted inspection/control commands."
    )


_GDB_MI_APPROVAL_PREFIXES = (
    "-interpreter-exec",
    "-target-download",
    "-data-write-memory",
    "-data-write-memory-bytes",
    "-file-exec-and-symbols",
    "-target-select",
    "-gdb-set",
    "-gdb-exit",
)


def validate_gdb_mi_command(command: str) -> Tuple[str, str]:
    """Validate a GDB/MI2 command."""
    if not command or not command.strip():
        raise ValueError("Command cannot be empty.")

    if any(tok in command for tok in ("\n", "\r", ";", "\x1a")):
        raise ValueError("Submit one command per call; command chaining is not allowed.")

    stripped = command.strip()
    normalized = stripped.lower()
    if not normalized.startswith("-"):
        raise ValueError("GDB/MI commands must begin with '-'.")

    if normalized.startswith(_GDB_MI_APPROVAL_PREFIXES):
        return "destructive", stripped

    return "read_only", stripped


_FORBIDDEN_FLAG_PREFIXES = (
    "-wrapper",
    "-fplugin",
    "-B",
    "@",
)


def validate_toolchain_flags(flags: Optional[list[str] | tuple[str, ...]]) -> list[str]:
    """Validate compiler/linker/objcopy flags against dangerous driver/plugin options."""
    validated: list[str] = []
    for raw in flags or []:
        flag = str(raw).strip()
        if not flag:
            continue
        if any(tok in flag for tok in ("\n", "\r", "\x00")):
            raise ValueError("Toolchain flags cannot contain control characters.")
        if any(flag.startswith(prefix) for prefix in _FORBIDDEN_FLAG_PREFIXES):
            raise PermissionError(f"Toolchain flag '{flag}' is not permitted.")
        validated.append(flag)
    return validated

"""
ELF inspection helpers for EmbiMind.

Provides concise wrappers around readelf, objdump, nm, size and addr2line.
The functions return captured output so the MCP layer can present only the
information needed by the user.
"""

import re
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Union

from .arm_toolchain import run_tool

PathLike = Union[str, Path]
MAX_OUTPUT_CHARS = 12000


def _check_file(path_value: PathLike) -> Path:
    path = Path(path_value).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError("File not found: {}".format(path))
    return path


def _run_inspector(
    tool: str,
    arguments: Sequence[str],
    input_file: PathLike,
    timeout: int = 30,
) -> Dict[str, object]:
    file_path = _check_file(input_file)
    args = [str(value) for value in arguments] + [str(file_path)]

    result = run_tool(
        tool_name=tool,
        arguments=args,
        cwd=file_path.parent,
        timeout=timeout,
    )

    return {
        "success": bool(result.get("success")),
        "tool": tool,
        "input": str(file_path),
        "returncode": result.get("returncode"),
        "output": str(result.get("stdout", "")).strip()[-MAX_OUTPUT_CHARS:],
        "stderr": str(result.get("stderr", "")).strip()[-4000:],
    }


def inspect_elf_header(elf_file: PathLike) -> Dict[str, object]:
    """Display ELF file header information."""
    return _run_inspector("readelf", ["-h"], elf_file)


def inspect_sections(elf_file: PathLike, structured: bool = True) -> Dict[str, object]:
    """Display ELF section headers, optionally parsed into structured JSON."""
    res = _run_inspector("readelf", ["-S", "-W"], elf_file)
    if structured and res["success"]:
        sections: List[Dict[str, str]] = []
        pattern = re.compile(
            r"^\s*\[\s*(\d+)\]\s+(\S+)\s+(\S+)\s+([0-9a-fA-F]+)\s+([0-9a-fA-F]+)\s+([0-9a-fA-F]+)"
        )
        for line in str(res["output"]).splitlines():
            match = pattern.match(line)
            if match:
                sections.append({
                    "index": match.group(1),
                    "name": match.group(2),
                    "type": match.group(3),
                    "address": f"0x{match.group(4)}",
                    "offset": f"0x{match.group(5)}",
                    "size": f"0x{match.group(6)}",
                })
        res["sections"] = sections
    return res


def inspect_segments(elf_file: PathLike) -> Dict[str, object]:
    """Display ELF program headers/segments."""
    return _run_inspector("readelf", ["-l"], elf_file)


def inspect_symbols(
    elf_file: PathLike,
    demangle: bool = True,
    only_external: bool = False,
    filter_pattern: Optional[str] = None,
    offset: int = 0,
    max_lines: int = 100,
    structured: bool = True,
) -> Dict[str, object]:
    """List ELF symbols with optional filtering, pagination, and structured parsing."""
    flags = ["-C"] if demangle else []
    if only_external:
        flags.append("-g")
    file_path = _check_file(elf_file)
    args = flags + [str(file_path)]
    result = run_tool(
        tool_name="nm",
        arguments=args,
        cwd=file_path.parent,
        timeout=30,
    )
    raw_lines = [line for line in str(result.get("stdout", "")).splitlines() if line.strip()]
    if filter_pattern:
        needle = filter_pattern.lower()
        raw_lines = [line for line in raw_lines if needle in line.lower()]

    total_count = len(raw_lines)
    safe_offset = max(0, int(offset))
    safe_limit = max(1, int(max_lines)) if max_lines else total_count
    page = raw_lines[safe_offset : safe_offset + safe_limit]
    truncated = (safe_offset + len(page)) < total_count

    payload: Dict[str, object] = {
        "success": bool(result.get("success")),
        "tool": "nm",
        "input": str(file_path),
        "returncode": result.get("returncode"),
        "total_count": total_count,
        "offset": safe_offset,
        "returned_count": len(page),
        "truncated": truncated,
        "stderr": str(result.get("stderr", "")).strip()[-4000:],
    }

    if structured:
        sym_re = re.compile(r"^\s*([0-9a-fA-F]+)?\s*([A-Za-z?])\s+(.+)$")
        symbols = []
        for line in page:
            m = sym_re.match(line)
            if m:
                symbols.append({
                    "address": f"0x{m.group(1)}" if m.group(1) else None,
                    "type": m.group(2),
                    "name": m.group(3).strip(),
                })
            else:
                symbols.append({"raw": line})
        payload["symbols"] = symbols
    else:
        payload["output"] = "\n".join(page)

    return payload


def _extract_symbol_block(lines: List[str], symbol_name: str) -> List[str]:
    """Extract disassembly lines belonging to a specific symbol header."""
    header_re = re.compile(rf"^[0-9a-fA-F]+\s+<{re.escape(symbol_name)}>:")
    next_header_re = re.compile(r"^[0-9a-fA-F]+\s+<[^>]+>:")
    capturing = False
    collected: List[str] = []
    for line in lines:
        if not capturing:
            if header_re.match(line.strip()):
                capturing = True
                collected.append(line)
        else:
            if next_header_re.match(line.strip()):
                break
            collected.append(line)
    return collected


def inspect_disassembly(
    elf_file: PathLike,
    source_interleaved: bool = False,
    all_sections: bool = False,
    symbol_name: Optional[str] = None,
    start_address: Optional[str] = None,
    stop_address: Optional[str] = None,
    offset: int = 0,
    max_lines: int = 120,
) -> Dict[str, object]:
    """Disassemble ELF code with optional symbol/address filtering and pagination."""
    flags = ["-D" if all_sections else "-d"]
    if source_interleaved:
        flags.append("-S")
    if start_address:
        flags.append(f"--start-address={start_address}")
    if stop_address:
        flags.append(f"--stop-address={stop_address}")

    file_path = _check_file(elf_file)
    result = run_tool(
        tool_name="objdump",
        arguments=flags + [str(file_path)],
        cwd=file_path.parent,
        timeout=30,
    )
    lines = str(result.get("stdout", "")).splitlines()
    if symbol_name:
        lines = _extract_symbol_block(lines, symbol_name)

    total_lines = len(lines)
    safe_offset = max(0, int(offset))
    safe_limit = max(1, int(max_lines)) if max_lines else total_lines
    page = lines[safe_offset : safe_offset + safe_limit]

    return {
        "success": bool(result.get("success")),
        "tool": "objdump",
        "input": str(file_path),
        "returncode": result.get("returncode"),
        "symbol_name": symbol_name,
        "total_lines": total_lines,
        "offset": safe_offset,
        "returned_lines": len(page),
        "truncated": (safe_offset + len(page)) < total_lines,
        "output": "\n".join(page),
        "stderr": str(result.get("stderr", "")).strip()[-4000:],
    }


def inspect_memory_usage(elf_file: PathLike, structured: bool = True) -> Dict[str, object]:
    """Report ELF section sizes in a compact Berkeley-style format."""
    res = _run_inspector("size", ["-B"], elf_file)
    if structured and res["success"]:
        lines = [line.strip() for line in str(res["output"]).splitlines() if line.strip()]
        if len(lines) >= 2:
            parts = lines[1].split()
            if len(parts) >= 5 and all(p.isdigit() for p in parts[:4]):
                res["memory"] = {
                    "text": int(parts[0]),
                    "data": int(parts[1]),
                    "bss": int(parts[2]),
                    "dec": int(parts[3]),
                    "hex": parts[4],
                }
    return res


def inspect_all_headers(elf_file: PathLike) -> Dict[str, object]:
    """Display ELF headers, sections, symbols and architecture information."""
    return _run_inspector("readelf", ["-a"], elf_file)


def address_to_source(
    elf_file: PathLike,
    addresses: Sequence[str],
    functions: bool = True,
    demangle: bool = True,
    timeout: int = 30,
) -> Dict[str, object]:
    """Translate one or more code addresses into source locations."""
    file_path = _check_file(elf_file)
    if not addresses:
        raise ValueError("Provide at least one address")

    arguments = ["-e", str(file_path)]
    if functions:
        arguments.append("-f")
    if demangle:
        arguments.append("-C")
    arguments.extend(str(address) for address in addresses)

    result = run_tool(
        tool_name="addr2line",
        arguments=arguments,
        cwd=file_path.parent,
        timeout=timeout,
    )

    return {
        "success": bool(result.get("success")),
        "tool": "addr2line",
        "input": str(file_path),
        "addresses": list(addresses),
        "returncode": result.get("returncode"),
        "output": str(result.get("stdout", "")).strip()[-MAX_OUTPUT_CHARS:],
        "stderr": str(result.get("stderr", "")).strip()[-4000:],
    }


def inspect_file_format(input_file: PathLike) -> Dict[str, object]:
    """Display object-file format and architecture information."""
    return _run_inspector("objdump", ["-f"], input_file)

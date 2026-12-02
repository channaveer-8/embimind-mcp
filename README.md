<!-- mcp-name: io.github.channaveer-8/embimind-mcp -->

# EmbiMind MCP

Model Context Protocol (MCP) server for ARM embedded firmware compilation, ELF inspection, OpenOCD target control, and GDB debugging.

## Features

- **ARM GNU Toolchain**: Compile C/C++, link ELF images, generate `.bin`/`.hex` outputs, and inspect ELF headers, sections, symbols, memory usage, and disassembly.
- **OpenOCD Integration**: Search bundled OpenOCD target/interface configs, register boards, start/stop OpenOCD, and execute Tcl RPC commands with safety approval gates.
- **GDB/MI2 Debugging**: Persistent ARM GDB session for symbol loading, flashing, verification, breakpoints, watchpoints, register/memory inspection, and execution control.
- **Runtime Toolchain Provisioning**: Lightweight Python package that provisions the ARM GNU Toolchain and OpenOCD into `%LOCALAPPDATA%\EmbiMind\toolchain` on Windows (or platform toolchain directories) on first MCP server startup.

## Installation

### Recommended: Run via `uvx` (zero-install)

```json
{
  "mcpServers": {
    "embimind-mcp": {
      "command": "uvx",
      "args": ["embimind-mcp"]
    }
  }
}
```

### Install with `pip` or `uv tool`

```bash
pip install embimind-mcp
```

or:

```bash
uv tool install embimind-mcp
```

### Building from source

```bash
python -m build --no-isolation
```

## AI IDE / MCP Client Configuration

Add `embimind-mcp` as a STDIO MCP server in your AI IDE (Claude Code, Cursor, Codex, Antigravity, or Gemini CLI):

```json
{
  "mcpServers": {
    "embimind-mcp": {
      "command": "uvx",
      "args": ["embimind-mcp"]
    }
  }
}
```

On first launch, `embimind-mcp` verifies or provisions the ARM GNU Toolchain and OpenOCD (using HTTPS + SHA-256 verification) with all diagnostics sent to `stderr` so `stdout` remains clean for MCP STDIO communication.

## Supported Platforms & Hardware

- **Host OS / Architecture**: Windows `x86_64` and Linux `x86_64` (auto-provisioned). macOS / ARM64 hosts are supported when `EMBIMIND_TOOLCHAIN_DIR` points to a local ARM GNU + OpenOCD installation.
- **Python**: `>=3.13`
- **Target Hardware**: ARM Cortex-M targets via OpenOCD + GDB/MI2, with built-in memory-map profiles for `STM32F411VETx` and `STM32F411RE`.

## Environment Variables

| Variable | Description | Default |
| :--- | :--- | :--- |
| `EMBIMIND_APP_DIR` | Override per-user app/data/toolchain directory | `%LOCALAPPDATA%\EmbiMind` (Win) / `~/.local/share/EmbiMind` (Linux) |
| `EMBIMIND_TOOLCHAIN_DIR` | Use a pre-installed local ARM GNU + OpenOCD directory (offline/air-gapped) | `<EMBIMIND_APP_DIR>/toolchain` |
| `EMBIMIND_TOOLCHAIN_URL` | Override toolchain archive download URL (HTTPS only) | GitHub Release `v0.2.0` asset |
| `EMBIMIND_TOOLCHAIN_SHA256` | Expected SHA-256 checksum for custom toolchain archive | Pinned release SHA-256 |
| `EMBIMIND_OPENOCD_PORT` | Override OpenOCD Tcl RPC port | `6666` |

## Safety & Approval Model

EmbiMind enforces explicit user-approval gates on destructive or state-changing hardware operations:
- **Flashing**: Always run `flash_preflight(elf_path, target_name=...)` first to validate ELF segments against the target memory map and obtain a plan-bound `approval_token`, then call `flash_and_verify(..., user_approved=true, approval_token=...)`.
- **Memory writes & resets**: `write_memory` and `reset_target` require `user_approved=true` and validate addresses against RAM/peripheral/PPB bounds.
- **Command allowlisting**: `execute_openocd_command` and `execute_gdb_command` enforce strict allowlists and block command chaining and host shell escapes (`shell`, `!`, `python`, `source`).

## Troubleshooting

- **Toolchain download fails / offline environment**: Set `EMBIMIND_TOOLCHAIN_DIR` to a directory containing `arm-gnu-toolchain/bin/` and `openocd/bin/`.
- **USB / ST-Link not detected on Linux**: Ensure `udev` rules for ST-Link/CMSIS-DAP are installed and your user is in `plugdev`.
- **Port 6666 already in use**: Set `EMBIMIND_OPENOCD_PORT` to a free local port or run `stop_all_sessions()`.

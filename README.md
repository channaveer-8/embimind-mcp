# EmbiMind MCP

Model Context Protocol (MCP) server for ARM embedded firmware compilation, ELF inspection, OpenOCD target control, and GDB debugging.

## Features

- **ARM GNU Toolchain**: Compile C/C++, link ELF images, generate `.bin`/`.hex` outputs, and inspect ELF headers, sections, symbols, memory usage, and disassembly.
- **OpenOCD Integration**: Search bundled OpenOCD target/interface configs, register boards, start/stop OpenOCD, and execute Tcl RPC commands with safety approval gates.
- **GDB/MI2 Debugging**: Persistent ARM GDB session for symbol loading, flashing, verification, breakpoints, watchpoints, register/memory inspection, and execution control.
- **Runtime Toolchain Provisioning**: Lightweight Python wheel that provisions the ARM GNU Toolchain and OpenOCD into `%LOCALAPPDATA%\EmbiMind\toolchain` on first MCP server startup.

## Windows Installation

### Option 1: Install from the built wheel (pip)

```powershell
python -m pip install dist\embimind_mcp-0.1.2-py3-none-any.whl
```

### Option 2: Install as an isolated tool with `uv`

```powershell
uv tool install .\dist\embimind_mcp-0.1.2-py3-none-any.whl
```

### Building from source

```powershell
python -m build --no-isolation
```

## AI IDE / MCP Client Configuration

Add `embimind-mcp` as a STDIO MCP server in your AI IDE (e.g. Gemini CLI `~/.gemini/settings.json` or Antigravity MCP config):

```json
{
  "mcpServers": {
    "embimind": {
      "command": "embimind-mcp"
    }
  }
}
```

On first launch, `embimind-mcp` verifies or provisions the ARM GNU Toolchain and OpenOCD into `%LOCALAPPDATA%\EmbiMind\toolchain` (using HTTPS + SHA-256 verification) with all diagnostics sent to `stderr` so `stdout` remains clean for MCP STDIO communication.

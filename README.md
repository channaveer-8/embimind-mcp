<!-- mcp-name: io.github.channaveer-8/embimind-mcp -->

<div align="center">
  <img src="https://raw.githubusercontent.com/channaveer-8/embimind-mcp/master/assets/logo.svg" alt="EmbiMind MCP Logo" width="120" />
  <h1>EmbiMind MCP</h1>
  <h3><em>Where AI Gets Embedded</em></h3>
  <p>
    Give your AI assistant real hardware hands, without taking yours off the wheel.<br/>
    <strong>Compile &bull; Inspect &bull; Flash &bull; Debug</strong> bare-metal ARM firmware in a <strong>closed human-in-the-loop</strong> workflow.
  </p>
  <p>
    <a href="https://pypi.org/project/embimind-mcp/"><img src="https://img.shields.io/badge/PyPI-v1.0.3-blue.svg" alt="PyPI v1.0.3" /></a>
    <a href="https://registry.modelcontextprotocol.io/?q=Embimind"><img src="https://img.shields.io/badge/MCP%20Registry-EmbiMind-8A2BE2.svg" alt="MCP Registry" /></a>
    <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/Python-3.13%2B-3776AB.svg" alt="Python 3.13+" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-green.svg" alt="MIT License" /></a>
  </p>
  <p>
    <a href="https://mcprush.com/to/embimind-mcp?ref=badge"><img src="https://mcprush.com/badge/embimind-mcp/card.svg" alt="EmbiMind MCP server" /></a>
  </p>
</div>

---

## The Hardware Bridge

Most AI coding tools stop at the editor. The moment you hit a `HardFault`, a linker overflow, or a stubborn peripheral register, you're back to juggling terminals, OpenOCD scripts, and GDB windows.

**EmbiMind MCP** connects your AI IDE directly to your **ARM GNU Toolchain**, **OpenOCD**, and **GDB/MI2**—turning your assistant into an embedded co-pilot that stays **strictly under your command**.

- **Zero Guesswork**: Inspects real ELF sections, memory maps, and Cortex-M fault registers (`CFSR`, `HFSR`, `MMFAR`, `BFAR`).
- **Closed Human-in-the-Loop**: AI prepares the plan; **you** approve every flash erase, target reset, and memory write.
- **Zero Setup Friction**: One command (`uvx embimind-mcp`) auto-provisions the verified ARM toolchain and OpenOCD.

---

## How the Closed Human-in-the-Loop Works

```mermaid
flowchart LR
    A["1. Prompt<br/>Board & debugger"] --> B["2. Generate<br/>AI writes firmware"]
    B --> C(["3. Review & Approve<br/>User approves flash & test"])

    C -->|Approved| D

    subgraph MCP ["AI + MCP"]
        direction TB
        D["Flash to board"] --> E["Test on Hardware<br/>• Breakpoints<br/>• Read registers<br/>• Human visual check"]
        E --> F(["Bug found?"])
        F -->|Yes| G["Debug & Rebuild"]
    end

    G -->|Ask approval| C
    F -->|No| H(["4. Deliver<br/>Expected firmware"])
```

Every destructive operation is **plan-bound and fail-closed**—no silent flashes, no unvalidated memory writes, and no host shell escapes.

---

## What It Brings to Your Bench

| | Capability | What Your AI Can Do |
| :--- | :--- | :--- |
| **Build & Analyze** | ARM GNU Toolchain | Compile C/C++/ASM, link ELFs, generate `.bin`/`.hex`, and audit Flash/RAM usage & disassembly. |
| **Target Control** | OpenOCD Tcl RPC | Discover board configs, connect SWD/JTAG probes, and run allowlisted target commands. |
| **Live Debugging** | Persistent GDB/MI2 | Set hardware breakpoints/watchpoints, step instructions, read memory batches, and inspect call stacks. |
| **Fault Triage** | Cortex-M Diagnostics | Capture `CPUID`, `ICSR`, `CFSR`, `HFSR`, `MMFAR`, `BFAR`, and core registers in a single call. |

---

## 30-Second Setup

Add `embimind-mcp` to **Claude Code**, **Cursor**, **Codex**, **Antigravity**, or **Gemini CLI**:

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

Or install globally with `pip` / `uv`:

```bash
pip install embimind-mcp
# or
uv tool install embimind-mcp
```

> On first launch, `embimind-mcp` downloads and verifies the ARM GNU Toolchain and OpenOCD (~300 MB) over HTTPS with SHA-256 verification. This one-time setup may take a few minutes depending on your internet speed; subsequent launches start immediately. All logs go to `stderr` so MCP STDIO stays clean.

---

## Supported Platforms & Configuration

- **Host OS**: Windows `x86_64` and Linux `x86_64` (auto-provisioned). macOS / ARM64 supported via `EMBIMIND_TOOLCHAIN_DIR`.
- **Python**: `>=3.13`
- **Target Hardware**: ARM Cortex-M targets via OpenOCD + GDB/MI2, with built-in memory-map profiles for `STM32F411VETx` and `STM32F411RE`.

<details>
<summary><strong>Environment Variables &amp; Troubleshooting</strong></summary>

| Variable | Description | Default |
| :--- | :--- | :--- |
| `EMBIMIND_APP_DIR` | Override per-user app/data/toolchain directory | `%LOCALAPPDATA%\EmbiMind` (Win) / `~/.local/share/EmbiMind` (Linux) |
| `EMBIMIND_TOOLCHAIN_DIR` | Use a local ARM GNU + OpenOCD directory (offline/air-gapped) | `<EMBIMIND_APP_DIR>/toolchain` |
| `EMBIMIND_TOOLCHAIN_URL` | Override toolchain archive download URL (HTTPS only) | GitHub Release `v1.0.0` asset |
| `EMBIMIND_TOOLCHAIN_SHA256` | Expected SHA-256 checksum for custom toolchain archive | Pinned release SHA-256 |
| `EMBIMIND_OPENOCD_PORT` | Override OpenOCD Tcl RPC port | `6666` |

- **Offline / air-gapped setup**: Point `EMBIMIND_TOOLCHAIN_DIR` to a folder containing `arm-gnu-toolchain/bin/` and `openocd/bin/`.
- **Linux USB permissions**: Install `udev` rules for ST-Link/CMSIS-DAP and add your user to `plugdev`.
- **Port 6666 conflict**: Set `EMBIMIND_OPENOCD_PORT` or call `stop_all_sessions()`.

</details>

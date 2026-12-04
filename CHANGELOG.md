# Changelog

All notable changes to `embimind-mcp` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.3] - 2026-12-04

### Added
- Added [`SUPPORTED_BOARDS.md`](SUPPORTED_BOARDS.md) documenting Tier 1 safety-profiled boards, Tier 2 OpenOCD/GDB ARM target families, and supported debug probes.
- Updated `README.md` with refined hardware-bridge messaging, workflow flowchart, MCP Registry badge, and first-launch download notes.
- Added `.codex-plugin/plugin.json` for OpenAI Codex plugin compatibility.

## [1.0.2] - 2026-12-02

### Fixed
- Fixed GDB `write_memory` type cast syntax to use standard C primitive pointer dereferences (`unsigned char`, `unsigned short`, `unsigned int`, `unsigned long long`).
- Bundled `data/targets.json` inside the Python package so `list_registered_targets()` and `detect_hardware()` work offline in clean wheel installs.
- Unified board alias resolution (`stm32f4discovery` ↔ `STM32F411VETx`) across `flash_preflight`, `flash_and_verify`, and `write_memory`.
- Synchronized GDB state on `reset_target(halt=False)` by executing `monitor reset halt` followed by `-exec-continue`.
- Added `elf_path` parameter support (retaining `elf_file` alias), `--version` / `--help` CLI flags, and `MCPServer(..., version=...)` metadata.

## [1.0.1] - 2026-12-02

### Fixed
- Use absolute `raw.githubusercontent.com` URL for the logo in `README.md` so it renders on PyPI as well as GitHub.

## [1.0.0] - 2026-12-02

### Added
- Runtime toolchain provisioning for Windows `x86_64` and Linux `x86_64` with HTTPS download and SHA-256 verification.
- Plan-bound `flash_preflight` approval tokens (`approval_token`) and `flash_and_verify` atomic OpenOCD programming.
- Hardware profile registry (`hardware_profiles.py`), `detect_hardware`, `get_target_info`, `get_memory_map`, and `triage_cortex_m`.
- Project discovery (`inspect_project`) and incremental build support (`build_project`) for STM32CubeIDE `.cproject`, CMake, Makefile, and bare-metal layouts.
- Strict OpenOCD Tcl and GDB CLI/MI2 command allowlisting in `command_validator.py`.
- Bundled embedded engineering skills and MCP prompt/resource templates.

### Security
- Blocked host shell escapes (`shell`, `!`, `python`, `source`) in `execute_gdb_command`.
- Enforced fail-closed memory write address validation in `write_memory`.
- Validated compiler/linker/objcopy flags against dangerous GCC driver/plugin options.
- Detached OpenOCD `stdout`/`stderr` on POSIX so MCP STDIO JSON-RPC is never corrupted.

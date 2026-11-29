---
name: cortex-m-fault-triage
description: Use when diagnosing Cortex-M HardFault, BusFault, UsageFault, MemManage, or SWD lockups on live hardware with embimind-mcp. Triggers on target crashes, unexpected resets, fault status register analysis, or lost SWD target control.
---

# Cortex-M Fault Triage & Recovery

## Purpose
Diagnose live Cortex-M faults and recover unresponsive targets using `embimind-mcp`'s exact OpenOCD and GDB inspection tools.

## Triage Workflow
1. **Capture Fault Snapshot:**
   * Call `triage_cortex_m()` to collect `CPUID`, `ICSR`, `CFSR`, `HFSR`, `MMFAR`, `BFAR`, `targets` state, and (when GDB is connected) live `$pc`, `$sp`, `$lr`, and `$xpsr`.
   * **Tool Scope Note:** `triage_cortex_m()` reads live core registers only when GDB is connected and does **not** decode exception stack frames or determine `MSP` vs. `PSP`.
2. **Decode Exception Context (When Halted in a Fault Handler):**
   * If halted inside a fault handler and stack-pointer/frame info is available, inspect `LR` (`EXC_RETURN`) and read the stacked `R0–R3, R12, LR, PC, xPSR` words from `MSP` or `PSP` using `read_memory_batch(addresses=[...])`.
   * Map the faulting `PC` and `LR` back to source lines and instructions using `address_to_source(elf_file, addresses=[...])` and `inspect_disassembly(elf_file, start_address=..., stop_address=...)`.
3. **Fault Register Quick Checks:**
   * `CFSR` (`0xE000ED28`): `IACCVIOL`/`DACCVIOL` (MemManage), `PRECISERR`/`IMPRECISERR`/`BFARVALID` (BusFault — check `BFAR` `0xE000ED38`), `UNDEFINSTR`/`INVSTATE`/`NOCP` (UsageFault — e.g., `NOCP` if FP executes before `CPACR` `CP10`/`CP11` is enabled).
   * `HFSR` (`0xE000ED2C`): `FORCED` indicates escalation from a configurable fault.
4. **Supported Session & Target Recovery Workflow:**
   * If SWD communication fails (`TARGET_COMMUNICATION_ERROR`) or the target is unresponsive:
     1. `stop_openocd()` (or `stop_all_sessions()`).
     2. Ensure the registered board configuration (`register_target_configuration` / `get_target_configuration`) includes any required pre-init reset settings.
     3. `start_openocd(board_name)` to re-initialize OpenOCD cleanly.
     4. Verify target identity via `detect_hardware()` and `execute_openocd_command("targets")`.
     5. Only after target identity is confirmed, issue `reset_target(halt=True, user_approved=True)` (with explicit user approval).

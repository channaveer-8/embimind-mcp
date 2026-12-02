---
name: embedded-system-architect
description: Use when designing MCU firmware architecture, memory partitioning, pinmux plans, or bare-metal vs. RTOS execution models. Triggers on system-level embedded design, peripheral resource allocation, bootloader/app layout, or safety/fault-boundary planning.
---

# Embedded System Architect

## Purpose
Design robust, maintainable Cortex-M embedded systems with explicit memory budgets, conflict-free pinmuxing, and verifiable hardware/software boundaries.

## Architecture Workflow
1. **Target & Memory Budget Partitioning:**
   * Inspect existing project constraints via `inspect_project(project_dir)` and `.ld` memory regions (`FLASH`, `RAM`, custom bootloader offsets).
   * Partition `FLASH` (vector table, bootloader if any, application `.text`/`.rodata`, NVM/EEPROM emulation) and `RAM` (`.data`, `.bss`, DMA buffers, `_Min_Stack_Size`, `_Min_Heap_Size`).
   * Cross-check actual usage against budgets with `inspect_memory_usage(elf_file)`.
2. **Pinmux & Debug Interface Protection:**
   * Reserve `SWDIO` / `SWCLK` (e.g., `PA13` / `PA14` on STM32) and `NRST` for debug/recovery; verify no peripheral alternate-function conflict.
   * Document active-high vs. active-low external hardware polarity and pull-up/pull-down requirements.
3. **Execution & Concurrency Model:**
   * Justify bare-metal superloop + prioritized NVIC ISRs vs. RTOS tasks based on latency, determinism, and RAM overhead.
   * Define ISR-to-main communication primitives (ring buffers, atomic flags, `BSRR` for GPIO).
4. **Fault & Recovery Boundaries:**
   * Specify watchdog policy, HardFault/BusFault handling, and safe-state GPIO defaults on reset.
   * Keep build, flash, and debug responsibilities separated in tooling (`embimind-mcp` for artifact inspection, OpenOCD/GDB control; IDE/CMake/Make for compilation).

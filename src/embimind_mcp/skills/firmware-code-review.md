---
name: firmware-code-review
description: Use when reviewing bare-metal or HAL embedded C/C++ firmware, drivers, ISRs, startup files, or linker outputs. Triggers on code-review requests for MMIO register safety, volatile usage, interrupt handlers, memory footprint, or stale ELF detection.
---

# Firmware Code Review

## Purpose
Perform a rigorous safety, concurrency, and hardware-correctness review of embedded C/C++ firmware and cross-check source code against compiled ELF artifacts using `embimind-mcp`.

## Review Checklist
1. **MMIO & Concurrency Safety:**
   * Verify all peripheral register structs/pointers use `volatile` and fixed-width `<stdint.h>` types.
   * Flag non-atomic read-modify-write updates to shared registers (prefer `BSRR` over `ODR |= ...` when ISRs or tasks share a port).
   * Verify globals shared between `main` and ISRs are `volatile` and accessed atomically.
2. **Interrupt & Startup Correctness:**
   * Confirm ISRs clear their peripheral pending flag (e.g., `EXTI->PR`) and avoid blocking `delay()` loops inside interrupt context.
   * Verify NVIC priority configuration and vector table symbol alignment in the startup file (`.isr_vector` / `g_pfnVectors`).
   * If hardware FP is enabled in build flags, verify startup/system init enables `CP10`/`CP11` (`SCB->CPACR` `0xE000ED88`) before FP instructions execute.
3. **Memory, Linker & Artifact Sync:**
   * Run `inspect_memory_usage(elf_file)`, `inspect_elf_sections(elf_file)`, and `inspect_elf_symbols(elf_file)` to verify `FLASH` and `RAM` usage fit target limits and `.isr_vector` resides at `FLASH ORIGIN`.
   * Run `inspect_disassembly(elf_file, symbol_name="main", source_interleaved=true)` and check for stale-object warnings (`source file is more recent than object file`) so outdated `.elf` images are never flashed by mistake.
4. **Reporting:**
   * Separate **Observed Facts** (exact file/line, symbol address, or tool output) from **Risks** and **Recommended Fixes**.

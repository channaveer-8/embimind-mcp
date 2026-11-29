---
name: baremetal-firmware-dev
description: Use when writing, refactoring, or configuring Cortex-M or STM32 bare-metal drivers, startup code, or linker-script layouts with embimind-mcp. Triggers on register-level MMIO driver tasks, clock/GPIO/interrupt setup, FPU startup checks, or ELF/project flag alignment.
---

# Bare-Metal Firmware Development

## Purpose
Guide register-level Cortex-M / STM32 firmware development so source code, build flags, linker layout, and startup initialization stay aligned and verifiable through `embimind-mcp`.

## Authoritative Sources (Never Guess)
* **Linker Script (`.ld`):** Authoritative for `FLASH` / `RAM` `ORIGIN` and `LENGTH`, section placement (`.isr_vector`, `.text`, `.rodata`, `.data`, `.bss`), `_estack`, and entry symbol (`Reset_Handler`).
* **Build Config & ELF Metadata:** Authoritative for `-mcpu`, `-mthumb`, `-mfpu`, `-mfloat-abi`, `-D` preprocessor defines, and include paths. Derive these from `inspect_project(project_dir)` (`.cproject`, `Makefile`, `CMakeLists.txt`) or `inspect_elf_header` / `inspect_file_format`—never infer FPU/ABI flags from a `.ld` file.

## Implementation Workflow
1. **Discover Project & Toolchain:**
   * Call `check_arm_toolchain()` and `inspect_project(project_dir)`.
   * Prefer building in the user's IDE (e.g., STM32CubeIDE, Keil) and passing the resulting `.elf`/`.axf` to `embimind-mcp`. Only call `build_project(..., user_approved=true)` after explicit user approval and only when `has_builtin_headers` is `true` (or `EMBIMIND_TOOLCHAIN_DIR` points to a complete toolchain).
2. **Peripheral Clock & GPIO Init Order:**
   * Enable the peripheral bus clock (e.g., `RCC` `AHB1ENR` / `APB2ENR`) **before** writing any peripheral registers.
   * Configure GPIO `MODER`, `OTYPER`, `PUPDR`, `OSPEEDR`, and `AFR` explicitly; prefer atomic `BSRR` writes over read-modify-write `ODR` updates when toggling pins.
   * Never repurpose debug pins (`PA13` SWDIO, `PA14` SWCLK) unless explicitly intended and documented.
3. **FPU Startup Verification:**
   * When hardware floating-point is used, verify that startup/system initialization (`SystemInit`) enables `CP10` and `CP11` in `SCB->CPACR` (`0xE000ED88` bits `23:20`) **before** any floating-point instruction executes.
4. **Static ELF Verification:**
   * After building, verify `.isr_vector` placement, VMA/LMA alignment, and memory bounds with `inspect_elf_header`, `inspect_elf_sections`, `inspect_elf_segments`, and `inspect_memory_usage`.

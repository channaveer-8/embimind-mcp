---
name: hil-firmware-testing
description: Use when executing Hardware-in-the-Loop (HIL) verification and validation against a live Cortex-M target using embimind-mcp. Triggers on OpenOCD connection, flashing, breakpoint/step debugging, GPIO/LED verification, or negative/fault-injection testing.
---

# HIL Firmware Verification & Validation (V&V)

## Purpose
Execute deterministic, evidence-backed HIL testing with `embimind-mcp` while enforcing all safety gates, OpenOCD stage boundaries, and physical observation checks.

## Mandatory Operating Rules
1. **Toolchain & Project Discovery First:**
   * Start with `check_arm_toolchain()`, `list_arm_tools()`, and `inspect_project(project_dir)`.
   * Never pass shell command strings; pass flags as explicit lists.
2. **Human-in-the-Loop (HITL) Safety Gates:**
   * **Flashing:** Always run `flash_preflight(elf_path, ...)` first, present the load range/sectors/SHA-256 to the user, obtain explicit approval, and then call `flash_and_verify(..., user_approved=true, approval_token=...)`.
   * **State-Modifying Operations:** Obtain explicit user approval before setting `user_approved=true` on `build_project`, `execute_openocd_command` (`mww`, `flash erase_*`), `write_memory`, or `reset_target`.
   * Never modify STM32 Option Bytes (`0x1FFFC000`) during V&V.
3. **OpenOCD Stage & Allowlist Compliance:**
   * Register/validate board config with `register_target_configuration` / `get_target_configuration`, then launch once via `start_openocd(board_name)`.
   * Use `execute_openocd_command("targets")` or `get_target_state()` (not allowlist-blocked `poll`).
   * Keep Configuration-stage commands out of Run-stage sessions.
4. **Conditional, Artifact-Derived GPIO & LED Verification:**
   * Before inspecting GPIO registers, derive the exact GPIO port, pin, clock-enable register/bit, and LED polarity (active-high vs. active-low) from the project's source/headers.
   * Check the configured GPIO's `MODER`, `OTYPER`, `PUPDR`, `OSPEEDR`, and `ODR`/`IDR` (interpreting active-low polarity accurately) and confirm physical LED behavior with the user.
5. **Fault & Disconnect Resilience:**
   * On `TARGET_COMMUNICATION_ERROR` or adapter disconnect, recover cleanly via `stop_openocd()` → reconnect hardware → `start_openocd(board_name)` → `detect_hardware()`.
   * Report only tool-verified outputs (tool name, arguments, return code, and raw hex/status values).

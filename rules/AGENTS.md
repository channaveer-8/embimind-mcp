# EmbiMind MCP Operating Rules

1. **Build preference**: Prefer having the user build firmware in their IDE (e.g., STM32CubeIDE, Keil). Only call `build_project(..., user_approved=true)` after explicit user approval.
2. **Bare-metal linking**: Never use `-Wl,--defsym,_init=0`; always link with a `.ld` linker script and startup `.s` file.
3. **Flashing safety gate**: Always run `flash_preflight` first to obtain an `approval_token`, then call `flash_and_verify(..., user_approved=true, approval_token=...)` or `flash_elf(..., user_approved=true, approval_token=...)` only after explicit user approval.
4. **Fast diagnostics**: Use `triage_cortex_m()` and `read_memory_batch()` for single-call target inspection and fault triage.
5. **Session recovery**: Call `get_session_state()` after context compaction or reconnect, and use `stop_all_sessions()` to clean up OpenOCD/GDB processes.

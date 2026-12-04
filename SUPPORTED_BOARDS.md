# Supported Boards, MCUs, and Debug Probes

EmbiMind MCP connects your AI assistant to the **ARM GNU Toolchain (`arm-none-eabi`)**, **OpenOCD (`0.12.0-7`)**, and **ARM GDB/MI2**.

---

## Tier 1 — Full End-to-End Support *(Verified + Hardware Safety Profiles)*

These targets include built-in Flash/RAM/sector memory maps for **`flash_preflight`**, **`flash_and_verify`**, **`write_memory`**, **`get_memory_map`**, and **`detect_hardware`**:

| Board / Target | MCU | Architecture | Default Debug Probe | Transport |
| :--- | :--- | :--- | :--- | :--- |
| `stm32f4discovery` / `stm32f411_test` | `STM32F411VETx` | ARM Cortex-M4 | ST-Link V2 (`interface/stlink.cfg`) | SWD |
| `STM32F411RE` (e.g. NUCLEO-F411RE) | `STM32F411RE` | ARM Cortex-M4 | ST-Link V2 (`interface/stlink.cfg`) | SWD |

---

## Tier 2 — Build, OpenOCD & GDB/MI2 Debugging *(333 Bundled Targets)*

Any OpenOCD-supported ARM Cortex-M target below can be registered for **compilation, ELF inspection, OpenOCD connection, GDB/MI2 debugging, breakpoints, memory reads, and `triage_cortex_m()`** using `register_target_configuration`:

| Vendor / Family | Bundled OpenOCD Target Configs |
| :--- | :--- |
| **STMicroelectronics (STM32)** | `stm32c0x`, `stm32f0x`, `stm32f1x`, `stm32f2x`, `stm32f3x`, `stm32f4x`, `stm32f7x`, `stm32g0x`, `stm32g4x`, `stm32h7x`, `stm32l0`, `stm32l1`, `stm32l4x`, `stm32l5x`, `stm32u0x`, `stm32u3x`, `stm32u5x`, `stm32wbx`, `stm32wlx` |
| **Raspberry Pi** | `rp2040.cfg`, `rp2350.cfg` |
| **Nordic Semiconductor** | `nrf51.cfg`, `nrf52.cfg`, `nrf53.cfg`, `nrf91.cfg` |
| **Microchip / Atmel (SAM)** | `at91samdXX.cfg`, `at91sam3*`, `at91sam4*`, `at91sam7*`, `at91sam9*`, `at91samg5x.cfg` |
| **Texas Instruments** | `ti_mspm0.cfg`, `ti_msp432.cfg`, `ti_cc13x0/2`, `ti_cc26x0/2`, `ti_cc32xx`, `ti_tms570*` |
| **NXP (LPC Series)** | `lpc8xx`, `lpc11xx`, `lpc13xx`, `lpc17xx`, `lpc40xx`, `lpc4350` |
| **Silicon Labs / GigaDevice** | `efm32.cfg`, `gd32e23x.cfg` |

> **Note on Tier 2 Flashing**: `flash_preflight` and `flash_and_verify` currently require a memory-map profile in `hardware_profiles.py` (Tier 1). For Tier 2 boards, you can still inspect ELFs, debug via GDB/OpenOCD, or request a new hardware profile via GitHub Issues.

---

## Supported Debug Probes (`interface/*.cfg`)

| Probe | OpenOCD Interface Config |
| :--- | :--- |
| **ST-Link V1 / V2 / V2-1 / V3** | `interface/stlink.cfg` (or `stlink-dap.cfg`, `stlink-v2.cfg`, `stlink-v2-1.cfg`) |
| **CMSIS-DAP** *(MCU-Link, DAPLink, RPi Debug Probe)* | `interface/cmsis-dap.cfg` |
| **SEGGER J-Link** | `interface/jlink.cfg` |
| **TI XDS110 / ICDI** | `interface/xds110.cfg`, `interface/ti-icdi.cfg` |
| **Keil ULINK / Nuvoton Nu-Link / KitProg** | `interface/ulink.cfg`, `interface/nulink.cfg`, `interface/kitprog.cfg` |
| **FTDI / Generic JTAG-SWD** | `interface/ftdi/*`, `interface/ft232r.cfg`, `interface/buspirate.cfg` |

---

## How to Register a New Board

Your AI assistant can discover and register any bundled board automatically:

1. **Search configs**: `search_openocd_configs("stm32f4")` or `search_openocd_configs("cmsis-dap")`
2. **Register board**:
   ```text
   register_target_configuration(
     board_name="my_board",
     debugger="ST-Link V2",
     interface_config="interface/stlink.cfg",
     target_config="target/stm32f4x.cfg",
     transport="swd"
   )
   ```
3. **Connect**: `start_openocd(board_name="my_board")` -> `start_gdb()` -> `connect_gdb()`

---

## Current Limitations

- **Newer MCUs not in OpenOCD 0.12.0-7** (such as NXP MCX A/N series) do not have bundled target `.cfg` scripts yet; ARM GCC compilation and ELF inspection still work, while OpenOCD flashing/debugging requires a target `.cfg` supported by OpenOCD `0.12.0-7`.
- **Want your board added to Tier 1?** Open an issue at [github.com/channaveer-8/embimind-mcp/issues](https://github.com/channaveer-8/embimind-mcp/issues) with your MCU part number and reference manual flash sector layout.

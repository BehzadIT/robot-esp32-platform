# ESP32 Platform Documentation

This directory contains ESP32-specific implementation documentation for the
robot platform firmware.

Use the parent `../docs` directory only when this repo is checked out inside the
`ai-robot` workspace. The ESP32 repo remains usable as an independent Git
repository.

## Documents
- `development-workflow.md`: runtime selection, deployment, USB diagnostics and task-based development guidance.
- `platform-overview.md`: repo identity and current ESP32 role.
- `telemetry-bridge.md`: UART-to-WebSocket bridge behavior and diagnostics.
- `code-documentation.md`: how to document ESP32 C transport code, boundaries,
  and robotics-specific assumptions.

## Agent Verification Adapter

`python3 tools/robot_adapter.py doctor --json` discovers ESP-IDF and host tools
without opening a serial port. `verify esp32-default --json` delegates the
tracked build to ESP-IDF. Flash, monitor, WebSocket, and backpressure scenarios
are separately gated and do not grant control authority to the ESP32.

## Parent Context

When integrated, follow `../../AGENTS.md` for task-dependent shared references.
Load protocol, wiring and hardware records when the task depends on them rather
than rereading the entire parent documentation set for every local change.

## Supported ESP-IDF Toolchain

ESP-IDF **6.1.1** is the sole supported SDK for classic `esp32`.
The adapter honors an explicit `IDF_PATH` without fallback. Otherwise it reads
EIM registry format 3.0 at `~/.espressif/tools/eim_idf.json`, selects the finished
`idfSelectedId` installation, and uses its `activationScript`. An invalid or
unsupported selection blocks execution. Doctor reports `idf.py --version`
from the activated environment; a configured version is not runtime evidence.

Declare split driver components at each direct consumer (`esp_driver_uart`,
`esp_driver_gpio`); transitive dependencies can hide missing declarations.
BTstack excludes its unused ES8388 codec when audio is disabled. Optional audio
uses `esp_driver_i2s` and the still-legacy I2C API supplied by `driver` in IDF 6.
The robot configuration keeps audio disabled; optional audio is not qualified.

Use `python3 -m unittest discover -s tests -v` for adapter and migration checks.
A clean build qualifies host compilation only. The bounded gateway device
checks pass in parent EV-2026-006. The owner rescaled US-006 to the completed
migration and gateway correction; extended isolated qualification and legacy
SDK cleanup are explicitly deferred, not passed.

The regenerated configuration retains `CONFIG_IDF_INIT_VERSION="5.5.0"` as
historical provenance: IDF defines it as the version used at first generation,
not the active toolchain. The file header, generated lock, and actual activated
version identify 6.1.1. IDF 6 raises `LWIP_DHCP_OPTIONS_LEN` from 68 to its new
minimum 69. Initial Wi-Fi connection and bounded gateway lifecycle checks
passed; outage/recovery and extended network qualification remain deferred.

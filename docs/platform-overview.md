# Platform Overview

## Purpose
Describe the repo identity and the current implemented ESP32 role.

## Repo identity
This repo is the robot ESP32 platform firmware workspace. The repo name is intentionally broader than the currently implemented capability so future ESP32 features can be added without renaming the project again.

## Build identity
The current ESP-IDF project builds as `robot_esp32_platform`. Keep that build
identity stable while the gateway capability is added incrementally to the
existing platform runtime.

Use `robot_esp32_gateway` as the target role name in shared planning docs for
the clean-start architecture. Rename or split the ESP-IDF project only when the
gateway runtime needs a distinct app artifact and the current bridge workflow
has an intentional migration path.

## Current implemented capability
The currently implemented runtime capabilities are:
- Pico UART logs enter on ESP32 UART2.
- The ESP32 forwards lines to WebSocket clients on `/ws/logs`,
  with shared four-client capacity and bounded best-effort delivery.
  See [gateway log delivery](../components/network/README.md) for limits and
  qualification requirements.
- The current WebSocket server supports multiple connected clients.
- Bluepad32 receives controller input over Bluetooth, normalizes the snapshot,
  and forwards it to the Pico over the dedicated controller UART.
- The controller UART transport sends frames on input change and also sends a
  heartbeat copy of the latest snapshot at least every `100 ms` even when
  input is steady, so Pico-side freshness logic can distinguish `same state`
  from `no packet`.

## Target gateway capability
The next clean-start system architecture expands this repo from telemetry bridge
to robot wireless gateway:
- serve robot WebSocket endpoints from the ESP32 instead of requiring Pico
  Wi-Fi/CYW43 for the main C++ control firmware;
- use `/ws/logs` as the sole log route;
- add structured stats and diagnostics endpoints for Android and Linux clients;
- optionally receive Android operator-intent commands and forward bounded DTOs
  to the Pico over UART;
- keep command/control traffic independent from best-effort log broadcasting.

Prefer one ESP32 HTTP/WebSocket server with multiple routes such as `/ws/logs`,
`/ws/stats`, and later `/ws/control`, rather than multiple independent servers.

## Ownership boundary
- Pico owns drivetrain control, safety behavior, and time-sensitive logic.
- ESP32 owns telemetry transport, controller-input transport, robot wireless
  gateway support, and bounded command transport when enabled.
- Future ESP32 features must preserve this boundary unless the canonical architecture docs are intentionally changed.

## Observed integration state — 2026-11-30

The gateway runs ESP-IDF 6.1.1 with verified readiness, concurrent clients,
disconnect/reconnect and capacity rejection. The connected Pico identifies as
`robot_pico_control_no_wifi`, a USB-heartbeat skeleton with no UART/control
integration. The capabilities listed above describe ESP32 implementation, not
a qualified end-to-end controller or live Pico log path for this combination.

## US-008 qualification — 2026-12-02

Seventeen host tests and IDF6.1.1 builds pass. Device normal300/300,
twenty reconnects, four-client admission/fifth503 and the60-second1000Hz flood
pass. Flood pool peaks at8, slow-session failure is isolated, healthy delivery
maximum gap92.73ms, final slots/clients0. Callback maximum11173us is diagnostic,
not a command/safety deadline. Parent evidence EV-2026-008 retains exact image,
config/source identities and failed attempts. Ordinary injection is disabled;
no live Pico UART, motor or extended stability qualification is claimed.

# ESP32 Telemetry Bridge

## Purpose
Describe the ESP32 subsystem as currently implemented and constrain its future role.

## Current status
- `Implemented`: station-mode Wi-Fi client with reconnecting WebSocket bridge and minimal health endpoint.
- `Implemented`: multiple clients supported in the current implementation.
- `Implemented`: connect-time ready banner plus JSON status for bench clients.
- `Current state`: bounded RAM backlog remains in memory for bridge diagnostics, but connect-time replay is not implemented.
- `Design decision`: ESP32 remains passive and must not take over control duties.
- Controller connectivity/normalization and dedicated UART snapshot transport
  are also implemented; Pico retains mapping, admission and motor authority.
- The connected Pico observed on 2026-11-30 runs a USB-only C++ skeleton. Gateway
  readiness/client lifecycle is verified; live Pico forwarding and controller
  integration with that skeleton remain unqualified.

## Implemented behavior
- Connects to Wi-Fi using configured SSID/password.
- Configures UART2 at `115200`.
- Reads UART through the ESP-IDF UART event queue and assembles line-oriented text frames.
- Stores a bounded in-memory backlog of recent lines and important bridge warnings.
- Broadcasts live lines to WebSocket clients on `/ws`.
- On new WebSocket connection, sends a text readiness line and a JSON readiness packet before joining the live stream.
- Exposes `GET /healthz` with bridge readiness and telemetry counters.
- Emits bridge-generated warning/status lines only for important transitions such as UART detected, UART idle, truncation, drops, and UART driver fault events.

## Boundaries
- No motor control.
- No control-loop timing.
- No robot safety logic.
- No command arbitration.

## Bench use
PC-side log viewing is intended through a WebSocket client such as `websocat`.
- Default live view: `websocat ws://<bridge-ip>/ws`

## Sources
- Code: [telemetry_bridge.c](../components/telemetry_bridge/telemetry_bridge.c)

## ESP-IDF 6 WebSocket lifecycle

IDF 6 completes WebSocket upgrades without invoking the ordinary URI handler.
The bridge therefore checks its four-client capacity in the pre-handshake
callback and sends the unchanged readiness text/JSON and registers the client
in the post-handshake callback. Both run on the HTTP-server task; no delayed
handshake timer is required. Failed readiness sends leave the client
unregistered and the server closes the failed session. The custom close
callback removes the client and closes its underlying socket, as required by
the SDK when an application supplies that callback.

Host callback checks stub the SDK calls and cannot establish network behavior.
Device verification must observe readiness on simultaneous clients, correct
health counts, rejection at capacity, and successful disconnect/reconnect.

Run the receive-only device probe with no other WebSocket clients attached:

```sh
python3 tools/ws_lifecycle_probe.py --host <bridge-ip> --output <capture.json>
```

It checks both readiness frames, two clients, disconnect isolation via health
counts, ten reconnect cycles, the four-client limit and fifth-client rejection.
It sends no application frames and does not qualify Pico forwarding. The
structured adapter's older `ESP32-WS-001` entry remains a placeholder; this probe
is run directly for the bounded gateway correction.

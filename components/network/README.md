# Gateway log delivery

One HTTPD server exposes `/ws/logs` as the sole log route. The former `/ws`
route is removed. Readiness text then JSON precede live text logs; readiness
`ws_path` is `/ws/logs`. There is no replay. `/healthz` stays HTTP. Four
registered clients are supported; a fifth is rejected before upgrade without
LRU eviction. Readiness failure never registers a client.

`include/bridge_network_config.h` owns compile-time capacities and cadence with
units in names. A startup-allocated eight-slot pool has one shared payload per
broadcast and a build-time 6144-byte payload/metadata ceiling. Startup allocation
avoids exhausting classic ESP32 static DRAM; no incoming line allocates memory.
Admission is zero-wait, dropping new lines on saturation/contention. One finite
10ms dispatcher retries notification; one HTTPD callback attempts at most one recipient. A pool slot retains its
recipient cursor across callbacks and releases once all recipients are handled;
this avoids accumulating several lwIP IPC scheduling delays in one callback. Slots remain owned until callback completion or server
shutdown joins HTTPD and discards pending work. Connection generations and server
epochs prevent queued logs reaching reused descriptors. Registry locks are never
held across socket I/O.

Readiness and live text frames use a bounded RFC6455 encoder that coalesces
header and payload into one nonblocking socket attempt (up to 515 stack bytes,
511-byte payload plus four-byte header). This avoids the separate tiny SDK
header send that consumed scarce lwIP segments and produced observed EAGAIN
before readiness. No retries or per-frame allocation are introduced.
WebSocket-only send overrides still cover SDK-generated control frames. A zero/short/failed write fails the frame and closes that session;
retrying could corrupt framing. Other HTTP sessions retain their SDK sender.
Nonblocking HTTPD queue-work configuration is required. Separate routes do not
provide timing isolation: actual callback, health and healthy-client timings
require finite device qualification.

SDK `httpd_ws_send_frame_async` logs failed sends synchronously at warning level
(IDF 6.1.1 `httpd_ws.c`). Expected slow-client failures are recorded in health
counters instead; the gateway sets that SDK tag to error level to avoid console
output in the callback. Failed close notifications likewise increment a counter.
This removes a known blocking diagnostic path, but does not establish that the
observed 10184us overrun was caused solely by logging: lwIP IPC and task
preemption remain possible. `log_send_max_us`, `log_cleanup_max_us`, and
`log_close_notify_errors` support subsequent device analysis. Callback elapsed time is retained as diagnostic evidence; the owner removed
the unsupported 10ms pass/fail cutoff on 2026-12-02.

Health adds `ws_log_clients` (equal to total `ws_clients`), `log_drops`, `log_send_errors`,
`log_slots`, `log_slots_peak`, and `log_callback_max_us`. Readiness status semantics are preserved with the new route path. The health buffer is separately sized for additive
fields. Configuration changes affecting qualified limits require new evidence.

## Finite fixture and probes

Ordinary builds set Kconfig `BRIDGE_LOG_TEST_HZ=0`. A dedicated test sdkconfig
can set HZ=10, LINES=300 for normal load, HZ=1000, LINES=60000 for flood.
The fixture waits for two registered clients then the configured startup delay
(default 2000ms), emits 384-byte numbered `[bridge][US-008-test]` lines through
the production broadcaster and terminates. These are ESP32 test lines, never
Pico evidence. Use a longer finite 10Hz fixture for reconnect/capacity probes.
All fixture rates use a periodic `esp_timer` callback, including 1000Hz flood,
on the same production FreeRTOS tick configuration. One callback produces one
bounded line via zero-wait admission; missed periodic events use the timer
service catch-up behavior for a finite total callback count. After the finite line count, the timer stops and notifies the
setup task to delete its handle and itself. One completion console record
retains the actual line count and elapsed microseconds; capture that record
with fixture evidence to check the requested 60-second flood duration. Startup still waits for two clients
and the configured delay. Requested microsecond cadence is not proof of actual
load; retain observed line sequences/timestamps and finite elapsed time.
`BRIDGE_LOG_TEST_FAIL_SEND_AT` can fail exactly one socket attempt (default zero
disables it), via the production seam. Select an attempt beyond readiness; an
even attempt number targets the second recipient with two connected clients.
This is labeled fault-fixture evidence, not proof of physical socket saturation.

Run `tools/gateway_log_probe.py --host <ip> --scenario
normal|reconnect|capacity|backpressure --output <new.json>` with the matching
identified fixture image and an otherwise idle gateway. Retain sdkconfig,
source identities, image hashes and raw JSON. Failure/inconclusive reports are
not qualification. No UART changes, command forwarding or motor output is
introduced. Root owns device setup, deployment and acceptance disposition.

## Admission and socket diagnostics

The dispatcher holds a separate lifecycle mutex while queueing HTTPD work;
registry snapshots are unlocked before SDK control-socket I/O. Shutdown obtains
that lifecycle mutex before withdrawing/joining HTTPD, preserving handle validity.
Health formatting and diagnostic status publication also run outside the registry
lock. Producers copy premeasured payload bytes under the short zero-wait lock.
These changes remove identified contention paths, without assuming that all
preemption or lwIP IPC waits disappear.

WebSocket sockets retain configurable TCP_NODELAY for immediate delivery of
complete coalesced frames. The earlier hypothesis that NODELAY alone would
resolve SDK header/payload behavior was not established: subsequent readiness
failed with errno11 (EAGAIN). Coalescing reduces text socket calls from two to
one per recipient; its qualification is retained in EV-2026-008. One send attempt and close-on-incomplete-frame policy remain.
Health records `log_send_short`, `log_send_zero`, `log_send_negative` and last
`log_send_errno` to distinguish partial writes from real socket failures. These
are diagnostic fixes; EV-2026-008 establishes the scoped normal-load
reliability and health/healthy-reader responsiveness.

Health also reports 8-bit-capable heap free/minimum-free/largest-free bytes and
HTTPD task minimum remaining stack bytes (`uxTaskGetStackHighWaterMark`, IDF
reports bytes). These observations help distinguish heap fragmentation/pressure
from per-socket TCP buffers when lwIP maps temporary ERR_MEM to nonblocking
EAGAIN. They do not identify the cause alone. The health buffer is 1536 bytes to
retain the full additive schema at maximum counter widths; host regression
parses both UART-age branches with these diagnostics present.

## Classic ESP32 memory budget

Bench health showed only 8948 free heap bytes (5412 minimum, largest 7936), with
356 bytes of HTTPD stack margin. The old diagnostics array retained 96x385 bytes
of line payload without any read/replay API. It is removed together with its
write-only history counters/API; UART error/drop/truncation/freshness counters
remain. No user-accessible history capability is removed: log delivery has
always been live-only. The upstream 32x385-byte line queue is unchanged.

The released static RAM restores allocator margin for WiFi/TCP/BT and gateway
clients. HTTPD stack is explicitly configured to 6144 bytes in
`bridge_network_config.h` for health/readiness/frame encoding. Fresh heap and
stack readings, four-client delivery and flood tests remain the evidence for
these resource changes; host compilation alone does not establish reliability.

## US-008 qualification — 2026-12-02

Seventeen host tests and IDF6.1.1 builds pass. Device normal300/300,
twenty reconnects, four-client admission/fifth503 and the60-second1000Hz flood
pass. Flood pool peaks at8, slow-session failure is isolated, healthy delivery
maximum gap92.73ms, final slots/clients0. Callback maximum11173us is diagnostic,
not a command/safety deadline. Parent evidence EV-2026-008 retains exact image,
config/source identities and failed attempts. Ordinary injection is disabled;
no live Pico UART, motor or extended stability qualification is claimed.

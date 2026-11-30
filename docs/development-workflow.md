# ESP32 Development And USB Diagnostics

Use `tools/robot_adapter.py doctor --json` for toolchain discovery without opening
a serial port. ESP-IDF remains authoritative for builds and device operations.

## Diagnostic Sequence

Use stable USB identity/aliases, then resolve the current device node and inspect
port holders. Do not infer firmware or physical board variant from tty numbering.
A restricted process may not see host devices; absence in that process is not
proof of a disconnected board. Request host-level read-only discovery through
the available execution environment when needed; scripts do not elevate themselves.

Check deployed application identity and startup before investigating transport
or full integration. Treat a banner as application identity, not proof of an
exact binary. Keep raw capture in the task's disposable workspace and report
bounded summaries without credentials. Preserve useful physical observations
through the shared append-only evidence procedure.

An occupied port is a blocker for attachment/flashing. Report its holder and
ask the owner to disconnect the monitor; do not kill an editor. Silence does
not authorize reset, REPL injection, baud changes, target replacement or upload.
Follow the shared authorization/physical contract before disruptive operations.

## Serial Profile

Use 115200 baud with DTR and RTS configured explicitly before opening the port;
the bounded diagnostic profile deasserts both. This requests line state but does
not guarantee reset-free attachment. USB serial drivers may transition lines
on open, and board circuitry may connect them to GPIO0/EN. Coordinate any
possible reset with the current physical setup and operation authority.

Do not hold BOOT for ordinary USB discovery or console attachment. Bootloader
entry belongs to an explicitly selected flash/recovery operation. Discover the
current gateway IP from startup/network observations rather than treating an old
address as permanent. Test readiness and health independently of upstream UART
traffic before diagnosing UART or controller integration.

Primary references: [Espressif boot mode/reset wiring](https://docs.espressif.com/projects/esptool/en/latest/esp32/advanced-topics/boot-mode-selection.html),
[pySerial open/DTR/RTS behavior](https://pyserial.readthedocs.io/en/stable/pyserial_api.html).

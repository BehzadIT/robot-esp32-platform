# ESP32 Agent Guide

## Ownership

ESP32 owns gateway connectivity, controller normalization/transport, telemetry,
diagnostics and platform support. Pico owns command admission, motor outputs,
freshness and safety. Preserve that boundary unless shared architecture is
intentionally changed. This is an independent Git repository and release cycle.

## Start And Navigate

- Read `docs/README.md` and the nearest instructions for the paths being edited.
- In the integrated workspace, use parent `../AGENTS.md` for shared navigation
  and `../docs/operations/human-agent-working-contract.md` for authorization,
  physical setup, owner questions and proportional communication.
- Read `docs/platform-overview.md` for runtime ownership; load transport,
  protocol, wiring and known-issue references only when the task depends on them.
- Read `docs/code-documentation.md` before source edits and
  `docs/development-workflow.md` before device diagnostics.
- In a standalone clone, use local docs and state when missing parent context
  prevents a specific decision; do not assume unavailable shared requirements.

## Execution

- Briefly state the preserved boundary and decision-relevant implementation
  reason before non-trivial edits. Scale detail to risk; no repeated ceremony
  for routine steps within the same authorized task.
- Use `tools/robot_adapter.py` for structured discovery/verification and ESP-IDF
  as the authoritative build/device tool. Repository code does not establish
  which firmware is running on a connected board.
- Prefer explicit connection lifecycle, recoverable protocol handling and
  bounded diagnostics; telemetry backpressure must not acquire control authority.
- Explain non-obvious lifecycle, timing and fault assumptions in code; avoid
  comments that merely repeat statements.
- Update owning docs with behavior changes, preserving uncertainty about
  unverified hardware. Shared protocol/wiring/ownership changes require shared
  documentation in the same change.
- Preserve unrelated work. Commit platform changes here; update the parent
  pointer only when recording an integrated snapshot. Follow the parent
  contract for evidence depth and final verification when available.

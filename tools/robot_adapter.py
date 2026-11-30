#!/usr/bin/env python3
"""US-003 adapter for the ESP32 wireless gateway platform."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = [
    {"id": "esp32-default", "description": "build the tracked ESP-IDF target", "gate": 0, "level": "compile"},
    {"id": "esp32-device", "description": "flash and monitor one identified ESP32", "gate": 1, "level": "device"},
    {"id": "ESP32-WS-001", "description": "two-client WebSocket disconnect isolation", "gate": 1, "level": "device"},
    {"id": "BACKPRESSURE-001", "description": "log backpressure while command freshness continues", "gate": 2, "level": "hil"},
]


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def base(command: str, level: str = "static") -> dict[str, Any]:
    stamp = now()
    return {"schema_version": 1, "command": command, "scenario": None, "scenario_version": None, "started_at": stamp, "finished_at": stamp, "outcome": "pass", "verification_level": level, "physical_stage": None, "environment": {}, "repositories": [], "devices": [], "checks": [], "artifacts": [], "approvals": [], "evidence_id": None, "safe_next_action": None}


def item(check_id: str, outcome: str, expected: str, observed: str, duration: int = 0, category: str | None = None, code: int | None = None, command: list[str] | None = None) -> dict[str, Any]:
    return {"id": check_id, "outcome": outcome, "expected_signal": expected, "observed": observed[-4000:], "duration_ms": duration, "failure_category": category, "exit_code": code, "command": command}


def finish(value: dict[str, Any]) -> dict[str, Any]:
    order = {"pass": 0, "skipped": 1, "inconclusive": 2, "blocked": 3, "fail": 4}
    value["outcome"] = max((entry["outcome"] for entry in value["checks"]), key=order.get) if value["checks"] else "inconclusive"
    value["finished_at"] = now()
    return value


def repo() -> dict[str, Any]:
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, capture_output=True, check=False).stdout.strip()
    dirty = bool(subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, text=True, capture_output=True, check=False).stdout.strip())
    return {"name": "esp32", "sha": sha, "dirty": dirty}


SUPPORTED_IDF = "6.1.1"


def idf_selection(environ=None, registry=None) -> tuple[Path, Path]:
    """Explicit SDK overrides fail closed; otherwise use EIM's finished selection."""
    env = os.environ if environ is None else environ
    if "IDF_PATH" in env:
        if not env["IDF_PATH"]:
            raise ValueError("IDF_PATH is empty")
        root = Path(env["IDF_PATH"])
        activation = root / "export.sh"
    else:
        registry = registry or Path.home() / ".espressif/tools/eim_idf.json"
        try:
            data = json.loads(Path(registry).read_text(encoding="utf-8"))
            if data.get("version") != "3.0":
                raise ValueError("Unsupported EIM registry format")
            selected = data.get("idfSelectedId")
            entries = [entry for entry in data["idfInstalled"] if selected and entry["id"] == selected]
            if len(entries) != 1 or entries[0].get("status") != "finished":
                raise ValueError("EIM must select exactly one finished installation")
            entry = entries[0]
            if entry["name"] != "v" + SUPPORTED_IDF:
                raise ValueError("EIM must select v" + SUPPORTED_IDF)
            root, activation = Path(entry["path"]), Path(entry["activationScript"])
        except (OSError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f"Cannot resolve selected EIM installation: {exc}") from exc
    if not (root / "tools/idf.py").is_file() or not activation.is_file():
        raise ValueError("Selected ESP-IDF SDK or activation script is missing")
    return root, activation


def idf_root() -> Path | None:
    try:
        return idf_selection()[0]
    except ValueError:
        return None


def idf_version(output: str) -> str | None:
    match = re.search(r"^ESP-IDF v(\S+)\s*$", output, re.MULTILINE)
    return match.group(1) if match else None


def idf_run(arguments: list[str], timeout: int = 1800) -> tuple[subprocess.CompletedProcess[str], int]:
    try:
        root, activation = idf_selection()
    except ValueError as exc:
        return subprocess.CompletedProcess(arguments, 127, "", str(exc)), 0
    # Check the activated SDK before invoking any build or device operation.
    prefix = f"source {shlex.quote(str(activation))} >/dev/null && "
    version_command = prefix + "idf.py --version"
    started = time.monotonic()
    try:
        probe = subprocess.run(["bash", "-lc", version_command], cwd=ROOT,
                               text=True, capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(arguments, 127, "", f"SDK activation failed: {exc}"), int((time.monotonic() - started) * 1000)
    if probe.returncode or idf_version(probe.stdout) != SUPPORTED_IDF:
        return subprocess.CompletedProcess(arguments, 127, probe.stdout,
            probe.stderr + "\nRequire activated ESP-IDF " + SUPPORTED_IDF), 0
    if arguments == ["--version"]:
        return probe, 0
    command = prefix + "idf.py " + " ".join(shlex.quote(arg) for arg in arguments)
    env = dict(os.environ)
    env.setdefault("XDG_CACHE_HOME", "/tmp/ai-robot-esp32-cache")
    started = time.monotonic()
    try:
        completed = subprocess.run(["bash", "-lc", command], cwd=ROOT, env=env, text=True, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        # TimeoutExpired can contain bytes even with text=True.
        stdout = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout or ""
        stderr = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else exc.stderr or "timeout"
        completed = subprocess.CompletedProcess(arguments, 124, stdout, stderr)
    except OSError as exc:
        completed = subprocess.CompletedProcess(arguments, 127, "", str(exc))
    return completed, int((time.monotonic() - started) * 1000)


def describe() -> dict[str, Any]:
    value = base("esp32 adapter describe")
    value["environment"] = {"adapter_protocol": 1, "platform": "esp32", "scenarios": SCENARIOS}
    value["checks"].append(item("esp32.adapter", "pass", "adapter protocol 1", "adapter protocol 1"))
    return finish(value)


def doctor() -> dict[str, Any]:
    value = base("esp32 doctor")
    value["repositories"] = [repo()]
    for name in ("cmake", "ninja"):
        path = shutil.which(name)
        value["checks"].append(item(f"esp32.tool.{name}", "pass" if path else "blocked", f"{name} available", path or "not found", category=None if path else "missing_tool"))
    root = idf_root()
    value["checks"].append(item("esp32.idf", "pass" if root else "blocked", "selected ESP-IDF SDK and activation script", str(root) if root else "not found", category=None if root else "environment_missing"))
    version = None
    if not root:
        try:
            idf_selection()
        except ValueError as exc:
            value["checks"][-1]["observed"] = str(exc)
    if root:
        completed, duration = idf_run(["--version"], 60)
        version = idf_version(completed.stdout)
        active = completed.returncode == 0 and version == SUPPORTED_IDF
        value["checks"].append(item("esp32.idf.environment", "pass" if active else "blocked", "activatable ESP-IDF Python environment", (completed.stdout + "\n" + completed.stderr).strip(), duration, None if active else "environment_missing", completed.returncode))
        if not active:
            value["safe_next_action"] = "Install or repair the ESP-IDF 6.1.1 Python environment, then rerun doctor."
    value["environment"] = {"platform": "esp32", "target": "esp32", "idf_installation": bool(root), "software_tools": [{"name": "esp-idf", "version": version, "source": "activated SDK"}], "read_only": True}
    if not root:
        value["safe_next_action"] = "Select a finished ESP-IDF 6.1.1 installation in EIM or repair IDF_PATH, then rerun doctor."
    return finish(value)


def verify(scenario: str, device_json: str | None) -> dict[str, Any]:
    level = next((entry["level"] for entry in SCENARIOS if entry["id"] == scenario), "device")
    value = base(f"esp32 verify {scenario}", level)
    value["scenario"] = scenario
    value["scenario_version"] = 1
    value["repositories"] = [repo()]
    value["environment"] = {"platform": "esp32", "target": "esp32", "software_tools": [{"name": "esp-idf", "version": None, "source": "activated SDK"}]}
    if scenario in {"ESP32-WS-001", "BACKPRESSURE-001"}:
        value["checks"].append(item(f"esp32.scenario.{scenario.lower()}", "blocked", "instrumented scenario assertions", "runtime endpoint/fixture and identified devices are not yet available", category="human_action_required"))
        value["safe_next_action"] = "Connect and alias the gateway, then add the declared runtime probe fixture."
        return finish(value)
    arguments = ["build"] if scenario == "esp32-default" else ["flash", "monitor"]
    if scenario != "esp32-default":
        if not device_json:
            value["checks"].append(item("esp32.device", "blocked", "resolved serial device", "device metadata was not supplied", category="device_absent"))
            return finish(value)
        device_data = json.loads(Path(device_json).read_text(encoding="utf-8"))
        arguments = ["-p", device_data["observed"]["port"], *arguments]
    probe, _ = idf_run(["--version"], 60)
    value["environment"]["software_tools"][0]["version"] = idf_version(probe.stdout)
    completed, duration = idf_run(arguments) if probe.returncode == 0 else (probe, 0)
    outcome = "pass" if completed.returncode == 0 else "fail" if completed.returncode not in {127} else "blocked"
    category = None if outcome == "pass" else "environment_missing" if outcome == "blocked" else "flash_failed" if scenario == "esp32-device" else "build_failed"
    value["checks"].append(item(f"esp32.idf.{scenario}", outcome, f"idf.py {' '.join(arguments)} succeeds", (completed.stdout + "\n" + completed.stderr).strip(), duration, category, completed.returncode, ["idf.py", *arguments]))
    if outcome == "blocked":
        value["safe_next_action"] = "Install or repair the ESP-IDF 6.1.1 Python environment, then rerun this scenario."
    return finish(value)


def monitor(device_json: str, duration: float, output: str) -> dict[str, Any]:
    value = base("esp32 monitor", "device")
    value['environment'] = {'read_only': False, 'console_attachment_may_reset': True,
                            'baud': 115200, 'dtr': False, 'rts': False}
    try:
        sys.path.insert(0, str(ROOT.parent / 'tools'))
        from robotlib.core import capture_serial
        device = json.loads(Path(device_json).read_text(encoding='utf-8'))
        capture = capture_serial(device['observed']['port'], duration, Path(output),
                                 dtr=False, rts=False)
        value['artifacts'].append({'path': capture['path'], 'kind': 'local-serial-capture'})
        value['environment']['capture'] = capture
        value['checks'].append(item('esp32.console', 'pass' if capture['bytes'] else 'inconclusive',
                                    'bounded USB console observation',
                                    f"Received {capture['bytes']} bytes; silence does not establish firmware failure."))
    except (OSError, ValueError, ImportError) as exc:
        value['checks'].append(item('esp32.console', 'blocked', 'available console and output file',
                                    str(exc), category='environment_missing'))
    return finish(value)


def main() -> int:
    as_json = "--json" in sys.argv
    argv = [arg for arg in sys.argv[1:] if arg != "--json"]
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("describe")
    sub.add_parser("doctor")
    sub.add_parser("inventory")
    verify_parser = sub.add_parser("verify")
    verify_parser.add_argument("scenario")
    verify_parser.add_argument("--device-json")
    monitor_parser = sub.add_parser('monitor')
    monitor_parser.add_argument('--device-json', required=True)
    monitor_parser.add_argument('--duration', type=float, default=10)
    monitor_parser.add_argument('--output', required=True)
    args = parser.parse_args(argv)
    value = monitor(args.device_json, args.duration, args.output) if args.command == 'monitor' else describe() if args.command == "describe" else doctor() if args.command in {"doctor", "inventory"} else verify(args.scenario, args.device_json)
    print(json.dumps(value, indent=2, sort_keys=True) if as_json else f"{value['command']}: {value['outcome']}")
    return 0 if value["outcome"] == "pass" else 20 if value["outcome"] == "blocked" else 10


if __name__ == "__main__":
    raise SystemExit(main())

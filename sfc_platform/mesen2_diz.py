"""Local Mesen2-Diz read-only-state capture with explicitly gated controller replay.

The runner talks to an already-open Mesen2-Diz instance. It never loads a ROM,
writes emulated memory, edits CPU registers, applies cheats, or saves SRAM.
Controller replay is opt-in and may change in-game state; use isolated save data.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


READ_ONLY_COMMANDS = {
    "getIpcInfo", "getStatus", "getRomInfo", "isPaused",
    "getCpuState", "getPpuState", "getBgState", "getDmaState",
    "getTimingInfo", "getVram", "getCgram", "getOam",
    "takeScreenshot", "pause", "resume",
}
INPUT_COMMANDS = {
    "setControllerInput", "clearControllerInput", "step", "waitForEvent",
}
BUTTONS = ("a", "b", "x", "y", "l", "r", "up", "down", "left", "right", "select", "start")


class MesenCaptureError(RuntimeError):
    """Raised when a Mesen2-Diz capture cannot be verified."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _success(response: Any, command: str) -> dict[str, Any]:
    if not isinstance(response, dict) or response.get("success") is not True:
        detail = response.get("error") if isinstance(response, dict) else repr(response)
        raise MesenCaptureError(f"Mesen2-Diz command {command} failed: {detail}")
    data = response.get("data", {})
    if not isinstance(data, dict):
        raise MesenCaptureError(f"Mesen2-Diz command {command} returned non-object data")
    return data


class Mesen2DizIPC:
    """Minimal line-delimited JSON transport with a strict command allowlist."""

    def __init__(self, pipe_name: str, timeout_seconds: float = 20.0):
        if not pipe_name or any(ch in pipe_name for ch in "\\r\\n"):
            raise ValueError("pipe_name must be a non-empty single-line value")
        self.pipe_name = pipe_name
        self.timeout_seconds = timeout_seconds
        self.stream = None
        self.sock = None
        self.pipe_path = None

    def connect(self) -> None:
        deadline = time.monotonic() + self.timeout_seconds
        last_error = "not attempted"
        if os.name == "nt":
            import ctypes
            import msvcrt
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateFileW.argtypes = [
                wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
            ]
            kernel32.CreateFileW.restype = wintypes.HANDLE
            path = r"\\.\pipe" + "\\" + self.pipe_name
            self.pipe_path = path
            while time.monotonic() < deadline:
                handle = kernel32.CreateFileW(
                    path, 0x80000000 | 0x40000000, 0, None, 3, 0, None
                )
                invalid = ctypes.c_void_p(-1).value
                if handle not in (None, invalid):
                    fd = msvcrt.open_osfhandle(int(handle), os.O_RDWR | os.O_BINARY)
                    self.stream = os.fdopen(fd, "r+b", buffering=0)
                    return
                last_error = f"Win32 error {ctypes.get_last_error()}"
                time.sleep(0.25)
        else:
            path = "/tmp/CoreFxPipe_" + self.pipe_name
            self.pipe_path = path
            while time.monotonic() < deadline:
                client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    client.connect(path)
                    self.sock = client
                    self.stream = client.makefile("rwb", buffering=0)
                    return
                except OSError as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                    client.close()
                    time.sleep(0.25)
        raise TimeoutError(
            f"Timed out connecting to Mesen2-Diz pipe {self.pipe_path}: {last_error}"
        )

    def command(self, name: str, **arguments: Any) -> dict[str, Any]:
        if name not in READ_ONLY_COMMANDS and name not in INPUT_COMMANDS:
            raise ValueError(f"Command is not permitted by the capture adapter: {name}")
        if self.stream is None:
            raise RuntimeError("Mesen2-Diz IPC is not connected")
        payload = json.dumps(
            {"command": name, **arguments}, separators=(",", ":")
        ).encode("utf-8") + b"\n"
        self.stream.write(payload)
        line = self.stream.readline()
        if not line:
            raise ConnectionError(f"Mesen2-Diz IPC closed during {name}")
        response = json.loads(line.decode("utf-8-sig"))
        if not isinstance(response, dict):
            raise ValueError(f"Unexpected IPC response for {name}")
        return response

    def close(self) -> None:
        if self.stream is not None:
            self.stream.close()
            self.stream = None
        if self.sock is not None:
            self.sock.close()
            self.sock = None


def _write_json(path: Path, value: Any) -> str:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return sha256_file(path)


def _button_payload(button_names: list[str]) -> dict[str, bool]:
    selected = {str(value).lower() for value in button_names}
    unknown = selected - set(BUTTONS)
    if unknown:
        raise MesenCaptureError("unknown SNES controller buttons: " + ", ".join(sorted(unknown)))
    return {button: button in selected for button in BUTTONS}


def _step_frames(client: Mesen2DizIPC, frames: int) -> None:
    for _ in range(frames):
        _success(
            client.command("step", cpuType="Snes", count=1, stepType="PpuFrame"),
            "step",
        )
        event = _success(
            client.command("waitForEvent", event="frameComplete", timeout=10000),
            "waitForEvent",
        )
        if event.get("timedOut") is True or event.get("triggered") is False:
            raise MesenCaptureError("timed out waiting for a completed PPU frame")


def _write_vram(data: dict[str, Any], path: Path) -> str:
    raw = data.get("bytes")
    if isinstance(raw, list) and len(raw) == 65536 and all(
        isinstance(value, int) and 0 <= value <= 255 for value in raw
    ):
        payload = bytes(raw)
    else:
        hex_value = data.get("hex")
        if not isinstance(hex_value, str):
            raise MesenCaptureError("Mesen2-Diz getVram returned neither 65536 bytes nor hex data")
        try:
            payload = bytes.fromhex(hex_value)
        except ValueError as exc:
            raise MesenCaptureError("Mesen2-Diz getVram returned invalid hex data") from exc
        if len(payload) != 65536:
            raise MesenCaptureError(
                f"Mesen2-Diz getVram returned {len(payload)} bytes; expected 65536"
            )
    path.write_bytes(payload)
    return sha256_file(path)


def capture_mesen2_diz(
    *,
    tested_rom_path: str | Path,
    source_rom_sha256: str,
    game_id: str,
    capture_id: str,
    scene_id: str,
    emulator_version: str,
    artifact_root: str | Path,
    pipe_name: str,
    route: dict[str, Any] | None = None,
    allow_controller_input: bool = False,
    settings_file: str | Path | None = None,
    transport: Mesen2DizIPC | None = None,
) -> dict[str, Any]:
    """Capture screenshot, VRAM, CPU/PPU state and timing from the loaded ROM."""
    rom_input = Path(tested_rom_path).expanduser()
    if rom_input.is_symlink():
        raise MesenCaptureError("tested ROM must not be a symbolic link")
    try:
        rom_path = rom_input.resolve(strict=True)
    except OSError as exc:
        raise MesenCaptureError(f"tested ROM does not exist: {rom_input}: {exc}") from exc
    if not rom_path.is_file():
        raise MesenCaptureError("tested ROM is not a regular file")
    if len(source_rom_sha256) != 64 or any(c not in "0123456789abcdef" for c in source_rom_sha256):
        raise MesenCaptureError("source_rom_sha256 must be a lowercase SHA-256")
    if not all(isinstance(value, str) and value.strip() for value in (game_id, capture_id, scene_id, emulator_version)):
        raise MesenCaptureError("game_id, capture_id, scene_id and emulator_version are required")

    root = Path(artifact_root).expanduser()
    if root.is_symlink():
        raise MesenCaptureError("artifact_root must not be a symbolic link")
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise MesenCaptureError("artifact_root must be a new or empty directory")
    root.mkdir(parents=True, exist_ok=True)
    tested_sha = sha256_file(rom_path)
    settings_sha = None
    if settings_file is not None:
        settings_input = Path(settings_file).expanduser()
        if settings_input.is_symlink():
            raise MesenCaptureError("settings file must not be a symbolic link")
        try:
            settings_path = settings_input.resolve(strict=True)
        except OSError as exc:
            raise MesenCaptureError(f"settings file does not exist: {settings_input}: {exc}") from exc
        if not settings_path.is_file():
            raise MesenCaptureError("settings file is not a regular file")
        settings_sha = sha256_file(settings_path)

    route_value = route or {"route_id": "current-state-snapshot", "events": []}
    if not isinstance(route_value, dict) or not isinstance(route_value.get("events", []), list):
        raise MesenCaptureError("route must contain an events array")
    route_record = {
        "route_id": route_value.get("route_id", "current-state-snapshot"),
        "initial_state": "current_state",
        "events": route_value.get("events", []),
    }
    cursor = 0
    for index, event in enumerate(route_record["events"]):
        if not isinstance(event, dict):
            raise MesenCaptureError(f"route event {index} must be an object")
        frame = event.get("frame")
        duration = event.get("duration_frames")
        names = event.get("buttons")
        if not isinstance(frame, int) or frame < cursor or frame < 0:
            raise MesenCaptureError(f"route event {index} is overlapping or out of order")
        if not isinstance(duration, int) or duration < 1 or not isinstance(names, list):
            raise MesenCaptureError(f"route event {index} has invalid duration/buttons")
        _button_payload(names)
        cursor = frame + duration
    if route_record["events"] and not allow_controller_input:
        raise MesenCaptureError(
            "controller route replay requires explicit allow_controller_input approval"
        )

    client = transport or Mesen2DizIPC(pipe_name)
    connected = False
    was_paused = True
    controller_may_be_held = False
    artifacts: list[dict[str, str]] = []
    try:
        client.connect()
        connected = True
        ipc_info = _success(client.command("getIpcInfo"), "getIpcInfo")
        status = _success(client.command("getStatus"), "getStatus")
        rom_info = _success(client.command("getRomInfo"), "getRomInfo")
        if status.get("romLoaded") is not True:
            raise MesenCaptureError("Mesen2-Diz has no ROM loaded")
        loaded_path = status.get("romPath") or rom_info.get("romPath")
        if not isinstance(loaded_path, str) or not loaded_path.strip():
            raise MesenCaptureError(
                "Mesen2-Diz did not report its loaded ROM path; refusing unverified capture"
            )
        loaded = Path(loaded_path).expanduser().resolve(strict=False)
        if os.path.normcase(str(loaded)) != os.path.normcase(str(rom_path)):
            raise MesenCaptureError(
                f"Mesen2-Diz loaded ROM path {loaded} does not match tested ROM {rom_path}"
            )
        pause_state = _success(client.command("isPaused"), "isPaused")
        was_paused = pause_state.get("paused") is True
        if not was_paused:
            _success(client.command("pause"), "pause")

        if route_record["events"]:
            controller_may_be_held = True
            _success(client.command("clearControllerInput", port=0), "clearControllerInput")
            frame_cursor = 0
            for event in route_record["events"]:
                gap = event["frame"] - frame_cursor
                if gap:
                    _step_frames(client, gap)
                controller_may_be_held = True
                _success(
                    client.command(
                        "setControllerInput",
                        port=0,
                        buttons=_button_payload(event["buttons"]),
                    ),
                    "setControllerInput",
                )
                _step_frames(client, event["duration_frames"])
                _success(client.command("clearControllerInput", port=0), "clearControllerInput")
                controller_may_be_held = False
                frame_cursor = event["frame"] + event["duration_frames"]

        for filename, payload in [
            ("ipc-info.json", ipc_info),
            ("rom-info.json", rom_info),
            ("emulator-status.json", status),
        ]:
            digest = _write_json(root / filename, payload)
            artifacts.append({
                "kind": "other", "path": filename, "sha256": digest,
                "description": "Mesen2-Diz connection/ROM identity metadata",
            })

        screenshot = root / "screenshot.png"
        _success(
            client.command("takeScreenshot", path=str(screenshot)),
            "takeScreenshot",
        )
        if not screenshot.is_file() or screenshot.stat().st_size == 0:
            raise MesenCaptureError("Mesen2-Diz did not create the requested screenshot")
        artifacts.append({
            "kind": "screenshot", "path": screenshot.name,
            "sha256": sha256_file(screenshot), "description": "Mesen2-Diz framebuffer screenshot",
        })

        query_artifacts = [
            ("cpu-state.json", "cpu_state", "getCpuState", {"cpuType": "Snes"}),
            ("ppu-state.json", "ppu_state", "getPpuState", {"cpuType": "Snes"}),
            ("bg-state.json", "other", "getBgState", {}),
            ("dma-state.json", "other", "getDmaState", {}),
            ("timing-info.json", "other", "getTimingInfo", {"cpuType": "Snes"}),
            ("cgram.json", "other", "getCgram", {"address": 0, "length": 512}),
            ("oam.json", "other", "getOam", {}),
        ]
        for filename, kind, command, arguments in query_artifacts:
            data = _success(client.command(command, **arguments), command)
            output = root / filename
            digest = _write_json(output, data)
            artifacts.append({
                "kind": kind, "path": filename, "sha256": digest,
                "description": f"Mesen2-Diz {command} response",
            })

        vram_data = _success(
            client.command("getVram", address=0, length=32768),
            "getVram",
        )
        vram_path = root / "vram.bin"
        vram_digest = _write_vram(vram_data, vram_path)
        artifacts.append({
            "kind": "vram_dump", "path": vram_path.name,
            "sha256": vram_digest, "description": "Full 64 KiB SNES VRAM snapshot",
        })

        manifest = {
            "schema_version": 1,
            "capture_id": capture_id,
            "game_id": game_id,
            "source_rom_sha256": source_rom_sha256,
            "tested_rom_sha256": tested_sha,
            "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "scene_id": scene_id,
            "scene_description": "Captured from the already-loaded Mesen2-Diz instance.",
            "emulator": {
                "name": "Mesen2",
                "version": emulator_version,
                **({"settings_sha256": settings_sha} if settings_sha else {}),
            },
            "input_route": route_record,
            "artifacts": artifacts,
            "notes": [
                "The runner did not load or modify the ROM.",
                "The runner sent no direct emulated-memory, CPU-register, cheat, or SRAM-write commands.",
                "Controller replay can trigger the game's own save logic; use isolated save data when replay is enabled.",
                "Controller input replay was " + ("enabled by explicit approval." if route_record["events"] else "not requested."),
                "The emulator state was restored to its prior running/paused mode after capture.",
            ],
        }
        manifest_path = root / "capture.json"
        _write_json(manifest_path, manifest)
        return {
            "manifest_path": str(manifest_path),
            "artifact_root": str(root.resolve()),
            "tested_rom_sha256": tested_sha,
            "artifacts": artifacts,
            "route_id": route_record["route_id"],
            "frames_stepped": sum(
                event["frame"] - (route_record["events"][i - 1]["frame"] + route_record["events"][i - 1]["duration_frames"] if i else 0)
                + event["duration_frames"]
                for i, event in enumerate(route_record["events"])
            ),
        }
    finally:
        if connected:
            try:
                if controller_may_be_held:
                    client.command("clearControllerInput", port=0)
            finally:
                try:
                    if not was_paused:
                        current = client.command("isPaused")
                        if current.get("success") is True and current.get("data", {}).get("paused") is True:
                            client.command("resume")
                finally:
                    client.close()

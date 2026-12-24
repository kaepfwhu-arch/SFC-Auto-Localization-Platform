"""Local Stable-Retro/Snes9x capture runner.

This adapter starts a fresh local Snes9x libretro session, replays a declared
controller route, and captures the final framebuffer plus core/runtime metadata.
It does not yet expose raw Snes9x VRAM/PPU memory through a generic API.
"""
from __future__ import annotations

import hashlib
import json
import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class Snes9xCaptureError(RuntimeError):
    """Raised when a Stable-Retro/Snes9x capture cannot be verified."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path: Path, value: Any) -> str:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return sha256_file(path)


def _route_record(route: dict[str, Any] | None) -> tuple[dict[str, Any], int]:
    source = route or {"route_id": "power-on-idle", "events": []}
    if not isinstance(source, dict) or not isinstance(source.get("events", []), list):
        raise Snes9xCaptureError("route must contain an events array")
    result = {
        "route_id": source.get("route_id", "power-on-idle"),
        "initial_state": "power_on",
        "events": source.get("events", []),
    }
    cursor = 0
    frame_total = 0
    for index, event in enumerate(result["events"]):
        if not isinstance(event, dict):
            raise Snes9xCaptureError(f"route event {index} must be an object")
        frame = event.get("frame")
        duration = event.get("duration_frames")
        buttons = event.get("buttons")
        if not isinstance(frame, int) or frame < cursor or frame < 0:
            raise Snes9xCaptureError(f"route event {index} is overlapping or out of order")
        if not isinstance(duration, int) or duration < 1 or not isinstance(buttons, list):
            raise Snes9xCaptureError(f"route event {index} has invalid duration/buttons")
        cursor = frame + duration
        frame_total += (frame - (cursor - duration if index == 0 else result["events"][index - 1]["frame"] + result["events"][index - 1]["duration_frames"])) + duration
    return result, frame_total


def capture_snes9x_stable_retro(
    *,
    tested_rom_path: str | Path,
    source_rom_sha256: str,
    game_id: str,
    capture_id: str,
    scene_id: str,
    artifact_root: str | Path,
    route: dict[str, Any] | None = None,
    allow_controller_input: bool = False,
    stable_retro_module=None,
    numpy_module=None,
    image_module=None,
) -> dict[str, Any]:
    """Boot a local Snes9x core, replay an optional route and write a capture manifest."""
    rom_input = Path(tested_rom_path).expanduser()
    if rom_input.is_symlink():
        raise Snes9xCaptureError("tested ROM must not be a symbolic link")
    try:
        rom_path = rom_input.resolve(strict=True)
    except OSError as exc:
        raise Snes9xCaptureError(f"tested ROM does not exist: {rom_input}: {exc}") from exc
    if not rom_path.is_file():
        raise Snes9xCaptureError("tested ROM is not a regular file")
    if len(source_rom_sha256) != 64 or any(c not in "0123456789abcdef" for c in source_rom_sha256):
        raise Snes9xCaptureError("source_rom_sha256 must be a lowercase SHA-256")
    if not all(isinstance(value, str) and value.strip() for value in (game_id, capture_id, scene_id)):
        raise Snes9xCaptureError("game_id, capture_id and scene_id are required")

    root = Path(artifact_root).expanduser()
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise Snes9xCaptureError("artifact_root must be a new or empty directory")
    root.mkdir(parents=True, exist_ok=True)
    tested_sha = sha256_file(rom_path)

    route_manifest, frame_total = _route_record(route)
    if route_manifest["events"] and not allow_controller_input:
        raise Snes9xCaptureError(
            "controller route replay requires explicit allow_controller_input approval"
        )

    try:
        if stable_retro_module is None:
            import stable_retro as stable_retro_module
        if numpy_module is None:
            import numpy as numpy_module
        if image_module is None:
            from PIL import Image as image_module
    except ImportError as exc:
        raise Snes9xCaptureError(
            "Snes9x capture requires stable-retro, numpy and Pillow in the local Python environment"
        ) from exc

    core_name = None
    core_version = "unknown"
    emulator = None
    artifacts: list[dict[str, str]] = []
    try:
        system = stable_retro_module.get_romfile_system(str(rom_path))
        core_info = stable_retro_module.get_system_info(system)
        core_name = str(core_info.get("lib", "")).lower()
        if core_name != "snes9x":
            raise Snes9xCaptureError(
                f"Stable-Retro selected {core_info.get('lib')!r}, not the Snes9x core"
            )
        core_path = Path(stable_retro_module.get_core_path(system)).resolve(strict=True)
        if not core_path.is_file():
            raise Snes9xCaptureError(f"Snes9x core file does not exist: {core_path}")
        core_sha = sha256_file(core_path)
        core_version = str(core_info.get("version") or "unknown")
        available_buttons = [str(value) for value in core_info.get("buttons", [])]
        index_by_button = {value.lower(): index for index, value in enumerate(available_buttons)}
        if not available_buttons:
            raise Snes9xCaptureError("Stable-Retro did not report Snes9x controller buttons")

        def mask_for(names: list[str]):
            selected = {str(name).lower() for name in names}
            unknown = selected - set(index_by_button)
            if unknown:
                raise Snes9xCaptureError(
                    "buttons not supported by the loaded Snes9x core: " + ", ".join(sorted(unknown))
                )
            mask = numpy_module.zeros(len(available_buttons), dtype=numpy_module.uint8)
            for name in selected:
                mask[index_by_button[name]] = 1
            return mask

        emulator = stable_retro_module.RetroEmulator(str(rom_path))
        empty_mask = numpy_module.zeros(len(available_buttons), dtype=numpy_module.uint8)
        frame_cursor = 0
        for event in route_manifest["events"]:
            gap = event["frame"] - frame_cursor
            for _ in range(gap):
                emulator.set_button_mask(empty_mask, 0)
                emulator.step()
            mask = mask_for(event["buttons"])
            for _ in range(event["duration_frames"]):
                emulator.set_button_mask(mask, 0)
                emulator.step()
            emulator.set_button_mask(empty_mask, 0)
            frame_cursor = event["frame"] + event["duration_frames"]

        rgb = numpy_module.asarray(emulator.get_screen(), dtype=numpy_module.uint8)
        shape = getattr(rgb, "shape", None)
        if not isinstance(shape, tuple) or len(shape) != 3 or shape[2] != 3:
            raise Snes9xCaptureError(f"Unexpected Snes9x framebuffer shape: {shape!r}")
        screenshot = root / "screenshot.png"
        image_module.fromarray(rgb, mode="RGB").save(screenshot)
        if not screenshot.is_file() or screenshot.stat().st_size == 0:
            raise Snes9xCaptureError("Stable-Retro did not write the screenshot")
        artifacts.append({
            "kind": "screenshot",
            "path": screenshot.name,
            "sha256": sha256_file(screenshot),
            "description": "Stable-Retro Snes9x final RGB framebuffer",
        })

        runtime_info = {
            "runner": "Stable-Retro",
            "stable_retro_version": str(getattr(stable_retro_module, "__version__", "unknown")).strip(),
            "python_version": platform.python_version(),
            "core_name": core_name,
            "core_version": core_version,
            "core_sha256": core_sha,
            "core_size_bytes": core_path.stat().st_size,
            "buttons": available_buttons,
            "resolution": list(emulator.get_resolution()),
            "framebuffer_shape": list(shape),
            "frames_replayed": frame_total,
            "vram_capture": {
                "status": "not_available_from_this_adapter",
                "note": "No raw VRAM/PPU dump is claimed by the generic Stable-Retro runner.",
            },
        }
        runtime_path = root / "runtime-info.json"
        runtime_sha = _write_json(runtime_path, runtime_info)
        artifacts.append({
            "kind": "other",
            "path": runtime_path.name,
            "sha256": runtime_sha,
            "description": "Stable-Retro package and Snes9x core provenance",
        })

        manifest = {
            "schema_version": 1,
            "capture_id": capture_id,
            "game_id": game_id,
            "source_rom_sha256": source_rom_sha256,
            "tested_rom_sha256": tested_sha,
            "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "scene_id": scene_id,
            "scene_description": "Captured from a fresh Stable-Retro Snes9x session.",
            "emulator": {
                "name": "Snes9x",
                "version": core_version,
                "core_name": core_name,
                "core_version": core_version,
            },
            "input_route": route_manifest,
            "artifacts": artifacts,
            "notes": [
                "A fresh Stable-Retro Snes9x instance was created for this capture.",
                "The runner did not write emulated memory or CPU registers.",
                "Controller route replay was " + ("enabled by explicit approval." if route_manifest["events"] else "not requested."),
                "Raw VRAM/PPU memory was not captured by this adapter.",
            ],
        }
        manifest_path = root / "capture.json"
        _write_json(manifest_path, manifest)
        return {
            "manifest_path": str(manifest_path),
            "artifact_root": str(root.resolve()),
            "tested_rom_sha256": tested_sha,
            "artifacts": artifacts,
            "route_id": route_manifest["route_id"],
            "frames_stepped": frame_total,
        }
    finally:
        if emulator is not None:
            del emulator

"""Pinned, subprocess-isolated adapter for the reusable sfcloc engine.

The platform does not vendor engine code. It invokes a clean local checkout at an
exact commit and returns truthful stage statuses plus content hashes.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any


class EngineAdapterError(RuntimeError):
    """Raised internally when the pinned engine cannot be used safely."""


_BRIDGE = r'''
import hashlib
import importlib.util
import json
import platform
import shutil
import sys
from pathlib import Path

request = json.load(sys.stdin)
mode = request["mode"]

def make_context(project):
    from sfcloc.pipeline import Ctx
    return Ctx(project["game_dir"], project["rom_path"], project["workspace"])

def main():
    if mode == "doctor":
        import sfcloc
        optional = {
            "pillow": importlib.util.find_spec("PIL") is not None,
            "fonttools": importlib.util.find_spec("fontTools") is not None,
            "asar": shutil.which("asar") is not None,
            "flips": shutil.which("flips") is not None,
            "mesen_agent": shutil.which(__import__("os").environ.get("SFCLOC_MESEN_AGENT") or "mesen-agent") is not None,
        }
        return {
            "status": "done",
            "python": platform.python_version(),
            "engine_version": sfcloc.__version__,
            "optional_tools": optional,
        }

    if mode == "stages":
        from sfcloc.pipeline import STAGES
        return {"status": "done", "stages": [
            {"id": name, "requires": requires, "description": description}
            for name, _fn, requires, description in STAGES
        ]}

    project = request["project"]
    ctx = make_context(project)
    if mode == "inspect":
        from sfcloc.core import hash_file
        from sfcloc.rom import analyze
        rom_path = Path(project["rom_path"])
        if not rom_path.is_file():
            raise RuntimeError("source ROM path does not exist")
        actual = hash_file(rom_path)["sha256"]
        expected = project["source_rom_sha256"].lower()
        if actual != expected:
            raise RuntimeError("source ROM SHA-256 does not match project manifest")
        info = analyze(rom_path.read_bytes()).to_dict()
        return {"status": "done", "rom_sha256": actual, "rom_info": info,
                "game_id": ctx.game_id}

    if mode == "run_stage":
        from sfcloc.core import hash_file
        from sfcloc.pipeline import load_state, run_stage
        rom_path = Path(project["rom_path"])
        before = hash_file(rom_path)["sha256"]
        record = run_stage(ctx, request["stage_id"])
        after = hash_file(rom_path)["sha256"]
        if before != after:
            raise RuntimeError("source ROM changed during stage; original is no longer trusted")
        state = load_state(ctx)
        return {"status": record["status"], "stage": record, "state": state,
                "output_hashes": record.get("outputs", {})}

    if mode == "state":
        from sfcloc.pipeline import load_state
        return {"status": "done", "state": load_state(ctx)}

    if mode == "export_jobs":
        import json as json_module
        batch_dir = ctx.p("text/batches")
        jobs = []
        if batch_dir.exists():
            for path in sorted(batch_dir.glob("batch_*.json")):
                jobs.append({"file_name": path.name,
                             "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                             "content": json_module.loads(path.read_text(encoding="utf-8"))})
        return {"status": "done" if jobs else "waiting", "jobs": jobs}

    if mode == "validate_results":
        from sfcloc.translate.agent import validate_results
        accepted, problems = validate_results(request["batch"], request["results"])
        return {"status": "done" if not problems else "failed",
                "accepted": accepted, "problems": problems}

    if mode == "verify_patch":
        from sfcloc.patch import apply_bps
        patch = Path(request["patch_path"]).read_bytes()
        base = Path(request["base_rom_path"]).read_bytes()
        base_sha256 = hashlib.sha256(base).hexdigest()
        if base_sha256 != project["source_rom_sha256"].lower():
            raise RuntimeError("BPS base ROM SHA-256 does not match project manifest")
        target = apply_bps(patch, base)
        actual = hashlib.sha256(target).hexdigest()
        expected = request["expected_target_sha256"].lower()
        return {"status": "done" if actual == expected else "failed",
                "base_rom_sha256": base_sha256,
                "patch_sha256": hashlib.sha256(patch).hexdigest(),
                "actual_target_sha256": actual, "expected_target_sha256": expected,
                "verified": actual == expected}

    raise RuntimeError("unsupported adapter operation: " + str(mode))

try:
    result = main()
    print(json.dumps(result, ensure_ascii=False))
except Exception as exc:
    print(json.dumps({"status": "failed",
                      "error": type(exc).__name__ + ": " + str(exc)},
                     ensure_ascii=False))
    sys.exit(2)
'''


def _normalize_repository(remote: str) -> str:
    value = remote.strip()
    if value.startswith("git@github.com:"):
        value = value[len("git@github.com:"):]
    elif value.startswith("https://github.com/"):
        value = value[len("https://github.com/"):]
    elif value.startswith("http://github.com/"):
        value = value[len("http://github.com/"):]
    else:
        raise EngineAdapterError("engine origin must be a GitHub repository URL")
    value = value.removesuffix(".git").strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value):
        raise EngineAdapterError("could not identify engine repository from origin URL")
    return value


class SfclocEngineAdapter:
    """Invoke a clean sfcloc checkout pinned to an exact Git commit.

    project is a private/local mapping with:
      project_id, source_rom_sha256, game_dir, rom_path, workspace.
    No ROM bytes or game-specific paths are written to this platform repository.
    """

    def __init__(
        self,
        engine_root: str | Path,
        repository: str,
        commit: str,
        *,
        package_subdir: str = "nextgen",
        python_executable: str | None = None,
        timeout_seconds: int = 180,
        require_clean_tree: bool = True,
    ) -> None:
        self.engine_root = Path(engine_root).expanduser().resolve()
        self.package_root = (self.engine_root / package_subdir).resolve()
        self.repository = repository
        self.expected_commit = commit.lower()
        self.python_executable = python_executable or sys.executable
        self.timeout_seconds = timeout_seconds
        self.require_clean_tree = require_clean_tree

    def _git(self, *args: str) -> str:
        try:
            result = subprocess.run(
                ["git", "-C", str(self.engine_root), *args],
                check=True, capture_output=True, text=True, timeout=20,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise EngineAdapterError(f"cannot inspect engine Git checkout: {exc}") from exc
        return result.stdout.strip()

    def _identity(self) -> dict[str, str]:
        if not re.fullmatch(r"[0-9a-f]{40}", self.expected_commit):
            raise EngineAdapterError("engine commit pin must be a full 40-character SHA")
        if not self.engine_root.is_dir() or not self.package_root.is_dir():
            raise EngineAdapterError(f"engine checkout not found: {self.engine_root}")
        actual_commit = self._git("rev-parse", "HEAD").lower()
        if actual_commit != self.expected_commit:
            raise EngineAdapterError(
                f"engine commit mismatch: expected {self.expected_commit}, got {actual_commit}"
            )
        remote = self._git("config", "--get", "remote.origin.url")
        actual_repository = _normalize_repository(remote)
        if actual_repository.lower() != self.repository.lower():
            raise EngineAdapterError(
                f"engine repository mismatch: expected {self.repository}, got {actual_repository}"
            )
        if self.require_clean_tree:
            dirty = self._git("status", "--porcelain", "--untracked-files=all")
            if dirty:
                raise EngineAdapterError("engine checkout is not clean; refusing unpinned local changes")
        pyproject = self.package_root / "pyproject.toml"
        package = self.package_root / "sfcloc" / "__init__.py"
        if not pyproject.is_file() or not package.is_file():
            raise EngineAdapterError("engine package metadata or sfcloc package is missing")
        config = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        project = config.get("project", {})
        version = str(project.get("version", "unknown"))
        name = str(project.get("name", ""))
        if name != "sfcloc":
            raise EngineAdapterError(f"unexpected engine package name: {name!r}")
        return {
            "name": "sfcloc",
            "version": version,
            "repository": self.repository,
            "commit": actual_commit,
        }

    def _invoke(self, mode: str, project: dict[str, Any] | None = None,
                **kwargs: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {"mode": mode, **kwargs}
        if project is not None:
            payload["project"] = self._project_payload(project)
        env = os.environ.copy()
        env["PYTHONPATH"] = str(self.package_root) + os.pathsep + env.get("PYTHONPATH", "")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        try:
            proc = subprocess.run(
                [self.python_executable, "-c", _BRIDGE],
                cwd=self.package_root,
                env=env,
                input=json.dumps(payload, ensure_ascii=False),
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise EngineAdapterError(f"sfcloc bridge could not run: {exc}") from exc
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        if not lines:
            detail = proc.stderr.strip() or f"engine exited with code {proc.returncode}"
            raise EngineAdapterError(detail[:3000])
        try:
            result = json.loads(lines[-1])
        except json.JSONDecodeError as exc:
            raise EngineAdapterError(f"engine returned invalid JSON: {proc.stdout[-1000:]}") from exc
        if proc.returncode != 0 or result.get("error"):
            raise EngineAdapterError(result.get("error") or proc.stderr.strip() or "engine operation failed")
        return result

    @staticmethod
    def _project_payload(project: dict[str, Any]) -> dict[str, str]:
        required = ("project_id", "source_rom_sha256", "game_dir", "rom_path", "workspace")
        missing = [key for key in required if not project.get(key)]
        if missing:
            raise EngineAdapterError("project is missing required fields: " + ", ".join(missing))
        digest = str(project["source_rom_sha256"]).lower()
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise EngineAdapterError("source_rom_sha256 must be a 64-character SHA-256")
        return {
            "project_id": str(project["project_id"]),
            "source_rom_sha256": digest,
            "game_dir": str(Path(project["game_dir"]).expanduser().resolve()),
            "rom_path": str(Path(project["rom_path"]).expanduser().resolve()),
            "workspace": str(Path(project["workspace"]).expanduser().resolve()),
        }

    def _response(self, identity: dict[str, str] | None, project: dict[str, Any] | None,
                  status: str, *, stage_id: str | None = None,
                  notes: list[str] | None = None, outputs: dict[str, str] | None = None,
                  **details: Any) -> dict[str, Any]:
        try:
            payload = self._project_payload(project) if project is not None else {}
        except (EngineAdapterError, OSError, ValueError, TypeError):
            payload = {}
        return {
            "engine": identity or {
                "name": "sfcloc", "version": "unknown",
                "repository": self.repository, "commit": self.expected_commit,
            },
            "project_id": payload.get("project_id"),
            "source_rom_sha256": payload.get("source_rom_sha256"),
            "stage_id": stage_id,
            "status": status,
            "outputs": outputs or {},
            "notes": notes or [],
            **details,
        }

    def _execute(self, mode: str, project: dict[str, Any] | None = None,
                 *, stage_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
        identity = None
        try:
            identity = self._identity()
            source_path = None
            source_before = None
            if project is not None and mode == "run_stage":
                project_payload = self._project_payload(project)
                source_path = Path(project_payload["rom_path"])
                source_before = hashlib.sha256(source_path.read_bytes()).hexdigest()
                if source_before != project_payload["source_rom_sha256"]:
                    raise EngineAdapterError("source ROM SHA-256 does not match project manifest")
                try:
                    result = self._invoke(mode, project, stage_id=stage_id, **kwargs)
                finally:
                    source_after = hashlib.sha256(source_path.read_bytes()).hexdigest()
                    if source_after != source_before:
                        raise EngineAdapterError("source ROM changed during engine stage; original is no longer trusted")
            else:
                result = self._invoke(mode, project, stage_id=stage_id, **kwargs)
            status = result.pop("status", "done")
            if status not in {
                "pending", "ready", "running", "done", "failed",
                "blocked", "waiting", "skipped", "not_implemented",
            }:
                raise EngineAdapterError(f"engine returned unknown stage status: {status!r}")
            notes: list[str] = []
            if result.get("error"):
                notes.append(str(result["error"]))
            outputs = result.pop("output_hashes", {})
            stage = result.get("stage")
            if isinstance(stage, dict):
                notes.extend(str(x) for x in stage.get("notes", []))
                outputs = outputs or stage.get("outputs", {})
            return self._response(
                identity, project, status, stage_id=stage_id,
                notes=notes, outputs=outputs, **result,
            )
        except (EngineAdapterError, OSError, ValueError, KeyError, TypeError) as exc:
            return self._response(
                identity, project, "failed", stage_id=stage_id,
                notes=[str(exc)],
            )

    def doctor(self, project: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._execute("doctor", project)

    def list_stages(self) -> dict[str, Any]:
        return self._execute("stages")

    def inspect_project(self, project: dict[str, Any]) -> dict[str, Any]:
        return self._execute("inspect", project)

    def run_stage(self, project: dict[str, Any], stage_id: str) -> dict[str, Any]:
        return self._execute("run_stage", project, stage_id=stage_id)

    def get_state(self, project: dict[str, Any]) -> dict[str, Any]:
        return self._execute("state", project)

    def export_translation_jobs(self, project: dict[str, Any]) -> dict[str, Any]:
        return self._execute("export_jobs", project, stage_id="translate")

    def validate_translation_results(
        self, project: dict[str, Any], batch: dict[str, Any], results: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return self._execute(
            "validate_results", project, stage_id="translate",
            batch=batch, results=results,
        )

    def verify_patch(
        self, project: dict[str, Any], patch_path: str | Path,
        expected_target_sha256: str, base_rom_path: str | Path | None = None,
    ) -> dict[str, Any]:
        if not re.fullmatch(r"[0-9a-fA-F]{64}", expected_target_sha256):
            return self._response(
                None, project, "failed", stage_id="patch",
                notes=["expected_target_sha256 must be a 64-character SHA-256"],
            )
        payload = self._project_payload(project)
        return self._execute(
            "verify_patch", project, stage_id="patch",
            patch_path=str(Path(patch_path).expanduser().resolve()),
            base_rom_path=str(Path(base_rom_path or payload["rom_path"]).expanduser().resolve()),
            expected_target_sha256=expected_target_sha256.lower(),
        )

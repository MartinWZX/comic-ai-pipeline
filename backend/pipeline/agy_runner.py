"""Subprocess wrapper for Antigravity CLI (`agy -p`) with temp-file prompt passing & tree cleanup."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Optional

from backend.core.config import AppConfig
from backend.core.logger import get_logger

logger = get_logger("agy_runner")

_QUOTA_PATTERNS = re.compile(
    r"(429|resource_exhausted|quota\s*(exceeded|limit|exhausted)|rate\s*limit|500\s+internal|503|no\s+capacity\s+available|unavailable\s*\(code\s*503\)|insufficient\s+quota)",
    re.IGNORECASE,
)


def _is_quota_error(text: str) -> bool:
    if "Usage of agy:" in text:
        return False
    return bool(_QUOTA_PATTERNS.search(text))
_SAFETY_PATTERNS = re.compile(
    r"(safety|policy\s+violation|content\s+policy|refused|blocked)",
    re.IGNORECASE,
)
_MD_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


class AgyRunnerError(RuntimeError):
    """Base error for agy CLI execution failures."""


class QuotaExhaustedError(AgyRunnerError):
    """Raised on HTTP 429 / quota / rate limit / 500 INTERNAL responses."""


class SafetyBlockedError(AgyRunnerError):
    """Raised when content policy / safety filter refuses image generation."""


class AgyTimeoutError(AgyRunnerError):
    """Raised when agy subprocess exceeds agy_timeout_sec."""


def _terminate_process_tree(proc: subprocess.Popen[str]) -> None:
    """Terminate the entire process tree across Unix and Windows."""
    if proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            try:
                pgid = os.getpgid(proc.pid)
                os.killpg(pgid, signal.SIGTERM)
            except ProcessLookupError:
                return
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass
    except Exception as exc:
        logger.debug("Process tree cleanup warning: %s", exc)
    finally:
        try:
            proc.wait(timeout=2)
        except Exception:
            pass


def _try_parse_json_object(text: str) -> Optional[dict[str, Any]]:
    stripped = text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    return None


def extract_json_from_output(output: str) -> dict[str, Any]:
    """Robustly extract a JSON object from raw JSON, CLI envelopes, or Markdown fenced blocks."""
    # 1. Direct JSON parse (possibly a CLI metadata envelope like {"result": ..., "structured_output": ...})
    direct = _try_parse_json_object(output)
    if direct is not None:
        for envelope_key in ("structured_output", "result", "response", "output", "text"):
            if envelope_key in direct:
                inner = direct[envelope_key]
                if isinstance(inner, dict):
                    return inner
                if isinstance(inner, str) and inner.strip():
                    try:
                        return extract_json_from_output(inner)
                    except ValueError:
                        pass
        return direct

    # 2. Markdown ```json ... ``` blocks
    for match in _MD_JSON_BLOCK_RE.finditer(output):
        candidate = _try_parse_json_object(match.group(1))
        if candidate is not None:
            return candidate

    # 3. Balanced top-level {...} scan
    start = output.find("{")
    while start != -1:
        depth = 0
        in_str = False
        escaped = False
        for idx in range(start, len(output)):
            ch = output[idx]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        candidate = _try_parse_json_object(output[start : idx + 1])
                        if candidate is not None:
                            return candidate
                        break
        start = output.find("{", start + 1)

    raise ValueError(f"Unable to extract valid JSON object from agy output: {output[:300]!r}")


class AgyRunner:
    """Executes `agy -p` JSON and image-generation tasks safely."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._lock = threading.Lock()
        self._active_proc: Optional[subprocess.Popen[str]] = None

    def resolve_bin(self) -> str:
        """Resolve agy executable via shutil.which or explicit path."""
        raw_bin = self.config.agy_bin
        resolved = shutil.which(raw_bin)
        if resolved:
            return resolved
        candidate = Path(raw_bin)
        if candidate.is_file():
            return str(candidate.resolve())
        raise FileNotFoundError(
            f"Antigravity CLI executable '{raw_bin}' not found in PATH or filesystem."
        )

    def terminate_active_process(self) -> None:
        """Terminate any currently running agy subprocess tree (used on SIGINT/SIGTERM)."""
        with self._lock:
            proc = self._active_proc
        if proc is not None:
            _terminate_process_tree(proc)

    def _run_subprocess(
        self,
        cmd: list[str],
        cwd: Path,
        timeout_sec: int,
    ) -> tuple[int, str, str]:
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        popen_kwargs: dict[str, Any] = {
            "shell": False,
            "cwd": str(cwd),
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "encoding": "utf-8",
            "errors": "replace",
            "env": env,
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(cmd, **popen_kwargs)
        with self._lock:
            self._active_proc = proc
        try:
            try:
                stdout, stderr = proc.communicate(timeout=timeout_sec)
            except subprocess.TimeoutExpired as exc:
                _terminate_process_tree(proc)
                raise AgyTimeoutError(
                    f"agy command timed out after {timeout_sec}s"
                ) from exc
            return proc.returncode, stdout or "", stderr or ""
        except BaseException:
            _terminate_process_tree(proc)
            raise
        finally:
            with self._lock:
                if self._active_proc is proc:
                    self._active_proc = None

    def _write_temp_prompt(self, comic_dir: Path, prompt_text: str) -> Path:
        comic_dir.mkdir(parents=True, exist_ok=True)
        prompt_file = (comic_dir / ".tmp_task_prompt.txt").resolve()
        prompt_file.write_text(prompt_text, encoding="utf-8")
        return prompt_file

    def run_json_task(
        self,
        comic_dir: Path,
        prompt_text: str,
        schema_path: Path,
    ) -> dict[str, Any]:
        """Run a structured JSON extraction task via `agy -p` and return parsed JSON dict."""
        resolved_bin = self.resolve_bin()
        prompt_file = self._write_temp_prompt(comic_dir, prompt_text)
        try:
            short_cmd = f"Read and strictly execute all instructions in {prompt_file}"
            cmd = [
                resolved_bin,
                "-p",
                short_cmd,
                "--add-dir",
                str(comic_dir.resolve()),
                "--json-schema",
                str(schema_path.resolve()),
                "--output-format",
                "json",
                "--print-timeout",
                f"{self.config.agy_timeout_sec}s",
            ]
            rc, stdout, stderr = self._run_subprocess(
                cmd=cmd,
                cwd=comic_dir.resolve(),
                timeout_sec=self.config.agy_timeout_sec + 15,
            )
            combined = f"{stdout}\n{stderr}".strip()
            if _is_quota_error(combined):
                raise QuotaExhaustedError(f"Quota/rate-limit error from agy: {combined[:400]}")
            if rc != 0:
                if _SAFETY_PATTERNS.search(combined):
                    raise SafetyBlockedError(f"Safety policy blocked agy JSON task: {combined[:400]}")
                raise AgyRunnerError(f"agy JSON task failed (exit={rc}): {combined[:400]}")
            return extract_json_from_output(stdout)
        finally:
            if prompt_file.exists():
                try:
                    prompt_file.unlink()
                except OSError:
                    pass

    def run_image_task(
        self,
        comic_dir: Path,
        prompt_text: str,
        output_path: Path,
    ) -> str:
        """Run an image-generation task via `agy -p` targeting `output_path`."""
        resolved_bin = self.resolve_bin()
        prompt_file = self._write_temp_prompt(comic_dir, prompt_text)
        try:
            short_cmd = f"Read and strictly execute all instructions in {prompt_file}"
            cmd = [
                resolved_bin,
                "-p",
                short_cmd,
                "--add-dir",
                str(comic_dir.resolve()),
                "--mode",
                self.config.agy_mode,
                "--print-timeout",
                f"{self.config.agy_timeout_sec}s",
            ]
            if self.config.dangerously_skip_permissions:
                cmd.extend(["--dangerously-skip-permissions", "--sandbox"])

            rc, stdout, stderr = self._run_subprocess(
                cmd=cmd,
                cwd=comic_dir.resolve(),
                timeout_sec=self.config.agy_timeout_sec + 15,
            )
            combined = f"{stdout}\n{stderr}".strip()
            has_output = output_path.is_file() and output_path.stat().st_size > 0

            if _is_quota_error(combined):
                raise QuotaExhaustedError(f"Quota/rate-limit error from agy: {combined[:400]}")

            if not has_output and _SAFETY_PATTERNS.search(combined):
                raise SafetyBlockedError(f"Safety policy blocked image generation: {combined[:400]}")

            if rc != 0 and not has_output:
                raise AgyRunnerError(f"agy image task failed (exit={rc}): {combined[:400]}")

            if not has_output:
                raise AgyRunnerError(
                    f"agy exited with code {rc} but did not write output image at {output_path}: "
                    f"{combined[:300]}"
                )
            return stdout.strip()
        finally:
            if prompt_file.exists():
                try:
                    prompt_file.unlink()
                except OSError:
                    pass

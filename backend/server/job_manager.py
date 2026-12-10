"""Background CLI job manager for Web UI crawl/render/resume execution with live logs."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional

from backend.core.schemas import utc_now_iso

JobStatus = Literal["running", "completed", "failed", "stopped"]


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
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
    except Exception:
        pass


@dataclass
class JobRecord:
    """Tracks a single background CLI job and its live log buffer."""

    id: str
    job_type: str
    label: str
    command: list[str]
    status: JobStatus = "running"
    started_at: str = field(default_factory=utc_now_iso)
    finished_at: Optional[str] = None
    exit_code: Optional[int] = None
    logs: deque[str] = field(default_factory=lambda: deque(maxlen=500))
    _proc: Optional[subprocess.Popen[str]] = field(default=None, repr=False)
    _stop_requested: bool = field(default=False, repr=False)

    def to_dict(self, include_logs: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "job_type": self.job_type,
            "label": self.label,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "exit_code": self.exit_code,
            "log_count": len(self.logs),
        }
        if include_logs:
            data["logs"] = list(self.logs)
        return data


class JobManager:
    """Thread-safe manager spawning `python -m backend.cli` tasks with live log capture."""

    def __init__(self, project_root: Path, config_file: Optional[Path] = None) -> None:
        self.project_root = project_root.resolve()
        self.config_file = config_file.resolve() if config_file else None
        self._lock = threading.Lock()
        self._jobs: dict[str, JobRecord] = {}
        self._order: list[str] = []

    def start_job(self, job_type: str, label: str, cli_args: list[str]) -> JobRecord:
        """Spawn a new background CLI job and stream its output into memory."""
        cmd = [sys.executable, "-m", "backend.cli", *cli_args]
        if self.config_file is not None and "--config" not in cli_args:
            cmd.extend(["--config", str(self.config_file)])

        job_id = uuid.uuid4().hex[:10]
        job = JobRecord(id=job_id, job_type=job_type, label=label, command=cmd)

        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
        popen_kwargs: dict[str, Any] = {
            "shell": False,
            "cwd": str(self.project_root),
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "encoding": "utf-8",
            "errors": "replace",
            "env": env,
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(cmd, **popen_kwargs)
        job._proc = proc

        with self._lock:
            self._jobs[job_id] = job
            self._order.insert(0, job_id)
            # Keep last 50 jobs in memory
            if len(self._order) > 50:
                old_id = self._order.pop()
                self._jobs.pop(old_id, None)

        reader_thread = threading.Thread(
            target=self._watch_job,
            args=(job,),
            daemon=True,
        )
        reader_thread.start()
        return job

    def _watch_job(self, job: JobRecord) -> None:
        proc = job._proc
        if proc is None:
            return
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    text = line.rstrip("\r\n")
                    with self._lock:
                        job.logs.append(text)
            rc = proc.wait()
            with self._lock:
                job.exit_code = rc
                job.finished_at = utc_now_iso()
                if job._stop_requested:
                    job.status = "stopped"
                elif rc == 0:
                    job.status = "completed"
                else:
                    job.status = "failed"
        except Exception as exc:
            with self._lock:
                job.logs.append(f"[JobManager Error] {exc}")
                job.finished_at = utc_now_iso()
                job.status = "failed"
        finally:
            with self._lock:
                job._proc = None

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._jobs[jid].to_dict(include_logs=True) for jid in self._order if jid in self._jobs]

    def get_job(self, job_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.to_dict(include_logs=True) if job else None

    def stop_job(self, job_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            proc = job._proc
            if proc is not None and job.status == "running":
                job._stop_requested = True
                job.logs.append("[JobManager] Stop requested by user...")
        if proc is not None:
            _kill_process_tree(proc)
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None and job.status == "running":
                job.status = "stopped"
                job.finished_at = utc_now_iso()
            return job.to_dict(include_logs=True) if job else None

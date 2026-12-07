"""Whitelist-only process manager for local dev services and project test checks."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class CommandPreset:
    """Whitelisted local command preset."""

    id: str
    title: str
    description: str
    cmd: tuple[str, ...]
    cwd_rel: str = "."
    url: str | None = None
    env_extra: tuple[tuple[str, str], ...] = ()


@dataclass
class RunState:
    """Live state and ring-buffered log output of a managed command."""

    preset: CommandPreset
    status: str = "idle"  # idle | running | passed | failed | stopped
    pid: int | None = None
    exit_code: int | None = None
    started_at: str | None = None
    finished_at: str | None = None
    duration_sec: float | None = None
    logs: deque[str] = field(default_factory=lambda: deque(maxlen=400))
    _proc: subprocess.Popen | None = field(default=None, repr=False)
    _t0: float | None = field(default=None, repr=False)

    def to_dict(self, include_logs: bool = False) -> dict:
        data = {
            "id": self.preset.id,
            "title": self.preset.title,
            "description": self.preset.description,
            "command": " ".join(self.preset.cmd),
            "cwd": self.preset.cwd_rel,
            "url": self.preset.url,
            "status": self.status,
            "pid": self.pid,
            "exit_code": self.exit_code,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_sec": self.duration_sec,
            "log_lines": len(self.logs),
        }
        if include_logs:
            data["logs"] = "\n".join(self.logs)
        return data


def _npm_exe() -> str:
    return "npm.cmd" if os.name == "nt" else "npm"


def default_service_presets() -> dict[str, CommandPreset]:
    py = sys.executable
    npm = _npm_exe()
    return {
        "backend_api": CommandPreset(
            id="backend_api",
            title="Backend API (FastAPI)",
            description="Локальный API-сервер в режиме memory на порту 8000",
            cmd=(py, "-m", "uvicorn", "app.main:app", "--reload", "--host", "127.0.0.1", "--port", "8000"),
            cwd_rel="backend",
            url="http://127.0.0.1:8000/docs",
            env_extra=(("ACCOUNT_STORE", "memory"),),
        ),
        "frontend_dev": CommandPreset(
            id="frontend_dev",
            title="Frontend Dev (Vite)",
            description="Веб-портал React + MapLibre на порту 5173 (прокси /api -> :8000)",
            cmd=(npm, "run", "dev", "--", "--host", "127.0.0.1", "--port", "5173"),
            cwd_rel="frontend",
            url="http://127.0.0.1:5173",
        ),
        "edge_emulator": CommandPreset(
            id="edge_emulator",
            title="Station-Edge Эмулятор",
            description="Имитатор АСКА-02 + УЗГС-01 (без COM-порта и без отправки на VPS)",
            cmd=(py, "-m", "agzs_edge", "serve", "--emulator", "--no-sync"),
            cwd_rel="station-edge",
        ),
    }


def default_check_presets() -> dict[str, CommandPreset]:
    py = sys.executable
    npm = _npm_exe()
    return {
        "backend_tests": CommandPreset(
            id="backend_tests",
            title="Backend тесты (pytest)",
            description="Полный прогон тестов backend/tests (включая AST-инварианты и паритет)",
            cmd=(py, "-u", "-m", "pytest", "-c", "backend/pytest.ini", "backend/tests", "-v", "--tb=short"),
            cwd_rel=".",
        ),
        "edge_tests": CommandPreset(
            id="edge_tests",
            title="Station-Edge тесты (pytest)",
            description="Тесты протокола Искра 1.72, SQLite WAL outbox, монитора и апдейтера",
            cmd=(py, "-u", "-m", "pytest", "-c", "station-edge/pyproject.toml", "station-edge/tests", "-v", "--tb=short"),
            cwd_rel=".",
        ),
        "rag_tests": CommandPreset(
            id="rag_tests",
            title="Project RAG тесты (pytest)",
            description="Тесты чанкеров, FTS5/RRF поиска, графа импортов и MCP-сервера",
            cmd=(py, "-u", "-m", "pytest", "-c", "tools/project_rag/tests/pytest.ini", "tools/project_rag/tests", "-v", "--tb=short"),
            cwd_rel=".",
        ),
        "token_vault_tests": CommandPreset(
            id="token_vault_tests",
            title="Token Vault тесты (pytest)",
            description="Тесты шифрования, хранилища, моста подтверждения и MCP-сервера",
            cmd=(py, "-u", "-m", "pytest", "-c", "tools/token_vault/tests/pytest.ini", "tools/token_vault/tests", "-v", "--tb=short"),
            cwd_rel=".",
        ),
        "console_tests": CommandPreset(
            id="console_tests",
            title="Control Center тесты (pytest)",
            description="API-тесты веб-интерфейса управления проектом",
            cmd=(py, "-u", "-m", "pytest", "-c", "tools/project_console/tests/pytest.ini", "tools/project_console/tests", "-v", "--tb=short"),
            cwd_rel=".",
        ),
        "ruff_check": CommandPreset(
            id="ruff_check",
            title="Линтер Python (ruff)",
            description="Проверка стиля и импортов в backend, station-edge и tools",
            cmd=(py, "-m", "ruff", "check", "backend", "station-edge", "tools/mcp_stdio.py", "tools/project_rag", "tools/token_vault", "tools/project_console"),
            cwd_rel=".",
        ),
        "frontend_build": CommandPreset(
            id="frontend_build",
            title="Frontend сборка (tsc + vite)",
            description="Проверка типов TypeScript и production-сборка Vite",
            cmd=(npm, "run", "build"),
            cwd_rel="frontend",
        ),
    }


class ProcessManager:
    """Thread-safe manager for whitelisted dev services and one-shot checks."""

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = Path(root_dir).resolve()
        self._lock = threading.RLock()
        self.services: dict[str, RunState] = {
            k: RunState(preset=v) for k, v in default_service_presets().items()
        }
        self.checks: dict[str, RunState] = {
            k: RunState(preset=v) for k, v in default_check_presets().items()
        }

    def _now_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def _spawn(self, state: RunState, *, is_service: bool) -> dict:
        with self._lock:
            if state.status == "running" and state._proc is not None and state._proc.poll() is None:
                return state.to_dict(include_logs=True)

            cwd = (self.root_dir / state.preset.cwd_rel).resolve()
            env = os.environ.copy()
            env["PYTHONUTF8"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUNBUFFERED"] = "1"
            env.pop("PYTEST_CURRENT_TEST", None)
            for k, v in state.preset.env_extra:
                env[k] = v

            state.logs.clear()
            state.logs.append(f"$ {' '.join(state.preset.cmd)}")
            state.status = "running"
            state.exit_code = None
            state.started_at = self._now_iso()
            state.finished_at = None
            state.duration_sec = None
            state._t0 = time.perf_counter()

            try:
                popen_kwargs: dict[str, Any] = {
                    "cwd": str(cwd),
                    "env": env,
                    "stdin": subprocess.DEVNULL,
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.STDOUT,
                    "text": True,
                    "encoding": "utf-8",
                    "errors": "replace",
                    "bufsize": 1,
                }
                if os.name != "nt":
                    popen_kwargs["start_new_session"] = True
                proc = subprocess.Popen(list(state.preset.cmd), **popen_kwargs)
            except Exception as exc:
                state.status = "failed"
                state.finished_at = self._now_iso()
                state.logs.append(f"[console] Не удалось запустить процесс: {exc}")
                return state.to_dict(include_logs=True)

            state._proc = proc
            state.pid = proc.pid

            thread = threading.Thread(
                target=self._reader_loop,
                args=(state, proc, is_service),
                daemon=True,
            )
            thread.start()
            return state.to_dict(include_logs=True)

    def _reader_loop(self, state: RunState, proc: subprocess.Popen, is_service: bool) -> None:
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    with self._lock:
                        state.logs.append(line.rstrip("\r\n"))
        finally:
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except Exception:
                    pass
        rc = proc.wait()
        with self._lock:
            if state._proc is not proc:
                return
            state.exit_code = rc
            state.finished_at = self._now_iso()
            if state._t0 is not None:
                state.duration_sec = round(time.perf_counter() - state._t0, 2)
            if state.status != "stopped":
                if is_service:
                    state.status = "stopped" if rc == 0 else "failed"
                else:
                    state.status = "passed" if rc == 0 else "failed"
            state._proc = None
            state.pid = None

    def _terminate_proc(self, proc: subprocess.Popen) -> None:
        if proc.poll() is not None:
            return
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                    capture_output=True,
                    timeout=5,
                )
                return
            except Exception:
                pass
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def list_services(self) -> list[dict]:
        with self._lock:
            return [s.to_dict(include_logs=False) for s in self.services.values()]

    def get_service(self, service_id: str) -> dict:
        with self._lock:
            state = self.services.get(service_id)
            if state is None:
                raise KeyError(f"Unknown service: {service_id}")
            return state.to_dict(include_logs=True)

    def start_service(self, service_id: str) -> dict:
        with self._lock:
            state = self.services.get(service_id)
            if state is None:
                raise KeyError(f"Unknown service: {service_id}")
        return self._spawn(state, is_service=True)

    def stop_service(self, service_id: str) -> dict:
        with self._lock:
            state = self.services.get(service_id)
            if state is None:
                raise KeyError(f"Unknown service: {service_id}")
            proc = state._proc
            if proc is None:
                return state.to_dict(include_logs=True)
            state.status = "stopped"
            state.finished_at = self._now_iso()
            if state._t0 is not None:
                state.duration_sec = round(time.perf_counter() - state._t0, 2)
            state._proc = None
            state.pid = None
        self._terminate_proc(proc)
        with self._lock:
            state.logs.append("[console] Процесс остановлен пользователем.")
            return state.to_dict(include_logs=True)

    def list_checks(self) -> list[dict]:
        with self._lock:
            return [c.to_dict(include_logs=False) for c in self.checks.values()]

    def get_check(self, check_id: str) -> dict:
        with self._lock:
            state = self.checks.get(check_id)
            if state is None:
                raise KeyError(f"Unknown check: {check_id}")
            return state.to_dict(include_logs=True)

    def run_check(self, check_id: str) -> dict:
        with self._lock:
            state = self.checks.get(check_id)
            if state is None:
                raise KeyError(f"Unknown check: {check_id}")
        return self._spawn(state, is_service=False)

    def stop_check(self, check_id: str) -> dict:
        with self._lock:
            state = self.checks.get(check_id)
            if state is None:
                raise KeyError(f"Unknown check: {check_id}")
            proc = state._proc
            if proc is None:
                return state.to_dict(include_logs=True)
            state.status = "stopped"
            state.finished_at = self._now_iso()
            if state._t0 is not None:
                state.duration_sec = round(time.perf_counter() - state._t0, 2)
            state._proc = None
            state.pid = None
        self._terminate_proc(proc)
        with self._lock:
            state.logs.append("[console] Проверка остановлена пользователем.")
            return state.to_dict(include_logs=True)

    def stop_all(self) -> None:
        procs: list[subprocess.Popen] = []
        with self._lock:
            for state in (*self.services.values(), *self.checks.values()):
                if state._proc is not None and state._proc.poll() is None:
                    procs.append(state._proc)
                    state.status = "stopped"
                    state._proc = None
                    state.pid = None
        for proc in procs:
            self._terminate_proc(proc)

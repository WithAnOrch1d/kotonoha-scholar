import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError

from kotonoha_api.domain.enums import DocumentFormat
from kotonoha_api.domain.errors import ParseExecutionError
from kotonoha_api.parsing.models import ParseResult
from kotonoha_api.parsing.serialization import ParseResultPayload, parse_result_from_payload
from kotonoha_api.parsing.service import ParsingService


class ParseCancelledError(Exception):
    """The caller requested cancellation while an isolated parser was running."""


class ParseWorkerStoppingError(Exception):
    """The owning application is stopping and must release the running job."""


class DirectParseExecutor:
    """Explicit test executor; production wiring uses IsolatedParseExecutor."""

    def __init__(self, service: ParsingService | None = None) -> None:
        self.service = ParsingService() if service is None else service

    def execute(
        self,
        *,
        source_path: Path,
        document_format: DocumentFormat,
        job_id: UUID,
        should_cancel: Callable[[], bool],
        heartbeat: Callable[[], None],
    ) -> ParseResult:
        del job_id
        if should_cancel():
            raise ParseCancelledError
        heartbeat()
        result = self.service.parse_format(source_path, document_format)
        if should_cancel():
            raise ParseCancelledError
        return result


@dataclass(frozen=True, slots=True)
class IsolationLimits:
    memory_bytes: int
    swap_bytes: int
    output_bytes: int
    task_count: int
    timeout_seconds: int

    def __post_init__(self) -> None:
        if (
            min(
                self.memory_bytes,
                self.output_bytes,
                self.task_count,
                self.timeout_seconds,
            )
            <= 0
        ):
            raise ValueError("parser resource limits must be positive")
        if self.swap_bytes < 0:
            raise ValueError("parser swap limit cannot be negative")


class IsolatedParseExecutor:
    def __init__(
        self,
        *,
        project_root: Path,
        limits: IsolationLimits,
        python_executable: Path | None = None,
        poll_interval_seconds: float = 0.25,
    ) -> None:
        if poll_interval_seconds <= 0:
            raise ValueError("parser poll interval must be positive")
        self.project_root = project_root.resolve()
        self.limits = limits
        self.python_executable = Path(
            sys.executable if python_executable is None else python_executable
        )
        self.poll_interval_seconds = poll_interval_seconds

    def execute(
        self,
        *,
        source_path: Path,
        document_format: DocumentFormat,
        job_id: UUID,
        should_cancel: Callable[[], bool],
        heartbeat: Callable[[], None],
    ) -> ParseResult:
        systemd_run = shutil.which("systemd-run")
        systemctl = shutil.which("systemctl")
        env_executable = shutil.which("env")
        if systemd_run is None or systemctl is None or env_executable is None:
            raise ParseExecutionError("systemd user-unit isolation is unavailable")
        source = source_path.resolve(strict=True)
        unit_name = f"kotonoha-parse-{job_id.hex}.service"
        with tempfile.TemporaryDirectory(prefix="kotonoha-parse-") as temporary_directory:
            temporary_root = Path(temporary_directory)
            output_path = temporary_root / "result.json"
            error_path = temporary_root / "parser.stderr"
            command = self.command(
                systemd_run=systemd_run,
                env_executable=env_executable,
                unit_name=unit_name,
                source_path=source,
                output_path=output_path,
                document_format=document_format,
            )
            environment = {
                key: value
                for key, value in os.environ.items()
                if key
                in {
                    "DBUS_SESSION_BUS_ADDRESS",
                    "LANG",
                    "LC_ALL",
                    "PATH",
                    "TESSDATA_PREFIX",
                    "XDG_RUNTIME_DIR",
                }
            }
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            started = time.monotonic()
            with error_path.open("wb") as error_stream:
                process = subprocess.Popen(
                    command,
                    cwd=self.project_root,
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=error_stream,
                    start_new_session=True,
                )
                try:
                    while process.poll() is None:
                        if should_cancel():
                            raise ParseCancelledError
                        if time.monotonic() - started > self.limits.timeout_seconds + 10:
                            raise ParseExecutionError("isolated parser exceeded its runtime limit")
                        heartbeat()
                        time.sleep(self.poll_interval_seconds)
                except BaseException:
                    if process.poll() is None:
                        self._stop_unit(systemctl, unit_name, process)
                    raise
            if process.returncode != 0:
                message = error_path.read_bytes()[:65_536].decode("utf-8", errors="replace").strip()
                raise ParseExecutionError(message or "isolated parser failed")
            if not output_path.is_file():
                raise ParseExecutionError("isolated parser returned no result")
            if output_path.stat().st_size > self.limits.output_bytes:
                raise ParseExecutionError("isolated parser result exceeded its output limit")
            try:
                raw_payload = json.loads(output_path.read_text(encoding="utf-8"))
                payload = ParseResultPayload.model_validate(raw_payload)
            except (OSError, UnicodeError, json.JSONDecodeError, ValidationError) as error:
                raise ParseExecutionError("isolated parser returned an invalid result") from error
        return parse_result_from_payload(payload)

    def command(
        self,
        *,
        systemd_run: str,
        env_executable: str,
        unit_name: str,
        source_path: Path,
        output_path: Path,
        document_format: DocumentFormat,
    ) -> list[str]:
        child_environment = {
            key: value
            for key, value in os.environ.items()
            if key in {"LANG", "LC_ALL", "PATH", "TESSDATA_PREFIX"}
        }
        child_environment["PYTHONDONTWRITEBYTECODE"] = "1"
        child_environment["TMPDIR"] = str(output_path.parent)
        return [
            systemd_run,
            "--user",
            "--pipe",
            "--wait",
            "--collect",
            "--quiet",
            f"--unit={unit_name}",
            "-p",
            f"MemoryMax={self.limits.memory_bytes}",
            "-p",
            f"MemorySwapMax={self.limits.swap_bytes}",
            "-p",
            f"TasksMax={self.limits.task_count}",
            "-p",
            f"RuntimeMaxSec={self.limits.timeout_seconds}s",
            "-p",
            f"LimitFSIZE={self.limits.output_bytes}",
            "-p",
            "NoNewPrivileges=yes",
            "-p",
            "PrivateNetwork=yes",
            "-p",
            "ProtectSystem=strict",
            "-p",
            "ProtectHome=tmpfs",
            "-p",
            f"BindReadOnlyPaths={self.project_root}",
            "-p",
            f"BindReadOnlyPaths={source_path}",
            "-p",
            f"ReadWritePaths={output_path.parent}",
            "-p",
            "UMask=0077",
            "--",
            env_executable,
            "-i",
            *(f"{key}={value}" for key, value in sorted(child_environment.items())),
            str(self.python_executable.absolute()),
            "-m",
            "kotonoha_api.jobs.parse_worker",
            "--input",
            str(source_path),
            "--format",
            document_format.value,
            "--output",
            str(output_path),
        ]

    @staticmethod
    def _stop_unit(systemctl: str, unit_name: str, process: subprocess.Popen[bytes]) -> None:
        subprocess.run(
            [systemctl, "--user", "stop", unit_name],
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

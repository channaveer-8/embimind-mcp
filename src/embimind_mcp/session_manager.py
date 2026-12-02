
import contextlib
import json
import os
import signal
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import config


class TargetLockError(RuntimeError):
    """Raised when another conflicting operation already holds the target lock."""


class SessionManager:

    def __init__(self):
        self.openocd = None
        self.gdb = None
        self.session_id: str = str(uuid.uuid4())
        self.created_at: str = datetime.now(timezone.utc).isoformat()
        self.board: str | None = None
        self.target_mcu: str | None = None
        self.interface_config: str | None = None
        self.target_config: str | None = None
        self.transport: str | None = None
        self.adapter_type: str | None = None
        self.loaded_elf: str | None = None
        self.state_file: Path = config.APP_DIR / "session.json"
        self._lock_guard = threading.Lock()
        self._active_targets: dict[str, str] = {}

    def _save_state(self) -> None:
        """Persist active process PIDs and session metadata."""
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "session_id": self.session_id,
                "created_at": self.created_at,
                "board": self.board,
                "target_mcu": self.target_mcu,
                "interface_config": self.interface_config,
                "target_config": self.target_config,
                "transport": self.transport,
                "adapter_type": self.adapter_type,
                "loaded_elf": self.loaded_elf,
                "openocd_pid": self.openocd.pid if self.is_running(self.openocd) else None,
                "openocd_exe": str(config.OPENOCD_EXE) if self.is_running(self.openocd) else None,
                "gdb_pid": self.gdb.pid if self.is_running(self.gdb) else None,
                "gdb_exe": str(config.GDB_EXE) if self.is_running(self.gdb) else None,
            }
            self.state_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except OSError:
            pass

    @staticmethod
    def _is_expected_process(pid: int, expected_substrings: tuple[str, ...]) -> bool:
        """Verify that *pid* belongs to an expected OpenOCD/GDB process before signaling."""
        try:
            if os.name == "nt":
                res = subprocess.run(
                    ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                out = (res.stdout or "").lower()
                return any(name in out for name in expected_substrings)
            proc_comm = Path(f"/proc/{pid}/comm")
            if proc_comm.is_file():
                name = proc_comm.read_text(encoding="utf-8", errors="ignore").lower()
                return any(sub in name for sub in expected_substrings)
        except Exception:
            return False
        return False

    @staticmethod
    def _terminate_pid(pid: int, expected_substrings: tuple[str, ...]) -> bool:
        """Terminate a tracked PID only after validating its process identity."""
        if not SessionManager._is_expected_process(pid, expected_substrings):
            return False
        try:
            if os.name == "nt":
                res = subprocess.run(
                    ["taskkill", "/PID", str(pid), "/F"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                return res.returncode == 0
            os.kill(pid, signal.SIGTERM)
            return True
        except Exception:
            return False

    def cleanup_orphans(self) -> dict:
        """Terminate any verified OpenOCD/GDB PIDs left over from a previous session."""
        cleaned = {"openocd_pid": None, "gdb_pid": None, "skipped_unverified": []}
        if not self.state_file.is_file():
            return cleaned
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
        except Exception:
            return cleaned

        checks = (
            ("openocd_pid", self.openocd, ("openocd",)),
            ("gdb_pid", self.gdb, ("arm-none-eabi-gdb", "gdb")),
        )
        for key, proc, expected in checks:
            pid = data.get(key)
            if isinstance(pid, int) and (proc is None or proc.pid != pid):
                if self._terminate_pid(pid, expected):
                    cleaned[key] = pid
                else:
                    cleaned["skipped_unverified"].append(pid)
        self._save_state()
        return cleaned

    def acquire_target_lock(self, target_name: str, operation: str, timeout: float = 0.0) -> None:
        """Acquire an exclusive operation lock for *target_name*."""
        key = target_name.strip().lower() or "default"
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            with self._lock_guard:
                holder = self._active_targets.get(key)
                if holder is None:
                    self._active_targets[key] = operation
                    return
            if time.monotonic() >= deadline:
                raise TargetLockError(
                    f"Target '{target_name}' is busy with '{holder}'; cannot start '{operation}'."
                )
            time.sleep(0.05)

    def release_target_lock(self, target_name: str) -> None:
        """Release the operation lock for *target_name*."""
        key = target_name.strip().lower() or "default"
        with self._lock_guard:
            self._active_targets.pop(key, None)

    @contextlib.contextmanager
    def target_operation(self, target_name: str, operation: str, timeout: float = 0.0):
        self.acquire_target_lock(target_name, operation, timeout=timeout)
        try:
            yield
        finally:
            self.release_target_lock(target_name)

    def get_active_operations(self) -> dict[str, str]:
        with self._lock_guard:
            return dict(self._active_targets)

    def recover_session(self) -> dict:
        """Inspect persisted session state, clean up stale entries, and report live status."""
        persisted = None
        if self.state_file.is_file():
            try:
                persisted = json.loads(self.state_file.read_text(encoding="utf-8"))
            except Exception:
                persisted = None

        live_openocd = self.is_running(self.openocd)
        live_gdb = self.is_running(self.gdb)
        cleaned = self.cleanup_orphans()

        return {
            "session_id": self.session_id,
            "created_at": self.created_at,
            "openocd_running": live_openocd,
            "gdb_running": live_gdb,
            "board": self.board if live_openocd else None,
            "target_mcu": self.target_mcu if live_openocd else None,
            "persisted_previous": persisted,
            "cleaned_orphans": cleaned,
        }

    # --------------------------------
    # Start OpenOCD
    # --------------------------------

    def start_openocd(self, command):
        """Start OpenOCD in a detached process without inheriting MCP STDIO."""

        if self.is_running(self.openocd):
            raise RuntimeError("OpenOCD is already running")

        if os.name == "nt":
            self.openocd = subprocess.Popen(
                command,
                creationflags=subprocess.CREATE_NEW_CONSOLE,
            )
        else:
            self.openocd = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        self._save_state()

        return self.openocd.pid

    # --------------------------------
    # Start GDB
    # --------------------------------

    def start_gdb(self, command):
        """Start GDB with pipes for MCP communication."""

        if self.is_running(self.gdb):
            raise RuntimeError("GDB is already running")

        self.gdb = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1
        )

        return self.gdb.pid

    # --------------------------------
    # Process status
    # --------------------------------

    @staticmethod
    def is_running(process):
        """Check whether a process is running."""

        return (
            process is not None
            and process.poll() is None
        )

    def get_status(self):
        """Get OpenOCD and GDB status."""

        return {
            "openocd": self.is_running(self.openocd),
            "gdb": self.is_running(self.gdb)
        }

    # --------------------------------
    # Stop individual processes
    # --------------------------------

    @staticmethod
    def stop_process(process, timeout=5):
        """Terminate a process and close its pipes."""

        if process is None:
            return

        if process.poll() is None:
            process.terminate()

            try:
                process.wait(timeout=timeout)

            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

        # Close stdin/stdout/stderr if available
        for stream in (
            process.stdin,
            process.stdout,
            process.stderr
        ):
            if stream is not None and not stream.closed:
                stream.close()

    # --------------------------------
    # Stop GDB
    # --------------------------------

    def stop_gdb(self):
        """Stop GDB process."""

        self.stop_process(self.gdb)
        self.gdb = None
        self._save_state()

    # --------------------------------
    # Stop OpenOCD
    # --------------------------------

    def clear_openocd_metadata(self) -> None:
        """Clear active OpenOCD runtime metadata."""
        self.board = None
        self.target_mcu = None
        self.interface_config = None
        self.target_config = None
        self.transport = None
        self.adapter_type = None

    def stop_openocd(self):
        """Stop OpenOCD process."""

        self.stop_process(self.openocd)
        self.openocd = None
        self.clear_openocd_metadata()
        self._save_state()

    # --------------------------------
    # Close all sessions
    # --------------------------------

    def close(self):
        """Terminate all active processes."""

        self.stop_gdb()
        self.stop_openocd()


session_manager = SessionManager()

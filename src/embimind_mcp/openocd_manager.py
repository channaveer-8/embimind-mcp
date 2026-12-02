
import json
import os
import socket
import threading
import time
from pathlib import Path

from . import config
from . import target_database
from .session_manager import session_manager


class OpenOCDManager:

    def __init__(self):
        self.rpc_host = "127.0.0.1"
        env_port = os.environ.get("EMBIMIND_OPENOCD_PORT", "6666")
        self.rpc_port = int(env_port) if env_port.isdigit() else 6666
        self.rpc_socket = None
        self.rpc_lock = threading.Lock()
        self._catalogue_cache: dict | None = None
        self.current_board: str | None = None
        self.current_interface: str | None = None
        self.current_target_config: str | None = None
        self.current_transport: str | None = None
        self.current_adapter: str | None = None

        self.catalogue_path = (
            Path(__file__).parent
            / "command_catalog"
            / "openocd_commands.json"
        )

    # Start OpenOCD

    def start_openocd(self, board_name: str) -> dict:
        """Start OpenOCD using the registered board configuration."""

        if session_manager.is_running(session_manager.openocd):
            raise RuntimeError("OpenOCD is already running")

        target = target_database.verify_target(board_name)

        command = [
            str(config.OPENOCD_EXE),
            "-s", str(config.OPENOCD_SCRIPTS),
            "-f", target["interface_path"],
            "-c", f"transport select {target['transport']}",
            "-f", target["target_path"],
            "-c", f"tcl_port {self.rpc_port}"
        ]

        pid = session_manager.start_openocd(command)

        try:
            self._connect_rpc()
        except Exception:
            session_manager.stop_openocd()
            self._clear_active_metadata()
            raise

        self.current_board = board_name
        self.current_interface = target.get("interface")
        self.current_target_config = target.get("target")
        self.current_transport = target.get("transport")
        self.current_adapter = target.get("debugger")

        session_manager.board = board_name
        session_manager.interface_config = self.current_interface
        session_manager.target_config = self.current_target_config
        session_manager.transport = self.current_transport
        session_manager.adapter_type = self.current_adapter
        session_manager._save_state()

        return {
            "status": "started",
            "board": board_name,
            "pid": pid,
            "interface": self.current_interface,
            "target_config": self.current_target_config,
            "transport": self.current_transport,
            "command": command
        }

    def _clear_active_metadata(self) -> None:
        self.current_board = None
        self.current_interface = None
        self.current_target_config = None
        self.current_transport = None
        self.current_adapter = None

    # OpenOCD Status

    def get_openocd_status(self) -> dict:
        """Check OpenOCD process status."""
        running = session_manager.is_running(session_manager.openocd)
        if not running:
            if self.rpc_socket is not None:
                try:
                    self.rpc_socket.close()
                except OSError:
                    pass
                self.rpc_socket = None
            self._clear_active_metadata()
            session_manager.clear_openocd_metadata()

        return {
            "running": running,
            "pid": session_manager.openocd.pid if running and session_manager.openocd else None,
            "board": self.current_board if running else None,
            "interface": self.current_interface if running else None,
            "target_config": self.current_target_config if running else None,
            "transport": self.current_transport if running else None,
            "adapter_type": self.current_adapter if running else None,
            "rpc_connected": self.rpc_socket is not None,
        }

    # Stop OpenOCD

    def stop_openocd(self) -> None:
        """Stop the OpenOCD process."""

        if session_manager.openocd is None:
            raise RuntimeError("OpenOCD has not been started")

        if self.rpc_socket:
            try:
                self.rpc_socket.close()
            except OSError:
                pass
            self.rpc_socket = None

        self._clear_active_metadata()
        session_manager.stop_openocd()

    # Connect to OpenOCD Tcl RPC

    def _connect_rpc(self, timeout: int = 10):
        """Establish connection with OpenOCD Tcl RPC server."""

        start_time = time.time()

        while time.time() - start_time < timeout:

            if not session_manager.is_running(session_manager.openocd):
                raise RuntimeError("OpenOCD process terminated")

            try:
                self.rpc_socket = socket.create_connection(
                    (self.rpc_host, self.rpc_port),
                    timeout=1
                )
                self.rpc_socket.settimeout(10)
                return

            except OSError:
                time.sleep(0.2)

        raise TimeoutError("Unable to connect to OpenOCD Tcl RPC")

    # Execute OpenOCD Command

    def execute_command(self, command: str) -> dict:
        """Send a Tcl command to OpenOCD and return its response."""

        if not session_manager.is_running(session_manager.openocd):
            raise RuntimeError("OpenOCD is not running")

        if not command or not command.strip():
            raise ValueError("Command cannot be empty")

        with self.rpc_lock:
            if self.rpc_socket is None:
                self._connect_rpc()
            try:
                self.rpc_socket.sendall(
                    command.encode("utf-8") + b"\x1a"
                )

                response = bytearray()

                while b"\x1a" not in response:
                    data = self.rpc_socket.recv(4096)
                    if not data:
                        self.rpc_socket.close()
                        self.rpc_socket = None
                        raise ConnectionError(
                            f"OpenOCD RPC connection closed while executing '{command}'."
                        )
                    response.extend(data)
            except TimeoutError as exc:
                raise TimeoutError(
                    f"OpenOCD RPC timed out while executing '{command}'."
                ) from exc
            except OSError as exc:
                if self.rpc_socket is not None:
                    try:
                        self.rpc_socket.close()
                    except OSError:
                        pass
                    self.rpc_socket = None
                raise ConnectionError(
                    f"OpenOCD RPC error while executing '{command}': {exc}"
                ) from exc

            result = response.partition(b"\x1a")[0]
            text = result.decode("utf-8", errors="replace").strip()
            lowered = text.lower()
            is_error = any(
                marker in lowered
                for marker in (
                    "** verify failed **",
                    "** programming failed **",
                    "invalid command name",
                    "wrong # args",
                    "runtime error",
                    "error:",
                )
            )
            cmd_head = command.strip().split()[0].lower()
            expects_output = cmd_head in {
                "mdw",
                "mdh",
                "mdb",
                "reg",
                "targets",
                "version",
            } or command.strip().lower().startswith(("flash banks", "flash probe"))
            if not is_error and expects_output and not text:
                return {
                    "success": False,
                    "error_code": "TARGET_COMMUNICATION_ERROR",
                    "command": command,
                    "response": text,
                    "error": (
                        f"OpenOCD command '{command}' returned an empty response; "
                        "target or debug adapter may be disconnected."
                    ),
                }
            payload = {
                "success": not is_error,
                "command": command,
                "response": text,
            }
            if is_error:
                payload["error"] = text
            return payload

    # Search OpenOCD Command Catalogue

    def search_commands(self, query: str) -> list:
        """Search commands in the OpenOCD JSON catalogue."""

        if not query or not query.strip():
            raise ValueError("Search query cannot be empty")

        if self._catalogue_cache is None:
            with self.catalogue_path.open("r", encoding="utf-8") as file:
                self._catalogue_cache = json.load(file)
        catalogue = self._catalogue_cache

        query = query.lower().strip()

        results = []

        for entry in catalogue["entries"]:

            searchable_text = " ".join([
                entry.get("name", ""),
                entry.get("syntax", ""),
                entry.get("description", ""),
                entry.get("category", ""),
                entry.get("subcategory", "")
            ]).lower()

            if query in searchable_text:
                results.append(entry)

        return results


# Shared manager instance
openocd_manager = OpenOCDManager()

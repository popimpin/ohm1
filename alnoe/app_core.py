"""Application state and in-process server lifecycle for the Ohm1 PC window."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, Callable, Optional

from alnoe.one_port import AlreadyRunning, is_port_in_use
from alnoe.agent_door import AgentDoor, DEFAULT_DOOR_PORT
from alnoe.bridge.agy import AgyBridge, DEFAULT_BRAIN_DIR
from alnoe.bridge.ollama import DEFAULT_OLLAMA_URL, OllamaBridge, ollama_answers
from alnoe.devices import atomic_write_devices, load_devices
from alnoe.permissions import from_saved as permissions_from_saved, safest_defaults
from alnoe.server import AlnoeServer, tailscale_ipv4
from alnoe.tls import ensure_cert, private_dir, restrict_to_user
from alnoe.vendor.qrcodegen import QrCode


def _timestamp(value: Any, missing: str) -> str:
    if not isinstance(value, (int, float)):
        return missing
    try:
        return datetime.fromtimestamp(float(value)).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return missing


def user_environment() -> Dict[str, str]:
    """The user's saved environment variables (HKCU\Environment), with %VAR% references expanded.

    Programs started from the Start menu inherit Explorer's environment from when Explorer started, so a variable the
    user saved later (for example the key Codex needs for its model provider) never reaches them. Empty when not on
    Windows or when the key cannot be read."""
    if os.name != "nt":
        return {}
    import winreg
    found: Dict[str, str] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            index = 0
            while True:
                try:
                    name, value, kind = winreg.EnumValue(key, index)
                except OSError:
                    break
                index += 1
                if isinstance(value, str):
                    found[name] = os.path.expandvars(value) if kind == winreg.REG_EXPAND_SZ else value
    except OSError:
        return {}
    return found


def child_env(reader=None) -> Dict[str, str]:
    """This process's environment plus any saved user variable it is missing. Never overwrites what is set."""
    env = dict(os.environ)
    upper = {k.upper() for k in env}
    for name, value in (reader or user_environment)().items():
        if name.upper() not in upper:
            env[name] = value
    return env


class AppController:
    def __init__(self, state_dir: Path, *, port: int = 8765,
                 tailscale_lookup: Callable[[], str] = tailscale_ipv4,
                 agy_brain_dir: Optional[Path] = None,
                 ollama_url: Optional[str] = None) -> None:
        self.state_dir = Path(state_dir)
        private_dir(self.state_dir)             # the window and `python -m alnoe` both come through here
        self._requested_port = int(port)
        self.port = self._requested_port
        self._tailscale_lookup = tailscale_lookup
        self._agy_brain_dir = (
            Path(agy_brain_dir)
            if agy_brain_dir is not None
            else (DEFAULT_BRAIN_DIR if self.state_dir.resolve() == (Path.home() / ".ohm-alnoe").resolve() else None)
        )
        is_home = self.state_dir.resolve() == (Path.home() / ".ohm-alnoe").resolve()
        self._ollama_url = ollama_url if ollama_url is not None else (DEFAULT_OLLAMA_URL if is_home else None)
        self._ollama_bridge: Optional[OllamaBridge] = None
        self._settings = self._load_settings()
        self._lock = threading.RLock()
        self._server: Optional[AlnoeServer] = None
        self._server_thread: Optional[threading.Thread] = None
        self._door: Optional[AgentDoor] = None
        self._bridge: Any = None
        self._agy_bridge: Any = None
        self._host: Optional[str] = None
        self._running_mode: Optional[str] = None

    def _load_settings(self) -> dict[str, Any]:
        settings: dict[str, Any] = {
            "project_dir": None,
            "mode": "local",
            "autostart": False,
            "permissions": safest_defaults(),
        }
        try:
            saved = json.loads((self.state_dir / "app.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return settings
        if not isinstance(saved, dict):
            return settings
        perms = permissions_from_saved(saved)
        settings["permissions"] = perms
        settings["mode"] = "local" if perms["reach"] == "this_pc" else "tailscale"
        project_dir = saved.get("project_dir")
        if isinstance(project_dir, str) and project_dir:
            settings["project_dir"] = project_dir
        if isinstance(saved.get("ollama_model"), str) and saved["ollama_model"].strip():
            settings["ollama_model"] = saved["ollama_model"].strip()
        local = saved.get("local_model")
        if isinstance(local, dict) and local.get("api") in ("ollama", "openai") and isinstance(local.get("url"), str):
            settings["local_model"] = {"api": local["api"], "url": local["url"].strip(),
                                       "model": local.get("model") if isinstance(local.get("model"), str) else None}
        settings["autostart"] = saved.get("autostart") is True
        return settings

    def _save_settings(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        path = self.state_dir / "app.json"
        descriptor, temp_name = tempfile.mkstemp(prefix=".app.json.", suffix=".tmp", dir=str(self.state_dir))
        temp_path = Path(temp_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as temp_file:
                json.dump(self._settings, temp_file, indent=2)
                temp_file.write("\n")
                temp_file.flush()
                os.fsync(temp_file.fileno())
            os.chmod(temp_path, 0o600)
            restrict_to_user(temp_path)
            os.replace(temp_path, path)
        finally:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass

    def settings(self) -> dict:
        return dict(self._settings)

    def set_project_dir(self, path: str) -> None:
        folder = Path(path).expanduser()
        if not folder.is_dir():
            raise ValueError("Project folder must be an existing folder.")
        self._settings["project_dir"] = str(folder)
        self._save_settings()

    def permissions(self) -> dict[str, Any]:
        perms = self._settings.get("permissions")
        if not isinstance(perms, dict):
            return safest_defaults()
        return permissions_from_saved({"permissions": perms})

    def _freedom_for(self, agent: str) -> Optional[str]:
        """Each agent's freedom tier as saved now (read per card, so a Settings change applies at once)."""
        perms = self.permissions()
        if agent == "agy":
            return (perms.get("agy") or {}).get("freedom")
        return (perms.get("agents") or {}).get(agent)

    def set_permissions(self, raw: dict[str, Any]) -> dict[str, Any]:
        merged = dict(raw or {}, chosen=True)
        if "agy" not in merged:
            merged["agy"] = self.permissions()["agy"]
        perms = permissions_from_saved({"permissions": merged})
        perms["chosen"] = True
        self._settings["permissions"] = perms
        self._settings["mode"] = "local" if perms["reach"] == "this_pc" else "tailscale"
        self._save_settings()
        return self.permissions()

    def set_mode(self, mode: str) -> None:
        if mode not in {"tailscale", "local"}:
            raise ValueError("Route must be 'tailscale' or 'local'.")
        self._settings["mode"] = mode
        perms = self.permissions()
        perms["reach"] = "this_pc" if mode == "local" else "tailscale"
        perms["chosen"] = True
        self._settings["permissions"] = perms
        self._save_settings()

    def set_autostart(self, enabled: bool) -> None:
        """Start remembers "keep running", Stop forgets it; launch starts again when it is remembered."""
        self._settings["autostart"] = bool(enabled)
        self._save_settings()

    def try_autostart(self) -> tuple[bool, Optional[str]]:
        """Start if "keep running" was remembered. Never raises: (started, plain reason it did not)."""
        if not self._settings.get("autostart"):
            return False, None
        if self._server is not None:
            return True, None
        try:
            self.start()
        except Exception as exc:
            return False, str(exc) or type(exc).__name__
        return True, None

    def start(self) -> dict:
        with self._lock:
            if self._server is not None:
                return self.status()
            perms = self.permissions()
            mode = "local" if perms["reach"] == "this_pc" else "tailscale"
            host = self._tailscale_lookup() if perms["reach"] == "tailscale" else "127.0.0.1"
            server: Optional[AlnoeServer] = None
            thread: Optional[threading.Thread] = None
            door: Optional[AgentDoor] = None
            bridge: Any = None
            agy_bridge: Optional[AgyBridge] = None
            try:
                server = AlnoeServer(
                    host=host,
                    port=self._requested_port,
                    devices_path=self.state_dir / "devices.json",
                    identity_path=self.state_dir / "server_id",
                    thread_path=self.state_dir / "thread.json",
                    sessions_path=self.state_dir / "sessions.json",
                    tls=ensure_cert(self.state_dir),
                    project_dir=self._settings.get("project_dir"),
                )
                self._server = server
                server.freedom_for = self._freedom_for
                self._host = host
                self._running_mode = mode
                self.port = server.server_port
                thread = threading.Thread(target=server.serve_forever, name="ohm1-pc-server", daemon=True)
                self._server_thread = thread
                thread.start()
                try:
                    door = AgentDoor(
                        server,
                        self.state_dir,
                        host="127.0.0.1",
                        port=DEFAULT_DOOR_PORT,
                        policy=self.permissions,
                    )
                    door.start()
                except OSError:
                    door = AgentDoor(
                        server,
                        self.state_dir,
                        host="127.0.0.1",
                        port=0,
                        policy=self.permissions,
                    )
                    door.start()
                self._door = door
                project_dir = self._settings.get("project_dir")
                agy_cfg = perms.get("agy") or {}
                agy_use = agy_cfg.get("use", "off")
                if agy_use == "cli":
                    from alnoe.bridge.agy_acp import AgyAcpBridge, find_agy

                    if not project_dir:
                        server.post_agent(
                            "agy",
                            kind="status",
                            text="Choose a project folder so agy knows where to work.",
                            sender="agy",
                        )
                    else:
                        agy_exe = find_agy()
                        if not agy_exe:
                            server.post_agent(
                                "agy",
                                kind="status",
                                text="agy CLI not found on this PC. Install it, or choose Not used in Settings.",
                                sender="agy",
                            )
                        else:
                            agy_bridge = AgyAcpBridge(
                                server,
                                cwd=project_dir,
                                freedom=agy_cfg.get("freedom", "changes"),
                                session_path=self.state_dir / "agy_session.json",
                                env=child_env(reader=lambda: user_environment()),
                            )
                            self._agy_bridge = agy_bridge
                            server.register_bridge("agy", agy_bridge)
                            agy_bridge.start()
                elif agy_use == "ide" and os.name == "nt" and self._agy_brain_dir is not None and self._agy_brain_dir.is_dir():
                    agy_bridge = AgyBridge(
                        server,
                        self._agy_brain_dir,
                        allow_typing=perms["phone_types_into_agy"],
                    )
                    self._agy_bridge = agy_bridge
                    server.register_bridge("agy", agy_bridge)
                    agy_bridge.start()
                local = self._settings.get("local_model")
                if local:
                    local_api, local_url, local_name = local["api"], local["url"], local.get("model")
                else:
                    local_api, local_url, local_name = "ollama", self._ollama_url, self._settings.get("ollama_model")
                if local_url and ollama_answers(local_url, api=local_api):
                    ollama_bridge = OllamaBridge(server, base_url=local_url, model=local_name, api=local_api)
                    self._ollama_bridge = ollama_bridge
                    server.register_bridge("ollama", ollama_bridge)
                    ollama_bridge.start()
                if project_dir:
                    from alnoe.bridge.codex_appserver import CodexBridge

                    bridge = CodexBridge(
                        server,
                        cwd=project_dir,
                        env=child_env(reader=lambda: user_environment()),
                        freedom=perms["agents"]["codex"],
                    )
                    self._bridge = bridge
                    server.register_bridge("codex", bridge)
                    bridge.start()
            except Exception as exc:
                if bridge is not None:
                    bridge.stop()
                if agy_bridge is not None:
                    agy_bridge.stop()
                if door is not None:
                    door.stop()
                if server is not None and thread is not None and thread.is_alive():
                    server.shutdown()
                    thread.join(timeout=5)
                if server is not None:
                    server.server_close()
                self._server = None
                self._server_thread = None
                self._door = None
                self._bridge = None
                self._agy_bridge = None
                self._ollama_bridge = None
                self._host = None
                self._running_mode = None
                self.port = self._requested_port
                if server is None and is_port_in_use(exc):
                    raise AlreadyRunning() from exc   # another Ohm1 holds the phone's port
                raise
            return self.status()

    def stop(self) -> dict:
        with self._lock:
            server = self._server
            thread = self._server_thread
            door = self._door
            bridge = self._bridge
            agy_bridge = self._agy_bridge
            self._server = None
            self._server_thread = None
            self._door = None
            self._bridge = None
            self._agy_bridge = None
            self._ollama_bridge = None
            self._host = None
            self._running_mode = None
            self.port = self._requested_port
            if bridge is not None:
                bridge.stop()
            if agy_bridge is not None:
                agy_bridge.stop()
            if door is not None:
                door.stop()
            if server is not None:
                if thread is not None and thread.is_alive():
                    server.shutdown()
                server.server_close()
                if thread is not None:
                    thread.join(timeout=5)
            return self.status()

    def status(self) -> dict:
        running = self._server is not None
        mode = self._running_mode if running else self._settings["mode"]
        return {
            "running": running,
            "mode": mode,
            "address_kind": "Tailscale" if mode == "tailscale" else "This PC only",
            "project_dir": self._settings.get("project_dir"),
            "phones": len(self.phones()),
        }

    def new_pair_code(self) -> dict:
        with self._lock:
            server = self._server
            host = self._host
            if server is None or host is None:
                raise RuntimeError("Start Ohm1 first.")
            base_url = f"https://{host}:{server.server_port}"
            payload = server.qr_store.issue_qr_payload(
                base_url,
                server_id=server.server_id,
                tls_pin=server.tls_pin,
            )
        qr = QrCode.encode_text(payload, QrCode.Ecc.MEDIUM)
        size = qr.get_size()
        return {
            "payload": payload,
            "expires_at": float(json.loads(payload)["expires_at"]),
            "matrix": [[qr.get_module(x, y) for x in range(size)] for y in range(size)],
        }

    def _device_map(self) -> dict:
        server = self._server
        if server is None:
            return load_devices(self.state_dir / "devices.json")
        with server.lock:
            server._reload_devices_if_changed_locked()
            return {digest: dict(meta) for digest, meta in server._devices.items()}

    def phones(self) -> list[dict]:
        entries = [meta for meta in self._device_map().values() if isinstance(meta, dict)]
        entries.sort(key=lambda meta: float(meta.get("paired_at") or 0), reverse=True)
        return [
            {
                "device_id": str(meta.get("device_id") or "unknown"),
                "device_name": str(meta.get("device_name") or "Ohm1"),
                "paired": _timestamp(meta.get("paired_at"), "unknown"),
                "last_seen": _timestamp(meta.get("last_seen"), "never"),
                "can_sign_in": "yes" if meta.get("sign_key") else "no",
            }
            for meta in entries
        ]

    def remove_phone(self, device_id: str) -> None:
        server = self._server
        if server is not None:
            with server.lock:
                server._reload_devices_if_changed_locked()
                known = any(meta.get("device_id") == device_id for meta in server._devices.values())
                if not known:
                    raise KeyError(device_id)
                server.forget_device(device_id)
            return

        path = self.state_dir / "devices.json"
        devices = load_devices(path)
        match = next(
            (digest for digest, meta in devices.items() if meta.get("device_id") == device_id),
            None,
        )
        if match is None:
            raise KeyError(device_id)
        del devices[match]
        atomic_write_devices(path, devices)

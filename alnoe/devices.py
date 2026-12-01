"""Manage phones paired with the Ohm-Alnoe PC server."""
from __future__ import annotations

import argparse
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from alnoe.tls import restrict_to_user


DeviceMap = Dict[str, Dict[str, Any]]


def load_devices(path: Path) -> DeviceMap:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def atomic_write_devices(path: Path, devices: DeviceMap) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    temp_path = Path(temp_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as temp_file:
            json.dump(devices, temp_file, indent=2)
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


def _timestamp(value: Any, missing: str = "unknown") -> str:
    if not isinstance(value, (int, float)):
        return missing
    try:
        return datetime.fromtimestamp(float(value)).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return missing


def list_devices(state_dir: Path) -> None:
    devices = load_devices(state_dir / "devices.json")
    entries = [meta for meta in devices.values() if isinstance(meta, dict)]
    if not entries:
        print("No paired phones.")
        return
    entries.sort(key=lambda meta: float(meta.get("paired_at") or 0), reverse=True)
    for meta in entries:
        device_id = str(meta.get("device_id") or "unknown")
        name = str(meta.get("device_name") or "Ohm1")
        paired = _timestamp(meta.get("paired_at"))
        last_seen = _timestamp(meta.get("last_seen"), "never")
        can_sign_in = "yes" if meta.get("sign_key") else "no"
        print(f"{device_id}  {name}  paired {paired}  last seen {last_seen}  can sign in: {can_sign_in}")


def remove_device(state_dir: Path, device_id: str) -> int:
    path = state_dir / "devices.json"
    devices = load_devices(path)
    match: Optional[str] = next(
        (digest for digest, meta in devices.items()
         if isinstance(meta, dict) and meta.get("device_id") == device_id),
        None,
    )
    if match is None:
        print(f"No paired phone with id {device_id}.")
        return 1
    name = str(devices[match].get("device_name") or "Ohm1")
    del devices[match]
    atomic_write_devices(path, devices)
    print(f"Removed {device_id} ({name}).")
    return 0


def remove_stale_devices(state_dir: Path) -> int:
    path = state_dir / "devices.json"
    devices = load_devices(path)
    stale = [digest for digest, meta in devices.items()
             if not isinstance(meta, dict) or not meta.get("sign_key")]
    if stale:
        for digest in stale:
            del devices[digest]
        atomic_write_devices(path, devices)
    count = len(stale)
    print(f"Removed {count} stale paired phone{'s' if count != 1 else ''}.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="List and remove phones paired with Ohm1")
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list", help="List paired phones")
    list_parser.add_argument("--state-dir", type=Path, default=Path.home() / ".ohm-alnoe")

    remove_parser = subparsers.add_parser("remove", help="Remove a phone or all stale entries")
    remove_parser.add_argument("device_id", nargs="?")
    remove_parser.add_argument("--stale", action="store_true", help="Remove entries that cannot sign in")
    remove_parser.add_argument("--state-dir", type=Path, default=Path.home() / ".ohm-alnoe")

    args = parser.parse_args()
    if args.command == "list":
        list_devices(args.state_dir)
        return 0
    if args.stale:
        if args.device_id is not None:
            remove_parser.error("device_id and --stale are mutually exclusive")
        return remove_stale_devices(args.state_dir)
    if args.device_id is None:
        remove_parser.error("provide a device_id or --stale")
    return remove_device(args.state_dir, args.device_id)


if __name__ == "__main__":
    raise SystemExit(main())

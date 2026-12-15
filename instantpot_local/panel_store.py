"""Saved cooker address for the panel."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

from .credentials import default_path as credentials_path


def default_path() -> Path:
    return credentials_path().with_name("panel.json")


def load_panel(path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    target = path or default_path()
    try:
        document = json.loads(target.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError, json.JSONDecodeError):
        return None
    host = document.get("host")
    if not isinstance(host, str) or not host:
        return None
    return {
        "host": host,
        "device_id": document.get("device_id"),
        "mac": document.get("mac") or None,
        "protocol": document.get("protocol"),
        "ssid": document.get("ssid") or None,
    }


def clear_panel(path: Optional[Path] = None) -> None:
    target = path or default_path()
    try:
        target.unlink()
    except FileNotFoundError:
        pass


def save_panel(record: dict[str, Any], path: Optional[Path] = None) -> Path:
    target = path or default_path()
    document = {
        "host": record["host"],
        "device_id": record.get("device_id"),
        "mac": record.get("mac"),
        "protocol": record.get("protocol"),
        "ssid": record.get("ssid"),
    }
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(document, stream, indent=2, sort_keys=True)
            stream.write("\n")
        os.replace(temporary, target)
        target.chmod(0o600)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return target

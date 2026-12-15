"""Send the home Wi-Fi to a cooker that is already on its setup network.

The computer must join Instant_Pot_[serial] first. This module cannot
switch Wi-Fi. It talks to 192.168.1.1 once that join has happened.
"""

from __future__ import annotations

import json
import os
import secrets
import string
import time
from pathlib import Path
from typing import Any, Callable, Optional

from .credentials import default_path, save_bootstrap_key
from .sst import (
    CMD_SET_SECRET,
    CMD_WIFI,
    DEFAULT_HOST,
    DEFAULT_PORT,
    RSP_SET_SECRET,
    RSP_WIFI,
    SSTSocket,
    build_frame,
    build_hello,
    discover_ap,
    new_random_code,
    secret_payload,
    wifi_payload,
)
from .transport import derive_wifi_key


class NeedsSecret(ValueError):
    """The cooker still has a Secret Key this computer does not know."""


# Shown when the setup network does not answer. The page cannot switch Wi-Fi.
_JOIN_HINT = (
    "The cooker did not answer. Join its Instant_Pot_[serial] network. "
    "On a Mac, open System Settings, then Wi-Fi. "
    "On Windows, open Settings, then Network & internet, then Wi-Fi. "
    "The cooker’s Wi-Fi password is 12345678."
)


def send_home_wifi(
    ssid: str,
    password: str,
    secret: str,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    timeout: float = 8.0,
    credentials_path=None,
    socket_cls: Callable[..., Any] = SSTSocket,
    discover_fn: Callable[..., Any] = discover_ap,
    post_wait: float = 1.0,
) -> dict[str, Any]:
    ssid = ssid.strip()
    if not ssid:
        raise ValueError("Enter the home Wi-Fi name. It has to be the 2.4 GHz network.")
    if not password:
        raise ValueError("Enter the home Wi-Fi password")
    supplied = secret.strip()
    if supplied:
        _check_secret(supplied)

    mac = _discover_mac(discover_fn, host, min(timeout, 2.0))
    chosen = supplied or (_load_secret(mac, credentials_path) if mac is not None else "")
    generated = False
    if not chosen:
        chosen = _new_secret()
        generated = True
    try:
        accepted = _configure(socket_cls, host, port, timeout, ssid, password, chosen, post_wait)
    except NeedsSecret:
        if supplied or generated:
            raise
        chosen = _new_secret()
        accepted = _configure(socket_cls, host, port, timeout, ssid, password, chosen, post_wait)
    key_saved = False
    if mac is not None:
        save_bootstrap_key(
            mac.hex(), ssid, derive_wifi_key(ssid, password, mac), credentials_path,
        )
        _save_secret(mac, chosen, credentials_path)
        key_saved = True
    return {
        "accepted": accepted,
        "ssid": ssid,
        "mac": ":".join(f"{byte:02x}" for byte in mac) if mac else None,
        "key_saved": key_saved,
    }


def _check_secret(secret: str) -> None:
    try:
        secret_payload(secret)
    except ValueError as exc:
        raise ValueError(_secret_message(str(exc))) from exc


def _new_secret() -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(16))


def _secret_store(credentials_path) -> Path:
    base = Path(credentials_path) if credentials_path else default_path()
    return base.with_name("setup-secrets.json")


def _load_secret(mac: bytes, credentials_path) -> str:
    try:
        document = json.loads(_secret_store(credentials_path).read_text(encoding="utf-8"))
        value = document[mac.hex()]
    except (FileNotFoundError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return ""
    return value if isinstance(value, str) else ""


def _save_secret(mac: bytes, secret: str, credentials_path) -> None:
    target = _secret_store(credentials_path)
    try:
        document = json.loads(target.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, json.JSONDecodeError):
        document = {}
    if not isinstance(document, dict):
        document = {}
    document[mac.hex()] = secret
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


def _secret_message(text: str) -> str:
    if "at least 6" in text:
        return "Secret Key must be at least 6 letters or numbers"
    if "alphanumeric" in text:
        return "Secret Key can use only letters and numbers"
    if "too long" in text:
        return "Secret Key is too long"
    return text


def read_setup_mac(*, host: str = DEFAULT_HOST, timeout: float = 2.0,
                   discover_fn: Callable[..., Any] = discover_ap) -> str:
    """MAC from the cooker while this computer is on Instant_Pot_[serial]."""
    mac = _discover_mac(discover_fn, host, timeout)
    if mac is None:
        raise ValueError(_JOIN_HINT)
    return ":".join(f"{byte:02x}" for byte in mac)


def _discover_mac(discover_fn, host: str, timeout: float) -> Optional[bytes]:
    try:
        _peer, _serial, _ap_ssid, plain = discover_fn(host, timeout)
    except (OSError, TimeoutError, ValueError):
        return None
    if len(plain) <= 40:
        return None
    offset = 63 + plain[40]
    if len(plain) < offset + 6:
        return None
    mac = plain[offset:offset + 6]
    if mac == b"\x00" * 6:
        return None
    return mac


def _configure(socket_cls, host, port, timeout, ssid, password, secret, post_wait) -> str:
    try:
        payload = secret_payload(secret)
        wifi = wifi_payload(new_random_code(), ssid, password, None)
        with socket_cls(host, port, timeout) as sock:
            sock.send(build_hello())
            time.sleep(0.03)
            sock.send(build_frame(payload, CMD_SET_SECRET, 1))
            secret_reply = sock.wait_response(RSP_SET_SECRET, 1, verbose=False)
            accepted = _secret_result(secret_reply.payload)
            time.sleep(0.02)
            sock.send(build_frame(wifi, CMD_WIFI, 2))
            wifi_reply = sock.wait_response(RSP_WIFI, 2, verbose=False)
            if wifi_reply.payload != b"\x00":
                raise ValueError("The cooker rejected that Wi-Fi name or password")
            if post_wait:
                time.sleep(post_wait)
    except ValueError:
        raise
    except (OSError, TimeoutError, ConnectionError) as exc:
        raise ValueError(_JOIN_HINT) from exc
    return accepted


def _secret_result(payload: bytes) -> str:
    if payload == b"\x00\x00":
        return "new"
    if payload == b"\x00\x01":
        return "existing"
    if payload == b"\x00\x02":
        raise NeedsSecret(
            "The cooker kept its old Secret Key. Enter that key."
        )
    raise ValueError("The cooker sent an unexpected reply to the Secret Key")

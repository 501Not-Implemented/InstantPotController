"""Localhost control panel for one cooker."""

from __future__ import annotations

import argparse
import ipaddress
import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from .client import InstantPot
from .credentials import load_bootstrap_key, save_bootstrap_key
from .panel_store import clear_panel, load_panel, save_panel
from .protocol import Preset
from .setup import NeedsSecret, _check_secret, _save_secret, read_setup_mac, send_home_wifi
from .transport import derive_wifi_key, discover
from .zones import ZONE_NAMES


class NeedsWifi(ValueError):
    """The cooker answered, and the first connection still needs the Wi-Fi password."""


def _public(result: Any) -> dict[str, Any]:
    if hasattr(result, "as_dict"):
        data = result.as_dict()
    elif isinstance(result, dict):
        data = dict(result)
    else:
        return {"ok": True}
    data.pop("raw_hex", None)
    return data


def _optional_int(body: dict[str, Any], key: str) -> int | None:
    if key not in body or body[key] in (None, ""):
        return None
    return int(body[key])


class Panel:
    """Thread-safe wrapper around one InstantPot connection."""

    def __init__(self, connect: Callable[[], Any], *, paired: bool = True,
                 host: Optional[str] = None, mac: Optional[str] = None, ssid: Optional[str] = None,
                 port: int = 6444, timeout: float = 5.0,
                 discover_fn: Optional[Callable[..., list]] = None,
                 open_pot: Optional[Callable[..., Any]] = None,
                 store_path=None, credentials_path=None,
                 provision_fn: Optional[Callable[..., dict]] = None,
                 setup_mac_fn: Optional[Callable[..., str]] = None):
        self._connect = connect
        self._pot = None
        self._lock = threading.Lock()
        self._paired = paired
        self.host = host
        self.mac = mac
        self.ssid = ssid
        self.port = port
        self.timeout = timeout
        self._discover = discover_fn or discover
        self._open_pot = open_pot or _open_pot
        self._store_path = store_path
        self._credentials_path = credentials_path
        self._provision = provision_fn or send_home_wifi
        self._setup_mac = setup_mac_fn or read_setup_mac

    def pot(self):
        if not self._paired:
            raise ValueError("No cooker is paired")
        if self._pot is None:
            self._pot = self._connect()
        return self._pot

    def connection(self) -> dict[str, Any]:
        return {"paired": self._paired, "host": self.host, "mac": self.mac or None, "ssid": self.ssid or ""}

    def search(self) -> dict[str, Any]:
        # Broadcast, and also the saved address. A registered cooker may answer only one of them.
        targets = ["255.255.255.255"]
        if self.host and self.host not in targets:
            targets.append(self.host)
        found: list = []
        failures = 0
        last_error: Optional[OSError] = None
        for host in targets:
            try:
                found.extend(self._discover(host=host, timeout=2))
            except OSError as exc:
                failures += 1
                last_error = exc
        if not found and failures == len(targets) and last_error is not None:
            raise ValueError(f"Search failed: {last_error}") from last_error
        unique = {}
        for item in _cookers(found):
            unique[(item.host, int(item.device_id or 0))] = item
        return {"devices": [_device_public(item) for item in unique.values()]}

    def pair(self, body: dict[str, Any]) -> dict[str, Any]:
        host = _ipv4(str(body.get("host") or "").strip())
        try:
            found = self._discover(host=host, timeout=2)
        except OSError as exc:
            raise ValueError(f"Search failed: {exc}") from exc
        matches = _cookers(found)
        if not matches:
            raise ValueError("No cooker answered at that address")
        device = matches[0]
        ssid = str(body.get("ssid") or self.ssid or "").strip()
        password = body.get("password")
        password = None if password in (None, "") else str(password)
        bootstrap = load_bootstrap_key(device.mac, self._credentials_path) if device.mac else None
        # A Wi-Fi password derives a new sign-in key and replaces a saved one.
        if device.protocol == 3 and (bootstrap is None or password is not None):
            if not ssid or password is None or not device.mac:
                raise NeedsWifi("This cooker needs the Wi-Fi name and password once")
            mac = bytes.fromhex(device.mac.replace(":", "").replace("-", ""))
            bootstrap = derive_wifi_key(ssid, password, mac)
        pot = self._open_pot(
            device.host, int(device.device_id), protocol=int(device.protocol),
            mac=device.mac, bootstrap_key=bootstrap, wifi_ssid=ssid or None,
            port=self.port, timeout=self.timeout,
        )
        status = _public(pot.status())
        if bootstrap is not None and device.mac and password is not None:
            save_bootstrap_key(device.mac, ssid, bootstrap, self._credentials_path)
        save_panel({
            "host": device.host,
            "device_id": int(device.device_id),
            "mac": device.mac,
            "protocol": int(device.protocol),
            "ssid": ssid or None,
        }, self._store_path)
        with self._lock:
            self._pot = pot
            self._paired = True
            self.host = device.host
            self.mac = device.mac
            if ssid:
                self.ssid = ssid
            self._connect = lambda: pot
        return status

    def use_cooker_key(self, body: dict[str, Any]) -> dict[str, Any]:
        host = _ipv4(str(body.get("host") or self.host or "").strip())
        secret = str(body.get("secret") or "").strip()
        _check_secret(secret)
        try:
            found = self._discover(host=host, timeout=2)
        except OSError as exc:
            raise ValueError(f"Search failed: {exc}") from exc
        matches = _cookers(found)
        if not matches:
            raise ValueError("No cooker answered at that address")
        device = matches[0]
        if not device.mac:
            raise ValueError("The cooker did not give its address")
        ssid = (self.ssid or "").strip()
        mac = bytes.fromhex(device.mac.replace(":", "").replace("-", ""))
        key = _app_key(secret)
        # Write the key before sign-in. A rejected sign-in still keeps it.
        _save_secret(mac, secret, self._credentials_path)
        save_bootstrap_key(device.mac, ssid, key, self._credentials_path)
        pot = self._open_pot(
            device.host, int(device.device_id), protocol=int(device.protocol),
            mac=device.mac, bootstrap_key=key, wifi_ssid=ssid or None,
            port=self.port, timeout=self.timeout,
        )
        try:
            status = _public(pot.status())
        except Exception as exc:
            raise ValueError(f"The app is using that secret key. {exc}") from exc
        with self._lock:
            self._pot = pot
            self._paired = True
            self.host = device.host
            self.mac = device.mac
            self._connect = lambda: pot
        save_panel({
            "host": device.host,
            "device_id": int(device.device_id),
            "mac": device.mac,
            "protocol": int(device.protocol),
            "ssid": ssid or None,
        }, self._store_path)
        return status

    def forget(self) -> dict[str, Any]:
        # Skip the command lock. A status read can hold it until the socket times out.
        self._paired = False
        self._connect = lambda: None
        self._pot = None
        self.host = None
        self.mac = None
        clear_panel(self._store_path)
        return self.connection()

    def setup_mac(self, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        # The computer is on the cooker's own Wi-Fi, which answers with its MAC.
        host = str((body or {}).get("host") or "192.168.1.1").strip()
        _ipv4(host)
        return {"mac": self._setup_mac(host=host, timeout=2.0)}

    def setup_wifi(self, body: dict[str, Any]) -> dict[str, Any]:
        host = str(body.get("host") or "192.168.1.1").strip()
        _ipv4(host)
        return self._provision(
            str(body.get("ssid") or ""),
            str(body.get("password") or ""),
            str(body.get("secret") or ""),
            host=host,
            port=self.port,
            timeout=max(self.timeout, 8.0),
            credentials_path=self._credentials_path,
        )

    def meta(self) -> dict[str, Any]:
        return {
            "presets": [item.name.lower() for item in Preset if item is not Preset.DIY],
            "adjusts": ["normal", "more", "less"],
            "pressures": ["low", "high"],
            "zones": [
                {"id": index + 1, "name": name}
                for index, name in enumerate(ZONE_NAMES)
            ],
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return _public(self.pot().status())

    def stop(self) -> dict[str, Any]:
        with self._lock:
            return _public(self.pot().stop())

    def sound(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            pot = self.pot()
            pot.set_sound(bool(enabled))
            return _public(pot.status())

    def timer(self, number: int, minutes: int | None) -> dict[str, Any]:
        if number not in (1, 2):
            raise ValueError("timer must be 1 or 2")
        if minutes is None or not 0 <= minutes <= 23 * 60 + 59:
            raise ValueError("timer must be a time, 0..1439 minutes after midnight")
        with self._lock:
            pot = self.pot()
            pot.set_timer(number - 1, minutes)
            return _public(pot.status())

    def preset(self, body: dict[str, Any]) -> dict[str, Any]:
        name = str(body.get("name") or "manual").lower()
        known = {item.name.lower() for item in Preset}
        if name not in known:
            raise ValueError(f"unknown preset {name}")
        cook_time = int(body.get("cook_time") or 0)
        adjust = str(body.get("adjust") or "normal").lower()
        # Yogurt More pasteurizes the milk and has no cook time.
        if name == "yogurt" and adjust == "more":
            cook_time = 0
        elif name == "saute" and not 1 <= cook_time <= 30:
            raise ValueError("saute time must be 1..30 minutes")
        elif name == "slow_cook" and (cook_time < 30 or cook_time > 20 * 60 or cook_time % 30):
            raise ValueError("slow cook time must be 30 minutes to 20 hours, in 30 minute steps")
        elif name == "keep_warm":
            if not 10 <= cook_time <= 99 * 60 + 50:
                raise ValueError("keep warm time must be from 10 minutes to 99:50")
        elif not 1 <= cook_time <= 24 * 60:
            raise ValueError("cook time must be 1..1440 minutes")
        delay_time = _optional_int(body, "delay_time")
        # Delay is minutes after midnight. 0 is 12:00 AM.
        if delay_time is not None and not 0 <= delay_time <= 23 * 60 + 59:
            raise ValueError("delay must be a start time, 0..1439 minutes after midnight")
        if name == "keep_warm" and delay_time is not None:
            raise ValueError("keep warm cannot be delayed")
        with self._lock:
            pressure_time = _optional_int(body, "pressure_time")
            pressure = str(body.get("pressure") or "high")
            # Slow Cook has no pressure level. Its timer is cook_time only.
            if name == "slow_cook":
                pressure_time = 0
                pressure = "low"
            # Keep Warm is the program. It does not also keep warm afterward.
            keep_warm = False if name == "keep_warm" else bool(body.get("keep_warm"))
            return _public(self.pot().start_preset(
                name,
                adjust=str(body.get("adjust") or "normal"),
                pressure=pressure,
                cook_time=cook_time,
                pressure_time=pressure_time,
                keep_warm=keep_warm,
                delay_time=delay_time,
            ))

    def time(self) -> dict[str, Any]:
        with self._lock:
            return _public(self.pot().time_info())

    def clock(self, body: dict[str, Any]) -> dict[str, Any]:
        when = _browser_date(body, with_time=True)
        with self._lock:
            zone_id = int(self.pot().time_info()["zone_id"])
            self.pot().set_timezone(zone_id, when)
            return _public(self.pot().time_info())

    def zone(self, body: dict[str, Any]) -> dict[str, Any]:
        zone_id = _optional_int(body, "zone_id")
        if zone_id is None or not 0 <= zone_id <= 0xFFFF:
            raise ValueError("zone must be 0..65535")
        # Changing the zone keeps the cooker's current clock time.
        date = _browser_date(body, with_time=False)
        with self._lock:
            info = self.pot().time_info()
            when = datetime(
                date.year, date.month, date.day,
                int(info["hour"]), int(info["minute"]), int(info["second"]),
            )
            self.pot().set_timezone(zone_id, when)
            return _public(self.pot().time_info())


def _app_key(secret: str) -> bytes:
    """Turn a typed secret into the 32-byte sign-in key.

    Sixty-four hex characters are that key. A shorter secret is the text,
    padded with zero bytes.
    """
    cleaned = secret.strip().replace(" ", "").replace(":", "")
    try:
        key = bytes.fromhex(cleaned)
    except ValueError:
        key = b""
    if len(cleaned) == 64 and len(key) == 32:
        return key
    raw = secret.strip().encode("utf-8")
    if len(raw) > 32:
        raise ValueError("Secret Key is too long")
    return raw.ljust(32, b"\x00")


def _ipv4(value: str) -> str:
    try:
        return str(ipaddress.IPv4Address(value))
    except ipaddress.AddressValueError as exc:
        raise ValueError("Enter an IPv4 address") from exc


def _cookers(found: list) -> list:
    matches = [item for item in found if item.appliance_type == 0xEC]
    return matches or list(found)


def _registered(device) -> bool:
    # A WAN registration reports a real device id and no setup random code.
    return int(getattr(device, "protocol", 0) or 0) == 3 and int(device.device_id or 0) != 0 and not device.random_code


def _device_public(device) -> dict[str, Any]:
    return {
        "host": device.host,
        "mac": device.mac,
        "device_id": device.device_id,
        "protocol": device.protocol,
        "registered": _registered(device),
    }


def _open_pot(host: str, device_id: int, **kwargs):
    return InstantPot(host, device_id, **kwargs)


def _browser_date(body: dict[str, Any], *, with_time: bool) -> datetime:
    try:
        hour = int(body["hour"]) if with_time else 0
        minute = int(body["minute"]) if with_time else 0
        second = int(body["second"]) if with_time else 0
        return datetime(int(body["year"]), int(body["month"]), int(body["day"]), hour, minute, second)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("time must be a real date and time") from exc


def _handler(panel: Panel) -> type[BaseHTTPRequestHandler]:
    page = Path(__file__).with_name("panel.html").read_text(encoding="utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length == 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def _run(self, fn: Callable[[], dict[str, Any]]) -> None:
            try:
                self._json(200, fn())
            except NeedsWifi as exc:
                self._json(400, {"error": str(exc), "needs_wifi": True})
            except NeedsSecret as exc:
                self._json(400, {"error": str(exc), "needs_secret": True})
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except Exception as exc:
                self._json(502, {"error": str(exc)})

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                raw = page.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if path == "/api/meta":
                self._json(200, panel.meta())
                return
            if path == "/api/status":
                self._run(panel.status)
                return
            if path == "/api/time":
                self._run(panel.time)
                return
            if path == "/api/connection":
                self._json(200, panel.connection())
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            try:
                body = self._read_body()
            except json.JSONDecodeError:
                self._json(400, {"error": "invalid JSON"})
                return
            if path == "/api/stop":
                self._run(panel.stop)
            elif path == "/api/sound":
                self._run(lambda: panel.sound(bool(body.get("enabled"))))
            elif path == "/api/timer":
                self._run(lambda: panel.timer(int(body.get("number") or 0), _optional_int(body, "minutes")))
            elif path == "/api/preset":
                self._run(lambda: panel.preset(body))
            elif path == "/api/clock":
                self._run(lambda: panel.clock(body))
            elif path == "/api/timezone":
                self._run(lambda: panel.zone(body))
            elif path == "/api/discover":
                self._run(panel.search)
            elif path == "/api/pair":
                self._run(lambda: panel.pair(body))
            elif path == "/api/key":
                self._run(lambda: panel.use_cooker_key(body))
            elif path == "/api/unpair":
                self._run(panel.forget)
            elif path == "/api/setup-mac":
                self._run(lambda: panel.setup_mac(body))
            elif path == "/api/provision":
                self._run(lambda: panel.setup_wifi(body))
            else:
                self._json(404, {"error": "not found"})

    return Handler


def _apply_saved(args) -> None:
    saved = load_panel()
    if not saved or not saved.get("mac"):
        return
    if int(saved.get("protocol") or 0) == 3 and load_bootstrap_key(saved["mac"]) is None:
        return
    args.host = saved["host"]
    if args.device_id is None and saved.get("device_id") is not None:
        args.device_id = int(saved["device_id"])
    if not args.mac:
        args.mac = saved.get("mac")
    if args.protocol is None and saved.get("protocol") is not None:
        args.protocol = int(saved["protocol"])
    if not args.ssid:
        args.ssid = saved.get("ssid")


def serve_panel(args) -> int:
    from .cli import _pot

    if not args.host:
        _apply_saved(args)
    paired = bool(args.host)
    panel = Panel(
        (lambda: _pot(args)) if paired else (lambda: None),
        paired=paired, host=args.host, mac=args.mac, ssid=args.ssid,
        port=args.port, timeout=args.timeout,
    )
    server = ThreadingHTTPServer((args.bind, args.http_port), _handler(panel))
    host = "127.0.0.1" if args.bind in ("0.0.0.0", "::") else args.bind
    print(f"Instant Pot panel at http://{host}:{args.http_port}/")
    print("Each status refresh opens a new connection to the cooker and can take several seconds.")
    if args.bind not in ("127.0.0.1", "localhost", "::1"):
        print("This bind address accepts connections from other machines. Start will heat the pot.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="instantpot-local.web")
    parser.add_argument("--host")
    parser.add_argument("--device-id", type=int)
    parser.add_argument("--port", type=int, default=6444)
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--protocol", type=int, choices=(2, 3))
    parser.add_argument("--ssid")
    parser.add_argument("--mac")
    parser.add_argument("--token")
    parser.add_argument("--key")
    parser.add_argument("--direct-ap", action="store_true")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--http-port", type=int, default=8765)
    return serve_panel(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())

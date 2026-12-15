"""Catalog of every local Instant Pot operation and inventory test runners."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any, Callable, Iterable, Optional

from .protocol import (
    Preset,
    ScriptStep,
    Timer,
    build_close_wifi,
    build_legacy_router_info,
    build_legacy_wifi_to_sta,
    build_preset,
    build_script,
    build_set_sound,
    build_set_timer,
    build_status_query,
    build_stop,
    build_time_query,
    build_timezone,
    validate,
)


class CommandLayer(str, Enum):
    TRANSPORT = "transport"
    PROVISIONING = "provisioning"
    EC_QUERY = "ec_query"
    EC_CONTROL = "ec_control"
    EC_LEGACY = "ec_legacy"
    EC_DESTRUCTIVE = "ec_destructive"


@dataclass(frozen=True)
class LocalCommand:
    """One locally runnable operation from the APK inventory."""

    id: str
    layer: CommandLayer
    description: str
    read_only: bool
    cli: Optional[str] = None
    direct_ap_only: bool = False
    destructive: bool = False
    notes: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _sample_builders() -> dict[str, Callable[[], bytes | list[bytes]]]:
    """Minimal valid payloads for offline checksum/length validation."""

    def _one(builder: Callable[[], bytes]) -> Callable[[], list[bytes]]:
        return lambda: [builder()]

    return {
        "status_query": _one(build_status_query),
        "time_query": _one(build_time_query),
        "preset_manual": _one(lambda: build_preset("manual", cook_time=1, pressure_time=1)),
        "preset_keep_warm": _one(lambda: build_preset(Preset.KEEP_WARM)),
        "stop": _one(build_stop),
        "set_sound_on": _one(lambda: build_set_sound(True)),
        "set_sound_off": _one(lambda: build_set_sound(False)),
        "set_timer_1": _one(lambda: build_set_timer(Timer.TIMER_1, 10)),
        "set_timer_2": _one(lambda: build_set_timer(Timer.TIMER_2, 10)),
        "timezone": _one(lambda: build_timezone(2025, 12, 14, 12, 0, 0, 161)),
        "script_pause": lambda: build_script([ScriptStep("pause")], recipe_id=1),
        "close_wifi": _one(build_close_wifi),
        "legacy_router": _one(lambda: build_legacy_router_info("Example", "secret")),
        "legacy_wifi_sta": _one(build_legacy_wifi_to_sta),
    }


# Complete EC + transport catalog (cloud-only APK entries omitted).
LOCAL_COMMANDS: tuple[LocalCommand, ...] = (
    LocalCommand("discover", CommandLayer.TRANSPORT, "UDP/6445 LAN discovery", True, "discover"),
    LocalCommand("self_test", CommandLayer.TRANSPORT, "Offline SST crypto self-test", True, "self-test"),
    LocalCommand(
        "provision",
        CommandLayer.PROVISIONING,
        "SoftAP SST secret + Wi-Fi configuration (0x0075/0x0070)",
        False,
        "provision",
        notes="Computer must join Instant_Pot_* AP; not a home-LAN EC command.",
    ),
    LocalCommand(
        "status_query",
        CommandLayer.EC_QUERY,
        "Current cooker state (inner type 03, subtype 03)",
        True,
        "status",
    ),
    LocalCommand(
        "time_query",
        CommandLayer.EC_QUERY,
        "Factory date, clock, numeric timezone ID (subtype 0x11)",
        True,
        "time-info",
    ),
    LocalCommand(
        "preset",
        CommandLayer.EC_CONTROL,
        "Start a built-in program (subtype 02): "
        + ", ".join(p.name.lower() for p in Preset),
        False,
        "preset",
    ),
    LocalCommand(
        "keep_warm",
        CommandLayer.EC_CONTROL,
        "Start keep-warm program (preset 12 shortcut)",
        False,
        "keep-warm",
    ),
    LocalCommand(
        "stop",
        CommandLayer.EC_CONTROL,
        "Cancel / return to standby (command type 0)",
        False,
        "stop",
    ),
    LocalCommand(
        "set_sound",
        CommandLayer.EC_CONTROL,
        "Enable or mute keypad sound (command type 7)",
        False,
        "sound",
    ),
    LocalCommand(
        "set_timer",
        CommandLayer.EC_CONTROL,
        "Store timer 1 or 2 duration (command type 8)",
        False,
        "timer",
    ),
    LocalCommand(
        "timezone",
        CommandLayer.EC_CONTROL,
        "Push host clock + APK timezone ID (subtype 0x60)",
        False,
        "timezone",
        notes="May not change front-panel clock on all firmware.",
    ),
    LocalCommand(
        "script",
        CommandLayer.EC_CONTROL,
        "DIY recipe upload (subtype 0x20, chunked at 128 steps)",
        False,
        "script",
    ),
    LocalCommand(
        "raw",
        CommandLayer.EC_CONTROL,
        "Send arbitrary validated AA/EC payload",
        False,
        "raw",
    ),
    LocalCommand(
        "legacy_router",
        CommandLayer.EC_LEGACY,
        "Legacy Cordova router credentials (subtype 0x21)",
        False,
        "legacy-router",
        direct_ap_only=True,
        notes="Superseded by SST provision; direct SoftAP TCP only.",
    ),
    LocalCommand(
        "legacy_wifi_sta",
        CommandLayer.EC_LEGACY,
        "Legacy SoftAP-to-station switch (subtype 0x22)",
        False,
        "legacy-wifi-sta",
        direct_ap_only=True,
        notes="Superseded by SST 0x0070; direct SoftAP TCP only.",
    ),
    LocalCommand(
        "close_wifi",
        CommandLayer.EC_DESTRUCTIVE,
        "Disable cooker Wi-Fi (message type 0x68)",
        False,
        "close-wifi",
        destructive=True,
    ),
)


@dataclass
class CommandCheckResult:
    command_id: str
    phase: str
    ok: bool
    detail: str = ""
    data: Optional[dict[str, Any]] = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "command_id": self.command_id,
            "phase": self.phase,
            "ok": self.ok,
            "detail": self.detail,
        }
        if self.data is not None:
            out["data"] = self.data
        return out


def command_catalog() -> list[dict[str, Any]]:
    builders = _sample_builders()
    catalog = []
    for spec in LOCAL_COMMANDS:
        entry = spec.as_dict()
        entry["offline_sample"] = spec.id in builders or spec.id in (
            "preset",
            "script",
        )
        catalog.append(entry)
    return catalog


def run_offline_inventory() -> list[CommandCheckResult]:
    """Validate every known AA/EC builder sample without network I/O."""
    results: list[CommandCheckResult] = []
    builders = _sample_builders()
    for spec in LOCAL_COMMANDS:
        if spec.layer in (CommandLayer.TRANSPORT, CommandLayer.PROVISIONING):
            results.append(CommandCheckResult(spec.id, "offline", True, "no AA/EC sample"))
            continue
        key = spec.id
        if spec.id == "preset":
            keys = ("preset_manual",)
        elif spec.id == "script":
            keys = ("script_pause",)
        elif spec.id == "set_sound":
            keys = ("set_sound_on", "set_sound_off")
        elif spec.id == "set_timer":
            keys = ("set_timer_1", "set_timer_2")
        elif spec.id == "keep_warm":
            keys = ("preset_keep_warm",)
        elif spec.id == "raw":
            results.append(CommandCheckResult(spec.id, "offline", True, "user-supplied payload"))
            continue
        elif spec.id not in builders:
            results.append(CommandCheckResult(spec.id, "offline", False, "missing builder sample"))
            continue
        else:
            keys = (key,)
        for builder_key in keys:
            try:
                payloads = builders[builder_key]()
                if isinstance(payloads, bytes):
                    payloads = [payloads]
                for payload in payloads:
                    validate(payload)
                results.append(
                    CommandCheckResult(builder_key, "offline", True, f"{len(payloads)} payload(s)")
                )
            except ValueError as exc:
                results.append(CommandCheckResult(builder_key, "offline", False, str(exc)))
    return results


def run_live_inventory(
    pot: Any,
    *,
    mutate: bool = False,
    cook: bool = False,
    include_destructive: bool = False,
) -> list[CommandCheckResult]:
    """Exercise local EC commands on a connected cooker."""
    results: list[CommandCheckResult] = []

    def record(command_id: str, ok: bool, detail: str = "", data: Optional[dict] = None) -> None:
        results.append(CommandCheckResult(command_id, "live", ok, detail, data))

    def status_snapshot() -> dict[str, Any]:
        st = pot.status()
        return st.as_dict() if hasattr(st, "as_dict") else dict(st)

    try:
        status = status_snapshot()
        record("status_query", True, "parsed PotStatus", {"command_type": status.get("command_type")})
    except Exception as exc:
        record("status_query", False, str(exc))
        return results

    try:
        info = pot.time_info()
        record("time_query", True, "parsed time-info", {k: info[k] for k in ("hour", "minute", "zone_id")})
    except Exception as exc:
        record("time_query", False, str(exc))

    if mutate:
        try:
            before = pot.status()
            was_muted = before.is_muted
            pot.set_sound(was_muted)
            mid = pot.status()
            pot.set_sound(not was_muted)
            after = pot.status()
            ok = mid.is_muted != was_muted and after.is_muted == was_muted
            record(
                "set_sound",
                ok,
                "round-trip mute toggle" if ok else "sound state did not restore",
                {"was_muted": was_muted, "after_restore": after.is_muted},
            )
        except Exception as exc:
            record("set_sound", False, str(exc))

        for timer_index, label in ((Timer.TIMER_1, "set_timer_1"), (Timer.TIMER_2, "set_timer_2")):
            try:
                before = pot.status()
                original = before.timer1 if timer_index == Timer.TIMER_1 else before.timer2
                probe_minutes = 77 if original != 77 else 78
                pot.set_timer(timer_index, probe_minutes)
                mid = pot.status()
                observed = mid.timer1 if timer_index == Timer.TIMER_1 else mid.timer2
                pot.set_timer(timer_index, original)
                after = pot.status()
                restored = after.timer1 if timer_index == Timer.TIMER_1 else after.timer2
                ok = observed == probe_minutes and restored == original
                record(
                    label,
                    ok,
                    "round-trip stored timer" if ok else "timer minutes mismatch",
                    {"original": original, "probe": probe_minutes, "observed": observed,
                     "restored": restored},
                )
            except Exception as exc:
                record(label, False, str(exc))

        try:
            info = pot.time_info()
            zone_id = int(info["zone_id"])
            pot.set_timezone(zone_id)
            after = pot.time_info()
            ok = int(after["zone_id"]) == zone_id
            record(
                "timezone",
                ok,
                "re-sent current clock with stored zone ID",
                {"zone_id": zone_id, "hour": after["hour"], "minute": after["minute"]},
            )
        except Exception as exc:
            record("timezone", False, str(exc))

    if cook:
        try:
            baseline = pot.status()
            if baseline.lid_is_open is True:
                record(
                    "cook_precheck",
                    False,
                    "lid reports open — close and lock the lid, then re-run with --cook",
                )
                return results
            pot.stop()
            time.sleep(1.0)
            pot.start_preset(
                "manual", pressure="low", cook_time=1, pressure_time=1,
            )
            time.sleep(3.0)
            active = status_snapshot()
            pot.stop()
            time.sleep(2.0)
            idle = status_snapshot()
            started = active.get("command_type") not in ("standby", "unknown_0")
            stopped = idle.get("command_type") == "standby"
            record(
                "stop",
                stopped,
                "returned to standby after cancel",
                {"final": idle.get("command_type")},
            )
            record(
                "preset",
                started,
                "manual 1-minute preset left standby",
                {"during": active.get("command_type"), "preset": active.get("preset")},
            )
        except Exception as exc:
            record("preset", False, str(exc))

        try:
            pot.start_preset("keep_warm")
            time.sleep(2.0)
            warm = status_snapshot()
            pot.stop()
            time.sleep(1.0)
            record(
                "keep_warm",
                warm.get("preset") in ("keep_warm", "manual"),
                "keep-warm preset accepted",
                {"command_type": warm.get("command_type"), "preset": warm.get("preset")},
            )
        except Exception as exc:
            record("keep_warm", False, str(exc))

        try:
            pot.stop()
            chunks = pot.start_script(
                [ScriptStep("pause", message="countdown", duration=1)],
                recipe_id=0x0A0B0C,
                instruction_index=2,
            )
            time.sleep(2.0)
            script_status = status_snapshot()
            pot.stop()
            got_reply = len(chunks) >= 1
            record(
                "script",
                got_reply,
                f"{len(chunks)} SST chunk(s) acknowledged",
                {"diy_recipe_id": script_status.get("recipe_id"),
                 "command_type": script_status.get("command_type")},
            )
        except Exception as exc:
            record("script", False, str(exc))

    if include_destructive:
        record("close_wifi", False, "skipped unless explicitly enabled elsewhere")

    return results


def summarize_results(results: Iterable[CommandCheckResult]) -> dict[str, Any]:
    items = list(results)
    failed = [r for r in items if not r.ok]
    return {
        "total": len(items),
        "passed": len(items) - len(failed),
        "failed": len(failed),
        "results": [r.as_dict() for r in items],
    }
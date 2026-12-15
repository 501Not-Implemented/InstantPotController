# Gaps and development roadmap

This document compares the [APK protocol inventory](APK_PROTOCOL_INVENTORY.md) with the
current `instantpot_local` package, plus a live baseline for the cooker on this LAN.

## Local repo and upstream

```text
origin  https://github.com/gkfabs/InstantPot.git  (branch: main)
```

Quick commands without `mise` (Apple Silicon: use arm64 system Python so `cryptography` loads):

```bash
arch -arm64 /usr/bin/python3 -m pip install -e .
arch -arm64 /usr/bin/python3 -m instantpot_local commands list
arch -arm64 /usr/bin/python3 -m instantpot_local commands test
arch -arm64 /usr/bin/python3 -m instantpot_local commands test --live --host 192.168.8.165 --ssid Unity
arch -arm64 /usr/bin/python3 -m instantpot_local commands test --live --host 192.168.8.165 --ssid Unity --mutate
arch -arm64 /usr/bin/python3 -m instantpot_local commands test --live --host 192.168.8.165 --ssid Unity --mutate --cook --yes-cook
```

`INSTANTPOT_LIVE=1 INSTANTPOT_HOST=… INSTANTPOT_SSID=… arch -arm64 /usr/bin/python3 -m unittest tests.test_commands.CommandInventoryTests.test_live_inventory_read_only`

Install [mise](https://mise.jdx.dev/) and run `mise install && mise run sync` if you prefer the project tasks in `mise.toml`.

## Live baseline (192.168.8.165)

Discovery (2025-12-14) on this network:

| Field | Value |
| --- | --- |
| MAC | `f0:c9:d1:7d:3d:53` |
| Protocol | 3 |
| Serial | `0000EC11100020016189281140120000` |
| SoftAP SSID name | `Instant_Pot_F0C9D17D3D53` |
| `configured` | true |
| `secret_key_exists` | true |
| `device_id` (discovery) | **0** |
| Bootstrap key | Present in `~/.config/instantpot-local/credentials.json` for SSID `Unity` |

Bootstrap auth and **status** succeed with `--ssid Unity` and saved credentials.
`device_id: 0` in UDP discovery is an edge case: control still works today because the
six-byte SST field is all zeros, but cross-subnet use without discovery may need
`--device-id` documented once the real registered ID is known.

## What is already solid

- UDP discovery (protocol 2 and 3 `8370` wrapper)
- SST framing, provisioning (`0x0075` / `0x0070`), direct SoftAP secret path
- Protocol 3 TCP: bootstrap SHA-256 key and registered token/key path
- Inner `AA/EC` builders: status, presets, stop, sound, timers, time query, timezone,
  DIY scripts (including APK-sized chunking), close Wi-Fi
- Status parser aligned with `MessageParserService` (explicit raw fields where APK is vague)
- Lid decode for active programs (work-icon `0x22` / `0x60`, session file, harness) — see [LID_STATUS.md](LID_STATUS.md)
- CLI covers all of the above; credentials file for bootstrap keys

## Gap matrix

### Intentionally out of scope (cloud / APK stubs)

| Area | Notes |
| --- | --- |
| Account, sharing, push, rename | Server SDK only — omitted by design |
| OTA orchestration | Cloud-only |
| Standalone `pressure()` API | APK stub; pressure is via preset/DIY bytes only |
| WAN routing | APK can send cook commands via cloud; this library is LAN-only |

### Protocol present in APK, partial or missing in library

| Feature | In `protocol.py` | `InstantPot` client | CLI | Gap |
| --- | --- | --- | --- | --- |
| Legacy router creds (`subtype 21`) | `build_legacy_router_info` | No | No | Superseded by SST; could expose for archaeology |
| Legacy Wi-Fi-to-STA (`subtype 22`) | `build_legacy_wifi_to_sta` | No | No | Same |
| LAN factory / Wi-Fi reset command | No | No | No | README + `sst.py` note: only SoftAP reset procedure documented |
| Obtain registered `--token` / `--key` | Transport only | No | Flags only | No local derivation; must capture from cloud pairing or firmware research |
| Timezone ID → IANA name table | No | No | Numeric ID only | APK `zoneIdentifyList` not shipped in repo |
| `parse_command_result` on mute/timer/timezone | N/A | Returns raw `bytes` | Raw JSON hex | Unlike preset/stop, no parsed `PotStatus` |
| Lid at standby | N/A | `lid_is_open=null`, `lid_source=idle` | `lid` | By design on 2018 Smart WiFi; see [LID_STATUS.md](LID_STATUS.md) |
| Status bytes 34–39 | Exposed as `unknown_34_39` | Yes | Yes | Semantics not in APK; need live correlation |
| `below_temp` / DIY temperature units | Raw integers | Yes | Yes | APK does not define scaling |
| `is_pressure`, script byte 20 | Raw / constant | Yes | Yes | Document or infer from live runs |
| Registered `device_id` when discovery returns 0 | Works with 0 | Implicit | Auto-discover | May need explicit recovery path after WAN registration |

### Engineering / product gaps

| Area | Gap |
| --- | --- |
| Tests | Unit tests only; no opt-in live integration tests (`INSTANTPOT_HOST`, etc.) |
| Dependencies | `pyproject.toml` `legacy` extra unused by main package; main path needs `cryptography` |
| Dev env | `mise` + `uv` documented; no fallback in README for arm64 vs x86_64 Python on macOS |
| Public API | `__init__.py` exports subset of `protocol` (no `Timer`, `build_time_query`, etc.) |
| Long-lived control | New TCP + auth per command; no session reuse or asyncio |
| Ecosystem | No Home Assistant, MQTT, or REST wrapper |
| APK tree | `remote_control_for_smart_wifi/` referenced in inventory but not in GitHub repo |

## Suggested next work (ordered)

1. **Dev harness** — Opt-in integration tests or a `instantpot_local probe` command that runs discover + status + time-info and records raw hex for regression.
2. **`device_id` story** — Document when discovery returns `0`, how to read the decimal ID from an old app pairing, and whether SST requires the non-zero ID on other firmware builds.
3. **Complete client ergonomics** — Parse status after `set_sound`, `set_timer`, `set_timezone`; export timezone table from APK into `data/timezones.json`.
4. **Registered-mode recovery** — Research capturing 64-byte token + AES key (TLS/mitm on legacy app, or BLE/USB if any); document in inventory without cloud dependency where impossible.
5. **Unknown fields** — Log `unknown_34_39` and temps during real cooks; only promote fields when APK or repeatable live evidence supports them.
6. **Integrations** — Thin MQTT or HA component that wraps `InstantPot` and respects safety (stop, status poll).

## Safety reminder

Use attended tests on manual preset with short times. `close-wifi` and cooking commands affect hardware; keep the README safety section in mind when extending the CLI.
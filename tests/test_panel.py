import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

from instantpot_local.credentials import save_bootstrap_key
from instantpot_local.transport import DiscoveredDevice, derive_wifi_key
from instantpot_local.web import NeedsWifi, Panel, _handler


class FakeStatus:
    def __init__(self, **fields):
        self.fields = {
            "command_type": "standby",
            "preset": "manual",
            "lid_is_open": None,
            "below_temp": 40,
            "cook_time": 0,
            "pressure_time": 0,
            "delay_time": 0,
            "error_code": "no_error",
            "is_muted": False,
            "timer1": 10,
            "timer2": 20,
            "raw_hex": "AA",
            **fields,
        }

    def as_dict(self):
        return dict(self.fields)


class FakePot:
    def __init__(self):
        self.started = None

    def stop(self):
        return FakeStatus(command_type="standby")

    def set_sound(self, enabled):
        self.muted = not enabled

    def set_timer(self, timer, minutes):
        self.timer_set = (timer, minutes)

    def status(self):
        return FakeStatus(
            is_muted=getattr(self, "muted", False),
            timer1=getattr(self, "timer_set", (None, None))[1] or 10,
        )

    def start_preset(self, name, **kwargs):
        self.started = (name, kwargs)
        return FakeStatus(command_type="execute", preset=name)

    def time_info(self):
        return {"hour": 17, "minute": 4, "second": 8, "zone_id": 190}

    def set_timezone(self, zone_id, when=None):
        self.zone_set = (zone_id, when)


def _cooker(host, *, device_id=0, mac="aa:bb:cc:dd:ee:ff", random_code=None, ssid="HomeWiFi"):
    return DiscoveredDevice(
        host, 6444, device_id, "", ssid, 0xEC, 3,
        mac, random_code, True, True, "AA",
    )


class PanelTests(unittest.TestCase):
    def test_preset_starts(self):
        pot = FakePot()
        panel = Panel(lambda: pot)
        result = panel.preset({
            "name": "soup", "cook_time": 5, "pressure": "low",
        })
        self.assertNotIn("raw_hex", result)
        self.assertEqual(result["command_type"], "execute")
        self.assertEqual(pot.started[0], "soup")
        self.assertEqual(pot.started[1]["cook_time"], 5)

    def test_delay_is_sent_with_the_cook_and_does_not_write_timer_slots(self):
        pot = FakePot()
        panel = Panel(lambda: pot)
        panel.preset({"name": "manual", "cook_time": 1, "delay_time": 45})
        self.assertEqual(pot.started[1]["delay_time"], 45)
        self.assertFalse(hasattr(pot, "timer_set"))
        panel.preset({"name": "manual", "cook_time": 1, "delay_time": 0})
        self.assertEqual(pot.started[1]["delay_time"], 0)

    def test_zone_list_uses_the_cooker_ids(self):
        from instantpot_local.zones import zone_id
        self.assertEqual(zone_id("America/Mexico_City"), 161)
        self.assertEqual(zone_id("America/Regina"), 190)
        zones = Panel(lambda: FakePot()).meta()["zones"]
        self.assertEqual(zones[160], {"id": 161, "name": "America/Mexico_City"})
        self.assertEqual(zones[189]["name"], "America/Regina")
        self.assertGreater(len(zones), 500)

    def test_clock_uses_the_browser_time_and_keeps_the_zone(self):
        pot = FakePot()
        panel = Panel(lambda: pot)
        result = panel.clock({
            "year": 2026, "month": 12, "day": 14,
            "hour": 17, "minute": 30, "second": 5,
        })
        self.assertEqual(result["zone_id"], 190)
        zone_id, when = pot.zone_set
        self.assertEqual(zone_id, 190)
        self.assertEqual((when.year, when.month, when.day, when.hour, when.minute, when.second),
                         (2026, 12, 14, 17, 30, 5))

    def test_zone_change_keeps_the_cooker_clock(self):
        pot = FakePot()
        panel = Panel(lambda: pot)
        panel.zone({"zone_id": 161, "year": 2026, "month": 12, "day": 14})
        zone_id, when = pot.zone_set
        self.assertEqual(zone_id, 161)
        self.assertEqual((when.hour, when.minute, when.second), (17, 4, 8))

    def test_timer_is_a_clock_time(self):
        pot = FakePot()
        panel = Panel(lambda: pot)
        panel.timer(1, 17 * 60 + 30)
        self.assertEqual(pot.timer_set, (0, 17 * 60 + 30))
        panel.timer(2, 0)
        self.assertEqual(pot.timer_set, (1, 0))
        with self.assertRaises(ValueError):
            panel.timer(1, 24 * 60)
        with self.assertRaises(ValueError):
            panel.timer(1, None)
        self.assertEqual(pot.timer_set, (1, 0))

    def test_slow_cook_stays_within_its_range_and_sends_no_pressure(self):
        pot = FakePot()
        panel = Panel(lambda: pot)
        panel.preset({"name": "slow_cook", "cook_time": 240, "pressure": "high", "pressure_time": 240})
        self.assertEqual(pot.started[1]["cook_time"], 240)
        self.assertEqual(pot.started[1]["pressure_time"], 0)
        self.assertEqual(pot.started[1]["pressure"], "low")
        with self.assertRaises(ValueError):
            panel.preset({"name": "slow_cook", "cook_time": 1})
        with self.assertRaises(ValueError):
            panel.preset({"name": "slow_cook", "cook_time": 45})

    def test_yogurt_pasteurize_sends_no_cook_time(self):
        pot = FakePot()
        panel = Panel(lambda: pot)
        panel.preset({"name": "yogurt", "adjust": "more", "cook_time": 30})
        self.assertEqual(pot.started[1]["cook_time"], 0)
        self.assertEqual(pot.started[1]["adjust"], "more")

    def test_keep_warm_needs_at_least_ten_minutes(self):
        pot = FakePot()
        panel = Panel(lambda: pot)
        with self.assertRaisesRegex(ValueError, "10 minutes"):
            panel.preset({"name": "keep_warm", "cook_time": 9})
        panel.preset({"name": "keep_warm", "cook_time": 10})
        self.assertEqual(pot.started[1]["cook_time"], 10)
        panel.preset({"name": "keep_warm", "cook_time": 99 * 60 + 50})
        self.assertEqual(pot.started[1]["cook_time"], 99 * 60 + 50)
        with self.assertRaisesRegex(ValueError, "99:50"):
            panel.preset({"name": "keep_warm", "cook_time": 99 * 60 + 51})

    def test_keep_warm_program_does_not_also_keep_warm(self):
        pot = FakePot()
        panel = Panel(lambda: pot)
        panel.preset({"name": "keep_warm", "cook_time": 10, "keep_warm": True})
        self.assertFalse(pot.started[1]["keep_warm"])

    def test_keep_warm_cannot_be_delayed(self):
        pot = FakePot()
        panel = Panel(lambda: pot)
        with self.assertRaisesRegex(ValueError, "cannot be delayed"):
            panel.preset({"name": "keep_warm", "cook_time": 10, "delay_time": 15 * 60 + 40})
        self.assertIsNone(pot.started)

    def test_saute_time_stays_within_thirty_minutes(self):
        pot = FakePot()
        panel = Panel(lambda: pot)
        panel.preset({"name": "saute", "cook_time": 30})
        self.assertEqual(pot.started[1]["cook_time"], 30)
        with self.assertRaises(ValueError):
            panel.preset({"name": "saute", "cook_time": 31})
        with self.assertRaises(ValueError):
            panel.preset({"name": "saute", "cook_time": 0})

    def test_setup_mac_comes_from_the_cookers_wifi(self):
        mac = "aa:bb:cc:dd:ee:ff"
        panel = Panel(
            lambda: None, paired=False,
            setup_mac_fn=lambda **_kwargs: mac,
        )
        self.assertEqual(panel.setup_mac({})["mac"], mac)

    def test_unpaired_panel_has_no_cooker(self):
        panel = Panel(lambda: None, paired=False)
        self.assertFalse(panel.connection()["paired"])
        self.assertIsNone(panel.connection()["mac"])
        with self.assertRaises(ValueError):
            panel.status()

    def test_pair_saves_the_address_and_not_the_password(self):
        host = "10.1.2.3"
        ssid = "HomeWiFi"
        device = _cooker(host, ssid=ssid)
        pot = FakePot()
        with tempfile.TemporaryDirectory() as directory:
            store = Path(directory) / "panel.json"
            creds = Path(directory) / "credentials.json"
            panel = Panel(
                lambda: None, paired=False,
                discover_fn=lambda **_kwargs: [device],
                open_pot=lambda *_args, **_kwargs: pot,
                store_path=store, credentials_path=creds,
            )
            with self.assertRaises(NeedsWifi):
                panel.pair({"host": host})
            self.assertFalse(panel.connection()["paired"])
            result = panel.pair({
                "host": host, "ssid": ssid, "password": "secret",
            })
            saved = store.read_text(encoding="utf-8")
            creds_text = creds.read_text(encoding="utf-8")
            self.assertTrue(panel.connection()["paired"])
            self.assertEqual(panel.connection()["mac"], device.mac)
            self.assertEqual(panel.host, host)
            forgotten = panel.forget()
            self.assertFalse(forgotten["paired"])
            self.assertIsNone(forgotten["mac"])
            self.assertFalse(store.exists())
        self.assertEqual(result["command_type"], "standby")
        self.assertIsNone(panel.host)
        self.assertIn(host, saved)
        self.assertNotIn("secret", saved)
        self.assertNotIn("secret", creds_text)
        listed = panel.search()["devices"]
        self.assertEqual(listed[0]["host"], host)
        self.assertFalse(listed[0]["registered"])
        self.assertNotIn("raw_hex", listed[0])
        self.assertFalse(panel.connection()["paired"])
        with self.assertRaises(ValueError):
            panel.status()

    def test_search_marks_a_registered_cooker(self):
        registered_id = 0x010203040506
        registered = _cooker("10.1.2.3", device_id=registered_id, mac="aa:bb:cc:dd:ee:01")
        local = _cooker(
            "10.1.2.4", device_id=0, mac="aa:bb:cc:dd:ee:02",
            random_code="0123456789abcdef",
        )
        # A zero device id is not a registration, even with no setup code.
        unset = _cooker("10.1.2.5", device_id=0, mac="aa:bb:cc:dd:ee:03")
        panel = Panel(
            lambda: None, paired=False,
            discover_fn=lambda **_kwargs: [registered, local, unset],
        )
        listed = {item["host"]: item for item in panel.search()["devices"]}
        self.assertTrue(listed["10.1.2.3"]["registered"])
        self.assertEqual(listed["10.1.2.3"]["device_id"], registered_id)
        self.assertFalse(listed["10.1.2.4"]["registered"])
        self.assertFalse(listed["10.1.2.5"]["registered"])

    def test_search_checks_the_saved_address(self):
        host = "10.9.8.7"
        mac = "aa:bb:cc:dd:ee:11"
        device_id = 0x010203040506
        registered = _cooker(host, device_id=device_id, mac=mac)
        seen = []

        def discover(*, host, timeout):
            seen.append(host)
            if host == "255.255.255.255":
                raise OSError("network is down")
            return [registered]

        panel = Panel(
            lambda: None, paired=True, host=host, discover_fn=discover,
        )
        listed = panel.search()["devices"]
        self.assertEqual(seen, ["255.255.255.255", host])
        self.assertTrue(listed[0]["registered"])
        self.assertEqual(listed[0]["mac"], mac)
        self.assertEqual(listed[0]["device_id"], device_id)

    def test_password_replaces_a_rejected_sign_in_key(self):
        host = "10.1.2.3"
        mac = "aa:bb:cc:dd:ee:ff"
        ssid = "HomeWiFi"
        device = _cooker(host, mac=mac, ssid=ssid)
        seen = {}

        def open_pot(*_args, **kwargs):
            seen.update(kwargs)
            return FakePot()

        with tempfile.TemporaryDirectory() as directory:
            creds = Path(directory) / "credentials.json"
            store = Path(directory) / "panel.json"
            save_bootstrap_key(mac, ssid, bytes(32), creds)
            panel = Panel(
                lambda: None, paired=False,
                discover_fn=lambda **_kwargs: [device],
                open_pot=open_pot, credentials_path=creds, store_path=store,
            )
            panel.pair({"host": host, "ssid": ssid, "password": "secret"})
            saved = creds.read_text(encoding="utf-8")
        self.assertEqual(seen["bootstrap_key"], derive_wifi_key(ssid, "secret", bytes.fromhex(mac.replace(":", ""))))
        self.assertNotIn("secret", saved)
        self.assertNotIn("00" * 32, saved)

    def test_entered_secret_key_replaces_the_saved_one(self):
        host = "10.1.2.3"
        mac = "aa:bb:cc:dd:ee:ff"
        ssid = "HomeWiFi"
        device = _cooker(host, mac=mac, ssid=ssid)
        class Reject:
            def status(self):
                raise ValueError("protocol 3 key agreement rejected")

        seen = {}

        def open_pot(*_args, **kwargs):
            seen.update(kwargs)
            return Reject()

        with tempfile.TemporaryDirectory() as directory:
            creds = Path(directory) / "credentials.json"
            store = Path(directory) / "panel.json"
            save_bootstrap_key(mac, ssid, bytes(32), creds)
            panel = Panel(
                lambda: None, paired=True, host=host, ssid=ssid,
                discover_fn=lambda **_kwargs: [device],
                open_pot=open_pot, credentials_path=creds, store_path=store,
            )
            with self.assertRaisesRegex(ValueError, "at least 6"):
                panel.use_cooker_key({"secret": "ab"})
            with self.assertRaisesRegex(ValueError, "using that secret key"):
                panel.use_cooker_key({"secret": "Kitchen1"})
            saved = (creds.parent / "setup-secrets.json").read_text(encoding="utf-8")
            bootstrap = creds.read_text(encoding="utf-8")
            entered = bytes(range(32)).hex()
            with self.assertRaisesRegex(ValueError, "using that secret key"):
                panel.use_cooker_key({"secret": entered})
        self.assertEqual(seen["bootstrap_key"], bytes.fromhex(entered))
        self.assertIn("Kitchen1", saved)
        self.assertIn(b"Kitchen1".ljust(32, b"\x00").hex(), bootstrap)
        self.assertNotIn("00" * 32, bootstrap)

    def test_sound_returns_updated_status(self):
        panel = Panel(lambda: FakePot())
        muted = panel.sound(False)
        self.assertTrue(muted["is_muted"])
        self.assertEqual(muted["command_type"], "standby")
        audible = panel.sound(True)
        self.assertFalse(audible["is_muted"])

    def test_http_status_and_rejected_start(self):
        panel = Panel(lambda: FakePot())
        server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(panel))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        try:
            page = urlopen(f"http://127.0.0.1:{port}/").read().decode()
            self.assertIn("Instant Pot Controller", page)
            self.assertNotIn("<h2>Start</h2>", page)
            self.assertIn('id="pair"', page)
            status = json.loads(urlopen(f"http://127.0.0.1:{port}/api/status").read())
            self.assertIsNone(status["lid_is_open"])
            self.assertNotIn("raw_hex", status)
            request = Request(
                f"http://127.0.0.1:{port}/api/preset",
                data=json.dumps({"name": "manual", "cook_time": 1}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            started = json.loads(urlopen(request).read())
            self.assertEqual(started["command_type"], "execute")
        finally:
            server.shutdown()
            server.server_close()

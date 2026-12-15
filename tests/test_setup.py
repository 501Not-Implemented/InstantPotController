import json
import tempfile
import unittest
from pathlib import Path

from instantpot_local.setup import read_setup_mac, send_home_wifi
from instantpot_local.sst import CMD_SET_SECRET, CMD_WIFI, RSP_SET_SECRET, RSP_WIFI


class Reply:
    def __init__(self, payload):
        self.payload = payload


class FakeSocket:
    def __init__(self, host, port, timeout):
        self.host = host
        self.sent = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def send(self, frame):
        self.sent.append(frame)

    def wait_response(self, command, message_id, timeout=None, verbose=True):
        if command == RSP_SET_SECRET:
            return Reply(b"\x00\x00")
        if command == RSP_WIFI:
            return Reply(b"\x00")
        raise AssertionError(command)


SAMPLE_MAC = bytes.fromhex("aabbccddeeff")
SAMPLE_SSID = "HomeWiFi"


def _plain(mac):
    plain = bytearray(80)
    plain[63:69] = mac
    return bytes(plain)


def _text_mac(mac=SAMPLE_MAC):
    return ":".join(f"{byte:02x}" for byte in mac)


def _discover(mac=SAMPLE_MAC):
    def discover(host, timeout):
        return host, "", "Instant_Pot_x", _plain(mac)
    return discover


class SetupTests(unittest.TestCase):
    def test_short_secret_never_opens_a_socket(self):
        def fail(*_args, **_kwargs):
            raise AssertionError("socket")

        with self.assertRaisesRegex(ValueError, "at least 6"):
            send_home_wifi(
                SAMPLE_SSID, "secret", "ab", socket_cls=fail, discover_fn=fail, post_wait=0,
            )

    def test_generates_a_secret_when_the_user_does_not_supply_one(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "credentials.json"
            result = send_home_wifi(
                SAMPLE_SSID, "secret", "",
                credentials_path=path, socket_cls=FakeSocket, discover_fn=_discover(),
                post_wait=0,
            )
            stored = json.loads((path.parent / "setup-secrets.json").read_text(encoding="utf-8"))
        secret = stored[SAMPLE_MAC.hex()]
        self.assertEqual(result["accepted"], "new")
        self.assertNotIn("secret", result)
        self.assertTrue(secret.isalnum())
        self.assertGreaterEqual(len(secret), 6)
        self.assertNotEqual(secret, "secret")

    def test_saves_the_derived_key_and_not_the_password(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "credentials.json"
            result = send_home_wifi(
                SAMPLE_SSID, "secret", "Kitchen1",
                credentials_path=path, socket_cls=FakeSocket, discover_fn=_discover(),
                post_wait=0,
            )
            saved = path.read_text(encoding="utf-8")
        self.assertEqual(result["accepted"], "new")
        self.assertEqual(result["mac"], _text_mac())
        self.assertNotIn("secret", saved)
        self.assertNotIn("Kitchen1", saved)
        self.assertIn(SAMPLE_MAC.hex(), saved)

    def test_rejected_secret_names_the_key(self):
        class Reject(FakeSocket):
            def wait_response(self, command, message_id, timeout=None, verbose=True):
                if command == RSP_SET_SECRET:
                    return Reply(b"\x00\x02")
                return super().wait_response(command, message_id, timeout, verbose)

        def discover(host, timeout):
            raise TimeoutError("down")

        with self.assertRaisesRegex(ValueError, "kept its old Secret Key"):
            send_home_wifi(
                SAMPLE_SSID, "secret", "Kitchen1",
                socket_cls=Reject, discover_fn=discover, post_wait=0,
            )

    def test_setup_network_returns_the_mac(self):
        self.assertEqual(read_setup_mac(discover_fn=_discover()), _text_mac())

    def test_missing_setup_network_names_the_join(self):
        def discover(host, timeout):
            raise OSError("host is down")

        with self.assertRaisesRegex(ValueError, r"Instant_Pot_\[serial\].*Network & internet"):
            read_setup_mac(discover_fn=discover)

    def test_missing_cooker_tells_the_user_to_join_its_network(self):
        class Down:
            def __init__(self, host, port, timeout):
                raise OSError("host is down")

        def discover(host, timeout):
            raise OSError("host is down")

        with self.assertRaisesRegex(ValueError, r"Instant_Pot_\[serial\].*Network & internet"):
            send_home_wifi(
                SAMPLE_SSID, "secret", "Kitchen1",
                socket_cls=Down, discover_fn=discover, post_wait=0,
            )
        self.assertEqual(CMD_SET_SECRET, 0x0075)
        self.assertEqual(CMD_WIFI, 0x0070)

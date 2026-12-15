import os
import unittest

from instantpot_local.commands import (
    LOCAL_COMMANDS,
    run_offline_inventory,
    summarize_results,
)
from instantpot_local.protocol import Preset


class CommandInventoryTests(unittest.TestCase):

    def test_catalog_covers_all_presets(self):
        preset_cmd = next(c for c in LOCAL_COMMANDS if c.id == "preset")
        for preset in Preset:
            self.assertIn(preset.name.lower(), preset_cmd.description)

    def test_offline_inventory_passes(self):
        summary = summarize_results(run_offline_inventory())
        self.assertEqual(summary["failed"], 0, summary)

    def _live_pot(self):
        from instantpot_local.client import InstantPot
        from instantpot_local.credentials import load_bootstrap_key
        from instantpot_local.transport import discover

        host = os.environ.get("INSTANTPOT_HOST")
        ssid = os.environ.get("INSTANTPOT_SSID")
        if not host or not ssid:
            self.skipTest("set INSTANTPOT_HOST and INSTANTPOT_SSID")
        found = discover(host=host, timeout=3)
        self.assertTrue(found)
        device = found[0]
        key = load_bootstrap_key(device.mac)
        self.assertIsNotNone(key)
        return InstantPot(
            host, device.device_id, protocol=device.protocol, mac=device.mac,
            bootstrap_key=key, wifi_ssid=ssid,
        )

    @unittest.skipUnless(os.environ.get("INSTANTPOT_LIVE"), "set INSTANTPOT_LIVE=1 to probe LAN")
    def test_live_inventory_read_only(self):
        from instantpot_local.commands import run_live_inventory

        live = summarize_results(run_live_inventory(self._live_pot(), mutate=False))
        self.assertEqual(live["failed"], 0, live)

    @unittest.skipUnless(os.environ.get("INSTANTPOT_MUTATE"), "set INSTANTPOT_MUTATE=1 for settings tests")
    def test_live_inventory_mutate(self):
        from instantpot_local.commands import run_live_inventory

        live = summarize_results(run_live_inventory(self._live_pot(), mutate=True))
        self.assertEqual(live["failed"], 0, live)

    @unittest.skipUnless(os.environ.get("INSTANTPOT_COOK"), "set INSTANTPOT_COOK=1 for heating tests")
    def test_live_inventory_cook(self):
        from instantpot_local.commands import run_live_inventory

        live = summarize_results(
            run_live_inventory(self._live_pot(), mutate=True, cook=True)
        )
        self.assertEqual(live["failed"], 0, live)


if __name__ == "__main__":
    unittest.main()
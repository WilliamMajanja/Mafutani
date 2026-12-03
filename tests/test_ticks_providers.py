import os
import unittest
from ticks.providers.registry import default_registry, manager_from_env
from ticks.providers.manager import ProviderManager


class TestTicksProviders(unittest.TestCase):
    def test_registry_has_core(self):
        reg = default_registry()
        for name in ("binance", "coinbase", "kraken", "biquote"):
            self.assertIn(name, reg)

    def test_manager_selects_primary(self):
        reg = default_registry()
        mgr = ProviderManager(reg, primary="biquote", fallbacks=[])
        name, p = mgr.select(["BTCUSD"])
        self.assertEqual(name, "biquote")

    def test_provider_health_default_ok(self):
        reg = default_registry()
        self.assertTrue(reg["biquote"].health().ok)


if __name__ == "__main__":
    unittest.main()
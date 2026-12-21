"""Unit tests for the Install alongside Windows acceptance scenario."""

from __future__ import annotations

import unittest
from pathlib import Path

from business.install.context import scenario_check_ids
from framework.model import Architecture, StorageMode, TestMatrix

ROOT = Path(__file__).resolve().parents[1]


class AlongsideWindowsAcceptanceTests(unittest.TestCase):
    def test_alongside_windows_scenario_loads_for_both_architectures(self):
        matrix = TestMatrix.load(ROOT / "cases/install.json")
        scenario = next(
            item for item in matrix.scenarios if item.id == "uefi-nosb-alongside-windows"
        )
        self.assertIs(scenario.storage_mode, StorageMode.ALONGSIDE_WINDOWS)
        self.assertTrue(scenario.storage_mode.alongside_windows)
        self.assertEqual(scenario.disk_gib, 120)
        self.assertIn(Architecture.AMD64, scenario.architectures)
        self.assertIn(Architecture.ARM64, scenario.architectures)

    def test_alongside_windows_check_ids_include_seed_and_post_install_preservation(self):
        matrix = TestMatrix.load(ROOT / "cases/install.json")
        scenario = next(
            item for item in matrix.scenarios if item.id == "uefi-nosb-alongside-windows"
        )
        checks = scenario_check_ids(scenario)
        self.assertIn("live.windows-ntfs-seed", checks)
        self.assertLess(checks.index("live.windows-ntfs-seed"), checks.index("installer-ui"))
        self.assertIn("alongside.windows-ntfs-preserved", checks)
        self.assertIn("alongside.windows-esp-preserved", checks)
        self.assertNotIn("system.single-os-rtc-utc", checks)

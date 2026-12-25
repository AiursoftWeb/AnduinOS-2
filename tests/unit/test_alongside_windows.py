"""Unit tests for the Install alongside Windows acceptance scenario."""

from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from business.install.context import expects_single_os_rtc_utc, scenario_check_ids
from business.install.contracts import InstallationContracts
from framework.model import Architecture, StorageMode, TestMatrix

ROOT = Path(__file__).resolve().parents[1]


class _FakeContractsRunner(InstallationContracts):
    def __init__(self) -> None:
        self.defaults = SimpleNamespace(username="anduinostest")
        self.invoked: list[str] = []

    def _collect_gate_failure(self, scenario, identifier, callback, failures, artifacts) -> None:
        self.invoked.append(identifier)
        callback()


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

    def test_release_contracts_skip_single_os_rtc_utc_for_alongside_windows(self):
        matrix = TestMatrix.load(ROOT / "cases/install.json")
        alongside = next(
            item for item in matrix.scenarios if item.id == "uefi-nosb-alongside-windows"
        )
        single_os = next(
            item for item in matrix.scenarios if item.id == "uefi-nosb-offline-btrfs"
        )
        self.assertFalse(expects_single_os_rtc_utc(alongside))
        self.assertTrue(expects_single_os_rtc_utc(single_os))

        vm = SimpleNamespace(serial=object())
        with (
            patch("business.install.contracts.assert_release_contract"),
            patch("business.install.contracts.assert_single_os_rtc_utc_contract") as rtc_mock,
        ):
            runner = _FakeContractsRunner()
            runner._assert_installed_release_contracts(vm, alongside, Path("/tmp"))
            self.assertNotIn("system.single-os-rtc-utc", runner.invoked)
            self.assertTrue(set(runner.invoked).issubset(set(scenario_check_ids(alongside))))
            rtc_mock.assert_not_called()

            single_runner = _FakeContractsRunner()
            single_runner._assert_installed_release_contracts(vm, single_os, Path("/tmp"))
            self.assertIn("system.single-os-rtc-utc", single_runner.invoked)
            self.assertTrue(set(single_runner.invoked).issubset(set(scenario_check_ids(single_os))))
            rtc_mock.assert_called_once()

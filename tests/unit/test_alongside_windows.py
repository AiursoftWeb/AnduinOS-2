"""Unit tests for the Install alongside Windows acceptance scenario."""

from __future__ import annotations

import inspect
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from business.install.alongside_windows import AlongsideWindowsChecks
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

    def test_sentinel_digest_is_mountpoint_independent(self):
        seed_src = inspect.getsource(AlongsideWindowsChecks._seed_windows_ntfs_disk)
        verify_src = inspect.getsource(AlongsideWindowsChecks._verify_alongside_windows_preserved)
        seed_line = re.search(r"^sha=.*$", seed_src, re.MULTILINE)
        verify_line = re.search(r"^sha=.*$", verify_src, re.MULTILINE)
        self.assertIsNotNone(seed_line)
        self.assertIsNotNone(verify_line)

        with (
            tempfile.TemporaryDirectory(prefix="anduinos-winseed-") as seed_dir,
            tempfile.TemporaryDirectory(prefix="anduinos-wincheck-") as check_dir,
        ):
            for base in (seed_dir, check_dir):
                target = Path(base) / "Users" / "Anduin"
                target.mkdir(parents=True)
                (target / "hello.txt").write_text("AnduinOS Alongside Windows NTFS Sentinel\n")
                (target / "sentinel.bin").write_bytes(b"0123456789abcdef" * 64)

            seed_out = subprocess.check_output(
                ["bash", "-euo", "pipefail", "-c", f'mnt="$1"\n{seed_line.group(0)}\nprintf "%s\\n%s\\n" "$sha" "$PWD"', "_", seed_dir],
                text=True,
                cwd="/tmp",
            ).splitlines()
            verify_out = subprocess.check_output(
                ["bash", "-euo", "pipefail", "-c", f'mnt="$1"\n{verify_line.group(0)}\nprintf "%s\\n%s\\n" "$sha" "$PWD"', "_", check_dir],
                text=True,
                cwd="/tmp",
            ).splitlines()

            self.assertEqual(seed_out[0], verify_out[0])
            self.assertRegex(seed_out[0], r"^[0-9a-f]{64}$")
            self.assertEqual(seed_out[1], "/tmp")
            self.assertEqual(verify_out[1], "/tmp")

            # Mutating sentinel content must invalidate the digest.
            (Path(check_dir) / "Users" / "Anduin" / "hello.txt").write_text("tampered\n")
            mutated_sha = subprocess.check_output(
                ["bash", "-euo", "pipefail", "-c", f'mnt="$1"\n{verify_line.group(0)}\nprintf "%s\\n" "$sha"', "_", check_dir],
                text=True,
                cwd="/tmp",
            ).strip()
            self.assertNotEqual(seed_out[0], mutated_sha)

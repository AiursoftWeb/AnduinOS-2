"""Unit tests for the Secure Boot + TPM 2.0 Windows BootNext acceptance oracle."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from unit.support import *  # noqa: F403

from assertions.windows_bootnext import (
    WindowsOracleReading,
    assert_tpm_bitlocker_happy,
    assert_windows_oracle_absent,
    parse_windows_oracle,
    validate_windows_grub_contract,
    validate_windows_rtc_contract,
)
from business.install.windows_bootnext import windows_bootnext_post_install_check_ids
from assertions.install import _single_os_rtc_utc_contract_script
from business.install.context import scenario_check_ids
from framework.errors import ConfigurationError, TestFailure
from framework.firmware import FirmwareSelection
from framework.model import Architecture, Firmware, Network, StorageMode, TestMatrix, _load_scenario
from framework.qemu import QemuConfig, QemuVm


_PCR4 = "a" * 64
_PCR7 = "b" * 64
_PARTUUID = "12345678-9abc-def0-1234-56789abcdef0"


class WindowsOracleParserTests(unittest.TestCase):
    def test_parses_clean_and_ansi_wrapped_serial_output(self):
        raw = (
            "\x1b[2J\x1b[01;01H\r\n"
            "FAKE_WIN_ORACLE_START\r\n"
            "FAKE_WIN_ORACLE_SB=1\r\n"
            f"FAKE_WIN_ORACLE_PCR4={_PCR4}\r\n"
            f"FAKE_WIN_ORACLE_PCR7={_PCR7}\r\n"
            "FAKE_WIN_ORACLE_DONE\r\n"
        )
        reading = parse_windows_oracle(raw)
        self.assertEqual(WindowsOracleReading(1, _PCR4, _PCR7), reading)

    def test_rejects_oracle_errors_and_degenerate_digests(self):
        with self.assertRaisesRegex(TestFailure, "NO_TCG2"):
            parse_windows_oracle(
                "FAKE_WIN_ORACLE_START\nFAKE_WIN_ORACLE_ERROR=NO_TCG2\nFAKE_WIN_ORACLE_DONE\n"
            )
        with self.assertRaisesRegex(TestFailure, "degenerate PCR 7"):
            parse_windows_oracle(
                "FAKE_WIN_ORACLE_START\n"
                "FAKE_WIN_ORACLE_SB=1\n"
                f"FAKE_WIN_ORACLE_PCR4={_PCR4}\n"
                f"FAKE_WIN_ORACLE_PCR7={'0' * 64}\n"
                "FAKE_WIN_ORACLE_DONE\n"
            )
        with self.assertRaisesRegex(TestFailure, "truncated"):
            parse_windows_oracle(
                f"FAKE_WIN_ORACLE_START\nFAKE_WIN_ORACLE_SB=1\nFAKE_WIN_ORACLE_PCR4={_PCR4}\n"
            )

    def test_assert_windows_oracle_absent_detects_chainload_fallback(self):
        assert_windows_oracle_absent("BdsDxe: loading Boot0002 'AnduinOS'\r\n")
        with self.assertRaisesRegex(TestFailure, "fell back to chainloading"):
            assert_windows_oracle_absent("FAKE_WIN_ORACLE_START\r\nFAKE_WIN_ORACLE_SB=1\r\n")

    def test_bitlocker_oracle_enforces_secure_boot_pcr7_and_pcr4(self):
        baseline = WindowsOracleReading(1, _PCR4, _PCR7)
        assert_tpm_bitlocker_happy(baseline, WindowsOracleReading(1, _PCR4, _PCR7))
        with self.assertRaisesRegex(TestFailure, "PCR 7 mismatch"):
            assert_tpm_bitlocker_happy(baseline, WindowsOracleReading(1, _PCR4, "c" * 64))
        with self.assertRaisesRegex(TestFailure, "PCR 4 mismatch"):
            assert_tpm_bitlocker_happy(baseline, WindowsOracleReading(1, "d" * 64, _PCR7))
        with self.assertRaisesRegex(TestFailure, "Secure Boot enabled"):
            assert_tpm_bitlocker_happy(baseline, WindowsOracleReading(0, _PCR4, _PCR7))


class WindowsGrubContractTests(unittest.TestCase):
    def _sample(self, suffix: str) -> tuple[str, str]:
        script = (
            "#!/bin/sh\n"
            f'if [ -n "${{fw_path}}" -a -f "${{fw_path}}/bootnext{suffix}.efi" ]; then\n'
            f'  chainloader "${{fw_path}}/bootnext{suffix}.efi" --partuuid {_PARTUUID} --loader /EFI/Microsoft/Boot/bootmgfw.efi\n'
            "fi\n"
            "chainloader /EFI/Microsoft/Boot/bootmgfw.efi\n"
        )
        cfg = (
            "menuentry 'Windows Boot Manager' --class windows {\n"
            f"    chainloader /EFI/AnduinOS/bootnext{suffix}.efi --partuuid {_PARTUUID} --loader /EFI/Microsoft/Boot/bootmgfw.efi\n"
            "    chainloader /EFI/Microsoft/Boot/bootmgfw.efi\n"
            "}\n"
        )
        return script, cfg

    def test_accepts_amd64_and_arm64_and_rejects_mismatched_arch_or_fallback(self):
        for arch, suffix in ((Architecture.AMD64, "x64"), (Architecture.ARM64, "aa64")):
            script, cfg = self._sample(suffix)
            validate_windows_grub_contract(
                script, cfg, esp_partuuid=_PARTUUID.upper(), architecture=arch
            )
            other_arch = Architecture.ARM64 if arch is Architecture.AMD64 else Architecture.AMD64
            with self.assertRaises(TestFailure):
                validate_windows_grub_contract(
                    script, cfg, esp_partuuid=_PARTUUID, architecture=other_arch
                )
        script, cfg = self._sample("x64")
        with self.assertRaisesRegex(TestFailure, "chainload fallback"):
            validate_windows_grub_contract(
                script,
                cfg.replace("chainloader /EFI/Microsoft/Boot/bootmgfw.efi", ""),
                esp_partuuid=_PARTUUID,
                architecture=Architecture.AMD64,
            )


class WindowsBootNextScenarioAndQemuTests(unittest.TestCase):
    def test_matrix_scenario_and_validation_rules(self):
        matrix = TestMatrix.load(ROOT / "cases/install.json")
        scenario = next(s for s in matrix.scenarios if s.id == "uefi-sb-windows-bootnext")
        self.assertEqual(StorageMode.WINDOWS_BOOTNEXT, scenario.storage_mode)
        self.assertEqual(Firmware.UEFI_SECURE_BOOT, scenario.firmware)
        self.assertEqual((Architecture.AMD64, Architecture.ARM64), scenario.architectures)
        self.assertEqual(64, scenario.disk_gib)
        checks = scenario_check_ids(scenario)
        self.assertEqual("windows.oracle-baseline", checks[0])
        post = windows_bootnext_post_install_check_ids()
        self.assertEqual(post, checks[-len(post):])
        self.assertIn("secure-boot.first-boot-green", checks)

        raw = json.loads((ROOT / "cases/install.json").read_text(encoding="utf-8"))
        base_case = next(c for c in raw["cases"] if c["id"] == "uefi-sb-windows-bootnext")
        for mutation in (
            {"firmware": "uefi-nosb", "mok_enrollment": False},
            {"filesystem": "btrfs", "snapshots_manager": True},
            {"disk_gib": 50},
        ):
            bad = {**base_case, **mutation}
            with self.assertRaises(ConfigurationError):
                _load_scenario(bad)

    def test_qemu_command_attaches_arch_appropriate_tpm_device_when_enabled(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for arch, expected_device in (
                (Architecture.AMD64, "tpm-tis,tpmdev=tpm0"),
                (Architecture.ARM64, "tpm-tis-device,tpmdev=tpm0"),
            ):
                vm = QemuVm(
                    QemuConfig(
                        architecture=arch,
                        firmware=Firmware.UEFI_SECURE_BOOT,
                        network=Network.OFFLINE,
                        memory_mib=2048,
                        cpus=2,
                        disk_gib=64,
                        ssh_forward_port=22222,
                        iso=root / "test.iso",
                        disk=root / "target.qcow2",
                        variables=root / "vars.fd",
                        firmware_selection=FirmwareSelection(
                            code=root / "code.fd",
                            variables_template=root / "vars-template.fd",
                        ),
                        artifacts=root,
                        qemu_binary="qemu-system-x86_64" if arch is Architecture.AMD64 else "qemu-system-aarch64",
                        acceleration="kvm",
                        tpm=True,
                        tpm_state_dir=root / "tpm",
                    )
                )
                vm._runtime = tempfile.TemporaryDirectory(dir=root)
                try:
                    cmd = vm.command(attach_iso=False)
                finally:
                    vm._runtime.cleanup()
                    vm._runtime = None
                self.assertIn("emulator,id=tpm0,chardev=chrtpm", cmd)
                self.assertIn(expected_device, cmd)


class WindowsRtcContractTests(unittest.TestCase):
    def test_accepts_canonical_local_adjtime(self):
        validate_windows_rtc_contract("0.0 0 0\n0\nLOCAL\n")
        validate_windows_rtc_contract("0.0 0 0\r\n0\r\nLOCAL\r\n")

    def test_rejects_utc_or_malformed_adjtime(self):
        for bad in ("", "0.0 0 0\n0\nUTC\n", "LOCAL\n"):
            with self.subTest(bad=bad), self.assertRaisesRegex(
                TestFailure, "LOCAL RTC"
            ):
                validate_windows_rtc_contract(bad)

    def test_single_os_rtc_utc_check_runs_only_for_non_windows_scenarios(self):
        script = _single_os_rtc_utc_contract_script()
        self.assertIn("timedatectl show -p LocalRTC --value", script)
        self.assertIn('test "$local_rtc" = no', script)
        self.assertIn('test "$adjtime_present" = no', script)
        matrix = TestMatrix.load(Path(__file__).resolve().parents[1] / "cases/install.json")
        for case in matrix.scenarios:
            checks = scenario_check_ids(case)
            if case.storage_mode.windows_bootnext or case.storage_mode.alongside_windows:
                self.assertNotIn("system.single-os-rtc-utc", checks)
            else:
                self.assertIn("system.single-os-rtc-utc", checks)

"""Encrypted installation, GRUB unlock, TRIM passthrough, and RE binding tests."""

from __future__ import annotations

import contextlib
import json
import tempfile
import unittest
from pathlib import Path

from assertions.install import (
    _encrypted_storage_and_trim_contract_script,
    _recovery_volume_contract_script,
)
from business.install import ScenarioRunner, scenario_check_ids
from framework.errors import ConfigurationError, ProtocolError
from framework.grub import unlock_encrypted_grub_root
from framework.firmware import FirmwareSelection
from framework.model import Architecture, Filesystem, Firmware, Network, TestMatrix
from framework.qemu import QemuConfig, QemuVm
from framework.serial import CommandResult, SerialConsole
from framework.visual import grub_unlock_prompt_visible
from unit.support import ROOT


def _write_ppm(
    path: Path,
    width: int,
    height: int,
    *,
    background: tuple[int, int, int] = (17, 30, 50),
    border_y: int | None = None,
    border_color: tuple[int, int, int] = (50, 129, 234),
    text_rows: tuple[int, ...] = (),
    text_x_range: tuple[int, int] | None = None,
    fill_hyperfluent: bool = False,
) -> Path:
    pixels = bytearray(background * (width * height))

    def set_pixel(x: int, y: int, rgb: tuple[int, int, int]) -> None:
        offset = (y * width + x) * 3
        pixels[offset : offset + 3] = bytes(rgb)

    if fill_hyperfluent:
        for x_percent, y_percent in ((85, 50), (75, 55), (82, 65)):
            set_pixel(width * x_percent // 100, height * y_percent // 100, (10, 40, 180))

    if border_y is not None:
        for x in range(width * 8 // 100, width * 92 // 100):
            set_pixel(x, border_y, border_color)

    left, right = text_x_range or (width * 10 // 100, width * 48 // 100)
    for top in text_rows:
        for y in range(top, top + 10):
            for x in range(left, right, 2):
                set_pixel(x, y, (235, 240, 245))

    header = f"P6\n{width} {height}\n255\n".encode("ascii")
    path.write_bytes(header + bytes(pixels))
    return path


class _FakeUnlockQmp:
    def __init__(self, frame_factory, on_return=None):
        self._frame_factory = frame_factory
        self._on_return = on_return
        self.typed: list[str] = []
        self.keys: list[str] = []

    def screendump(self, destination: Path) -> None:
        self._frame_factory(destination)

    def type_text(self, value: str, interval: float = 0.08) -> None:
        self.typed.append(value)

    def send_key(self, key: str, hold_ms: int = 80) -> None:
        self.keys.append(key)
        if key == "ret" and self._on_return is not None:
            self._on_return(len(self.keys))


class _FakeUnlockConsole:
    def __init__(self):
        self.has_kernel_console_marker = False
        self.captured = False

    @contextlib.contextmanager
    def capture_output(self):
        self.captured = True
        yield


class EncryptedInstallAndTrimTests(unittest.TestCase):
    def test_matrix_contains_dual_arch_encrypted_scenarios(self):
        matrix = TestMatrix.load(ROOT / "cases/install.json")
        self.assertTrue(matrix.defaults.disk_password)
        encrypted = [case for case in matrix.scenarios if case.encrypted]
        self.assertEqual(
            ["uefi-nosb-offline-btrfs-encrypted", "uefi-nosb-offline-ext4-encrypted"],
            [case.id for case in encrypted],
        )
        btrfs_case = encrypted[0]
        self.assertEqual((Architecture.AMD64, Architecture.ARM64), btrfs_case.architectures)
        self.assertIs(Firmware.UEFI_NO_SECURE_BOOT, btrfs_case.firmware)
        self.assertTrue(btrfs_case.pro_entitlement)
        self.assertTrue(btrfs_case.snapshots_manager)
        ext4_case = encrypted[1]
        self.assertEqual((Architecture.AMD64, Architecture.ARM64), ext4_case.architectures)
        self.assertIs(Firmware.UEFI_NO_SECURE_BOOT, ext4_case.firmware)
        self.assertIs(Filesystem.EXT4, ext4_case.filesystem)
        self.assertTrue(ext4_case.pro_entitlement)
        self.assertFalse(ext4_case.snapshots_manager)

    def test_matrix_rejects_invalid_encrypted_scenario_combinations(self):
        raw = json.loads((ROOT / "cases/install.json").read_text(encoding="utf-8"))
        for mutation in (
            {"encrypted": "yes"},
            {"firmware": "bios", "architectures": ["amd64"]},
            {"pro_entitlement": False},
            {"storage_mode": "manual-small-disk", "disk_gib": 23},
        ):
            candidate = json.loads(json.dumps(raw))
            target = next(
                item for item in candidate["cases"] if item["id"] == "uefi-nosb-offline-btrfs-encrypted"
            )
            target.update(mutation)
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "matrix.json"
                path.write_text(json.dumps(candidate), encoding="utf-8")
                with self.assertRaises(ConfigurationError):
                    TestMatrix.load(path)

    def test_check_plan_declares_encrypted_trim_only_for_encrypted_scenarios(self):
        matrix = TestMatrix.load(ROOT / "cases/install.json")
        for case in matrix.scenarios:
            checks = scenario_check_ids(case)
            if case.encrypted:
                self.assertIn("storage.encrypted-trim", checks)
                self.assertEqual(
                    checks.index("factory-recovery-baselines") + 1,
                    checks.index("storage.encrypted-trim"),
                )
            else:
                self.assertNotIn("storage.encrypted-trim", checks)

    def test_qemu_target_drive_enables_discard_unmap(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = QemuConfig(
                architecture=Architecture.AMD64,
                firmware=Firmware.UEFI_NO_SECURE_BOOT,
                network=Network.OFFLINE,
                memory_mib=4096,
                cpus=2,
                disk_gib=50,
                ssh_forward_port=2222,
                iso=root / "test.iso",
                disk=root / "target.qcow2",
                variables=root / "OVMF_VARS.fd",
                firmware_selection=FirmwareSelection(
                    code=root / "OVMF_CODE.fd",
                    variables_template=root / "OVMF_VARS.fd",
                ),
                artifacts=root / "artifacts",
                qemu_binary="qemu-system-x86_64",
                acceleration="tcg",
                restrict_network=True,
            )
            vm = QemuVm(config)
            vm._runtime = tempfile.TemporaryDirectory()
            try:
                cmd = vm.command(attach_iso=False)
            finally:
                vm._runtime.cleanup()
                vm._runtime = None
            target_drive = next(arg for arg in cmd if "id=target" in arg)
            self.assertIn("format=qcow2", target_drive)
            self.assertIn("discard=unmap", target_drive)

    def test_grub_unlock_prompt_visual_detector(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            valid = _write_ppm(
                root / "valid.ppm",
                1280,
                800,
                border_y=240,
                text_rows=(260, 282, 304, 344),
            )
            self.assertTrue(grub_unlock_prompt_visible(valid))

            # Black firmware frame must fail.
            black = _write_ppm(root / "black.ppm", 1280, 800, background=(0, 0, 0))
            self.assertFalse(grub_unlock_prompt_visible(black))

            # Menu screen before terminal-box opens must fail (no blue border).
            menu = _write_ppm(
                root / "menu.ppm",
                1280,
                800,
                border_y=None,
                text_rows=(390,),
                text_x_range=(390, 640),
            )
            self.assertFalse(grub_unlock_prompt_visible(menu))

            # Real GRUB font (1-2px gap between the 3 instruction lines, then a
            # blank line before "Enter passphrase...") must pass.
            tight_valid = _write_ppm(
                root / "tight_valid.ppm",
                1280,
                800,
                border_y=224,
                text_rows=(249, 261, 273, 305),
            )
            self.assertTrue(grub_unlock_prompt_visible(tight_valid))

            # Terminal box with only 3 tightly spaced header lines (before
            # cryptomount prints the blank line and passphrase prompt) must fail.
            tight_partial = _write_ppm(
                root / "tight_partial.ppm",
                1280,
                800,
                border_y=224,
                text_rows=(249, 261, 273),
            )
            self.assertFalse(grub_unlock_prompt_visible(tight_partial))

            # Terminal box with only 3 lines (before cryptomount prompt) must fail.
            partial = _write_ppm(
                root / "partial.ppm",
                1280,
                800,
                border_y=240,
                text_rows=(260, 282, 304),
            )
            self.assertFalse(grub_unlock_prompt_visible(partial))

            # HyperFluent theme frame must fail.
            hyperfluent = _write_ppm(
                root / "hyperfluent.ppm",
                1280,
                800,
                border_y=240,
                text_rows=(260, 282, 304, 344),
                fill_hyperfluent=True,
            )
            self.assertFalse(grub_unlock_prompt_visible(hyperfluent))

    def test_unlock_encrypted_grub_root_submits_passphrase_without_leaking_secret(self):
        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            console = _FakeUnlockConsole()
            screenshots: list[str] = []
            passphrase = "AnduinOS-Disk-123!"

            def make_frame(path: Path) -> None:
                _write_ppm(path, 1280, 800, border_y=240, text_rows=(260, 282, 304, 344))

            def on_return(_count: int) -> None:
                console.has_kernel_console_marker = True

            qmp = _FakeUnlockQmp(make_frame, on_return=on_return)
            unlock_encrypted_grub_root(
                qmp,
                console,
                passphrase,
                prompt_timeout=10.0,
                unlock_timeout=10.0,
                artifacts=artifacts,
                screenshot_callback=screenshots.append,
            )
            self.assertTrue(console.captured)
            self.assertEqual([passphrase], qmp.typed)
            self.assertEqual(["ret"], qmp.keys)
            self.assertEqual(["grub-unlock-prompt"], screenshots)
            evidence = (artifacts / "grub-unlock.txt").read_text(encoding="utf-8")
            self.assertIn("attempts=1", evidence)
            self.assertIn("kernel_console_reached=yes", evidence)
            self.assertNotIn(passphrase, evidence)

    def test_unlock_encrypted_grub_root_fails_when_prompt_never_appears(self):
        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            console = _FakeUnlockConsole()
            screenshots: list[str] = []
            qmp = _FakeUnlockQmp(
                lambda path: _write_ppm(path, 1280, 800, background=(0, 0, 0))
            )
            with self.assertRaises(ProtocolError):
                unlock_encrypted_grub_root(
                    qmp,
                    console,
                    "AnduinOS-Disk-123!",
                    prompt_timeout=0.3,
                    unlock_timeout=1.0,
                    artifacts=artifacts,
                    screenshot_callback=screenshots.append,
                )
            self.assertEqual(["grub-unlock-prompt-missing"], screenshots)
            self.assertEqual([], qmp.typed)

    def test_serial_console_detects_split_kernel_console_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            console = SerialConsole(Path(directory) / "serial.sock", Path(directory) / "serial.log")
            self.assertFalse(console.has_kernel_console_marker)
            console._record_chunk(b"[    0.000000] Kernel comm")
            self.assertFalse(console.has_kernel_console_marker)
            console._record_chunk(b"and line: root=UUID=test\n")
            self.assertTrue(console.has_kernel_console_marker)

    def test_recovery_volume_contract_verifies_encrypted_binding_and_redeploy(self):
        enc_script = _recovery_volume_contract_script(True, encrypted=True)
        self.assertIn("encrypted = True", enc_script)
        self.assertIn("anduinos.recovery.luks=", enc_script)
        self.assertIn("newc:/anduinos-unlock.key:($system)$machine_key", enc_script)
        self.assertIn("/usr/libexec/anduinos-recovery-env", enc_script)
        self.assertIn("'deploy', '--if-present'", enc_script)
        self.assertIn("recovery-encrypted-binding=verified,redeploy-ok", enc_script)

        plain_script = _recovery_volume_contract_script(True, encrypted=False)
        self.assertIn("encrypted = False", plain_script)
        self.assertIn("assert 'luks_uuid' not in binding", plain_script)

    def test_encrypted_storage_and_trim_contract_script_covers_full_stack(self):
        script = _encrypted_storage_and_trim_contract_script("btrfs")
        for token in (
            "/dev/mapper/anduinos-root",
            "['crypt', 'part', 'disk']",
            "allow_discards",
            "allow-discards",
            "discard_granularity",
            "discard_max_bytes",
            "{'luks', 'discard', 'x-initrd.attach'}",
            "lsinitrd', '-f', '/etc/crypttab'",
            "/etc/anduinos-luks/machine.key",
            "anduinos_unlock",
            "discard=async",
            "fstrim.timer",
            "fstrim', '-v', '/'",
            "fstrim', '-av'",
            "anduinos-swap",
            "sw,discard=once,pri=10 0 0",
            "AllowHibernation=no",
        ):
            self.assertIn(token, script)

    def test_show_target_grub_once_opens_and_closes_luks2_with_keyfile(self):
        matrix = TestMatrix.load(ROOT / "cases/install.json")
        scenario = next(case for case in matrix.scenarios if case.encrypted)
        uploaded: list[tuple[str, int, bytes]] = []
        scripts: list[str] = []

        class _FakeSerial:
            def upload(self, local: Path, remote: str, mode: int = 0o644) -> None:
                uploaded.append((remote, mode, local.read_bytes()))

            def run(self, script: str, timeout: float = 120, check: bool = True) -> CommandResult:
                scripts.append(script)
                if script.startswith("rm -f "):
                    return CommandResult("", 0)
                return CommandResult(
                    "ANDUINOS_TARGET_KERNEL_SHA256=" + "a" * 64 + "\n"
                    "ANDUINOS_ISO_KERNEL_SHA256=" + "a" * 64 + "\n"
                    "ANDUINOS_INITRD_CHECK=ok\n"
                    "ANDUINOS_INITRD_CRYPTTAB_DISCARD=ok\n"
                    "ANDUINOS_KERNEL=vmlinuz-6.19.0-test\n"
                    "ANDUINOS_INITRD=initrd.img-6.19.0-test\n",
                    0,
                )

        class _FakeVm:
            serial = _FakeSerial()

        runner = object.__new__(ScenarioRunner)
        runner.architecture = Architecture.AMD64
        runner.defaults = matrix.defaults
        with tempfile.TemporaryDirectory() as directory:
            boot_files = runner._show_target_grub_once(_FakeVm(), scenario, Path(directory))
        self.assertEqual("/@root/boot/vmlinuz-6.19.0-test", boot_files.kernel)
        self.assertEqual("/@root/boot/initrd.img-6.19.0-test", boot_files.initrd)
        self.assertEqual(1, len(uploaded))
        self.assertEqual(0o600, uploaded[0][1])
        self.assertEqual(matrix.defaults.disk_password.encode("utf-8"), uploaded[0][2])
        self.assertIn("cryptsetup open --type luks2 --allow-discards --key-file", scripts[0])
        self.assertIn("ANDUINOS_INITRD_CRYPTTAB_DISCARD=ok", scripts[0])
        self.assertIn('cryptsetup close "$mapper_name"', scripts[0])
        self.assertNotIn(matrix.defaults.disk_password, scripts[0])
        self.assertTrue(scripts[-1].startswith("rm -f /run/anduinos-target-key-"))

    def test_installer_driver_wires_encryption_controls_and_summary(self):
        core = (ROOT / "assertions/guest/ui/core.py").read_text(encoding="utf-8")
        installer = (ROOT / "assertions/guest/ui/installer.py").read_text(encoding="utf-8")
        self.assertIn('"recovery_key_saved":', core)
        self.assertIn('"encrypt_disk_swap":', core)
        self.assertIn("def configure_disk_encryption(", installer)
        self.assertIn('assert_toggle("encrypt_disk_swap", sensitive=True, active=True)', installer)
        self.assertIn('set_toggle("recovery_key_saved", True)', installer)
        self.assertIn('require("Disk encryption: LUKS2", "磁盘加密: LUKS2")', installer)

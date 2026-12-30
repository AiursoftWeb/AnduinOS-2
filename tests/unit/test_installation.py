"""Installation, firmware, storage, and Wi-Fi tests."""

import ast
import os
import subprocess
from contextlib import nullcontext

from unit.support import *  # noqa: F403


class InstalledTestMirrorTests(unittest.TestCase):
    def test_only_online_cases_prepare_the_mirror_after_product_contracts(self):
        matrix = TestMatrix.load(ROOT / "cases/install.json")
        for scenario in matrix.scenarios:
            with self.subTest(case=scenario.id):
                checks = scenario_check_ids(scenario)
                if scenario.network is not Network.ONLINE:
                    self.assertNotIn("apt.test-mirror", checks)
                else:
                    self.assertLess(
                        checks.index("factory-recovery-baselines"),
                        checks.index("apt.test-mirror"),
                    )
                    self.assertLess(
                        checks.index("apt.test-mirror"),
                        checks.index("regional.installed-zh-cn"),
                    )

    def test_failed_refresh_preserves_output_and_fails_preparation(self):
        result = SimpleNamespace(returncode=100, stdout="APT refresh failed\n")
        console = SimpleNamespace(run=lambda *args, **kwargs: result)
        runner = object.__new__(ScenarioRunner)
        runner.status = lambda *args: None
        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            with self.assertRaisesRegex(TestFailure, "mirror preparation failed"):
                runner._prepare_installed_test_mirror(
                    SimpleNamespace(serial=console),
                    SimpleNamespace(id="online"),
                    artifacts,
                )
            self.assertIn(
                result.stdout,
                (artifacts / "installed-test-mirror.txt").read_text(),
            )


class SystemReleaseContractTests(unittest.TestCase):
    def test_media_contract_is_independent_of_suite_and_architecture(self):
        from framework.iso import _parse_release
        for arch in Architecture:
            for version, codename in (("2.0.6", "resolute"), ("2.1.0", "stonking"),
                                      ("9.8.7", "future-suite")):
                with self.subTest(arch=arch, codename=codename):
                    content = f"AnduinOS {version} {codename} - Release {arch.value} (20261102)\n"
                    self.assertEqual((version, codename), _parse_release(content, arch))

    def test_missing_malformed_or_wrong_architecture_metadata_is_rejected(self):
        from framework.iso import _parse_release
        for content in ("", "AnduinOS", "AnduinOS 2.0.6 resolute - Release arm64 (20261102)",
                        "AnduinOS 2.0.6 resolute - Release amd64 (20261102)\nextra"):
            with self.subTest(content=content), self.assertRaises(ConfigurationError):
                _parse_release(content, Architecture.AMD64)

    def test_system_identity_must_match_media_in_every_file(self):
        from assertions.install import validate_system_release
        for version, codename in (("2.0.6", "resolute"), ("2.1.0", "stonking"),
                                  ("9.8.7", "future-suite")):
            identity = {
                path: {"ID": "anduinos", "VERSION_ID": version,
                       "VERSION_CODENAME": codename, "UBUNTU_CODENAME": codename}
                for path in ("/etc/os-release", "/usr/lib/os-release")
            }
            identity["/etc/lsb-release"] = {
                "DISTRIB_RELEASE": version, "DISTRIB_CODENAME": codename,
            }
            validate_system_release(identity, version, codename)
            # Development ISOs may carry a newer build version than the base-files package.
            validate_system_release(identity, "99.9.9", codename)
            for path, values in identity.items():
                for key in values:
                    with self.subTest(version=version, path=path, key=key):
                        broken = {name: dict(data) for name, data in identity.items()}
                        broken[path][key] = "" if key in ("VERSION_ID", "DISTRIB_RELEASE") else "stale"
                        with self.assertRaises(TestFailure):
                            validate_system_release(broken, version, codename)
            for path in identity:
                broken = dict(identity)
                del broken[path]
                with self.subTest(missing=path), self.assertRaises(TestFailure):
                    validate_system_release(broken, version, codename)


class GrubRestorationDeadlineTests(unittest.TestCase):
    def test_durable_restoration_is_not_cut_off_by_short_serial_deadline(self):
        for relative in ("business/install/phases.py", "business/desktop/runner.py"):
            with self.subTest(relative=relative):
                tree = ast.parse((ROOT / relative).read_text())
                calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                         and node.args and isinstance(node.args[0], ast.Call)
                         and isinstance(node.args[0].func, ast.Name)
                         and node.args[0].func.id == "render_installed_grub_restoration"]
                self.assertEqual(1, len(calls))
                timeout = next(item.value for item in calls[0].keywords if item.arg == "timeout")
                self.assertIsInstance(timeout, ast.Constant)
                self.assertGreaterEqual(timeout.value, 120)


class WifiMigrationOracleTests(unittest.TestCase):
    _UUID = "a356839e-2ef2-4f56-abb0-294873676e41"

    def _good_evidence(self):
        return {
            "schema_version": 1,
            "auto_reconnected": True,
            "ssid": WIFI_LAB_SSID,
            "uuid": self._UUID,
            "device": "wlan0",
            "ipv4": "10.77.0.42/24",
            "gateway_reachable": True,
            "ethernet_carrier": "down",
            "profile_path": f"/etc/netplan/90-NM-{self._UUID}.yaml",
            "profile_regular": True,
            "profile_symlink": False,
            "profile_uid": 0,
            "profile_gid": 0,
            "profile_mode": "0600",
            "netplan_mapping": "valid",
        }

    def test_good_reconnect_evidence_passes(self):
        validate_reconnect_evidence(
            self._good_evidence(),
            expected_ssid=WIFI_LAB_SSID,
            expected_uuid=self._UUID,
        )

    def test_generated_wifi_guest_scripts_are_valid_bash(self):
        password = "unit-test-wifi-password"
        scripts = (
            WifiLab(password=password)._setup_script(),
            _live_profile_script(WIFI_LAB_SSID, "wlan0"),
            _installed_reconnect_script(WIFI_LAB_SSID, self._UUID),
        )
        self.assertNotIn(password, scripts[0].splitlines()[0])
        for script in scripts:
            result = subprocess.run(
                ("bash", "-n"),
                input=script,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            self.assertEqual(0, result.returncode, result.stderr)

    def test_fault_injection_rejects_every_wifi_safety_boundary(self):
        faults = {
            "did-not-autoconnect": {"auto_reconnected": False},
            "wrong-ssid": {"ssid": "Evil-Twin"},
            "wrong-uuid": {"uuid": "b356839e-2ef2-4f56-abb0-294873676e41"},
            "no-dhcp": {"ipv4": "192.0.2.42/24"},
            "gateway-dead": {"gateway_reachable": False},
            "ethernet-fallback": {"ethernet_carrier": "up"},
            "wrong-profile": {"profile_path": "/etc/netplan/wrong.yaml"},
            "profile-symlink": {"profile_symlink": True},
            "profile-not-regular": {"profile_regular": False},
            "profile-owner": {"profile_uid": 1000},
            "profile-group": {"profile_gid": 1000},
            "profile-mode": {"profile_mode": "0644"},
            "mapping-invalid": {"netplan_mapping": "invalid"},
        }
        for label, mutation in faults.items():
            with self.subTest(label=label):
                evidence = self._good_evidence()
                evidence.update(mutation)
                with self.assertRaises(TestFailure):
                    validate_reconnect_evidence(
                        evidence,
                        expected_ssid=WIFI_LAB_SSID,
                        expected_uuid=self._UUID,
                    )

    def test_wifi_secret_artifact_audit_detects_chunk_boundary_leak(self):
        secret = "0123456789abcdef0123456789abcdef"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            clean = root / "clean.bin"
            clean.write_bytes(b"safe evidence")
            assert_secret_absent(root, secret)
            leaked = root / "serial.log"
            leaked.write_bytes(
                b"A" * (1024 * 1024 - 7)
                + secret.encode("ascii")
                + b"tail"
            )
            with self.assertRaisesRegex(TestFailure, "serial.log"):
                assert_secret_absent(root, secret)

    def test_wifi_secret_artifact_audit_handles_one_byte_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "clean.bin").write_bytes(b"safe evidence")
            assert_secret_absent(root, "Z")
            (root / "leaked.bin").write_bytes(b"safe evidenceZ")
            with self.assertRaisesRegex(TestFailure, "leaked.bin"):
                assert_secret_absent(root, "Z")


class FactoryRecoveryContractTests(unittest.TestCase):
    _ROOT_ID = "aaaaaaaa-1111-4222-8333-bbbbbbbbbbbb"
    _HOME_ID = "cccccccc-4444-4555-8666-dddddddddddd"

    @staticmethod
    def _metadata_probe() -> str:
        script = _snapshots_manager_contract_script(True)
        return script.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]

    def _run_metadata_probe(self, root_record, home_record, *, duplicate=False):
        with tempfile.TemporaryDirectory() as directory:
            store = Path(directory)
            root_metadata = store / "metadata"
            home_metadata = store / "personal" / "metadata"
            root_metadata.mkdir(parents=True)
            home_metadata.mkdir(parents=True)
            (root_metadata / f"{self._ROOT_ID}.json").write_text(
                json.dumps(root_record),
                encoding="utf-8",
            )
            (home_metadata / f"{self._HOME_ID}.json").write_text(
                json.dumps(home_record),
                encoding="utf-8",
            )
            if duplicate:
                duplicate_record = dict(root_record)
                duplicate_record["id"] = "eeeeeeee-7777-4888-8999-ffffffffffff"
                (root_metadata / f"{duplicate_record['id']}.json").write_text(
                    json.dumps(duplicate_record),
                    encoding="utf-8",
                )
            return subprocess.run(
                (
                    "python3",
                    "-",
                    str(store),
                    self._ROOT_ID,
                    self._HOME_ID,
                ),
                input=self._metadata_probe(),
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )

    def _factory_records(self):
        common = {
            "kind": "factory",
            "state": "ready",
            "pinned": True,
            "snapshot_uuid": "99999999-1111-4222-8333-aaaaaaaaaaaa",
        }
        return (
            {**common, "id": self._ROOT_ID, "title": "New OS"},
            {**common, "id": self._HOME_ID, "title": "New OS Home"},
        )

    def test_btrfs_contract_requires_two_verified_factory_baselines(self):
        script = _snapshots_manager_contract_script(True)
        syntax = subprocess.run(
            ("bash", "-n"),
            input=script,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(0, syntax.returncode, syntax.stderr)
        self.assertIn(
            'factory_status=$("$provisioner" --check)',
            script,
        )
        self.assertIn('"New OS", "system"', script)
        self.assertIn('"New OS Home", "home"', script)
        self.assertIn('"kind": "factory"', script)
        self.assertIn('"state": "ready"', script)
        self.assertIn('"pinned": True', script)
        self.assertIn("factory-record-count=2", script)
        self.assertEqual(2, script.count("btrfs subvolume show --raw"))
        self.assertNotIn("print $1; exit", script)
        self.assertNotIn("apt-mark showmanual | grep", script)
        self.assertEqual(2, script.count("btrfs property get -ts"))

    def test_factory_metadata_probe_accepts_only_the_two_bound_records(self):
        root, home = self._factory_records()
        result = self._run_metadata_probe(root, home)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("factory-record-count=2", result.stdout)

        faults = {
            "root-title": ({**root, "title": "Almost New OS"}, home, False),
            "home-state": (root, {**home, "state": "broken"}, False),
            "home-unpinned": (root, {**home, "pinned": False}, False),
            "invalid-uuid": (root, {**home, "snapshot_uuid": "invalid"}, False),
            "duplicate-root": (root, home, True),
        }
        for label, (bad_root, bad_home, duplicate) in faults.items():
            with self.subTest(label=label):
                result = self._run_metadata_probe(
                    bad_root,
                    bad_home,
                    duplicate=duplicate,
                )
                self.assertNotEqual(0, result.returncode)

    def test_ext4_contract_rejects_factory_recovery_artifacts(self):
        script = _snapshots_manager_contract_script(False)
        syntax = subprocess.run(
            ("bash", "-n"),
            input=script,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(0, syntax.returncode, syntax.stderr)
        self.assertIn(
            "test ! -e /usr/libexec/anduinos-btrfs-snapshots-manager-provision-factory",
            script,
        )
        self.assertIn(
            "test ! -e /.snapshots/anduinos-btrfs-snapshots-manager/metadata",
            script,
        )
        self.assertIn("factory-record-count=0", script)
        self.assertNotIn("--check", script)


class BootContractTests(unittest.TestCase):
    def test_bios_live_menu_requires_a_readable_framebuffer(self):
        qmp = Mock()
        with (
            patch("framework.grub._GraphicalGrubMenuEditor") as menu,
            patch("framework.grub.hyperfluent_grub_visible", return_value=True),
            patch("framework.grub.grub_frame_size", return_value=(640, 480)),
        ):
            with self.assertRaisesRegex(ProtocolError, "below 800x600"):
                boot_iso_with_debug_shell(
                    qmp, Mock(), Architecture.AMD64,
                    firmware_delay=0,
                    serial_debug=False,
                    require_bios_resolution=True,
                )
            menu.return_value.enter_language_submenu.assert_not_called()

        with (
            patch("framework.grub._GraphicalGrubMenuEditor") as menu,
            patch("framework.grub.hyperfluent_grub_visible", return_value=True),
            patch("framework.grub.grub_frame_size", return_value=(1024, 768)),
        ):
            boot_iso_with_debug_shell(
                qmp, Mock(), Architecture.AMD64,
                firmware_delay=0,
                serial_debug=False,
                require_bios_resolution=True,
            )
            menu.return_value.enter_language_submenu.assert_called_once_with()

    def test_vm_starts_only_after_control_channels_are_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = QemuConfig(
                architecture=Architecture.AMD64,
                firmware=Firmware.BIOS,
                network=Network.ONLINE,
                memory_mib=1024,
                cpus=1,
                disk_gib=1,
                ssh_forward_port=2222,
                iso=root / "image.iso",
                disk=root / "target.qcow2",
                variables=None,
                firmware_selection=None,
                artifacts=root / "artifacts",
                qemu_binary="qemu-system-x86_64",
                acceleration="kvm",
            )
            vm = QemuVm(config)
            events = []
            with (
                patch("framework.qemu.subprocess.Popen") as process,
                patch("framework.qemu.QmpClient") as qmp,
                patch("framework.qemu.SerialConsole") as serial,
            ):
                process.return_value.poll.return_value = 0
                qmp.return_value.connect.side_effect = lambda: events.append("qmp")
                serial.return_value.connect.side_effect = lambda: events.append("serial")
                qmp.return_value.execute.side_effect = (
                    lambda command: events.append(command)
                )
                try:
                    vm.start(attach_iso=True)
                    self.assertIn("-S", process.call_args.args[0])
                    self.assertEqual(["qmp", "serial", "cont"], events)
                finally:
                    vm.stop()

    def test_persistent_live_boot_uses_inspected_arguments_not_editor_rows(self):
        qmp = Mock()
        console = Mock()
        arguments = (
            "root=live:CDLABEL=AOS_LIVE",
            "rd.live.dir=LiveOS",
            "rd.overlay=LABEL=ANDUINOS-PERSIST",
            "rd.live.overlay.cowfs=ext4",
            "quiet",
            "splash",
            "---",
        )
        with (
            patch("framework.grub._GraphicalGrubMenuEditor") as menu,
            patch("framework.grub.hyperfluent_grub_visible", return_value=True),
            patch("framework.grub.SpiceInputClient") as input_client,
            patch("framework.grub._GraphicalGrubCommandLine") as prompt,
        ):
            boot_iso_with_debug_shell(
                qmp, console, Architecture.AMD64,
                firmware_delay=0,
                menu_path=(1, 3),
                kernel_arguments=arguments,
                extra_kernel_arguments=("locale=zh_CN.UTF-8",),
                spice_socket=Path("/test/spice.sock"),
            )

        menu.return_value.wait_for_top_menu.assert_called_once_with(timeout=30)
        menu.return_value.open_editor.assert_not_called()
        menu.return_value.close.assert_called_once_with()
        input_client.return_value.connect.assert_called_once_with(require_agent=False)
        prompt.return_value.open.assert_called_once_with(
            timeout=120, menu_is_ready=True
        )
        self.assertEqual(
            [
                call(
                    "linux /LiveOS/vmlinuz root=live:CDLABEL=AOS_LIVE"
                    " rd.live.dir=LiveOS rd.overlay=LABEL=ANDUINOS-PERSIST"
                    " rd.live.overlay.cowfs=ext4 quiet splash locale=zh_CN.UTF-8"
                    + debug_kernel_arguments(Architecture.AMD64),
                    timeout=120,
                ),
                call("initrd /LiveOS/initrd", timeout=120),
            ],
            prompt.return_value.submit.call_args_list,
        )
        prompt.return_value.boot.assert_called_once_with()

    def test_optical_media_rejection_still_runs_real_to_go_menu_entry(self):
        qmp = Mock()
        with (
            patch("framework.grub._GraphicalGrubMenuEditor") as menu,
            patch("framework.grub.hyperfluent_grub_visible", return_value=True),
            patch("framework.grub._GraphicalGrubCommandLine") as prompt,
        ):
            boot_iso_with_debug_shell(
                qmp, Mock(), Architecture.AMD64,
                firmware_delay=0,
                menu_path=(1, 3),
                serial_debug=False,
            )

        menu.return_value.wait_for_top_menu.assert_called_once_with(timeout=30)
        menu.return_value.move_top_selection_down.assert_called_once_with()
        menu.return_value.enter_advanced_submenu.assert_called_once_with()
        self.assertEqual(menu.return_value.move_selection_down.call_args_list,
                         [call(minimum_visible_unselected_entries=0)] * 3)
        menu.return_value.open_editor.assert_not_called()
        prompt.assert_not_called()
        qmp.send_key.assert_called_once_with("ret", hold_ms=150)

    _GOOD_KERNEL_HASH = "a" * 64
    _ESP_PARTUUID = "b184c004-3eda-4770-a6c9-ba0a38cb71cb"

    @classmethod
    def _uefi_registration_evidence(
        cls,
        *,
        fallback_registrar: str = "absent",
        boot_order: str = "0007,0001",
        loader: str = r"\EFI\AnduinOS\shimx64.efi",
        file_device_path: bool = False,
    ) -> str:
        vendor_loader = f"File({loader})" if file_device_path else loader
        return "\n".join(
            (
                "ESP_DEVICE=/dev/vda2",
                f"ESP_PARTUUID={cls._ESP_PARTUUID}",
                "VENDOR_LOADER=present",
                f"FALLBACK_REGISTRAR={fallback_registrar}",
                f"BootOrder: {boot_order}",
                "Boot0001* UEFI OS "
                f"HD(2,GPT,{cls._ESP_PARTUUID},0x1800,0x200000)/"
                r"\EFI\BOOT\BOOTX64.EFI",
                "Boot0007* AnduinOS "
                f"HD(2,GPT,{cls._ESP_PARTUUID},0x1800,0x200000)/"
                f"{vendor_loader}",
            )
        )

    def test_debug_tty_is_architecture_specific(self):
        self.assertIn("ttyS0", debug_kernel_arguments(Architecture.AMD64))
        self.assertIn("ttyAMA0", debug_kernel_arguments(Architecture.ARM64))
        self.assertIn("systemd.debug_shell", debug_kernel_arguments(Architecture.ARM64))

    def test_grub_synchronization_follows_the_available_console(self):
        self.assertTrue(uses_graphical_grub_synchronization(Architecture.AMD64))
        self.assertFalse(uses_graphical_grub_synchronization(Architecture.ARM64))

    def test_issue_422_fallback_reset_loop_is_rejected(self):
        old_installer_state = "\n".join(
            (
                "ESP_DEVICE=/dev/nvme0n1p2",
                f"ESP_PARTUUID={self._ESP_PARTUUID}",
                "VENDOR_LOADER=present",
                "FALLBACK_REGISTRAR=present",
                "BootCurrent: 0001",
                "Timeout: 1 seconds",
                "BootOrder: 0001,0000",
                "Boot0000* AnduinOS    "
                f"HD(2,GPT,{self._ESP_PARTUUID},0x1800,0x200000)/"
                r"\EFI\ANDUINOS\SHIMX64.EFI",
                "Boot0001* UEFI OS     "
                f"HD(2,GPT,{self._ESP_PARTUUID},0x1800,0x200000)/"
                r"\EFI\BOOT\BOOTX64.EFI0000424F",
                "    data: 00 00 42 4f",
            )
        )
        with self.assertRaisesRegex(TestFailure, "ResetSystem fallback loop"):
            _validate_uefi_boot_registration_evidence(
                old_installer_state,
                expected_loader=r"\EFI\AnduinOS\shimx64.efi",
            )

    def test_uefi_vendor_entry_must_be_first_before_initial_target_boot(self):
        for file_device_path in (False, True):
            with self.subTest(file_device_path=file_device_path):
                _validate_uefi_boot_registration_evidence(
                    self._uefi_registration_evidence(
                        file_device_path=file_device_path
                    ),
                    expected_loader=r"\EFI\AnduinOS\shimx64.efi",
                )
        passing = self._uefi_registration_evidence()
        faults = {
            "vendor-loader-missing": passing.replace(
                "VENDOR_LOADER=present", "VENDOR_LOADER=missing"
            ),
            "fallback-registrar-present": passing.replace(
                "FALLBACK_REGISTRAR=absent", "FALLBACK_REGISTRAR=present"
            ),
            "wrong-esp": passing.replace(self._ESP_PARTUUID, "a" * 36, 1),
            "wrong-loader": passing.replace("shimx64.efi", "grubx64.efi"),
            "vendor-entry-not-first": passing.replace(
                "BootOrder: 0007,0001", "BootOrder: 0001,0007"
            ),
            "duplicate-vendor-entry": passing
            + "\nBoot0008* AnduinOS "
            + f"HD(2,GPT,{self._ESP_PARTUUID},0x1800,0x200000)/"
            + r"\EFI\AnduinOS\shimx64.efi",
        }
        for label, evidence in faults.items():
            with self.subTest(label=label), self.assertRaises(TestFailure):
                _validate_uefi_boot_registration_evidence(
                    evidence,
                    expected_loader=r"\EFI\AnduinOS\shimx64.efi",
                )

    def test_uefi_registration_probe_is_valid_bash_and_keeps_raw_evidence(self):
        runner = object.__new__(ScenarioRunner)
        runner.architecture = Architecture.AMD64
        runner._check_note = Mock()
        scenario = next(
            item
            for item in TestMatrix.load(ROOT / "cases/install.json").scenarios
            if item.firmware is Firmware.UEFI_SECURE_BOOT
        )
        serial = Mock()
        serial.run.return_value = CommandResult(
            self._uefi_registration_evidence(), 0
        )
        vm = SimpleNamespace(serial=serial)
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory)
            runner._assert_uefi_boot_registration(vm, scenario, evidence)
            self.assertEqual(
                self._uefi_registration_evidence() + "\n",
                (evidence / "uefi-boot-registration.txt").read_text(
                    encoding="utf-8"
                ),
            )
        script = serial.run.call_args.args[0]
        syntax = subprocess.run(
            ("bash", "-n"),
            input=script,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(0, syntax.returncode, syntax.stderr)
        self.assertIn("EFI/BOOT/fbx64.efi", script)
        self.assertIn("efibootmgr --verbose", script)

    def test_uefi_registration_probe_resolves_shared_windows_dual_and_fallback_esps(self):
        runner = object.__new__(ScenarioRunner)
        runner.architecture = Architecture.AMD64
        runner._check_note = Mock()
        scenario = SimpleNamespace(
            id="uefi-registration-esp-resolution",
            firmware=Firmware.UEFI_NO_SECURE_BOOT,
        )
        serial = Mock()
        serial.run.return_value = CommandResult(
            self._uefi_registration_evidence(), 0
        )
        with tempfile.TemporaryDirectory() as directory:
            runner._assert_uefi_boot_registration(
                SimpleNamespace(serial=serial), scenario, Path(directory)
            )
            script = serial.run.call_args.args[0]

            cases = (
                (
                    "shared-windows-esp",
                    "BootOrder: 0004,0002\n"
                    "Boot0004* AnduinOS\tHD(1,GPT,6fe71f49-7485-4390-89d9-db3396414cb0,0x800,0x100000)/\\EFI\\AnduinOS\\shimx64.efi\n",
                    "/dev/vda1 6fe71f49-7485-4390-89d9-db3396414cb0 vfat part\n",
                    "/dev/vda1 c12a7328-f81f-11d2-ba4b-00a0c93ec93b vfat part\n",
                    "/dev/vda1",
                ),
                (
                    "dual-esp-picks-registered-anduinos-esp",
                    "BootOrder: 0005,0004\n"
                    "Boot0004* Windows Boot Manager\tHD(1,GPT,2164a7f6-aecf-4a76-9cdd-30bb5896686e,0x800,0x80000)/\\EFI\\Microsoft\\Boot\\bootmgfw.efi\n"
                    "Boot0005* AnduinOS\tHD(2,GPT,{3EDB9B48-4830-4F5C-860F-CC5DA42F1090},0x80800,0x200000)/\\EFI\\AnduinOS\\shimx64.efi\n",
                    "/dev/vda1 2164a7f6-aecf-4a76-9cdd-30bb5896686e vfat part\n"
                    "/dev/vda2 3edb9b48-4830-4f5c-860f-cc5da42f1090 vfat part\n",
                    "/dev/vda1 c12a7328-f81f-11d2-ba4b-00a0c93ec93b vfat part\n"
                    "/dev/vda2 c12a7328-f81f-11d2-ba4b-00a0c93ec93b vfat part\n",
                    "/dev/vda2",
                ),
                (
                    "fallback-to-gpt-esp-guid-without-bootorder",
                    "BootCurrent: 0002\n",
                    "/dev/vda1 6fe71f49-7485-4390-89d9-db3396414cb0 vfat part\n",
                    "/dev/vda1 C12A7328-F81F-11D2-BA4B-00A0C93EC93B vfat part\n",
                    "/dev/vda1",
                ),
            )
            for name, nvram, lsblk_partuuid, lsblk_parttype, expected_dev in cases:
                with self.subTest(case=name):
                    stub_dir = Path(directory) / name
                    stub_dir.mkdir()
                    (stub_dir / "efibootmgr").write_text(
                        f"#!/bin/sh\ncat <<'EOF'\n{nvram}EOF\n", encoding="utf-8"
                    )
                    (stub_dir / "efibootmgr").chmod(0o755)
                    (stub_dir / "lsblk").write_text(
                        "#!/bin/sh\n"
                        'case "$*" in\n'
                        f"  *PARTUUID*) cat <<'EOF'\n{lsblk_partuuid}EOF\n;;\n"
                        f"  *PARTTYPE*) cat <<'EOF'\n{lsblk_parttype}EOF\n;;\n"
                        "esac\n",
                        encoding="utf-8",
                    )
                    (stub_dir / "lsblk").chmod(0o755)
                    env = dict(os.environ)
                    env["PATH"] = f"{stub_dir}:{env.get('PATH', '')}"
                    run = subprocess.run(
                        ("bash", "-c", script),
                        env=env,
                        text=True,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        check=False,
                    )
                    self.assertEqual(0, run.returncode, run.stderr)
                    self.assertIn(f"ESP_DEVICE={expected_dev}\n", run.stdout)

    def test_uefi_registration_probe_tracks_architecture_and_secure_boot(self):
        cases = (
            (
                Architecture.AMD64,
                Firmware.UEFI_NO_SECURE_BOOT,
                "shimx64.efi",
                "fbx64.efi",
            ),
            (
                Architecture.AMD64,
                Firmware.UEFI_SECURE_BOOT,
                "shimx64.efi",
                "fbx64.efi",
            ),
            (
                Architecture.ARM64,
                Firmware.UEFI_NO_SECURE_BOOT,
                "shimaa64.efi",
                "fbaa64.efi",
            ),
            (
                Architecture.ARM64,
                Firmware.UEFI_SECURE_BOOT,
                "shimaa64.efi",
                "fbaa64.efi",
            ),
        )
        for architecture, firmware, loader, registrar in cases:
            with self.subTest(
                architecture=architecture.value,
                firmware=firmware.value,
            ):
                runner = object.__new__(ScenarioRunner)
                runner.architecture = architecture
                runner._check_note = Mock()
                serial = Mock()
                serial.run.return_value = CommandResult(
                    self._uefi_registration_evidence(
                        loader=rf"\EFI\AnduinOS\{loader}"
                    ),
                    0,
                )
                scenario = SimpleNamespace(
                    id="uefi-registration-unit",
                    firmware=firmware,
                )
                with tempfile.TemporaryDirectory() as directory:
                    runner._assert_uefi_boot_registration(
                        SimpleNamespace(serial=serial),
                        scenario,
                        Path(directory),
                    )
                script = serial.run.call_args.args[0]
                self.assertIn(f"EFI/AnduinOS/{loader}", script)
                self.assertIn(f"EFI/BOOT/{registrar}", script)

    def test_live_region_failure_preserves_observed_values_before_rejecting(self):
        console = Mock()
        console.run.return_value = CommandResult(
            "localectl-status=0\n"
            "timedatectl-status=0\n"
            "system-locale=C.UTF-8\n"
            "timezone=Etc/UTC\n",
            1,
        )
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory)
            with self.assertRaisesRegex(TestFailure, "live-locale-timezone"):
                assert_live_region(
                    console,
                    "zh_CN.UTF-8",
                    "Asia/Shanghai",
                    "us",
                    evidence,
                )
            self.assertIn(
                "system-locale=C.UTF-8",
                (evidence / "live-locale-timezone.txt").read_text(
                    encoding="utf-8"
                ),
            )
        script = console.run.call_args.args[0]
        self.assertNotIn("set -e", script)
        self.assertLess(
            script.index("printf 'system-locale="),
            script.index('test "$system_locale"'),
        )

    def test_live_region_waits_for_a_real_non_gdm_wayland_session(self):
        console = Mock()
        console.run.return_value = CommandResult("", 0)
        with tempfile.TemporaryDirectory() as directory:
            assert_live_region(
                console,
                "zh_CN.UTF-8",
                "Asia/Shanghai",
                "us",
                Path(directory),
            )
        script = console.run.call_args.args[0]
        self.assertIn("session_deadline=$((SECONDS + 120))", script)
        self.assertIn("while (( SECONDS < session_deadline ))", script)
        self.assertIn("gdm-greeter", script)
        self.assertIn("test -S \"$runtime/bus\"", script)
        self.assertIn('for candidate in "$runtime"/wayland-[0-9]*', script)
        self.assertIn('test -S "$candidate" || continue', script)
        self.assertIn('pgrep -n -u "$uid" -x gnome-shell', script)
        self.assertIn('tr \'\\0\' \'\\n\' < "/proc/$pid/environ"', script)
        self.assertIn('test "$session_ready" = true || status=1', script)
        self.assertNotIn("pgrep -n -f '/usr/bin/gnome-shell'", script)
        self.assertEqual(150, console.run.call_args.kwargs["timeout"])

    def test_live_region_uses_the_requested_session_timeout_with_headroom(self):
        console = Mock()
        console.run.return_value = CommandResult("", 0)
        with tempfile.TemporaryDirectory() as directory:
            assert_live_region(
                console,
                "zh_CN.UTF-8",
                "Asia/Shanghai",
                "us",
                Path(directory),
                session_timeout_seconds=300,
            )
        self.assertIn(
            "session_deadline=$((SECONDS + 300))",
            console.run.call_args.args[0],
        )
        self.assertEqual(330, console.run.call_args.kwargs["timeout"])

    def test_live_identity_requires_the_exact_runtime_contract(self):
        console = Mock()
        console.run.return_value = CommandResult("identity-ok\n", 0)
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory)
            assert_live_identity(
                console,
                evidence,
                session_timeout_seconds=300,
            )
            self.assertEqual(
                "identity-ok\n\n",
                (evidence / "live-identity.txt").read_text(encoding="utf-8"),
            )

        script = console.run.call_args.args[0]
        syntax = subprocess.run(
            ("bash", "-n"),
            input=script,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(0, syntax.returncode, syntax.stderr)
        for contract in (
            "expected_user=live",
            "expected_uid=1000",
            "expected_full_name='AnduinOS Live session user'",
            "expected_home=/home/live",
            "expected_shell=/bin/bash",
            "expected_hostname=anduinos",
            'test "$runtime_hostname" = "$expected_hostname"',
            'test "$session_ready" = true',
            'test "$sudo_output" = 0',
            'test "$marker_user" = "$expected_user"',
            'test "$autologin_enabled" = true',
            'test "$autologin_user" = "$expected_user"',
            'test "$timed_login_enabled" = false',
        ):
            self.assertIn(contract, script)
        self.assertIn("session_deadline=$((SECONDS + 300))", script)
        self.assertIn("anduinos-live-session.service gdm.service", script)
        self.assertIn("journalctl -b --no-pager -n 200", script)
        self.assertEqual(330, console.run.call_args.kwargs["timeout"])

    def test_live_identity_reads_account_created_during_session_start(self):
        console = Mock()
        console.run.return_value = CommandResult("", 0)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            assert_live_identity(console, root, session_timeout_seconds=2)
            script = console.run.call_args.args[0]
            fixtures = {
                "/etc/hostname": "anduinos\n",
                "/run/anduinos-live/environment": (
                    "ANDUINOS_LIVE_USER=live\nANDUINOS_LIVE_HOSTNAME=anduinos\n"
                ),
                "/etc/gdm3/custom.conf": (
                    "AutomaticLoginEnable=true\nAutomaticLogin=live\n"
                    "TimedLoginEnable=false\n"
                ),
            }
            for index, (path, content) in enumerate(fixtures.items()):
                fixture = root / str(index)
                fixture.write_text(content)
                script = script.replace(path, str(fixture))
            bus = socket.socket(socket.AF_UNIX)
            self.addCleanup(bus.close)
            bus.bind(str(root / "bus"))
            script = script.replace('/run/user/$expected_uid/bus', str(root / "bus"))
            for account_uid in (1000, 0):
                with self.subTest(account_uid=account_uid):
                    (root / "ready").unlink(missing_ok=True)
                    # The session probe models Live finishing account setup.
                    # Reading passwd before it returns no account at all.
                    prelude = f"""
getent() {{
    test -e '{root}/ready' || return 2
    printf '%s\\n' 'live:x:{account_uid}:1000:AnduinOS Live session user:/home/live:/bin/bash'
}}
pgrep() {{ touch '{root}/ready'; printf '%s\\n' "$$"; }}
hostname() {{ printf 'anduinos\\n'; }}
runuser() {{ printf '0\\n'; }}
"""
                    result = subprocess.run(
                        ["bash", "-c", prelude + script],
                        capture_output=True, text=True, timeout=5,
                    )
                    self.assertIn("account-name=live\n", result.stdout)
                    self.assertEqual(0 if account_uid == 1000 else 1,
                                     result.returncode, result.stdout + result.stderr)

    def test_live_environment_rejects_legacy_initrd_hook_paths(self):
        console = Mock()
        console.run.return_value = CommandResult("", 0)
        scenario = TestMatrix.load(ROOT / "cases/install.json").scenarios[0]
        with tempfile.TemporaryDirectory() as directory:
            assert_live_environment(
                console,
                scenario,
                Path(directory),
                "zh_CN.UTF-8",
                "Asia/Shanghai",
                "us",
                check_region=False,
            )
        script = next(
            item.args[0]
            for item in console.run.call_args_list
            if "initrd_listing=$(lsinitrd /cdrom/LiveOS/initrd)" in item.args[0]
        )
        self.assertIn("initrd_listing=$(lsinitrd /cdrom/LiveOS/initrd)", script)
        self.assertIn(
            "dpkg-query -S /usr/sbin/update-initramfs | "
            "grep -Fxq 'dracut: /usr/sbin/update-initramfs'",
            script,
        )
        for forbidden_path in (
            "scripts/casper",
            "scripts/casper-bottom",
            "usr/share/initramfs-tools",
            "usr/share/initramfs-tools-core",
        ):
            self.assertIn(forbidden_path, script)
        self.assertNotIn(
            'printf \'%s\\n\' "$initrd_listing" | grep',
            script,
        )
        self.assertIn(
            'grep -Fq "$required_member" <<< "$initrd_listing"',
            script,
        )
        for moved_assertion in (
            "var/lib/dracut/hooks/pre-pivot/90-anduinos-live-prepare.sh",
            "usr/sbin/create-overlay.upstream",
            "usr/sbin/dmsquash-live-root",
            'parted --script --fix "$block_device" print',
            "LABEL=ANDUINOS-PERSIST",
            "spice-vdagent",
            "openssh-server",
            "anduinos-installer-beta",
            "systemctl is-enabled ssh.service",
            "systemctl is-enabled ssh.socket",
            "ssh_host_*_key",
        ):
            self.assertIn(moved_assertion, script)

    def test_gdm_login_waits_for_wayland_after_user_manager_becomes_active(self):
        clock = [0.0]
        serial = Mock()
        serial.run.return_value = CommandResult("active\n", 0)
        qmp = Mock()
        vm = SimpleNamespace(serial=serial, qmp=qmp)
        observations = iter(("", "", "anduinostest"))

        with (
            patch(
                "business.install.guest._graphical_user_optional",
                side_effect=lambda _console: next(observations),
            ),
            patch(
                "business.install.guest.time.monotonic",
                side_effect=lambda: clock[0],
            ),
            patch(
                "business.install.guest.time.sleep",
                side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
            ),
        ):
            _login_gdm(vm, "anduinostest", "secret", timeout=120)

        self.assertEqual(2.0, clock[0])
        qmp.send_key.assert_not_called()
        qmp.type_text.assert_not_called()

    def test_gdm_login_types_once_then_waits_for_slow_wayland_session(self):
        clock = [0.0]
        serial = Mock()
        serial.run.return_value = CommandResult("inactive\n", 0)
        vm = SimpleNamespace(serial=serial, qmp=Mock())
        probe_count = [0]

        def graphical_user(_console):
            probe_count[0] += 1
            return "anduinostest" if probe_count[0] == 20 else ""

        with (
            tempfile.TemporaryDirectory() as directory,
            patch("business.install.guest.GuestUiDriver.upload") as upload,
            patch("business.install.guest._gdm_user_optional", return_value="gdm-greeter"),
            patch("business.install.guest._authenticate_gdm_account") as authenticate,
            patch("business.install.guest._graphical_user_optional", side_effect=graphical_user),
            patch("business.install.guest.time.monotonic", side_effect=lambda: clock[0]),
            patch("business.install.guest.time.sleep",
                  side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)),
        ):
            vm.config = SimpleNamespace(artifacts=Path(directory))
            _login_gdm(vm, "anduinostest", "secret", timeout=120)

        self.assertGreaterEqual(clock[0], 18)
        upload.assert_called_once()
        authenticate.assert_called_once()
        self.assertEqual(("anduinostest", "inactive", "secret"),
                         authenticate.call_args.args[4:7])
        self.assertTrue(authenticate.call_args.args[7].startswith("login-"))
        vm.qmp.send_key.assert_not_called()
        vm.qmp.type_text.assert_not_called()

    def test_gdm_login_never_blindly_types_before_the_greeter_is_ready(self):
        clock = [0.0]
        serial = Mock()
        serial.run.return_value = CommandResult("inactive\n", 0)
        vm = SimpleNamespace(serial=serial, qmp=Mock())

        with (
            patch("business.install.guest.GuestUiDriver.upload") as upload,
            patch("business.install.guest._gdm_user_optional", return_value=""),
            patch("business.install.guest._authenticate_gdm_account") as authenticate,
            patch("business.install.guest._graphical_user_optional", return_value=""),
            patch("business.install.guest.time.monotonic", side_effect=lambda: clock[0]),
            patch("business.install.guest.time.sleep",
                  side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)),
        ):
            with self.assertRaisesRegex(TestFailure, "password-submitted=False"):
                _login_gdm(vm, "anduinostest", "secret", timeout=120)

        self.assertEqual(120, clock[0])
        upload.assert_called_once()
        authenticate.assert_not_called()
        vm.qmp.type_text.assert_not_called()
        vm.qmp.send_key.assert_not_called()

    def test_installed_region_requires_configuration_and_real_gnome_process(self):
        console = Mock()
        console.run.return_value = CommandResult("", 0)
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory)
            assert_installed_region(
                console,
                "anduinostest",
                "zh_CN.UTF-8",
                "Asia/Shanghai",
                evidence,
            )
            self.assertTrue(
                (evidence / "installed-locale-timezone-session.txt").is_file()
            )
        script = console.run.call_args.args[0]
        self.assertIn("/etc/default/locale", script)
        self.assertIn("timedatectl show -p Timezone --value", script)
        self.assertIn('pgrep -n -u "$uid" -x gnome-shell', script)
        self.assertIn("/proc/$session_pid/environ", script)
        self.assertNotIn('test "$session_lang" = zh_CN.UTF-8', script)
        self.assertNotIn('test "$session_language" = zh_CN:zh', script)
        self.assertNotIn("dbus-run-session", script)

    def test_installed_keyboard_is_a_separate_targeted_contract(self):
        console = Mock()
        console.run.return_value = CommandResult("", 0)
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory)
            assert_installed_keyboard(console, "anduinostest", "us", evidence)
            self.assertTrue((evidence / "installed-keyboard.txt").is_file())
        script = console.run.call_args.args[0]
        self.assertIn('test "$x11_layout" = us', script)
        self.assertIn('test "$keyboard_file_layout" = us', script)
        self.assertIn("org.gnome.desktop.input-sources sources", script)

    def test_installed_region_ui_oracle_requires_real_localized_gnome_shell(self):
        passing = json.dumps(
            {
                "event": "installed-region-zh-cn",
                "application": "gnome-shell",
                "markers": [
                    {"role": "menu", "name": "系统"},
                    {"role": "toggle button", "name": "显示应用"},
                ],
                "setup_markers": [],
            },
            ensure_ascii=False,
        )
        _validate_installed_region_ui_events(passing)
        setup_visible = json.dumps(
            {
                "event": "installed-region-zh-cn",
                "application": "gnome-shell",
                "markers": [{"role": "menu", "name": "系统"}],
                "setup_markers": [
                    {"role": "button", "name": "开始设置"},
                    {"role": "frame", "name": "AnduinOS 设置"},
                    {"role": "label", "name": "欢迎回家。"},
                ],
            },
            ensure_ascii=False,
        )
        _validate_installed_region_ui_events(setup_visible)
        faults = (
            passing.replace("显示应用", "Show Applications"),
            passing.replace('"application": "gnome-shell"', '"application": "fixture"'),
            passing.replace('"role": "menu"', '"role": "label"'),
            passing + "\n" + passing,
            setup_visible.replace("欢迎回家。", "Welcome home."),
            setup_visible.replace('"role": "menu"', '"role": "label"'),
            setup_visible.replace('"application": "gnome-shell"', '"application": "fixture"'),
        )
        for broken in faults:
            with self.subTest(broken=broken):
                with self.assertRaises(TestFailure):
                    _validate_installed_region_ui_events(broken)

    def test_arm_optical_guard_executes_the_real_menu_without_kernel_injection(self):
        console, qmp = Mock(), Mock()
        with (patch("framework.grub._GraphicalGrubMenuEditor") as editor_factory,
              patch("framework.grub.hyperfluent_grub_visible", return_value=True)):
            editor = editor_factory.return_value
            boot_iso_with_debug_shell(qmp, console, Architecture.ARM64,
                firmware_delay=8, menu_path=(1, 3), serial_debug=False)
        editor.enter_advanced_submenu.assert_called_once()
        editor.open_editor.assert_not_called()
        editor.type_text_verified.assert_not_called()
        qmp.send_key.assert_called_once_with("ret", hold_ms=150)
        console.wait_for_kernel_console.assert_not_called()

    def test_arm_grub_gates_graphical_commands_then_proves_pl011_handoff(self):
        console = Mock()
        console.capture_output.return_value = nullcontext()
        qmp = Mock()

        with (
            patch("framework.grub._GraphicalGrubMenuEditor") as menu,
            patch("framework.grub.SpiceInputClient") as input_client,
            patch("framework.grub._GraphicalGrubCommandLine") as controller,
        ):
            keyboard = input_client.return_value
            command_line = controller.return_value
            boot_iso_with_debug_shell(
                qmp,
                console,
                Architecture.ARM64,
                firmware_delay=0,
                menu_entry_index=2,
                kernel_arguments=(
                    "root=live:CDLABEL=anduinos",
                    "rd.live.dir=LiveOS",
                    "rd.live.squashimg=rootfs.squashfs",
                    "rd.overlay",
                    "rd.anduinos.live=1",
                    "locale=zh_CN.UTF-8",
                    "quiet",
                    "splash",
                    "---",
                ),
                spice_socket=Path("/test/spice.sock"),
            )

        command_line.open.assert_called_once_with(
            timeout=120, menu_is_ready=True
        )
        self.assertEqual(
            [
                call(
                    "linux /LiveOS/vmlinuz root=live:CDLABEL=anduinos"
                    " rd.live.dir=LiveOS rd.live.squashimg=rootfs.squashfs"
                    " rd.overlay rd.anduinos.live=1 locale=zh_CN.UTF-8"
                    + debug_kernel_arguments(Architecture.ARM64),
                    timeout=120,
                ),
                call("initrd /LiveOS/initrd", timeout=120),
            ],
            command_line.submit.call_args_list,
        )
        command_line.boot.assert_called_once_with()
        command_line.close.assert_called_once_with()
        menu.return_value.wait_for_top_menu.assert_called_once_with(timeout=30)
        menu.return_value.close.assert_called_once_with()
        console.wait_for_text.assert_not_called()
        console.wait_for_kernel_console.assert_called_once_with(timeout=120)
        input_client.assert_called_once_with(Path("/test/spice.sock"), timeout=30)
        keyboard.connect.assert_called_once_with(require_agent=False)
        keyboard.close.assert_called_once_with()
        controller.assert_called_once_with(qmp, keyboard)

    def test_arm_grub_missing_menu_sends_no_command(self):
        console = Mock()
        console.capture_output.return_value = nullcontext()
        qmp = Mock()

        with (
            patch("framework.grub._GraphicalGrubMenuEditor") as menu,
            patch("framework.grub.SpiceInputClient") as input_client,
            self.assertRaisesRegex(ProtocolError, "injected missing menu"),
        ):
            menu.return_value.wait_for_top_menu.side_effect = ProtocolError("injected missing menu")
            boot_iso_with_debug_shell(
                qmp,
                console,
                Architecture.ARM64,
                firmware_delay=0,
                menu_entry_index=0,
                spice_socket=Path("/test/spice.sock"),
            )

        input_client.assert_not_called()
        menu.return_value.close.assert_called_once_with()
        qmp.assert_not_called()

    def test_arm_qemu_uses_neoverse_and_virtio_scsi(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            code = root / "code.fd"
            variables = root / "vars.fd"
            code.touch()
            variables.touch()
            config = QemuConfig(
                architecture=Architecture.ARM64,
                firmware=Firmware.UEFI_NO_SECURE_BOOT,
                network=Network.ONLINE,
                memory_mib=4096,
                cpus=2,
                disk_gib=20,
                ssh_forward_port=2222,
                iso=root / "test.iso",
                disk=root / "target.qcow2",
                variables=variables,
                firmware_selection=FirmwareSelection(code, variables),
                artifacts=root / "artifacts",
                qemu_binary="qemu-system-aarch64",
                acceleration="tcg,thread=multi",
            )
            vm = QemuVm(config)
            vm._runtime = tempfile.TemporaryDirectory(prefix="anduinos-unit-")
            try:
                command = vm.command(attach_iso=True)
                rendered = " ".join(command)
            finally:
                vm._runtime.cleanup()
                vm._runtime = None
            self.assertIn("neoverse-n1", rendered)
            self.assertNotIn("-cpu max", rendered)
            self.assertIn("virtio-scsi-pci", rendered)
            self.assertIn("scsi-cd", rendered)
            self.assertIn("spicevmc,id=vdagent,name=vdagent", rendered)
            self.assertIn("com.redhat.spice.0", rendered)
            self.assertIn("virtio-gpu-pci,id=video0", rendered)
            self.assertIn("-S", command)
            self.assertNotIn("grubserial", rendered)
            self.assertNotIn("pci-serial", rendered)

    def test_arm_grub_requires_private_spice_input(self):
        with self.assertRaisesRegex(ProtocolError, "private SPICE"):
            boot_iso_with_debug_shell(
                Mock(),
                Mock(),
                Architecture.ARM64,
                firmware_delay=0,
                menu_entry_index=0,
                spice_socket=None,
            )

    def test_arm_grub_framebuffer_failure_blocks_all_commands(self):
        qmp = Mock()
        qmp.screendump.side_effect = ProtocolError("injected framebuffer failure")
        keyboard = Mock()
        command_line = _GraphicalGrubCommandLine(qmp, keyboard)
        try:
            with self.assertRaisesRegex(ProtocolError, "injected framebuffer"):
                command_line.open(timeout=1)
        finally:
            command_line.close()
        self.assertEqual(
            [call("esc"), call("c")],
            keyboard.send_boot_key.call_args_list,
        )
        keyboard.type_boot_text.assert_not_called()

    def test_grub_prompt_types_commands_through_acknowledged_qmp_keys(self):
        qmp = Mock()
        keyboard = Mock()
        command_line = _GraphicalGrubCommandLine(qmp, keyboard)
        try:
            command_line.current_frame = Path("previous-frame.ppm")
            with patch.object(command_line, "_wait_for_stable_prompt") as wait:
                command_line.submit("linux /LiveOS/vmlinuz rd.overlay=LABEL=ANDUINOS-PERSIST", timeout=30)
            qmp.type_text.assert_called_once_with(
                "linux /LiveOS/vmlinuz rd.overlay=LABEL=ANDUINOS-PERSIST"
            )
            keyboard.type_boot_text.assert_not_called()
            keyboard.send_boot_key.assert_called_once_with("ret")
            wait.assert_called_once_with(
                timeout=30, changed_from=Path("previous-frame.ppm")
            )
            command_line.boot()
            qmp.type_text.assert_called_with("boot")
            self.assertEqual(2, qmp.type_text.call_count)
        finally:
            command_line.close()

    def test_q35_does_not_add_a_second_i8042_controller(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = QemuConfig(
                architecture=Architecture.AMD64,
                firmware=Firmware.BIOS,
                network=Network.ONLINE,
                memory_mib=4096,
                cpus=2,
                disk_gib=20,
                ssh_forward_port=2222,
                iso=root / "test.iso",
                disk=root / "target.qcow2",
                variables=None,
                firmware_selection=None,
                artifacts=root / "artifacts",
                qemu_binary="qemu-system-x86_64",
                acceleration="tcg,thread=multi",
            )
            vm = QemuVm(config)
            vm._runtime = tempfile.TemporaryDirectory(prefix="anduinos-unit-")
            try:
                command = vm.command(attach_iso=True)
            finally:
                vm._runtime.cleanup()
                vm._runtime = None
        self.assertNotIn("i8042", command)
        self.assertIn("usb-kbd,bus=xhci.0", command)

    def test_persistent_live_media_is_a_writable_boot_disk_not_a_cdrom(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            live_media = root / "live-media.raw"
            config = QemuConfig(
                architecture=Architecture.AMD64,
                firmware=Firmware.BIOS,
                network=Network.OFFLINE,
                memory_mib=4096,
                cpus=2,
                disk_gib=20,
                ssh_forward_port=2222,
                iso=root / "test.iso",
                disk=root / "target.qcow2",
                variables=None,
                firmware_selection=None,
                artifacts=root / "artifacts",
                qemu_binary="qemu-system-x86_64",
                acceleration="tcg,thread=multi",
                live_media=live_media,
            )
            vm = QemuVm(config)
            vm._runtime = tempfile.TemporaryDirectory(prefix="anduinos-unit-")
            try:
                command = vm.command(attach_iso=True)
            finally:
                vm._runtime.cleanup()
                vm._runtime = None
        rendered = " ".join(command)
        self.assertIn(f"file={live_media}", rendered)
        self.assertIn("id=live-media", rendered)
        self.assertIn("scsi-hd", rendered)
        self.assertNotIn("scsi-cd", rendered)
        self.assertNotIn("readonly=on", rendered)

    def test_persistent_live_media_copy_has_sparse_partition_space(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.iso"
            source.write_bytes(b"hybrid-iso-fixture")
            destination = root / "live-media.raw"
            config = QemuConfig(
                architecture=Architecture.AMD64,
                firmware=Firmware.BIOS,
                network=Network.OFFLINE,
                memory_mib=4096,
                cpus=2,
                disk_gib=20,
                ssh_forward_port=2222,
                iso=source,
                disk=root / "target.qcow2",
                variables=None,
                firmware_selection=None,
                artifacts=root / "artifacts",
                qemu_binary="qemu-system-x86_64",
                acceleration="tcg,thread=multi",
                live_media=destination,
            )

            QemuVm(config).create_live_media()

            self.assertEqual(
                source.stat().st_size + PERSISTENT_LIVE_FREE_SPACE_GIB * GIB,
                destination.stat().st_size,
            )
            with destination.open("rb") as stream:
                self.assertEqual(source.read_bytes(), stream.read(source.stat().st_size))
            self.assertLess(destination.stat().st_blocks * 512, 1024 * 1024)

    def test_qemu_screenshot_retains_lossless_png_and_removes_raw_ppm(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vm = QemuVm(SimpleNamespace(artifacts=root))

            def screendump(destination):
                Image.new("RGB", (64, 32), (12, 34, 56)).save(
                    destination,
                    format="PPM",
                )

            vm.qmp = SimpleNamespace(screendump=screendump)
            screenshot = vm.screenshot("desktop-boundary")

            self.assertEqual(root / "desktop-boundary.png", screenshot)
            self.assertTrue(screenshot.is_file())
            self.assertFalse((root / ".desktop-boundary.capture.ppm").exists())
            self.assertFalse((root / "desktop-boundary.ppm").exists())
            with Image.open(screenshot) as image:
                self.assertEqual((64, 32), image.size)
                self.assertEqual((12, 34, 56), image.getpixel((0, 0)))

    @patch("framework.qemu.subprocess.run")
    def test_feature_disk_is_a_qcow2_overlay_with_an_absolute_backing_file(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, stdout="")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backing = root / "verified-base.qcow2"
            backing.write_bytes(b"base")
            config = QemuConfig(
                architecture=Architecture.AMD64,
                firmware=Firmware.BIOS,
                network=Network.ONLINE,
                memory_mib=4096,
                cpus=2,
                disk_gib=40,
                ssh_forward_port=2222,
                iso=root / "test.iso",
                disk=root / "suite" / "overlay.qcow2",
                variables=None,
                firmware_selection=None,
                artifacts=root / "artifacts",
                qemu_binary="qemu-system-x86_64",
                acceleration="tcg,thread=multi",
                backing_disk=backing,
            )
            QemuVm(config).create_disk()
        command = run.call_args.args[0]
        self.assertEqual("qemu-img", command[0])
        self.assertIn("-F", command)
        self.assertIn("-b", command)
        self.assertEqual(str(backing.resolve()), command[command.index("-b") + 1])


    def test_qmp_cleanup_failure_cannot_skip_qemu_reaping(self):
        vm = QemuVm(SimpleNamespace())
        qmp = _FaultyQmp()
        process = _ReapProcess()
        serial = _FaultyClose()
        log = _FaultyClose()
        runtime = _FaultyRuntime()
        vm.qmp = qmp
        vm.process = process
        vm.serial = serial
        vm._log = log
        vm._runtime = runtime

        vm.stop()

        self.assertTrue(qmp.close_attempted)
        self.assertTrue(process.waited)
        self.assertTrue(serial.close_attempted)
        self.assertTrue(log.close_attempted)
        self.assertTrue(runtime.cleanup_attempted)
        self.assertIsNone(vm.qmp)
        self.assertIsNone(vm.process)
        self.assertIsNone(vm.serial)
        self.assertIsNone(vm._runtime)

    def test_vm_transition_flushes_the_target_before_qmp_quit(self):
        events = []
        serial = Mock()
        serial.run.side_effect = lambda *args, **kwargs: events.append("guest-sync")
        qmp = Mock()
        qmp.flush_block_device.side_effect = (
            lambda *args, **kwargs: events.append("block-flush")
        )
        qmp.quit.side_effect = lambda: events.append("qmp-quit")
        vm = SimpleNamespace(
            serial=serial,
            qmp=qmp,
            wait=Mock(side_effect=lambda _timeout: events.append("qemu-exit")),
            stop=Mock(side_effect=lambda: events.append("cleanup")),
        )

        _power_off(vm)

        self.assertEqual(
            ["guest-sync", "block-flush", "qmp-quit", "qemu-exit", "cleanup"],
            events,
        )
        qmp.flush_block_device.assert_called_once_with("target")

    def test_persistent_live_transition_flushes_both_writable_devices(self):
        events = []
        qmp = Mock()
        qmp.flush_block_device.side_effect = lambda node: events.append(node)
        vm = SimpleNamespace(
            serial=Mock(),
            qmp=qmp,
            config=SimpleNamespace(live_media=Path("live-media.raw")),
            live_media_attached=True,
            wait=Mock(),
            stop=Mock(),
        )

        _power_off(vm)

        self.assertEqual(["target", "live-media"], events)

    def test_installed_boot_does_not_flush_detached_persistent_live_media(self):
        events = []
        qmp = Mock()
        qmp.flush_block_device.side_effect = lambda node: events.append(node)
        vm = SimpleNamespace(
            serial=Mock(),
            qmp=qmp,
            config=SimpleNamespace(live_media=Path("live-media.raw")),
            live_media_attached=False,
            wait=Mock(),
            stop=Mock(),
        )

        _power_off(vm)

        self.assertEqual(["target"], events)

    def test_live_overlay_guest_probes_are_valid_bash(self):
        runner = object.__new__(ScenarioRunner)
        for method_name in (
            "_assert_temporary_live_overlay",
            "_create_persistent_live_sentinel",
            "_assert_persistent_live_sentinel",
        ):
            with self.subTest(method=method_name):
                serial = Mock()
                serial.run.return_value = SimpleNamespace(stdout="ok")
                vm = SimpleNamespace(serial=serial)
                with tempfile.TemporaryDirectory() as directory:
                    getattr(runner, method_name)(vm, Path(directory))
                script = serial.run.call_args.args[0]
                syntax = subprocess.run(
                    ("bash", "-n"),
                    input=script,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    check=False,
                )
                self.assertEqual(0, syntax.returncode, syntax.stderr)

    def test_failed_target_flush_is_a_visible_failure_and_still_cleans_up(self):
        vm = SimpleNamespace(
            serial=Mock(),
            qmp=Mock(),
            wait=Mock(),
            stop=Mock(),
        )
        vm.qmp.flush_block_device.side_effect = ProtocolError(
            "injected block flush failure"
        )

        with self.assertRaisesRegex(ProtocolError, "injected block flush failure"):
            _power_off(vm)

        vm.qmp.quit.assert_not_called()
        vm.stop.assert_called_once_with()

    def test_target_boot_integrity_rejects_a_copied_kernel_bit_flip(self):
        passing = "\n".join(
            (
                f"ANDUINOS_TARGET_KERNEL_SHA256={self._GOOD_KERNEL_HASH}",
                f"ANDUINOS_ISO_KERNEL_SHA256={self._GOOD_KERNEL_HASH}",
                "ANDUINOS_INITRD_CHECK=ok",
            )
        )
        _validate_target_boot_integrity(passing)

        corrupted = passing.replace(
            f"ANDUINOS_TARGET_KERNEL_SHA256={self._GOOD_KERNEL_HASH}",
            f"ANDUINOS_TARGET_KERNEL_SHA256={'b' * 64}",
        )
        with self.assertRaisesRegex(TestFailure, "differs byte-for-byte"):
            _validate_target_boot_integrity(corrupted)

    @patch("framework.base._check_qcow2", return_value={"corruptions": 0})
    def test_immutable_base_oracle_rejects_a_same_size_bit_flip(self, _check):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            disk = root / "target.qcow2"
            original = b"qcow2-base-contents"
            corrupted = b"qcow2-base-contentz"
            self.assertEqual(len(original), len(corrupted))
            disk.write_bytes(original)
            disk.chmod(0o400)
            disk_stat = disk.stat()
            scenario = TestMatrix.load(ROOT / "cases/install.json").scenarios[0]
            base = PromotedBase(
                identity="test-base",
                architecture=Architecture.AMD64,
                scenario=scenario,
                disk=disk,
                variables=None,
                config=SimpleNamespace(),
                boot_files=InstalledBootFiles("/boot/vmlinuz", "/boot/initrd"),
                disk_sha256=hashlib.sha256(original).hexdigest(),
                disk_size_bytes=disk_stat.st_size,
                disk_mtime_ns=disk_stat.st_mtime_ns,
                variables_sha256=None,
                variables_size_bytes=None,
                variables_mtime_ns=None,
                manifest=root / "manifest.json",
                lock_path=root / "base.lock",
            )

            evidence = base.verify_integrity()
            self.assertEqual("full", evidence["mode"])
            self.assertEqual("verified-immutable", evidence["state"])
            self.assertEqual(base.disk_sha256, evidence["disk_sha256"])

            disk.chmod(0o600)
            disk.write_bytes(corrupted)
            os.utime(
                disk,
                ns=(disk.stat().st_atime_ns, disk_stat.st_mtime_ns),
            )
            disk.chmod(0o400)
            with self.assertRaisesRegex(TestFailure, "content changed"):
                base.verify_integrity()

    def test_metadata_base_integrity_skips_rehash_but_rejects_stat_and_mode_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            disk = root / "target.qcow2"
            variables = root / "uefi-vars.fd"
            disk.write_bytes(b"qcow2-base-contents")
            variables.write_bytes(b"uefi-vars-contents")
            disk.chmod(0o400)
            variables.chmod(0o400)
            disk_stat = disk.stat()
            variables_stat = variables.stat()
            scenario = TestMatrix.load(ROOT / "cases/install.json").scenarios[0]
            base = PromotedBase(
                identity="fast-base",
                architecture=Architecture.AMD64,
                scenario=scenario,
                disk=disk,
                variables=variables,
                config=SimpleNamespace(),
                boot_files=InstalledBootFiles("/boot/vmlinuz", "/boot/initrd"),
                disk_sha256=hashlib.sha256(disk.read_bytes()).hexdigest(),
                disk_size_bytes=disk_stat.st_size,
                disk_mtime_ns=disk_stat.st_mtime_ns,
                variables_sha256=hashlib.sha256(variables.read_bytes()).hexdigest(),
                variables_size_bytes=variables_stat.st_size,
                variables_mtime_ns=variables_stat.st_mtime_ns,
                manifest=root / "manifest.json",
                lock_path=root / "base.lock",
            )

            with (
                patch("framework.base._check_qcow2") as check_qcow2,
                patch("framework.base._sha256") as sha256_mock,
            ):
                evidence = base.verify_integrity(full=False)
                check_qcow2.assert_not_called()
                sha256_mock.assert_not_called()

            self.assertEqual("metadata", evidence["mode"])
            self.assertEqual("verified-immutable-metadata", evidence["state"])
            self.assertEqual(base.disk_sha256, evidence["expected_disk_sha256"])
            self.assertEqual(
                base.variables_sha256,
                evidence["expected_variables_sha256"],
            )

            # Making the backing disk writable must fail fast even in metadata mode.
            disk.chmod(0o600)
            with self.assertRaisesRegex(TestFailure, "became writable"):
                base.verify_integrity(full=False)
            disk.chmod(0o400)

            # Changing mtime_ns on UEFI variables must fail fast in metadata mode.
            variables.chmod(0o600)
            os.utime(
                variables,
                ns=(variables_stat.st_atime_ns, variables_stat.st_mtime_ns + 1_000_000),
            )
            variables.chmod(0o400)
            with self.assertRaisesRegex(TestFailure, "UEFI variables modification time"):
                base.verify_integrity(full=False)

    def test_per_suite_integrity_uses_metadata_and_final_check_uses_full_hash(self):
        from contextlib import contextmanager
        from business.acceptance import _record_final_base_integrity
        from business.desktop.runner import FeatureSuiteRunner

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            suite_artifacts = root / "suite"
            case_artifacts = root / "case"
            suite_artifacts.mkdir()
            case_artifacts.mkdir()

            @contextmanager
            def fake_lock():
                yield

            base = Mock()
            base.locked = fake_lock
            base.verify_integrity.return_value = {
                "state": "verified-immutable-metadata",
                "mode": "metadata",
            }
            FeatureSuiteRunner._record_base_integrity(base, suite_artifacts, "before")
            base.verify_integrity.assert_called_once_with(full=False)
            before_doc = json.loads(
                (suite_artifacts / "base-integrity-before.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual("metadata", before_doc["mode"])

            base.verify_integrity.reset_mock()
            base.verify_integrity.return_value = {
                "state": "verified-immutable",
                "mode": "full",
            }
            _record_final_base_integrity(base, case_artifacts)
            base.verify_integrity.assert_called_once_with(full=True)
            final_doc = json.loads(
                (case_artifacts / "base-integrity-final.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual("full", final_doc["mode"])

            # Final verification failure must record failure evidence and propagate.
            base.verify_integrity.reset_mock()
            base.verify_integrity.side_effect = TestFailure("base bit flip")
            with self.assertRaisesRegex(TestFailure, "base bit flip"):
                _record_final_base_integrity(base, case_artifacts)
            self.assertIn(
                "TestFailure: base bit flip",
                (case_artifacts / "base-integrity-final-failure.txt").read_text(
                    encoding="utf-8"
                ),
            )

    def test_promoted_base_cleanup_discards_disk_and_uefi_variables(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            disk = root / "target.qcow2"
            variables = root / "uefi-vars.fd"
            lock = root / "base.lock"
            disk.write_bytes(b"promoted disk")
            variables.write_bytes(b"promoted firmware state")
            lock.write_text("", encoding="utf-8")
            scenario = TestMatrix.load(ROOT / "cases/install.json").scenarios[0]
            base = PromotedBase(
                identity="cleanup-base",
                architecture=Architecture.AMD64,
                scenario=scenario,
                disk=disk,
                variables=variables,
                config=SimpleNamespace(),
                boot_files=InstalledBootFiles("/boot/vmlinuz", "/boot/initrd"),
                disk_sha256="0" * 64,
                disk_size_bytes=disk.stat().st_size,
                disk_mtime_ns=disk.stat().st_mtime_ns,
                variables_sha256="1" * 64,
                variables_size_bytes=variables.stat().st_size,
                variables_mtime_ns=variables.stat().st_mtime_ns,
                manifest=root / "manifest.json",
                lock_path=lock,
            )

            base.cleanup()

            self.assertFalse(disk.exists())
            self.assertFalse(variables.exists())
            self.assertFalse(lock.exists())

    def test_iso_boot_uses_the_exact_selected_grub_region(self):
        grub = "\n".join(
            f'''menuentry "Language {index}" {{
 linux /LiveOS/vmlinuz root=live:CDLABEL=anduinos rd.live.dir=LiveOS rd.live.squashimg=rootfs.squashfs rd.overlay rd.anduinos.live=1 locale=l{index}_XX.UTF-8 timezone=Zone/{index} systemd.timezone=Zone/{index} rd.anduinos.keyboard=k{index} quiet splash ---
}}'''
            for index in range(29)
        )
        entries = _parse_live_entries(grub)
        self.assertEqual(29, len(entries))
        self.assertEqual("l2_XX.UTF-8", entries[2].locale)
        self.assertEqual("Zone/2", entries[2].timezone)
        self.assertEqual("k2", entries[2].keyboard)

    def test_live_boot_regions_are_one_four_field_policy(self):
        args = (ROOT.parent / "args.sh").read_text(encoding="utf-8")
        match = re.search(
            r'export SUPPORTED_LIVE_REGIONS="\n(?P<rows>.*?)\n"',
            args,
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        rows = [line.split("|") for line in match["rows"].splitlines()]
        self.assertEqual(29, len(rows))
        self.assertTrue(all(len(row) == 4 and all(row) for row in rows))
        by_locale = {row[0]: tuple(row[1:]) for row in rows}
        self.assertEqual(("Croatian", "Europe/Zagreb", "hr"), by_locale["hr_HR"])
        self.assertEqual(("Ukrainian", "Europe/Kyiv", "ua"), by_locale["uk_UA"])
        packs = subprocess.check_output(
            ("bash", "-c", 'source ./args.sh; printf "%s" "$LANGUAGE_PACKS"'),
            cwd=ROOT.parent,
            text=True,
        ).split()
        self.assertTrue({
            "language-pack-hr", "language-pack-hr-base",
            "language-pack-gnome-hr", "language-pack-gnome-hr-base",
        } <= set(packs))
        self.assertEqual(
            ("French", "Europe/Paris", "fr"),
            by_locale["fr_FR"],
        )
        self.assertEqual(
            (
                "Simplified Chinese (China Mainland)",
                "Asia/Shanghai",
                "us",
            ),
            by_locale["zh_CN"],
        )

        locale_mod = (
            ROOT.parent / "mods/82-locales-config/install.sh"
        ).read_text(encoding="utf-8")
        self.assertIn('done <<< "$SUPPORTED_LIVE_REGIONS"', locale_mod)
        self.assertNotIn("SUPPORTED_LOCALES", locale_mod)
        generated = render_live_grub()
        self.assertEqual(0, generated.returncode, generated.stderr)
        entries = _parse_live_entries(generated.stdout)
        self.assertEqual(set(by_locale), {entry.locale.removesuffix(".UTF-8") for entry in entries})
        for entry in entries:
            with self.subTest(locale=entry.locale):
                self.assertEqual(entry.keyboard, by_locale[entry.locale.removesuffix(".UTF-8")][2])

    def test_iso_rejects_a_partial_regional_menu(self):
        with self.assertRaises(ConfigurationError):
            _parse_live_entries(
                '''menuentry "Only one" {
 linux /LiveOS/vmlinuz root=live:CDLABEL=anduinos rd.live.dir=LiveOS rd.live.squashimg=rootfs.squashfs rd.overlay rd.anduinos.live=1 locale=en_US.UTF-8 timezone=Etc/UTC systemd.timezone=Etc/UTC rd.anduinos.keyboard=us
}'''
            )

    def test_cpu_z_fixture_has_the_product_validated_pe_shape(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "cpu-z.exe"
            _build_pe(destination)
            content = destination.read_bytes()
            self.assertEqual(b"MZ", content[:2])
            offset = int.from_bytes(content[60:64], "little")
            self.assertGreaterEqual(offset, 64)
            self.assertEqual(b"PE\0\0", content[offset : offset + 4])
            self.assertIn(b".rsrc\0\0\0", content)
            self.assertIn(b"\x89PNG\r\n\x1a\n", content)
            thumbnailer = shutil.which("exe-thumbnailer")
            if thumbnailer is not None:
                thumbnail = Path(directory) / "cpu-z.png"
                generated = subprocess.run(
                    (thumbnailer, "-s", "256", str(destination), str(thumbnail)),
                    check=False,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                self.assertEqual(0, generated.returncode, generated.stdout)
                assert_cpu_z_thumbnail(
                    thumbnail,
                    Path(directory) / "cpu-z-thumbnail-analysis.json",
                )

    def test_file_integration_fixtures_are_deterministic_and_harmless(self):
        digests = []
        for mask in (0o022, 0o077):
            with self.subTest(umask=oct(mask)), tempfile.TemporaryDirectory() as directory:
                previous_mask = os.umask(mask)
                try:
                    fixtures = build_file_integration_fixtures(Path(directory))
                finally:
                    os.umask(previous_mask)
                paths = (
                    fixtures.image,
                    fixtures.video,
                    fixtures.deb,
                    fixtures.text,
                )
                digests.append(
                    tuple(hashlib.sha256(path.read_bytes()).hexdigest() for path in paths)
                )
                with Image.open(fixtures.image) as image:
                    self.assertEqual((320, 240), image.size)
                self.assertGreater(fixtures.video.stat().st_size, 1024)
                fields = subprocess.run(
                    (
                        "dpkg-deb",
                        "--field",
                        str(fixtures.deb),
                        "Package",
                        "Version",
                        "Architecture",
                    ),
                    check=True,
                    stdout=subprocess.PIPE,
                    text=True,
                ).stdout.splitlines()
                self.assertEqual(
                    [
                        "Package: anduinos-acceptance-fixture",
                        "Version: 1.0",
                        "Architecture: all",
                    ],
                    fields,
                )
                control_tar = subprocess.run(
                    ("dpkg-deb", "--ctrl-tarfile", str(fixtures.deb)),
                    check=True,
                    stdout=subprocess.PIPE,
                ).stdout
                members = subprocess.run(
                    ("tar", "-tf", "-"),
                    input=control_tar,
                    check=True,
                    stdout=subprocess.PIPE,
                ).stdout.decode().splitlines()
                self.assertEqual({"./", "./control"}, set(members))
        self.assertEqual(digests[0], digests[1])

    def test_installed_grub_instrumentation_is_byte_for_byte_reversible(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            grub = root / "boot/grub"
            grub.mkdir(parents=True)
            config = grub / "grub.cfg"
            original = (
                "set default=0\n"
                "menuentry 'AnduinOS' {\n"
                "  linux /boot/vmlinuz root=UUID=test ro quiet splash\n"
                "  initrd /boot/initrd.img\n"
                "}\n"
            )
            config.write_text(original, encoding="utf-8")
            subprocess.run(
                ("grub-editenv", str(grub / "grubenv"), "create"),
                check=True,
            )
            environment = os.environ | {"mountpoint": str(root)}
            instrument = subprocess.run(
                ("bash", "-c", render_installed_grub_instrumentation(
                    Architecture.AMD64,
                    mounted_target=True,
                )),
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=environment,
                check=False,
            )
            self.assertEqual(0, instrument.returncode, instrument.stdout)
            self.assertIn("systemd.debug_shell=ttyS0", config.read_text())
            self.assertTrue(config.with_name("grub.cfg.anduinos-acceptance-original").is_file())
            restore = subprocess.run(
                ("bash", "-c", render_installed_grub_restoration(mounted_target=True)),
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=environment,
                check=False,
            )
            self.assertEqual(0, restore.returncode, restore.stdout)
            self.assertEqual(original, config.read_text(encoding="utf-8"))
            self.assertIn("byte-for-byte-restored=yes", restore.stdout)

    def test_about_license_contract_script_is_valid_bash_and_checks_no_desktop_or_daemon(self):
        from assertions.install import _about_license_contract_script
        from assertions.desktop.session import _locale_fallback_script

        for pro_entitlement, expected_state, marker_snippet in (
            (False, "community", "test ! -e /etc/anduinos/pro-edition"),
            (True, "pro-unactivated", "test -f /etc/anduinos/pro-edition"),
        ):
            with self.subTest(pro_entitlement=pro_entitlement):
                script = _about_license_contract_script(pro_entitlement)
                syntax = subprocess.run(
                    ["bash", "-n"],
                    input=script,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(syntax.returncode, 0, syntax.stderr)
                self.assertIn("anduinos-about", script)
                self.assertIn("test -x /usr/bin/aosver", script)
                self.assertIn("test -x /usr/bin/anduinos-license", script)
                self.assertIn(r"! dpkg-query -L anduinos-about | grep -Eq '\.desktop$'", script)
                self.assertIn("systemctl list-unit-files --no-legend '*license*' '*aosver*'", script)
                self.assertIn(marker_snippet, script)
                self.assertIn(f"data['state'] == '{expected_state}'", script)

        locale_script = _locale_fallback_script()
        self.assertIn("aosver", locale_script)
        self.assertIn("anduinos-license", locale_script)

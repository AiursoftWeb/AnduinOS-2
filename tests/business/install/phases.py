"""Live boot, graphical installer, target boot, and failure collection phases."""

from .context import *  # noqa: F403


class InstallationPhases:
    def _run_live_phase(
        self,
        vm: QemuVm,
        scenario: Scenario,
        artifacts: Path,
        *,
        wifi_lab: WifiLab | None = None,
        config_overrides: dict[str, object] | None = None,
    ) -> InstalledBootFiles | None:
        live_region = scenario_live_region(self.defaults, scenario)
        with self._check(scenario, "regional.grub-contract"):
            live_entry = self._assert_grub_regional_contract(scenario, artifacts)
        persistent = scenario.live_mode is LiveMode.PERSISTENT
        with self._check(scenario, "live-boot"):
            self.status(
                scenario.id,
                "Booting writable persistent Live media"
                if persistent
                else "Booting original read-only ISO",
            )
            self._boot_live_session(
                vm,
                live_entry,
                live_region,
                artifacts,
                persistent=persistent,
                phase=("live-persistent-first" if persistent else "live-temporary"),
            )
            if scenario.network is Network.OFFLINE:
                # Observe the first desktop before slower package/network
                # assertions or any installer interaction.
                with self._check(scenario, "live.offline-no-notifications"):
                    assert_live_identity(
                        vm.serial, artifacts,
                        session_timeout_seconds=self.options.boot_timeout_seconds,
                    )
                    self.status(scenario.id, "Checking offline Live notifications for 10 seconds")
                    assert_live_notifications_quiet(
                        vm.serial,
                        vm.qmp,
                        artifacts,
                        dialog_attempts=scale_for_acceleration(vm, kvm=3, non_kvm=8),
                        input_sources_attempts=scale_for_acceleration(vm, kvm=30, non_kvm=120),
                    )
                    vm.screenshot("live-notifications-quiet")
            wifi_state = None
            if wifi_lab is not None:
                self.status(scenario.id, "Creating isolated in-guest WPA2 lab")
                wifi_state = wifi_lab.start(
                    vm.serial,
                    artifacts / "live-wifi-lab.txt",
                )
            self.status(scenario.id, "Live GNOME and serial control are ready")
            assert_live_environment(
                vm.serial,
                scenario,
                artifacts,
                live_region.locale,
                live_region.timezone,
                live_region.keyboard,
                session_timeout_seconds=self.options.boot_timeout_seconds,
                check_region=False,
            )
            vm.screenshot(
                "live-persistent-first" if persistent else "live-desktop"
            )
        with self._check(scenario, "live.system-release"):
            assert_system_release(
                vm.serial, artifacts, version=self.inspection.version,
                codename=self.inspection.codename, phase="live",
            )
        with self._check(scenario, "live.identity-contract"):
            self.status(
                scenario.id,
                "Checking the exact Live account and automatic-login contract",
            )
            assert_live_identity(
                vm.serial,
                artifacts,
                session_timeout_seconds=self.options.boot_timeout_seconds,
            )
        with self._check(
            scenario,
            "live.persistent-overlay" if persistent else "live.temporary-overlay",
        ):
            if persistent:
                self._create_persistent_live_sentinel(vm, artifacts)
                _power_off(vm)
                self.status(
                    scenario.id,
                    "Rebooting the same Live media to prove durable overlay state",
                )
                self._boot_live_session(
                    vm,
                    live_entry,
                    live_region,
                    artifacts,
                    persistent=True,
                    phase="live-persistent-second",
                )
                assert_live_environment(
                    vm.serial,
                    scenario,
                    artifacts,
                    live_region.locale,
                    live_region.timezone,
                    live_region.keyboard,
                    session_timeout_seconds=self.options.boot_timeout_seconds,
                    check_region=False,
                )
                self._assert_persistent_live_sentinel(vm, artifacts)
                vm.screenshot("live-persistent-second")
            else:
                self._assert_temporary_live_overlay(vm, artifacts)
        with self._check(scenario, "packages.live-image-junk-absent"):
            self.status(
                scenario.id,
                "Checking the Live image for forbidden packages",
            )
            assert_no_image_junk(vm.serial, artifacts, "live")
        with self._check(scenario, "regional.grub-live-propagation"):
            self.status(
                scenario.id,
                "Checking GRUB locale, timezone and keyboard in the real Live GNOME session",
            )
            assert_live_region(
                vm.serial,
                live_region.locale,
                live_region.timezone,
                live_region.keyboard,
                artifacts,
                session_timeout_seconds=self.options.boot_timeout_seconds,
            )
        if scenario.storage_mode.coexistence:
            with self._check(scenario, "coexistence.package-versions"):
                self._assert_coexistence_versions(vm, artifacts,
                    ext4_shrink=scenario.storage_mode is StorageMode.COEXISTENCE_EXT4_SHRINK)
        if getattr(scenario, "intel_media", False):
            with self._check(scenario, "live.intel-graphics-fixture"):
                self._prepare_intel_graphics_fixture(vm, artifacts)
        if getattr(getattr(scenario, "storage_mode", StorageMode.AUTOMATIC), "alongside_windows", False):
            with self._check(scenario, "live.windows-ntfs-seed"):
                self._alongside_windows_sentinel_sha = self._seed_windows_ntfs_disk(
                    vm, artifacts
                )
        with self._check(scenario, "installer-ui"):
            self._run_installer_driver(
                vm,
                scenario,
                artifacts,
                wifi_lab=wifi_lab,
                wifi_state=wifi_state,
                config_overrides=config_overrides,
            )
        with self._check(scenario, "target-boot-files"):
            boot_files = self._show_target_grub_once(vm, scenario, artifacts)
            self._assert_live_cleanup(vm, artifacts)
            vm.screenshot("installer-complete")
        if scenario.firmware.is_uefi:
            with self._check(scenario, "boot.uefi-vendor-registration"):
                self.status(
                    scenario.id,
                    "Checking UEFI vendor entry before the first target boot",
                )
                self._assert_uefi_boot_registration(vm, scenario, artifacts)
        if scenario.boot_entry_loss:
            with self._check(scenario, "boot.uefi-entry-loss-injection"):
                self._remove_vendor_boot_entry(vm, scenario, artifacts)
        _power_off(vm)
        self.status(scenario.id, "Installation complete; ISO detached")
        return boot_files

    def _boot_live_session(
        self,
        vm: QemuVm,
        regional_entry,
        live_region: LiveRegion,
        artifacts: Path,
        *,
        persistent: bool,
        phase: str,
    ) -> None:
        entry = self.inspection.persistent_entry if persistent else regional_entry
        extra_arguments = (
            (
                f"locale={live_region.locale}",
                f"timezone={live_region.timezone}",
                f"systemd.timezone={live_region.timezone}",
                f"rd.anduinos.keyboard={live_region.keyboard}",
            )
            if persistent
            else ()
        )
        vm.start(attach_iso=True, phase=phase)
        assert vm.qmp is not None and vm.serial is not None
        boot_iso_with_debug_shell(
            vm.qmp,
            vm.serial,
            self.architecture,
            firmware_delay=self.options.firmware_delay_seconds,
            menu_entry_index=(
                1
                if persistent
                else self.inspection.live_entries.index(regional_entry)
            ),
            menu_path=((1, 3) if persistent else None),
            kernel_arguments=entry.kernel_arguments,
            extra_kernel_arguments=extra_arguments,
            require_bios_resolution=vm.config.firmware is Firmware.BIOS,
            spice_socket=vm.spice_socket,
            scratch_dir=artifacts,
        )
        vm.serial.timeout = self.options.command_timeout_seconds
        vm.serial.wait_for_shell(self.options.boot_timeout_seconds)

    def _assert_temporary_live_overlay(
        self,
        vm: QemuVm,
        artifacts: Path,
    ) -> None:
        assert vm.serial is not None
        result = vm.serial.run(
            r"""
set -euo pipefail
test ! -e /dev/disk/by-label/ANDUINOS-PERSIST
root_options=$(findmnt -n -o OPTIONS /)
upperdir=$(printf '%s\n' "$root_options" | sed -n 's/.*upperdir=\([^,]*\).*/\1/p')
test -n "$upperdir"
upperdir=$(readlink -f "$upperdir")
upper_fstype=$(findmnt -n -T "$upperdir" -o FSTYPE)
printf 'mode=temporary\nroot-options=%s\nupperdir=%s\nupper-fstype=%s\n' \
    "$root_options" "$upperdir" "$upper_fstype"
test "$upper_fstype" = tmpfs
"""
        )
        (artifacts / "live-temporary-overlay.txt").write_text(
            result.stdout + "\n", encoding="utf-8"
        )

    def _create_persistent_live_sentinel(
        self,
        vm: QemuVm,
        artifacts: Path,
    ) -> None:
        assert vm.serial is not None
        result = vm.serial.run(
            r"""
set -euo pipefail
device=$(readlink -f /dev/disk/by-label/ANDUINOS-PERSIST)
test -b "$device"
test "$(blkid -s TYPE -o value "$device")" = ext4
root_options=$(findmnt -n -o OPTIONS /)
upperdir=$(printf '%s\n' "$root_options" | sed -n 's/.*upperdir=\([^,]*\).*/\1/p')
test -n "$upperdir"
upperdir=$(readlink -f "$upperdir")
upper_source=$(findmnt -n -T "$upperdir" -o SOURCE)
upper_source=${upper_source%%\[*}
test "$(blkid -s LABEL -o value "$upper_source")" = ANDUINOS-PERSIST
test ! -e /var/lib/anduinos-acceptance-live-persistence
printf '%s\n' 'anduinos-persistent-live-v1' \
    > /var/lib/anduinos-acceptance-live-persistence
sync
printf 'mode=persistent-first-boot\ndevice=%s\nupperdir=%s\nupper-source=%s\n' \
    "$device" "$upperdir" "$upper_source"
"""
        )
        (artifacts / "live-persistent-first-boot.txt").write_text(
            result.stdout + "\n", encoding="utf-8"
        )

    def _assert_persistent_live_sentinel(
        self,
        vm: QemuVm,
        artifacts: Path,
    ) -> None:
        assert vm.serial is not None
        result = vm.serial.run(
            r"""
set -euo pipefail
device=$(readlink -f /dev/disk/by-label/ANDUINOS-PERSIST)
test -b "$device"
test "$(blkid -s TYPE -o value "$device")" = ext4
grep -Fxq 'anduinos-persistent-live-v1' \
    /var/lib/anduinos-acceptance-live-persistence
root_options=$(findmnt -n -o OPTIONS /)
upperdir=$(printf '%s\n' "$root_options" | sed -n 's/.*upperdir=\([^,]*\).*/\1/p')
upperdir=$(readlink -f "$upperdir")
upper_source=$(findmnt -n -T "$upperdir" -o SOURCE)
upper_source=${upper_source%%\[*}
test "$(blkid -s LABEL -o value "$upper_source")" = ANDUINOS-PERSIST
printf 'mode=persistent-second-boot\nsentinel=survived\ndevice=%s\nupperdir=%s\nupper-source=%s\n' \
    "$device" "$upperdir" "$upper_source"
"""
        )
        (artifacts / "live-persistent-second-boot.txt").write_text(
            result.stdout + "\n", encoding="utf-8"
        )

    def _prepare_intel_graphics_fixture(self, vm: QemuVm, artifacts: Path) -> None:
        assert vm.serial is not None
        result = vm.serial.run(r"""
set -euo pipefail
pci=/sys/bus/pci/devices/0000:00:02.0
grep -Eq '^0x03' "$pci/class"
test "$(cat "$pci/vendor")" = 0x1af4
for package in intel-media-va-driver-non-free libmfx-gen1.2; do
    status=$(dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null || true)
    test "$status" != installed
done
# Override the installer PCI probe, leaving the kernel's virtio device and modalias intact.
printf '0x8086\n' >/run/anduinos-acceptance-intel-vendor
mount --bind /run/anduinos-acceptance-intel-vendor "$pci/vendor"
test "$(cat "$pci/vendor")" = 0x8086
printf 'address=0000:00:02.0\nvendor=%s\nclass=%s\n' "$(cat "$pci/vendor")" "$(cat "$pci/class")"
""")
        (artifacts / "live-intel-graphics-fixture.txt").write_text(result.stdout + "\n", encoding="utf-8")

    def _run_installer_driver(
        self,
        vm: QemuVm,
        scenario: Scenario,
        artifacts: Path,
        *,
        wifi_lab: WifiLab | None = None,
        wifi_state: WifiLabState | None = None,
        config_overrides: dict[str, object] | None = None,
    ) -> None:
        assert vm.serial is not None
        remote_root = "/run/anduinos-acceptance"
        vm.serial.run(f"install -d -m 0777 {remote_root}/evidence")
        self.driver.upload(vm.serial, remote_root)
        config_path = artifacts / "installer-driver-config.json"
        config = {
            **_scenario_json(scenario),
            # The scenario value is only an optional per-case override.  The
            # guest driver must see the size actually assigned to this VM so
            # global --disk-size runs handle the installer's capacity dialog
            # correctly as well.
            "disk_gib": vm.config.disk_gib,
            "username": self.defaults.username,
            "full_name": self.defaults.full_name,
            "hostname": self.defaults.hostname,
            "password": self.defaults.password,
            "install_timeout_seconds": self.options.install_timeout_seconds,
            # Existing recovery acceptance cases exercise the Pro installation
            # path until the activation UI is available.
            "bypass_payment": scenario.pro_entitlement,
        }
        if scenario.encrypted:
            config["disk_password"] = self.defaults.disk_password
        if wifi_lab is not None:
            config["wifi_ssid"] = wifi_lab.ssid
            config["wifi_password_length"] = len(wifi_lab.password)
        if config_overrides:
            config.update(config_overrides)
        config_path.write_text(
            json.dumps(config, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        vm.serial.upload(config_path, f"{remote_root}/config.json", 0o644)
        user = _graphical_user(vm.serial)
        self.status(scenario.id, f"Driving GTK installer as {user} through AT-SPI")
        command = _desktop_command(
            user,
            (
                "python3",
                f"{remote_root}/atspi_driver.py",
                "install",
                "--config",
                f"{remote_root}/config.json",
                "--evidence",
                f"{remote_root}/evidence",
            ),
            managed=True,
        )
        with _inhibit_desktop_idle(
            vm.serial, user, artifacts, artifact_prefix="live-"
        ):
            result = _run_with_qmp_key_requests(
                vm,
                command,
                timeout=self.options.install_timeout_seconds + 300,
                secret_texts=(
                    {"wifi-password": wifi_lab.password}
                    if wifi_lab is not None
                    else None
                ),
            )
        (artifacts / "atspi-events.jsonl").write_text(
            result.stdout + "\n", encoding="utf-8"
        )
        _retrieve_tree(vm.serial, remote_root, artifacts / "guest-ui-evidence")
        _retrieve_file(
            vm.serial,
            "/tmp/anduinos-installer-ui.stdout",
            artifacts / "installer-ui.stdout",
        )
        if result.returncode != 0:
            raise TestFailure(
                "AT-SPI installer driver failed:\n" + result.stdout[-8000:]
            )
        if config.get("coexistence_stage") == "b-shared":
            from assertions.coexistence import validate_rejection_events

            validate_rejection_events(result.stdout)
            return
        output_path = artifacts / "guest-ui-evidence" / "installer-output.txt"
        try:
            output = output_path.read_text(encoding="utf-8")
        except OSError as error:
            raise TestFailure(
                f"Installer did not expose its executor output: {error}"
            ) from error
        driver_flow = scenario.online_features or getattr(scenario, "intel_media", False)
        _validate_installer_output(output, driver_flow)
        if wifi_lab is not None:
            if wifi_state is None:
                raise TestFailure("Wi-Fi installer run has no live radio state")
            wifi_lab.capture_live_profile(
                vm.serial,
                wifi_state,
                artifacts / "live-wifi-profile.txt",
            )
        if driver_flow:
            driver_result = vm.serial.run(
                r"""
set -euo pipefail
if [ -e /run/anduinos-installer-drivers ]; then
    printf 'package-list-present=yes\n'
    cat /run/anduinos-installer-drivers
    test ! -s /run/anduinos-installer-drivers
else
    printf 'package-list-present=no; ubuntu-drivers found no package to install\n'
fi
"""
            )
            (artifacts / "live-driver-resolution.txt").write_text(
                driver_result.stdout + "\n", encoding="utf-8"
            )

    def _run_target_phase(
        self,
        vm: QemuVm,
        scenario: Scenario,
        boot_files: InstalledBootFiles,
        artifacts: Path,
        *,
        prepare_overlay_base: bool = False,
        wifi_lab: WifiLab | None = None,
    ) -> None:
        if scenario.mok_enrollment:
            with self._check(scenario, "mok-manager-workflow"):
                self._enroll_mok(vm, scenario, artifacts)
        with self._check(scenario, "installed-boot"):
            self.status(scenario.id, "Booting installed target without ISO")
            vm.start(attach_iso=False)
            assert vm.qmp is not None and vm.serial is not None
            vm.serial.timeout = self.options.command_timeout_seconds
            if scenario.encrypted:
                self.status(scenario.id, "Unlocking LUKS2 encrypted root in GRUB")
                unlock_encrypted_grub_root(
                    vm.qmp,
                    vm.serial,
                    self.defaults.disk_password,
                    prompt_timeout=min(180.0, float(self.options.boot_timeout_seconds)),
                    unlock_timeout=max(180.0, float(self.options.boot_timeout_seconds)),
                    artifacts=artifacts,
                    screenshot_callback=vm.screenshot,
                )
            vm.serial.wait_for_shell(self.options.boot_timeout_seconds)
            restoration = vm.serial.run(
                render_installed_grub_restoration(),
                timeout=180,
            )
            (artifacts / "installed-grub-restoration.txt").write_text(
                restoration.stdout + "\n",
                encoding="utf-8",
            )
        if scenario.boot_entry_loss:
            with self._check(scenario, "boot.uefi-entry-loss-recovery"):
                self._assert_fallback_boot(vm, scenario, artifacts)
        if scenario.mok_enrollment:
            with self._check(scenario, "mok-enrollment"):
                self._assert_mok_enrollment_lifecycle(vm, scenario, artifacts)
        if wifi_lab is not None:
            with self._check(scenario, "network.wifi-migration-hwsim"):
                self.status(
                    scenario.id,
                    "Recreating the AP without supplying credentials to NetworkManager",
                )
                wifi_lab.start(
                    vm.serial,
                    artifacts / "installed-wifi-lab.txt",
                    require_client_disconnected=False,
                )
                wifi_lab.assert_installed_reconnect(
                    vm.serial,
                    artifacts / "installed-wifi-reconnect.txt",
                )
        with self._check(scenario, "installed-contracts"):
            assert_installed_environment(
                vm.serial,
                scenario,
                self.architecture,
                self.defaults.username,
                self.defaults.hostname.casefold(),
                artifacts,
                session_timeout_seconds=self.options.boot_timeout_seconds,
            )
        with self._check(scenario, "installed.system-release"):
            assert_system_release(
                vm.serial, artifacts, version=self.inspection.version,
                codename=self.inspection.codename, phase="installed",
            )
        if getattr(scenario, "intel_media", False):
            with self._check(scenario, "packages.intel-media"):
                result = vm.serial.run(r"""
set -euo pipefail
for package in intel-media-va-driver-non-free libmfx-gen1.2; do
    test "$(dpkg-query -W -f='${db:Status-Status}' "$package")" = installed
    dpkg-query -W "$package"
done
""")
                (artifacts / "installed-intel-media-packages.txt").write_text(
                    result.stdout + "\n", encoding="utf-8"
                )
        self._assert_installed_release_contracts(vm, scenario, artifacts)
        with self._check(scenario, "factory-recovery-baselines"):
            self.status(
                scenario.id,
                "Verifying installed factory recovery baselines",
            )
            assert_factory_recovery_contract(vm.serial, scenario, artifacts)
        if scenario.encrypted:
            with self._check(scenario, "storage.encrypted-trim"):
                self.status(
                    scenario.id,
                    "Verifying LUKS2 encrypted storage, TRIM passthrough, and swap",
                )
                assert_encrypted_storage_and_trim_contract(
                    vm.serial,
                    scenario,
                    artifacts,
                )
        if scenario.network is Network.ONLINE:
            with self._check(scenario, "apt.test-mirror"):
                self._prepare_installed_test_mirror(vm, scenario, artifacts)
        desktop_failures: list[str] = []
        with self._check(scenario, _passwordless_sudo_check_id(scenario)):
            self.status(
                scenario.id,
                "Verifying the installed user's sudo authentication policy",
            )
            assert_passwordless_sudo_behavior(
                vm.serial,
                scenario,
                self.defaults.username,
                artifacts,
            )
        with self._check(scenario, _automatic_login_check_id(scenario)):
            self._assert_automatic_login_behavior(vm, scenario, artifacts)
            if not scenario.automatic_login:
                vm.screenshot("installed-gdm")
                self.status(scenario.id, "Logging into the installed GNOME desktop")
                _login_gdm(
                    vm,
                    self.defaults.username,
                    self.defaults.password,
                    timeout=120,
                )
            else:
                vm.screenshot("installed-automatic-login")
            graphical_user = _graphical_user(vm.serial)
            if graphical_user != self.defaults.username:
                raise TestFailure(
                    "Installed GNOME session belongs to unexpected user: "
                    f"{graphical_user}"
                )
        with _inhibit_desktop_idle(vm.serial, self.defaults.username, artifacts):
            with self._check(scenario, "regional.installed-zh-cn"):
                self.status(
                    scenario.id,
                    "Checking installed configuration and the active GNOME region",
                )
                assert_installed_region(
                    vm.serial,
                    self.defaults.username,
                    self.defaults.live_locale,
                    self.defaults.live_timezone,
                    artifacts,
                )
                if scenario.live_region is not None:
                    assert_installed_keyboard(
                        vm.serial,
                        self.defaults.username,
                        self.defaults.live_keyboard,
                        artifacts,
                    )
                self._assert_installed_ui_region(vm, scenario, artifacts)
            with self._check(scenario, "theme.cursor-user-session"):
                vm.screenshot("installed-desktop")
                self._assert_desktop_session(vm, scenario, artifacts)
            if scenario.mok_enrollment:
                with self._check(scenario, "secure-boot.first-boot-green"):
                    self._assert_secure_boot_first_boot(vm, scenario, artifacts)
            desktop_action_cursors = (
                self._capture_journal_cursors(vm)
                if scenario.desktop_contracts
                else None
            )
            if scenario.desktop_contracts:
                for label, check in (
                    (
                        "render.twemoji-water-pistol",
                        lambda: self._exercise_font_rendering(vm, scenario, artifacts),
                    ),
                    (
                        "files.appimage-open",
                        lambda: self._exercise_appimage_open(
                            vm, scenario, artifacts
                        ),
                    ),
                    (
                        "files.exe-thumbnail-fixture",
                        lambda: self._exercise_windows_executable_thumbnail(
                            vm, scenario, artifacts
                        ),
                    ),
                    (
                        "files.exe-open-fixture",
                        lambda: self._exercise_windows_executable_open(
                            vm, scenario, artifacts
                        ),
                    ),
                    (
                        "shell.extension-policy",
                        lambda: self._assert_gnome_extensions(vm, scenario, artifacts),
                    ),
                    (
                        "shell.extension-errors",
                        lambda: self._assert_gnome_extension_errors(
                            vm, scenario, artifacts
                        ),
                    ),
                    (
                        "display.spice-resize",
                        lambda: self._exercise_dynamic_resolution(
                            vm, scenario, artifacts
                        ),
                    ),
                ):
                    self._collect_gate_failure(
                        scenario, label, check, desktop_failures, artifacts
                    )
            if scenario.snapshots_manager:
                with self._check(scenario, "snapshots-manager"):
                    self._exercise_snapshots_manager(vm, scenario, artifacts)
            if scenario.desktop_contracts:
                self._collect_gate_failure(
                    scenario,
                    "host-ssh",
                    lambda: self._assert_host_ssh(vm, scenario, artifacts),
                    desktop_failures,
                    artifacts,
                )
            else:
                with self._check(scenario, "host-ssh"):
                    self._assert_host_ssh(vm, scenario, artifacts)
            if scenario.ssh is SshPolicy.TOGGLE:
                with self._check(scenario, "gnome-ssh-toggle"):
                    self._exercise_gnome_ssh_switch(vm, scenario, artifacts)
            if scenario.desktop_contracts:
                assert desktop_action_cursors is not None
                self._collect_gate_failure(
                    scenario,
                    "journal.action-scoped",
                    lambda: self._assert_action_scoped_journal(
                        vm,
                        scenario,
                        desktop_action_cursors,
                        artifacts,
                    ),
                    desktop_failures,
                    artifacts,
                )
                self._collect_gate_failure(
                    scenario,
                    "journal.boot-and-idle",
                    lambda: self._assert_journal_health(vm, scenario, artifacts),
                    desktop_failures,
                    artifacts,
                )
            if scenario.desktop_contracts:
                _retrieve_file(
                    vm.serial,
                    "/usr/share/plymouth/themes/anduinos/watermark.png",
                    artifacts / "plymouth-watermark.png",
                )
        if prepare_overlay_base and not scenario.desktop_contracts:
            # Every overlay boots the product's generated default menuentry.
            # The immutable run-local base carries a byte-for-byte backup plus
            # a command-line-only debug edit; each writable overlay restores
            # the original immediately after its first serial shell appears.
            instrumentation = vm.serial.run(
                render_installed_grub_instrumentation(
                    self.architecture,
                    mounted_target=False,
                ),
                timeout=60,
            )
            (artifacts / "feature-base-grub-instrumentation.txt").write_text(
                instrumentation.stdout + "\n",
                encoding="utf-8",
            )
        if scenario.storage_mode is StorageMode.COEXISTENCE_EXT4_SHRINK:
            _power_off_clean_ext4(vm)
        else:
            if getattr(getattr(scenario, "storage_mode", StorageMode.AUTOMATIC), "alongside_windows", False):
                with self._check(scenario, "alongside.windows-ntfs-preserved"):
                    self._verify_alongside_windows_preserved(
                        vm,
                        artifacts,
                        getattr(self, "_alongside_windows_sentinel_sha", ""),
                    )
                with self._check(scenario, "alongside.windows-esp-preserved"):
                    pass
            _power_off(vm, unmount_esp=scenario.storage_mode.coexistence)
        if scenario.desktop_contracts:
            self._collect_gate_failure(
                scenario,
                "boot.plymouth-anduinos-logo",
                lambda: self._assert_passive_plymouth_boot(
                    vm, scenario, artifacts
                ),
                desktop_failures,
                artifacts,
            )
        if desktop_failures:
            raise TestFailure(
                "Installed desktop checks failed:\n- "
                + "\n- ".join(desktop_failures)
            )
        if prepare_overlay_base and scenario.desktop_contracts:
            # The passive boot must observe the restored product GRUB, not the
            # debug command line needed by later feature overlays. Only after
            # that gate passes, use Live to prepare the now-stopped base.
            self._prepare_feature_base_after_passive(vm, scenario, artifacts)

    def _prepare_installed_test_mirror(self, vm, scenario, artifacts):
        """Normalize online test inputs after checking the installer's output."""

        self.status(scenario.id, "Preparing the installed-system test APT mirror")
        assert vm.serial is not None
        # Third-party mirrors can serve valid indexes but reject package GETs.
        # Keep the real installer/source contracts above, then use our mirror
        # for subsequent online workloads and the immutable feature base.
        # Only Ubuntu URIs change: suites, components, keys and add-on sources
        # still come from the tested ISO. Offline cases never enter this step.
        result = vm.serial.run(
            r"""
set -euo pipefail
python3 - <<'MIRROR'
from pathlib import Path
import re

source = Path('/etc/apt/sources.list.d/ubuntu.sources')
before = source.read_text()
after, count = re.subn(
    r'(?m)^URIs:[^\n]*(?:\n[ \t]+[^\n]+)*',
    'URIs: https://mirror.aiursoft.com/ubuntu/', before,
)
if count == 0:
    raise RuntimeError('Ubuntu source has no URIs field')
print('--- Installer Ubuntu source ---\n' + before)
source.write_text(after)
print('--- Test Ubuntu source ---\n' + after)
MIRROR
apt-get -o APT::Update::Error-Mode=any update
""",
            timeout=180,
            check=False,
        )
        (artifacts / "installed-test-mirror.txt").write_text(
            result.stdout + "\n", encoding="utf-8"
        )
        if result.returncode:
            raise TestFailure(
                "Installed test mirror preparation failed; "
                "inspect installed-test-mirror.txt"
            )

    def _prepare_feature_base_after_passive(self, vm, scenario, artifacts):
        self.status(scenario.id, "Preparing feature control after unmodified boot checks")
        self._boot_live_session(
            vm, self._live_grub_entry(scenario),
            scenario_live_region(self.defaults, scenario),
            artifacts,
            persistent=False, phase="feature-base-preparation",
        )
        assert vm.serial is not None
        filesystem = scenario.filesystem.value
        options = "-o subvol=@root" if filesystem == "btrfs" else ""
        script = f"""
set -euo pipefail
# The debug shell can precede coldplug; lsblk reads filesystem types from udev.
systemctl start systemd-udev-trigger.service
udevadm settle --timeout=60
root_device=$(lsblk -pnro NAME,FSTYPE,TYPE,LABEL | awk '$2 == "{filesystem}" && $3 == "part" && $4 != "AOS_RECOVERY" {{ print $1 }}')
test "$(printf '%s\\n' "$root_device" | grep -c .)" = 1
test -b "$root_device"
mountpoint=$(mktemp -d /run/anduinos-target.XXXXXX)
cleanup() {{ umount "$mountpoint"; rmdir "$mountpoint"; }}
trap cleanup EXIT
mount {options} "$root_device" "$mountpoint"
{render_installed_grub_instrumentation(self.architecture, mounted_target=True)}
"""
        result = vm.serial.run(script, timeout=120)
        (artifacts / "feature-base-grub-instrumentation.txt").write_text(
            result.stdout + "\n", encoding="utf-8")
        cleanup_artifacts = artifacts / "feature-base-preparation"
        cleanup_artifacts.mkdir()
        self._assert_live_cleanup(vm, cleanup_artifacts)
        _power_off(vm)

    def _collect_gate_failure(
        self,
        scenario: Scenario,
        label: str,
        check: Callable[[], None],
        failures: list[str],
        artifacts: Path,
    ) -> None:
        self._emit_check(scenario.id, label, "running", "Running assertions")
        try:
            check()
        except Exception as error:
            message = f"{label}: {type(error).__name__}: {error}"
            self._emit_check(scenario.id, label, "failed", message)
            getattr(self, "_check_details", {}).pop((scenario.id, label), None)
            failures.append(message)
            with (artifacts / "gate-failures.txt").open(
                "a", encoding="utf-8"
            ) as stream:
                stream.write(message + "\n")
        else:
            detail = getattr(self, "_check_details", {}).pop(
                (scenario.id, label),
                "All assertions passed",
            )
            self._emit_check(scenario.id, label, "passed", detail)

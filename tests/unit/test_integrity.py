"""Release wiring, cleanup, and host-storage safety tests."""

from unit.support import *  # noqa: F403
class AcceptanceWiringTests(unittest.TestCase):
    def test_iso_carries_snapshots_manager_for_offline_btrfs_installation(self):
        composition = Path(
            "mods/05-live-kernel-apps-installer/install.sh"
        ).read_text(encoding="utf-8")
        payload_install = composition.split("apt install -y", 2)[2].split(
            "\njudge ", 1
        )[0].replace("\\\n", "").split()
        self.assertIn("anduinos-btrfs-snapshots-manager", payload_install)
        self.assertIn("--install-recommends", payload_install)

    def test_action_scoped_journal_is_real_in_base_and_overlay_drivers(self):
        runner = _source_tree(ROOT / "business/install")
        base = runner.split("def _assert_action_scoped_journal(", 1)[1].split(
            "def _assert_journal_health(",
            1,
        )[0]
        self.assertIn('after_cursor=cursors["system"]', base)
        self.assertIn('after_cursor=cursors["user"]', base)
        self.assertIn('action_scope="installed-desktop-contracts"', base)
        self.assertIn("if not verdict.passed", base)

        features = _source_tree(ROOT / "business/desktop")
        shell_driver = features.split("def _run_shell_driver(", 1)[1].split(
            "def _stabilize_shell_search_provider(",
            1,
        )[0]
        file_driver = features.split("def _run_file_driver(", 1)[1].split(
            "def _exercise_image_thumbnail(",
            1,
        )[0]
        for body in (shell_driver, file_driver):
            self.assertIn("cursors = self._journal_cursors(vm)", body)
            self.assertIn("self._assert_scoped_journal(", body)

    def test_gdm_cursor_keeps_the_locked_security_policy(self):
        body = inspect.getsource(FeatureSuiteRunner._exercise_gdm_cursor)
        self.assertIn("SpiceCursorObserver", body)
        self.assertIn("observe_move", body)
        self.assertIn("assert_pointer_motion", body)
        self.assertIn('unchanged != policy', body)
        self.assertNotIn("capture_enabled", body)
        self.assertNotIn("systemctl", body)

    def test_gdm_contract_reads_the_real_greeter_dconf_profile(self):
        helper = inspect.getsource(FeatureSuiteRunner._gdm_gsettings_get)
        self.assertIn('"DCONF_PROFILE=gdm"', helper)
        self.assertIn('"gsettings"', helper)

    def test_firefox_theme_fixture_disables_first_run_ui_and_forces_atspi(self):
        source = _source_tree(ROOT / "business/desktop")
        body = source.split("def _exercise_firefox_theme(", 1)[1].split(
            "def _prepare_theme_fixture(",
            1,
        )[0]
        for preference in (
            'browser.aboutwelcome.enabled\\\", false',
            'browser.preonboarding.enabled\\\", false',
            'trailhead.firstrun.didSeeAboutWelcome\\\", true',
            'termsofuse.bypassNotification\\\", true',
            'termsofuse.acceptedVersion\\\", 999',
            'accessibility.force_disabled\\\", -1',
        ):
            self.assertIn(preference, body)

    def test_qt_theme_fixture_keeps_the_normal_platform_integration(self):
        source = _source_tree(ROOT / "business/desktop")
        body = source.split("def _exercise_qt_theme(", 1)[1].split(
            "def _exercise_firefox_theme(",
            1,
        )[0]
        self.assertNotIn("--no-install-recommends", body)
        self.assertIn("python3-pyqt6", body)
        self.assertIn("qt6-gtk-platformtheme", body)
        self.assertIn("qt6-qpa-plugins", body)
        self.assertNotIn("QT_QPA_PLATFORMTHEME", body)
        self.assertNotIn("QT_STYLE_OVERRIDE", body)

        fixture = Path("tests/fixtures/qt_theme_fixture.py").read_text(encoding="utf-8")
        self.assertIn("application.paletteChanged.connect", fixture)
        self.assertIn("QPalette.ColorRole.Window", fixture)
        self.assertNotIn("setPalette", fixture)
        self.assertNotIn("setStyleSheet", fixture)

    def test_accounts_driver_treats_password_policy_radio_as_a_toggle(self):
        source = _source_tree(ROOT / "assertions/guest/ui")
        control_body = source.split("def control(key: str):", 1)[1].split(
            "def request_focused_activation", 1
        )[0]
        self.assertIn('"radio button"', control_body)

    def test_accounts_settings_log_is_private_to_each_graphical_user(self):
        source = _source_tree(ROOT / "assertions/guest/ui")
        body = source.split("def prepare_user_accounts(", 1)[1].split(
            "def authenticate_user_panel(", 1
        )[0]
        self.assertIn('os.environ.get("XDG_RUNTIME_DIR"', body)
        self.assertIn("os.getpid()", body)
        self.assertNotIn("/tmp/gnome-users.stdout", body)

    def test_accounts_evidence_is_separated_across_graphical_users(self):
        source = (_source_tree(ROOT / "business/desktop")
                  + _source_tree(ROOT / "business/install"))
        for directory in (
            "evidence/account-create",
            "evidence/account-change-password",
            "evidence/gdm-audit",
            "evidence/gdm-{label}",
        ):
            self.assertIn(directory, source)

        account_body = source.split("def _exercise_account_add_user(", 1)[1].split(
            "def _exercise_gdm_branding(", 1
        )[0]
        self.assertNotIn('f"{remote}/evidence",', account_body)

    def test_password_row_uses_verified_keyboard_activation(self):
        source = _source_tree(ROOT / "assertions/guest/ui")
        body = source.split("def change_own_password(", 1)[1].split(
            "def dynamic_user_node(", 1
        )[0]
        self.assertIn("request_focused_activation(", body)
        self.assertIn('"accounts-open-change-password"', body)
        self.assertNotIn('click("password"', body)
        self.assertNotIn("request_semantic_pointer_click(", body)
        self.assertIn("discover_current_password_focus()", body)
        self.assertIn("request_dialog_secret(", body)
        self.assertIn("accounts-change-password-submit", body)
        self.assertNotIn('click("change"', body)
        focus_search = source.split(
            "def discover_current_password_focus(", 1
        )[1].split("def request_dialog_secret(", 1)[0]
        self.assertIn("gnome-dialog-tab-search", focus_search)
        self.assertIn('enabled(editable_control("new_password"', focus_search)
        self.assertIn('event("current-password-authenticated"', focus_search)
        self.assertNotIn("qmp-click", focus_search)
        dialog_secret = source.split("def request_dialog_secret(", 1)[1].split(
            "def wait_absent(", 1
        )[0]
        self.assertIn("gnome-dialog-focus-chain", dialog_secret)
        self.assertIn('key="tab"', dialog_secret)
        self.assertNotIn("grab_focus", dialog_secret)
        delivery = source.split("def _request_secret_delivery(", 1)[1].split(
            "def request_secret(", 1
        )[0]
        self.assertIn("get_character_count()", delivery)
        self.assertIn("Secret input did not reach field", delivery)

    def test_graphical_user_probe_excludes_display_manager_accounts(self):
        self.assertIn("gdm-greeter", _GRAPHICAL_USER_SCRIPT)
        self.assertIn("/usr/sbin/nologin", _GRAPHICAL_USER_SCRIPT)
        self.assertIn("/bin/false", _GRAPHICAL_USER_SCRIPT)

    def test_desktop_command_quotes_nested_shell_in_both_lifecycle_modes(self):
        payload = """set -euo pipefail
value=$(printf '%s\\n' \"nested quotes\")
test \"$value\" = 'nested quotes'
"""
        for managed in (False, True):
            command = _desktop_command(
                "anduinostest",
                ("bash", "-lc", payload),
                managed=managed,
            )
            parsed = subprocess.run(
                ("bash", "-n"),
                input=command,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            self.assertEqual(0, parsed.returncode, parsed.stderr)
            self.assertIn("nested quotes", command)

    def test_desktop_command_repairs_and_pins_the_current_atspi_bus(self):
        for managed in (False, True):
            command = _desktop_command("anduinostest", ("true",), managed=managed)
            self.assertIn("env -u AT_SPI_BUS_ADDRESS", command)
            self.assertIn("org.a11y.Bus.GetAddress", command)
            self.assertIn("test -S \"$atspi_socket\"", command)
            self.assertIn("restart at-spi-dbus-bus.service", command)
            self.assertIn("atspi_repaired=true", command)
            self.assertIn("gnome-extensions disable ding@rastersoft.com", command)
            self.assertIn("gnome-extensions enable ding@rastersoft.com", command)
            self.assertIn('AT_SPI_BUS_ADDRESS="$atspi_address"', command)

    def test_installed_region_outer_timeout_covers_ding_readiness_wait(self):
        guest_source = (
            ROOT / "assertions/guest/ui/shell_common.py"
        ).read_text(encoding="utf-8")
        host_source = (
            ROOT / "business/install/contracts.py"
        ).read_text(encoding="utf-8")
        self.assertIn("deadline = time.monotonic() + 120", guest_source)
        self.assertIn("vm.serial.run(command, timeout=180", host_source)

    def test_installed_release_script_contains_every_declared_command_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            console = _CaptureConsole()
            _assert_release_contracts(console, "anduinostest", Path(directory))
            script = "\n".join(console.scripts)
        self.assertEqual(len(RELEASE_CONTRACT_CHECKS), len(console.scripts))
        self.assertIn("fs.inotify.max_user_instances", script)
        self.assertIn("52anduinos-unattended-upgrades", script)
        self.assertIn("install-memory-protection", script)
        self.assertIn("fs.inotify.max_user_watches", script)
        self.assertIn("fs.inotify.max_queued_events", script)
        self.assertIn("/etc/sysctl.d/60-anduinos-tweaks.conf", script)
        self.assertIn("/etc/sysctl.d/70-anduinos-swap.conf", script)
        self.assertIn("net.core.default_qdisc", script)
        self.assertIn("20-anduinos-shutdown-timeout.conf", script)
        self.assertIn("DefaultTimeoutStopSec=10s", script)
        self.assertIn("20-anduinos-low-priority.conf", script)
        self.assertIn("anduinos-ntsync.conf", script)
        self.assertIn("journald.conf.d/20-anduinos.conf", script)
        self.assertIn("anduinos-network-tweaks", script)
        self.assertIn("/usr/lib/iw-set-regdomain", script)
        self.assertIn("85-iw-regulatory.rules", script)
        self.assertIn("60-anduinos-io-scheduler.rules", script)
        self.assertIn("net.hadess.SwitcherooControl", script)
        self.assertIn("switcherooctl list", script)
        self.assertIn("gaming-helper", script)
        self.assertIn("driver-helper", script)
        self.assertIn("20-anduinos-btrfs-nocow.conf", script)
        self.assertIn("subvol=/@libvirt", script)
        self.assertIn("get_ptyxis_setting range", script)
        self.assertIn("get_ptyxis_setting get", script)
        self.assertIn("(uint32 80, uint32 24)", script)
        self.assertIn("xdg-mime query default", script)
        self.assertIn("org.gnome.Loupe.desktop", script)
        self.assertIn("io.github.celluloid_player.Celluloid.desktop", script)
        self.assertIn("gnome-software-local-file-packagekit.desktop", script)
        self.assertIn("transmission-gtk", script)
        self.assertIn("anduinos-torrent-client", script)
        self.assertIn("com.anduinos.TorrentClient.desktop", script)
        self.assertIn("application/x-bittorrent", script)
        self.assertIn("x-scheme-handler/magnet", script)
        self.assertNotIn("com.anduinos.AppImageRunner.desktop", script)
        self.assertNotIn("com.anduinos.ExeRunner.desktop", script)
        self.assertIn("why_output=$(why", script)
        self.assertIn("Noto Sans CJK SC", script)
        self.assertIn("Twemoji", script)
        self.assertIn("/etc/alternatives/default.plymouth", script)
        self.assertIn("anduinos_boot_policy", script)
        self.assertIn("boot-settings-helper", script)

    def test_release_contracts_have_independent_scripts_and_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory)
            scripts = {}
            for identifier in RELEASE_CONTRACT_CHECKS:
                console = _CaptureConsole()
                assert_release_contract(
                    console,
                    "anduinostest",
                    evidence,
                    identifier,
                )
                self.assertEqual(1, len(console.scripts))
                scripts[identifier] = console.scripts[0]
                expected = evidence / (identifier.replace(".", "-") + ".txt")
                self.assertTrue(expected.is_file())

        inotify_script = scripts["system.inotify-max-user-instances"]
        self.assertIn("fs.inotify.max_user_instances", inotify_script)
        self.assertIn("fs.inotify.max_user_watches", inotify_script)
        self.assertIn("fs.inotify.max_queued_events", inotify_script)
        self.assertIn('test "$inotify_instances" = 524288', inotify_script)
        self.assertIn('test "$inotify_watches" = 524288', inotify_script)
        self.assertIn('test "$inotify_events" = 524288', inotify_script)
        sysctl_script = scripts["system.sysctl-tweaks-priority"]
        self.assertIn("/etc/sysctl.d/60-anduinos-tweaks.conf", sysctl_script)
        self.assertIn(
            "test ! -e /etc/sysctl.d/20-anduinos-tweaks.conf",
            sysctl_script,
        )
        self.assertIn("/etc/sysctl.d/70-anduinos-swap.conf", sysctl_script)
        self.assertIn(
            "test ! -e /etc/sysctl.d/30-anduinos-swap.conf",
            sysctl_script,
        )
        self.assertIn('test "$default_qdisc" = fq', sysctl_script)
        self.assertIn('test "$tcp_cc" = bbr', sysctl_script)
        self.assertIn('test "$swappiness" = 100', sysctl_script)
        self.assertIn('test "$dirty_bg_bytes" = 67108864', sysctl_script)
        self.assertIn('test "$dirty_bytes" = 268435456', sysctl_script)
        self.assertIn('test "$dirty_bg_ratio" = 0', sysctl_script)
        self.assertIn('test "$dirty_ratio" = 0', sysctl_script)
        self.assertIn('test "$watermark_boost" = 0', sysctl_script)
        self.assertIn('test "$watermark_scale" = 125', sysctl_script)
        self.assertIn('test "$max_map_count" = 2147483642', sysctl_script)
        timeout_script = scripts["system.user-shutdown-timeout"]
        self.assertIn(
            "/usr/lib/systemd/user.conf.d/20-anduinos-shutdown-timeout.conf",
            timeout_script,
        )
        self.assertIn(
            "test ! -e /usr/lib/systemd/system.conf.d/20-anduinos-shutdown-timeout.conf",
            timeout_script,
        )
        self.assertIn("systemd-analyze cat-config systemd/user.conf", timeout_script)
        self.assertIn('test "$effective_user_stop" = 10s', timeout_script)
        self.assertIn("test \"$system_stop\" = '1min 30s'", timeout_script)
        maintenance_script = scripts["system.background-maintenance-priority"]
        for unit in ("apt-daily.service", "apt-daily-upgrade.service", "dpkg-db-backup.service"):
            self.assertIn(unit, maintenance_script)
        self.assertIn("man-db.service.d/20-anduinos-low-priority.conf", maintenance_script)
        self.assertIn('test "$cpu_weight" = 20', maintenance_script)
        self.assertIn('test "$io_weight" = 20', maintenance_script)
        self.assertIn('test "$nice_val" = 10', maintenance_script)
        self.assertIn('test "$mandb_nice" = 19', maintenance_script)
        self.assertIn('test "$mandb_io_class" = 3', maintenance_script)
        ntsync_script = scripts["system.ntsync-autoload"]
        self.assertIn("/usr/lib/modules-load.d/anduinos-ntsync.conf", ntsync_script)
        self.assertIn("systemd-modules-load.service", ntsync_script)
        self.assertIn("test -c /dev/ntsync", ntsync_script)
        self.assertIn('test "$ntsync_mode" = 666', ntsync_script)
        self.assertIn("runuser -u anduinostest", ntsync_script)
        journald_script = scripts["system.journald-disk-limit"]
        self.assertIn("/usr/lib/systemd/journald.conf.d/20-anduinos.conf", journald_script)
        self.assertIn("systemd-analyze cat-config systemd/journald.conf", journald_script)
        self.assertIn('test "$effective_max_use" = 1000M', journald_script)
        wifi_regdom_script = scripts["network.wifi-regdomain"]
        self.assertIn("anduinos-network-tweaks", wifi_regdom_script)
        self.assertIn("/usr/lib/iw-set-regdomain", wifi_regdom_script)
        self.assertIn("/usr/lib/udev/rules.d/85-iw-regulatory.rules", wifi_regdom_script)
        self.assertIn("systemctl is-enabled iw-set-regdomain.path", wifi_regdom_script)
        self.assertIn("systemctl is-active iw-set-regdomain.path", wifi_regdom_script)
        self.assertIn("ConditionPathExistsGlob=/sys/class/ieee80211/*", wifi_regdom_script)
        self.assertIn('assert_case /usr/share/zoneinfo/Asia/Shanghai "reg set CN"', wifi_regdom_script)
        self.assertIn('assert_case /usr/share/zoneinfo/Etc/UTC ""', wifi_regdom_script)
        self.assertIn("/usr/libexec/anduinos-control-panel/wireless-region-helper", wifi_regdom_script)
        self.assertIn("com.anduinos.ControlPanel.manage-wireless-region", wifi_regdom_script)
        self.assertIn("inspect_wireless_region", wifi_regdom_script)
        self.assertIn("iw reg get", wifi_regdom_script)
        self.assertIn('"$helper" set "$probe_cc"', wifi_regdom_script)
        self.assertIn('"$helper" auto', wifi_regdom_script)
        switcheroo_script = scripts["desktop.switcheroo-control"]
        self.assertIn("switcheroo-control.service", switcheroo_script)
        self.assertIn("net.hadess.SwitcherooControl", switcheroo_script)
        self.assertIn("HasDualGpu", switcheroo_script)
        self.assertIn("switcherooctl list", switcheroo_script)
        gaming_script = scripts["desktop.control-panel-gaming"]
        self.assertIn("/usr/libexec/anduinos-control-panel/gaming-helper", gaming_script)
        self.assertIn("com.anduinos.ControlPanel.manage-gaming", gaming_script)
        self.assertIn("inspect_gaming", gaming_script)
        self.assertIn("expected_user=anduinostest", gaming_script)
        self.assertNotIn("pwd.getpwall()", gaming_script)
        self.assertIn('"$helper" set-split-lock off', gaming_script)
        self.assertIn('"$helper" set-split-lock on', gaming_script)
        self.assertIn("/etc/sysctl.d/80-anduinos-gaming.conf", gaming_script)
        nvidia_script = scripts["desktop.driver-center-nvidia"]
        self.assertIn("/usr/libexec/anduinos-driver-center/driver-helper", nvidia_script)
        self.assertIn("com.anduinos.DriverCenter.manage-drivers", nvidia_script)
        self.assertIn("runuser -u anduinostest", nvidia_script)
        self.assertIn("verify_nvidia_purge_plan", nvidia_script)
        self.assertIn("switch_to_open_source_nvidia", nvidia_script)
        self.assertIn("nvidia-container-toolkit", nvidia_script)
        self.assertIn("linux-firmware-nvidia-graphics", nvidia_script)
        self.assertIn("enrich_graphics_diagnostics", nvidia_script)
        self.assertIn("secure-boot-blocked", nvidia_script)
        self.assertIn("Switch to Open Source", nvidia_script)
        sw_render_script = scripts["desktop.driver-center-software-rendering"]
        self.assertIn("detect_software_rendering", sw_render_script)
        self.assertIn("systemd-detect-virt", sw_render_script)
        self.assertIn("llvmpipe", sw_render_script)
        self.assertIn("eglinfo", sw_render_script)
        self.assertIn("Graphics acceleration unavailable", sw_render_script)
        self.assertIn("driver-center-software-rendering=passed", sw_render_script)
        app_center_script = scripts["desktop.app-center-search-provider"]
        self.assertIn("com.anduinos.AppCenter.SearchProvider", app_center_script)
        self.assertIn("com.anduinos.AppCenter.search-provider.ini", app_center_script)
        self.assertIn("org.gnome.Boxes", app_center_script)
        self.assertIn("GNOME Boxes", app_center_script)
        self.assertIn("gi.repository.Gtk", app_center_script)
        self.assertIn("org.gnome.Software-search-provider.ini", app_center_script)
        self.assertIn("transition-compat=yes", app_center_script)
        unattended_script = scripts["apt.unattended-upgrades-policy"]
        self.assertIn("/etc/apt/apt.conf.d/52anduinos-unattended-upgrades", unattended_script)
        self.assertIn("-updates", unattended_script)
        self.assertIn("-backports", unattended_script)
        self.assertIn("-proposed", unattended_script)
        self.assertIn("mirrors.ustc.edu.cn", unattended_script)
        swapcontrol_script = scripts["desktop.swapcontrol-memory-protection"]
        self.assertIn("anduinos-swapcontrol-gtk", swapcontrol_script)
        self.assertIn("anduinos-uresourced", swapcontrol_script)
        self.assertIn("systemd-oomd", swapcontrol_script)
        self.assertIn("/usr/lib/anduinos-swapcontrol/helper", swapcontrol_script)
        self.assertIn("install-memory-protection", swapcontrol_script)
        self.assertIn("Install Memory Protection", swapcontrol_script)
        nocow_script = scripts["storage.btrfs-nocow-policy"]
        self.assertIn(
            "/usr/lib/tmpfiles.d/20-anduinos-btrfs-nocow.conf",
            nocow_script,
        )
        self.assertIn("systemd-tmpfiles --create", nocow_script)
        self.assertIn("subvol=/@libvirt", nocow_script)
        self.assertIn("subvol=/@containers", nocow_script)
        self.assertIn("Missing +C on /var/lib/libvirt/images", nocow_script)
        self.assertIn("Missing +C on /var/tmp", nocow_script)
        self.assertIn("Unexpected +C on /var/lib/containers", nocow_script)
        self.assertIn("for db_dir in /var/lib/postgresql /var/lib/mariadb /var/lib/mysql", nocow_script)
        io_sched_script = scripts["storage.io-scheduler-rules"]
        self.assertIn("/usr/lib/udev/rules.d/60-anduinos-io-scheduler.rules", io_sched_script)
        self.assertIn('udevadm verify "$rules"', io_sched_script)
        self.assertIn('ATTR{queue/scheduler}="none"', io_sched_script)
        self.assertIn('ATTR{queue/scheduler}="mq-deadline"', io_sched_script)
        self.assertIn('ATTR{queue/scheduler}="bfq"', io_sched_script)
        self.assertIn("modinfo bfq", io_sched_script)
        ctrl_script = scripts["hardware.controller-udev-rules"]
        self.assertIn("steam-devices", ctrl_script)
        self.assertIn("/usr/lib/udev/rules.d/60-steam-input.rules", ctrl_script)
        self.assertIn("/usr/lib/udev/rules.d/60-steam-vr.rules", ctrl_script)
        self.assertIn('udevadm verify "$input_rules" "$vr_rules"', ctrl_script)
        self.assertIn('OPTIONS+="static_node=uinput"', ctrl_script)
        ptyxis_script = scripts["terminal.ptyxis-initial-size"]
        self.assertIn("runuser -u anduinostest", ptyxis_script)
        self.assertIn("HOME=/home/anduinostest", ptyxis_script)
        self.assertIn("GSETTINGS_BACKEND=dconf", ptyxis_script)
        self.assertIn("dpkg-query -W", ptyxis_script)
        self.assertIn("anduinos-dconf-defaults", ptyxis_script)
        self.assertIn("gsettings \"$@\" org.gnome.Ptyxis window-size", ptyxis_script)
        self.assertIn("test \"$ptyxis_type\" = 'type (uu)'", ptyxis_script)
        self.assertIn(
            "test \"$ptyxis_size\" = '(uint32 80, uint32 24)'",
            ptyxis_script,
        )
        self.assertIn("xdg-mime query default", scripts["desktop.mime-defaults"])
        torrent_script = scripts["desktop.torrent-client"]
        self.assertIn("/etc/os-release", torrent_script)
        self.assertIn("transmission-gtk", torrent_script)
        self.assertIn("anduinos-torrent-client", torrent_script)
        self.assertIn("com.anduinos.TorrentClient.desktop", torrent_script)
        self.assertIn("desktop-file-validate", torrent_script)
        self.assertIn("application/x-bittorrent", torrent_script)
        self.assertIn("x-scheme-handler/magnet", torrent_script)
        self.assertIn("why_output=$(why", scripts["command.why-placeholder"])
        self.assertIn("Twemoji", scripts["font.selection-contracts"])
        self.assertIn(
            "/etc/alternatives/default.plymouth",
            scripts["boot.plymouth-theme-selection"],
        )
        grub_policy_script = scripts["boot.grub-policy"]
        self.assertIn("ANDUINOS_BOOT_TIMEOUT_POLICY=automatic", grub_policy_script)
        self.assertIn("anduinos_boot_policy", grub_policy_script)
        self.assertIn("boot-settings-helper", grub_policy_script)
        self.assertIn("set-settings", grub_policy_script)
        self.assertIn("ANDUINOS_OS_PROBER_CACHE_ONLY", grub_policy_script)
        self.assertIn("save_env recordfail", grub_policy_script)
        self.assertIn("0o600", grub_policy_script)
        self.assertIn('initial["external_timeout_sections"] == []', grub_policy_script)
        self.assertNotIn(
            "if [ ! -f /usr/lib/python3/dist-packages/anduinos_boot_policy.py ]; then",
            grub_policy_script,
        )
        contracts_source = (ROOT / "business/install/contracts.py").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "gsettings get org.gnome.desktop.peripherals.touchpad click-method",
            contracts_source,
        )
        self.assertIn("test \"$touchpad_click\" = \"'areas'\"", contracts_source)
        self.assertIn(
            "systemctl --user show -p DefaultTimeoutStopUSec --value",
            contracts_source,
        )
        self.assertIn('test "$user_timeout_stop" = 10s', contracts_source)
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(
            ValueError,
            "Unknown release contract",
        ):
            assert_release_contract(
                _CaptureConsole(),
                "anduinostest",
                Path(directory),
                "invented.contract",
            )

    def test_torrent_client_contract_validates_suite_exclusivity_and_mime_defaults(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            console = _CaptureConsole()
            assert_release_contract(
                console,
                "anduinostest",
                Path(directory),
                "desktop.torrent-client",
            )
            raw_script = console.scripts[0]

        parsed = subprocess.run(
            ("bash", "-n"),
            input=raw_script,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(0, parsed.returncode, parsed.stderr)

        def run_case(
            *,
            codename: str,
            installed_packages: dict[str, str],
            binaries: set[str],
            desktops: set[str],
            mime_defaults: dict[str, str],
            desktop_valid: bool = True,
        ) -> subprocess.CompletedProcess[str]:
            with tempfile.TemporaryDirectory() as root_str:
                root = Path(root_str)
                etc_dir = root / "etc"
                bin_dir = root / "usr/bin"
                apps_dir = root / "usr/share/applications"
                stub_dir = root / "stubs"
                for path in (etc_dir, bin_dir, apps_dir, stub_dir):
                    path.mkdir(parents=True, exist_ok=True)

                (etc_dir / "os-release").write_text(
                    f'ID=anduinos\nVERSION_CODENAME={codename}\n',
                    encoding="utf-8",
                )
                for binary in binaries:
                    target = bin_dir / binary
                    target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                    target.chmod(0o755)
                for desktop in desktops:
                    (apps_dir / desktop).write_text(
                        "[Desktop Entry]\nType=Application\nName=Test\n",
                        encoding="utf-8",
                    )

                packages_json = json.dumps(installed_packages)
                mimes_json = json.dumps(mime_defaults)
                (stub_dir / "dpkg-query").write_text(
                    "#!/usr/bin/env python3\n"
                    "import json, sys\n"
                    f"pkgs = json.loads({packages_json!r})\n"
                    "pkg = sys.argv[-1]\n"
                    "if pkg in pkgs:\n"
                    "    print(f'ii  {pkg} {pkgs[pkg]}')\n"
                    "    raise SystemExit(0)\n"
                    "raise SystemExit(1)\n",
                    encoding="utf-8",
                )
                (stub_dir / "dpkg-query").chmod(0o755)
                (stub_dir / "desktop-file-validate").write_text(
                    f"#!/bin/sh\nexit {0 if desktop_valid else 1}\n",
                    encoding="utf-8",
                )
                (stub_dir / "desktop-file-validate").chmod(0o755)
                (stub_dir / "runuser").write_text(
                    "#!/usr/bin/env python3\n"
                    "import json, sys\n"
                    f"mimes = json.loads({mimes_json!r})\n"
                    "mime_type = sys.argv[-1]\n"
                    "print(mimes.get(mime_type, ''))\n",
                    encoding="utf-8",
                )
                (stub_dir / "runuser").chmod(0o755)

                sandboxed = (
                    raw_script.replace("/etc/os-release", str(etc_dir / "os-release"))
                    .replace("/usr/bin/", str(bin_dir) + "/")
                    .replace("/usr/share/applications/", str(apps_dir) + "/")
                )
                env = os.environ.copy()
                env["PATH"] = f"{stub_dir}:{env.get('PATH', '')}"
                return subprocess.run(
                    ("bash", "-s"),
                    input=sandboxed,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=env,
                    check=False,
                )

        resolute_ok = run_case(
            codename="resolute",
            installed_packages={"transmission-gtk": "4.1.0+dfsg-2ubuntu1"},
            binaries={"transmission-gtk"},
            desktops={"transmission-gtk.desktop"},
            mime_defaults={
                "application/x-bittorrent": "transmission-gtk.desktop",
                "x-scheme-handler/magnet": "transmission-gtk.desktop",
            },
        )
        self.assertEqual(0, resolute_ok.returncode, resolute_ok.stderr)
        self.assertIn("version-codename=resolute", resolute_ok.stdout)
        self.assertIn("expected-package=transmission-gtk", resolute_ok.stdout)
        self.assertIn(
            "application/x-bittorrent=transmission-gtk.desktop",
            resolute_ok.stdout,
        )

        stonking_ok = run_case(
            codename="stonking",
            installed_packages={"anduinos-torrent-client": "2.1.0-5+stonking"},
            binaries={"anduinos-torrent-client"},
            desktops={"com.anduinos.TorrentClient.desktop"},
            mime_defaults={
                "application/x-bittorrent": "com.anduinos.TorrentClient.desktop",
                "x-scheme-handler/magnet": "com.anduinos.TorrentClient.desktop",
            },
        )
        self.assertEqual(0, stonking_ok.returncode, stonking_ok.stderr)
        self.assertIn("version-codename=stonking", stonking_ok.stdout)
        self.assertIn("expected-package=anduinos-torrent-client", stonking_ok.stdout)
        self.assertIn(
            "x-scheme-handler/magnet=com.anduinos.TorrentClient.desktop",
            stonking_ok.stdout,
        )

        failure_cases = (
            (
                "resolute-missing-transmission",
                dict(
                    codename="resolute",
                    installed_packages={},
                    binaries=set(),
                    desktops=set(),
                    mime_defaults={},
                ),
            ),
            (
                "resolute-dual-client",
                dict(
                    codename="resolute",
                    installed_packages={
                        "transmission-gtk": "4.1.0+dfsg-2ubuntu1",
                        "anduinos-torrent-client": "2.1.0-5+resolute",
                    },
                    binaries={"transmission-gtk"},
                    desktops={"transmission-gtk.desktop"},
                    mime_defaults={
                        "application/x-bittorrent": "transmission-gtk.desktop",
                        "x-scheme-handler/magnet": "transmission-gtk.desktop",
                    },
                ),
            ),
            (
                "stonking-missing-first-party",
                dict(
                    codename="stonking",
                    installed_packages={"transmission-gtk": "4.1.0+dfsg-2ubuntu1"},
                    binaries={"transmission-gtk"},
                    desktops={"transmission-gtk.desktop"},
                    mime_defaults={
                        "application/x-bittorrent": "transmission-gtk.desktop",
                        "x-scheme-handler/magnet": "transmission-gtk.desktop",
                    },
                ),
            ),
            (
                "stonking-dual-client",
                dict(
                    codename="stonking",
                    installed_packages={
                        "anduinos-torrent-client": "2.1.0-5+stonking",
                        "transmission-gtk": "4.1.0+dfsg-2ubuntu1",
                    },
                    binaries={"anduinos-torrent-client"},
                    desktops={"com.anduinos.TorrentClient.desktop"},
                    mime_defaults={
                        "application/x-bittorrent": "com.anduinos.TorrentClient.desktop",
                        "x-scheme-handler/magnet": "com.anduinos.TorrentClient.desktop",
                    },
                ),
            ),
            (
                "stonking-stale-transmission-desktop",
                dict(
                    codename="stonking",
                    installed_packages={"anduinos-torrent-client": "2.1.0-5+stonking"},
                    binaries={"anduinos-torrent-client"},
                    desktops={
                        "com.anduinos.TorrentClient.desktop",
                        "transmission-gtk.desktop",
                    },
                    mime_defaults={
                        "application/x-bittorrent": "com.anduinos.TorrentClient.desktop",
                        "x-scheme-handler/magnet": "com.anduinos.TorrentClient.desktop",
                    },
                ),
            ),
            (
                "stonking-wrong-magnet-handler",
                dict(
                    codename="stonking",
                    installed_packages={"anduinos-torrent-client": "2.1.0-5+stonking"},
                    binaries={"anduinos-torrent-client"},
                    desktops={"com.anduinos.TorrentClient.desktop"},
                    mime_defaults={
                        "application/x-bittorrent": "com.anduinos.TorrentClient.desktop",
                        "x-scheme-handler/magnet": "transmission-gtk.desktop",
                    },
                ),
            ),
            (
                "resolute-wrong-torrent-handler",
                dict(
                    codename="resolute",
                    installed_packages={"transmission-gtk": "4.1.0+dfsg-2ubuntu1"},
                    binaries={"transmission-gtk"},
                    desktops={"transmission-gtk.desktop"},
                    mime_defaults={
                        "application/x-bittorrent": "com.anduinos.TorrentClient.desktop",
                        "x-scheme-handler/magnet": "transmission-gtk.desktop",
                    },
                ),
            ),
            (
                "stonking-invalid-desktop-file",
                dict(
                    codename="stonking",
                    installed_packages={"anduinos-torrent-client": "2.1.0-5+stonking"},
                    binaries={"anduinos-torrent-client"},
                    desktops={"com.anduinos.TorrentClient.desktop"},
                    mime_defaults={
                        "application/x-bittorrent": "com.anduinos.TorrentClient.desktop",
                        "x-scheme-handler/magnet": "com.anduinos.TorrentClient.desktop",
                    },
                    desktop_valid=False,
                ),
            ),
            (
                "unsupported-codename",
                dict(
                    codename="questing",
                    installed_packages={"transmission-gtk": "4.1.0+dfsg-2ubuntu1"},
                    binaries={"transmission-gtk"},
                    desktops={"transmission-gtk.desktop"},
                    mime_defaults={
                        "application/x-bittorrent": "transmission-gtk.desktop",
                        "x-scheme-handler/magnet": "transmission-gtk.desktop",
                    },
                ),
            ),
            (
                "empty-codename",
                dict(
                    codename="",
                    installed_packages={"transmission-gtk": "4.1.0+dfsg-2ubuntu1"},
                    binaries={"transmission-gtk"},
                    desktops={"transmission-gtk.desktop"},
                    mime_defaults={
                        "application/x-bittorrent": "transmission-gtk.desktop",
                        "x-scheme-handler/magnet": "transmission-gtk.desktop",
                    },
                ),
            ),
        )
        for label, params in failure_cases:
            with self.subTest(case=label):
                failed = run_case(**params)
                self.assertNotEqual(
                    0,
                    failed.returncode,
                    f"{label} unexpectedly passed:\n{failed.stdout}",
                )

    def test_independent_file_contracts_accept_native_appimage_and_pe_handler(self):
        _validate_appimage_fixture_contract(
            "appimage-mime=application/vnd.appimage\n"
            "appimage-default=\n"
            "appimage-runner-present=no\n"
            "appimage-mode=755\n"
            "appimage-blocked-mode=644\n"
        )
        _validate_windows_executable_fixture_contract(
            "pe-mime=application/vnd.microsoft.portable-executable\n"
            "pe-default=com.anduinos.ExeRunner.desktop\n"
        )

    def test_appimage_contract_rejects_obsolete_runner_without_pe_evidence(
        self,
    ):
        with self.assertRaisesRegex(
            TestFailure,
            "unexpectedly depends on a MIME handler",
        ):
            _validate_appimage_fixture_contract(
                "appimage-mime=application/vnd.appimage\n"
                "appimage-default=com.anduinos.AppImageRunner.desktop\n"
                "appimage-runner-present=yes\n"
                "appimage-mode=755\n"
                "appimage-blocked-mode=644\n"
            )

    def test_appimage_contract_rejects_erased_execution_boundary(self):
        with self.assertRaisesRegex(TestFailure, "negative AppImage fixture"):
            _validate_appimage_fixture_contract(
                "appimage-mime=application/vnd.appimage\n"
                "appimage-default=\n"
                "appimage-runner-present=no\n"
                "appimage-mode=755\n"
                "appimage-blocked-mode=755\n"
            )

    def test_non_executable_appimage_requires_unique_blocked_runtime_event(self):
        passing = json.dumps(
            {
                "event": "nautilus-open-blocked",
                "filename": "AnduinOS-Blocked.AppImage",
                "activation_method": "selected-item-qmp-enter",
                "executable": False,
                "fixture_window_visible": False,
                "process_running": False,
            }
        ) + "\n"
        _validate_appimage_blocked_events(passing)
        with self.assertRaisesRegex(TestFailure, "execution boundary"):
            _validate_appimage_blocked_events(
                passing.replace('"process_running": false', '"process_running": true')
            )

    def test_non_executable_appimage_uses_retrievable_writable_evidence_tree(self):
        source = _source_tree(ROOT / "business/install")
        self.assertIn('f"{remote_root}/evidence/blocked"', source)
        self.assertNotIn("evidence-blocked", source)

    def test_non_executable_appimage_does_not_count_nautilus_select_as_execution(
        self,
    ):
        source = _source_tree(ROOT / "assertions/guest/ui")
        self.assertIn("executable.samefile(target_resolved)", source)
        self.assertIn("argument_zero.samefile(target_resolved)", source)
        self.assertIn("referencing_processes=referencing_processes", source)
        self.assertNotIn("if filename_bytes in value:\n                process_running", source)

    def test_pe_contract_fault_injection_does_not_require_appimage_evidence(self):
        with self.assertRaisesRegex(
            TestFailure,
            "CPU-Z PE default handler is missing or incorrect: <none>",
        ):
            _validate_windows_executable_fixture_contract(
                "pe-mime=application/vnd.microsoft.portable-executable\n"
                "pe-default=\n"
            )

    def test_desktop_checks_call_every_implemented_runtime_check(self):
        source = _source_tree(ROOT / "business/install")
        for method in (
            "_exercise_font_rendering",
            "_exercise_appimage_open",
            "_exercise_windows_executable_open",
            "_assert_gnome_extensions",
            "_exercise_dynamic_resolution",
            "_assert_journal_health",
            "_assert_passive_plymouth_boot",
        ):
            self.assertGreaterEqual(source.count(f"self.{method}("), 1, method)

    def test_appimage_failure_cannot_mask_windows_executable_check(self):
        runner = object.__new__(ScenarioRunner)
        events = []
        runner._check_details = {}
        runner._emit_check = (
            lambda scenario, check, state, detail: events.append(
                (scenario, check, state, detail)
            )
        )
        failures = []
        windows_executable_ran = False

        def fail_appimage():
            raise TestFailure("injected AppImage native activation failure")

        def pass_windows_executable():
            nonlocal windows_executable_ran
            windows_executable_ran = True

        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            scenario = SimpleNamespace(id="desktop-contracts")
            runner._collect_gate_failure(
                scenario,
                "files.appimage-open",
                fail_appimage,
                failures,
                artifacts,
            )
            runner._collect_gate_failure(
                scenario,
                "files.exe-open-fixture",
                pass_windows_executable,
                failures,
                artifacts,
            )
            persisted = (artifacts / "gate-failures.txt").read_text(
                encoding="utf-8"
            )

        self.assertTrue(windows_executable_ran)
        self.assertEqual(1, len(failures))
        self.assertIn("injected AppImage native activation failure", persisted)
        self.assertIn(
            ("desktop-contracts", "files.exe-open-fixture", "passed", "All assertions passed"),
            events,
        )

    @patch("business.install.contracts.assert_release_contract")
    def test_failed_installed_contract_collects_every_sibling_then_blocks(self, contract):
        runner = object.__new__(ScenarioRunner)
        runner.defaults = SimpleNamespace(username="anduinostest")
        runner._check_details = {}
        events = []
        runner._emit_check = (
            lambda scenario, check, state, detail: events.append(
                (scenario, check, state, detail)
            )
        )
        def inject_ptyxis_failure(_console, _username, _artifacts, identifier):
            if identifier == "terminal.ptyxis-initial-size":
                raise TestFailure("injected invalid Ptyxis dconf value")

        contract.side_effect = inject_ptyxis_failure
        vm = SimpleNamespace(serial=object())
        scenario = SimpleNamespace(id="bios-offline-btrfs")

        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(
            TestFailure,
            "(?s)Installed-system release contracts failed.*invalid Ptyxis dconf value",
        ):
            runner._assert_installed_release_contracts(
                vm,
                scenario,
                Path(directory),
            )

        self.assertEqual(len(RELEASE_CONTRACT_CHECKS), contract.call_count)
        self.assertEqual(
            list(RELEASE_CONTRACT_CHECKS),
            [call.args[3] for call in contract.call_args_list],
        )
        states = {check: state for _scenario, check, state, _detail in events}
        self.assertEqual("failed", states["terminal.ptyxis-initial-size"])
        for identifier in RELEASE_CONTRACT_CHECKS:
            if identifier != "terminal.ptyxis-initial-size":
                self.assertEqual("passed", states[identifier])

    def test_passed_and_failed_target_disks_are_discarded_by_default(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runner = object.__new__(ScenarioRunner)
            runner.options = SimpleNamespace(
                keep_passed_disk=False,
                keep_failed_disk=False,
                disk_storage=DiskStorage(root, "filesystem", "unit test"),
            )
            for passed in (True, False):
                disk = root / "target.qcow2"
                variables = root / "uefi-vars.fd"
                disk.write_bytes(b"disposable")
                variables.write_bytes(b"disposable firmware state")
                vm = SimpleNamespace(
                    running=False,
                    config=SimpleNamespace(disk=disk, variables=variables),
                )
                runner._finalize_disk(vm, root, passed=passed)
                self.assertFalse(disk.exists())
                self.assertFalse(variables.exists())
                evidence = (root / "target-disk-retention.txt").read_text(
                    encoding="utf-8"
                )
                self.assertIn("discarded", evidence)
                self.assertIn("passed" if passed else "failed", evidence)

    def test_explicit_single_debug_disk_can_be_retained(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            disk = root / "target.qcow2"
            variables = root / "uefi-vars.fd"
            disk.write_bytes(b"debug")
            variables.write_bytes(b"debug firmware state")
            runner = object.__new__(ScenarioRunner)
            runner.options = SimpleNamespace(
                keep_passed_disk=False,
                keep_failed_disk=True,
                disk_storage=DiskStorage(root, "filesystem", "unit test"),
            )
            vm = SimpleNamespace(
                running=False,
                config=SimpleNamespace(disk=disk, variables=variables),
            )
            runner._finalize_disk(vm, root, passed=False)
            self.assertTrue(disk.exists())
            self.assertTrue(variables.exists())
            self.assertIn(
                "retained",
                (root / "target-disk-retention.txt").read_text(encoding="utf-8"),
            )

    def test_persistent_live_media_is_discarded_even_with_target_retention(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            disk = root / "target.qcow2"
            live_media = root / "live-media.raw"
            disk.write_bytes(b"debug")
            live_media.write_bytes(b"writable hybrid media")
            runner = object.__new__(ScenarioRunner)
            runner.options = SimpleNamespace(
                keep_passed_disk=False,
                keep_failed_disk=True,
                disk_storage=DiskStorage(root, "filesystem", "unit test"),
            )
            vm = SimpleNamespace(
                running=False,
                config=SimpleNamespace(
                    disk=disk,
                    variables=None,
                    live_media=live_media,
                ),
            )

            runner._finalize_disk(vm, root, passed=False)

            self.assertTrue(disk.exists())
            self.assertFalse(live_media.exists())

    def test_feature_overlay_cleanup_discards_its_uefi_variables(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backing = root / "base.qcow2"
            disk = root / "suite" / "overlay.qcow2"
            variables = root / "artifacts" / "uefi-vars.fd"
            backing.write_bytes(b"immutable base")
            disk.parent.mkdir()
            disk.write_bytes(b"overlay")
            variables.parent.mkdir()
            variables.write_bytes(b"overlay firmware state")
            vm = SimpleNamespace(
                stop=Mock(),
                config=SimpleNamespace(
                    backing_disk=backing,
                    disk=disk,
                    variables=variables,
                ),
            )

            discard_overlay(vm)

            vm.stop.assert_called_once_with()
            self.assertFalse(disk.exists())
            self.assertFalse(variables.exists())
            self.assertTrue(backing.exists())

    @patch("business.install.runner.assert_disk_storage_ready")
    def test_keyboard_interrupt_stops_vm_and_discards_partial_disk(self, _capacity):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            disk = root / "interrupt" / "target.qcow2"
            vm = _CleanupVm(disk)
            runner = object.__new__(ScenarioRunner)
            runner.options = SimpleNamespace(
                artifacts_root=root,
                disk_storage=DiskStorage(root, "filesystem", "unit test"),
                disk_gib=40,
                memory_mib=8192,
                free_space_reserve_gib=10,
                keep_passed_disk=False,
                keep_failed_disk=False,
            )
            runner._create_vm = lambda _scenario, _artifacts: vm
            runner._write_manifest = lambda *_args: None

            def interrupt(*_args, **_kwargs):
                raise KeyboardInterrupt

            runner._run_live_phase = interrupt
            interrupted_scenario = SimpleNamespace(
                id="interrupt",
                firmware=Firmware.BIOS,
                network=Network.OFFLINE,
                mok_enrollment=False,
                boot_entry_loss=False,
                passwordless_sudo=False,
                automatic_login=False,
                desktop_contracts=False,
                snapshots_manager=False,
                ssh=SshPolicy.DISABLED,
                live_mode=LiveMode.TEMPORARY,
            )
            with self.assertRaises(KeyboardInterrupt):
                runner.run(interrupted_scenario)
            self.assertTrue(vm.stopped)
            self.assertFalse(disk.exists())
            self.assertIn(
                "failed target disk discarded",
                (root / "interrupt" / "target-disk-retention.txt").read_text(
                    encoding="utf-8"
                ),
            )


class HostStorageSafetyTests(unittest.TestCase):
    def test_supervisor_enables_python_native_fault_tracebacks_by_default(self):
        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory) / "new-artifacts"
            with patch(
                "framework.supervisor.run_supervised_worker",
                return_value=0,
            ) as run:
                result = supervised_main(
                    Path("tests/run.py"),
                    ["--artifacts", str(artifacts)],
                )
        self.assertEqual(0, result)
        environment = run.call_args.kwargs["environment"]
        self.assertEqual("1", environment["PYTHONFAULTHANDLER"])

    def test_native_worker_crash_reclaims_separate_session_and_disk(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifacts = root / "artifacts"
            fault_log = root / ".worker-fault.log"
            child_pid = root / "separate-child.pid"
            helper = root / "crashing-worker.py"
            helper.write_text(
                "\n".join(
                    (
                        "import os, resource, signal, subprocess, sys",
                        "from pathlib import Path",
                        "from framework.process_lifecycle import parent_death_preexec",
                        "from framework.supervisor import configure_worker_fault_handler",
                        "resource.setrlimit(resource.RLIMIT_CORE, (0, 0))",
                        "configure_worker_fault_handler()",
                        "artifacts = Path(sys.argv[1])",
                        "pid_file = Path(sys.argv[2])",
                        "disk = artifacts / 'case' / 'target.qcow2'",
                        "disk.parent.mkdir(parents=True)",
                        "disk.write_bytes(b'disposable guest')",
                        "(disk.parent / 'live-media.raw').write_bytes(b'disposable live')",
                        "(artifacts / 'durable-evidence.txt').write_text('keep\\n')",
                        "child = subprocess.Popen(",
                        "    ('sleep', '60'),",
                        "    start_new_session=True,",
                        "    preexec_fn=parent_death_preexec(),",
                        ")",
                        "pid_file.write_text(str(child.pid))",
                        "os.kill(os.getpid(), signal.SIGSEGV)",
                    )
                )
                + "\n",
                encoding="utf-8",
            )
            environment = os.environ.copy()
            environment["PYTHONPATH"] = str(ROOT)
            environment[FAULT_LOG_ENV] = str(fault_log)
            error = io.StringIO()
            with patch("sys.stderr", error):
                result = run_supervised_worker(
                    (sys.executable, str(helper), str(artifacts), str(child_pid)),
                    environment=environment,
                    artifacts=artifacts,
                    artifacts_preexisting=False,
                    workspace_token="a" * 16,
                    retain_disks=False,
                    fault_log=fault_log,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            self.assertEqual(128 + signal.SIGSEGV, result)
            self.assertIn("SIGSEGV", error.getvalue())
            self.assertFalse((artifacts / "case" / "target.qcow2").exists())
            self.assertFalse((artifacts / "case" / "live-media.raw").exists())
            self.assertEqual(
                "keep\n",
                (artifacts / "durable-evidence.txt").read_text(encoding="utf-8"),
            )
            crash = (artifacts / "worker-fault.log").read_text(encoding="utf-8")
            self.assertIn("Fatal Python error: Segmentation fault", crash)
            self.assertIn("crashing-worker.py", crash)
            pid = int(child_pid.read_text(encoding="ascii"))
            deadline = time.monotonic() + 5
            while Path(f"/proc/{pid}").exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertFalse(
                Path(f"/proc/{pid}").exists(),
                "parent-death signal left a separate-session child alive",
            )

    def test_supervisor_never_cleans_a_preexisting_artifact_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            disk = root / "case" / "target.qcow2"
            disk.parent.mkdir()
            disk.write_bytes(b"user-owned preexisting disk")
            live_media = disk.with_name("live-media.raw")
            live_media.write_bytes(b"user-owned preexisting live media")
            _cleanup_persistent_disks(root, preexisting=True)
            self.assertEqual(b"user-owned preexisting disk", disk.read_bytes())
            self.assertEqual(
                b"user-owned preexisting live media",
                live_media.read_bytes(),
            )

    @patch("framework.storage.shutil.disk_usage")
    def test_capacity_budgets_the_full_virtual_disk_and_reserve(self, disk_usage):
        disk_usage.return_value = SimpleNamespace(free=55 * GIB)
        with tempfile.TemporaryDirectory() as directory:
            capacity = assert_capacity(Path(directory), 40, 10)
        self.assertEqual(50 * GIB, capacity.required_bytes)
        self.assertEqual(55 * GIB, capacity.free_bytes)

    @patch("framework.storage.shutil.disk_usage")
    def test_capacity_adds_the_full_writable_live_media_budget(self, disk_usage):
        disk_usage.return_value = SimpleNamespace(free=60 * GIB)
        with tempfile.TemporaryDirectory() as directory:
            capacity = assert_capacity(
                Path(directory),
                40,
                10,
                additional_bytes=6 * GIB,
            )
        self.assertEqual(56 * GIB, capacity.required_bytes)

    @patch("framework.storage.shutil.disk_usage")
    def test_capacity_fails_before_qemu_when_host_space_is_low(self, disk_usage):
        disk_usage.return_value = SimpleNamespace(free=21 * GIB)
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(
                ConfigurationError,
                r"21\.0 GiB is free.*requires 50\.0 GiB",
            ):
                assert_capacity(Path(directory), 40, 10)

    @patch("framework.storage.shutil.disk_usage")
    @patch("framework.storage._filesystem_type", return_value="tmpfs")
    @patch("framework.storage._read_mem_available", return_value=32 * GIB)
    def test_auto_selects_and_cleans_safe_generic_tmpfs(
        self,
        _memory,
        _filesystem,
        disk_usage,
    ):
        disk_usage.return_value = SimpleNamespace(free=12 * GIB)
        with tempfile.TemporaryDirectory() as directory:
            candidate = Path(directory)
            with patch(
                "framework.storage._ramdisk_candidates",
                return_value=(candidate,),
            ):
                storage = select_disk_storage(
                    Path("/persistent/results/run"),
                    memory_mib=8192,
                )
            self.assertTrue(storage.is_ramdisk)
            self.assertEqual(12 * GIB, storage.qcow_limit_bytes)
            self.assertEqual(candidate, storage.root.parents[1])
            prepare_disk_storage(storage)
            (storage.root / "case").mkdir()
            (storage.root / "case" / "target.qcow2").write_bytes(b"guest")
            cleanup_disk_storage(storage)
            self.assertFalse(storage.root.exists())

    @patch("framework.storage.shutil.disk_usage")
    @patch("framework.storage._filesystem_type", return_value="tmpfs")
    @patch("framework.storage._read_mem_available", return_value=23 * GIB)
    def test_auto_falls_back_when_ramdisk_has_no_runtime_headroom(
        self,
        _memory,
        _filesystem,
        disk_usage,
    ):
        disk_usage.return_value = SimpleNamespace(free=15 * GIB)
        with tempfile.TemporaryDirectory() as directory, patch(
            "framework.storage._ramdisk_candidates",
            return_value=(Path(directory),),
        ):
            storage = select_disk_storage(
                Path("/persistent/results/run"),
                memory_mib=8192,
            )
        self.assertFalse(storage.is_ramdisk)
        self.assertIn("startup headroom", storage.reason)

    @patch("framework.storage.shutil.disk_usage")
    @patch("framework.storage._filesystem_type", return_value="tmpfs")
    @patch("framework.storage._read_mem_available", return_value=23 * GIB)
    def test_ramdisk_recheck_budgets_hard_qcow_limit_not_whole_mount(
        self,
        _memory,
        _filesystem,
        disk_usage,
    ):
        disk_usage.return_value = SimpleNamespace(free=15 * GIB)
        storage = DiskStorage(
            Path("/dev/shm/private/run"),
            "ramdisk",
            "unit test",
            memory_available_bytes=23 * GIB,
            ramdisk_free_bytes=15 * GIB,
            qcow_limit_bytes=12 * GIB,
        )
        capacity = assert_disk_storage_ready(
            storage,
            disk_gib=40,
            filesystem_reserve_gib=10,
            memory_mib=8192,
        )
        self.assertEqual(12 * GIB, capacity.required_bytes)

    @patch("framework.storage.shutil.disk_usage")
    @patch("framework.storage._filesystem_type", return_value="tmpfs")
    @patch("framework.storage._read_mem_available", return_value=30 * GIB)
    def test_ramdisk_recheck_adds_persistent_live_media_budget(
        self,
        _memory,
        _filesystem,
        disk_usage,
    ):
        disk_usage.return_value = SimpleNamespace(free=20 * GIB)
        storage = DiskStorage(
            Path("/dev/shm/private/run"),
            "ramdisk",
            "unit test",
            qcow_limit_bytes=12 * GIB,
        )
        capacity = assert_disk_storage_ready(
            storage,
            disk_gib=40,
            filesystem_reserve_gib=10,
            memory_mib=8192,
            additional_bytes=6 * GIB,
        )
        self.assertEqual(18 * GIB, capacity.required_bytes)

    def test_qemu_child_file_size_limit_is_enforced_by_kernel(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "too-large"
            result = subprocess.run(
                (
                    "python3",
                    "-c",
                    "from pathlib import Path; "
                    f"Path({str(destination)!r}).write_bytes(b'x' * 2097152)",
                ),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                preexec_fn=_file_size_limiter(1024 * 1024),
            )
        self.assertNotEqual(0, result.returncode)

    @patch("framework.storage._read_mem_available", return_value=16 * GIB)
    def test_auto_falls_back_when_available_memory_is_not_above_threshold(
        self,
        _memory,
    ):
        artifacts = Path("/persistent/results/run")
        storage = select_disk_storage(artifacts, memory_mib=8192)
        self.assertFalse(storage.is_ramdisk)
        self.assertEqual(artifacts, storage.root)
        self.assertIn("not above", storage.reason)

    @patch("framework.storage.shutil.disk_usage")
    @patch("framework.storage._filesystem_type", return_value="tmpfs")
    @patch("framework.storage._read_mem_available", return_value=64 * GIB)
    def test_ci_sized_tmpfs_falls_back_to_filesystem(
        self,
        _memory,
        _filesystem,
        disk_usage,
    ):
        disk_usage.return_value = SimpleNamespace(free=64 * 1024**2)
        with tempfile.TemporaryDirectory() as directory:
            with patch(
                "framework.storage._ramdisk_candidates",
                return_value=(Path(directory),),
            ):
                storage = select_disk_storage(
                    Path("/persistent/results/run"),
                    memory_mib=8192,
                )
        self.assertFalse(storage.is_ramdisk)
        self.assertIn("no writable tmpfs", storage.reason)

    @patch("framework.storage._read_mem_available", return_value=64 * GIB)
    def test_retained_debug_disk_always_uses_persistent_storage(self, _memory):
        artifacts = Path("/persistent/results/run")
        storage = select_disk_storage(
            artifacts,
            memory_mib=8192,
            retain_disk=True,
        )
        self.assertFalse(storage.is_ramdisk)
        self.assertIn("retention", storage.reason)

    @patch("framework.storage._read_mem_available", return_value=8 * GIB)
    def test_forced_ramdisk_fails_closed_when_memory_is_low(self, _memory):
        with self.assertRaisesRegex(ConfigurationError, "requested but unavailable"):
            select_disk_storage(
                Path("/persistent/results/run"),
                memory_mib=8192,
                mode="ramdisk",
            )

    def test_sigterm_is_converted_to_cleanup_interrupt_and_restored(self):
        original = signal.getsignal(signal.SIGTERM)
        with _termination_as_interrupt():
            handler = signal.getsignal(signal.SIGTERM)
            self.assertTrue(callable(handler))
            with self.assertRaises(KeyboardInterrupt):
                handler(signal.SIGTERM, None)
        self.assertIs(original, signal.getsignal(signal.SIGTERM))

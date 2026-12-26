"""Installed release, region, login, desktop, and font contracts."""

from .context import *  # noqa: F403


def _desktop_session_contract_script(
    *,
    extension_dir: Path = Path("/usr/share/gnome-shell/extensions"),
    cursor_dir: Path = Path("/usr/share/icons/Fluent-dark-cursors/cursors"),
    poll_timeout_seconds: float = 15.0,
) -> str:
    """Render the fail-closed installed desktop session & native theme-sync gate."""
    poll_iters = max(1, int(round(poll_timeout_seconds / 0.2)))
    return f"""
set -euo pipefail
extensions={shlex.quote(str(extension_dir))}
cursors={shlex.quote(str(cursor_dir))}
poll_iters={poll_iters}

theme=$(gsettings get org.gnome.desktop.interface cursor-theme)
size=$(gsettings get org.gnome.desktop.interface cursor-size)
touchpad_click=$(gsettings get org.gnome.desktop.peripherals.touchpad click-method)
user_timeout_stop=$(systemctl --user show -p DefaultTimeoutStopUSec --value)
printf 'cursor-theme=%s\\ncursor-size=%s\\ntouchpad-click-method=%s\\nuser-timeout-stop=%s\\n' \\
    "$theme" "$size" "$touchpad_click" "$user_timeout_stop"
test "$theme" = "'Fluent-dark-cursors'"
test "$size" = 32
test "$touchpad_click" = "'areas'"
test "$user_timeout_stop" = 10s
test -d "$cursors"
test -e "$cursors/left_ptr"

# Retired brgvos accent extensions must not be shipped; accent sync is owned by
# the native systemd user service anduinos-theme-sync (theme-sync.service).
for retired in accent-gtk-theme@brgvos accent-icons-theme@brgvos accent-user-theme@brgvos; do
    if [ -e "$extensions/$retired" ]; then
        printf 'Retired accent extension still present: %s\\n' "$extensions/$retired" >&2
        exit 1
    fi
done

ts_state=""
for _ in $(seq 1 "$poll_iters"); do
    ts_state=$(systemctl --user is-active theme-sync.service 2>/dev/null || true)
    if [ "$ts_state" = "active" ]; then
        break
    fi
    sleep 0.2
done
printf 'theme-sync-service=%s\\n' "$ts_state"
test "$ts_state" = "active"

if gsettings list-keys org.gnome.desktop.interface | grep -Fxq accent-color; then
    orig_scheme=$(gsettings get org.gnome.desktop.interface color-scheme | tr -d "'")
    orig_accent=$(gsettings get org.gnome.desktop.interface accent-color | tr -d "'")
    orig_gtk=$(gsettings get org.gnome.desktop.interface gtk-theme | tr -d "'")
    orig_icon=$(gsettings get org.gnome.desktop.interface icon-theme | tr -d "'")
    orig_shell=$(gsettings get org.gnome.shell.extensions.user-theme name | tr -d "'")

    restore_theme() {{
        gsettings set org.gnome.desktop.interface color-scheme "$orig_scheme" || true
        gsettings set org.gnome.desktop.interface accent-color "$orig_accent" || true
        gsettings set org.gnome.desktop.interface gtk-theme "$orig_gtk" || true
        gsettings set org.gnome.desktop.interface icon-theme "$orig_icon" || true
        gsettings set org.gnome.shell.extensions.user-theme name "$orig_shell" || true
    }}
    trap restore_theme EXIT

    wait_theme() {{
        local exp_gtk="$1" exp_icon="$2" exp_shell="$3"
        local g="" i="" s=""
        for _ in $(seq 1 "$poll_iters"); do
            g=$(gsettings get org.gnome.desktop.interface gtk-theme | tr -d "'")
            i=$(gsettings get org.gnome.desktop.interface icon-theme | tr -d "'")
            s=$(gsettings get org.gnome.shell.extensions.user-theme name | tr -d "'")
            if [ "$g" = "$exp_gtk" ] && [ "$i" = "$exp_icon" ] && [ "$s" = "$exp_shell" ]; then
                return 0
            fi
            sleep 0.2
        done
        printf 'theme-sync mismatch: got gtk=%s icon=%s shell=%s; expected gtk=%s icon=%s shell=%s\\n' \\
            "$g" "$i" "$s" "$exp_gtk" "$exp_icon" "$exp_shell" >&2
        return 1
    }}

    test "$orig_gtk" = "Fluent-round-Dark"
    test "$orig_icon" = "Fluent-dark"
    test "$orig_shell" = "Fluent-round-Dark"

    # 1. Changing accent-color updates GTK, icon, and GNOME Shell user-theme together.
    gsettings set org.gnome.desktop.interface accent-color purple
    wait_theme "Fluent-round-purple-Dark" "Fluent-purple-dark" "Fluent-round-purple-Dark"
    printf 'theme-sync-purple=ok\\n'

    # 2. Custom non-Fluent icon theme is preserved across accent changes.
    gsettings set org.gnome.desktop.interface icon-theme Adwaita
    gsettings set org.gnome.desktop.interface accent-color green
    wait_theme "Fluent-round-green-Dark" "Adwaita" "Fluent-round-green-Dark"
    printf 'theme-sync-custom-icon-preserved=ok\\n'

    # 3. Restore defaults cleanly and verify return to baseline.
    restore_theme
    trap - EXIT
    wait_theme "$orig_gtk" "$orig_icon" "$orig_shell"
    printf 'theme-sync-restored=ok\\n'
fi
"""


class InstallationContracts:
    def _assert_installed_release_contracts(
        self,
        vm: QemuVm,
        scenario: Scenario,
        artifacts: Path,
    ) -> None:
        """Collect every cheap contract, then stop before graphical exercises."""

        assert vm.serial is not None
        failures: list[str] = []
        for identifier in RELEASE_CONTRACT_CHECKS:
            self._collect_gate_failure(
                scenario,
                identifier,
                lambda identifier=identifier: assert_release_contract(
                    vm.serial,
                    self.defaults.username,
                    artifacts,
                    identifier,
                ),
                failures,
                artifacts,
            )
        if expects_single_os_rtc_utc(scenario):
            self._collect_gate_failure(
                scenario,
                "system.single-os-rtc-utc",
                lambda: assert_single_os_rtc_utc_contract(vm.serial, artifacts),
                failures,
                artifacts,
            )
        if failures:
            raise TestFailure(
                "Installed-system release contracts failed:\n- "
                + "\n- ".join(failures)
            )

    def _live_grub_entry(self, scenario: Scenario):
        region = scenario_live_region(self.defaults, scenario)
        entry = self.inspection.live_entry(region.grub_entry)
        if entry.locale != region.locale:
            raise TestFailure(
                f"GRUB entry locale is {entry.locale}, expected {region.locale}"
            )
        if entry.timezone != region.timezone:
            raise TestFailure(
                "GRUB entry timezone is "
                f"{entry.timezone}, expected {region.timezone}"
            )
        if entry.keyboard != region.keyboard:
            raise TestFailure(
                "GRUB entry keyboard is "
                f"{entry.keyboard}, expected {region.keyboard}"
            )
        return entry

    def _assert_grub_regional_contract(
        self,
        scenario: Scenario,
        artifacts: Path,
    ):
        """Retain the exact 29-entry ISO contract before QEMU can boot it."""

        region = scenario_live_region(self.defaults, scenario)
        entry = self._live_grub_entry(scenario)
        values = [
            {
                "name": candidate.name,
                "locale": candidate.locale,
                "timezone": candidate.timezone,
                "keyboard": candidate.keyboard,
                "kernel_arguments": list(candidate.kernel_arguments),
            }
            for candidate in self.inspection.live_entries
        ]
        if len(values) != 29 or len({value["name"] for value in values}) != 29:
            raise TestFailure("ISO GRUB regional contract is not 29 unique entries")
        selected = [
            value for value in values if value["name"] == region.grub_entry
        ]
        if len(selected) != 1:
            raise TestFailure("Selected GRUB regional entry is not unique")
        report = {
            "entry_count": len(values),
            "selected_entry": selected[0],
            "expected_locale": region.locale,
            "expected_timezone": region.timezone,
            "expected_keyboard": region.keyboard,
            "entries": values,
        }
        (artifacts / "iso-grub-regional-contract.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return entry

    def _assert_automatic_login_behavior(
        self,
        vm: QemuVm,
        scenario: Scenario,
        artifacts: Path,
    ) -> None:
        assert vm.serial is not None
        if scenario.automatic_login:
            self.status(
                scenario.id,
                "Waiting for GDM automatic login without sending credentials",
            )
            deadline = time.monotonic() + 180
            observed = ""
            while time.monotonic() < deadline:
                observed = _graphical_user_optional(vm.serial)
                if observed == self.defaults.username:
                    break
                if observed:
                    raise TestFailure(
                        "GDM automatically opened the wrong account: " + observed
                    )
                time.sleep(2)
            else:
                raise TestFailure(
                    "GDM automatic login was selected, but no user desktop opened "
                    "without keyboard input"
                )
            message = "automatic-login=observed-without-input\n"
        else:
            # GDM is already active here. Give it enough time to expose an
            # accidental auto-login, while deliberately sending no QMP keys.
            time.sleep(8)
            observed = _graphical_user_optional(vm.serial)
            if observed:
                raise TestFailure(
                    "GDM automatic login was disabled, but a graphical user session "
                    f"opened for {observed}"
                )
            message = "automatic-login=not-observed-before-password\n"
        (artifacts / "installed-gdm-behavior.txt").write_text(
            message, encoding="utf-8"
        )

    def _assert_desktop_session(
        self,
        vm: QemuVm,
        scenario: Scenario,
        artifacts: Path,
    ) -> None:
        assert vm.serial is not None
        self.status(scenario.id, "Checking the active GNOME desktop contracts")
        script = _desktop_session_contract_script()
        result = vm.serial.run(
            _desktop_command(
                self.defaults.username,
                ("bash", "-lc", script),
            ),
            timeout=90,
        )
        (artifacts / "installed-desktop-contracts.txt").write_text(
            result.stdout + "\n", encoding="utf-8"
        )

    def _assert_installed_ui_region(
        self,
        vm: QemuVm,
        scenario: Scenario,
        artifacts: Path,
    ) -> None:
        assert vm.serial is not None
        remote_root = "/run/anduinos-acceptance-region"
        vm.serial.run(f"install -d -m 0777 {remote_root}/evidence")
        self.driver.upload(vm.serial, remote_root)
        command = _desktop_command(
            self.defaults.username,
            (
                "python3",
                f"{remote_root}/atspi_driver.py",
                "installed-region-zh-cn",
                "--evidence",
                f"{remote_root}/evidence",
            ),
        )
        # The guest waits up to 120 seconds for DING to re-register after a
        # repaired accessibility bus.  Keep the outer serial deadline larger
        # so slow ARM TCG cannot terminate a valid in-guest readiness wait.
        result = vm.serial.run(command, timeout=180, check=False)
        with (artifacts / "atspi-events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(result.stdout + "\n")
        _retrieve_tree(
            vm.serial,
            remote_root,
            artifacts / "guest-region-evidence",
        )
        if result.returncode != 0:
            raise TestFailure(
                "Installed GNOME region probe failed through AT-SPI:\n"
                + result.stdout[-8000:]
            )
        _validate_installed_region_ui_events(result.stdout)

    def _exercise_font_rendering(
        self,
        vm: QemuVm,
        scenario: Scenario,
        artifacts: Path,
    ) -> None:
        assert vm.serial is not None
        self.status(
            scenario.id,
            "Rendering Chinese and the green Twemoji water pistol in GTK",
        )
        remote_root = "/run/anduinos-acceptance-fonts"
        vm.serial.run(f"install -d -m 0777 {remote_root}/evidence")
        self.driver.upload(vm.serial, remote_root)
        fixture = Path(__file__).parents[2] / "fixtures/font_fixture.py"
        vm.serial.upload(fixture, f"{remote_root}/font_fixture.py", 0o755)
        command = _desktop_command(
            self.defaults.username,
            (
                "python3",
                f"{remote_root}/atspi_driver.py",
                "font-rendering",
                "--evidence",
                f"{remote_root}/evidence",
            ),
        )
        try:
            result = vm.serial.run(command, timeout=180, check=False)
            with (artifacts / "atspi-events.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(result.stdout + "\n")
            _retrieve_tree(
                vm.serial,
                remote_root,
                artifacts / "guest-font-evidence",
            )
            _retrieve_file(
                vm.serial,
                "/tmp/anduinos-font-fixture.stdout",
                artifacts / "font-fixture.stdout",
            )
            if result.returncode != 0:
                raise TestFailure(
                    "GTK font rendering fixture failed through AT-SPI:\n"
                    + result.stdout[-8000:]
                )
            time.sleep(1)
            screenshot = vm.screenshot("font-rendering")
            assert_font_fixture(screenshot, artifacts / "font-rendering-analysis.json")
        finally:
            vm.serial.run(
                "pkill -f '/run/anduinos-acceptance-fonts/font_fixture.py' || true",
                timeout=30,
                check=False,
            )

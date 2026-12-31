"""GNOME Shell, taskbar, desktop, and deterministic fixture behavior."""

from .context import *  # noqa: F403


class ShellChecks:
    def _exercise_panel_autohide_drag_recovery(
        self, vm: QemuVm, base: PromotedBase, artifacts: Path,
    ) -> None:
        """A rejected reveal while dragging must not disable subsequent reveals."""
        assert vm.serial is not None and vm.qmp is not None
        console, qmp = vm.serial, vm.qmp
        remote = "/tmp/anduinos-panel-autohide"
        settings_path = "/org/gnome/shell/extensions/dash-to-panel/"
        preferences = {
            "intellihide-use-pointer": "true",
            "intellihide-use-pressure": "false",
            "intellihide-hide-from-windows": "false",
            "intellihide": "true",
        }
        original = {}
        sequence = 0
        failed = False

        def desktop(command):
            return console.run(_desktop_command(self.username, ("bash", "-c", command)))

        def user_values():
            # get_user_value distinguishes an explicit value from a schema or
            # system default; restoring an unset key must leave it unset.
            script = (
                "import json; from gi.repository import Gio; "
                "source=Gio.SettingsSchemaSource.new_from_directory("
                "'/usr/share/gnome-shell/extensions/dash-to-panel@jderose9.github.com/schemas',"
                "Gio.SettingsSchemaSource.get_default(),False); "
                "settings=Gio.Settings.new_full(source.lookup('org.gnome.shell.extensions.dash-to-panel',False),None,None); "
                f"values={{key: settings.get_user_value(key) for key in {list(preferences)!r}}}; "
                "print(json.dumps({key: value.print_(True) if value is not None else None for key,value in values.items()}))"
            )
            return json.loads(desktop("python3 -c " + shlex.quote(script)).stdout.strip())

        def button(down):
            qmp.execute("input-send-event", {"device": "video0", "events": [
                {"type": "btn", "data": {"down": down, "button": "left"}},
            ]})

        def observe(predicate, label, stable=0.0, timeout=15):
            nonlocal sequence
            deadline, since, last = time.monotonic() + timeout, None, None
            while time.monotonic() < deadline:
                result = console.run(f"cat {remote}.json", check=False)
                try:
                    report = json.loads(result.stdout.strip())
                except ValueError:
                    report = {}
                if report.get("error"):
                    raise TestFailure(f"Panel observer failed: {report['error']}")
                if report.get("sequence", 0) > sequence:
                    sequence = report["sequence"]
                    last = report.get("current")
                    (artifacts / "panel-autohide.json").write_text(json.dumps(report, indent=2) + "\n")
                    if isinstance(last, dict) and predicate(last):
                        since = since if since is not None else time.monotonic()
                        if time.monotonic() - since >= stable:
                            with (artifacts / "panel-autohide-phases.jsonl").open("a") as stream:
                                stream.write(json.dumps({"phase": label, "sequence": sequence, **last}) + "\n")
                            return last
                    else:
                        since = None
                with console.capture_output():
                    time.sleep(0.1)
            raise TestFailure(f"Panel auto-hide did not reach {label}: {last}")

        try:
            console.run(f"test ! -e {remote}.json && test ! -e {remote}.stop")
            console.upload(self.framework_root / "fixtures/panel_autohide.mjs", remote + ".mjs", 0o644)
            _launch_looking_glass_module(
                vm,
                framework_root=self.framework_root,
                username=self.username,
                artifacts=artifacts,
                module_path=f"{remote}.mjs",
                evidence_name="panel-autohide-ui.jsonl",
                label="Panel auto-hide",
            )
            initial = observe(lambda state: state.get("ready") is True and
                              not state["overview"] and not state["locked"], "desktop ready")
            width, height = qmp.framebuffer_size()
            if initial["monitor"] != [0, 0, width, height] or not initial["bottom"]:
                raise TestFailure(f"Expected the ISO's single bottom taskbar: {initial}")
            original = user_values()
            for key, value in preferences.items():
                desktop(f"dconf write {settings_path + key} {value}")
            (artifacts / "panel-autohide-original-settings.json").write_text(json.dumps(original, indent=2) + "\n")
            button(False)
            qmp.move_pointer_absolute(0.8, 0.4)

            def state_at(state, edge, down, visible):
                x, y = state["pointer"]
                expected_y = height - 1 if edge else round((height - 1) * 0.4)
                return (state["ready"] and state["enabled"] and not state["overview"] and
                        not state["locked"] and not state["fullscreen"] and
                        abs(x - (width - 1) * 0.8) <= 2 and abs(y - expected_y) <= 2 and
                        state["leftDown"] is down and state["onscreen"] is visible)

            def expect(edge, down, visible, label):
                return observe(lambda state: state_at(state, edge, down, visible), label, stable=0.6)

            expect(False, False, False, "ordinary hide")
            qmp.move_pointer_absolute(0.8, 1.0)
            expect(True, False, True, "ordinary reveal")
            vm.screenshot("panel-autohide-ordinary-reveal")
            qmp.move_pointer_absolute(0.8, 0.4)
            expect(False, False, False, "ordinary hide after reveal")
            vm.screenshot("panel-autohide-hidden")
            def held_hidden(state):
                if state_at(state, True, True, True):
                    raise TestFailure("Panel revealed while the left button was held at the edge")
                return state_at(state, True, True, False)

            for round_number in range(1, 4):
                button(True)
                qmp.move_pointer_absolute(0.8, 1.0)
                observe(held_hidden, f"round {round_number}: drag stays hidden", stable=0.6)
                button(False)
                qmp.move_pointer_absolute(0.8, 0.4)
                expect(False, False, False, f"round {round_number}: released away")
                qmp.move_pointer_absolute(0.8, 1.0)
                expect(True, False, True, f"round {round_number}: reveal recovered")
                vm.screenshot(f"panel-autohide-round-{round_number}-revealed")
                qmp.move_pointer_absolute(0.8, 0.4)
                expect(False, False, False, f"round {round_number}: hide recovered")
        except BaseException:
            failed = True
            try:
                vm.screenshot("panel-autohide-failure")
                journal = console.run("journalctl -b _COMM=gnome-shell --no-pager -n 500", check=False)
                (artifacts / "panel-autohide-failure-journal.txt").write_text(journal.stdout)
            except Exception:
                pass
            raise
        finally:
            errors = []
            try:
                button(False)
            except Exception as error:
                errors.append(f"Release mouse: {error}")
            for key, value in original.items():
                try:
                    path = settings_path + key
                    desktop(f"dconf write {path} {shlex.quote(value)}" if value else f"dconf reset {path}")
                except Exception as error:
                    errors.append(str(error))
            try:
                if original and user_values() != original:
                    raise TestFailure("Panel auto-hide preferences were not restored")
            except Exception as error:
                errors.append(str(error))
            try:
                console.run(f"touch {remote}.stop")
                result = console.run(f"cat {remote}.json", check=False)
                (artifacts / "panel-autohide-final.json").write_text(result.stdout)
            except Exception as error:
                errors.append(f"Stop observer: {error}")
            (artifacts / "panel-autohide-cleanup.json").write_text(json.dumps({
                "restored": original, "errors": errors,
            }, indent=2) + "\n")
            if errors and not failed:
                raise TestFailure(f"Panel auto-hide cleanup failed: {errors}")

    def _exercise_start_button_logo(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        """Prove Super opens ArcMenu and its rendered button is AnduinOS-branded."""

        event = self._run_shell_driver(
            vm,
            base,
            artifacts,
            mode="shell-start-button",
            validator=_validate_start_button_events,
        )
        assert vm.serial is not None
        asset = event["asset"]
        assert isinstance(asset, str)
        contract = vm.serial.run(
            _desktop_command(
                self.username,
                (
                    "bash",
                    "-lc",
                    "set -e; schema=org.gnome.shell.extensions.arcmenu; "
                    "schema_dir=/usr/share/gnome-shell/extensions/"
                    "arcmenu@arcmenu.com/schemas; "
                    "printf 'menu-button-icon=%s\\n' "
                    '"$(gsettings --schemadir "$schema_dir" get "$schema" '
                    'menu-button-icon)"; '
                    "printf 'menu-button-icon-size=%s\\n' "
                    '"$(gsettings --schemadir "$schema_dir" get "$schema" '
                    'menu-button-icon-size)"; '
                    f"sha256sum {shlex.quote(asset)}",
                ),
            ),
            timeout=30,
            check=False,
        )
        (artifacts / "start-button-contract.txt").write_text(
            contract.stdout + "\n", encoding="utf-8"
        )
        _validate_start_button_contract(contract.stdout, event)
        template = (
            artifacts
            / "guest-shell-evidence"
            / "shell-start-button"
            / "start-button-installed-logo.png"
        )
        if not template.is_file():
            raise TestFailure("The guest did not return its rendered Start logo template")
        frame = vm.screenshot("start-button-logo")
        bounds = event["bounds"]
        assert isinstance(bounds, list)
        assert_start_button_logo(
            frame,
            template,
            bounds,
            artifacts / "start-button-logo-analysis.json",
        )

    def _exercise_panel_pin(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        """Pin a fixture and prove the favorite survives a fresh Shell session."""

        assert vm.serial is not None
        before_session = self._graphical_session_id(vm, self.username)
        initial = self._run_shell_driver(
            vm,
            base,
            artifacts,
            mode="shell-panel-pin",
            validator=_validate_panel_pin_initial_events,
            text_inputs={
                "panel-pin-search-text": "AnduinOS Panel Acceptance Fixture"
            },
        )
        self.phase_callback(
            base.scenario.id,
            "shell-panel-taskbar",
            "Recreating GNOME Shell to verify the pinned launcher persists",
        )
        self._logout_graphical_user(vm, self.username)
        _login_gdm(vm, self.username, self.password, timeout=150)
        login = self._wait_for_graphical_identity(vm, self.username, timeout=150)
        _validate_graphical_login(login, self.username)
        after_session = self._graphical_session_id(vm, self.username)
        persisted = self._run_shell_driver(
            vm,
            base,
            artifacts,
            mode="shell-panel-pin-persisted",
            validator=_validate_panel_pin_persisted_events,
        )
        _validate_panel_pin_roundtrip(
            initial,
            persisted,
            before_session=before_session,
            after_session=after_session,
        )
        (artifacts / "panel-pin-session-roundtrip.txt").write_text(
            f"before-session={before_session}\nafter-session={after_session}\n",
            encoding="utf-8",
        )

    def _exercise_panel_remove(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        """Use the real localized taskbar menu to remove the pinned fixture."""

        self._run_shell_driver(
            vm,
            base,
            artifacts,
            mode="shell-panel-remove",
            validator=_validate_panel_remove_events,
        )

    def _exercise_appindicator_roundtrip(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        """Hide a real GTK window to SNI and restore it through GNOME Shell."""

        assert vm.serial is not None
        fixture = "/usr/local/lib/anduinos-acceptance-shell/indicator_fixture.py"
        launch = vm.serial.run(
            _desktop_command(
                self.username,
                (
                    "bash",
                    "-lc",
                    "systemctl --user stop anduinos-indicator-fixture.service "
                    ">/dev/null 2>&1 || true; "
                    "systemd-run --user --unit=anduinos-indicator-fixture "
                    "--collect --property=Type=exec "
                    "--setenv=HOME=\"$HOME\" "
                    "--setenv=XDG_RUNTIME_DIR=\"$XDG_RUNTIME_DIR\" "
                    "--setenv=DBUS_SESSION_BUS_ADDRESS=\"$DBUS_SESSION_BUS_ADDRESS\" "
                    "--setenv=WAYLAND_DISPLAY=\"$WAYLAND_DISPLAY\" "
                    "--setenv=DISPLAY=\"$DISPLAY\" --setenv=NO_AT_BRIDGE=0 "
                    "--setenv=GDK_DEBUG=no-portals "
                    f"python3 {fixture}",
                ),
            ),
            timeout=60,
            check=False,
        )
        (artifacts / "appindicator-launch.txt").write_text(
            launch.stdout + "\n", encoding="utf-8"
        )
        if launch.returncode != 0:
            raise TestFailure(
                "Could not launch the AppIndicator fixture:\n"
                + launch.stdout[-4000:]
            )
        active = vm.serial.run(
            _desktop_command(
                self.username,
                (
                    "systemctl",
                    "--user",
                    "is-active",
                    "anduinos-indicator-fixture.service",
                ),
            ),
            timeout=30,
            check=False,
        )
        if active.returncode != 0 or active.stdout.strip().splitlines()[-1:] != ["active"]:
            raise TestFailure(
                "The AppIndicator fixture exited before interaction:\n"
                + active.stdout[-4000:]
            )
        ready = vm.serial.run(
            _desktop_command(
                self.username,
                (
                    "bash",
                    "-lc",
                    "for attempt in $(seq 1 60); do "
                    "journalctl --user -u anduinos-indicator-fixture.service "
                    "--no-pager -o cat | grep -Fqx 'indicator-window=visible' "
                    "&& exit 0; "
                    "systemctl --user is-active --quiet "
                    "anduinos-indicator-fixture.service || break; "
                    "sleep 0.5; done; "
                    "journalctl --user -u anduinos-indicator-fixture.service "
                    "--no-pager -o cat; exit 1",
                ),
            ),
            timeout=45,
            check=False,
        )
        (artifacts / "appindicator-ready.txt").write_text(
            ready.stdout + "\n", encoding="utf-8"
        )
        if ready.returncode != 0:
            raise TestFailure(
                "The AppIndicator fixture did not create its baseline window:\n"
                + ready.stdout[-4000:]
            )
        self._run_shell_driver(
            vm,
            base,
            artifacts,
            mode="shell-appindicator-roundtrip",
            validator=_validate_appindicator_roundtrip_events,
        )

    def _exercise_desktop_shortcut(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        """Create, display, and launch a real DING desktop shortcut."""

        self._run_shell_driver(
            vm,
            base,
            artifacts,
            mode="shell-desktop-shortcut",
            validator=_validate_desktop_shortcut_events,
            text_inputs={
                "desktop-shortcut-search-text": (
                    "AnduinOS Panel Acceptance Fixture"
                ),
                # Match the desktop filename as well as its displayed label.
                # This ASCII token is unique even when the desktop locale is
                # translated.
                "desktop-shortcut-ding-search-text": "AcceptancePanelFixture",
            },
        )

    def _exercise_desktop_icons(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        """Prove the installed desktop exposes its localized default icons."""

        self._run_shell_driver(
            vm,
            base,
            artifacts,
            mode="shell-desktop-icons",
            validator=_validate_desktop_icon_events,
        )

    def _exercise_ptyxis_initial_size(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        """Reject an ignored or zero-sized Ptyxis default before launching it."""

        assert vm.serial is not None
        assert_release_contract(
            vm.serial,
            self.username,
            artifacts,
            "terminal.ptyxis-initial-size",
        )

    def _exercise_desktop_terminal(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        """Open and close the real terminal from DING's background menu."""

        self._run_shell_driver(
            vm,
            base,
            artifacts,
            mode="shell-desktop-terminal",
            validator=_validate_desktop_terminal_events,
        )

    def _detect_store_backend(self, vm: QemuVm, artifacts: Path) -> str:
        """Detect whether this image ships anduinos-app-center or legacy gnome-software."""

        assert vm.serial is not None
        probe = vm.serial.run(
            "set -euo pipefail\n"
            "has_ac=no\n"
            "has_gs=no\n"
            "if dpkg-query -W -f='${db:Status-Abbrev}\\n' anduinos-app-center 2>/dev/null | grep -Eq '^(ii|hi)$'; then has_ac=yes; fi\n"
            "if dpkg-query -W -f='${db:Status-Abbrev}\\n' gnome-software 2>/dev/null | grep -Eq '^(ii|hi)$'; then has_gs=yes; fi\n"
            "printf 'has-app-center=%s\\nhas-gnome-software=%s\\n' \"$has_ac\" \"$has_gs\"\n"
            "if [ \"$has_ac\" = yes ]; then\n"
            "  printf 'store-backend=app-center\\n'\n"
            "elif [ \"$has_gs\" = yes ]; then\n"
            "  printf 'store-backend=gnome-software\\n'\n"
            "else\n"
            "  printf 'store-backend=none\\n'\n"
            "  exit 1\n"
            "fi",
            timeout=30,
        )
        (artifacts / "store-search-backend.txt").write_text(
            probe.stdout + "\n", encoding="utf-8"
        )
        if "store-backend=app-center" in probe.stdout:
            return "app-center"
        if "store-backend=gnome-software" in probe.stdout:
            return "gnome-software"
        raise TestFailure(
            "Neither anduinos-app-center nor gnome-software is installed:\n"
            + probe.stdout[-2000:]
        )

    def _exercise_store_search(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        """Exercise offline store search (App Center boxes->GNOME Boxes, or 2.0/2.1 gnome-software Inkscape)."""

        assert vm.qmp is not None and vm.serial is not None
        vm.qmp.set_link("nic0", up=False)
        network = vm.serial.run(
            "set -euo pipefail\n"
            "interfaces=()\n"
            "for path in /sys/class/net/*; do\n"
            "  iface=${path##*/}\n"
            "  test \"$iface\" = lo && continue\n"
            "  interfaces+=(\"$iface\")\n"
            "done\n"
            "test \"${#interfaces[@]}\" -eq 1\n"
            "iface=${interfaces[0]}\n"
            "for _ in $(seq 1 30); do\n"
            "  carrier=$(cat \"/sys/class/net/$iface/carrier\" 2>/dev/null || echo 0)\n"
            "  state=$(cat \"/sys/class/net/$iface/operstate\")\n"
            "  test \"$carrier\" = 0 && test \"$state\" != up && break\n"
            "  sleep 1\n"
            "done\n"
            "test \"$carrier\" = 0\n"
            "test \"$state\" != up\n"
            "printf 'qmp-link=nic0-down\\ninterface=%s\\ncarrier=%s\\noperstate=%s\\n' "
            "\"$iface\" \"$carrier\" \"$state\"",
            timeout=45,
        )
        (artifacts / "store-search-network-isolation.txt").write_text(
            network.stdout + "\n",
            encoding="utf-8",
        )

        backend = self._detect_store_backend(vm, artifacts)
        if backend == "app-center":
            dbus_check = vm.serial.run(
                _desktop_command(
                    self.username,
                    (
                        "bash",
                        "-lc",
                        "set -euo pipefail; "
                        "ids=$(timeout 30 gdbus call --session "
                        "--dest com.anduinos.AppCenter.SearchProvider "
                        "--object-path /com/anduinos/AppCenter/SearchProvider "
                        "--method org.gnome.Shell.SearchProvider2.GetInitialResultSet "
                        "\"['boxes']\"); "
                        "printf 'dbus-ids=%s\\n' \"$ids\"; "
                        "printf '%s\\n' \"$ids\" | grep -Fq 'org.gnome.Boxes'; "
                        "metas=$(timeout 30 gdbus call --session "
                        "--dest com.anduinos.AppCenter.SearchProvider "
                        "--object-path /com/anduinos/AppCenter/SearchProvider "
                        "--method org.gnome.Shell.SearchProvider2.GetResultMetas "
                        "\"['org.gnome.Boxes']\"); "
                        "printf 'dbus-metas=%s\\n' \"$metas\"; "
                        "printf '%s\\n' \"$metas\" | grep -Fq 'GNOME Boxes'; "
                        "printf 'app-center-dbus-search=passed\\n'",
                    ),
                ),
                timeout=60,
                check=False,
            )
            (artifacts / "app-center-dbus-search.txt").write_text(
                dbus_check.stdout + "\n", encoding="utf-8"
            )
            if (
                dbus_check.returncode != 0
                or "app-center-dbus-search=passed" not in dbus_check.stdout
            ):
                raise TestFailure(
                    "App Center SearchProvider2 offline D-Bus query for 'boxes' did not return GNOME Boxes:\n"
                    + dbus_check.stdout[-4000:]
                )
            self._run_shell_driver(
                vm,
                base,
                artifacts,
                mode="shell-store-search",
                validator=lambda output: _validate_store_search_events(
                    output,
                    "GNOME Boxes",
                    query="boxes",
                    expected_store="app-center",
                ),
                expected="GNOME Boxes",
                query="boxes",
                text_inputs={"store-search-text": "boxes"},
            )
            return

        self._run_shell_driver(
            vm,
            base,
            artifacts,
            mode="shell-store-search",
            validator=lambda output: _validate_store_search_events(
                output,
                "Inkscape",
                expected_store="gnome-software",
            ),
            expected="Inkscape",
            text_inputs={"store-search-text": "Inkscape"},
        )
    def _graphical_session_id(self, vm: QemuVm, user: str) -> str:
        assert vm.serial is not None
        session = vm.serial.run(
            f"loginctl show-user {shlex.quote(user)} -p Display --value",
            timeout=30,
        ).stdout.strip()
        if not session or not re.fullmatch(r"[A-Za-z0-9_.-]+", session):
            # Display can remain empty after a real GDM relogin even though
            # the seat's active Wayland session already exists. Identify that
            # session by its properties; never substitute the user manager.
            deadline = time.monotonic() + 30
            evidence = ""
            while time.monotonic() < deadline:
                result = vm.serial.run(
                    "set -euo pipefail\n"
                    f"for sid in $(loginctl show-user {shlex.quote(user)} -p Sessions --value); do\n"
                    "  printf 'Session=%s\\n' \"$sid\"\n"
                    "  loginctl show-session \"$sid\" -p Name -p Class -p Type "
                    "-p Active -p Remote -p Seat\n"
                    "  printf '\\n'\n"
                    "done", timeout=30,
                )
                evidence = result.stdout
                candidates = []
                for block in evidence.strip().split("\n\n"):
                    values = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
                    if (values.get("Name") == user
                            and values.get("Class") == "user"
                            and values.get("Type") in {"wayland", "x11"}
                            and values.get("Active") == "yes"
                            and values.get("Remote") == "no"
                            and values.get("Seat")):
                        candidates.append(values.get("Session", ""))
                if len(candidates) == 1 and re.fullmatch(r"[A-Za-z0-9_.-]+", candidates[0]):
                    return candidates[0]
                if len(candidates) > 1:
                    raise TestFailure(f"Ambiguous graphical sessions for {user!r}: {evidence}")
                time.sleep(0.5)
            raise TestFailure(f"Could not identify the graphical session for {user!r}: {evidence}")
        return session

    def _install_shell_fixture(
        self,
        vm: QemuVm,
        *,
        shortcut_fixture: bool,
        panel_fixture: bool,
        indicator_fixture: bool,
    ) -> None:
        """Install only the overlay-local identities needed before Shell starts."""

        assert vm.serial is not None
        fixture = "/usr/local/lib/anduinos-acceptance-shell"
        vm.serial.run(f"install -d -m 0755 {fixture}")
        self.driver.upload(vm.serial, fixture)
        contracts = [f"test -x {shlex.quote(fixture + '/atspi_driver.py')}"]
        if shortcut_fixture:
            vm.serial.upload(
                self.shell_fixture,
                f"{fixture}/shell_fixture.py",
                0o755,
            )
            desktop = (
                "/usr/share/applications/"
                "com.anduinos.AcceptanceShellFixture.desktop"
            )
            vm.serial.upload(self.shell_desktop_fixture, desktop, 0o644)
            contracts.extend(
                (
                    f"test -x {shlex.quote(fixture + '/shell_fixture.py')}",
                    f"test -s {shlex.quote(desktop)}",
                    f"grep -Fx 'Icon=utilities-terminal' {shlex.quote(desktop)}",
                )
            )
        if panel_fixture:
            vm.serial.upload(
                self.panel_fixture,
                f"{fixture}/panel_fixture.py",
                0o755,
            )
            panel_desktop = (
                "/usr/share/applications/"
                "com.anduinos.AcceptancePanelFixture.desktop"
            )
            vm.serial.upload(self.panel_desktop_fixture, panel_desktop, 0o644)
            contracts.extend(
                (
                    f"test -x {shlex.quote(fixture + '/panel_fixture.py')}",
                    f"test -s {shlex.quote(panel_desktop)}",
                    f"grep -Fx 'Icon=utilities-terminal' {shlex.quote(panel_desktop)}",
                )
            )
        if indicator_fixture:
            vm.serial.upload(
                self.indicator_fixture,
                f"{fixture}/indicator_fixture.py",
                0o755,
            )
            contracts.append(
                f"test -x {shlex.quote(fixture + '/indicator_fixture.py')}"
            )
        contract_script = "; ".join(contracts)
        contract = vm.serial.run(
            "set -e; "
            f"{contract_script}; "
            "if command -v update-desktop-database >/dev/null; then "
            "update-desktop-database /usr/share/applications; fi; "
            f"touch {shlex.quote(fixture + '/.prepared')}; "
            "printf 'shell-fixture-desktop=ready\\n'",
            timeout=60,
            check=False,
        )
        if contract.returncode != 0 or "shell-fixture-desktop=ready" not in contract.stdout:
            raise TestFailure(
                "The Shell fixture has no valid desktop application identity:\n"
                + contract.stdout[-4000:]
            )

    def _prepare_shell_fixture(self, vm: QemuVm, *, launch_windows: bool) -> str:
        """Verify the pre-session fixture and optionally launch both windows."""

        assert vm.serial is not None
        remote = "/run/anduinos-feature-shell"
        fixture = "/usr/local/lib/anduinos-acceptance-shell"
        shortcut_contract = ""
        if launch_windows:
            shortcut_contract = (
                f"test -x {shlex.quote(fixture + '/shell_fixture.py')}; "
                f"ln -sfn {shlex.quote(fixture + '/shell_fixture.py')} "
                f"{shlex.quote(remote + '/shell_fixture.py')}; "
            )
        prepared = vm.serial.run(
            "set -e; "
            f"test -f {shlex.quote(fixture + '/.prepared')}; "
            f"test -x {shlex.quote(fixture + '/atspi_driver.py')}; "
            f"install -d -m 0777 {shlex.quote(remote + '/evidence')}; "
            f"ln -sfn {shlex.quote(fixture + '/atspi_driver.py')} "
            f"{shlex.quote(remote + '/atspi_driver.py')}; "
            f"{shortcut_contract}"
            "printf 'shell-fixture=prepared\\n'",
            timeout=30,
            check=False,
        )
        if prepared.returncode != 0 or "shell-fixture=prepared" not in prepared.stdout:
            raise TestFailure(
                "The pre-session Shell fixture is unavailable:\n"
                + prepared.stdout[-4000:]
            )
        if not launch_windows:
            return remote
        unit = "anduinos-shell-fixture.service"
        launch = _desktop_command(
            self.username,
            (
                "bash",
                "-lc",
                "systemctl --user stop anduinos-shell-fixture.service "
                ">/dev/null 2>&1 || true; "
                "systemd-run --user --unit=anduinos-shell-fixture "
                "--collect --property=Type=exec "
                "--setenv=HOME=\"$HOME\" "
                "--setenv=XDG_RUNTIME_DIR=\"$XDG_RUNTIME_DIR\" "
                "--setenv=DBUS_SESSION_BUS_ADDRESS=\"$DBUS_SESSION_BUS_ADDRESS\" "
                "--setenv=WAYLAND_DISPLAY=\"$WAYLAND_DISPLAY\" "
                "--setenv=DISPLAY=\"$DISPLAY\" --setenv=NO_AT_BRIDGE=0 "
                f"python3 {remote}/shell_fixture.py",
            ),
        )
        result = vm.serial.run(launch, timeout=60, check=False)
        if result.returncode != 0:
            raise TestFailure(
                "Could not launch the two-window Shell fixture:\n"
                + result.stdout[-4000:]
            )
        status = vm.serial.run(
            _desktop_command(
                self.username,
                ("systemctl", "--user", "is-active", unit),
            ),
            timeout=30,
            check=False,
        )
        if status.returncode != 0 or status.stdout.strip().splitlines()[-1:] != ["active"]:
            raise TestFailure(
                "The two-window Shell fixture exited before shortcut testing:\n"
                + status.stdout[-4000:]
            )
        return remote

    def _run_shell_driver(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
        *,
        mode: str,
        validator: Callable[[str], object],
        text_inputs: dict[str, str] | None = None,
        expected: str = "",
        query: str = "",
        secret_texts: dict[str, str] | None = None,
        screenshot_validator: Callable[[Path, object], None] | None = None,
        timeout: int = 240,
    ) -> object:
        """Run one semantic Shell probe with QMP input and scoped logs."""

        assert vm.serial is not None
        remote = self._prepare_shell_fixture(vm, launch_windows=False)
        if mode == "localization-zh-cn":
            # This is the first probe after manual login. Establish Sharing
            # readiness before attributing subsequent logs to UI interaction,
            # just as the Software search probes do. Do not whitelist faults
            # or restart the service to obtain a healthy baseline.
            self._stabilize_sharing_service(vm, artifacts)
        if mode in _LOCAL_SEARCH_DRIVER_MODES:
            self._assert_local_search_provider_isolation(vm, artifacts, mode)
        elif mode in _SOFTWARE_SEARCH_DRIVER_MODES:
            self._stabilize_sharing_service(vm, artifacts)
            preflight_cursors = self._journal_cursors(vm)
            self._stabilize_shell_search_provider(vm, artifacts)
            self._assert_scoped_journal(
                vm,
                base,
                preflight_cursors,
                artifacts,
                scope="shell-search-provider-preflight",
            )
        cursors = self._journal_cursors(vm)
        driver_args: tuple[str, ...] = (
            "python3",
            f"{remote}/atspi_driver.py",
            mode,
            "--evidence",
            f"{remote}/evidence/{mode}",
            "--expected",
            expected,
        )
        if query:
            driver_args += ("--query", query)
        command = _desktop_command(
            self.username,
            driver_args,
        )
        result = _run_with_qmp_key_requests(
            vm,
            command,
            timeout=timeout,
            text_inputs=text_inputs,
            secret_texts=secret_texts,
            request_trace=artifacts / f"{mode}-qmp-requests.jsonl",
        )
        (artifacts / f"{mode}-events.jsonl").write_text(
            result.stdout + "\n", encoding="utf-8"
        )
        _retrieve_tree(vm.serial, remote, artifacts / "guest-shell-evidence")
        if result.returncode != 0:
            if mode in _SOFTWARE_SEARCH_DRIVER_MODES:
                self._collect_geoclue_diagnostics(vm, artifacts, prefix=mode)
                (artifacts / f"{mode}-failure-attribution.json").write_text(
                    json.dumps(
                        {
                            "scope": mode,
                            "functional_status": "failed",
                            "journal_status": "not-evaluated",
                            "attribution": "search-functional-failure",
                            "detail": f"GNOME Shell probe {mode!r} exited {result.returncode}",
                            "geoclue_diagnostics_artifact": f"{mode}-geoclue-diagnostics.json",
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                    + "\n",
                    encoding="utf-8",
                )
            raise TestFailure(
                f"GNOME Shell probe {mode!r} failed:\n" + result.stdout[-8000:]
            )
        try:
            validated = validator(result.stdout)
            frame = vm.screenshot(mode)
            if screenshot_validator is not None:
                screenshot_validator(frame, validated)
        except TestFailure as error:
            if mode in _SOFTWARE_SEARCH_DRIVER_MODES:
                self._collect_geoclue_diagnostics(vm, artifacts, prefix=mode)
                (artifacts / f"{mode}-failure-attribution.json").write_text(
                    json.dumps(
                        {
                            "scope": mode,
                            "functional_status": "failed",
                            "journal_status": "not-evaluated",
                            "attribution": "search-functional-failure",
                            "detail": str(error),
                            "geoclue_diagnostics_artifact": f"{mode}-geoclue-diagnostics.json",
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                    + "\n",
                    encoding="utf-8",
                )
            raise
        self._assert_scoped_journal(
            vm,
            base,
            cursors,
            artifacts,
            scope=mode,
            functional_passed=True,
        )
        if mode in _SOFTWARE_SEARCH_DRIVER_MODES:
            geoclue_diag = self._collect_geoclue_diagnostics(
                vm, artifacts, prefix=mode
            )
            unit_info = (
                geoclue_diag.get("unit")
                if isinstance(geoclue_diag, dict)
                and isinstance(geoclue_diag.get("unit"), dict)
                else {}
            )
            (artifacts / f"{mode}-failure-attribution.json").write_text(
                json.dumps(
                    {
                        "scope": mode,
                        "functional_status": "passed",
                        "journal_status": "passed",
                        "attribution": "passed",
                        "geoclue_active_state": unit_info.get("ActiveState"),
                        "geoclue_sub_state": unit_info.get("SubState"),
                        "geoclue_startup_duration_ms": (
                            geoclue_diag.get("startup_duration_ms")
                            if isinstance(geoclue_diag, dict)
                            else None
                        ),
                        "geoclue_diagnostics_artifact": f"{mode}-geoclue-diagnostics.json",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        if mode in _LOCAL_SEARCH_DRIVER_MODES:
            self._assert_local_search_provider_remained_isolated(
                vm,
                artifacts,
                mode,
            )
        return validated

    def _configure_local_search_provider_isolation(
        self,
        vm: QemuVm,
        artifacts: Path,
    ) -> None:
        """Disable Software search before login in one disposable overlay.

        ArcMenu's local application tests and GNOME Software's remote search
        tests have different owners and different failure contracts. Writing
        this setting before login prevents Shell from D-Bus-activating the
        Software provider while it constructs the local-search model. The
        overlay is discarded after the suite, so no installed user policy is
        changed and the dedicated store suites still exercise the real
        provider with fatal journal checking enabled.
        """

        assert vm.serial is not None
        user = shlex.quote(self.username)
        script = f"""
set -euo pipefail
user={user}
home=$(getent passwd "$user" | cut -d: -f6)
test -n "$home"
providers=()
for provider_file in \
    /usr/share/gnome-shell/search-providers/org.gnome.Software-search-provider.ini \
    /usr/share/gnome-shell/search-providers/com.anduinos.AppCenter.search-provider.ini; do
    if [ -r "$provider_file" ]; then
        declared=$(sed -n 's/^DesktopId=//p' "$provider_file")
        test -n "$declared"
        providers+=("$declared")
    fi
done
test "${{#providers[@]}}" -ge 1
# Use the installed user bus (dbus-daemon or dbus-broker) before login.
uid=$(id -u "$user")
systemctl start "user@$uid.service"
runuser -u "$user" -- env HOME="$home" \
    XDG_RUNTIME_DIR="/run/user/$uid" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" \
    python3 - "${{providers[@]}}" <<'PY'
import sys

from gi.repository import Gio

providers = sys.argv[1:]
settings = Gio.Settings.new("org.gnome.desktop.search-providers")
disabled = list(settings.get_strv("disabled"))
changed = False
for provider in providers:
    if provider not in disabled:
        disabled.append(provider)
        changed = True
if changed and not settings.set_strv("disabled", disabled):
    raise SystemExit("could not update the disabled search-provider list")
Gio.Settings.sync()
for provider in providers:
    print(f"provider={{provider}}")
print(f"configured={{settings.get_value('disabled').print_(True)}}")
PY
""".strip()
        result = vm.serial.run(script, timeout=60, check=False)
        (artifacts / "local-search-provider-isolation-before-login.txt").write_text(
            result.stdout + "\n", encoding="utf-8"
        )
        _validate_local_search_provider_isolation_configuration(
            result.stdout,
            result.returncode,
        )

    def _assert_local_search_provider_isolation(
        self,
        vm: QemuVm,
        artifacts: Path,
        scope: str,
    ) -> None:
        """Temporarily mask Software in a disposable local-search session."""

        assert vm.serial is not None
        script = """
set -euo pipefail
configured=$(gsettings get org.gnome.desktop.search-providers disabled)
if [ -r /usr/share/gnome-shell/search-providers/org.gnome.Software-search-provider.ini ]; then
    unit=gnome-software.service
    provider=org.gnome.Software.desktop
    before_state=$(systemctl --user is-active "$unit" 2>/dev/null || true)
    before_restarts=$(systemctl --user show "$unit" -p NRestarts --value 2>/dev/null || printf 0)
    systemctl --user mask --runtime --now "$unit"
    after_load=$(systemctl --user show "$unit" -p LoadState --value)
    after_state=$(systemctl --user is-active "$unit" 2>/dev/null || true)
    after_pid=$(systemctl --user show "$unit" -p MainPID --value 2>/dev/null || printf 0)
    printf 'provider=%s\nconfigured=%s\n' "$provider" "$configured"
    printf 'before_state=%s before_restarts=%s\n' \
        "$before_state" "$before_restarts"
    printf 'after_load=%s after_state=%s after_pid=%s\n' \
        "$after_load" "$after_state" "$after_pid"
else
    provider=com.anduinos.AppCenter.desktop
    pkill -f '/usr/libexec/anduinos-app-center/search-provider' 2>/dev/null || true
    after_pid=$(pgrep -f '/usr/libexec/anduinos-app-center/search-provider' | head -n1 || printf 0)
    printf 'store_backend=app-center\nprovider=%s\nconfigured=%s\nafter_pid=%s\n' \
        "$provider" "$configured" "${after_pid:-0}"
fi
""".strip()
        result = vm.serial.run(
            _desktop_command(self.username, ("bash", "-lc", script)),
            timeout=60,
            check=False,
        )
        (artifacts / f"{scope}-software-search-isolation.txt").write_text(
            result.stdout + "\n", encoding="utf-8"
        )
        _validate_local_search_provider_runtime_isolation(
            result.stdout,
            result.returncode,
        )

    def _assert_local_search_provider_remained_isolated(
        self,
        vm: QemuVm,
        artifacts: Path,
        scope: str,
    ) -> None:
        """Prove the local ArcMenu action did not activate Software."""

        assert vm.serial is not None
        script = """
set -euo pipefail
configured=$(gsettings get org.gnome.desktop.search-providers disabled)
if [ -r /usr/share/gnome-shell/search-providers/org.gnome.Software-search-provider.ini ]; then
    unit=gnome-software.service
    provider=org.gnome.Software.desktop
    load=$(systemctl --user show "$unit" -p LoadState --value)
    state=$(systemctl --user is-active "$unit" 2>/dev/null || true)
    pid=$(systemctl --user show "$unit" -p MainPID --value 2>/dev/null || printf 0)
    printf 'provider=%s\nconfigured=%s\n' "$provider" "$configured"
    printf 'load=%s state=%s pid=%s\n' "$load" "$state" "$pid"
else
    provider=com.anduinos.AppCenter.desktop
    pid=$(pgrep -f '/usr/libexec/anduinos-app-center/search-provider' | head -n1 || printf 0)
    printf 'store_backend=app-center\nprovider=%s\nconfigured=%s\npid=%s\n' \
        "$provider" "$configured" "${pid:-0}"
fi
""".strip()
        result = vm.serial.run(
            _desktop_command(self.username, ("bash", "-lc", script)),
            timeout=30,
            check=False,
        )
        (artifacts / f"{scope}-software-search-isolation-after.txt").write_text(
            result.stdout + "\n", encoding="utf-8"
        )
        _validate_local_search_provider_post_action_isolation(
            result.stdout,
            result.returncode,
        )

    def _stabilize_shell_search_provider(
        self,
        vm: QemuVm,
        artifacts: Path,
    ) -> None:
        """Prove the Software search provider is healthy before action cursors.

        GNOME starts its Software search provider as part of the desktop
        session, while feature probes begin as soon as AT-SPI is ready.  A
        provider process which was born before the action cursor can still
        finish initialization after that cursor, which would falsely attribute
        a login-time fault to the panel gesture.  Warm the real SearchProvider2
        endpoint once and require an unchanged live process with a zero restart
        counter for 15 seconds before opening the action cursor.

        A retry is deliberately forbidden.  A SIGSEGV followed by systemd's
        automatic restart is a product failure, not a successful warm-up.  The
        transcript also records the exact GNOME Software and PackageKit binary
        versions so a crash can be tied to the shipped implementation.
        """

        assert vm.serial is not None
        script = """
set -uo pipefail
if dpkg-query -W -f='${db:Status-Abbrev}\n' anduinos-app-center 2>/dev/null | grep -Eq '^(ii|hi)$'; then
    ac_ver=$(dpkg-query -W -f='${Version}' anduinos-app-center 2>/dev/null || true)
    printf 'store_backend=app-center\npackage=anduinos-app-center version=%s\n' "${ac_ver:-missing}"
    ids=$(timeout 60 gdbus call --session \
        --dest com.anduinos.AppCenter.SearchProvider \
        --object-path /com/anduinos/AppCenter/SearchProvider \
        --method org.gnome.Shell.SearchProvider2.GetInitialResultSet \
        "['boxes']" 2>&1) || { printf 'search-provider=query-failed\n%s\n' "$ids"; exit 1; }
    printf 'boxes-ids=%s\n' "$ids"
    if ! printf '%s\n' "$ids" | grep -Fq 'org.gnome.Boxes'; then
        printf 'search-provider=missing-boxes\n'
        exit 1
    fi
    metas=$(timeout 60 gdbus call --session \
        --dest com.anduinos.AppCenter.SearchProvider \
        --object-path /com/anduinos/AppCenter/SearchProvider \
        --method org.gnome.Shell.SearchProvider2.GetResultMetas \
        "['org.gnome.Boxes']" 2>&1) || { printf 'search-provider=metas-failed\n%s\n' "$metas"; exit 1; }
    printf 'boxes-metas=%s\n' "$metas"
    if ! printf '%s\n' "$metas" | grep -Fq 'GNOME Boxes'; then
        printf 'search-provider=missing-boxes-meta\n'
        exit 1
    fi
    printf 'boxes-hit=org.gnome.Boxes\nboxes-name=GNOME Boxes\nsearch-provider=ready\n'
    exit 0
fi
unit=gnome-software.service
for package in gnome-software gnome-software-plugin-deb packagekit libpackagekit-glib2-18; do
    version=$(dpkg-query -W -f='${Version}' "$package" 2>/dev/null || true)
    printf 'package=%s version=%s\n' "$package" "${version:-missing}"
done
before_pid=$(systemctl --user show "$unit" -p MainPID --value 2>/dev/null || printf 0)
before_restarts=$(systemctl --user show "$unit" -p NRestarts --value 2>/dev/null || printf 0)
before_active=$(systemctl --user is-active "$unit" 2>/dev/null || true)
printf 'before_pid=%s before_restarts=%s before_active=%s\n' \
    "$before_pid" "$before_restarts" "$before_active"
if test "$before_restarts" != 0; then
    printf '%s\n' 'search-provider=crashed-before-preflight'
    exit 1
fi
if ! timeout 60 gdbus call --session \
    --dest org.gnome.Software \
    --object-path /org/gnome/Software/SearchProvider \
    --method org.gnome.Shell.SearchProvider2.GetInitialResultSet \
    "['anduinos-acceptance-preflight']"; then
    printf '%s\n' 'search-provider=query-failed'
    exit 1
fi
sleep 15
after_pid=$(systemctl --user show "$unit" -p MainPID --value 2>/dev/null || printf 0)
after_restarts=$(systemctl --user show "$unit" -p NRestarts --value 2>/dev/null || printf 0)
after_active=$(systemctl --user is-active "$unit" 2>/dev/null || true)
printf 'after_pid=%s after_restarts=%s after_active=%s\n' \
    "$after_pid" "$after_restarts" "$after_active"
if test "$after_active" = active \
    && test "$after_pid" != 0 \
    && test "$after_restarts" = 0 \
    && { test "$before_pid" = 0 || test "$before_pid" = "$after_pid"; }; then
    printf 'search-provider=ready pid=%s restarts=%s\n' \
        "$after_pid" "$after_restarts"
    exit 0
fi
printf '%s\n' 'search-provider=unstable'
exit 1
""".strip()
        result = vm.serial.run(
            _desktop_command(self.username, ("bash", "-lc", script)),
            timeout=240,
            check=False,
        )
        (artifacts / "shell-search-provider-preflight.txt").write_text(
            result.stdout + "\n",
            encoding="utf-8",
        )
        _validate_search_provider_preflight(result.stdout, result.returncode)

    def _stabilize_sharing_service(self, vm: QemuVm, artifacts: Path) -> None:
        """Finish login-time Sharing startup before search-action log cursors."""

        assert vm.serial is not None
        script = """
set -uo pipefail
unit=org.gnome.SettingsDaemon.Sharing.service
before_pid=$(systemctl --user show "$unit" -p MainPID --value 2>/dev/null || printf 0)
before_restarts=$(systemctl --user show "$unit" -p NRestarts --value 2>/dev/null || printf 0)
before_active=$(systemctl --user is-active "$unit" 2>/dev/null || true)
printf 'before_pid=%s before_restarts=%s before_active=%s\n' \
    "$before_pid" "$before_restarts" "$before_active"
if test "$before_active" != active || test "$before_pid" = 0 \
    || test "$before_restarts" != 0; then
    printf '%s\n' 'sharing-service=unhealthy-before-preflight'
    exit 1
fi
if ! timeout 10 gdbus call --session \
    --dest org.gnome.SettingsDaemon.Sharing \
    --object-path /org/gnome/SettingsDaemon/Sharing \
    --method org.freedesktop.DBus.Peer.Ping; then
    printf '%s\n' 'sharing-dbus=unavailable'
    exit 1
fi
printf '%s\n' 'sharing-dbus=ready'
sleep 2
after_pid=$(systemctl --user show "$unit" -p MainPID --value 2>/dev/null || printf 0)
after_restarts=$(systemctl --user show "$unit" -p NRestarts --value 2>/dev/null || printf 0)
after_active=$(systemctl --user is-active "$unit" 2>/dev/null || true)
printf 'after_pid=%s after_restarts=%s after_active=%s\n' \
    "$after_pid" "$after_restarts" "$after_active"
test "$after_active" = active \
    && test "$after_pid" != 0 \
    && test "$before_pid" = "$after_pid" \
    && test "$after_restarts" = 0
""".strip()
        result = vm.serial.run(
            _desktop_command(self.username, ("bash", "-lc", script)),
            timeout=30,
            check=False,
        )
        (artifacts / "sharing-service-preflight.txt").write_text(
            result.stdout + "\n", encoding="utf-8"
        )
        _validate_sharing_service_preflight(result.stdout, result.returncode)

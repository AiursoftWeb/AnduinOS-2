"""GTK, Qt, Firefox, and shell theme synchronization behavior."""

from .context import *  # noqa: F403


class ThemeChecks:
    def _unlock_pam_cursor(self, vm: QemuVm) -> str | None:
        assert vm.serial is not None
        result = vm.serial.run(
            "journalctl -b -n 0 --show-cursor --no-pager | sed -n 's/^-- cursor: //p'",
            timeout=30,
            check=False,
        )
        lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        return lines[-1] if result.returncode == 0 and lines else None

    def _query_unlock_pam_journal(
        self,
        vm: QemuVm,
        *,
        pam_cursor: str | None,
    ) -> str:
        assert vm.serial is not None
        cursor_arg = (
            f" --after-cursor={shlex.quote(pam_cursor)}"
            if pam_cursor
            else ""
        )
        result = vm.serial.run(
            f"journalctl -b{cursor_arg} --no-pager -o short-monotonic | "
            "grep -Ei 'gdm-password|pam_unix|gkr-pam|pam_authenticate|authentication failure' "
            "| tail -n 60 || true",
            timeout=30,
            check=False,
        )
        return result.stdout.strip()

    def _collect_unlock_diagnostics(
        self,
        vm: QemuVm,
        *,
        pam_cursor: str | None,
        secret: str,
    ) -> dict[str, object]:
        """Collect password-free session, screensaver, and scoped PAM diagnostics."""
        assert vm.serial is not None
        user = shlex.quote(self.username)
        session_result = vm.serial.run(
            "set -u\n"
            f"for sid in $(loginctl show-user {user} -p Sessions --value 2>/dev/null || true); do\n"
            "  printf 'Session=%s\\n' \"$sid\"\n"
            "  loginctl show-session \"$sid\" -p Name -p Class -p Type -p Active "
            "-p LockedHint -p State --no-pager 2>/dev/null || true\n"
            "  printf '\\n'\n"
            "done",
            timeout=30,
            check=False,
        )
        screensaver_result = vm.serial.run(
            _desktop_command(
                self.username,
                (
                    "bash",
                    "-c",
                    "gdbus call --session --dest org.gnome.ScreenSaver "
                    "--object-path /org/gnome/ScreenSaver "
                    "--method org.gnome.ScreenSaver.GetActive 2>&1 || true",
                ),
            ),
            timeout=30,
            check=False,
        )
        pam_text = self._query_unlock_pam_journal(vm, pam_cursor=pam_cursor)
        pam_lines = [line.strip() for line in pam_text.splitlines() if line.strip()]
        pam_failures = _unlock_pam_failure_lines(pam_text)
        raw_diag: dict[str, object] = {
            "loginctl_sessions": session_result.stdout.strip(),
            "screensaver_active": screensaver_result.stdout.strip(),
            "pam_cursor": pam_cursor,
            "pam_journal_lines": pam_lines,
            "pam_failure_lines": pam_failures,
        }
        return _sanitize_unlock_diagnostics(raw_diag, secret=secret)

    def _write_unlock_diagnostics(
        self,
        path: Path,
        payload: dict[str, object],
        *,
        secret: str,
    ) -> dict[str, object]:
        sanitized = _sanitize_unlock_diagnostics(payload, secret=secret)
        rendered = json.dumps(sanitized, ensure_ascii=False, indent=2) + "\n"
        if secret and secret in rendered:
            raise TestFailure("Lockscreen diagnostics unexpectedly contained a secret")
        path.write_text(rendered, encoding="utf-8")
        return sanitized

    def _perform_lock_screen_unlock(
        self,
        vm: QemuVm,
        *,
        artifacts: Path,
        read_snapshot: Callable[[], dict[str, object] | None],
        observe: Callable[..., dict[str, object]],
        matches: Callable[[dict[str, object], bool, str, int], bool],
        variant: str,
        round_index: int,
        selected: str,
        pid: int,
        password: str,
        label_prefix: str = "unlock-theme",
        entry_ready_timeout: float = 20.0,
        input_delivery_timeout: float = 8.0,
        auth_timeout: float = 25.0,
        theme_restore_timeout: float = 20.0,
    ) -> dict[str, object]:
        """Deliver credentials to a verified ready lockscreen entry and decouple PAM vs theme failures."""
        assert vm.serial is not None and vm.qmp is not None
        console, qmp = vm.serial, vm.qmp
        round_label = f"{variant} round {round_index}"
        diag_path = artifacts / f"{label_prefix}-{variant}-r{round_index}-diagnostics.json"

        def wait_ready_stable(timeout: float) -> dict[str, object] | None:
            deadline = time.monotonic() + timeout
            consecutive = 0
            last_state: dict[str, object] | None = None
            while time.monotonic() < deadline:
                state = read_snapshot()
                if isinstance(state, dict):
                    last_state = state
                    if _unlock_password_entry_ready(state):
                        consecutive += 1
                        if consecutive >= 2:
                            return state
                    else:
                        consecutive = 0
                with console.capture_output():
                    time.sleep(0.2)
            return None if last_state is None else (last_state if consecutive >= 2 else None)

        # Open AuthPrompt cleanly without sending blind keys once the prompt is already visible.
        ready_state: dict[str, object] | None = None
        prompt_attempts = 0
        for attempt in range(1, 4):
            prompt_attempts = attempt
            current = read_snapshot()
            if isinstance(current, dict) and _unlock_password_entry_ready(current):
                ready_state = wait_ready_stable(4.0)
                if ready_state is not None:
                    break
            prompt_visible = isinstance(current, dict) and current.get("authPromptVisible") is True
            if not prompt_visible:
                if attempt > 1:
                    qmp.send_key("esc")
                    with console.capture_output():
                        time.sleep(0.4)
                qmp.send_key("ret")
            ready_state = wait_ready_stable(entry_ready_timeout / 2.0)
            if ready_state is not None:
                break

        if ready_state is None:
            latest = read_snapshot()
            guest_diag = self._collect_unlock_diagnostics(vm, pam_cursor=None, secret=password)
            self._write_unlock_diagnostics(
                diag_path,
                {
                    "variant": variant,
                    "round": round_index,
                    "expected_theme": selected,
                    "outcome": "password-entry-not-ready",
                    "prompt_attempts": prompt_attempts,
                    "expected_password_length": len(password),
                    "observed_password_length": (
                        latest.get("passwordLength") if isinstance(latest, dict) else None
                    ),
                    "final_snapshot": latest,
                    "guest": guest_diag,
                },
                secret=password,
            )
            raise TestFailure(
                f"[password-entry-not-ready] Lockscreen password entry never became "
                f"mapped, reactive, editable, and focused for {round_label}: {latest}"
            )

        # Ensure an empty entry before typing.
        if ready_state.get("passwordLength") not in (0, None):
            qmp.send_key("ctrl-a")
            qmp.send_key("backspace")
            observe(
                lambda state: _unlock_password_entry_ready(state)
                and state.get("passwordLength") == 0,
                f"{round_label} empty password input",
                timeout=8,
            )

        vm.screenshot(f"{label_prefix}-{variant}-r{round_index}-locked")

        pam_cursor = self._unlock_pam_cursor(vm)
        expected_length = len(password)
        observed_length: int | None = None
        input_delivered = False
        delivery_attempts = 0
        latest_after_type: dict[str, object] | None = ready_state

        for attempt in range(1, 3):
            delivery_attempts = attempt
            if attempt > 1:
                qmp.send_key("ctrl-a")
                qmp.send_key("backspace")
                observe(
                    lambda state: _unlock_password_entry_ready(state)
                    and state.get("passwordLength") == 0,
                    f"{round_label} cleared password input retry {attempt}",
                    timeout=8,
                )
            # Physical input goes only to the verified ready password entry;
            # the observer reads only its character count, never its text.
            qmp.type_text(password, interval=0.10)
            deadline = time.monotonic() + input_delivery_timeout
            while time.monotonic() < deadline:
                state = read_snapshot()
                if isinstance(state, dict):
                    latest_after_type = state
                    length = state.get("passwordLength")
                    if isinstance(length, int) and not isinstance(length, bool):
                        observed_length = length
                    if (
                        state.get("locked") is True
                        and observed_length == expected_length
                    ):
                        input_delivered = True
                        break
                with console.capture_output():
                    time.sleep(0.15)
            if input_delivered:
                break

        if not input_delivered:
            guest_diag = self._collect_unlock_diagnostics(
                vm, pam_cursor=pam_cursor, secret=password
            )
            self._write_unlock_diagnostics(
                diag_path,
                {
                    "variant": variant,
                    "round": round_index,
                    "expected_theme": selected,
                    "outcome": "password-input-not-delivered",
                    "prompt_attempts": prompt_attempts,
                    "delivery_attempts": delivery_attempts,
                    "expected_password_length": expected_length,
                    "observed_password_length": observed_length,
                    "input_delivered": False,
                    "final_snapshot": latest_after_type,
                    "guest": guest_diag,
                },
                secret=password,
            )
            _validate_unlock_outcome(
                variant=variant,
                round_index=round_index,
                expected_theme=selected,
                pid=pid,
                expected_password_length=expected_length,
                observed_password_length=observed_length,
                input_delivered=False,
                snapshot=latest_after_type,
                pam_failure_lines=guest_diag.get("pam_failure_lines", []),
            )

        pre_submit_auth_message, _ = _unlock_auth_error_message(latest_after_type)
        qmp.send_key("ret")

        # Phase A: observe authentication outcome separately from desktop theme restoration.
        auth_deadline = time.monotonic() + auth_timeout
        saw_verifying = False
        saw_message_cleared = pre_submit_auth_message is None
        auth_snapshot: dict[str, object] | None = latest_after_type
        observed_auth_message: str | None = None
        observed_auth_error = False
        observed_pam_failures: list[str] = []
        last_pam_poll = 0.0

        while time.monotonic() < auth_deadline:
            state = read_snapshot()
            if isinstance(state, dict):
                auth_snapshot = state
                if state.get("locked") is False:
                    break
                if state.get("verificationStatus") == 5:
                    saw_verifying = True
                message, is_error = _unlock_auth_error_message(state)
                if not message:
                    saw_message_cleared = True
                prompt_reset_after_submit = (
                    saw_verifying
                    and state.get("verificationStatus") == 1
                    and state.get("passwordLength") == 0
                )
                fresh_auth_message = bool(
                    message
                    and (
                        saw_message_cleared
                        or message != pre_submit_auth_message
                        or prompt_reset_after_submit
                    )
                )
                if fresh_auth_message:
                    observed_auth_message = message
                    observed_auth_error = observed_auth_error or is_error
                password_cleared = (
                    expected_length > 0
                    and state.get("passwordLength") == 0
                    and state.get("locked") is True
                )
                now = time.monotonic()
                if (observed_auth_error or prompt_reset_after_submit or password_cleared) and (
                    now - last_pam_poll >= 0.4
                ):
                    last_pam_poll = now
                    pam_text = self._query_unlock_pam_journal(vm, pam_cursor=pam_cursor)
                    observed_pam_failures = _unlock_pam_failure_lines(pam_text)
                    if observed_pam_failures or (
                        observed_auth_error
                        and (saw_verifying or saw_message_cleared)
                    ):
                        break
            with console.capture_output():
                time.sleep(0.2)

        if not isinstance(auth_snapshot, dict) or auth_snapshot.get("locked") is not False:
            guest_diag = self._collect_unlock_diagnostics(
                vm, pam_cursor=pam_cursor, secret=password
            )
            pam_failures = list(guest_diag.get("pam_failure_lines", [])) or observed_pam_failures
            category, detail = _classify_unlock_outcome(
                variant=variant,
                round_index=round_index,
                expected_theme=selected,
                pid=pid,
                expected_password_length=expected_length,
                observed_password_length=observed_length,
                input_delivered=True,
                snapshot=auth_snapshot,
                pam_failure_lines=pam_failures,
                auth_message=observed_auth_message,
                auth_message_is_error=observed_auth_error,
            )
            self._write_unlock_diagnostics(
                diag_path,
                {
                    "variant": variant,
                    "round": round_index,
                    "expected_theme": selected,
                    "outcome": category,
                    "detail": detail,
                    "prompt_attempts": prompt_attempts,
                    "delivery_attempts": delivery_attempts,
                    "expected_password_length": expected_length,
                    "observed_password_length": observed_length,
                    "input_delivered": True,
                    "saw_verifying": saw_verifying,
                    "auth_message": observed_auth_message,
                    "auth_message_is_error": observed_auth_error,
                    "final_snapshot": auth_snapshot,
                    "guest": guest_diag,
                },
                secret=password,
            )
            _validate_unlock_outcome(
                variant=variant,
                round_index=round_index,
                expected_theme=selected,
                pid=pid,
                expected_password_length=expected_length,
                observed_password_length=observed_length,
                input_delivered=True,
                snapshot=auth_snapshot,
                pam_failure_lines=pam_failures,
                auth_message=observed_auth_message,
                auth_message_is_error=observed_auth_error,
            )

        # Phase B: session is unlocked; verify desktop Fluent theme restoration.
        restore_deadline = time.monotonic() + theme_restore_timeout
        restored_snapshot: dict[str, object] | None = auth_snapshot
        theme_restored = False
        while time.monotonic() < restore_deadline:
            state = read_snapshot()
            if isinstance(state, dict):
                restored_snapshot = state
                if matches(state, False, selected, pid):
                    theme_restored = True
                    break
            with console.capture_output():
                time.sleep(0.2)

        guest_diag = self._collect_unlock_diagnostics(
            vm, pam_cursor=pam_cursor, secret=password
        )
        category, detail = _classify_unlock_outcome(
            variant=variant,
            round_index=round_index,
            expected_theme=selected,
            pid=pid,
            expected_password_length=expected_length,
            observed_password_length=observed_length,
            input_delivered=True,
            snapshot=restored_snapshot,
            pam_failure_lines=guest_diag.get("pam_failure_lines", []),
            auth_message=observed_auth_message,
            auth_message_is_error=observed_auth_error,
        )
        saved_diag = self._write_unlock_diagnostics(
            diag_path,
            {
                "variant": variant,
                "round": round_index,
                "expected_theme": selected,
                "outcome": category,
                "detail": detail,
                "prompt_attempts": prompt_attempts,
                "delivery_attempts": delivery_attempts,
                "expected_password_length": expected_length,
                "observed_password_length": observed_length,
                "input_delivered": True,
                "saw_verifying": saw_verifying,
                "theme_restored": theme_restored,
                "final_snapshot": restored_snapshot,
                "guest": guest_diag,
            },
            secret=password,
        )
        _validate_unlock_outcome(
            variant=variant,
            round_index=round_index,
            expected_theme=selected,
            pid=pid,
            expected_password_length=expected_length,
            observed_password_length=observed_length,
            input_delivered=True,
            snapshot=restored_snapshot,
            pam_failure_lines=guest_diag.get("pam_failure_lines", []),
            auth_message=observed_auth_message,
            auth_message_is_error=observed_auth_error,
        )
        vm.screenshot(f"{label_prefix}-{variant}-r{round_index}-restored")
        return saved_diag

    def _exercise_unlock_theme(
        self, vm: QemuVm, base: PromotedBase, artifacts: Path,
    ) -> None:
        """Observe default enablement and real Fluent ownership across repeated locking."""
        assert vm.serial is not None and vm.qmp is not None
        console = vm.serial
        remote = "/tmp/anduinos-unlock-theme"
        report_path, stop_path = remote + ".json", remote + ".stop"
        round_summaries: list[dict[str, object]] = []

        def desktop(command):
            return console.run(_desktop_command(self.username, ("bash", "-c", command)))

        def read_snapshot() -> dict[str, object] | None:
            result = console.run(f"cat {report_path}", check=False)
            try:
                report = json.loads(result.stdout.strip())
            except (TypeError, ValueError):
                return None
            if not isinstance(report, dict):
                return None
            sanitized_report = _sanitize_unlock_diagnostics(report, secret=self.password)
            (artifacts / "unlock-theme.json").write_text(
                json.dumps(sanitized_report, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            if report.get("error"):
                raise TestFailure(f"Unlock theme observer failed: {report['error']}")
            current = report.get("current")
            return current if isinstance(current, dict) else None

        def observe(predicate, label, timeout=30):
            deadline = time.monotonic() + timeout
            last = None
            while time.monotonic() < deadline:
                state = read_snapshot()
                if isinstance(state, dict):
                    last = state
                    if predicate(state):
                        return state
                with console.capture_output():
                    time.sleep(0.2)
            raise TestFailure(f"Unlock theme did not reach {label}: {last}")

        def matches(snapshot, locked, name, pid):
            try:
                _validate_unlock_theme(snapshot, locked=locked, theme=name, pid=pid)
                return True
            except TestFailure:
                return False

        try:
            console.run(f"test ! -e {report_path}; test ! -e {stop_path}")
            console.upload(self.framework_root / "fixtures/unlock_theme.mjs", remote + ".mjs", 0o644)
            _launch_looking_glass_module(
                vm,
                framework_root=self.framework_root,
                username=self.username,
                artifacts=artifacts,
                module_path=f"{remote}.mjs",
                evidence_name="unlock-theme-ui.jsonl",
                label="Unlock theme",
            )
            initial = observe(lambda state: state.get("locked") is False, "default desktop")
            name, pid = initial.get("selected"), initial.get("pid")
            if not isinstance(name, str) or re.fullmatch(r"Fluent(?:-[A-Za-z0-9]+)*", name) is None:
                raise TestFailure(f"Default account has no Fluent Shell theme: {name}")
            # Never enable the extension here: an omitted default must fail.
            _validate_unlock_theme(initial, locked=False, theme=name, pid=pid)
            for schema, key, value in (
                ("org.gnome.desktop.lockdown", "disable-lock-screen", "false"),
                ("org.gnome.desktop.screensaver", "lock-enabled", "true"),
            ):
                desktop(f"gsettings set {schema} {key} {value}")
            for variant, round_index in (("dark", 1), ("light", 1), ("dark", 2), ("light", 2)):
                self._select_desktop_theme(
                    vm, artifacts, variant, f"unlock-{variant}-r{round_index}"
                )
                selected = desktop(
                    "gsettings get org.gnome.shell.extensions.user-theme name"
                ).stdout.strip().strip("'")
                observe(
                    lambda state: matches(state, False, selected, pid),
                    f"{variant} round {round_index} desktop",
                )
                desktop(
                    "gdbus call --session --dest org.gnome.ScreenSaver "
                    "--object-path /org/gnome/ScreenSaver "
                    "--method org.gnome.ScreenSaver.Lock"
                )
                observe(
                    lambda state: matches(state, True, selected, pid),
                    f"{variant} round {round_index} Fluent lock",
                )
                summary = self._perform_lock_screen_unlock(
                    vm,
                    artifacts=artifacts,
                    read_snapshot=read_snapshot,
                    observe=observe,
                    matches=matches,
                    variant=variant,
                    round_index=round_index,
                    selected=selected,
                    pid=pid,
                    password=self.password,
                )
                round_summaries.append(summary)
        except BaseException:
            try:
                vm.screenshot("unlock-theme-failure")
            except Exception:
                pass
            raise
        finally:
            # The suite owns a disposable overlay. Preserve password-free evidence
            # before stopping its observer; do not unlock or fix a failing product.
            try:
                self._write_unlock_diagnostics(
                    artifacts / "unlock-theme-diagnostics.json",
                    {"rounds": round_summaries},
                    secret=self.password,
                )
            except Exception as error:
                (artifacts / "unlock-theme-diagnostics-error.txt").write_text(
                    str(error), encoding="utf-8"
                )
            try:
                console.run(f"touch {stop_path}", check=False)
                result = console.run(f"cat {report_path}", check=False)
                sanitized_final = _sanitize_unlock_diagnostics(
                    result.stdout, secret=self.password
                )
                (artifacts / "unlock-theme-final.txt").write_text(
                    str(sanitized_final), encoding="utf-8"
                )
            except Exception as error:
                (artifacts / "unlock-theme-cleanup.txt").write_text(str(error), encoding="utf-8")

    def _exercise_gtk_theme(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        """Prove one live GTK process visibly repaints from dark to light."""

        assert vm.serial is not None
        remote = self._prepare_theme_fixture(vm)
        unit = "anduinos-gtk-theme-fixture.service"
        self._select_desktop_theme(vm, artifacts, "dark", "gtk-dark-baseline")
        cursors = self._journal_cursors(vm)
        launch = _desktop_command(
            self.username,
            (
                "bash",
                "-lc",
                "systemd-run --user --unit=anduinos-gtk-theme-fixture "
                "--collect --property=Type=exec "
                "--setenv=HOME=\"$HOME\" "
                "--setenv=XDG_RUNTIME_DIR=\"$XDG_RUNTIME_DIR\" "
                "--setenv=DBUS_SESSION_BUS_ADDRESS=\"$DBUS_SESSION_BUS_ADDRESS\" "
                "--setenv=WAYLAND_DISPLAY=\"$WAYLAND_DISPLAY\" "
                "--setenv=DISPLAY=\"$DISPLAY\" --setenv=NO_AT_BRIDGE=0 "
                f"python3 {remote}/theme_fixture.py",
            ),
        )
        vm.serial.run(launch, timeout=60)
        self._assert_theme_marker(
            vm,
            artifacts,
            "GTK SCHEME prefer-dark",
            "gtk-dark",
        )
        before_pid = self._theme_fixture_pid(vm, unit)
        dark = vm.screenshot("theme-gtk-dark")
        self._select_desktop_theme(vm, artifacts, "light", "gtk-light")
        self._assert_theme_marker(
            vm,
            artifacts,
            "GTK SCHEME default",
            "gtk-light",
        )
        after_pid = self._theme_fixture_pid(vm, unit)
        _validate_same_fixture_process(before_pid, after_pid, "GTK")
        light = vm.screenshot("theme-gtk-light")
        assert_theme_transition(light, dark, artifacts / "theme-gtk-visual.json")
        (artifacts / "theme-gtk-process.txt").write_text(
            f"dark-pid={before_pid}\nlight-pid={after_pid}\n",
            encoding="utf-8",
        )
        self._assert_scoped_journal(
            vm, base, cursors, artifacts, scope="theme-gtk"
        )
        self._stop_user_unit(vm, unit)

    def _exercise_qt_theme(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        """Run a deterministic Qt 6 app and prove its live palette follows Shell."""

        assert vm.serial is not None and vm.qmp is not None
        remote = self._prepare_theme_fixture(vm)
        self.phase_callback(
            base.scenario.id,
            "desktop-theme",
            "Installing the deterministic Qt 6 fixture application",
        )
        installed = vm.serial.run(
            "set -e; export DEBIAN_FRONTEND=noninteractive; "
            "apt-get update; apt-get install -y python3-pyqt6 "
            "qt6-gtk-platformtheme qt6-qpa-plugins qt6-wayland; "
            "dpkg-query -W -f='${binary:Package} ${db:Status-Abbrev} ${Version}\\n' "
            "python3-pyqt6 qt6-gtk-platformtheme qt6-qpa-plugins qt6-wayland",
            timeout=600,
        )
        (artifacts / "theme-qt-package.txt").write_text(
            installed.stdout + "\n", encoding="utf-8"
        )
        self._select_desktop_theme(vm, artifacts, "dark", "qt-dark-baseline")
        cursors = self._journal_cursors(vm)
        unit = "anduinos-qt-theme-fixture.service"
        launch = _desktop_command(
            self.username,
            (
                "bash",
                "-lc",
                "systemd-run --user --unit=anduinos-qt-theme-fixture "
                "--collect --property=Type=exec "
                "--setenv=HOME=\"$HOME\" "
                "--setenv=XDG_RUNTIME_DIR=\"$XDG_RUNTIME_DIR\" "
                "--setenv=DBUS_SESSION_BUS_ADDRESS=\"$DBUS_SESSION_BUS_ADDRESS\" "
                "--setenv=WAYLAND_DISPLAY=\"$WAYLAND_DISPLAY\" "
                "--setenv=DISPLAY=\"$DISPLAY\" --setenv=NO_AT_BRIDGE=0 "
                "--setenv=QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1 "
                f"python3 {remote}/qt_theme_fixture.py",
            ),
        )
        vm.serial.run(launch, timeout=60)
        self._assert_theme_marker(
            vm,
            artifacts,
            "QT PALETTE DARK",
            "qt-dark",
        )
        vm.qmp.send_key("meta_l-up")
        time.sleep(1)
        before_pid = self._theme_fixture_pid(vm, unit)
        dark = vm.screenshot("theme-qt-dark")
        self._select_desktop_theme(vm, artifacts, "light", "qt-light")
        self._assert_theme_marker(
            vm,
            artifacts,
            "QT PALETTE LIGHT",
            "qt-light",
        )
        after_pid = self._theme_fixture_pid(vm, unit)
        _validate_same_fixture_process(before_pid, after_pid, "Qt")
        light = vm.screenshot("theme-qt-light")
        assert_theme_transition(light, dark, artifacts / "theme-qt-visual.json")
        (artifacts / "theme-qt-process.txt").write_text(
            f"dark-pid={before_pid}\nlight-pid={after_pid}\n",
            encoding="utf-8",
        )
        self._assert_scoped_journal(
            vm, base, cursors, artifacts, scope="theme-qt"
        )
        self._stop_user_unit(vm, unit)

    def _exercise_firefox_theme(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        """Prove Firefox receives prefers-color-scheme without restarting."""

        assert vm.serial is not None and vm.qmp is not None
        remote = self._prepare_theme_fixture(vm)
        profile = f"{remote}/firefox-profile"
        vm.serial.run(
            f"install -d -m 0700 -o {shlex.quote(self.username)} "
            f"-g {shlex.quote(self.username)} {profile}; "
            f"printf '%s\\n' "
            "'user_pref(\"browser.shell.checkDefaultBrowser\", false);' "
            "'user_pref(\"browser.aboutwelcome.enabled\", false);' "
            "'user_pref(\"browser.preonboarding.enabled\", false);' "
            "'user_pref(\"trailhead.firstrun.didSeeAboutWelcome\", true);' "
            "'user_pref(\"browser.startup.homepage_override.mstone\", \"ignore\");' "
            "'user_pref(\"datareporting.policy.dataSubmissionEnabled\", false);' "
            "'user_pref(\"termsofuse.bypassNotification\", true);' "
            "'user_pref(\"termsofuse.acceptedVersion\", 999);' "
            "'user_pref(\"accessibility.force_disabled\", -1);' "
            f"> {profile}/user.js; "
            f"chown {shlex.quote(self.username)}:{shlex.quote(self.username)} "
            f"{profile}/user.js"
        )
        self._select_desktop_theme(vm, artifacts, "dark", "firefox-dark-baseline")
        cursors = self._journal_cursors(vm)
        unit = "anduinos-firefox-theme-fixture.service"
        launch = _desktop_command(
            self.username,
            (
                "bash",
                "-lc",
                "systemd-run --user --unit=anduinos-firefox-theme-fixture "
                "--collect --property=Type=exec "
                "--setenv=HOME=\"$HOME\" "
                "--setenv=XDG_RUNTIME_DIR=\"$XDG_RUNTIME_DIR\" "
                "--setenv=DBUS_SESSION_BUS_ADDRESS=\"$DBUS_SESSION_BUS_ADDRESS\" "
                "--setenv=WAYLAND_DISPLAY=\"$WAYLAND_DISPLAY\" "
                "--setenv=DISPLAY=\"$DISPLAY\" --setenv=NO_AT_BRIDGE=0 "
                f"firefox --no-remote --profile {profile} "
                f"file://{remote}/theme_fixture.html",
            ),
        )
        vm.serial.run(launch, timeout=60)
        self._assert_theme_marker(vm, artifacts, "FIREFOX DARK", "firefox-dark")
        vm.qmp.send_key("meta_l-up")
        time.sleep(1)
        before_pid = self._theme_fixture_pid(vm, unit)
        dark = vm.screenshot("theme-firefox-dark")
        self._select_desktop_theme(vm, artifacts, "light", "firefox-light")
        self._assert_theme_marker(vm, artifacts, "FIREFOX LIGHT", "firefox-light")
        after_pid = self._theme_fixture_pid(vm, unit)
        _validate_same_fixture_process(before_pid, after_pid, "Firefox")
        light = vm.screenshot("theme-firefox-light")
        assert_theme_transition(light, dark, artifacts / "theme-firefox-visual.json")
        (artifacts / "theme-firefox-process.txt").write_text(
            f"dark-pid={before_pid}\nlight-pid={after_pid}\n",
            encoding="utf-8",
        )
        self._assert_scoped_journal(
            vm, base, cursors, artifacts, scope="theme-firefox"
        )
        self._stop_user_unit(vm, unit)

    def _prepare_theme_fixture(self, vm: QemuVm) -> str:
        assert vm.serial is not None
        remote = "/run/anduinos-feature-theme"
        vm.serial.run(f"install -d -m 0777 {remote}/evidence")
        self.driver.upload(vm.serial, remote)
        vm.serial.upload(self.theme_fixture, f"{remote}/theme_fixture.py", 0o755)
        vm.serial.upload(
            self.qt_theme_fixture,
            f"{remote}/qt_theme_fixture.py",
            0o755,
        )
        vm.serial.upload(
            self.theme_web_fixture,
            f"{remote}/theme_fixture.html",
            0o644,
        )
        return remote

    def _select_desktop_theme(
        self,
        vm: QemuVm,
        artifacts: Path,
        expected: str,
        label: str,
    ) -> None:
        remote = self._prepare_theme_fixture(vm)
        command = _desktop_command(
            self.username,
            (
                "python3",
                f"{remote}/atspi_driver.py",
                "theme-set",
                "--expected",
                expected,
                "--evidence",
                f"{remote}/evidence",
            ),
        )
        result = _run_with_qmp_key_requests(vm, command, timeout=180)
        (artifacts / f"theme-{label}-events.jsonl").write_text(
            result.stdout + "\n", encoding="utf-8"
        )
        if result.returncode != 0:
            # Capture the failed menu before subsequent independent checks
            # change the desktop, without replacing the original failure.
            try:
                vm.screenshot(f"theme-{label}-failure")
                assert vm.serial is not None
                vm.serial.download(
                    f"{remote}/evidence/last-accessibility-tree.txt",
                    artifacts / f"theme-{label}-failure-tree.txt",
                    missing_ok=True,
                )
            except Exception as error:
                (artifacts / f"theme-{label}-diagnostics-error.txt").write_text(
                    f"{type(error).__name__}: {error}\n", encoding="utf-8"
                )
            raise TestFailure(
                f"GNOME Shell could not select the {expected} theme:\n"
                + result.stdout[-8000:]
            )
        _validate_theme_selection(result.stdout, expected)

    def _assert_theme_marker(
        self,
        vm: QemuVm,
        artifacts: Path,
        expected: str,
        label: str,
    ) -> None:
        assert vm.serial is not None
        remote = "/run/anduinos-feature-theme"
        command = _desktop_command(
            self.username,
            (
                "python3",
                f"{remote}/atspi_driver.py",
                "theme-assert-marker",
                "--expected",
                expected,
                "--evidence",
                f"{remote}/evidence",
            ),
        )
        result = vm.serial.run(command, timeout=120, check=False)
        (artifacts / f"theme-{label}-marker.jsonl").write_text(
            result.stdout + "\n", encoding="utf-8"
        )
        if result.returncode != 0:
            raise TestFailure(
                f"Theme fixture did not expose marker {expected!r}:\n"
                + result.stdout[-8000:]
            )
        _validate_theme_marker(result.stdout, expected)

    def _theme_fixture_pid(self, vm: QemuVm, unit: str) -> int:
        assert vm.serial is not None
        result = vm.serial.run(
            _desktop_command(
                self.username,
                ("systemctl", "--user", "show", unit, "-p", "MainPID", "--value"),
            ),
            timeout=30,
        )
        try:
            pid = int(result.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError) as error:
            raise TestFailure(f"Could not read fixture PID for {unit}") from error
        if pid <= 1:
            raise TestFailure(f"Theme fixture unit is not running: {unit}")
        return pid

    def _stop_user_unit(self, vm: QemuVm, unit: str) -> None:
        assert vm.serial is not None
        vm.serial.run(
            _desktop_command(self.username, ("systemctl", "--user", "stop", unit)),
            timeout=30,
            check=False,
        )

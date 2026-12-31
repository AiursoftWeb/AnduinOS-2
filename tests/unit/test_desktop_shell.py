"""Taskbar, AppIndicator, desktop shortcut, and store oracles."""

from unit.support import *  # noqa: F403


class DesktopShellOracleTests(FeatureOracleCase):
    def test_desktop_checks_wait_for_greeter_shutdown(self):
        runner = object.__new__(FeatureSuiteRunner)
        serial = Mock()
        serial.run.side_effect = (
            CommandResult("greeter-shell-running=gdm-greeter\n", 1),
            CommandResult("greeter-transition-complete\n", 0),
        )
        with patch("business.desktop.runner.time.sleep") as sleep:
            runner._wait_for_gdm_greeter_exit(SimpleNamespace(serial=serial))
        self.assertEqual(2, serial.run.call_count)
        sleep.assert_called_once_with(0.5)

    def test_desktop_checks_fail_when_greeter_shutdown_never_finishes(self):
        runner = object.__new__(FeatureSuiteRunner)
        serial = Mock()
        serial.run.return_value = CommandResult("greeter-session-running=c1\n", 1)
        with patch(
            "business.desktop.runner.time.monotonic", side_effect=(0, 0, 31)
        ), self.assertRaisesRegex(TestFailure, "greeter-session-running=c1"):
            runner._wait_for_gdm_greeter_exit(SimpleNamespace(serial=serial))

    def test_panel_pin_oracle_rejects_missing_session_persistence(self):
        initial_output = self._events(
            {
                "event": "qmp-key",
                "request": "panel-pin-search-open",
                "key": "meta_l",
            },
            {"event": "qmp-text", "request": "panel-pin-search-text"},
            {
                "event": "start-search-result",
                "query": "AnduinOS Panel Acceptance Fixture",
                "accessible_name": "AnduinOS Panel Acceptance Fixture",
                "role": "text",
                "application": "gnome-shell",
                "stable_observations": 4,
            },
            {
                "event": "search-entry-focus",
                "query": "AnduinOS Panel Acceptance Fixture",
                "role": "text",
                "application": "gnome-shell",
                "focused": True,
            },
            {
                "event": "search-result-context",
                "target": "AnduinOS Panel Acceptance Fixture",
                "query": "AnduinOS Panel Acceptance Fixture",
                "application": "gnome-shell",
                "focused": True,
                "method": "search-entry-popup-menu",
            },
            {
                "event": "qmp-key",
                "request": "panel-pin-context",
                "key": "shift-f10",
            },
            *self._context_action_events(
                "taskbar_pin",
                "添加到任务栏",
                "panel-pin-action",
                [
                    "新建窗口",
                    "创建桌面快捷方式",
                    "添加到任务栏",
                    "固定到开始菜单",
                    "应用详细信息",
                ],
                2,
            ),
            {
                "event": "panel-pinned",
                "application": "AnduinOS Panel Acceptance Fixture",
                "menu_label": "添加到任务栏",
                "launcher_name": "AnduinOS Panel Acceptance Fixture",
                "launcher_role": "button",
            },
        )
        persisted_output = self._events(
            {
                "event": "panel-pinned-after-login",
                "application": "AnduinOS Panel Acceptance Fixture",
                "launcher_name": "AnduinOS Panel Acceptance Fixture",
                "launcher_role": "button",
                "visible": True,
            }
        )
        initial = _validate_panel_pin_initial_events(initial_output)
        with self.assertRaisesRegex(TestFailure, "intended menu focus"):
            _validate_panel_pin_initial_events(
                initial_output.replace(
                    json.dumps(["添加到任务栏"]), json.dumps(["固定到开始菜单"])
                )
            )
        with self.assertRaisesRegex(TestFailure, "unstable ArcMenu"):
            _validate_panel_pin_initial_events(
                initial_output.replace('"stable_observations": 4', '"stable_observations": 1')
            )
        persisted = _validate_panel_pin_persisted_events(persisted_output)
        _validate_panel_pin_roundtrip(
            initial,
            persisted,
            before_session="2",
            after_session="4",
        )
        with self.assertRaisesRegex(TestFailure, "fresh Shell session"):
            _validate_panel_pin_roundtrip(
                initial,
                persisted,
                before_session="2",
                after_session="2",
            )

    def test_panel_remove_oracle_rejects_an_unlocalized_action(self):
        passing = self._events(
            {
                "event": "qmp-click",
                "request": "panel-remove-context",
                "target": "AnduinOS Panel Acceptance Fixture",
                "button": "right",
            },
            *self._context_action_events(
                "taskbar_unpin",
                "从任务栏中移除",
                "panel-remove-action",
                ["新建窗口", "从任务栏中移除"],
                1,
            ),
            {
                "event": "panel-removed",
                "application": "AnduinOS Panel Acceptance Fixture",
                "localized_label": "从任务栏中移除",
                "launcher_visible": False,
            },
        )
        _validate_panel_remove_events(passing)
        unlocalized = []
        for line in passing.splitlines():
            value = json.loads(line)
            if value.get("accessible_name") == "从任务栏中移除":
                value["accessible_name"] = "Unpin"
            if value.get("localized_label") == "从任务栏中移除":
                value["localized_label"] = "Unpin"
            unlocalized.append(json.dumps(value))
        with self.assertRaisesRegex(TestFailure, "exactly one semantic event"):
            _validate_panel_remove_events("\n".join(unlocalized))

    def test_appindicator_oracle_requires_lower_right_same_process_roundtrip(self):
        process = {
            "pid": 5010,
            "uid": 1000,
            "start_time_ticks": 987654,
            "command": "python3 /usr/local/lib/anduinos-acceptance-shell/indicator_fixture.py",
        }
        window = {
            "accessible_name": "AnduinOS Indicator Fixture Window",
            "role": "frame",
            "application": "python3",
        }
        passing = self._events(
            {
                "event": "appindicator-baseline",
                "window": window,
                "process": process,
                "visible": True,
            },
            {
                "event": "qmp-key",
                "request": "appindicator-close-window",
                "key": "alt-f4",
            },
            {
                "event": "appindicator-hidden",
                "indicator": {
                    "accessible_name": "AnduinOS Acceptance Indicator",
                    "target_name": "AnduinOS Acceptance Indicator",
                    "role": "menu",
                    "application": "gnome-shell",
                    "bounds": [2104, 1392, 48, 48],
                    "screen": [2560, 1440],
                    "lower_right": True,
                },
                "process": process,
                "window_visible": False,
            },
            {
                "event": "spice-double-click",
                "request": "appindicator-restore-window",
                "target": "AnduinOS Acceptance Indicator",
                "button": "left",
                "application": "gnome-shell",
                "clicks": 2,
            },
            {
                "event": "appindicator-restored",
                "window": window,
                "process": process,
                "same_process": True,
                "visible": True,
            },
        )
        value = _validate_appindicator_roundtrip_events(passing)
        self.assertEqual(5010, value["process"]["pid"])
        with self.assertRaisesRegex(TestFailure, "same process"):
            _validate_appindicator_roundtrip_events(
                passing.replace('"start_time_ticks": 987654', '"start_time_ticks": 987655', 1)
            )
        with self.assertRaisesRegex(TestFailure, "lower-right"):
            _validate_appindicator_roundtrip_events(
                passing.replace('"lower_right": true', '"lower_right": false')
            )

        fixture = (ROOT / "fixtures/indicator_fixture.py").read_text(encoding="utf-8")
        self.assertIn("org.kde.StatusNotifierItem", fixture)
        self.assertIn("com.canonical.dbusmenu", fixture)
        self.assertIn("RegisterStatusNotifierItem", fixture)
        self.assertIn('os.environ.setdefault("GDK_DEBUG", "no-portals")', fixture)
        self.assertIn('print("indicator-window=visible", flush=True)', fixture)
        self.assertNotIn("AyatanaAppIndicator", fixture)
        self.assertNotIn("AppIndicator3", fixture)

        runner = _source_tree(ROOT / "business/desktop")
        self.assertIn("--setenv=GDK_DEBUG=no-portals", runner)
        self.assertIn("indicator-window=visible", runner)

    def test_desktop_shortcut_oracle_rejects_an_untrusted_launcher(self):
        passing = self._events(
            {
                "event": "qmp-key",
                "request": "desktop-shortcut-search-open",
                "key": "meta_l",
            },
            {"event": "qmp-text", "request": "desktop-shortcut-search-text"},
            {
                "event": "start-search-result",
                "query": "AnduinOS Panel Acceptance Fixture",
                "accessible_name": "AnduinOS Panel Acceptance Fixture",
                "application": "gnome-shell",
                "stable_observations": 4,
            },
            {
                "event": "search-entry-focus",
                "query": "AnduinOS Panel Acceptance Fixture",
                "role": "text",
                "application": "gnome-shell",
                "focused": True,
            },
            {
                "event": "search-result-context",
                "target": "AnduinOS Panel Acceptance Fixture",
                "query": "AnduinOS Panel Acceptance Fixture",
                "application": "gnome-shell",
                "focused": True,
                "method": "search-entry-popup-menu",
            },
            {
                "event": "qmp-key",
                "request": "desktop-shortcut-context",
                "key": "shift-f10",
            },
            *self._context_pointer_events(
                "desktop_shortcut_create",
                "创建桌面快捷方式",
                "desktop-shortcut-action",
            ),
            {
                "event": "desktop-shortcut-visible",
                "accessible_name": "AnduinOS Panel Acceptance Fixture",
                "role": "label",
                "application": "gjs",
            },
            {
                "event": "desktop-foreground",
                "request": "desktop-shortcut-show-desktop",
                "shortcut_sent": True,
                "blockers_before": [["gnome-control-center", "frame", "设置"]],
                "blockers_after": [],
                "ding_frames": 1,
            },
            {
                "event": "qmp-click",
                "request": "desktop-shortcut-focus",
                "target": "desktop-background",
                "accessible_name": "Desktop Icons 0",
                "role": "frame",
                "application": "gjs",
                "button": "left",
                "x_px": 640.0,
                "y_px": 376.0,
                "bounds": [0, 0, 1280, 752],
            },
            {
                "event": "qmp-text",
                "request": "desktop-shortcut-ding-search-text",
            },
            {
                "event": "qmp-key",
                "request": "desktop-shortcut-ding-search-accept",
                "key": "ret",
            },
            {
                "event": "qmp-key",
                "request": "desktop-shortcut-launch",
                "key": "ret",
            },
            {
                "event": "desktop-shortcut",
                "application": "AnduinOS Panel Acceptance Fixture",
                "localized_label": "创建桌面快捷方式",
                "path": "/home/user/桌面/com.anduinos.AcceptancePanelFixture.desktop",
                "executable": True,
                "trusted": True,
                "visible": True,
                "activation": "ding-keyboard-find",
                "launched_windows": [
                    "AnduinOS Panel Fixture Window",
                ],
            },
        )
        _validate_desktop_shortcut_events(passing)
        with self.assertRaisesRegex(TestFailure, "unstable ArcMenu"):
            _validate_desktop_shortcut_events(
                passing.replace('"stable_observations": 4', '"stable_observations": 1')
            )
        with self.assertRaisesRegex(TestFailure, "exactly one semantic event"):
            _validate_desktop_shortcut_events(
                passing.replace('"trusted": true', '"trusted": false')
            )

        with self.assertRaisesRegex(TestFailure, "exactly one semantic event"):
            _validate_desktop_shortcut_events(
                passing.replace(
                    '"request": "desktop-shortcut-ding-search-text"',
                    '"request": "unrelated-ding-search-text"',
                )
            )

        with self.assertRaisesRegex(TestFailure, "desktop frame"):
            _validate_desktop_shortcut_events(
                passing.replace('"bounds": [0, 0, 1280, 752]', '"bounds": [0, 0, 10, 10]')
            )

    def test_store_search_oracle_rejects_an_unrelated_details_page(self):
        passing = self._events(
            {
                "event": "qmp-key",
                "request": "store-search-open",
                "key": "meta_l",
            },
            {"event": "qmp-text", "request": "store-search-text"},
            {
                "event": "start-search-result",
                "query": "Inkscape",
                "accessible_name": "Inkscape",
                "role": "text",
                "application": "gnome-shell",
                "stable_observations": 4,
            },
            {
                "event": "search-entry-focus",
                "query": "Inkscape",
                "role": "text",
                "application": "gnome-shell",
                "focused": True,
            },
            {
                "event": "qmp-key",
                "request": "store-result-activate",
                "key": "ret",
            },
            {
                "event": "store-result-activated",
                "accessible_name": "Inkscape",
                "role": "text",
                "method": "qmp-keyboard",
            },
            {
                "event": "store-search",
                "application": "gnome-software",
                "detail_names": ["Inkscape"],
                "visible": True,
            },
        )
        _validate_store_search_events(passing)
        _validate_store_search_events(passing.replace("Inkscape", "Spotify"), "Spotify")
        with self.assertRaisesRegex(TestFailure, "unstable ArcMenu"):
            _validate_store_search_events(
                passing.replace('"stable_observations": 4', '"stable_observations": 1')
            )
        with self.assertRaisesRegex(TestFailure, "real Software details page"):
            _validate_store_search_events(
                passing.replace('"application": "gnome-software"', '"application": "firefox"')
            )

        # App Center SearchProvider2 flow: query='boxes' -> result='GNOME Boxes' -> App Center.
        app_center_passing = self._events(
            {
                "event": "qmp-key",
                "request": "store-search-open",
                "key": "meta_l",
            },
            {"event": "qmp-text", "request": "store-search-text"},
            {
                "event": "start-search-result",
                "query": "boxes",
                "accessible_name": "GNOME Boxes",
                "role": "text",
                "application": "gnome-shell",
                "stable_observations": 4,
            },
            {
                "event": "search-entry-focus",
                "query": "boxes",
                "accessible_name": "",
                "accessible_text": "",
                "role": "text",
                "application": "gnome-shell",
                "focused": True,
            },
            {
                "event": "qmp-key",
                "request": "store-result-activate",
                "key": "ret",
            },
            {
                "event": "store-result-activated",
                "accessible_name": "GNOME Boxes",
                "role": "text",
                "method": "qmp-keyboard",
            },
            {
                "event": "store-search",
                "application": "anduinos-app-center",
                "detail_names": ["GNOME Boxes"],
                "visible": True,
            },
        )
        _validate_store_search_events(
            app_center_passing,
            "GNOME Boxes",
            query="boxes",
            expected_store="app-center",
        )
        _validate_store_search_events(
            app_center_passing.replace("anduinos-app-center", "应用中心"),
            "GNOME Boxes",
            query="boxes",
            expected_store="app-center",
        )
        with self.assertRaisesRegex(TestFailure, "real Software details page"):
            _validate_store_search_events(
                app_center_passing,
                "GNOME Boxes",
                query="boxes",
                expected_store="gnome-software",
            )
        with self.assertRaisesRegex(TestFailure, "real Software details page"):
            _validate_store_search_events(
                passing,
                "Inkscape",
                expected_store="app-center",
            )

    def test_voice_activation_oracle_requires_top_autohide_ding_dictation_in_repeat(self):
        first_passing = self._events(
            {"event": "voice-overlay-ready", "phase": "first", "state": "closed"},
            {"event": "qmp-key", "request": "voice-first-start", "key": "meta_l-h"},
            {"event": "qmp-key", "request": "voice-first-stop", "key": "meta_l-h"},
            {
                "event": "voice-activation",
                "phase": "first",
                "status": "passed",
                "states": ["calibrating", "listening", "ready"],
            },
        )
        _validate_voice_activation_events(first_passing, "first")
        with self.assertRaisesRegex(TestFailure, "invalid daemon state sequence"):
            _validate_voice_activation_events(
                first_passing.replace('"calibrating", ', ""), "first"
            )

        words = [
            "some",
            "festivals",
            "have",
            "special",
            "camping",
            "areas",
            "for",
            "families",
            "with",
            "young",
            "children",
        ]
        repeat_passing = self._events(
            {"event": "voice-overlay-ready", "phase": "repeat", "state": "ready"},
            {
                "event": "qmp-click",
                "request": "voice-repeat-focus-ding",
                "target": "desktop-background",
                "accessible_name": "Desktop Icons 0",
                "role": "frame",
                "application": "gjs",
                "button": "left",
                "x_px": 1216.0,
                "y_px": 736.0,
                "bounds": [0, 48, 1280, 752],
            },
            {
                "event": "voice-ding-defocused",
                "phase": "repeat",
                "target_title": "AnduinOS Voice Dictation Target",
                "target_active": False,
                "target_visible": True,
                "ding_frame": "Desktop Icons 0",
            },
            {"event": "qmp-key", "request": "voice-repeat-start", "key": "meta_l-h"},
            {
                "event": "voice-autohide-top-overlay",
                "phase": "repeat",
                "intellihide": True,
                "position": "TOP",
                "overlay_bounds": [380, 52, 520, 48],
                "voice_ui_index": 15,
                "top_panel_indices": [2],
                "top_panel_bounds": [[0, 0, 1280, 48]],
                "max_panel_bottom": 48,
            },
            {"event": "qmp-key", "request": "voice-repeat-stop", "key": "meta_l-h"},
            {
                "event": "voice-autohide-dictation",
                "phase": "repeat",
                "sample": "en-short.wav",
                "expected_text": "Some festivals have special camping areas for families with young children.",
                "observed_text": "Some festivals have special camping areas for families with young children.",
                "expected_words": words,
                "observed_words": words,
                "target_reactivated": True,
            },
            {"event": "voice-taskbar-restored", "phase": "repeat", "restored": True},
            {
                "event": "voice-activation",
                "phase": "repeat",
                "status": "passed",
                "states": ["listening", "transcribing", "ready"],
            },
        )
        _validate_voice_activation_events(repeat_passing, "repeat")
        with self.assertRaisesRegex(TestFailure, "geometry or Z-order"):
            _validate_voice_activation_events(
                repeat_passing.replace(
                    '"overlay_bounds": [380, 52, 520, 48]',
                    '"overlay_bounds": [380, 8, 520, 48]',
                ),
                "repeat",
            )
        with self.assertRaisesRegex(TestFailure, "geometry or Z-order"):
            _validate_voice_activation_events(
                repeat_passing.replace('"voice_ui_index": 15', '"voice_ui_index": 1'),
                "repeat",
            )
        with self.assertRaisesRegex(TestFailure, "expected English sentence"):
            _validate_voice_activation_events(
                repeat_passing.replace('"observed_words": [', '"observed_words": ["wrong", '),
                "repeat",
            )
        with self.assertRaisesRegex(TestFailure, "exactly one semantic event"):
            _validate_voice_activation_events(
                repeat_passing.replace('"restored": true', '"restored": false'),
                "repeat",
            )

    def test_scoped_journal_separates_background_geoclue_timeout_from_passed_search(self):
        from assertions.journal import JournalPolicy

        policy_path = ROOT / "assertions/journal-policy.json"
        runner = object.__new__(FeatureSuiteRunner)
        runner.username = "anduinostest"
        runner.framework_root = ROOT
        runner.journal_policy = JournalPolicy.load(policy_path)

        geoclue_line = json.dumps(
            {
                "cursor": "gc-search-1",
                "timestamp": "1786780000000000",
                "priority": 3,
                "message": "Failed to start geoclue.service - Location Lookup Service.",
                "identifiers": ["systemd"],
            }
        )
        geoclue_diag = json.dumps(
            {
                "schema_version": 1,
                "unit": {"ActiveState": "failed", "SubState": "failed", "Result": "timeout"},
                "startup_duration_ms": None,
                "packages": {"geoclue-2.0": "2.7.2-2ubuntu3", "libglib2.0-0t64": "2.90.0-1"},
            }
        )
        serial = Mock()
        serial.run.side_effect = [
            CommandResult(geoclue_line + "\n", 0),
            CommandResult("", 0),
            CommandResult("gnome-shell\t51.0-1\n", 0),
            CommandResult(geoclue_diag, 0),
        ]
        vm = SimpleNamespace(serial=serial)
        base = SimpleNamespace(
            scenario=SimpleNamespace(automatic_login=True, desktop_contracts=True, rime=True)
        )
        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            with self.assertRaisesRegex(
                TestFailure,
                r"shell-store-search functional check passed, but unrelated background service startup timed out \(geoclue\.service\)",
            ):
                runner._assert_scoped_journal(
                    vm,
                    base,
                    {"system": "s1", "user": "u1"},
                    artifacts,
                    scope="shell-store-search",
                    functional_passed=True,
                )
            attribution = json.loads(
                (artifacts / "shell-store-search-failure-attribution.json").read_text(encoding="utf-8")
            )
            self.assertEqual("passed", attribution["functional_status"])
            self.assertEqual("failed", attribution["journal_status"])
            self.assertEqual("background-service-startup-timeout", attribution["attribution"])
            self.assertTrue(attribution["geoclue_timeout_detected"])
            self.assertEqual(["geoclue.service"], attribution["services"])
            diag = json.loads(
                (artifacts / "shell-store-search-geoclue-diagnostics.json").read_text(encoding="utf-8")
            )
            self.assertEqual("timeout", diag["unit"]["Result"])

    def test_shell_driver_attributes_search_functional_failure_and_records_pass_timing(self):
        runner = object.__new__(FeatureSuiteRunner)
        runner.username = "anduinostest"
        runner._prepare_shell_fixture = Mock(return_value="/run/fixture")
        runner._stabilize_sharing_service = Mock()
        runner._stabilize_shell_search_provider = Mock()
        runner._journal_cursors = Mock(return_value={"system": "s", "user": "u"})
        runner._assert_scoped_journal = Mock()
        runner._collect_geoclue_diagnostics = Mock(
            return_value={
                "unit": {"ActiveState": "active", "SubState": "running"},
                "startup_duration_ms": 49.2,
            }
        )
        vm = SimpleNamespace(serial=Mock(), screenshot=Mock(return_value=Path("/tmp/shot.png")))
        base = SimpleNamespace(scenario=SimpleNamespace(id="base"))

        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            with patch(
                "business.desktop.shell._run_with_qmp_key_requests",
                return_value=CommandResult("search failed\n", 1),
            ), patch("business.desktop.shell._retrieve_tree"):
                with self.assertRaisesRegex(TestFailure, "GNOME Shell probe 'shell-store-search' failed"):
                    runner._run_shell_driver(
                        vm,
                        base,
                        artifacts,
                        mode="shell-store-search",
                        validator=Mock(),
                        expected="Inkscape",
                    )
            failed_attr = json.loads(
                (artifacts / "shell-store-search-failure-attribution.json").read_text(encoding="utf-8")
            )
            self.assertEqual("search-functional-failure", failed_attr["attribution"])
            self.assertEqual("failed", failed_attr["functional_status"])
            self.assertEqual("not-evaluated", failed_attr["journal_status"])

        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            runner._assert_scoped_journal.reset_mock()
            with patch(
                "business.desktop.shell._run_with_qmp_key_requests",
                return_value=CommandResult("ok\n", 0),
            ), patch("business.desktop.shell._retrieve_tree"):
                validated = runner._run_shell_driver(
                    vm,
                    base,
                    artifacts,
                    mode="shell-store-search",
                    validator=Mock(return_value={"app": "Inkscape"}),
                    expected="Inkscape",
                )
            self.assertEqual({"app": "Inkscape"}, validated)
            passed_attr = json.loads(
                (artifacts / "shell-store-search-failure-attribution.json").read_text(encoding="utf-8")
            )
            self.assertEqual("passed", passed_attr["attribution"])
            self.assertEqual(49.2, passed_attr["geoclue_startup_duration_ms"])
            self.assertTrue(
                runner._assert_scoped_journal.call_args_list[-1].kwargs["functional_passed"]
            )

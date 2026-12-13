"""Unit tests for ARM64 TCG resilience and guest UI/cleanup hardening."""

from __future__ import annotations

import ast
import contextlib
import json
import os
import signal
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from business.desktop.context import _launch_looking_glass_module
from business.desktop.lifecycle import LifecycleChecks
from business.install.access import AccessChecks
from business.install.boot import BootChecks
from business.install.contracts import InstallationContracts
from business.install.desktop import DesktopIntegrationChecks
from business.install.guest import _inhibit_desktop_idle, _login_gdm
from business.install.phases import InstallationPhases
from framework.errors import ProtocolError, TestFailure
from framework.qemu import is_kvm_vm, scale_for_acceleration
from framework.serial import CommandResult

ROOT = Path(__file__).resolve().parents[1]


def _load_ui_functions(relative_path: str, *names: str) -> dict[str, object]:
    source = ROOT / relative_path
    tree = ast.parse(source.read_text(encoding="utf-8"))
    nodes = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in names
    ]
    namespace: dict[str, object] = {}
    exec(
        compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"),
        namespace,
    )
    return namespace


class Arm64TcgResilienceTests(unittest.TestCase):
    def test_click_exact_name_scopes_to_application_nodes_when_provided(self):
        ns = _load_ui_functions("assertions/guest/ui/core.py", "click_exact_name")
        clock = [0.0]
        target = SimpleNamespace(label="AnduinOS-Acceptance-WiFi")
        visible_app = Mock(return_value=(target,))
        visible_all = Mock(side_effect=AssertionError("should not walk full desktop"))
        events: list[tuple[str, dict[str, object]]] = []

        ns.update(
            {
                "time": SimpleNamespace(
                    monotonic=lambda: clock[0],
                    sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                ),
                "visible_application_nodes": visible_app,
                "visible_nodes": visible_all,
                "name": lambda item: item.label,
                "role": lambda _item: "list item",
                "focus_within": lambda item: item is target,
                "event": lambda kind, **kw: events.append((kind, kw)),
                "UiFailure": RuntimeError,
            }
        )

        ns["click_exact_name"](
            "AnduinOS-Acceptance-WiFi",
            timeout=180,
            application_name="main.py",
        )
        visible_app.assert_called_once_with("main.py")
        visible_all.assert_not_called()
        self.assertEqual("activate-exact", events[-1][0])

    def test_connect_wifi_from_installer_passes_installer_app_and_180s_timeout(self):
        ns = _load_ui_functions(
            "assertions/guest/ui/installer.py", "connect_wifi_from_installer"
        )
        captured: dict[str, object] = {}
        app_node = SimpleNamespace(app_name="main.py")
        network_node = SimpleNamespace(get_application=lambda: app_node)
        nmcli_calls = iter(
            [
                SimpleNamespace(stdout="uuid-1:802-11-wireless:wlan0\n"),
                SimpleNamespace(stdout="100 (connected)\n"),
                SimpleNamespace(stdout="\tSSID: AnduinOS-Acceptance-WiFi\n"),
            ]
        )

        def fake_click_exact_name(value, timeout=60, *, application_name=None):
            captured["value"] = value
            captured["timeout"] = timeout
            captured["application_name"] = application_name

        ns.update(
            {
                "UiFailure": RuntimeError,
                "find": lambda key, **_kw: network_node,
                "name": lambda item: (
                    item.app_name if item is app_node else "AnduinOS-Acceptance-WiFi"
                ),
                "click_exact_name": fake_click_exact_name,
                "request_wifi_secret": Mock(),
                "click": Mock(),
                "time": SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda _s: None),
                "subprocess": SimpleNamespace(run=lambda *_a, **_kw: next(nmcli_calls), PIPE=object(), DEVNULL=object()),
                "re": __import__("re"),
                "visible_nodes": lambda: [
                    SimpleNamespace(
                        get_parent=lambda: None,
                    )
                ],
                "walk": lambda _n, **_kw: ["Connected"],
                "aliases": lambda _k: ("Connected",),
                "event": Mock(),
                "dump_accessibility": Mock(),
                "Path": Path,
            }
        )
        wifi_row = SimpleNamespace(get_parent=lambda: None)
        connected_leaf = SimpleNamespace()
        ns["visible_nodes"] = lambda: [wifi_row]
        ns["walk"] = lambda _n, **_kw: [connected_leaf]
        ns["name"] = lambda item: (
            item.app_name
            if item is app_node
            else ("Connected" if item is connected_leaf else "AnduinOS-Acceptance-WiFi")
        )

        with tempfile.TemporaryDirectory() as directory:
            ns["connect_wifi_from_installer"](
                {"wifi_ssid": "AnduinOS-Acceptance-WiFi", "wifi_password_length": 12},
                Path(directory),
            )

        self.assertEqual("AnduinOS-Acceptance-WiFi", captured["value"])
        self.assertEqual(180, captured["timeout"])
        self.assertEqual("main.py", captured["application_name"])

    def test_launch_installer_waits_for_autostart_process_without_spawning_duplicate(self):
        ns = _load_ui_functions(
            "assertions/guest/ui/installer.py",
            "launch_installer",
            "_kill_mismatched_installer_processes",
        )
        clock = [0.0]
        welcome_node = SimpleNamespace(
            get_application=lambda: SimpleNamespace(pid=4321)
        )
        optional_calls = [0]

        def find_optional(key, timeout=1.0):
            optional_calls[0] += 1
            return welcome_node if optional_calls[0] >= 3 else None

        popen = Mock()
        set_scope = Mock()
        ns.update(
            {
                "INSTALLER_AT_SPI_APPLICATIONS": ("main.py", "anduinos-installer-beta"),
                "application_scope": lambda *_a: contextlib.nullcontext(),
                "set_default_application_scope": set_scope,
                "wait_application": lambda *_a, **_kw: "gnome-shell",
                "event": Mock(),
                "find_optional": find_optional,
                "_installer_processes": lambda: [
                    (4321, [b"/bin/sh", b"/usr/lib/anduinos-installer-beta/create-live-shortcut"])
                ],
                "subprocess": SimpleNamespace(Popen=popen),
                "time": SimpleNamespace(
                    monotonic=lambda: clock[0],
                    sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                ),
                "name": lambda _node: "main.py",
                "signal": signal,
                "os": os,
                "Path": Path,
                "UiFailure": RuntimeError,
                "find": Mock(),
            }
        )

        result = ns["launch_installer"](bypass_payment=False)
        self.assertIsNone(result)
        popen.assert_not_called()

    def test_launch_installer_kills_mismatched_autostart_process_for_pro_mode(self):
        ns = _load_ui_functions(
            "assertions/guest/ui/installer.py",
            "launch_installer",
            "_kill_mismatched_installer_processes",
        )
        clock = [0.0]
        killed: list[tuple[int, int]] = []
        proc_calls = [0]

        def installer_processes():
            proc_calls[0] += 1
            if proc_calls[0] == 1:
                return [(4321, [b"/usr/bin/python3", b"/usr/lib/anduinos-installer-beta/main.py"])]
            if proc_calls[0] == 4:
                return [(4322, [b"/usr/bin/python3", b"/usr/lib/anduinos-installer-beta/main.py"])]
            return []

        welcome_node = SimpleNamespace(
            get_application=lambda: SimpleNamespace(pid=5678)
        )
        popen = Mock(return_value="spawned")
        set_scope = Mock()
        ns.update(
            {
                "INSTALLER_AT_SPI_APPLICATIONS": ("main.py", "anduinos-installer-beta"),
                "application_scope": lambda *_a: contextlib.nullcontext(),
                "set_default_application_scope": set_scope,
                "wait_application": lambda *_a, **_kw: "gnome-shell",
                "event": Mock(),
                "find_optional": lambda *_a, **_kw: None,
                "_installer_processes": installer_processes,
                "find": Mock(return_value=welcome_node),
                "subprocess": SimpleNamespace(
                    Popen=popen, DEVNULL=object(), STDOUT=object()
                ),
                "time": SimpleNamespace(
                    monotonic=lambda: clock[0],
                    sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                ),
                "name": lambda _node: "main.py",
                "signal": signal,
                "os": SimpleNamespace(kill=lambda pid, sig: killed.append((pid, sig))),
                "Path": Path,
                "UiFailure": RuntimeError,
            }
        )

        with patch("builtins.open", Mock()):
            result = ns["launch_installer"](bypass_payment=True)

        self.assertEqual("spawned", result)
        self.assertEqual([(4321, signal.SIGTERM), (4322, signal.SIGTERM)], killed)
        set_scope.assert_called_once_with("main.py")
        popen.assert_called_once()
        self.assertEqual(
            ["anduinos-installer-beta", "--bypass-payment"],
            popen.call_args.args[0],
        )

    def test_live_idle_inhibitor_uses_prefix_and_never_masks_body_exception(self):
        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            console = Mock()
            console.run.side_effect = [
                CommandResult("inhibitor active\n", 0),
                CommandResult("release failed\n", 1),
            ]
            with self.assertRaisesRegex(TestFailure, "installer failure"):
                with _inhibit_desktop_idle(
                    console, "live", artifacts, artifact_prefix="live-"
                ):
                    raise TestFailure("installer failure")
            self.assertTrue(
                (artifacts / "live-desktop-idle-inhibitor-acquire.txt").is_file()
            )
            self.assertTrue(
                (artifacts / "live-desktop-idle-inhibitor-release.txt").is_file()
            )

            console.run.side_effect = [
                CommandResult("inhibitor active\n", 0),
                ProtocolError("serial disconnected"),
            ]
            with self.assertRaisesRegex(TestFailure, "installer failure"):
                with _inhibit_desktop_idle(
                    console, "live", artifacts, artifact_prefix="live-"
                ):
                    raise TestFailure("installer failure")

    def test_idle_inhibitor_uses_extended_gdbus_and_serial_timeouts(self):
        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            console = Mock()
            console.run.side_effect = [
                CommandResult("inhibitor active\n", 0),
                CommandResult("", 0),
            ]
            with _inhibit_desktop_idle(
                console, "live", artifacts, artifact_prefix="live-"
            ):
                pass
            acquire_call = console.run.call_args_list[0]
            self.assertGreaterEqual(acquire_call.kwargs["timeout"], 120)
            self.assertIn("--timeout=60", acquire_call.args[0])

    def test_run_installer_driver_inhibits_live_desktop_idle(self):
        source = (ROOT / "business/install/phases.py").read_text(encoding="utf-8")
        driver = source.split("def _run_installer_driver", 1)[1].split("def ", 1)[0]
        self.assertIn(
            '_inhibit_desktop_idle(\n            vm.serial, user, artifacts, artifact_prefix="live-"',
            driver,
        )

    def test_gdm_login_scales_timeout_to_360s_only_under_tcg(self):
        for acceleration, expected_deadline in (("kvm", 120.0), ("tcg,thread=multi", 360.0)):
            with self.subTest(acceleration=acceleration):
                clock = [0.0]
                serial = Mock()
                serial.run.return_value = CommandResult("inactive\n", 0)
                vm = SimpleNamespace(
                    serial=serial,
                    qmp=Mock(),
                    config=SimpleNamespace(acceleration=acceleration),
                )
                with (
                    patch("business.install.guest.GuestUiDriver.upload"),
                    patch("business.install.guest._gdm_user_optional", return_value=""),
                    patch("business.install.guest._graphical_user_optional", return_value=""),
                    patch("business.install.guest.time.monotonic", side_effect=lambda: clock[0]),
                    patch(
                        "business.install.guest.time.sleep",
                        side_effect=lambda s: clock.__setitem__(0, clock[0] + s),
                    ),
                ):
                    with self.assertRaisesRegex(TestFailure, "Could not log"):
                        _login_gdm(vm, "anduinostest", "secret", timeout=120)
                self.assertEqual(expected_deadline, clock[0])

    def test_gdm_login_over_ssh_scales_timeout_to_360s_only_under_tcg(self):
        for acceleration, expected_deadline in (("kvm", 120.0), ("tcg", 360.0)):
            with self.subTest(acceleration=acceleration):
                clock = [0.0]
                runner = object.__new__(LifecycleChecks)
                runner.username = "acceptance"
                runner.password = "secret"
                runner._ssh = Mock(return_value="")
                vm = SimpleNamespace(
                    qmp=SimpleNamespace(send_key=Mock(), type_text=Mock()),
                    serial=SimpleNamespace(capture_output=lambda: __import__("contextlib").nullcontext()),
                    config=SimpleNamespace(acceleration=acceleration),
                )
                with (
                    patch("business.desktop.lifecycle.time.monotonic", side_effect=lambda: clock[0]),
                    patch(
                        "business.desktop.lifecycle.time.sleep",
                        side_effect=lambda s: clock.__setitem__(0, clock[0] + s),
                    ),
                ):
                    with self.assertRaisesRegex(TestFailure, "did not start after GDM login"):
                        runner._login_gdm_over_ssh(vm, Path("/tmp/key"), timeout=120)
                self.assertEqual(expected_deadline, clock[0])

    def test_font_rendering_cleans_up_fixture_even_when_driver_or_assertion_fails(self):
        runner = object.__new__(InstallationContracts)
        runner.defaults = SimpleNamespace(username="anduinostest")
        runner.status = Mock()
        runner.driver = SimpleNamespace(upload=Mock())
        commands: list[str] = []
        serial = Mock()

        def fake_run(command, **_kwargs):
            commands.append(command)
            return CommandResult("", 1)

        serial.run.side_effect = fake_run
        vm = SimpleNamespace(serial=serial, screenshot=Mock())
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("business.install.contracts._retrieve_tree"),
                patch("business.install.contracts._retrieve_file"),
            ):
                with self.assertRaisesRegex(TestFailure, "GTK font rendering fixture failed"):
                    runner._exercise_font_rendering(vm, SimpleNamespace(id="desktop-contracts"), Path(directory))

        self.assertTrue(
            any("pkill -f '/run/anduinos-acceptance-fonts/font_fixture.py'" in cmd for cmd in commands)
        )

    def test_wait_for_display_mode_scales_timeout_to_120s_under_tcg(self):
        for acceleration, expected_deadline in (("kvm", 45.0), ("tcg", 120.0)):
            with self.subTest(acceleration=acceleration):
                clock = [0.0]
                runner = object.__new__(DesktopIntegrationChecks)
                runner.defaults = SimpleNamespace(username="anduinostest")
                runner.status = Mock()
                serial = Mock()
                serial.run.return_value = CommandResult("Current mode 1280x800@60.0", 0)
                vm = SimpleNamespace(
                    serial=serial,
                    config=SimpleNamespace(acceleration=acceleration),
                )
                with (
                    patch("business.install.desktop.time.monotonic", side_effect=lambda: clock[0]),
                    patch(
                        "business.install.desktop.time.sleep",
                        side_effect=lambda s: clock.__setitem__(0, clock[0] + s),
                    ),
                ):
                    with self.assertRaisesRegex(TestFailure, "changed current mode"):
                        runner._wait_for_display_mode(vm, (1280, 800))
                self.assertEqual(expected_deadline, clock[0])

    def test_select_ext4_root_waits_for_dropdown_choices_and_collapsed_value(self):
        ns = _load_ui_functions("assertions/guest/ui/coexistence.py", "select_ext4_root")
        clock = [0.0]
        combo = SimpleNamespace(label="combo")
        menu_item = SimpleNamespace(label="ext4 (classic)")
        events: list[tuple[str, dict[str, object]]] = []
        choice_polls = [0]
        display_polls = [0]

        def visible_nodes():
            choice_polls[0] += 1
            return [combo, menu_item] if choice_polls[0] >= 4 else [combo]

        def dropdown_display_text(node):
            if node is not combo:
                return ()
            if not any(kind == "qmp-key" and kw.get("key") == "ret" for kind, kw in events):
                return ("Btrfs (recommended)",)
            display_polls[0] += 1
            return () if display_polls[0] < 3 else ("ext4 (classic)",)

        ns.update(
            {
                "time": SimpleNamespace(
                    monotonic=lambda: clock[0],
                    sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                ),
                "visible_nodes": visible_nodes,
                "role": lambda item: "combo box" if item is combo else "menu item",
                "name": lambda item: item.label,
                "in_storage_editor": lambda item: item is combo,
                "dropdown_display_text": dropdown_display_text,
                "accessible_identity": lambda item: ("bus", "/node") if item is combo else None,
                "focus_within": lambda item: item is combo,
                "event": lambda kind, **kw: events.append((kind, kw)),
                "UiFailure": RuntimeError,
            }
        )

        ns["select_ext4_root"]()
        keys = [kw["key"] for kind, kw in events if kind == "qmp-key"]
        self.assertEqual(["spc", "home", "down", "ret"], keys)
        self.assertEqual("coexistence-ext4-root-selected", events[-1][0])

    def test_select_ext4_root_fails_when_dropdown_choices_never_appear(self):
        ns = _load_ui_functions("assertions/guest/ui/coexistence.py", "select_ext4_root")
        clock = [0.0]
        combo = SimpleNamespace(label="combo")
        ns.update(
            {
                "time": SimpleNamespace(
                    monotonic=lambda: clock[0],
                    sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                ),
                "visible_nodes": lambda: [combo],
                "role": lambda _item: "combo box",
                "name": lambda item: item.label,
                "in_storage_editor": lambda item: item is combo,
                "dropdown_display_text": lambda _node: ("Btrfs (recommended)",),
                "accessible_identity": lambda item: ("bus", "/node"),
                "focus_within": lambda item: item is combo,
                "event": Mock(),
                "UiFailure": RuntimeError,
            }
        )

        with self.assertRaisesRegex(RuntimeError, "ext4 root option was not exposed"):
            ns["select_ext4_root"]()

    def test_live_notifications_accepts_extended_dialog_attempts_for_non_kvm(self):
        from assertions.notifications import assert_live_notifications_quiet

        quiet = json.dumps(
            {
                "complete": True,
                "seconds": 10.1,
                "notifications": [],
                "error": None,
                "software_update_check_notice": {"title": "t", "body": "b"},
            }
        )
        console = Mock()
        console.timeout = 120
        console.run.side_effect = [
            CommandResult("shell-pid=42\n", 0),
            *[CommandResult('{"ready":false}', 1)] * 4,
            CommandResult(json.dumps({"ready": True, "expected_prompt": "run-dialog", "expected_text": ""}), 0),
            CommandResult(json.dumps({"ready": True, "expected_prompt": "run-dialog", "expected_text": "lg"}), 0),
            CommandResult(json.dumps({"ready": True, "expected_prompt": "looking-glass", "expected_text": ""}), 0),
            CommandResult(
                json.dumps(
                    {
                        "ready": True,
                        "expected_prompt": "looking-glass",
                        "expected_text": 'import("file:///tmp/anduinos-live-notifications.mjs")',
                    }
                ),
                0,
            ),
            CommandResult(quiet, 0),
            CommandResult("42", 0),
            CommandResult("", 0),
        ]
        qmp = Mock()
        with tempfile.TemporaryDirectory() as directory:
            assert_live_notifications_quiet(
                console,
                qmp,
                Path(directory),
                dialog_attempts=8,
                input_sources_attempts=120,
            )
        self.assertEqual(5, sum(call.args[0] == "alt-f2" for call in qmp.send_key.call_args_list))
        prereq_call = console.run.call_args_list[0]
        self.assertIn("for attempt in $(seq 1 120)", prereq_call.args[0])
        self.assertGreaterEqual(prereq_call.kwargs["timeout"], 390)

    def test_run_live_phase_passes_extended_dialog_attempts_for_tcg(self):
        from framework.model import Architecture, LiveMode, Network

        for acceleration, expected_attempts, expected_input_attempts in (
            ("tcg", 8, 120),
            ("kvm", 3, 30),
        ):
            with self.subTest(acceleration=acceleration):
                runner = InstallationPhases()
                runner.defaults = SimpleNamespace()
                runner.inspection = SimpleNamespace(version="2.0.7", codename="resolute")
                runner.options = SimpleNamespace(boot_timeout_seconds=120)
                runner.status = Mock()
                runner._check = lambda *_a, **_kw: __import__("contextlib").nullcontext()
                runner._assert_grub_regional_contract = Mock(return_value="entry")
                runner._boot_live_session = Mock()
                runner._create_persistent_live_sentinel = Mock()
                runner._assert_temporary_live_overlay = Mock()
                runner._run_installer_driver = Mock(return_value=None)
                runner._show_target_grub_once = Mock(return_value="boot-files")
                runner._assert_live_cleanup = Mock()
                vm = SimpleNamespace(
                    config=SimpleNamespace(acceleration=acceleration, firmware=SimpleNamespace(is_uefi=False)),
                    serial=Mock(),
                    qmp=Mock(),
                    screenshot=Mock(),
                    wait=Mock(),
                    stop=Mock(),
                )
                scenario = SimpleNamespace(
                    id="s1",
                    live_mode=LiveMode.TEMPORARY,
                    network=Network.OFFLINE,
                    storage_mode=SimpleNamespace(coexistence=False),
                    firmware=SimpleNamespace(is_uefi=False),
                    boot_entry_loss=False,
                    mok_enrollment=False,
                    locale="zh_CN.UTF-8",
                    timezone="UTC",
                    keyboard="us",
                )
                with tempfile.TemporaryDirectory() as directory:
                    with (
                        patch("business.install.phases.scenario_live_region", return_value=SimpleNamespace(locale="zh_CN.UTF-8", timezone="UTC", keyboard="us")),
                        patch("business.install.phases.assert_live_identity"),
                        patch("business.install.phases.assert_live_notifications_quiet") as notif_mock,
                        patch("business.install.phases.assert_live_environment"),
                        patch("business.install.phases.assert_system_release"),
                        patch("business.install.phases.assert_no_image_junk"),
                        patch("business.install.phases.assert_live_region"),
                    ):
                        runner._run_live_phase(vm, scenario, Path(directory))
                notif_mock.assert_called_once()
                self.assertEqual(expected_attempts, notif_mock.call_args.kwargs["dialog_attempts"])
                self.assertEqual(
                    expected_input_attempts,
                    notif_mock.call_args.kwargs["input_sources_attempts"],
                )

    def test_assert_live_environment_scales_timeout_above_default_120s(self):
        from assertions.install import assert_live_environment
        from framework.model import TestMatrix

        console = Mock()
        console.timeout = 120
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
                session_timeout_seconds=600,
                check_region=False,
            )
        live_env_call = next(
            call
            for call in console.run.call_args_list
            if "initrd_listing=$(lsinitrd /cdrom/LiveOS/initrd)" in call.args[0]
        )
        self.assertGreaterEqual(live_env_call.kwargs["timeout"], 600)

    def test_assert_installed_environment_scales_ready_wait_and_logs_status(self):
        from assertions.install import assert_installed_environment
        from framework.model import Architecture, TestMatrix

        console = Mock()
        console.timeout = 120
        console.run.return_value = CommandResult("", 0)
        scenario = TestMatrix.load(ROOT / "cases/install.json").scenarios[0]
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("assertions.install._assert_boot_packages"),
                patch("assertions.install._assert_about_license_contract"),
                patch("assertions.install._assert_optional_software"),
                patch("assertions.install._assert_automatic_login_configuration"),
                patch("assertions.install._assert_secure_boot"),
                patch("assertions.install._assert_ssh_units"),
            ):
                assert_installed_environment(
                    console,
                    scenario,
                    Architecture.ARM64,
                    "anduinostest",
                    "tt-view-71",
                    Path(directory),
                    session_timeout_seconds=600,
                )
        script = console.run.call_args_list[0].args[0]
        self.assertIn("for _ in $(seq 1 600); do", script)
        self.assertIn("systemctl --no-pager --full status graphical.target gdm.service", script)
        self.assertGreaterEqual(console.run.call_args_list[0].kwargs["timeout"], 720)

    def test_application_scope_limits_visible_nodes_and_save_log_restores_desktop(self):
        core_source = ROOT / "assertions/guest/ui/core.py"
        core_tree = ast.parse(core_source.read_text(encoding="utf-8"))
        selected = [
            node
            for node in core_tree.body
            if (isinstance(node, ast.ClassDef) and node.name == "_ApplicationScope")
            or (
                isinstance(node, ast.FunctionDef)
                and node.name in {
                    "_normalize_application_scope",
                    "set_default_application_scope",
                    "application_scope",
                    "visible_nodes",
                }
            )
        ]
        ns: dict[str, object] = {
            "_DEFAULT_APPLICATION_SCOPE": None,
            "_SCOPED_APPLICATIONS": [],
            "desktop_visible_nodes": Mock(return_value=("shell-node",)),
            "visible_applications_nodes": Mock(return_value=("installer-node",)),
        }
        exec(compile(ast.Module(body=selected, type_ignores=[]), str(core_source), "exec"), ns)
        ns["set_default_application_scope"]("main.py")
        self.assertEqual(("installer-node",), ns["visible_nodes"]())
        with ns["application_scope"](None):
            self.assertEqual(("shell-node",), ns["visible_nodes"]())
        self.assertEqual(("installer-node",), ns["visible_nodes"]())

        save_source = (ROOT / "assertions/guest/ui/installer.py").read_text(encoding="utf-8")
        save_fn = save_source.split("def save_installer_log", 1)[1].split("def _save_installer_log_desktop", 1)[0]
        self.assertIn("with application_scope(None):", save_fn)

    def test_set_toggle_aborts_useless_atspi_tab_loop_and_scopes_to_app(self):
        ns = _load_ui_functions("assertions/guest/ui/core.py", "set_toggle")
        clock = [0.0]
        state = {"checked": False, "focused": False, "control_calls": 0}
        app_obj = SimpleNamespace(app_name="main.py")
        target_obj = SimpleNamespace(get_application=lambda: app_obj)
        scopes: list[object] = []
        events: list[tuple[str, dict[str, object]]] = []
        synth_calls: list[int] = []

        def fake_control(_key):
            state["control_calls"] += 1
            return target_obj

        def fake_event(kind, **kw):
            events.append((kind, kw))
            if kind == "qmp-key":
                if kw["key"] == "tab":
                    state["focused"] = True
                elif kw["key"] == "spc":
                    state["checked"] = True

        @contextlib.contextmanager
        def fake_scope(value):
            scopes.append(value)
            yield

        ns.update(
            {
                "control": fake_control,
                "enabled": lambda _n: True,
                "checked": lambda _n: state["checked"],
                "event": fake_event,
                "_node_application_name": lambda _n: "main.py",
                "application_scope": fake_scope,
                "time": SimpleNamespace(
                    monotonic=lambda: clock[0],
                    sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                ),
                "action_name": Mock(),
                "action_count": lambda _n: 0,
                "perform_action": lambda _n, _i: False,
                "Atspi": SimpleNamespace(
                    KeySynthType=SimpleNamespace(SYM=0, PRESSRELEASE=1),
                    StateType=SimpleNamespace(FOCUSED=1),
                    generate_keyboard_event=lambda code, *_a: synth_calls.append(code) or True,
                ),
                "has_state": lambda _n, _s: state["focused"],
                "walk": lambda n, **_kw: [n],
                "_focused_node_signatures": lambda: (),
                "role": lambda _n: "check box",
                "UiFailure": RuntimeError,
            }
        )

        ns["set_toggle"]("drivers", True)
        self.assertEqual(["main.py"], scopes)
        # Only 2 synthetic Tab probes before falling back to QMP (instead of 30).
        self.assertEqual([0xFF09, 0xFF09], synth_calls)
        self.assertEqual("qmp-space", events[-1][1]["method"])
        # Skipped useless 2s waits when action/grab_focus failed.
        self.assertLess(clock[0], 1.0)

    def test_set_toggle_waits_for_slow_qmp_tab_and_ignores_transient_focus(self):
        ns = _load_ui_functions("assertions/guest/ui/core.py", "set_toggle")
        clock = [0.0]
        state = {
            "checked": False,
            "focus_owner": "scale",
            "tab_sent_at": None,
            "tab_count": 0,
            "blip_remaining": 1,
        }
        app_obj = SimpleNamespace(app_name="main.py")
        target_obj = SimpleNamespace(get_application=lambda: app_obj)
        events: list[tuple[str, dict[str, object]]] = []

        def advance(seconds: float) -> None:
            clock[0] += seconds
            # Simulate a slow TCG guest where each QMP Tab takes 0.9s (> 0.35s)
            # to move focus through Mutter/GTK/AT-SPI.
            if (
                state["tab_sent_at"] is not None
                and clock[0] - state["tab_sent_at"] >= 0.85
            ):
                state["tab_sent_at"] = None
                state["tab_count"] += 1
                state["focus_owner"] = (
                    "size_spin" if state["tab_count"] == 1 else "resize_backup"
                )

        def fake_has_state(_n, _s):
            # Inject a single transient false-positive FOCUSED sample while
            # size_spin actually holds focus; set_toggle must NOT send spc.
            if state["focus_owner"] == "size_spin" and state["blip_remaining"] > 0:
                state["blip_remaining"] -= 1
                return True
            return state["focus_owner"] == "resize_backup"

        def fake_event(kind, **kw):
            events.append((kind, kw))
            if kind == "qmp-key":
                if kw["key"] == "tab":
                    # A second tab while one is still in flight would indicate
                    # pipelining; assert the previous tab already landed.
                    self.assertIsNone(state["tab_sent_at"])
                    state["tab_sent_at"] = clock[0]
                elif kw["key"] == "spc":
                    self.assertEqual("resize_backup", state["focus_owner"])
                    state["checked"] = True

        @contextlib.contextmanager
        def fake_scope(_value):
            yield

        ns.update(
            {
                "control": lambda _k: target_obj,
                "enabled": lambda _n: True,
                "checked": lambda _n: state["checked"],
                "event": fake_event,
                "_node_application_name": lambda _n: "main.py",
                "application_scope": fake_scope,
                "time": SimpleNamespace(monotonic=lambda: clock[0], sleep=advance),
                "action_name": Mock(),
                "action_count": lambda _n: 0,
                "perform_action": lambda _n, _i: False,
                "Atspi": SimpleNamespace(
                    KeySynthType=SimpleNamespace(SYM=0, PRESSRELEASE=1),
                    StateType=SimpleNamespace(FOCUSED=1),
                    generate_keyboard_event=lambda *_a: False,
                ),
                "has_state": fake_has_state,
                "walk": lambda n, **_kw: [n],
                "_focused_node_signatures": lambda: (("widget", state["focus_owner"]),),
                "role": lambda _n: "check box",
                "UiFailure": RuntimeError,
            }
        )

        ns["set_toggle"]("resize_backup", True)
        qmp_keys = [kw["key"] for kind, kw in events if kind == "qmp-key"]
        self.assertEqual(["tab", "tab", "spc"], qmp_keys)
        self.assertEqual("qmp-space", events[-1][1]["method"])

    def test_set_toggle_settles_async_grab_focus_before_sending_qmp_tab(self):
        ns = _load_ui_functions("assertions/guest/ui/core.py", "set_toggle")
        clock = [0.0]
        state = {"checked": False, "grabbed_at": None}
        app_obj = SimpleNamespace(app_name="main.py")

        def fake_grab_focus():
            state["grabbed_at"] = clock[0]
            return True

        target_obj = SimpleNamespace(
            get_application=lambda: app_obj,
            grab_focus=fake_grab_focus,
        )
        events: list[tuple[str, dict[str, object]]] = []

        def fake_has_state(_n, _s):
            return (
                state["grabbed_at"] is not None
                and clock[0] - state["grabbed_at"] >= 0.15
            )

        def fake_event(kind, **kw):
            events.append((kind, kw))
            if kind == "qmp-key" and kw["key"] == "spc":
                state["checked"] = True

        @contextlib.contextmanager
        def fake_scope(_value):
            yield

        ns.update(
            {
                "control": lambda _k: target_obj,
                "enabled": lambda _n: True,
                "checked": lambda _n: state["checked"],
                "event": fake_event,
                "_node_application_name": lambda _n: "main.py",
                "application_scope": fake_scope,
                "time": SimpleNamespace(
                    monotonic=lambda: clock[0],
                    sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                ),
                "action_name": Mock(),
                "action_count": lambda _n: 0,
                "perform_action": lambda _n, _i: False,
                "Atspi": SimpleNamespace(
                    KeySynthType=SimpleNamespace(SYM=0, PRESSRELEASE=1),
                    StateType=SimpleNamespace(FOCUSED=1),
                    generate_keyboard_event=lambda *_a: False,
                ),
                "has_state": fake_has_state,
                "walk": lambda n, **_kw: [n],
                "_focused_node_signatures": lambda: (("check box", "target"),),
                "role": lambda _n: "check box",
                "UiFailure": RuntimeError,
            }
        )

        ns["set_toggle"]("resize_backup", True)
        qmp_keys = [kw["key"] for kind, kw in events if kind == "qmp-key"]
        self.assertEqual(["spc"], qmp_keys)


    def test_click_exact_name_waits_without_tab_when_target_not_yet_listed(self):
        ns = _load_ui_functions("assertions/guest/ui/core.py", "click_exact_name")
        clock = [0.0]
        target = SimpleNamespace(label="AnduinOS-Acceptance-WiFi")
        calls = [0]
        events: list[tuple[str, dict[str, object]]] = []

        def fake_visible_app(_app):
            calls[0] += 1
            return () if calls[0] <= 2 else (target,)

        ns.update(
            {
                "time": SimpleNamespace(
                    monotonic=lambda: clock[0],
                    sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                ),
                "visible_application_nodes": fake_visible_app,
                "visible_nodes": Mock(side_effect=AssertionError("unexpected")),
                "name": lambda item: item.label,
                "role": lambda _item: "list item",
                "focus_within": lambda item: item is target,
                "event": lambda kind, **kw: events.append((kind, kw)),
                "UiFailure": RuntimeError,
            }
        )

        ns["click_exact_name"](
            "AnduinOS-Acceptance-WiFi",
            timeout=10,
            application_name="main.py",
        )
        tab_events = [e for e in events if e[0] == "qmp-key" and e[1].get("key") == "tab"]
        self.assertEqual([], tab_events)
        self.assertEqual("activate-exact", events[-1][0])

    def test_connect_wifi_from_installer_refreshes_when_ssid_missing(self):
        ns = _load_ui_functions(
            "assertions/guest/ui/installer.py", "connect_wifi_from_installer"
        )
        clock = [0.0]
        app_node = SimpleNamespace(app_name="main.py")
        network_node = SimpleNamespace(get_application=lambda: app_node)
        refresh_btn = SimpleNamespace(tag="refresh")
        wifi_row = SimpleNamespace(get_parent=lambda: None)
        connected_leaf = SimpleNamespace()
        refresh_clicks = []
        scan_count = [0]
        nmcli_calls = iter(
            [
                SimpleNamespace(stdout="uuid-1:802-11-wireless:wlan0\n"),
                SimpleNamespace(stdout="100 (connected)\n"),
                SimpleNamespace(stdout="\tSSID: AnduinOS-Acceptance-WiFi\n"),
            ]
        )

        def fake_visible_app(_app):
            scan_count[0] += 1
            return (wifi_row,) if refresh_clicks else ()

        ns.update(
            {
                "UiFailure": RuntimeError,
                "find": lambda key, **_kw: network_node,
                "visible_application_nodes": fake_visible_app,
                "visible_nodes": lambda: [wifi_row],
                "walk": lambda _n, **_kw: [connected_leaf],
                "name": lambda item: (
                    item.app_name
                    if item is app_node
                    else ("Connected" if item is connected_leaf else "AnduinOS-Acceptance-WiFi")
                ),
                "find_optional": lambda key, *_a: refresh_btn if key == "refresh_wifi" else None,
                "enabled": lambda node: node is refresh_btn,
                "perform_named_activation": lambda node: refresh_clicks.append(node) or "click",
                "click_exact_name": Mock(),
                "request_wifi_secret": Mock(),
                "click": Mock(),
                "time": SimpleNamespace(
                    monotonic=lambda: clock[0],
                    sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                ),
                "subprocess": SimpleNamespace(
                    run=lambda *_a, **_kw: next(nmcli_calls),
                    PIPE=object(),
                    DEVNULL=object(),
                ),
                "re": __import__("re"),
                "aliases": lambda _k: ("Connected",),
                "event": Mock(),
                "dump_accessibility": Mock(),
                "Path": Path,
            }
        )

        with tempfile.TemporaryDirectory() as directory:
            ns["connect_wifi_from_installer"](
                {"wifi_ssid": "AnduinOS-Acceptance-WiFi", "wifi_password_length": 12},
                Path(directory),
            )
        self.assertEqual([refresh_btn], refresh_clicks)
        ns["click_exact_name"].assert_called_once()

    def test_assert_step_completed_retries_after_modal_dismissal(self):
        ns = _load_ui_functions(
            "assertions/guest/ui/installer.py", "assert_step_completed"
        )
        clock = [0.0]
        calls = [0]
        check_node = SimpleNamespace(text="✓")
        step_node = SimpleNamespace(text="Install hardware drivers")
        events: list[tuple[str, dict[str, object]]] = []

        def fake_visible_nodes():
            calls[0] += 1
            if calls[0] <= 2:
                return ()
            return (check_node, step_node)

        ns.update(
            {
                "time": SimpleNamespace(
                    monotonic=lambda: clock[0],
                    sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                ),
                "visible_nodes": fake_visible_nodes,
                "name": lambda item: item.text,
                "matches": lambda item, cands: item.text in cands,
                "aliases": lambda _k: ("Install hardware drivers",),
                "event": lambda kind, **kw: events.append((kind, kw)),
                "UiFailure": RuntimeError,
            }
        )

        ns["assert_step_completed"]("driver_step", timeout=5.0)
        self.assertEqual(3, calls[0])
        self.assertEqual([("step-complete", {"step": "driver_step"})], events)

    def test_desktop_command_uses_extended_gdbus_timeout(self):
        from business.install.guest import _desktop_command

        cmd = _desktop_command("live", ("echo", "ok"))
        self.assertIn("gdbus call --session --timeout=60 --dest org.a11y.Bus", cmd)


    def test_acceleration_helpers_handle_kvm_tcg_and_partial_mocks(self):
        self.assertTrue(is_kvm_vm(SimpleNamespace(config=SimpleNamespace(acceleration="kvm"))))
        self.assertFalse(is_kvm_vm(SimpleNamespace(config=SimpleNamespace(acceleration="tcg"))))
        self.assertFalse(
            is_kvm_vm(SimpleNamespace(config=SimpleNamespace(acceleration="tcg,thread=multi")))
        )
        self.assertTrue(is_kvm_vm(SimpleNamespace()))
        self.assertTrue(is_kvm_vm(SimpleNamespace(config=None)))
        self.assertEqual(
            360,
            scale_for_acceleration(
                SimpleNamespace(config=SimpleNamespace(acceleration="kvm")),
                kvm=360,
                non_kvm=720,
            ),
        )
        self.assertEqual(
            720,
            scale_for_acceleration(
                SimpleNamespace(config=SimpleNamespace(acceleration="tcg,thread=multi")),
                kvm=360,
                non_kvm=720,
            ),
        )

    def test_launch_looking_glass_module_scales_dialog_timeout_and_imports_module(self):
        for acceleration, expected_timeout in (("kvm", 5), ("tcg,thread=multi", 30)):
            with self.subTest(acceleration=acceleration), tempfile.TemporaryDirectory() as tmp:
                artifacts = Path(tmp)
                serial = Mock()
                qmp = Mock()
                vm = SimpleNamespace(
                    config=SimpleNamespace(acceleration=acceleration),
                    serial=serial,
                    qmp=qmp,
                )
                with patch("assertions.notifications._wait_shell_prompt", return_value=True) as wait_mock:
                    _launch_looking_glass_module(
                        vm,
                        framework_root=ROOT,
                        username="anduin",
                        artifacts=artifacts,
                        module_path="/tmp/demo.mjs",
                        evidence_name="demo-ui.jsonl",
                        label="Demo",
                    )
                first_call = wait_mock.call_args_list[0]
                self.assertEqual("run-dialog", first_call.args[2])
                self.assertEqual(expected_timeout, first_call.kwargs["timeout"])
                self.assertEqual("demo-ui.jsonl", first_call.kwargs["evidence_name"])
                qmp.type_text.assert_any_call('import("file:///tmp/demo.mjs")', interval=0.05)

        with tempfile.TemporaryDirectory() as tmp:
            vm = SimpleNamespace(
                config=SimpleNamespace(acceleration="tcg"),
                serial=Mock(),
                qmp=Mock(),
            )
            with patch("assertions.notifications._wait_shell_prompt", return_value=False):
                with self.assertRaisesRegex(TestFailure, "Demo Run dialog never became ready"):
                    _launch_looking_glass_module(
                        vm,
                        framework_root=ROOT,
                        username="anduin",
                        artifacts=Path(tmp),
                        module_path="/tmp/demo.mjs",
                        evidence_name="demo-ui.jsonl",
                        label="Demo",
                    )
            self.assertEqual(
                3,
                sum(call.args[0] == "alt-f2" for call in vm.qmp.send_key.call_args_list),
            )

    def test_snapshots_manager_scales_serial_timeout_under_tcg(self):
        for acceleration, expected_timeout in (("kvm", 360), ("tcg,thread=multi", 720)):
            with self.subTest(acceleration=acceleration), tempfile.TemporaryDirectory() as tmp:
                artifacts = Path(tmp)
                serial = Mock()
                serial.run.side_effect = [
                    CommandResult("", 0),
                    CommandResult('{"event": "snapshots-manager"}\n', 0),
                ]
                vm = SimpleNamespace(
                    config=SimpleNamespace(acceleration=acceleration),
                    serial=serial,
                )
                harness = SimpleNamespace(
                    status=Mock(),
                    driver=Mock(),
                    defaults=SimpleNamespace(username="anduin"),
                )
                scenario = SimpleNamespace(id="btrfs-case")
                with (
                    patch("business.install.access._retrieve_tree"),
                    patch("business.install.access._retrieve_file"),
                ):
                    AccessChecks._exercise_snapshots_manager(harness, vm, scenario, artifacts)

                snapshots_call = serial.run.call_args_list[1]
                self.assertIn("snapshots-manager", snapshots_call.args[0])
                self.assertEqual(expected_timeout, snapshots_call.kwargs["timeout"])
                self.assertIs(False, snapshots_call.kwargs["check"])

    def test_fallback_boot_assertion_waits_for_local_fs_and_esp_mount(self):
        with tempfile.TemporaryDirectory() as tmp:
            artifacts = Path(tmp)
            serial = Mock()
            serial.run.return_value = CommandResult('{"boot_current": "Boot0001"}\n', 0)
            vm = SimpleNamespace(serial=serial)
            harness = SimpleNamespace(_check_note=Mock())
            scenario = SimpleNamespace(id="fallback-case")

            BootChecks._assert_fallback_boot(harness, vm, scenario, artifacts)

            script = serial.run.call_args.args[0]
            self.assertIn("systemctl is-active --quiet local-fs.target", script)
            self.assertIn("findmnt -no SOURCE /boot/efi", script)
            self.assertEqual(120, serial.run.call_args.kwargs["timeout"])
            self.assertIn("Boot0001", (artifacts / "uefi-entry-loss-recovery.txt").read_text(encoding="utf-8"))
            harness._check_note.assert_called_once()

            serial.run.return_value = CommandResult("efibootmgr failed", 1)
            with self.assertRaisesRegex(TestFailure, "Default firmware fallback boot is not healthy"):
                BootChecks._assert_fallback_boot(harness, vm, scenario, artifacts)

    def test_installer_completion_allows_extended_atspi_settle_after_output_toggle(self):
        ns = _load_ui_functions("assertions/guest/ui/installer.py", "install")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            evidence = root / "evidence"
            evidence.mkdir()
            fake_home = root / "home"
            fake_home.mkdir()

            clock = [0.0]
            clicks: list[str] = []
            finds: list[tuple[str, float | None]] = []
            events: list[tuple[str, dict[str, object]]] = []
            disk_child = SimpleNamespace(label="/dev/vda · 40 GiB", role="label")
            disk_button = SimpleNamespace(
                label="disk-row",
                role="toggle button",
                is_action=lambda: True,
                children=(disk_child,),
            )
            disk_selected = [False]

            def fake_visible_nodes():
                return () if disk_selected[0] else (disk_button,)

            def fake_perform_action(_node, _index):
                disk_selected[0] = True
                return True

            def fake_find(key, timeout=None, **_kwargs):
                finds.append((key, timeout))
                return SimpleNamespace(label=key)

            def fake_save_log(destination, _evidence):
                destination.write_text("install completed cleanly\n", encoding="utf-8")

            candidates_iter = iter(
                (
                    SimpleNamespace(label="keyboard"),
                    SimpleNamespace(label="disk"),
                    SimpleNamespace(label="summary"),
                )
            )
            ns.update(
                {
                    "Path": Path,
                    "re": __import__("re"),
                    "time": SimpleNamespace(
                        monotonic=lambda: clock[0],
                        sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                    ),
                    "ALIASES": {
                        "keyboard": ("keyboard",),
                        "firmware_complete": ("firmware_complete",),
                        "edition": ("edition",),
                        "disk": ("disk",),
                        "software_sources": ("software_sources",),
                        "summary": ("summary",),
                        "complete_tab": ("complete_tab",),
                    },
                    "UiFailure": RuntimeError,
                    "launch_installer": Mock(),
                    "choose_chinese": Mock(),
                    "click": lambda key, **_kw: clicks.append(key),
                    "click_button": lambda key, **_kw: clicks.append(key),
                    "find": fake_find,
                    "find_candidates": lambda *_a, **_kw: next(candidates_iter),
                    "find_optional": lambda key, *_a, **_kw: (
                        SimpleNamespace(label="complete") if key == "complete" else None
                    ),
                    "matches": lambda node, cands: node.label in cands,
                    "wait_page": Mock(),
                    "assert_toggle": Mock(),
                    "set_toggle": Mock(),
                    "set_text": Mock(),
                    "visible_nodes": fake_visible_nodes,
                    "action_count": lambda _node: 1,
                    "role": lambda node: getattr(node, "role", ""),
                    "walk": lambda node, **_kw: getattr(node, "children", ()),
                    "name": lambda node: getattr(node, "label", ""),
                    "semantic_name": lambda value: value.strip().lower(),
                    "aliases": lambda key: (key,),
                    "perform_action": fake_perform_action,
                    "confirm_supported_disk_capacity": Mock(),
                    "assert_automatic_disk_layout": Mock(),
                    "confirm_unencrypted_installation": Mock(),
                    "assert_summary_plan": Mock(),
                    "request_dialog_focused_activation": Mock(),
                    "show_installer_output": Mock(),
                    "wait_step_started": Mock(),
                    "save_installer_log": fake_save_log,
                    "dump_accessibility": Mock(),
                    "event": lambda kind, **kw: events.append((kind, kw)),
                }
            )
            config = {
                "firmware": "uefi-sb",
                "network": "offline",
                "rime": False,
                "online_features": False,
                "filesystem": "ext4",
                "storage_mode": "automatic",
                "encrypted": False,
                "full_name": "Anduin",
                "username": "anduin",
                "password": "secret",
                "hostname": "anduinos",
                "passwordless_sudo": False,
                "automatic_login": False,
                "ssh": "disabled",
                "install_timeout_seconds": 30,
            }
            with patch.object(Path, "home", return_value=fake_home):
                ns["install"](config, evidence)

            self.assertEqual("output_tab", clicks[-1])
            self.assertEqual(("complete", 120), finds[-1])
            self.assertEqual(("installation-complete", {}), events[-1])

    def test_secure_boot_first_boot_scales_ui_timeout_under_tcg(self):
        for acceleration, expected_timeout in (("kvm", 180), ("tcg,thread=multi", 360)):
            with self.subTest(acceleration=acceleration), tempfile.TemporaryDirectory() as tmp:
                artifacts = Path(tmp)
                serial = Mock()
                serial.run.side_effect = [
                    CommandResult("", 0),
                    CommandResult("signing-ready=ok\n", 0),
                    CommandResult('{"event": "secure-boot-green"}\n', 0),
                ]
                vm = SimpleNamespace(
                    config=SimpleNamespace(acceleration=acceleration),
                    serial=serial,
                    screenshot=Mock(),
                )
                harness = SimpleNamespace(
                    driver=Mock(),
                    defaults=SimpleNamespace(username="anduin"),
                    _check_note=Mock(),
                )
                scenario = SimpleNamespace(id="sb-case")
                with patch("business.install.boot._retrieve_tree") as retrieve_mock:
                    BootChecks._assert_secure_boot_first_boot(harness, vm, scenario, artifacts)

                ui_call = serial.run.call_args_list[2]
                self.assertIn("secure-boot-green", ui_call.args[0])
                self.assertEqual(expected_timeout, ui_call.kwargs["timeout"])
                self.assertIs(False, ui_call.kwargs["check"])
                vm.screenshot.assert_called_once_with("secure-boot-first-boot")
                retrieve_mock.assert_called_once()
                harness._check_note.assert_called_once()

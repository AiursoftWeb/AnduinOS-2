"""Unit tests for ARM64 TCG resilience and guest UI/cleanup hardening."""

from __future__ import annotations

import ast
import os
import signal
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from business.desktop.lifecycle import LifecycleChecks
from business.install.contracts import InstallationContracts
from business.install.desktop import DesktopIntegrationChecks
from business.install.guest import _inhibit_desktop_idle, _login_gdm
from business.install.phases import InstallationPhases
from framework.errors import ProtocolError, TestFailure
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
        ns = _load_ui_functions("assertions/guest/ui/installer.py", "launch_installer")
        clock = [0.0]
        welcome_node = SimpleNamespace(
            get_application=lambda: SimpleNamespace(pid=4321)
        )
        optional_calls = [0]

        def find_optional(key, timeout=1.0):
            optional_calls[0] += 1
            return welcome_node if optional_calls[0] >= 3 else None

        popen = Mock()
        ns.update(
            {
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
        ns = _load_ui_functions("assertions/guest/ui/installer.py", "launch_installer")
        clock = [0.0]
        killed: list[tuple[int, int]] = []
        proc_calls = [0]

        def installer_processes():
            proc_calls[0] += 1
            if proc_calls[0] == 1:
                return [(4321, [b"/usr/bin/python3", b"/usr/lib/anduinos-installer-beta/main.py"])]
            return []

        welcome_node = SimpleNamespace(
            get_application=lambda: SimpleNamespace(pid=5678)
        )
        popen = Mock(return_value="spawned")
        ns.update(
            {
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
        self.assertEqual([(4321, signal.SIGTERM)], killed)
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

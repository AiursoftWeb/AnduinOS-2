"""Manual partitioning must survive the installer editor's async rebuilds."""

from __future__ import annotations

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from assertions.guest.ui import coexistence as coexistence_ui
from assertions.guest.ui import installer as installer_ui
from assertions.guest.ui.core import UiFailure

ROOT = Path(__file__).parents[1]
INSTALLER_SOURCE = ROOT / "assertions/guest/ui/installer.py"


def _row(text: str) -> SimpleNamespace:
    return SimpleNamespace(row_text=text)


class AddPartitionVerificationTests(unittest.TestCase):
    @staticmethod
    def _recorder(events):
        return lambda *args, **kwargs: events.append((args, kwargs))

    def test_stale_size_spin_is_verified_removed_and_retried(self):
        """A dropped size request is detected, removed, and retried once."""
        events = []
        wrong_row = _row("111.0 GiB · 1025–114687 MiB")
        good_row = _row("50.0 GiB · 1025–52225 MiB")
        known_rows: set[str] = set()
        with patch.object(coexistence_ui, "focus_partition_creator"), \
                patch.object(coexistence_ui, "set_numeric_value") as set_value, \
                patch.object(coexistence_ui, "click_button") as click, \
                patch.object(coexistence_ui, "partition_row_with_size",
                             side_effect=[None, good_row]) as verify, \
                patch.object(coexistence_ui, "_row_size_labels",
                             side_effect=[[(wrong_row.row_text, wrong_row)], []]), \
                patch.object(coexistence_ui, "remove_partition_row") as remove, \
                patch.object(coexistence_ui, "event",
                             side_effect=self._recorder(events)), \
                patch.object(coexistence_ui, "name",
                             return_value=good_row.row_text):
            coexistence_ui.add_partition_with_size(50 * 1024, known_rows=known_rows)
        self.assertEqual(set_value.call_args_list,
                         [(("partition_size", 50 * 1024),)] * 2)
        self.assertEqual(click.call_args_list, [(("add_partition",),)] * 2)
        remove.assert_called_once_with(wrong_row)
        self.assertEqual(verify.call_count, 2)
        self.assertEqual(events[0][0][0], "add-partition-size-ignored")
        self.assertEqual(events[-1][0][0], "add-partition-verified")
        self.assertIn(good_row.row_text, known_rows)

    def test_unhonored_size_fails_closed_after_bounded_retries(self):
        wrong_row = _row("111.0 GiB · 1025–114687 MiB")
        with patch.object(coexistence_ui, "focus_partition_creator"), \
                patch.object(coexistence_ui, "set_numeric_value"), \
                patch.object(coexistence_ui, "click_button"), \
                patch.object(coexistence_ui, "partition_row_with_size",
                             return_value=None), \
                patch.object(coexistence_ui, "_row_size_labels",
                             return_value=[(wrong_row.row_text, wrong_row)]), \
                patch.object(coexistence_ui, "remove_partition_row") as remove, \
                patch.object(coexistence_ui, "event"), \
                patch.object(coexistence_ui, "time") as fake_time:
            fake_time.monotonic.side_effect = iter([0.0] + [10.0] * 64)
            with self.assertRaises(UiFailure):
                coexistence_ui.add_partition_with_size(50 * 1024,
                                                       known_rows=set())
        self.assertEqual(remove.call_count, 3)

    def test_correct_size_never_removes_any_row(self):
        good_row = _row("1.0 GiB · 1–1025 MiB")
        known_rows: set[str] = set()
        with patch.object(coexistence_ui, "focus_partition_creator"), \
                patch.object(coexistence_ui, "set_numeric_value"), \
                patch.object(coexistence_ui, "click_button"), \
                patch.object(coexistence_ui, "partition_row_with_size",
                             return_value=good_row), \
                patch.object(coexistence_ui, "remove_partition_row") as remove, \
                patch.object(coexistence_ui, "event"), \
                patch.object(coexistence_ui, "name",
                             return_value=good_row.row_text):
            coexistence_ui.add_partition_with_size(1024, known_rows=known_rows)
        remove.assert_not_called()
        self.assertEqual(known_rows, {good_row.row_text})


class SelectExt4RootVerificationTests(unittest.TestCase):
    def test_selection_is_confirmed_by_a_fresh_scan_not_the_stale_node(self):
        events = []
        combo = SimpleNamespace(face=("Btrfs (recommended)", "ext4 (classic)"))
        option = SimpleNamespace(label="ext4（经典版）")
        with patch.object(coexistence_ui, "visible_nodes",
                          side_effect=[[combo], [combo], [combo], [option], [combo]]), \
                patch.object(coexistence_ui, "role",
                             side_effect=lambda node:
                                 "combo box" if hasattr(node, "face") else "label"), \
                patch.object(coexistence_ui, "dropdown_display_text",
                             side_effect=lambda node: node.face), \
                patch.object(coexistence_ui, "accessible_identity",
                             return_value=("bus", "path")), \
                patch.object(coexistence_ui, "in_storage_editor",
                             return_value=True), \
                patch.object(coexistence_ui, "focus_within",
                             side_effect=[False, True]), \
                patch.object(coexistence_ui, "name",
                             side_effect=lambda node: getattr(node, "label", "")), \
                patch.object(coexistence_ui, "event",
                             side_effect=lambda *args, **kwargs:
                                 events.append((args, kwargs))):
            coexistence_ui.select_ext4_root()
        self.assertIn("coexistence-ext4-root-selected",
                      [args[0] for args, _kwargs in events if args])


class ManualSmallDiskWiringTests(unittest.TestCase):
    def test_manual_small_disk_verifies_each_added_partition(self):
        source = INSTALLER_SOURCE
        tree = ast.parse(source.read_text())
        function = next(node for node in tree.body
                        if isinstance(node, ast.FunctionDef)
                        and node.name == "configure_manual_small_disk")
        added = []

        def add_partition_with_size(size_mib, *, known_rows):
            added.append(size_mib)
            known_rows.add(f"{size_mib / 1024:.1f} GiB · 1–1025 MiB")

        namespace = {
            "__name__": "assertions.guest.ui.installer",
            "__package__": "assertions.guest.ui",
            "__spec__": None,
            "Path": SimpleNamespace(home=lambda: Path("/tmp")),
            "assert_toggle": Mock(),
            "enabled": lambda _node: False,
            "control": lambda _key: SimpleNamespace(enabled=True),
            "UiFailure": UiFailure,
            "event": Mock(),
            "set_toggle": Mock(),
            "click": Mock(),
            "wait_page": Mock(),
            "find": Mock(),
            "find_optional": Mock(return_value=None),
            "dump_accessibility": Mock(),
            "assert_automatic_disk_layout": Mock(),
            "confirm_unencrypted_installation": Mock(),
        }
        with patch.object(coexistence_ui, "add_partition_with_size",
                          side_effect=add_partition_with_size):
            exec(compile(ast.Module(body=[function], type_ignores=[]),
                         str(source), "exec"), namespace)
            namespace["configure_manual_small_disk"](
                {"disk_gib": 23}, Path("/tmp/evidence")
            )
        self.assertEqual(added, [1024, 21 * 1024])
        clicked = [call.args[0] for call in namespace["click"].call_args_list]
        self.assertNotIn("edit_storage", clicked)

    def test_manual_small_disk_clicks_edit_tab_on_legacy_two_tab_layout(self):
        source = INSTALLER_SOURCE
        tree = ast.parse(source.read_text())
        function = next(node for node in tree.body
                        if isinstance(node, ast.FunctionDef)
                        and node.name == "configure_manual_small_disk")
        namespace = {
            "__name__": "assertions.guest.ui.installer",
            "__package__": "assertions.guest.ui",
            "__spec__": None,
            "Path": SimpleNamespace(home=lambda: Path("/tmp")),
            "assert_toggle": Mock(),
            "enabled": lambda _node: False,
            "control": lambda _key: SimpleNamespace(enabled=True),
            "UiFailure": UiFailure,
            "event": Mock(),
            "set_toggle": Mock(),
            "click": Mock(),
            "wait_page": Mock(),
            "find": Mock(),
            "find_optional": Mock(return_value=object()),
            "dump_accessibility": Mock(),
            "assert_automatic_disk_layout": Mock(),
            "confirm_unencrypted_installation": Mock(),
        }
        with patch.object(coexistence_ui, "add_partition_with_size"):
            exec(compile(ast.Module(body=[function], type_ignores=[]),
                         str(source), "exec"), namespace)
            namespace["configure_manual_small_disk"](
                {"disk_gib": 23}, Path("/tmp/evidence")
            )
        clicked = [call.args[0] for call in namespace["click"].call_args_list]
        self.assertIn("edit_storage", clicked)


class StoreSearchRetryTests(unittest.TestCase):
    def test_pre_running_store_registration_retries_activation(self):
        from assertions.guest.ui import shell as shell_ui
        events = []
        detail = SimpleNamespace(label="Inkscape")
        scans = iter([[], [], [detail]])
        with patch.object(shell_ui, "dismiss_initial_setup"), \
                patch.object(shell_ui, "_open_arcmenu_search",
                             return_value=(SimpleNamespace(), SimpleNamespace(),
                                           SimpleNamespace())), \
                patch.object(shell_ui, "visible_nodes",
                             side_effect=lambda: next(scans)), \
                patch.object(shell_ui, "children", return_value=[]), \
                patch.object(shell_ui, "desktop", return_value=SimpleNamespace()), \
                patch.object(shell_ui, "owning_application",
                             return_value="gnome-software"), \
                patch.object(shell_ui, "name",
                             side_effect=lambda node: getattr(node, "label", "")), \
                patch.object(shell_ui, "event",
                             side_effect=lambda *args, **kwargs:
                                 events.append((args, kwargs))), \
                patch.object(shell_ui, "dump_accessibility"), \
                patch.object(shell_ui, "time") as fake_time:
            fake_time.monotonic.side_effect = iter(
                [0.0, 0.0, 130.0, 130.0, 130.5]
            )
            shell_ui.exercise_store_search(Path("/tmp/evidence"), "Inkscape")
        names = [args[0] for args, _kwargs in events if args]
        requests = [kwargs.get("request") for args, kwargs in events
                    if args and args[0] == "qmp-key"
                    and kwargs.get("request") == "store-result-activate"]
        self.assertEqual(len(requests), 2)
        self.assertIn("store-activation-retry", names)
        self.assertIn("store-result-activated", names)
        store_events = [kwargs for args, kwargs in events if args and args[0] == "store-search"]
        self.assertEqual(store_events[0].get("application"), "gnome-software")


if __name__ == "__main__":
    unittest.main()

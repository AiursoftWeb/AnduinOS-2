"""Unit tests for Wave 3-5 snapshot rollback UI adaptation and btrfs-file-history acceptance checks."""

import ast
import inspect
import io
import json
import os
from pathlib import Path
import runpy
import tempfile
import textwrap
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from assertions.desktop import (
    _validate_file_time_machine_events,
    _validate_nautilus_file_history_events,
    _validate_system_file_history_events,
)
from assertions.guest.ui import file_history as guest_file_history
from assertions.guest.ui import files as guest_files
from business.desktop.runner import FeatureSuiteRunner
from framework.errors import TestFailure

ROOT = Path(__file__).resolve().parents[1]


class _FakeNode:
    def __init__(
        self,
        *,
        name: str = "",
        role: str = "panel",
        description: str = "",
        showing: bool = True,
        enabled: bool = True,
        parent=None,
        children=(),
        attrs=None,
    ):
        self._name = name
        self._role = role
        self._description = description
        self._showing = showing
        self._enabled = enabled
        self._parent = parent
        self._children = list(children)
        for child in self._children:
            child._parent = self
        self._attrs = dict(attrs or {})

    def get_name(self):
        return self._name

    def get_role_name(self):
        return self._role

    def get_description(self):
        return self._description

    def get_parent(self):
        return self._parent

    def get_child_count(self):
        return len(self._children)

    def get_child_at_index(self, index):
        return self._children[index]

    def get_attributes(self):
        return self._attrs

    def get_state_set(self):
        return SimpleNamespace(
            contains=lambda state: (
                self._showing
                if state == guest_files.Atspi.StateType.SHOWING
                else (
                    self._enabled
                    if state == guest_files.Atspi.StateType.SENSITIVE
                    else False
                )
            )
        )


class SnapshotRestoreUiAdaptationTests(unittest.TestCase):
    def test_row_rollback_buttons_accepts_wave3_ellipsis_and_legacy_labels(self):
        for label in ("Roll Back…", "回滚…", "Roll Back", "回滚"):
            with self.subTest(label=label):
                btn = _FakeNode(name=label, role="button")
                browse = _FakeNode(name="Browse", role="button")
                hidden = _FakeNode(name=label, role="button", showing=False)
                row = _FakeNode(name="Baseline", role="list item", children=(browse, btn, hidden))
                self.assertEqual([btn], guest_files._row_rollback_buttons(row))

    def test_row_overflow_menu_buttons_prefers_snapshot_actions_and_falls_back_to_toggle(self):
        for label in ("Snapshot Actions", "快照操作"):
            with self.subTest(label=label):
                browse = _FakeNode(name="Browse Files", role="button")
                overflow = _FakeNode(name="", description=label, role="toggle button")
                row = _FakeNode(name="Home Baseline", role="list item", children=(browse, overflow))
                self.assertEqual([overflow], guest_files._row_overflow_menu_buttons(row))

        unnamed_toggle = _FakeNode(name="", role="toggle button")
        browse = _FakeNode(name="Browse Files", role="button")
        row = _FakeNode(name="Home Baseline", role="list item", children=(browse, unnamed_toggle))
        self.assertEqual([unnamed_toggle], guest_files._row_overflow_menu_buttons(row))

        # GTK 4.22 GtkMenuButton exposes an outer "button" wrapper and an inner
        # "toggle button" sharing the same accessible name.
        inner_toggle = _FakeNode(name="快照操作", role="toggle button")
        outer_button = _FakeNode(name="快照操作", role="button", children=(inner_toggle,))
        gtk_row = _FakeNode(
            name="Acceptance Home baseline",
            role="list item",
            children=(_FakeNode(name="浏览文件", role="button"), outer_button),
        )
        self.assertEqual([inner_toggle], guest_files._row_overflow_menu_buttons(gtk_row))

    def test_locate_home_rollback_menu_item_matches_labels_and_gtk422_section_fallback(self):
        for label in ("Roll Back Entire Home…", "回滚整个主目录…"):
            with self.subTest(label=label):
                items = [
                    _FakeNode(name="Rename", role="menu item"),
                    _FakeNode(name=label, role="menu item"),
                    _FakeNode(name="Delete Snapshot", role="menu item"),
                ]
                idx, strategy, observed = guest_files._locate_home_rollback_menu_item(items)
                self.assertEqual((1, "accessible-label", label), (idx, strategy, observed))

        sec0 = _FakeNode(role="panel")
        sec1 = _FakeNode(role="panel")
        sec2 = _FakeNode(role="panel")
        empty_items = [
            _FakeNode(role="menu item", parent=sec0),
            _FakeNode(role="menu item", parent=sec0),
            _FakeNode(role="menu item", parent=sec0),
            _FakeNode(role="menu item", parent=sec0),
            _FakeNode(role="menu item", parent=sec1),
            _FakeNode(role="menu item", parent=sec2),
        ]
        idx, strategy, observed = guest_files._locate_home_rollback_menu_item(empty_items)
        self.assertEqual((4, "popover-section", ""), (idx, strategy, observed))

        empty_items[4]._enabled = False
        with self.assertRaisesRegex(guest_files.UiFailure, "disabled"):
            guest_files._locate_home_rollback_menu_item(empty_items)

        two_section_items = [
            _FakeNode(role="menu item", parent=sec0),
            _FakeNode(role="menu item", parent=sec0),
            _FakeNode(role="menu item", parent=sec0),
            _FakeNode(role="menu item", parent=sec2),
        ]
        with self.assertRaisesRegex(guest_files.UiFailure, "Roll Back Entire Home"):
            guest_files._locate_home_rollback_menu_item(two_section_items)


class NautilusHistoryMenuLocatorTests(unittest.TestCase):
    def test_locate_home_and_system_history_items_by_label_and_gtk422_sections(self):
        for label, candidates in (
            ("Previous Versions…", guest_file_history.NAUTILUS_PREVIOUS_VERSIONS_CANDIDATES),
            ("历史版本…", guest_file_history.NAUTILUS_PREVIOUS_VERSIONS_CANDIDATES),
            ("View System File History…", guest_file_history.NAUTILUS_SYSTEM_FILE_HISTORY_CANDIDATES),
            ("查看系统文件历史…", guest_file_history.NAUTILUS_SYSTEM_FILE_HISTORY_CANDIDATES),
        ):
            with self.subTest(label=label):
                items = [
                    _FakeNode(name="Open", role="menu item"),
                    _FakeNode(name="Copy Path", role="menu item", attrs={"keyshortcuts": "Alt+p"}),
                    _FakeNode(name=label, role="menu item"),
                    _FakeNode(name="Properties", role="menu item", attrs={"keyshortcuts": "Alt+Enter"}),
                ]
                idx, strategy, observed = guest_file_history._locate_nautilus_file_history_item(
                    items, candidates
                )
                self.assertEqual((2, "accessible-label", label), (idx, strategy, observed))

        # GTK 4.22 empty-name fallback on Home (with Delete section before extensions)
        s_open, s_del, s_ext, s_prop = (_FakeNode() for _ in range(4))
        home_items = [
            _FakeNode(role="menu item", parent=s_open),
            _FakeNode(role="menu item", parent=s_del, attrs={"keyshortcuts": "Delete"}),
            _FakeNode(role="menu item", parent=s_ext, attrs={"keyshortcuts": "Alt+p"}),
            _FakeNode(role="menu item", parent=s_ext, attrs={}),
            _FakeNode(role="menu item", parent=s_prop, attrs={"keyshortcuts": "Alt+Enter"}),
        ]
        idx, strategy, observed = guest_file_history._locate_nautilus_file_history_item(
            home_items, guest_file_history.NAUTILUS_PREVIOUS_VERSIONS_CANDIDATES
        )
        self.assertEqual((3, "extensions-section", ""), (idx, strategy, observed))

        # GTK 4.22 empty-name fallback on read-only /etc (no Delete section)
        s_etc_open, s_etc_ext, s_etc_prop = (_FakeNode() for _ in range(3))
        etc_items = [
            _FakeNode(role="menu item", parent=s_etc_open),
            _FakeNode(role="menu item", parent=s_etc_ext, attrs={"keyshortcuts": "Alt+p"}),
            _FakeNode(role="menu item", parent=s_etc_ext, attrs={}),
            _FakeNode(role="menu item", parent=s_etc_prop, attrs={"keyshortcuts": "Alt+Enter"}),
        ]
        idx, strategy, observed = guest_file_history._locate_nautilus_file_history_item(
            etc_items, guest_file_history.NAUTILUS_SYSTEM_FILE_HISTORY_CANDIDATES
        )
        self.assertEqual((2, "extensions-section", ""), (idx, strategy, observed))

    def test_row_open_folder_button_and_system_frame_scoping(self):
        open_btn = _FakeNode(name="", description="打开文件夹", role="button")
        folder_row = _FakeNode(
            name="",
            role="list item",
            children=(_FakeNode(name="anduinos-acceptance-file-history", role="label"), open_btn),
        )
        self.assertIs(open_btn, guest_file_history._row_open_folder_button(folder_row))

        clean_sys_frame = _FakeNode(
            name="系统文件历史",
            role="frame",
            children=(
                _FakeNode(name="导出副本到主目录…", role="button"),
                _FakeNode(name="与运行中系统对比", role="button"),
            ),
        )
        self.assertEqual([], guest_file_history._forbidden_overwrite_controls_in(clean_sys_frame))

        leaky_sys_frame = _FakeNode(
            name="System File History",
            role="frame",
            children=(
                _FakeNode(name="Export Copy to Home…", role="button"),
                _FakeNode(name="Replace Current…", role="button"),
            ),
        )
        self.assertEqual(
            ["Replace Current…"],
            guest_file_history._forbidden_overwrite_controls_in(leaky_sys_frame),
        )


class FileHistoryWorkloadOutcomeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.folder = self.root / "home/tester/anduinos-acceptance-file-history"
        self.folder.mkdir(parents=True)
        self.edited = self.folder / "edited.txt"
        self.deleted = self.folder / "deleted.txt"
        self.keep_live = self.folder / "keep-live.txt"
        self.edited.write_text("live-modified-v2\n", encoding="utf-8")
        self.deleted.write_text("deleted-baseline-payload\n", encoding="utf-8")
        self.keep_live.write_text("keep-live-payload\n", encoding="utf-8")
        self.home_state = self.root / "file-history.json"
        self.home_state.write_text(
            json.dumps(
                {
                    "user": "tester",
                    "uid": os.getuid(),
                    "gid": os.getgid(),
                    "folder": str(self.folder),
                    "edited_path": str(self.edited),
                    "deleted_path": str(self.deleted),
                    "keep_live_path": str(self.keep_live),
                    "snapshot_id": "snap-1",
                    "snapshot_title": "Acceptance File Time Machine baseline",
                    "root_uuid": "same-root",
                    "dpkg": "same-dpkg",
                }
            ),
            encoding="utf-8",
        )
        self.system_file = self.root / "etc-sentinel.conf"
        self.system_file.write_text("system-live-v2\n", encoding="utf-8")
        self.workload = runpy.run_path(
            str(ROOT / "assertions/guest/file_history_workload.py")
        )
        self.system_state = self.root / "system-history.json"
        self.system_state.write_text(
            json.dumps(
                {
                    "system_file": str(self.system_file),
                    "system_live_sha256": self.workload["digest"](self.system_file),
                    "snapshot_id": "sys-1",
                    "snapshot_title": "Acceptance System File History baseline",
                    "root_uuid": "same-root",
                    "dpkg": "same-dpkg",
                }
            ),
            encoding="utf-8",
        )
        self.env = {
            "HOME_STATE": self.home_state,
            "SYSTEM_STATE": self.system_state,
            "root_uuid": lambda: "same-root",
            "digest": lambda p: (
                "same-dpkg"
                if str(p) == "/var/lib/dpkg/status"
                else self.workload["digest"](p)
            ),
        }

    def test_verify_time_machine_accepts_non_destructive_deleted_restore_and_rejects_mutations(self):
        fn = self.workload["verify_time_machine"]
        with patch.dict(fn.__globals__, self.env), patch("sys.stdout", new_callable=io.StringIO) as out:
            fn()
        self.assertIn("file-time-machine=verified", out.getvalue())

        self.edited.write_text("clobbered\n", encoding="utf-8")
        with patch.dict(fn.__globals__, self.env), self.assertRaisesRegex(RuntimeError, "overwritten"):
            fn()
        self.edited.write_text("live-modified-v2\n", encoding="utf-8")

        self.deleted.unlink()
        with patch.dict(fn.__globals__, self.env), self.assertRaisesRegex(RuntimeError, "not restored"):
            fn()

    def test_verify_nautilus_history_requires_non_destructive_copy(self):
        fn = self.workload["verify_nautilus_history"]
        env = {**self.env, "_verify_nautilus_extension_boundaries": lambda _p: None}
        with patch.dict(fn.__globals__, env), self.assertRaisesRegex(RuntimeError, "No non-destructive restored copy"):
            fn()

        copy_file = self.folder / "edited (restored 2026-12-31 03-35).txt"
        copy_file.write_text("baseline-v1\n", encoding="utf-8")
        with patch.dict(fn.__globals__, env), patch("sys.stdout", new_callable=io.StringIO) as out:
            fn()
        self.assertIn("nautilus-file-history=verified", out.getvalue())

    def test_verify_system_history_rejects_any_live_etc_mutation(self):
        fn = self.workload["verify_system_history"]
        with patch.dict(fn.__globals__, self.env), patch("sys.stdout", new_callable=io.StringIO) as out:
            fn()
        self.assertIn("system-file-history=verified", out.getvalue())

        self.system_file.write_text("system-baseline-v1\n", encoding="utf-8")
        with patch.dict(fn.__globals__, self.env), self.assertRaisesRegex(RuntimeError, "mutated"):
            fn()


class FileHistoryEventValidatorsAndOrchestrationTests(unittest.TestCase):
    def test_event_validators_enforce_order_loader_and_readonly_boundary(self):
        tm_out = json.dumps(
            {
                "event": "btrfs-file-time-machine",
                "snapshot_title": "Acceptance File Time Machine baseline",
                "deleted_mode_label": "Deleted Across History (1)",
                "restore_button": "Restore Copy Here",
                "restored_path": "/home/tester/anduinos-acceptance-file-history/deleted.txt",
            }
        )
        _validate_file_time_machine_events(tm_out, "Acceptance File Time Machine baseline")

        naut_out = "\n".join(
            (
                json.dumps(
                    {
                        "event": "nautilus-file-history-menu-observed",
                        "extension_loader": "/usr/lib/x86_64-linux-gnu/nautilus/extensions-4/libnautilus-python.so",
                        "showing": True,
                        "enabled": True,
                        "open_method": "host-spice-right-click",
                        "match_strategy": "extensions-section",
                    }
                ),
                json.dumps(
                    {
                        "event": "nautilus-file-history",
                        "target": "/home/tester/anduinos-acceptance-file-history/edited.txt",
                        "diff_button": "Diff vs Current",
                        "restore_button": "Restore as Copy",
                        "created_copy": "edited (restored).txt",
                    }
                ),
            )
        )
        _validate_nautilus_file_history_events(
            naut_out, "tester", "anduinos-acceptance-file-history/edited.txt"
        )

        sys_observed = {
            "event": "nautilus-system-history-menu-observed",
            "extension_loader": "/usr/lib/x86_64-linux-gnu/nautilus/extensions-4/libnautilus-python.so",
            "showing": True,
            "enabled": True,
        }
        sys_result = {
            "event": "btrfs-system-file-history",
            "target": "/etc/anduinos-acceptance-system-history.conf",
            "lease_badge": "System Snapshot · Administrator Read-Only Lease",
            "diff_button": "Diff vs Live System",
            "safety_boundary": "Safety Boundary: ...",
            "export_button": "Export Copy to Home…",
            "forbidden_overwrite_controls": [],
        }
        _validate_system_file_history_events(
            json.dumps(sys_observed) + "\n" + json.dumps(sys_result),
            "/etc/anduinos-acceptance-system-history.conf",
        )

        broken = {**sys_result, "forbidden_overwrite_controls": ["Replace Current…"]}
        with self.assertRaisesRegex(TestFailure, "invalid safety evidence"):
            _validate_system_file_history_events(
                json.dumps(sys_observed) + "\n" + json.dumps(broken),
                "/etc/anduinos-acceptance-system-history.conf",
            )

    def test_file_history_gui_drivers_use_managed_user_session(self):
        for method in (
            FeatureSuiteRunner._exercise_btrfs_file_time_machine,
            FeatureSuiteRunner._exercise_nautilus_file_history,
            FeatureSuiteRunner._exercise_btrfs_system_file_history,
        ):
            with self.subTest(method=method.__name__):
                tree = ast.parse(textwrap.dedent(inspect.getsource(method)))
                calls = [
                    node
                    for node in ast.walk(tree)
                    if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "_desktop_command"
                ]
                self.assertEqual(1, len(calls))
                managed = next(
                    (item.value for item in calls[0].keywords if item.arg == "managed"),
                    None,
                )
                self.assertIsInstance(managed, ast.Constant)
                self.assertIs(managed.value, True)


if __name__ == "__main__":
    unittest.main()

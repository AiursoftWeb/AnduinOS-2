"""Keep the ISO driver aligned with the keyboard-before-password wizard."""

import ast
import re
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


class InstallerKeyboardOrderTests(unittest.TestCase):
    def test_network_and_input_methods_follow_keyboard_confirmation(self):
        source = Path(__file__).parents[1] / 'assertions/guest/ui/installer.py'
        tree = ast.parse(source.read_text())
        function = next(node for node in tree.body
                        if isinstance(node, ast.FunctionDef) and node.name == 'install')
        for network in ('offline', 'online', 'wifi'):
            with self.subTest(network=network), tempfile.TemporaryDirectory() as directory:
                events = []

                def wait_page(page, *_args):
                    events.append(('page', page))
                    if page == 'disk':
                        raise StopIteration  # Only exercise the non-destructive prefix.

                namespace = {
                    'Path': SimpleNamespace(home=lambda: Path(directory)),
                    'launch_installer': Mock(),
                    'choose_chinese': Mock(),
                    'click': lambda key: events.append(('click', key)),
                    'find_candidates': Mock(),
                    'matches': lambda *_args: False,
                    'wait_page': wait_page,
                    'connect_wifi_from_installer': lambda *_args: events.append(('wifi', 'password')),
                    'assert_toggle': lambda key, **_kwargs: events.append(('toggle', key)),
                    'set_toggle': Mock(),
                    'find': Mock(),
                    'event': Mock(),
                    'name': lambda _node: 'Choose Your Edition',
                    'dump_accessibility': Mock(),
                    'ALIASES': {
                        'uefi_recommendation': ('Switch to UEFI boot mode',),
                        'keyboard': ('Keyboard',),
                        'firmware_complete': ('Complete',),
                        'edition': ('Choose Your Edition',),
                        'disk': ('Select Installation Disk',),
                    },
                }
                exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), 'exec'), namespace)
                with self.assertRaises(StopIteration):
                    namespace['install'](
                        {'firmware': 'bios', 'network': network,
                         'rime': network == 'online', 'online_features': False},
                        Path(directory))
                keyboard = events.index(('page', 'keyboard'))
                software = events.index(('page', 'software'))
                self.assertEqual(events[keyboard + 1], ('click', 'next'))
                self.assertLess(keyboard, software)
                self.assertLess(software, events.index(('toggle', 'rime')))
                if network != 'online':
                    self.assertLess(keyboard, events.index(('page', 'network')))
                if network == 'wifi':
                    self.assertLess(keyboard, events.index(('wifi', 'password')))

    def test_edition_page_advances_into_disk_when_present(self):
        source = Path(__file__).parents[1] / 'assertions/guest/ui/installer.py'
        tree = ast.parse(source.read_text())
        function = next(node for node in tree.body
                        if isinstance(node, ast.FunctionDef) and node.name == 'install')
        with tempfile.TemporaryDirectory() as directory:
            events = []
            dumped = []

            def wait_page(page, *_args):
                events.append(('page', page))
                if page == 'disk':
                    raise StopIteration

            def find_candidates(candidates, **_kwargs):
                if 'Choose Your Edition' in candidates:
                    return 'edition-node'
                return 'other-node'

            namespace = {
                'Path': SimpleNamespace(home=lambda: Path(directory)),
                'launch_installer': Mock(),
                'choose_chinese': Mock(),
                'click': lambda key: events.append(('click', key)),
                'find_candidates': find_candidates,
                'matches': lambda node, aliases: node == 'edition-node' and 'Choose Your Edition' in aliases,
                'wait_page': wait_page,
                'connect_wifi_from_installer': Mock(),
                'assert_toggle': Mock(),
                'set_toggle': Mock(),
                'find': Mock(),
                'event': lambda kind, **kwargs: events.append((kind, kwargs.get('page'))),
                'name': lambda _node: 'Choose Your Edition',
                'dump_accessibility': lambda path: dumped.append(path.name),
                'ALIASES': {
                    'uefi_recommendation': ('Switch to UEFI boot mode',),
                    'keyboard': ('Keyboard',),
                    'firmware_complete': ('Complete',),
                    'edition': ('Choose Your Edition',),
                    'disk': ('Select Installation Disk',),
                },
            }
            exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), 'exec'), namespace)
            with self.assertRaises(StopIteration):
                namespace['install'](
                    {'firmware': 'bios', 'network': 'online',
                     'rime': False, 'online_features': False},
                    Path(directory))
            software = events.index(('page', 'software'))
            edition = events.index(('page', 'edition'))
            disk = events.index(('page', 'disk'))
            self.assertLess(software, edition)
            self.assertEqual(events[edition + 1], ('click', 'next'))
            self.assertLess(edition, disk)
            self.assertEqual(dumped, ['edition.txt'])

    def test_bios_requires_and_skips_uefi_recommendation_before_keyboard(self):
        source = Path(__file__).parents[1] / 'assertions/guest/ui/installer.py'
        tree = ast.parse(source.read_text())
        function = next(node for node in tree.body
                        if isinstance(node, ast.FunctionDef) and node.name == 'install')
        with tempfile.TemporaryDirectory() as directory:
            events = []
            candidate_calls = []

            def wait_page(page, *_args):
                events.append(('page', page))
                if page == 'disk':
                    raise StopIteration

            def find_candidates(candidates, **_kwargs):
                candidate_calls.append(tuple(candidates))
                return 'page-node'

            namespace = {
                'Path': SimpleNamespace(home=lambda: Path(directory)),
                'launch_installer': Mock(),
                'choose_chinese': Mock(),
                'click': lambda key: events.append(('click', key)),
                'find_candidates': find_candidates,
                'matches': lambda *_args: False,
                'wait_page': wait_page,
                'connect_wifi_from_installer': Mock(),
                'assert_toggle': Mock(),
                'set_toggle': Mock(),
                'find': Mock(),
                'event': Mock(),
                'name': lambda _node: 'Switch to UEFI boot mode',
                'dump_accessibility': Mock(),
                'ALIASES': {
                    'uefi_recommendation': ('Switch to UEFI boot mode',),
                    'keyboard': ('Keyboard',),
                    'firmware_complete': ('Complete',),
                    'edition': ('Choose Your Edition',),
                    'disk': ('Select Installation Disk',),
                },
            }
            exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), 'exec'), namespace)
            with self.assertRaises(StopIteration):
                namespace['install'](
                    {'firmware': 'bios', 'network': 'offline',
                     'rime': False, 'online_features': False},
                    Path(directory))
            self.assertEqual(
                candidate_calls[0],
                ('Switch to UEFI boot mode', 'Complete'),
            )
            uefi = events.index(('page', 'uefi_recommendation'))
            keyboard = events.index(('page', 'keyboard'))
            self.assertEqual(events[uefi + 1], ('click', 'skip'))
            self.assertLess(uefi, keyboard)

    def test_free_disk_layout_checks_real_ux_without_brittle_upsell_copy(self):
        source = Path(__file__).parents[1] / 'assertions/guest/ui/installer.py'
        tree = ast.parse(source.read_text())
        function = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == 'assert_automatic_disk_layout'
        )

        class UiFailure(Exception):
            pass

        def run_layout(names, config):
            find_calls = []
            dumped = []
            events = []
            aliases_map = {
                'disk_password': ('Disk password (optional)',),
                'confirm_disk_password': ('Confirm disk password',),
                'recovery_environment': ('Create emergency recovery environment (RE)',),
            }

            def find(key, **kwargs):
                find_calls.append((key, kwargs))
                return SimpleNamespace(key=key)

            with tempfile.TemporaryDirectory() as directory:
                namespace = {
                    're': re,
                    'UiFailure': UiFailure,
                    'wait_page': Mock(),
                    'visible_nodes': lambda: [SimpleNamespace(label=value) for value in names],
                    'name': lambda item: item.label,
                    'dump_accessibility': lambda path: dumped.append(path.name),
                    'find': find,
                    'aliases': lambda key: aliases_map.get(key, ()),
                    'event': lambda kind, **kwargs: events.append((kind, kwargs)),
                }
                exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), 'exec'), namespace)
                namespace['assert_automatic_disk_layout'](config, Path(directory))
                return find_calls, dumped, events

        # Free mode: passes regardless of Pro branding copy as long as Next is enabled and Pro controls are hidden.
        find_calls, dumped, events = run_layout(
            ('Btrfs · 50.0 GiB · /dev/vda', '9 GiB', 'AnduinOS 2 Pro custom wording'),
            {'filesystem': 'btrfs', 'firmware': 'uefi-nosb', 'bypass_payment': False},
        )
        self.assertIn(('next', {'timeout': 10, 'require_enabled': True}), find_calls)
        self.assertEqual([], dumped)
        self.assertEqual('disk-layout', events[0][0])

        # Free mode: fails and dumps accessibility tree if Pro controls leak.
        with self.assertRaisesRegex(UiFailure, 'Pro disk encryption or RE controls'):
            run_layout(
                ('Btrfs · 50.0 GiB · /dev/vda', '9 GiB', 'Disk password (optional)'),
                {'filesystem': 'btrfs', 'firmware': 'uefi-nosb', 'bypass_payment': False},
            )

        # Pro mode on UEFI: still requires disk_password control.
        with self.assertRaisesRegex(UiFailure, 'disk password input'):
            run_layout(
                ('Btrfs · 50.0 GiB · /dev/vda', '9 GiB'),
                {'filesystem': 'btrfs', 'firmware': 'uefi-sb', 'bypass_payment': True},
            )

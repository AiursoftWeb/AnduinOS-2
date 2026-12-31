"""Session shortcut, localization, file, and appearance oracles."""

import contextlib

from unit.support import *  # noqa: F403
from assertions.desktop.session import _validate_unlock_theme


class DesktopSessionOracleTests(FeatureOracleCase):
    def test_unlock_theme_requires_loaded_styles_and_mode_ownership(self):
        name = "Fluent-round-Dark"
        for locked in (False, True):
            snapshot = dict(pid=123, locked=locked, greeter=False, selected=name,
                            application=f"/usr/share/themes/{name}/gnome-shell/gnome-shell.css",
                            stylesheets=(["/usr/share/gnome-shell/extensions/unlock-theme@anduinos.com/readability.css"]
                                         if locked else []), unlockEnabled=True,
                            unlockActive=locked, desktopActive=not locked)
            _validate_unlock_theme(snapshot, locked=locked, theme=name, pid=123)
            for wrong in (dict(unlockEnabled=False), dict(pid=456), dict(greeter=True),
                          dict(application=None), dict(selected="Adwaita"),
                          dict(unlockActive=not locked), dict(desktopActive=locked),
                          dict(stylesheets=[] if locked else [snapshot["application"].replace(
                              f"themes/{name}/gnome-shell/gnome-shell.css",
                              "gnome-shell/extensions/unlock-theme@anduinos.com/readability.css")])):
                with self.subTest(locked=locked, wrong=wrong), self.assertRaises(TestFailure):
                    _validate_unlock_theme({**snapshot, **wrong}, locked=locked, theme=name, pid=123)

    def test_alt_tab_oracle_rejects_unchanged_focus(self):
        passing = self._events(
            {
                "event": "shortcut-focus",
                "shortcut": "alt-tab",
                "phase": "before",
                "window": "AnduinOS Shortcut Window Beta",
            },
            {
                "event": "qmp-key",
                "request": "shortcut-alt-tab-forward",
                "key": "alt-tab",
            },
            {
                "event": "shortcut-focus",
                "shortcut": "alt-tab",
                "phase": "after",
                "window": "AnduinOS Shortcut Window Alpha",
            },
            {
                "event": "qmp-key",
                "request": "shortcut-alt-tab-restore",
                "key": "alt-tab",
            },
            {
                "event": "shortcut-focus",
                "shortcut": "alt-tab",
                "phase": "restored",
                "window": "AnduinOS Shortcut Window Beta",
            },
        )
        _validate_alt_tab_events(passing)
        with self.assertRaisesRegex(TestFailure, "both fixed fixture windows"):
            _validate_alt_tab_events(
                passing.replace(
                    "AnduinOS Shortcut Window Alpha",
                    "AnduinOS Shortcut Window Beta",
                )
            )

    def test_super_tab_oracle_rejects_missing_overview(self):
        passing = self._events(
            {"event": "overview", "phase": "before", "visible": False},
            {
                "event": "qmp-key",
                "request": "shortcut-super-tab-show",
                "key": "meta_l-tab",
            },
            {
                "event": "overview",
                "phase": "shown",
                "visible": True,
                "nodes": [["panel", "概览"]],
            },
            {
                "event": "qmp-key",
                "request": "shortcut-super-tab-hide",
                "key": "meta_l-tab",
            },
            {"event": "overview", "phase": "restored", "visible": False},
        )
        _validate_super_tab_events(passing)
        lines = passing.splitlines()
        shown = json.loads(lines[2])
        shown["nodes"] = []
        lines[2] = json.dumps(shown)
        with self.assertRaisesRegex(TestFailure, "semantic Overview"):
            _validate_super_tab_events("\n".join(lines))

    def test_initial_overview_oracle_rejects_visible_or_unproven_absence(self):
        passing = self._events(
            {
                "event": "initial-overview",
                "phase": "post-login",
                "visible": False,
                "stable_observations": 8,
                "overview_nodes": [],
                "shell_ready_markers": [["push button", "ArcMenu"]],
            }
        )
        _validate_initial_overview_events(passing)
        for mutation, message in (
            ({"visible": True}, "visible automatically"),
            ({"shell_ready_markers": []}, "before GNOME Shell"),
            ({"stable_observations": 1}, "eight observations"),
        ):
            value = json.loads(passing)
            value.update(mutation)
            with self.assertRaisesRegex(TestFailure, message):
                _validate_initial_overview_events(json.dumps(value))

    def test_initial_overview_guest_probe_is_observation_only(self):
        source = _source_tree(ROOT / "assertions/guest/ui")
        body = source.split("def assert_initial_overview_hidden", 1)[1].split(
            "def exercise_super_tab", 1
        )[0]
        self.assertIn('_wait_shell_named("start_button", True', body)
        self.assertIn("_overview_nodes()", body)
        self.assertNotIn("dismiss_initial_setup", body)
        self.assertNotIn('event("qmp-key"', body)

    def test_default_desktop_icon_oracle_rejects_incomplete_or_fake_icons(self):
        passing = self._events(
            {
                "event": "desktop-default-icons",
                "stable_observations": 4,
                "icons": [
                    {
                        "name": "主目录",
                        "role": "label",
                        "application": "gjs",
                        "bounds": [48, 40, 64, 22],
                    },
                    {
                        "name": "回收站",
                        "role": "label",
                        "application": "gjs",
                        "bounds": [48, 152, 64, 22],
                    },
                ],
                "desktop_frame": {
                    "name": "Desktop Icons 1",
                    "role": "frame",
                    "application": "gjs",
                    "bounds": [0, 0, 1280, 752],
                },
            }
        )
        _validate_desktop_icon_events(passing)
        mutations = (
            (lambda value: value["icons"].pop(), "incomplete"),
            (lambda value: value["icons"][0].update(application="gnome-shell"), "DING"),
            (lambda value: value.update(stable_observations=1), "four observations"),
            (lambda value: value["desktop_frame"].update(role="panel"), "desktop frame"),
        )
        for mutate, message in mutations:
            value = json.loads(passing)
            mutate(value)
            with self.assertRaisesRegex(TestFailure, message):
                _validate_desktop_icon_events(json.dumps(value, ensure_ascii=False))

    def test_desktop_terminal_oracle_rejects_wrong_target_or_application(self):
        passing = self._events(
            {
                "event": "desktop-foreground",
                "request": "desktop-terminal-show-desktop",
                "shortcut_sent": True,
                "blockers_before": [["gnome-control-center", "frame", "设置"]],
                "blockers_after": [],
                "ding_frames": 1,
            },
            {
                "event": "qmp-click",
                "request": "desktop-background-context",
                "target": "desktop-background",
                "button": "right",
                "role": "frame",
                "application": "gjs",
                "bounds": [0, 0, 1280, 752],
            },
            {
                "event": "qmp-key",
                "request": "desktop-terminal-menu-up-1",
                "key": "up",
            },
            {
                "event": "qmp-key",
                "request": "desktop-terminal-menu-up-2",
                "key": "up",
            },
            {
                "event": "qmp-key",
                "request": "desktop-terminal-menu-up-3",
                "key": "up",
            },
            {
                "event": "qmp-key",
                "request": "desktop-terminal-menu-up-4",
                "key": "up",
            },
            {
                "event": "qmp-key",
                "request": "desktop-terminal-menu-activate",
                "key": "ret",
            },
            {
                "event": "desktop-terminal",
                "phase": "opened",
                "visible": True,
                "application": "ptyxis",
                "windows": [["ptyxis", "frame", "Desktop"]],
                "directory": "/home/anduinostest/Desktop",
                "observed_cwds": ["/home/anduinostest/Desktop"],
                "activation": "desktop-context-menu-keyboard",
            },
            {
                "event": "qmp-key",
                "request": "desktop-terminal-close",
                "key": "alt-f4",
            },
            {
                "event": "desktop-terminal",
                "phase": "closed",
                "visible": False,
            },
        )
        _validate_desktop_terminal_events(passing)
        mutations = (
            (1, "target", "主目录", "exactly one semantic event"),
            (1, "application", "gnome-shell", "target DING"),
            (2, "key", "down", "exactly one semantic event"),
            (7, "application", "org.gnome.Nautilus", "open Ptyxis"),
            (7, "observed_cwds", [], "open Ptyxis"),
        )
        for index, key, replacement, message in mutations:
            values = [json.loads(line) for line in passing.splitlines()]
            values[index][key] = replacement
            output = "\n".join(json.dumps(value) for value in values)
            with self.assertRaisesRegex(TestFailure, message):
                _validate_desktop_terminal_events(output)

    def test_desktop_background_probe_uses_ding_frame_not_fixed_coordinates(self):
        source = _source_tree(ROOT / "assertions/guest/ui")
        body = source.split("def exercise_desktop_terminal", 1)[1].split(
            "def exercise_desktop_shortcut", 1
        )[0]
        self.assertIn("frames = _desktop_frames()", body)
        self.assertIn(
            '_ensure_desktop_foreground("desktop-terminal-show-desktop")',
            body,
        )
        self.assertIn("request_node_click(", body)
        self.assertIn('semantic_target="desktop-background"', body)
        self.assertNotRegex(body, r"x_px\s*=|y_px\s*=")

    def test_desktop_shortcut_probe_avoids_ding_broken_label_coordinates(self):
        source = _source_tree(ROOT / "assertions/guest/ui")
        wait_body = source.split("def _wait_desktop_fixture_node", 1)[1].split(
            "def _desktop_frames", 1
        )[0]
        shortcut_body = source.split("def exercise_desktop_shortcut", 1)[1].split(
            "def exercise_store_search", 1
        )[0]
        self.assertIn('owning_application(item) == "gjs"', wait_body)
        self.assertIn('role(item) == "label"', wait_body)
        self.assertIn('"desktop-shortcut-visible"', shortcut_body)
        self.assertIn("frames = _desktop_frames()", shortcut_body)
        self.assertIn('"desktop-shortcut-ding-search-text"', shortcut_body)
        self.assertIn('activation="ding-keyboard-find"', shortcut_body)
        self.assertNotIn("request_node_double_click(", shortcut_body)
        self.assertNotIn("get_parent()", shortcut_body)

    def test_super_i_oracle_rejects_an_unrelated_window(self):
        passing = self._events(
            {
                "event": "qmp-key",
                "request": "shortcut-super-i",
                "key": "meta_l-i",
            },
            {
                "event": "shortcut-window",
                "shortcut": "super-i",
                "application": "gnome-control-center",
                "window": "设置",
                "focused": True,
            },
        )
        _validate_super_i_events(passing)
        with self.assertRaisesRegex(TestFailure, "unrelated application"):
            _validate_super_i_events(passing.replace("gnome-control-center", "firefox"))

    def test_super_u_oracle_rejects_a_non_restored_extension(self):
        passing = self._events(
            {
                "event": "network-stats",
                "phase": "before",
                "state": "INITIALIZED",
                "visible": False,
            },
            {
                "event": "qmp-key",
                "request": "shortcut-super-u-show",
                "key": "meta_l-u",
            },
            {
                "event": "network-stats",
                "phase": "shown",
                "state": "ACTIVE",
                "visible": True,
                "nodes": [["label", "↑ 1 KB/s"]],
            },
            {
                "event": "qmp-key",
                "request": "shortcut-super-u-hide",
                "key": "meta_l-u",
            },
            {
                "event": "network-stats",
                "phase": "restored",
                "state": "INACTIVE",
                "visible": False,
            },
        )
        _validate_super_u_events(passing)
        lines = passing.splitlines()
        lines[-1] = lines[-1].replace("INACTIVE", "ACTIVE")
        with self.assertRaisesRegex(TestFailure, "restore Network Stats"):
            _validate_super_u_events("\n".join(lines))

    def test_screenshot_shortcut_oracle_rejects_a_fake_png(self):
        passing = self._events(
            {
                "event": "qmp-key",
                "request": "shortcut-screenshot-open",
                "key": "meta_l-shift-s",
            },
            {
                "event": "screenshot-ui",
                "visible": True,
                "modes": ["选区", "屏幕", "窗口"],
                "completion": "focused-default-action",
            },
            {
                "event": "qmp-key",
                "request": "shortcut-screenshot-capture",
                "key": "ret",
            },
            {
                "event": "screenshot-created",
                "path": "/home/user/Pictures/Screenshot.png",
                "size": 4096,
                "png_signature": True,
            },
        )
        result = _validate_screenshot_shortcut_events(passing)
        self.assertEqual("/home/user/Pictures/Screenshot.png", result["path"])
        missing_mode = passing.replace(
            '["\\u9009\\u533a", "\\u5c4f\\u5e55", "\\u7a97\\u53e3"]',
            '["\\u9009\\u533a", "\\u5c4f\\u5e55"]',
        )
        with self.assertRaisesRegex(TestFailure, "all three modes"):
            _validate_screenshot_shortcut_events(missing_mode)
        with self.assertRaisesRegex(TestFailure, "png_signature=True"):
            _validate_screenshot_shortcut_events(
                passing.replace('"png_signature": true', '"png_signature": false')
            )

    def test_start_button_oracle_rejects_a_non_anduinos_render(self):
        asset = (
            "/usr/share/gnome-shell/extensions/arcmenu@arcmenu.com/icons/"
            "anduinos-logo.svg"
        )
        digest = "a" * 64
        passing = self._events(
            {
                "event": "start-button",
                "accessible_name": "显示应用",
                "role": "toggle button",
                "bounds": [10, 10, 30, 30],
                "bounds_usable": True,
                "asset": asset,
                "asset_sha256": digest,
                "rendered_template": "/tmp/start-button-installed-logo.png",
                "rendered_size": [20, 20],
            },
            {
                "event": "qmp-key",
                "request": "start-button-open",
                "key": "meta_l",
            },
            {
                "event": "start-menu",
                "phase": "shown",
                "markers": ["已固定", "所有应用程序"],
                "marker_roles": ["label"],
                "overview_visible": False,
            },
            {
                "event": "qmp-key",
                "request": "start-button-close",
                "key": "esc",
            },
            {"event": "start-menu", "phase": "restored", "visible": False},
        )
        event = _validate_start_button_events(passing)
        _validate_start_button_contract(
            "\n".join(
                (
                    f"menu-button-icon='{asset}'",
                    f"custom-menu-button-icon='{asset}'",
                    "menu-button-icon-size=34",
                    f"{digest}  {asset}",
                )
            ),
            event,
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            template = Image.new("RGBA", (20, 20), (0, 0, 0, 0))
            draw = ImageDraw.Draw(template)
            draw.rectangle((5, 2, 14, 17), fill=(62, 141, 245, 255))
            draw.rectangle((2, 6, 17, 13), fill=(53, 124, 244, 255))
            template_path = root / "logo.png"
            template.save(template_path)
            good = Image.new("RGB", (80, 100), (28, 28, 32))
            good.paste(template, (15, 15), template)
            good.paste(template, (30, 72), template)
            good_path = root / "good.png"
            good.save(good_path)
            assert_start_button_logo(
                good_path,
                template_path,
                [10, 10, 30, 30],
                root / "good.json",
            )
            assert_start_button_logo(
                good_path,
                template_path,
                [0, 0, 0, 0],
                root / "good-fallback.json",
            )
            bad = Image.new("RGB", (80, 100), (28, 28, 32))
            ImageDraw.Draw(bad).rectangle((15, 15, 34, 34), fill=(220, 40, 40))
            bad_path = root / "bad.png"
            bad.save(bad_path)
            with self.assertRaisesRegex(
                TestFailure, "did not match|contains no AnduinOS-blue"
            ):
                assert_start_button_logo(
                    bad_path,
                    template_path,
                    [10, 10, 30, 30],
                    root / "bad.json",
                )

    def test_localization_oracle_requires_chinese_on_three_desktop_surfaces(self):
        passing = self._events(
            {
                "event": "localization-zh-cn",
                "settings_labels": ["关于", "操作系统"],
                "desktop_labels": ["主目录", "回收站"],
                "arcmenu_labels": ["已固定", "所有应用程序"],
            }
        )
        _validate_localization_zh_cn_events(passing)
        current = json.loads(passing)
        current["settings_labels"] = ["关于", "操作系统名称"]
        _validate_localization_zh_cn_events(json.dumps(current))
        for labels in (
            ["关于", "Operating System"],
            ["关于", "Operating System Name"],
            ["关于", "操作系统类型"],
            ["关于", "操作系统名称 suffix"],
            ["操作系统名称"],
        ):
            current["settings_labels"] = labels
            with self.subTest(labels=labels), self.assertRaisesRegex(
                TestFailure, "settings_labels"
            ):
                _validate_localization_zh_cn_events(json.dumps(current))
        for field, missing in (
            ("settings_labels", "操作系统"),
            ("desktop_labels", "回收站"),
            ("arcmenu_labels", "所有应用程序"),
        ):
            value = json.loads(passing)
            value[field].remove(missing)
            with self.subTest(field=field), self.assertRaisesRegex(
                TestFailure,
                field,
            ):
                _validate_localization_zh_cn_events(json.dumps(value))

    def test_settings_about_oracle_requires_visible_anduinos_identity(self):
        assets = [
            {
                "path": "/usr/share/pixmaps/ubuntu-logo-text.svg",
                "sha256": "a" * 64,
                "brand_markers": ["ANDUINOS", "anduinos"],
                "rendered_template": "/tmp/settings-about-light-logo.png",
            },
            {
                "path": "/usr/share/pixmaps/ubuntu-logo-text-dark.svg",
                "sha256": "b" * 64,
                "brand_markers": ["ANDUINOS", "anduinos"],
                "rendered_template": "/tmp/settings-about-dark-logo.png",
            },
        ]
        passing = self._events(
            {
                "event": "settings-about-branding",
                "application": "设置",
                "page": "about",
                "operating_system": "AnduinOS 2.0.1",
                # GNOME 50 exposes GtkPicture as an unnamed AT-SPI image even
                # when the UI resource supplies alternative-text.
                "logo_name": "",
                "logo_role": "image",
                "coordinate_space": "window",
                "bounds": [100, 80, 400, 82],
                "assets": assets,
            }
        )
        event = _validate_settings_about_events(passing)
        self.assertEqual("AnduinOS 2.0.1", event["operating_system"])
        # GTK can paint the same logo without exposing an image node.
        # Asset fallback still requires real AnduinOS identity and dimensions.
        visual = passing.replace('"coordinate_space": "window"',
                                 '"coordinate_space": "asset"')
        visual = visual.replace('"logo_name": ""', '"logo_name": null')
        visual = visual.replace('"logo_role": "image"', '"logo_role": null')
        self.assertEqual("asset", _validate_settings_about_events(visual)["coordinate_space"])
        with self.assertRaises(TestFailure):
            _validate_settings_about_events(visual.replace("AnduinOS 2.0.1", "Ubuntu 26.10"))
        with self.assertRaises(TestFailure):
            _validate_settings_about_events(visual.replace("[100, 80, 400, 82]", "[0, 0, 0, 0]"))

        with self.assertRaisesRegex(TestFailure, "identify AnduinOS"):
            _validate_settings_about_events(
                passing.replace("AnduinOS 2.0.1", "Ubuntu 26.10")
            )
        with self.assertRaisesRegex(TestFailure, "semantic About logo"):
            _validate_settings_about_events(
                passing.replace("[100, 80, 400, 82]", "[0, 0, 0, 0]")
            )
        with self.assertRaisesRegex(TestFailure, "verifiable AnduinOS identity"):
            _validate_settings_about_events(
                passing.replace(
                    '["ANDUINOS", "anduinos"]', '["Ubuntu", "ubuntu"]', 1
                )
            )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            light = Image.new("RGBA", (80, 20), (0, 0, 0, 0))
            draw = ImageDraw.Draw(light)
            draw.rectangle((2, 2, 17, 17), fill=(53, 124, 244, 255))
            draw.rectangle((22, 4, 76, 16), fill=(60, 60, 60, 255))
            dark = Image.new("RGBA", (80, 20), (0, 0, 0, 0))
            draw = ImageDraw.Draw(dark)
            draw.rectangle((2, 2, 17, 17), fill=(53, 124, 244, 255))
            draw.rectangle((22, 4, 76, 16), fill=(245, 245, 245, 255))
            light_path = root / "light.png"
            dark_path = root / "dark.png"
            light.save(light_path)
            dark.save(dark_path)
            screen = Image.new("RGB", (160, 100), (245, 245, 245))
            screen.paste(light, (40, 30), light)
            good_path = root / "good.png"
            screen.save(good_path)
            assert_settings_about_logo(
                good_path,
                [light_path, dark_path],
                [30, 20, 100, 40],
                root / "good.json",
            )
            bad_path = root / "bad.png"
            Image.new("RGB", (160, 100), (245, 245, 245)).save(bad_path)
            with self.assertRaisesRegex(TestFailure, "matched neither"):
                assert_settings_about_logo(
                    bad_path,
                    [light_path, dark_path],
                    [30, 20, 100, 40],
                    root / "bad.json",
                )

        driver = _source_tree(ROOT / "assertions/guest/ui")
        about = driver.split("def exercise_settings_about_branding", 1)[1].split(
            "def _extension_state", 1
        )[0]
        self.assertIn('"gnome-control-center",\n            "system",\n            "about"', about)
        self.assertIn("get_extents(Atspi.CoordType.WINDOW)", about)
        self.assertIn("GdkPixbuf.Pixbuf.new_from_file_at_scale", about)
        self.assertNotIn("qmp-click", about)
        runner = _source_tree(ROOT / "business/desktop")
        self.assertIn('("pkill", "-f", "(^|/)gnome-control-center( |$)")', runner)
        self.assertNotIn('("pkill", "-x", "gnome-control-center")', runner)

    def test_swapcontrol_oracle_requires_real_green_dashboard(self):
        passing = self._events(
            {
                "event": "secret-focus",
                "request": "swapcontrol-auth-password",
                "target": "password",
                "method": "polkit-initial-password-focus",
            },
            {
                "event": "qmp-secret",
                "request": "swapcontrol-auth-password",
            },
            {
                "event": "qmp-key",
                "request": "swapcontrol-auth-submit",
                "key": "ret",
            },
            {
                "event": "swapcontrol-authentication",
                "outcome": "authenticated",
            },
            {
                "event": "swapcontrol-dashboard",
                "application": "swapcontrol-gtk",
                "page": "dashboard",
                "markers": ["dashboard", "memory-overview", "swap", "zram"],
                "observed_labels": {
                    "dashboard": "仪表板",
                    "memory-overview": "内存概览",
                    "swap": "虚拟内存",
                    "zram": "压缩内存段",
                },
                "authentication": "authenticated",
                "accessibility_focus": False,
                "coordinate_space": "window",
                "bounds": [0, 0, 1100, 650],
            }
        )
        event = _validate_swapcontrol_events(passing)
        self.assertEqual("dashboard", event["page"])
        modern_zero_root = self._events(
            {
                "event": "swapcontrol-authentication",
                "outcome": "not-present",
            },
            {
                "event": "swapcontrol-dashboard",
                "application": "swapcontrol-gtk",
                "page": "dashboard",
                "markers": ["dashboard", "memory-overview", "swap", "zram"],
                "observed_labels": {
                    "dashboard": "Overview",
                    "memory-overview": "Memory Overview",
                    "swap": "Disk Swap",
                    "zram": "Memory Compression",
                },
                "authentication": "not-present",
                "accessibility_focus": False,
                "coordinate_space": "window",
                "bounds": [0, 0, 1280, 720],
            },
        )
        modern_event = _validate_swapcontrol_events(modern_zero_root)
        self.assertEqual("not-present", modern_event["authentication"])
        with self.assertRaisesRegex(TestFailure, "real dashboard"):
            _validate_swapcontrol_events(
                passing.replace('"zram"', '"unrelated"', 1)
            )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            good = Image.new("RGB", (200, 120), (35, 35, 35))
            ImageDraw.Draw(good).rectangle((40, 20, 119, 99), fill=(42, 170, 75))
            good_path = root / "good.png"
            good.save(good_path)
            assert_swapcontrol_green(good_path, root / "good.json")

            # Glass Card v1.3 layout: 4px emerald spotlight accent + map Cache bar
            glass_good = Image.new("RGB", (1280, 720), (24, 30, 42))
            draw = ImageDraw.Draw(glass_good)
            draw.rectangle((315, 130, 319, 194), fill=(46, 194, 126))
            draw.rectangle((660, 320, 710, 360), fill=(46, 194, 126))
            glass_path = root / "glass-good.png"
            glass_good.save(glass_path)
            assert_swapcontrol_green(glass_path, root / "glass-good.json")

            bad_path = root / "bad.png"
            Image.new("RGB", (200, 120), (90, 90, 90)).save(bad_path)
            with self.assertRaisesRegex(TestFailure, "green dashboard"):
                assert_swapcontrol_green(bad_path, root / "bad.json")

        driver = _source_tree(ROOT / "assertions/guest/ui")
        self.assertIn('"swapcontrol-green"', driver)
        self.assertIn("exercise_swapcontrol_green(args.evidence)", driver)
        self.assertIn('"Overview"', driver)
        self.assertIn('"Memory Compression"', driver)
        self.assertIn('"Disk Swap"', driver)

    def test_file_integration_oracles_require_content_and_real_applications(self):
        thumbnail = self._events(
            {
                "event": "file-thumbnail",
                "filename": "AnduinOS-Image.png",
                "uri": "file:///home/anduinostest/Downloads/AnduinOS-Image.png",
                "cache_path": (
                    "/home/anduinostest/.cache/thumbnails/large/"
                    + "a" * 32
                    + ".png"
                ),
                "cache_size": 4096,
                "visible_nodes": [
                    {"name": "AnduinOS-Image.png", "role": "table row"}
                ],
            }
        )
        value = _validate_thumbnail_events(
            thumbnail,
            "AnduinOS-Image.png",
            "anduinostest",
        )
        self.assertEqual(4096, value["cache_size"])
        with self.assertRaisesRegex(TestFailure, "invalid thumbnail"):
            _validate_thumbnail_events(
                thumbnail.replace('"cache_size": 4096', '"cache_size": 0'),
                "AnduinOS-Image.png",
                "anduinostest",
            )

        image = self._events(
            {
                "event": "image-opened",
                "filename": "AnduinOS-Image.png",
                "application": "loupe",
                "process_running": True,
                "visible_names": ["AnduinOS-Image.png"],
            }
        )
        _validate_image_open_events(image)
        with self.assertRaisesRegex(TestFailure, "real visible image"):
            _validate_image_open_events(
                image.replace('"process_running": true', '"process_running": false')
            )

        video = self._events(
            {
                "event": "video-opened",
                "filename": "AnduinOS-Video.mp4",
                "application": "celluloid",
                "mpris_destination": "org.mpris.MediaPlayer2.celluloid.instance1",
                "playback_status": "Playing",
                "position_microseconds": 500000,
                "metadata_identifies_fixture": True,
            }
        )
        _validate_video_open_events(video)
        with self.assertRaisesRegex(TestFailure, "exact video"):
            _validate_video_open_events(
                video.replace("500000", "0")
            )

        deb = self._events(
            {
                "event": "deb-software",
                "filename": "anduinos-acceptance-fixture_1.0_all.deb",
                "application": "软件",
                "detail_names": ["AnduinOS Acceptance Fixture"],
                "package_installed": False,
            }
        )
        _validate_deb_software_events(deb)
        with self.assertRaisesRegex(TestFailure, "harmless DEB safely"):
            _validate_deb_software_events(
                deb.replace('"package_installed": false', '"package_installed": true')
            )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            good = Image.new("RGB", (160, 120), (0, 0, 0))
            draw = ImageDraw.Draw(good)
            draw.rectangle((0, 0, 79, 59), fill=(235, 45, 55))
            draw.rectangle((80, 0, 159, 59), fill=(45, 210, 90))
            draw.rectangle((0, 60, 79, 119), fill=(45, 100, 235))
            draw.rectangle((80, 60, 159, 119), fill=(245, 210, 40))
            good_path = root / "good.png"
            good.save(good_path)
            assert_fixture_quadrants(good_path, root / "good.json")
            contaminated = Image.new("RGB", (400, 220), (28, 28, 32))
            draw = ImageDraw.Draw(contaminated)
            draw.rectangle((260, 0, 399, 219), fill=(35, 95, 220))
            draw.rectangle((20, 20, 119, 99), fill=(235, 45, 55))
            draw.rectangle((120, 20, 219, 99), fill=(45, 210, 90))
            draw.rectangle((20, 100, 119, 179), fill=(45, 100, 235))
            draw.rectangle((120, 100, 219, 179), fill=(245, 210, 40))
            contaminated_path = root / "contaminated.png"
            contaminated.save(contaminated_path)
            assert_fixture_quadrants(
                contaminated_path,
                root / "contaminated.json",
            )
            bad_path = root / "bad.png"
            Image.new("RGB", (160, 120), (128, 128, 128)).save(bad_path)
            with self.assertRaisesRegex(TestFailure, "content quadrants"):
                assert_fixture_quadrants(bad_path, root / "bad.json")

    def test_chinese_editor_oracle_requires_exact_saved_utf8_and_host_save(self):
        expected = "变角次亮采之门"
        unicode_input = []
        for index, _character in enumerate(expected):
            unicode_input.extend(
                (
                    {
                        "event": "qmp-key",
                        "request": f"chinese-editor-unicode-{index}-start",
                        "key": "ctrl-shift-u",
                    },
                    {
                        "event": "qmp-text",
                        "request": f"chinese-editor-unicode-{index}-codepoint",
                    },
                    {
                        "event": "qmp-key",
                        "request": f"chinese-editor-unicode-{index}-commit",
                        "key": "ret",
                    },
                )
            )
        passing = self._events(
            *unicode_input,
            {
                "event": "qmp-key",
                "request": "chinese-editor-save",
                "key": "ctrl-s",
                "attempt": 1,
            },
            {
                "event": "chinese-editor",
                "filename": "AnduinOS-Chinese.txt",
                "application": "文本编辑器",
                "expected": expected,
                "observed": expected,
                "save_accessible_name": "Ctrl+S",
                "character_count": len(expected),
                "utf8_sha256": hashlib.sha256(
                    (expected + "\n").encode("utf-8")
                ).hexdigest(),
                "implicit_trailing_newline": True,
                "save_attempts": 1,
                "process_running": True,
                "saved": True,
            },
        )
        _validate_chinese_editor_events(passing)
        with self.assertRaisesRegex(TestFailure, "exact normalized Chinese"):
            _validate_chinese_editor_events(
                passing.replace(
                    json.dumps(expected),
                    json.dumps("变角次亮采之问"),
                    1,
                )
            )
        with self.assertRaisesRegex(TestFailure, "Ctrl.S"):
            _validate_chinese_editor_events(
                passing.replace('"key": "ctrl-s"', '"key": "ctrl-o"')
            )
        with self.assertRaisesRegex(TestFailure, "Unicode text"):
            _validate_chinese_editor_events(
                passing.replace('"key": "ctrl-shift-u"', '"key": "spc"', 1)
            )

    def test_copy_path_context_menu_oracle_requires_real_input_and_plain_text_clipboard(
        self,
    ):
        expected_path = "/home/anduinostest/Downloads/AnduinOS-Image.png"
        library = (
            "/usr/lib/x86_64-linux-gnu/nautilus/extensions-4/"
            "libnautilus-copy-file-path.so"
        )
        keyboard_passing = self._events(
            {
                "event": "qmp-key",
                "request": "copy-path-context-menu-open",
                "key": "shift-f10",
            },
            {
                "event": "copy-path-menu-observed",
                "filename": "AnduinOS-Image.png",
                "application": "Files",
                "extension_library": library,
                "open_method": "selected-item-qmp-shift-f10",
                "match_strategy": "extensions-section",
                "accessible_name": "",
                "menu_item_count": 13,
                "target_index": 11,
                "enabled": True,
                "showing": True,
            },
            {
                "event": "qmp-key",
                "request": "copy-path-menu-down-1",
                "key": "down",
            },
            {
                "event": "qmp-key",
                "request": "copy-path-menu-down-2",
                "key": "down",
            },
            {
                "event": "qmp-key",
                "request": "copy-path-menu-activate",
                "key": "ret",
            },
            {
                "event": "copy-path-context-menu",
                "filename": "AnduinOS-Image.png",
                "application": "Files",
                "extension_library": library,
                "open_method": "selected-item-qmp-shift-f10",
                "activation_method": "menu-item-qmp-keyboard",
                "match_strategy": "extensions-section",
                "accessible_name": "",
                "menu_item_count": 13,
                "target_index": 11,
                "down_presses": 2,
                "menu_closed": True,
                "expected_path": expected_path,
                "clipboard_text": expected_path,
                "clipboard_mimes": ["text/plain;charset=utf-8", "text/plain"],
            },
        )
        validated = _validate_copy_path_events(
            keyboard_passing,
            "AnduinOS-Image.png",
            "anduinostest",
        )
        self.assertEqual(expected_path, validated["clipboard_text"])

        pointer_passing = self._events(
            {
                "event": "qmp-click",
                "request": "copy-path-context-menu-right-click",
                "button": "right",
                "target": "AnduinOS-Image.png",
            },
            {
                "event": "copy-path-menu-observed",
                "filename": "AnduinOS-Image.png",
                "application": "Files",
                "extension_library": library.replace("x86_64", "aarch64"),
                "open_method": "host-spice-right-click",
                "match_strategy": "accessible-label",
                "accessible_name": "复制路径",
                "menu_item_count": 13,
                "target_index": 11,
                "enabled": True,
                "showing": True,
            },
            {
                "event": "qmp-click",
                "request": "copy-path-menu-item-click",
                "button": "left",
                "target": "copy_path",
            },
            {
                "event": "copy-path-context-menu",
                "filename": "AnduinOS-Image.png",
                "application": "Files",
                "extension_library": library.replace("x86_64", "aarch64"),
                "open_method": "host-spice-right-click",
                "activation_method": "host-spice-left-click",
                "match_strategy": "accessible-label",
                "accessible_name": "复制路径",
                "menu_item_count": 13,
                "target_index": 11,
                "down_presses": 0,
                "menu_closed": True,
                "expected_path": expected_path,
                "clipboard_text": expected_path,
                "clipboard_mimes": ["text/plain;charset=utf-8"],
            },
        )
        _validate_copy_path_events(
            pointer_passing,
            "AnduinOS-Image.png",
            "anduinostest",
        )

        # Reject built-in Nautilus Copy MIME types (false positive guard).
        with self.assertRaisesRegex(TestFailure, "exact plain-text path"):
            _validate_copy_path_events(
                keyboard_passing.replace(
                    '["text/plain;charset=utf-8", "text/plain"]',
                    '["x-special/gnome-copied-files", "text/uri-list", "text/plain;charset=utf-8"]',
                ),
                "AnduinOS-Image.png",
                "anduinostest",
            )
        # Reject wrong clipboard text.
        with self.assertRaisesRegex(TestFailure, "exact plain-text path"):
            _validate_copy_path_events(
                keyboard_passing.replace(
                    f'"clipboard_text": "{expected_path}"',
                    '"clipboard_text": "/tmp/wrong"',
                ),
                "AnduinOS-Image.png",
                "anduinostest",
            )
        # Reject unclosed menu.
        with self.assertRaisesRegex(TestFailure, "exact plain-text path"):
            _validate_copy_path_events(
                keyboard_passing.replace('"menu_closed": true', '"menu_closed": false'),
                "AnduinOS-Image.png",
                "anduinostest",
            )
        # Reject missing or foreign extension library.
        with self.assertRaisesRegex(TestFailure, "invalid Copy Path menu evidence"):
            _validate_copy_path_events(
                keyboard_passing.replace(
                    "libnautilus-copy-file-path.so",
                    "libnautilus-fileroller.so",
                ),
                "AnduinOS-Image.png",
                "anduinostest",
            )
        # Reject mismatched down-key navigation count.
        with self.assertRaisesRegex(TestFailure, "keyboard navigation"):
            _validate_copy_path_events(
                keyboard_passing.replace('"down_presses": 2', '"down_presses": 1'),
                "AnduinOS-Image.png",
                "anduinostest",
            )
        # Reject unexpected menu label when matched by accessible label.
        with self.assertRaisesRegex(TestFailure, "unexpected menu label"):
            _validate_copy_path_events(
                pointer_passing.replace(json.dumps("复制路径"), json.dumps("Copy")),
                "AnduinOS-Image.png",
                "anduinostest",
            )

        # Guest probe must use real host input, never synthetic AT-SPI actions.
        files_source = (ROOT / "assertions/guest/ui/files.py").read_text(
            encoding="utf-8"
        )
        probe = files_source.split("def verify_copy_path_context_menu", 1)[1].split(
            "def verify_image_open", 1
        )[0]
        self.assertIn('button="right"', probe)
        self.assertIn('key="shift-f10"', probe)
        self.assertIn('key="down"', probe)
        self.assertIn('key="ret"', probe)
        self.assertNotIn("do_action", probe)
        self.assertNotIn("perform_action", probe)

    def test_copy_path_menu_locator_supports_named_and_gtk422_unnamed_sections(self):
        from assertions.guest.ui import files as guest_files

        class FakeStates:
            def __init__(self, sensitive: bool = True):
                self._sensitive = sensitive

            def contains(self, state):
                return self._sensitive if state == guest_files.Atspi.StateType.SENSITIVE else False

        class FakeItem:
            def __init__(self, label: str, parent: object, shortcut: str = "", sensitive: bool = True):
                self._label = label
                self._parent = parent
                self._shortcut = shortcut
                self._states = FakeStates(sensitive)

            def get_name(self):
                return self._label

            def get_role_name(self):
                return "menu item"

            def get_child_count(self):
                return 0

            def get_parent(self):
                return self._parent

            def get_attributes(self):
                return {"toolkit": "GTK", "keyshortcuts": self._shortcut}

            def get_state_set(self):
                return self._states

        sec_open, sec_edit, sec_ops, sec_ext, sec_props = (
            object(),
            object(),
            object(),
            object(),
            object(),
        )
        unnamed_menu = [
            FakeItem("", sec_open, "Enter"),
            FakeItem("", sec_edit, "Control+C Alt+c"),
            FakeItem("", sec_ops, "Delete Alt+v"),
            FakeItem("", sec_ext, ""),
            FakeItem("", sec_props, "Alt+Enter Alt+r"),
        ]
        self.assertEqual(
            (3, "extensions-section", ""),
            guest_files._locate_copy_path_menu_item(unnamed_menu),
        )

        # Without the extensions section (Delete directly precedes Properties), fail closed.
        without_extension = [
            FakeItem("", sec_open, "Enter"),
            FakeItem("", sec_ops, "Delete Alt+v"),
            FakeItem("", sec_props, "Alt+Enter Alt+r"),
        ]
        with self.assertRaisesRegex(guest_files.UiFailure, "unique Copy Path extension item"):
            guest_files._locate_copy_path_menu_item(without_extension)

        # Disabled extension item must also fail closed.
        disabled_extension = [
            FakeItem("", sec_open, "Enter"),
            FakeItem("", sec_ops, "Delete Alt+v"),
            FakeItem("", sec_ext, "", sensitive=False),
            FakeItem("", sec_props, "Alt+Enter Alt+r"),
        ]
        with self.assertRaisesRegex(guest_files.UiFailure, "disabled"):
            guest_files._locate_copy_path_menu_item(disabled_extension)

        # Coexistence with another extension (e.g. Disk Snapshots Manager File History)
        # resolves Copy Path deterministically via its Alt+p mnemonic in either order.
        coexisting_after = [
            FakeItem("", sec_open, "Enter"),
            FakeItem("", sec_ops, "Delete Alt+v"),
            FakeItem("", sec_ext, ""),
            FakeItem("", sec_ext, "Alt+p"),
            FakeItem("", sec_props, "Alt+Enter Alt+r"),
        ]
        self.assertEqual(
            (3, "extensions-section", ""),
            guest_files._locate_copy_path_menu_item(coexisting_after),
        )
        coexisting_before = [
            FakeItem("", sec_open, "Enter"),
            FakeItem("", sec_ops, "Delete Alt+v"),
            FakeItem("", sec_ext, "Alt+p"),
            FakeItem("", sec_ext, ""),
            FakeItem("", sec_props, "Alt+Enter Alt+r"),
        ]
        self.assertEqual(
            (2, "extensions-section", ""),
            guest_files._locate_copy_path_menu_item(coexisting_before),
        )

        # Multiple unnamed extension items without Alt+p (or duplicate Alt+p) fail closed.
        ambiguous_extensions = [
            FakeItem("", sec_open, "Enter"),
            FakeItem("", sec_ops, "Delete Alt+v"),
            FakeItem("", sec_ext, ""),
            FakeItem("", sec_ext, ""),
            FakeItem("", sec_props, "Alt+Enter Alt+r"),
        ]
        with self.assertRaisesRegex(guest_files.UiFailure, "unique Copy Path extension item"):
            guest_files._locate_copy_path_menu_item(ambiguous_extensions)

        duplicate_mnemonic = [
            FakeItem("", sec_open, "Enter"),
            FakeItem("", sec_ops, "Delete Alt+v"),
            FakeItem("", sec_ext, "Alt+p"),
            FakeItem("", sec_ext, "Alt+p"),
            FakeItem("", sec_props, "Alt+Enter Alt+r"),
        ]
        with self.assertRaisesRegex(guest_files.UiFailure, r"multiple Alt\+p extension items"):
            guest_files._locate_copy_path_menu_item(duplicate_mnemonic)

        # When AT-SPI exposes accessible labels (with or without mnemonic), exact labels win first.
        named_zh = [
            FakeItem("打开", sec_open, "Enter"),
            FakeItem("复制路径(P)", sec_ext, "Alt+p"),
            FakeItem("属性", sec_props, "Alt+Enter"),
        ]
        self.assertEqual(
            (1, "accessible-label", "复制路径(P)"),
            guest_files._locate_copy_path_menu_item(named_zh),
        )


class SharingServicePreflightTests(unittest.TestCase):
    """Focused fail-closed checks for desktop-session readiness probes."""

    HEALTHY = "\n".join(
        (
            "before_pid=1702 before_restarts=0 before_active=active",
            "()",
            "sharing-dbus=ready",
            "after_pid=1702 after_restarts=0 after_active=active",
        )
    )

    def test_accepts_one_unchanged_dbus_service(self):
        _validate_sharing_service_preflight(self.HEALTHY, 0)

    def test_rejects_restart_or_process_replacement(self):
        restarted = self.HEALTHY.replace(
            "after_pid=1702 after_restarts=0",
            "after_pid=1901 after_restarts=1",
        )
        with self.assertRaisesRegex(TestFailure, "crashed and restarted"):
            _validate_sharing_service_preflight(restarted, 0)

    def test_rejects_missing_dbus_evidence(self):
        unavailable = self.HEALTHY.replace("sharing-dbus=ready\n", "")
        with self.assertRaisesRegex(TestFailure, "omitted its health evidence"):
            _validate_sharing_service_preflight(unavailable, 0)


class OobeAndDingMenuCompatTests(unittest.TestCase):
    """Verify OOBE first-login wait and 4/5-step DING Open-in-Terminal navigation."""

    def test_initial_setup_wait_timeout_extends_only_when_oobe_autostart_is_pending(self):
        from assertions.guest.ui import core as guest_core

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            autostart = root / "anduinos-oobe.desktop"
            marker = root / "anduinos-oobe-done"

            self.assertEqual(
                3.0,
                guest_core._initial_setup_wait_timeout(autostart=autostart, marker=marker),
            )
            autostart.write_text("[Desktop Entry]\nExec=anduinos-oobe --oobe\n", encoding="utf-8")
            self.assertEqual(
                20.0,
                guest_core._initial_setup_wait_timeout(autostart=autostart, marker=marker),
            )
            marker.write_text("", encoding="utf-8")
            self.assertEqual(
                3.0,
                guest_core._initial_setup_wait_timeout(autostart=autostart, marker=marker),
            )

    def test_desktop_terminal_menu_steps_follow_installed_ding_menu_and_appearance_entry(self):
        from assertions.guest.ui import shell as guest_shell

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            menu_js = root / "desktopMenu.js"
            appearance = root / "anduinos-appearance.desktop"

            self.assertEqual(
                4,
                guest_shell._desktop_terminal_menu_up_steps(
                    ding_menu_js=menu_js,
                    appearance_desktop=appearance,
                ),
            )
            menu_js.write_text("this._newMenuElement('Display Settings', 'display-settings');\n", encoding="utf-8")
            self.assertEqual(
                4,
                guest_shell._desktop_terminal_menu_up_steps(
                    ding_menu_js=menu_js,
                    appearance_desktop=appearance,
                ),
            )
            menu_js.write_text("this._newMenuElement('Appearance Settings', 'appearance-settings');\n", encoding="utf-8")
            with patch.dict(os.environ, {"XDG_DATA_DIRS": str(root / "empty-xdg")}):
                self.assertEqual(
                    4,
                    guest_shell._desktop_terminal_menu_up_steps(
                        ding_menu_js=menu_js,
                        appearance_desktop=appearance,
                    ),
                )
            appearance.write_text("[Desktop Entry]\nNoDisplay=true\n", encoding="utf-8")
            self.assertEqual(
                5,
                guest_shell._desktop_terminal_menu_up_steps(
                    ding_menu_js=menu_js,
                    appearance_desktop=appearance,
                ),
            )

    def test_desktop_terminal_oracle_accepts_five_up_steps_and_rejects_unexpected_extra(self):
        base_events = [
            {
                "event": "desktop-foreground",
                "request": "desktop-terminal-show-desktop",
                "shortcut_sent": False,
                "blockers_before": [],
                "blockers_after": [],
                "ding_frames": 1,
            },
            {
                "event": "qmp-click",
                "request": "desktop-background-context",
                "target": "desktop-background",
                "button": "right",
                "role": "frame",
                "application": "gjs",
                "bounds": [0, 0, 1280, 752],
            },
            *[
                {
                    "event": "qmp-key",
                    "request": f"desktop-terminal-menu-up-{n}",
                    "key": "up",
                }
                for n in range(1, 6)
            ],
            {
                "event": "qmp-key",
                "request": "desktop-terminal-menu-activate",
                "key": "ret",
            },
            {
                "event": "desktop-terminal",
                "phase": "opened",
                "visible": True,
                "application": "ptyxis",
                "windows": [["ptyxis", "frame", "桌面"]],
                "directory": "/home/anduinostest/桌面",
                "observed_cwds": ["/home/anduinostest/桌面"],
                "activation": "desktop-context-menu-keyboard",
                "menu_up_steps": 5,
            },
            {
                "event": "qmp-key",
                "request": "desktop-terminal-close",
                "key": "alt-f4",
            },
            {
                "event": "desktop-terminal",
                "phase": "closed",
                "visible": False,
            },
        ]
        _validate_desktop_terminal_events(
            "\n".join(json.dumps(item, ensure_ascii=False) for item in base_events)
        )

        # Reject an unexpected 6th Up step.
        with_sixth = list(base_events)
        with_sixth.insert(
            7,
            {"event": "qmp-key", "request": "desktop-terminal-menu-up-6", "key": "up"},
        )
        with self.assertRaisesRegex(TestFailure, "unexpected Up-key steps"):
            _validate_desktop_terminal_events(
                "\n".join(json.dumps(item, ensure_ascii=False) for item in with_sixth)
            )

        # Reject a wrong key on step 5.
        wrong_fifth = [dict(item) for item in base_events]
        wrong_fifth[6]["key"] = "down"
        with self.assertRaisesRegex(TestFailure, "unexpected Up-key steps"):
            _validate_desktop_terminal_events(
                "\n".join(json.dumps(item, ensure_ascii=False) for item in wrong_fifth)
            )


class FirstPartyGuiSmokeTests(unittest.TestCase):
    @staticmethod
    def _build_smoke_events(*, include_torrent: bool) -> list[dict[str, object]]:
        from assertions.desktop.session import _FIRST_PARTY_GUI_APP_SPECS

        events: list[dict[str, object]] = []
        verified: list[str] = []
        skipped: list[str] = []
        for app_id, command, required in _FIRST_PARTY_GUI_APP_SPECS:
            if not required and not include_torrent:
                skipped.append(app_id)
                events.append(
                    {
                        "event": "first-party-gui-app",
                        "app": app_id,
                        "command": command,
                        "status": "skipped-not-installed",
                    }
                )
            else:
                verified.append(app_id)
                events.append(
                    {
                        "event": "first-party-gui-app",
                        "app": app_id,
                        "command": command,
                        "status": "passed",
                        "application": command,
                        "window_title": app_id,
                        "bounds": [0, 0, 960, 640],
                        "startup_seconds": 0.42,
                    }
                )
        events.append(
            {
                "event": "first-party-gui-smoke",
                "verified_apps": verified,
                "skipped_apps": skipped,
                "failed_count": 0,
            }
        )
        return events

    def test_guest_and_host_first_party_gui_catalogs_stay_in_sync(self):
        from assertions.desktop.session import _FIRST_PARTY_GUI_APP_SPECS
        from assertions.guest.ui import session as guest_session

        self.assertEqual(guest_session.FIRST_PARTY_GUI_APPS, _FIRST_PARTY_GUI_APP_SPECS)
        self.assertIn("apps.anduinos-gui-smoke", _SHELL_DRIVER_CHECKS)

    def test_validator_accepts_resolute_and_stonking_and_rejects_defects(self):
        from assertions.desktop.session import _validate_first_party_gui_smoke_events

        resolute_events = self._build_smoke_events(include_torrent=False)
        resolute_summary = _validate_first_party_gui_smoke_events(
            "\n".join(json.dumps(item) for item in resolute_events)
        )
        self.assertEqual(["torrent-client", "app-center"], resolute_summary["skipped_apps"])

        stonking_events = self._build_smoke_events(include_torrent=True)
        stonking_summary = _validate_first_party_gui_smoke_events(
            "\n".join(json.dumps(item) for item in stonking_events)
        )
        self.assertEqual([], stonking_summary["skipped_apps"])
        self.assertIn("torrent-client", stonking_summary["verified_apps"])
        self.assertIn("app-center", stonking_summary["verified_apps"])

        # Reject skipping a required app.
        skipped_required = [dict(item) for item in resolute_events]
        skipped_required[0] = {
            "event": "first-party-gui-app",
            "app": "control-panel",
            "command": "anduinos-control-panel",
            "status": "skipped-not-installed",
        }
        skipped_required[-1] = {
            "event": "first-party-gui-smoke",
            "verified_apps": [
                item for item in resolute_events[-1]["verified_apps"] if item != "control-panel"
            ],
            "skipped_apps": ["control-panel", "torrent-client", "app-center"],
            "failed_count": 0,
        }
        with self.assertRaisesRegex(TestFailure, "missed required apps"):
            _validate_first_party_gui_smoke_events(
                "\n".join(json.dumps(item) for item in skipped_required)
            )

        # Reject tiny implausible window dimensions.
        tiny_window = [dict(item) for item in stonking_events]
        tiny_window[1]["bounds"] = [0, 0, 120, 80]
        with self.assertRaisesRegex(TestFailure, "valid Wayland window"):
            _validate_first_party_gui_smoke_events(
                "\n".join(json.dumps(item) for item in tiny_window)
            )

    def test_driver_center_vm_software_rendering_warning_guard(self):
        from assertions.guest.ui import session as guest_session

        with (
            patch.object(
                guest_session.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=0, stdout="kvm\n"),
            ),
            patch.object(
                guest_session,
                "_visible_process_labels",
                return_value={"Home", "Secure Boot", "Disk Encryption"},
            ),
        ):
            self.assertEqual(
                [],
                guest_session._driver_center_software_rendering_warnings_in_vm(100),
            )

        with (
            patch.object(
                guest_session.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=0, stdout="kvm\n"),
            ),
            patch.object(
                guest_session,
                "_visible_process_labels",
                return_value={"Home", "Software rendering", "Graphics acceleration unavailable"},
            ),
        ):
            warnings = guest_session._driver_center_software_rendering_warnings_in_vm(100)
            self.assertIn("Software rendering", warnings)
            self.assertIn("Graphics acceleration unavailable", warnings)

        # Bare metal (systemd-detect-virt rc=1) is never flagged as a VM false positive.
        with patch.object(
            guest_session.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=1, stdout="none\n"),
        ):
            self.assertEqual(
                [],
                guest_session._driver_center_software_rendering_warnings_in_vm(100),
            )

    def test_fatal_stderr_detector_catches_crashes_css_and_criticals(self):
        from assertions.guest.ui import session as guest_session

        sample = "\n".join(
            (
                "DeprecationWarning: harmless",
                "Gtk-WARNING **: 12:00:00.000: Theme parsing error: app.css:12:4: Expected a valid selector",
                "(anduinos-about:1234): Adwaita-CRITICAL **: 12:00:00.100: adw_window_set_content: assertion failed",
                "Traceback (most recent call last):",
                "thread 'main' panicked at src/main.rs:42",
            )
        )
        fatal = guest_session._first_party_gui_fatal_lines(sample)
        self.assertEqual(4, len(fatal))
        self.assertEqual([], guest_session._first_party_gui_fatal_lines("INFO: started cleanly\n"))

    def test_runner_scales_first_party_gui_smoke_timeout_for_acceleration(self):
        runner = object.__new__(FeatureSuiteRunner)
        runner._run_shell_driver = Mock()
        base = SimpleNamespace(scenario=SimpleNamespace(id="uefi-sb-online-btrfs"))
        artifacts = Path("/tmp/gui-smoke-artifacts")

        kvm_vm = SimpleNamespace(config=SimpleNamespace(acceleration="kvm"))
        runner._exercise_first_party_gui_smoke(kvm_vm, base, artifacts)
        self.assertEqual(240, runner._run_shell_driver.call_args.kwargs["timeout"])
        self.assertEqual("first-party-gui-smoke", runner._run_shell_driver.call_args.kwargs["mode"])

        tcg_vm = SimpleNamespace(config=SimpleNamespace(acceleration="tcg"))
        runner._exercise_first_party_gui_smoke(tcg_vm, base, artifacts)
        self.assertEqual(600, runner._run_shell_driver.call_args.kwargs["timeout"])

    def test_modal_subwindow_helper_requires_wireless_region_dialog(self):
        from assertions.guest.ui import session as guest_session

        main_only = [("anduinos-control-panel", "AnduinOS Control Panel", [0, 0, 1050, 710])]
        with patch.object(guest_session, "_find_process_windows", return_value=main_only):
            self.assertEqual(main_only[0], guest_session._find_process_window(42))
            self.assertIsNone(
                guest_session._find_process_window(42, expect_modal_subwindow=True)
            )

        with_modal = [
            ("anduinos-control-panel", "AnduinOS Control Panel", [0, 0, 1050, 710]),
            ("anduinos-control-panel", "Wireless Region", [200, 100, 620, 680]),
        ]
        with patch.object(guest_session, "_find_process_windows", return_value=with_modal):
            self.assertEqual(
                with_modal[1],
                guest_session._find_process_window(42, expect_modal_subwindow=True),
            )

    def test_appearance_settings_controls_validator_and_registration(self):
        from assertions.desktop.session import _validate_appearance_settings_events
        from assertions.guest.ui import session as guest_session

        self.assertIn("appearance.settings-controls", _SHELL_DRIVER_CHECKS)
        self.assertEqual(
            "_exercise_appearance_settings_controls",
            FeatureSuiteRunner.IMPLEMENTATION_METHODS["appearance.settings-controls"],
        )
        self.assertEqual(
            [key for key, _labels in guest_session._APPEARANCE_SECTIONS],
            ["theme", "layout", "taskbar", "desktop", "advanced"],
        )
        self.assertEqual({38}, guest_session._panel_size_heights("""'{"0":38}'"""))
        self.assertEqual({38, 48}, guest_session._panel_size_heights("""'{"0":38,"1":48}'"""))

        valid = {
            "event": "appearance-settings-controls",
            "sections_verified": ["theme", "layout", "taskbar", "desktop", "advanced"],
            "accent_tested": "green",
            "accent_restored": "blue",
            "compact_size_preserved_across_layout": True,
            "window_buttons_toggled": True,
            "center_new_windows_toggled": True,
            "ding_controls_sensitive": True,
            "fatal_stderr_count": 0,
        }
        summary = _validate_appearance_settings_events(json.dumps(valid))
        self.assertEqual("green", summary["accent_tested"])

        missing_section = dict(valid, sections_verified=["theme", "layout", "taskbar", "desktop"])
        with self.assertRaisesRegex(TestFailure, "all 5 sections"):
            _validate_appearance_settings_events(json.dumps(missing_section))

        clobbered_size = dict(valid, compact_size_preserved_across_layout=False)
        with self.assertRaisesRegex(TestFailure, "compact_size_preserved_across_layout"):
            _validate_appearance_settings_events(json.dumps(clobbered_size))

        same_accent = dict(valid, accent_tested="blue", accent_restored="blue")
        with self.assertRaisesRegex(TestFailure, "accent color transition"):
            _validate_appearance_settings_events(json.dumps(same_accent))

        fatal_stderr = dict(valid, fatal_stderr_count=1)
        with self.assertRaisesRegex(TestFailure, "fatal stderr"):
            _validate_appearance_settings_events(json.dumps(fatal_stderr))

    def test_runner_scales_appearance_settings_controls_timeout(self):
        runner = object.__new__(FeatureSuiteRunner)
        runner._run_shell_driver = Mock()
        base = SimpleNamespace(scenario=SimpleNamespace(id="uefi-sb-online-btrfs"))
        artifacts = Path("/tmp/appearance-controls-artifacts")

        kvm_vm = SimpleNamespace(config=SimpleNamespace(acceleration="kvm"))
        runner._exercise_appearance_settings_controls(kvm_vm, base, artifacts)
        self.assertEqual(180, runner._run_shell_driver.call_args.kwargs["timeout"])
        self.assertEqual(
            "appearance-settings-controls",
            runner._run_shell_driver.call_args.kwargs["mode"],
        )

        tcg_vm = SimpleNamespace(config=SimpleNamespace(acceleration="tcg"))
        runner._exercise_appearance_settings_controls(tcg_vm, base, artifacts)
        self.assertEqual(480, runner._run_shell_driver.call_args.kwargs["timeout"])

    def test_unlock_password_entry_ready_requires_mapped_reactive_editable_and_not_verifying(self):
        from assertions.desktop.session import _unlock_password_entry_ready

        ready = {
            "locked": True,
            "greeter": False,
            "dialogVisible": True,
            "authPromptVisible": True,
            "passwordFocused": True,
            "passwordEntryMapped": True,
            "passwordEntryReactive": True,
            "passwordEntryEditable": True,
            "passwordEntryReady": True,
            "passwordLength": 0,
            "verificationStatus": 1,
        }
        self.assertTrue(_unlock_password_entry_ready(ready))
        for field, value in (
            ("locked", False),
            ("greeter", True),
            ("dialogVisible", False),
            ("authPromptVisible", False),
            ("passwordFocused", False),
            ("passwordEntryMapped", False),
            ("passwordEntryReactive", False),
            ("passwordEntryEditable", False),
            ("passwordEntryReady", False),
            ("verificationStatus", 5),
        ):
            with self.subTest(field=field, value=value):
                self.assertFalse(_unlock_password_entry_ready({**ready, field: value}))

    def test_unlock_pam_failure_detection_and_secret_sanitization(self):
        from assertions.desktop.session import (
            _sanitize_unlock_diagnostics,
            _unlock_auth_error_message,
            _unlock_pam_failure_lines,
        )

        journal = "\n".join(
            (
                "[  120.10] host gdm-password][6913]: pam_unix(gdm-password:auth): authentication failure; logname=anduinostest uid=0 euid=0 tty=/dev/tty1 user=anduinostest",
                "[  120.10] host gdm-password][6913]: pam_unix(gdm-password:auth): authentication failure; logname=anduinostest uid=0 euid=0 tty=/dev/tty1 user=anduinostest",
                "[  121.00] host gdm-password][7032]: gkr-pam: unlocked login keyring",
            )
        )
        failures = _unlock_pam_failure_lines(journal)
        self.assertEqual(1, len(failures))
        self.assertIn("pam_unix(gdm-password:auth): authentication failure", failures[0])

        zh_msg, zh_err = _unlock_auth_error_message(
            {
                "authMessage": "抱歉，密码验证失败，请再试一次。",
                "authMessageStyle": "login-dialog-message login-dialog-message-warning",
                "authMessageIsError": True,
            }
        )
        self.assertEqual("抱歉，密码验证失败，请再试一次。", zh_msg)
        self.assertTrue(zh_err)

        hint_msg, hint_err = _unlock_auth_error_message(
            {
                "authMessage": "Place your finger on the reader",
                "authMessageStyle": "login-dialog-message login-dialog-message-hint",
                "authMessageIsError": False,
            }
        )
        self.assertEqual("Place your finger on the reader", hint_msg)
        self.assertFalse(hint_err)

        secret = "SuperSecret-2473!"
        sanitized = _sanitize_unlock_diagnostics(
            {
                "password": secret,
                "secret": secret,
                "passwordText": secret,
                "nested": [f"typed {secret} here", {"note": f"echo={secret}"}],
                "length": len(secret),
            },
            secret=secret,
        )
        rendered = json.dumps(sanitized)
        self.assertNotIn(secret, rendered)
        self.assertNotIn("passwordText", sanitized)
        self.assertEqual(len(secret), sanitized["length"])
        self.assertIn("[REDACTED]", rendered)

    def test_unlock_outcome_classification_decouples_input_pam_lock_and_theme(self):
        from assertions.desktop.session import (
            _classify_unlock_outcome,
            _validate_unlock_outcome,
        )

        theme = "Fluent-round-Dark"
        unlocked_good = {
            "pid": 123,
            "locked": False,
            "greeter": False,
            "selected": theme,
            "application": f"/usr/share/themes/{theme}/gnome-shell/gnome-shell.css",
            "stylesheets": [],
            "unlockEnabled": True,
            "unlockActive": False,
            "desktopActive": True,
        }
        locked_snap = dict(unlocked_good, locked=True, unlockActive=True, desktopActive=False, verificationStatus=1)

        self.assertEqual(
            "passed",
            _classify_unlock_outcome(
                variant="dark", round_index=1, expected_theme=theme, pid=123,
                expected_password_length=18, observed_password_length=18,
                input_delivered=True, snapshot=unlocked_good,
            )[0],
        )

        with self.assertRaisesRegex(TestFailure, r"\[password-input-not-delivered\]"):
            _validate_unlock_outcome(
                variant="dark", round_index=1, expected_theme=theme, pid=123,
                expected_password_length=18, observed_password_length=11,
                input_delivered=False, snapshot=locked_snap,
            )

        with self.assertRaisesRegex(TestFailure, r"\[authentication-failed\]") as auth_ctx:
            _validate_unlock_outcome(
                variant="dark", round_index=1, expected_theme=theme, pid=123,
                expected_password_length=18, observed_password_length=18,
                input_delivered=True, snapshot=locked_snap,
                pam_failure_lines=["pam_unix(gdm-password:auth): authentication failure"],
                auth_message="抱歉，密码验证失败，请再试一次。",
                auth_message_is_error=True,
            )
        self.assertNotIn("theme was not restored", str(auth_ctx.exception))

        with self.assertRaisesRegex(TestFailure, r"\[unlock-timeout-session-locked\]") as lock_ctx:
            _validate_unlock_outcome(
                variant="light", round_index=2, expected_theme=theme, pid=123,
                expected_password_length=18, observed_password_length=18,
                input_delivered=True, snapshot=locked_snap,
            )
        self.assertNotIn("theme was not restored", str(lock_ctx.exception))

        unlocked_bad_theme = dict(unlocked_good, application="/usr/share/themes/Adwaita/gnome-shell.css")
        with self.assertRaisesRegex(TestFailure, r"\[theme-not-restored-after-unlock\]"):
            _validate_unlock_outcome(
                variant="light", round_index=2, expected_theme=theme, pid=123,
                expected_password_length=18, observed_password_length=18,
                input_delivered=True, snapshot=unlocked_bad_theme,
            )

    def test_perform_lock_screen_unlock_wrong_password_reports_auth_failure_without_secret_leak(self):
        theme = "Fluent-round-Dark"
        wrong_secret = "Wrong-Password-2473!"
        base_locked = {
            "pid": 123,
            "locked": True,
            "greeter": False,
            "selected": theme,
            "application": f"/usr/share/themes/{theme}/gnome-shell/gnome-shell.css",
            "stylesheets": ["/usr/share/gnome-shell/extensions/unlock-theme@anduinos.com/readability.css"],
            "unlockEnabled": True,
            "unlockActive": True,
            "desktopActive": False,
            "dialogVisible": True,
            "authPromptVisible": False,
            "passwordFocused": False,
            "passwordEntryMapped": False,
            "passwordEntryReactive": False,
            "passwordEntryEditable": False,
            "passwordEntryReady": False,
            "passwordLength": None,
            "verificationStatus": None,
            "authMessage": None,
            "authMessageStyle": None,
            "authMessageIsError": False,
        }
        ready_empty = dict(
            base_locked,
            authPromptVisible=True,
            passwordFocused=True,
            passwordEntryMapped=True,
            passwordEntryReactive=True,
            passwordEntryEditable=True,
            passwordEntryReady=True,
            passwordLength=0,
            verificationStatus=1,
        )
        typed_full = dict(ready_empty, passwordLength=len(wrong_secret))
        verifying = dict(
            ready_empty,
            passwordEntryReactive=False,
            passwordEntryEditable=False,
            passwordEntryReady=False,
            verificationStatus=5,
        )
        rejected = dict(
            ready_empty,
            passwordLength=0,
            verificationStatus=1,
            authMessage="抱歉，密码验证失败，请再试一次。",
            authMessageStyle="login-dialog-message login-dialog-message-warning",
            authMessageIsError=True,
        )
        snapshots = iter([base_locked, ready_empty, ready_empty, typed_full, verifying, rejected, rejected])
        last_snap = rejected

        def read_snapshot():
            nonlocal last_snap
            try:
                last_snap = next(snapshots)
            except StopIteration:
                pass
            return last_snap

        runner = object.__new__(FeatureSuiteRunner)
        runner.username = "anduinostest"
        runner.password = "Valid-Pass-123!"
        runner._unlock_pam_cursor = Mock(return_value="s=cursor-pam-1")
        runner._query_unlock_pam_journal = Mock(
            return_value="[120.5] host gdm-password][6913]: pam_unix(gdm-password:auth): authentication failure; user=anduinostest"
        )
        serial = Mock()
        serial.capture_output.return_value = contextlib.nullcontext()
        serial.run.side_effect = [
            CommandResult("Session=2\nActive=yes\nLockedHint=yes\n", 0),
            CommandResult("(true,)\n", 0),
        ]
        qmp = Mock()
        vm = SimpleNamespace(serial=serial, qmp=qmp, screenshot=Mock())

        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            with patch("business.desktop.theme.time.sleep"):
                with self.assertRaisesRegex(TestFailure, r"\[authentication-failed\]") as ctx:
                    runner._perform_lock_screen_unlock(
                        vm,
                        artifacts=artifacts,
                        read_snapshot=read_snapshot,
                        observe=Mock(),
                        matches=lambda *_args: False,
                        variant="dark",
                        round_index=1,
                        selected=theme,
                        pid=123,
                        password=wrong_secret,
                    )
            self.assertNotIn(wrong_secret, str(ctx.exception))
            self.assertNotIn("theme was not restored", str(ctx.exception))
            diag_file = artifacts / "unlock-theme-dark-r1-diagnostics.json"
            self.assertTrue(diag_file.is_file())
            diag_text = diag_file.read_text(encoding="utf-8")
            self.assertNotIn(wrong_secret, diag_text)
            diag = json.loads(diag_text)
            self.assertEqual("authentication-failed", diag["outcome"])
            self.assertEqual(len(wrong_secret), diag["expected_password_length"])
            self.assertEqual(len(wrong_secret), diag["observed_password_length"])
            self.assertTrue(diag["guest"]["pam_failure_lines"])
            # Must open prompt with ret, never blind shift+ret.
            sent_keys = [c.args[0] for c in qmp.send_key.call_args_list]
            self.assertNotIn("shift", sent_keys)
            self.assertEqual(["ret", "ret"], sent_keys)

    def test_perform_lock_screen_unlock_retries_dropped_keystroke_and_restores_theme(self):
        theme = "Fluent-round-Light"
        valid_secret = "AnduinOS-Test-123!"
        ready_empty = {
            "pid": 456,
            "locked": True,
            "greeter": False,
            "selected": theme,
            "application": f"/usr/share/themes/{theme}/gnome-shell/gnome-shell.css",
            "stylesheets": ["/usr/share/gnome-shell/extensions/unlock-theme@anduinos.com/readability.css"],
            "unlockEnabled": True,
            "unlockActive": True,
            "desktopActive": False,
            "dialogVisible": True,
            "authPromptVisible": True,
            "passwordFocused": True,
            "passwordEntryMapped": True,
            "passwordEntryReactive": True,
            "passwordEntryEditable": True,
            "passwordEntryReady": True,
            "passwordLength": 0,
            "verificationStatus": 1,
            "authMessage": None,
            "authMessageStyle": None,
            "authMessageIsError": False,
        }
        dropped = dict(ready_empty, passwordLength=len(valid_secret) - 2)
        typed_full = dict(ready_empty, passwordLength=len(valid_secret))
        unlocked_restored = dict(
            ready_empty,
            locked=False,
            stylesheets=[],
            unlockActive=False,
            desktopActive=True,
            dialogVisible=False,
            authPromptVisible=False,
            passwordFocused=False,
            passwordEntryReady=False,
            passwordLength=None,
        )
        # Prompt already visible + ready (3 reads), attempt 1 dropped (2 reads),
        # attempt 2 full (1 read), Phase A unlocked (1 read), Phase B restored (1 read).
        state = {"phase": "ready", "type_calls": 0}
        clock = {"now": 0.0}

        def fake_monotonic():
            clock["now"] += 0.5
            return clock["now"]

        def fake_type(_text, **_kwargs):
            state["type_calls"] += 1
            state["phase"] = "dropped" if state["type_calls"] == 1 else "full"

        def fake_send_key(key, **_kwargs):
            if key == "ret" and state["phase"] == "full":
                state["phase"] = "unlocked"

        def read_snapshot():
            if state["phase"] == "ready":
                return ready_empty
            if state["phase"] == "dropped":
                return dropped
            if state["phase"] == "full":
                return typed_full
            return unlocked_restored

        runner = object.__new__(FeatureSuiteRunner)
        runner.username = "anduinostest"
        runner.password = valid_secret
        runner._unlock_pam_cursor = Mock(return_value="s=cursor-pam-2")
        runner._query_unlock_pam_journal = Mock(
            return_value="[130.1] host gdm-password][7032]: gkr-pam: unlocked login keyring"
        )
        serial = Mock()
        serial.capture_output.return_value = contextlib.nullcontext()
        serial.run.side_effect = [
            CommandResult("Session=2\nActive=yes\nLockedHint=no\n", 0),
            CommandResult("(false,)\n", 0),
        ]
        qmp = Mock()
        qmp.type_text.side_effect = fake_type
        qmp.send_key.side_effect = fake_send_key
        vm = SimpleNamespace(serial=serial, qmp=qmp, screenshot=Mock())

        def matches(snapshot, locked, name, pid):
            try:
                _validate_unlock_theme(snapshot, locked=locked, theme=name, pid=pid)
                return True
            except TestFailure:
                return False

        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            with patch("business.desktop.theme.time.sleep"), patch(
                "business.desktop.theme.time.monotonic", side_effect=fake_monotonic
            ):
                summary = runner._perform_lock_screen_unlock(
                    vm,
                    artifacts=artifacts,
                    read_snapshot=read_snapshot,
                    observe=Mock(return_value=ready_empty),
                    matches=matches,
                    variant="light",
                    round_index=2,
                    selected=theme,
                    pid=456,
                    password=valid_secret,
                    input_delivery_timeout=1.0,
                )
            self.assertEqual("passed", summary["outcome"])
            self.assertEqual(2, summary["delivery_attempts"])
            self.assertTrue(summary["theme_restored"])
            diag_text = (artifacts / "unlock-theme-light-r2-diagnostics.json").read_text(encoding="utf-8")
            self.assertNotIn(valid_secret, diag_text)
            self.assertEqual(2, qmp.type_text.call_count)
            self.assertIn(call("ctrl-a"), qmp.send_key.call_args_list)
            self.assertIn(call("backspace"), qmp.send_key.call_args_list)

    def test_unlock_theme_observer_reads_length_only_and_suite_runs_repeated_dark_light_rounds(self):
        observer = (ROOT / "fixtures/unlock_theme.mjs").read_text(encoding="utf-8")
        self.assertIn("entry?.get_text === 'function' ? entry.get_text().length : null", observer)
        self.assertIn("passwordEntryReady", observer)
        self.assertIn("passwordEntryMapped", observer)
        self.assertIn("verificationStatus", observer)
        self.assertIn("authMessageIsError", observer)

        theme_source = (ROOT / "business/desktop/theme.py").read_text(encoding="utf-8")
        self.assertIn('(("dark", 1), ("light", 1), ("dark", 2), ("light", 2))', theme_source)
        self.assertNotIn('qmp.send_key("shift"', theme_source)

    def test_perform_lock_screen_unlock_ignores_stale_prior_error_message_on_valid_retry(self):
        theme = "Fluent-round-Dark"
        valid_secret = "AnduinOS-Test-123!"
        stale_ready = {
            "pid": 789,
            "locked": True,
            "greeter": False,
            "selected": theme,
            "application": f"/usr/share/themes/{theme}/gnome-shell/gnome-shell.css",
            "stylesheets": ["/usr/share/gnome-shell/extensions/unlock-theme@anduinos.com/readability.css"],
            "unlockEnabled": True,
            "unlockActive": True,
            "desktopActive": False,
            "dialogVisible": True,
            "authPromptVisible": True,
            "passwordFocused": True,
            "passwordEntryMapped": True,
            "passwordEntryReactive": True,
            "passwordEntryEditable": True,
            "passwordEntryReady": True,
            "passwordLength": 0,
            "verificationStatus": 1,
            "authMessage": "抱歉，密码验证失败，请再试一次。",
            "authMessageStyle": "login-dialog-message login-dialog-message-warning",
            "authMessageIsError": True,
        }
        stale_typed = dict(stale_ready, passwordLength=len(valid_secret))
        stale_verifying = dict(
            stale_ready,
            passwordEntryReactive=False,
            passwordEntryEditable=False,
            passwordEntryReady=False,
            verificationStatus=5,
        )
        unlocked_restored = dict(
            stale_ready,
            locked=False,
            stylesheets=[],
            unlockActive=False,
            desktopActive=True,
            dialogVisible=False,
            authPromptVisible=False,
            passwordFocused=False,
            passwordEntryReady=False,
            passwordLength=None,
            authMessage=None,
            authMessageStyle=None,
            authMessageIsError=False,
        )
        # First 3 reads for ready check, 1 read for typed length, 1 read still showing
        # stale authMessage right after ret, 1 read verifying, then unlocked!
        sequence = iter(
            [stale_ready, stale_ready, stale_ready, stale_typed, stale_typed, stale_verifying, unlocked_restored, unlocked_restored]
        )
        last = unlocked_restored

        def read_snapshot():
            nonlocal last
            try:
                last = next(sequence)
            except StopIteration:
                pass
            return last

        runner = object.__new__(FeatureSuiteRunner)
        runner.username = "anduinostest"
        runner.password = valid_secret
        runner._unlock_pam_cursor = Mock(return_value="s=cursor-pam-retry")
        runner._query_unlock_pam_journal = Mock(return_value="")
        serial = Mock()
        serial.capture_output.return_value = contextlib.nullcontext()
        serial.run.side_effect = [
            CommandResult("Session=2\nActive=yes\nLockedHint=no\n", 0),
            CommandResult("(false,)\n", 0),
        ]
        vm = SimpleNamespace(serial=serial, qmp=Mock(), screenshot=Mock())

        def matches(snapshot, locked, name, pid):
            try:
                _validate_unlock_theme(snapshot, locked=locked, theme=name, pid=pid)
                return True
            except TestFailure:
                return False

        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            with patch("business.desktop.theme.time.sleep"):
                summary = runner._perform_lock_screen_unlock(
                    vm,
                    artifacts=artifacts,
                    read_snapshot=read_snapshot,
                    observe=Mock(return_value=stale_ready),
                    matches=matches,
                    variant="dark",
                    round_index=2,
                    selected=theme,
                    pid=789,
                    password=valid_secret,
                )
            self.assertEqual("passed", summary["outcome"])
            self.assertTrue(summary["theme_restored"])

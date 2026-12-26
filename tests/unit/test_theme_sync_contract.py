"""Isolated regression tests for the installed desktop theme-sync contract gate."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from business.install.contracts import _desktop_session_contract_script


FAKE_GSETTINGS = r'''#!/usr/bin/python3
import json, os, sys
from pathlib import Path

state_path = Path(os.environ["STATE_FILE"])
state = json.loads(state_path.read_text(encoding="utf-8"))
behavior = json.loads(os.environ["BEHAVIOR"])

SUFFIXES = {
    "blue": "",
    "teal": "-teal",
    "green": "-green",
    "yellow": "-yellow",
    "orange": "-orange",
    "red": "-red",
    "pink": "-pink",
    "purple": "-purple",
    "slate": "-grey",
}

cmd = sys.argv[1]
if cmd == "list-keys":
    for key in ("cursor-theme", "cursor-size", "color-scheme", "accent-color", "gtk-theme", "icon-theme"):
        print(key)
    raise SystemExit(0)

schema, key = sys.argv[2], sys.argv[3]
if cmd == "get":
    val = state[f"{schema}::{key}"]
    print(val if isinstance(val, int) else f"'{val}'")
    raise SystemExit(0)

if cmd == "set":
    val = sys.argv[4]
    state[f"{schema}::{key}"] = val
    if (
        schema == "org.gnome.desktop.interface"
        and key == "accent-color"
        and behavior.get("sync_enabled", True)
    ):
        suffix = SUFFIXES.get(val, "")
        dark = state["org.gnome.desktop.interface::color-scheme"] == "prefer-dark"
        gtk = f"Fluent-round{suffix}-{'Dark' if dark else 'Light'}"
        icon = f"Fluent{suffix}-{'dark' if dark else 'light'}"
        if state["org.gnome.desktop.interface::gtk-theme"].startswith("Fluent"):
            state["org.gnome.desktop.interface::gtk-theme"] = gtk
        if behavior.get("clobber_custom_icon", False) or state["org.gnome.desktop.interface::icon-theme"].startswith("Fluent"):
            state["org.gnome.desktop.interface::icon-theme"] = icon
        if behavior.get("sync_shell", True) and state["org.gnome.shell.extensions.user-theme::name"].startswith("Fluent"):
            state["org.gnome.shell.extensions.user-theme::name"] = gtk
    state_path.write_text(json.dumps(state), encoding="utf-8")
    raise SystemExit(0)

raise SystemExit(2)
'''

FAKE_SYSTEMCTL = r'''#!/usr/bin/python3
import os, sys

args = sys.argv[1:]
if "show" in args and "DefaultTimeoutStopUSec" in args:
    print("10s")
    raise SystemExit(0)
if "is-active" in args and "theme-sync.service" in args:
    status = os.environ.get("THEME_SYNC_STATE", "active")
    print(status)
    raise SystemExit(0 if status == "active" else 3)
raise SystemExit(2)
'''


class ThemeSyncContractTests(unittest.TestCase):
    def _run_contract(
        self,
        *,
        theme_sync_state: str = "active",
        retired_present: str | None = None,
        sync_enabled: bool = True,
        sync_shell: bool = True,
        clobber_custom_icon: bool = False,
    ) -> tuple[subprocess.CompletedProcess[str], dict]:
        with tempfile.TemporaryDirectory(prefix="theme-sync-contract-") as td:
            root = Path(td)
            extensions = root / "extensions"
            extensions.mkdir()
            if retired_present is not None:
                (extensions / retired_present).mkdir()
            cursors = root / "cursors"
            cursors.mkdir()
            (cursors / "left_ptr").write_text("", encoding="utf-8")

            bins = root / "bin"
            bins.mkdir()
            for name, body in (("gsettings", FAKE_GSETTINGS), ("systemctl", FAKE_SYSTEMCTL)):
                path = bins / name
                path.write_text(body, encoding="utf-8")
                path.chmod(0o755)

            state_file = root / "state.json"
            state_file.write_text(
                json.dumps(
                    {
                        "org.gnome.desktop.interface::cursor-theme": "Fluent-dark-cursors",
                        "org.gnome.desktop.interface::cursor-size": 32,
                        "org.gnome.desktop.peripherals.touchpad::click-method": "areas",
                        "org.gnome.desktop.interface::color-scheme": "prefer-dark",
                        "org.gnome.desktop.interface::accent-color": "blue",
                        "org.gnome.desktop.interface::gtk-theme": "Fluent-round-Dark",
                        "org.gnome.desktop.interface::icon-theme": "Fluent-dark",
                        "org.gnome.shell.extensions.user-theme::name": "Fluent-round-Dark",
                    }
                ),
                encoding="utf-8",
            )

            script = _desktop_session_contract_script(
                extension_dir=extensions,
                cursor_dir=cursors,
                poll_timeout_seconds=0.4,
            )
            result = subprocess.run(
                ["bash", "-lc", script],
                env={
                    **os.environ,
                    "PATH": f"{bins}:{os.environ['PATH']}",
                    "STATE_FILE": str(state_file),
                    "THEME_SYNC_STATE": theme_sync_state,
                    "BEHAVIOR": json.dumps(
                        {
                            "sync_enabled": sync_enabled,
                            "sync_shell": sync_shell,
                            "clobber_custom_icon": clobber_custom_icon,
                        }
                    ),
                },
                capture_output=True,
                text=True,
                timeout=15,
            )
            return result, json.loads(state_file.read_text(encoding="utf-8"))

    def test_contract_passes_and_restores_default_theme_state(self):
        result, final_state = self._run_contract()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("theme-sync-service=active", result.stdout)
        self.assertIn("theme-sync-purple=ok", result.stdout)
        self.assertIn("theme-sync-custom-icon-preserved=ok", result.stdout)
        self.assertIn("theme-sync-restored=ok", result.stdout)
        self.assertEqual(final_state["org.gnome.desktop.interface::accent-color"], "blue")
        self.assertEqual(final_state["org.gnome.desktop.interface::gtk-theme"], "Fluent-round-Dark")
        self.assertEqual(final_state["org.gnome.desktop.interface::icon-theme"], "Fluent-dark")
        self.assertEqual(final_state["org.gnome.shell.extensions.user-theme::name"], "Fluent-round-Dark")

    def test_contract_fails_when_theme_sync_service_is_inactive(self):
        result, _ = self._run_contract(theme_sync_state="inactive")
        self.assertNotEqual(result.returncode, 0)

    def test_contract_fails_when_retired_brgvos_extension_is_present(self):
        result, _ = self._run_contract(retired_present="accent-icons-theme@brgvos")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("accent-icons-theme@brgvos", result.stderr)

    def test_contract_fails_when_accent_sync_or_shell_sync_is_broken(self):
        for kwargs in ({"sync_enabled": False}, {"sync_shell": False}):
            with self.subTest(**kwargs):
                result, final_state = self._run_contract(**kwargs)
                self.assertNotEqual(result.returncode, 0)
                # Even on failure, EXIT trap restores the original user session settings.
                self.assertEqual(final_state["org.gnome.desktop.interface::accent-color"], "blue")
                self.assertEqual(final_state["org.gnome.desktop.interface::icon-theme"], "Fluent-dark")

    def test_contract_fails_when_custom_adwaita_icon_is_clobbered(self):
        result, _ = self._run_contract(clobber_custom_icon=True)
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()

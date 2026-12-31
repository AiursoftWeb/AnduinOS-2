"""Installed-system feature suites executed on disposable qcow2 overlays."""

from __future__ import annotations

import base64
import json
import hashlib
import re
import shlex
import shutil
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable

from PIL import Image, UnidentifiedImageError

from framework.base import PromotedBase, discard_overlay
from assertions.install import assert_release_contract
from assertions.desktop import *  # noqa: F403
from framework.errors import TestFailure
from framework.feature_model import FeatureSuite
from fixtures.builder import build_file_integration_fixtures
from framework.grub import render_installed_grub_restoration
from framework.guest_driver import GuestUiDriver
from assertions.journal import (
    JournalPolicy,
    classify_scoped_journal_blockers,
    parse_geoclue_diagnostics,
    parse_journal_jsonl,
    parse_package_versions,
    render_geoclue_diagnostics_script,
    render_guest_collection_script,
    render_verdict,
)
from framework.qemu import QemuVm, is_kvm_vm, scale_for_acceleration
from business.install import (
    RunnerOptions,
    _authenticate_gdm_account,
    _gdm_user_optional,
    _desktop_command,
    _graphical_user,
    _graphical_user_optional,
    _login_gdm,
    _power_off,
    _retrieve_file,
    _retrieve_tree,
    _run_with_qmp_key_requests,
)
from framework.visual import (
    assert_cpu_z_thumbnail,
    assert_wechat_login_window,
    assert_pointer_motion,
    assert_settings_about_logo,
    assert_fixture_quadrants,
    assert_start_button_logo,
    assert_swapcontrol_green,
    assert_theme_transition,
    plymouth_match,
)


_SHELL_DRIVER_CHECKS = frozenset(
    {
        "shell.initial-overview-hidden",
        "shortcut.super-tab",
        "shortcut.alt-tab",
        "shortcut.super-i",
        "branding.settings-about-logo",
        "appearance.swapcontrol-green",
        "apps.anduinos-gui-smoke",
        "appearance.settings-controls",
        "shortcut.super-u",
        "shortcut.super-shift-s",
        "branding.start-button-logo",
        "panel.pin-application",
        "panel.remove-menu-localized",
        "shell.appindicator-roundtrip",
        "desktop.icons-visible",
        "desktop.context-menu-terminal",
        "desktop.create-shortcut",
        "search.store-search",
        "store.spotify-public",
        "app.ghex-install",
    }
)
_SHORTCUT_FIXTURE_CHECKS = frozenset({"shortcut.alt-tab"})
_PANEL_FIXTURE_CHECKS = frozenset(
    {
        "panel.pin-application",
        "panel.remove-menu-localized",
        "desktop.create-shortcut",
    }
)
_INDICATOR_FIXTURE_CHECKS = frozenset({"shell.appindicator-roundtrip"})
_LOCAL_ARCMENU_SEARCH_CHECKS = frozenset(
    {
        "app.ghex-install",
        "panel.pin-application",
        "desktop.create-shortcut",
    }
)
_LOCAL_SEARCH_DRIVER_MODES = frozenset(
    {
        "public-ghex-install",
        "shell-panel-pin",
        "shell-panel-pin-persisted",
        "shell-panel-remove",
        "shell-desktop-shortcut",
    }
)
_SOFTWARE_SEARCH_DRIVER_MODES = frozenset(
    {
        "shell-store-search",
        "public-wechat-install",
    }
)


def _launch_looking_glass_module(
    vm: QemuVm,
    *,
    framework_root: Path,
    username: str,
    artifacts: Path,
    module_path: str,
    evidence_name: str,
    label: str,
) -> None:
    """Upload the prompt probe, open Looking Glass, and import a Shell module."""

    from assertions.notifications import PROMPT_PROBE, _wait_shell_prompt

    assert vm.serial is not None and vm.qmp is not None
    console, qmp = vm.serial, vm.qmp
    console.upload(framework_root / "fixtures/shell_prompt.py", PROMPT_PROBE, 0o644)
    dialog_timeout = scale_for_acceleration(vm, kvm=5, non_kvm=30)
    for _ in range(3):
        qmp.send_key("esc")
        qmp.send_key("alt-f2", hold_ms=150)
        if _wait_shell_prompt(
            console,
            artifacts,
            "run-dialog",
            timeout=dialog_timeout,
            check=False,
            user=username,
            evidence_name=evidence_name,
        ):
            break
    else:
        raise TestFailure(f"{label} Run dialog never became ready")

    def prompt(kind: str, text: str = "") -> None:
        _wait_shell_prompt(
            console,
            artifacts,
            kind,
            text,
            user=username,
            evidence_name=evidence_name,
        )

    qmp.type_text("lg", interval=0.15)
    prompt("run-dialog", "lg")
    qmp.send_key("ret")
    prompt("looking-glass")
    expression = f'import("file://{module_path}")'
    qmp.type_text(expression, interval=0.05)
    prompt("looking-glass", expression)
    qmp.send_key("ret")


# Domain mixins intentionally share the VM/session vocabulary from this module.
__all__ = tuple(name for name in globals() if not name.startswith("__"))

"""Verify installer AT-SPI compatibility across legacy and grouped summary layouts."""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch


TESTS_ROOT = Path(__file__).resolve().parents[1]


class _FakeStateSet:
    def __init__(self, states: set[int]) -> None:
        self._states = states

    def contains(self, state: int) -> bool:
        return state in self._states


class _FakeNode:
    def __init__(
        self,
        node_name: str = "",
        node_role: str = "label",
        *,
        children: tuple[_FakeNode, ...] = (),
        showing: bool = True,
    ) -> None:
        self._name = node_name
        self._role = node_role
        self._children = children
        self._showing = showing

    def get_name(self) -> str:
        return self._name

    def get_role_name(self) -> str:
        return self._role

    def get_child_count(self) -> int:
        return len(self._children)

    def get_child_at_index(self, index: int) -> _FakeNode:
        return self._children[index]

    def get_state_set(self) -> _FakeStateSet:
        return _FakeStateSet({1} if self._showing else set())


def _load_ui_modules():
    """Import guest UI modules without requiring python3-atspi on the test host."""

    fake_atspi = types.ModuleType("Atspi")
    fake_atspi.StateType = types.SimpleNamespace(
        SHOWING=1,
        DEFUNCT=2,
        SENSITIVE=3,
        CHECKED=4,
        PRESSED=5,
        EXPANDED=6,
    )
    fake_gio = types.ModuleType("Gio")
    fake_repo = types.ModuleType("gi.repository")
    fake_repo.Atspi = fake_atspi
    fake_repo.Gio = fake_gio
    fake_gi = types.ModuleType("gi")
    fake_gi.require_version = lambda *_args, **_kwargs: None
    fake_gi.repository = fake_repo

    saved = {}
    for mod_name in (
        "gi",
        "gi.repository",
        "assertions.guest.ui.core",
        "assertions.guest.ui.installer",
    ):
        if mod_name in sys.modules:
            saved[mod_name] = sys.modules[mod_name]

    try:
        sys.modules["gi"] = fake_gi
        sys.modules["gi.repository"] = fake_repo
        sys.modules.pop("assertions.guest.ui.core", None)
        sys.modules.pop("assertions.guest.ui.installer", None)
        if str(TESTS_ROOT) not in sys.path:
            sys.path.insert(0, str(TESTS_ROOT))
        core = importlib.import_module("assertions.guest.ui.core")
        installer = importlib.import_module("assertions.guest.ui.installer")
        return core, installer
    finally:
        for mod_name in (
            "gi",
            "gi.repository",
            "assertions.guest.ui.core",
            "assertions.guest.ui.installer",
        ):
            sys.modules.pop(mod_name, None)
        sys.modules.update(saved)


def _flatten(roots: tuple[_FakeNode, ...]) -> tuple[_FakeNode, ...]:
    result: list[_FakeNode] = []
    stack = list(reversed(roots))
    while stack:
        current = stack.pop()
        result.append(current)
        stack.extend(reversed(current._children))
    return tuple(result)


def _action_row(
    title: str,
    value: str,
    *,
    subtitle: str = "",
    accessible_label: str | None = None,
) -> _FakeNode:
    kids = [_FakeNode(title, "label")]
    if subtitle:
        kids.append(_FakeNode(subtitle, "label"))
    kids.append(_FakeNode(value, "label"))
    return _FakeNode(
        accessible_label if accessible_label is not None else title,
        "list item",
        children=tuple(kids),
    )


class InstallerSummaryCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.core, cls.installer = _load_ui_modules()

    def _base_config(self, **overrides: object) -> dict[str, object]:
        cfg: dict[str, object] = {
            "filesystem": "btrfs",
            "hostname": "AnduinOS-VM",
            "ssh": "enabled",
            "automatic_login": False,
            "passwordless_sudo": True,
            "network": "online",
            "rime": True,
            "online_features": True,
        }
        cfg.update(overrides)
        return cfg

    def test_legacy_single_label_summary_still_passes(self) -> None:
        summary_block = "\n".join(
            (
                "Filesystem: btrfs",
                "Computer Name: anduinos-vm",
                "SSH password login: enabled",
                "Automatic desktop login: disabled",
                "Account security: password required for login; sudo does not require a password",
                "Install input method: AnduinOS Rime",
                "System updates: download and install",
                "Third-party drivers: detect and install (may include non-free software)",
                "Extended multimedia formats: download and install",
            )
        )
        nodes = (_FakeNode(summary_block, "label"),)
        with (
            patch.object(self.installer, "visible_nodes", return_value=nodes),
            patch.object(self.installer, "event") as mock_event,
        ):
            self.installer.assert_summary_plan(self._base_config())
        mock_event.assert_called_once_with(
            "summary-plan", filesystem="btrfs", hostname="anduinos-vm"
        )

    def test_grouped_action_rows_without_a11y_override_pass_for_btrfs_and_ext4(
        self,
    ) -> None:
        for fs, fs_label, subtitle in (
            ("btrfs", "Btrfs", "Btrfs 文件压缩: 均衡（默认）"),
            ("ext4", "EXT4", ""),
        ):
            with self.subTest(filesystem=fs):
                rows = (
                    _action_row("安装输入法", "AnduinOS Rime"),
                    _action_row("系统更新", "下载并安装"),
                    _action_row(
                        "第三方驱动程序",
                        "检测并安装（可能包含非自由软件）",
                    ),
                    _action_row("扩展多媒体格式", "下载并安装"),
                    _action_row("文件系统", fs_label, subtitle=subtitle),
                    _action_row(
                        "磁盘加密",
                        "LUKS2",
                        subtitle="已保存紧急恢复密钥 · 磁盘交换空间已加密；休眠不可用",
                    ),
                    _action_row("计算机名称", "anduinos-vm"),
                    _action_row("账户安全", "登录需要密码; sudo 不需要密码"),
                    _action_row("自动登录桌面", "已禁用"),
                    _action_row("SSH 密码登录", "已启用"),
                )
                with (
                    patch.object(
                        self.installer,
                        "visible_nodes",
                        return_value=_flatten(rows),
                    ),
                    patch.object(self.installer, "event"),
                ):
                    self.installer.assert_summary_plan(
                        self._base_config(filesystem=fs, encrypted=True)
                    )

    def test_grouped_action_rows_with_accessible_labels_pass_offline_ext4(
        self,
    ) -> None:
        rows = (
            _action_row(
                "Install input method",
                "do not install",
                accessible_label="Install input method: do not install",
            ),
            _action_row(
                "System updates",
                "do not install",
                accessible_label="System updates: do not install",
            ),
            _action_row(
                "Third-party drivers",
                "do not install",
                accessible_label="Third-party drivers: do not install",
            ),
            _action_row(
                "Extended multimedia formats",
                "do not install",
                accessible_label="Extended multimedia formats: do not install",
            ),
            _action_row(
                "Filesystem",
                "EXT4",
                accessible_label="Filesystem: EXT4",
            ),
            _action_row(
                "Computer Name",
                "anduinos-vm",
                accessible_label="Computer Name: anduinos-vm",
            ),
            _action_row(
                "Account security",
                "password required for login; sudo requires the account password",
                accessible_label=(
                    "Account security: password required for login; "
                    "sudo requires the account password"
                ),
            ),
            _action_row(
                "Automatic desktop login",
                "enabled",
                accessible_label="Automatic desktop login: enabled",
            ),
            _action_row(
                "SSH password login",
                "disabled",
                accessible_label="SSH password login: disabled",
            ),
        )
        cfg = self._base_config(
            filesystem="ext4",
            ssh="disabled",
            automatic_login=True,
            passwordless_sudo=False,
            network="offline",
            rime=False,
            online_features=False,
        )
        with (
            patch.object(
                self.installer, "visible_nodes", return_value=_flatten(rows)
            ),
            patch.object(self.installer, "event"),
        ):
            self.installer.assert_summary_plan(cfg)

    def test_grouped_action_rows_do_not_cross_match_values_across_rows(
        self,
    ) -> None:
        rows = (
            _action_row("Install input method", "do not install"),
            _action_row("System updates", "download and install"),
            # Drivers are enabled here, while input method says "do not install".
            # Expecting online_features=False MUST fail instead of borrowing
            # "do not install" from another row.
            _action_row(
                "Third-party drivers",
                "detect and install (may include non-free software)",
            ),
            _action_row("Extended multimedia formats", "do not install"),
            _action_row("Filesystem", "Btrfs"),
            _action_row("Computer Name", "anduinos-vm"),
            _action_row(
                "Account security",
                "password required for login; sudo does not require a password",
            ),
            _action_row("Automatic desktop login", "disabled"),
            _action_row("SSH password login", "enabled"),
        )
        cfg = self._base_config(rime=False, online_features=False)
        with (
            patch.object(
                self.installer, "visible_nodes", return_value=_flatten(rows)
            ),
            self.assertRaises(self.core.UiFailure),
        ):
            self.installer.assert_summary_plan(cfg)

    def test_wrong_filesystem_fails_in_grouped_summary(self) -> None:
        rows = (
            _action_row("Filesystem", "Btrfs", accessible_label="Filesystem: Btrfs"),
        )
        with (
            patch.object(
                self.installer, "visible_nodes", return_value=_flatten(rows)
            ),
            self.assertRaises(self.core.UiFailure),
        ):
            self.installer.assert_summary_plan(
                self._base_config(filesystem="ext4")
            )

    def test_recommended_swap_alias_matches_legacy_and_icon_only_labels(
        self,
    ) -> None:
        candidates = self.core.aliases("recommended_swap")
        for label in (
            "✓ Best performance — AnduinOS recommended Swap size.",
            "Best performance — AnduinOS recommended Swap size.",
            "✓ 最佳性能 — AnduinOS 建议的交换空间大小。",
            "最佳性能 — AnduinOS 建议的交换空间大小。",
        ):
            with self.subTest(label=label):
                self.assertTrue(
                    self.core.matches(_FakeNode(label, "label"), candidates)
                )


if __name__ == "__main__":
    unittest.main()

"""Regression tests for balanced, fail-closed journal classification."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from framework.errors import ConfigurationError, TestFailure
from assertions.journal import (
    JournalEntry,
    JournalPolicy,
    classify_scoped_journal_blockers,
    is_background_service_timeout_finding,
    is_geoclue_startup_timeout_finding,
    merge_journal_entries,
    parse_geoclue_diagnostics,
    parse_journal_jsonl,
    render_geoclue_diagnostics_script,
    render_guest_collection_script,
    render_tdx_host_script,
    render_verdict,
)
from business.install import ScenarioRunner
from framework.serial import CommandResult


ROOT = Path(__file__).parents[1]
POLICY_PATH = ROOT / "assertions/journal-policy.json"
VERSIONS = {
    "gdm3": "50.1-0ubuntu0.1",
    "gnome-shell-extension-desktop-icons-ng-anduinos": "2.0.2-2+resolute",
    "gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos": "2.1.2-0+resolute",
    "gnome-shell": "50.1-0ubuntu1.2",
    "gnome-settings-daemon": "50.0-1ubuntu1",
    "malcontent": "0.14.0-0ubuntu1.2",
    "mutter-common": "50.1-0ubuntu2.2",
    "polkitd": "127-2ubuntu1.1",
    "spice-vdagent": "0.23.0-1",
}

DASH_NULL_ICON = "\n".join(
    (
        'JS ERROR: TypeError: can\'t access property "ensure_style", firstIcon.icon is null',
        "_adjustIconSize@resource:///org/gnome/shell/ui/dash.js:602:9",
        "_redisplay@resource:///org/gnome/shell/ui/dash.js:791:14",
        "_runDeferredWork@resource:///org/gnome/shell/ui/main.js:986:31",
        "_runAllDeferredWork@resource:///org/gnome/shell/ui/main.js:995:25",
        "queueDeferredWork/_deferredTimeoutId<@resource:///org/gnome/shell/ui/main.js:1079:13",
        "_init/this.timeout_add_seconds_once/id<@resource:///org/gnome/gjs/modules/core/overrides/GLib.js:444:13",
        "@resource:///org/gnome/shell/ui/init.js:20:20",
    )
)


def scenario(**overrides):
    values = {
        "automatic_login": True,
        "desktop_contracts": True,
        "rime": True,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def entry(
    message: str,
    component: str,
    *,
    priority: int = 4,
    cursor: str = "cursor-1",
    scope: str = "system",
) -> JournalEntry:
    return JournalEntry(
        cursor=cursor,
        timestamp="1786780000000000",
        priority=priority,
        message=message,
        identifiers=(component,),
        scopes=(scope,),
    )


class JournalPolicyShapeTests(unittest.TestCase):
    def test_repository_policy_is_narrow_and_owned(self):
        policy = JournalPolicy.load(POLICY_PATH)
        self.assertEqual(
            {
                "gdm-autologin-keyring-locked",
                "gnome51-autologin-keyring-no-password",
                "gnome50-keyboard-null-variant",
                "gnome51-keyboard-unset-xkb-options",
                "gnome50-gdm-media-keys-null-table",
                "gnome50-autologin-media-keys-proxy-race",
                "gnome50-sharing-closed-dbus",
                "gnome50-transient-stack-position",
                "ding-gtk422-transient-a11y-toplevel",
                "ding-gtk3-accent-switch-atk-null-state",
                "malcontent-timerd-same-second-span-null",
                "gnome50-hidden-dash-null-icon",
                "gnome50-super-i-hidden-dash-null-icon",
                "spice-vdagent-tty-switch-no-active-session",
                "polkit-subject-exited-during-panel-session-recreation",
            },
            {item.id for item in policy.known_diagnostics},
        )
        self.assertEqual(
            (
                "gdm3",
                "gnome-settings-daemon",
                "gnome-shell",
                "gnome-shell-extension-desktop-icons-ng-anduinos",
                "gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos",
                "libpam-gnome-keyring",
                "malcontent",
                "mutter-common",
                "polkitd",
                "spice-vdagent",
            ),
            policy.packages,
        )
        for item in policy.known_diagnostics:
            if item.id == "ding-gtk422-transient-a11y-toplevel":
                self.assertIsNone(item.version_glob)
            else:
                self.assertTrue(item.version_glob)
                self.assertNotEqual("*", item.version_glob)
            self.assertTrue(item.owner)
            self.assertGreater(len(item.reason), 40)
            expected_budget = {
                "spice-vdagent-tty-switch-no-active-session": 16,
                "ding-gtk3-accent-switch-atk-null-state": 8,
                "malcontent-timerd-same-second-span-null": 6,
                "gnome50-sharing-closed-dbus": 2,
            }.get(item.id, 1)
            self.assertEqual(expected_budget, item.max_occurrences)
            self.assertNotIn(".*", item.message_regex)

    def test_invalid_or_unbounded_policy_is_rejected(self):
        raw = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
        raw["known_diagnostics"][0]["max_occurrences"] = 0
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "policy.json"
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaisesRegex(ConfigurationError, "max_occurrences"):
                JournalPolicy.load(path)

    def test_guest_collection_is_structured_and_scope_specific(self):
        policy = JournalPolicy.load(POLICY_PATH)
        system = render_guest_collection_script(policy)
        user = render_guest_collection_script(policy, user=True)
        self.assertIn("journalctl -b --no-pager -o json", system)
        self.assertNotIn("journalctl --user", system)
        self.assertIn("journalctl --user -b --no-pager -o json", user)
        self.assertIn("ensure_ascii=False", system)


class JournalClassificationTests(unittest.TestCase):
    def setUp(self):
        self.policy = JournalPolicy.load(POLICY_PATH)

    def test_three_known_gnome50_diagnostics_are_reported_not_hidden(self):
        entries = (
            entry(
                "gkr-pam: couldn't unlock the login keyring.",
                "gdm-autologin]",
                priority=3,
                cursor="gdm",
            ),
            entry(
                "g_variant_unref: assertion 'value != NULL' failed",
                "gsd-keyboard",
                cursor="keyboard",
            ),
            entry(
                "meta_window_set_stack_position_no_sync: assertion "
                "'window->stack_position >= 0' failed",
                "gnome-shell",
                cursor="shell",
            ),
        )
        verdict = self.policy.classify(entries, scenario(), VERSIONS)
        self.assertTrue(verdict.passed)
        self.assertEqual(0, len(verdict.blockers))
        self.assertEqual(3, len(verdict.known_diagnostics))
        report = render_verdict(verdict)
        self.assertIn("Journal release verdict: PASS", report)
        self.assertIn("gdm-autologin-keyring-locked", report)

    def test_known_diagnostic_is_blocking_outside_its_exact_scenario(self):
        item = entry(
            "gkr-pam: couldn't unlock the login keyring.",
            "gdm-autologin]",
            priority=3,
        )
        verdict = self.policy.classify(
            (item,),
            scenario(automatic_login=False),
            VERSIONS,
        )
        self.assertFalse(verdict.passed)
        self.assertIn(
            "does not apply",
            verdict.blockers[0].reason,
        )

    def test_gnome51_keyring_diagnostic_is_exact_and_autologin_only(self):
        message = "gkr-pam: couldn't unlock the login keyring."
        item = entry(message, "gdm-autologin]", priority=3)
        versions = dict(VERSIONS, **{
            "gdm3": "51.0-0ubuntu1.1", "libpam-gnome-keyring": "51.1-1",
        })
        accepted = self.policy.classify((item,), scenario(), versions)
        self.assertTrue(accepted.passed)
        self.assertEqual(
            "gnome51-autologin-keyring-no-password",
            accepted.known_diagnostics[0].rule_id,
        )
        for test_scenario, test_versions, items in (
            (scenario(automatic_login=False), versions, (item,)),
            (scenario(), dict(versions, **{"libpam-gnome-keyring": "51.1-2"}), (item,)),
            (scenario(), versions, (entry(message, "gdm-password]", priority=3),)),
            (scenario(), versions, (item, entry(message, "gdm-autologin]", priority=3, cursor="second"))),
        ):
            with self.subTest(items=items, versions=test_versions):
                self.assertFalse(self.policy.classify(items, test_scenario, test_versions).passed)

    def test_tdx_optional_host_message_requires_guest_capability_evidence(self):
        item = entry(
            "virt/tdx: TDX not supported by the host platform",
            "kernel",
            priority=3,
        )
        self.assertFalse(self.policy.classify((item,), scenario(), VERSIONS).passed)
        verdict = self.policy.classify(
            (item,), scenario(), VERSIONS, tdx_host_unavailable=True
        )
        self.assertTrue(verdict.passed)
        self.assertEqual("tdx-host-capability-absent", verdict.known_diagnostics[0].rule_id)

    def test_tdx_classification_rejects_other_errors_and_repetition(self):
        message = "virt/tdx: TDX not supported by the host platform"
        for items in (
            (entry("virt/tdx: XSAVE is required for TDX", "kernel", priority=3),),
            (entry(message, "unrelated-daemon", priority=3),),
            (entry(message + " (initialization failed)", "kernel", priority=3),),
            (entry(message, "kernel", priority=3, cursor="first"),
             entry(message, "kernel", priority=3, cursor="second")),
        ):
            with self.subTest(items=items):
                verdict = self.policy.classify(
                    items, scenario(), VERSIONS, tdx_host_unavailable=True
                )
                self.assertFalse(verdict.passed)
                self.assertTrue(verdict.blockers)

    def test_render_tdx_host_script_scopes_7_3_0_generic_kernels_with_evidence(self):
        import io
        import shlex
        from contextlib import redirect_stdout
        from unittest.mock import patch

        command = shlex.split(render_tdx_host_script())
        self.assertEqual(["python3", "-c"], command[:2])
        script = command[2]

        def run_probe(release, *, machine="x86_64", config="CONFIG_INTEL_TDX_HOST=y\n",
                      cpuinfo="flags\t\t: fpu lm\n", cmdline="BOOT_IMAGE=/vmlinuz"):
            with tempfile.TemporaryDirectory() as directory:
                root_dir = Path(directory)
                boot = root_dir / "boot"
                proc = root_dir / "proc"
                boot.mkdir()
                proc.mkdir()
                (boot / f"config-{release}").write_text(config, encoding="utf-8")
                (proc / "cpuinfo").write_text(cpuinfo, encoding="utf-8")
                (proc / "cmdline").write_text(cmdline, encoding="utf-8")

                orig_path = Path

                def mapped_path(value):
                    if value == "/boot":
                        return boot
                    if value == "/proc/cpuinfo":
                        return proc / "cpuinfo"
                    if value == "/proc/cmdline":
                        return proc / "cmdline"
                    return orig_path(value)

                stdout = io.StringIO()
                with (
                    patch("platform.machine", return_value=machine),
                    patch("platform.release", return_value=release),
                    patch("pathlib.Path", side_effect=mapped_path),
                    redirect_stdout(stdout),
                ):
                    exec(script, {})
                return json.loads(stdout.getvalue())

        for release in ("7.3.0-10-generic", "7.3.0-15-generic", "7.3.0-22-generic"):
            with self.subTest(release=release):
                self.assertTrue(run_probe(release)["tdx_host_unavailable"])

        for label, kwargs in (
            ("other-kernel-series", {"release": "7.4.0-1-generic"}),
            ("arm64", {"release": "7.3.0-15-generic", "machine": "aarch64"}),
            ("host-has-tdx", {"release": "7.3.0-15-generic", "cpuinfo": "flags\t\t: fpu tdx_host_platform\n"}),
            ("explicit-tdx", {"release": "7.3.0-15-generic", "cmdline": "quiet tdx=on"}),
            ("missing-config", {"release": "7.3.0-15-generic", "config": ""}),
        ):
            with self.subTest(case=label):
                self.assertFalse(run_probe(**kwargs)["tdx_host_unavailable"])

    def test_polkit_exited_subject_is_limited_to_panel_pin_session_recreation(self):
        subject = entry(
            "Error converting subject to JS object: Process 1040 terminated",
            "polkitd|polkit.service|/usr/lib/polkit-1/polkitd",
            priority=3,
        )
        accepted = self.policy.classify(
            (subject,), scenario(), VERSIONS, action_scope="shell-panel-pin"
        )
        self.assertTrue(accepted.passed)
        self.assertEqual(
            "polkit-subject-exited-during-panel-session-recreation",
            accepted.known_diagnostics[0].rule_id,
        )
        rejected = self.policy.classify(
            (subject,), scenario(), VERSIONS, action_scope="shell-panel-remove"
        )
        self.assertFalse(rejected.passed)

    def test_malcontent_same_second_span_null_is_exact_version_and_budgeted(self):
        component = (
            "malcontent-timerd|malcontent-time|"
            "malcontent-timerd.service|/usr/libexec/malcontent-timerd"
        )
        messages = (
            "mct_time_span_new: assertion 'start_time_secs < end_time_secs' failed",
            "mct_time_span_copy: assertion 'self != NULL' failed",
            "mct_time_span_get_start_time_secs: assertion 'self != NULL' failed",
            "mct_time_span_get_end_time_secs: assertion 'self != NULL' failed",
            "mct_time_span_free: assertion 'self != NULL' failed",
            "mct_time_span_free: assertion 'self != NULL' failed",
        )
        items = tuple(
            entry(msg, component, priority=4, cursor=f"mct-{idx}")
            for idx, msg in enumerate(messages)
        )
        accepted = self.policy.classify(items, scenario(), VERSIONS)
        self.assertTrue(accepted.passed)
        self.assertEqual(6, len(accepted.known_diagnostics))
        self.assertTrue(
            all(
                finding.rule_id == "malcontent-timerd-same-second-span-null"
                for finding in accepted.known_diagnostics
            )
        )
        for test_scenario, test_versions, test_items in (
            (scenario(automatic_login=False), VERSIONS, items[:1]),
            (scenario(), dict(VERSIONS, malcontent="0.14.0-0ubuntu1.3"), items[:1]),
            (scenario(), VERSIONS, items + (entry(messages[-1], component, cursor="mct-7"),)),
            (scenario(), VERSIONS, (entry("mct_other: assertion 'x != NULL' failed", component),)),
        ):
            with self.subTest(items=len(test_items), versions=test_versions["malcontent"]):
                self.assertFalse(
                    self.policy.classify(test_items, test_scenario, test_versions).passed
                )

    def test_ding_gtk3_accent_switch_atk_burst_is_resolute_gtk3_only_and_budgeted(self):
        component = "gnome-shell|user@1000.service|org.gnome.Shell@user.service|/usr/bin/gnome-shell"
        atk = "DING: (gjs:2313): Atk-CRITICAL **: 13:15:43.477: atk_state_set_contains_state: assertion 'ATK_IS_STATE_SET (set)' failed"
        unref = "DING: (gjs:2313): GLib-GObject-CRITICAL **: 13:15:43.477: g_object_unref: assertion 'G_IS_OBJECT (object)' failed"
        items = tuple(
            entry(msg, component, priority=6, cursor=f"ding-{idx}", scope="user")
            for idx, msg in enumerate((atk, atk, atk, unref, atk, atk, atk, unref))
        )
        for scope in ("", "installed-desktop-contracts"):
            verdict = self.policy.classify(items, scenario(), VERSIONS, action_scope=scope)
            self.assertTrue(verdict.passed)
            self.assertEqual(8, len(verdict.known_diagnostics))
            self.assertTrue(
                all(
                    finding.rule_id == "ding-gtk3-accent-switch-atk-null-state"
                    for finding in verdict.known_diagnostics
                )
            )
        # Must NOT apply on Stonking/GTK4 (missing gtk-3 package) or over budget or other errors.
        stonking_versions = {
            k: v
            for k, v in VERSIONS.items()
            if k != "gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos"
        }
        for test_scenario, test_versions, test_items in (
            (scenario(desktop_contracts=False), VERSIONS, items[:1]),
            (scenario(), stonking_versions, items[:1]),
            (
                scenario(),
                dict(VERSIONS, **{"gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos": "2.1.2-1+resolute"}),
                items[:1],
            ),
            (scenario(), VERSIONS, items + (entry(unref, component, priority=6, cursor="ding-9", scope="user"),)),
        ):
            with self.subTest(items=len(test_items), has_gtk3="gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos" in test_versions):
                self.assertFalse(
                    self.policy.classify(test_items, test_scenario, test_versions).passed
                )

    def test_known_diagnostic_expires_when_package_version_changes(self):
        item = entry(
            "g_variant_unref: assertion 'value != NULL' failed",
            "gsd-keyboard",
        )
        versions = dict(VERSIONS, **{"gnome-settings-daemon": "51.0-1"})
        verdict = self.policy.classify((item,), scenario(), versions)
        self.assertFalse(verdict.passed)
        self.assertIn("allowed 50.*", verdict.blockers[0].reason)

    def test_keyboard_diagnostic_applies_to_rime_feature_base(self):
        item = entry(
            "g_variant_unref: assertion 'value != NULL' failed",
            "gsd-keyboard",
        )
        accepted = self.policy.classify(
            (item,), scenario(desktop_contracts=False, rime=True), VERSIONS
        )
        no_rime = self.policy.classify(
            (item,), scenario(desktop_contracts=False, rime=False), VERSIONS
        )
        self.assertTrue(accepted.passed)
        self.assertEqual(
            "gnome50-keyboard-null-variant",
            accepted.known_diagnostics[0].rule_id,
        )
        self.assertFalse(no_rime.passed)

    def test_known_diagnostic_budget_excess_is_a_blocker(self):
        items = tuple(
            entry(
                "g_variant_unref: assertion 'value != NULL' failed",
                "gsd-keyboard",
                cursor=f"keyboard-{number}",
            )
            for number in (1, 2)
        )
        verdict = self.policy.classify(items, scenario(), VERSIONS)
        self.assertFalse(verdict.passed)
        self.assertEqual(1, len(verdict.known_diagnostics))
        self.assertEqual("diagnostic-budget-exceeded", verdict.blockers[0].kind)

    def test_gdm_media_keys_diagnostic_is_manual_login_only_and_excludes_user(self):
        message = "g_hash_table_size: assertion 'hash_table != NULL' failed"
        greeter = entry(
            message,
            "gsd-media-keys|user@60578.service|"
            "org.gnome.SettingsDaemon.MediaKeys.service|"
            "/usr/libexec/gsd-media-keys",
        )
        greeter_without_exe = entry(
            message,
            "gsd-media-keys|user@60578.service|"
            "org.gnome.SettingsDaemon.MediaKeys.service",
            cursor="greeter-without-exe",
        )
        user = entry(
            message,
            "gsd-media-keys|user@1000.service|"
            "org.gnome.SettingsDaemon.MediaKeys.service|"
            "/usr/libexec/gsd-media-keys",
        )
        user_without_exe = entry(
            message,
            "gsd-media-keys|user@1000.service|"
            "org.gnome.SettingsDaemon.MediaKeys.service",
            cursor="user-without-exe",
        )
        accepted = self.policy.classify(
            (greeter,), scenario(automatic_login=False), VERSIONS
        )
        accepted_without_exe = self.policy.classify(
            (greeter_without_exe,), scenario(automatic_login=False), VERSIONS
        )
        automatic = self.policy.classify(
            (greeter,), scenario(automatic_login=True), VERSIONS
        )
        installed_user = self.policy.classify(
            (user, user_without_exe), scenario(automatic_login=False), VERSIONS
        )
        self.assertTrue(accepted.passed)
        self.assertTrue(accepted_without_exe.passed)
        self.assertEqual(
            "gnome50-gdm-media-keys-null-table",
            accepted.known_diagnostics[0].rule_id,
        )
        self.assertEqual(
            "gnome50-gdm-media-keys-null-table",
            accepted_without_exe.known_diagnostics[0].rule_id,
        )
        self.assertFalse(automatic.passed)
        self.assertFalse(installed_user.passed)

    def test_autologin_media_keys_proxy_diagnostic_is_exact_and_budgeted(self):
        message = (
            "g_dbus_proxy_call_internal: assertion "
            "'G_IS_DBUS_PROXY (proxy)' failed"
        )
        component = (
            "gsd-media-keys|user@1000.service|"
            "org.gnome.SettingsDaemon.MediaKeys.service|"
            "/usr/libexec/gsd-media-keys"
        )
        item = entry(message, component)
        accepted = self.policy.classify((item,), scenario(), VERSIONS)
        self.assertTrue(accepted.passed)
        self.assertEqual(
            "gnome50-autologin-media-keys-proxy-race",
            accepted.known_diagnostics[0].rule_id,
        )
        for changed_item, changed_scenario, versions in (
            (item, scenario(automatic_login=False), VERSIONS),
            (item, scenario(desktop_contracts=False), VERSIONS),
            (entry(message, component.replace("user@1000", "user@60578")), scenario(), VERSIONS),
            (entry(message.replace("proxy", "connection"), component), scenario(), VERSIONS),
            (item, scenario(), dict(VERSIONS, **{"gnome-settings-daemon": "51.0-1"})),
        ):
            self.assertFalse(
                self.policy.classify((changed_item,), changed_scenario, versions).passed
            )
        excessive = self.policy.classify(
            (item, entry(message, component, cursor="second")), scenario(), VERSIONS
        )
        self.assertFalse(excessive.passed)
        self.assertEqual("diagnostic-budget-exceeded", excessive.blockers[0].kind)

    def test_sharing_diagnostic_is_exact_automatic_desktop_pair(self):
        message = (
            "g_dbus_connection_call_internal: assertion "
            "'G_IS_DBUS_CONNECTION (connection)' failed"
        )
        component = (
            "gsd-sharing|user@1000.service|"
            "org.gnome.SettingsDaemon.Sharing.service|/usr/libexec/gsd-sharing"
        )
        entries = (
            entry(message, component, cursor="sharing-1"),
            entry(message, component, cursor="sharing-2"),
        )
        accepted = self.policy.classify(entries, scenario(), VERSIONS)
        manual = self.policy.classify(
            entries, scenario(automatic_login=False), VERSIONS
        )
        excessive = self.policy.classify(
            (*entries, entry(message, component, cursor="sharing-3")),
            scenario(),
            VERSIONS,
        )
        self.assertTrue(accepted.passed)
        self.assertEqual(2, len(accepted.known_diagnostics))
        self.assertFalse(manual.passed)
        self.assertFalse(excessive.passed)
        self.assertEqual("diagnostic-budget-exceeded", excessive.blockers[0].kind)

    def test_ding_a11y_diagnostic_is_exact_and_budgeted_across_package_versions(self):
        message = (
            "DING: (gjs:1766): Gdk-CRITICAL **: 00:07:12.605: "
            "gdk_wayland_toplevel_set_a11y_properties: assertion "
            "'GDK_IS_WAYLAND_TOPLEVEL (toplevel)' failed"
        )
        item = entry(message, "gnome-shell", priority=6)
        accepted = self.policy.classify((item,), scenario(), VERSIONS)
        changed = self.policy.classify(
            (
                entry(
                    message.replace("toplevel)'", "surface)'"),
                    "gnome-shell",
                    priority=6,
                ),
            ),
            scenario(),
            VERSIONS,
        )
        excessive = self.policy.classify(
            (item, entry(message, "gnome-shell", priority=6, cursor="cursor-2")),
            scenario(),
            VERSIONS,
        )
        newer = self.policy.classify(
            (item,),
            scenario(),
            dict(
                VERSIONS,
                **{
                    "gnome-shell-extension-desktop-icons-ng-anduinos": (
                        "2.0.3-1+resolute"
                    )
                },
            ),
        )
        missing = self.policy.classify(
            (item,),
            scenario(),
            {
                name: version
                for name, version in VERSIONS.items()
                if name != "gnome-shell-extension-desktop-icons-ng-anduinos"
            },
        )
        wrong_scenario = self.policy.classify(
            (item,), scenario(desktop_contracts=False), VERSIONS
        )
        self.assertTrue(accepted.passed)
        self.assertEqual(
            "ding-gtk422-transient-a11y-toplevel",
            accepted.known_diagnostics[0].rule_id,
        )
        self.assertTrue(newer.passed)
        self.assertFalse(changed.passed)
        self.assertEqual("unexpected-journal-error", changed.blockers[0].kind)
        self.assertFalse(excessive.passed)
        self.assertEqual("diagnostic-budget-exceeded", excessive.blockers[0].kind)
        self.assertFalse(missing.passed)
        self.assertIn("<missing>", missing.blockers[0].reason)
        self.assertFalse(wrong_scenario.passed)

    def test_similar_but_unrecognized_error_cannot_use_exception(self):
        item = entry(
            "g_variant_unref: assertion 'different != NULL' failed",
            "gsd-keyboard",
        )
        verdict = self.policy.classify((item,), scenario(), VERSIONS)
        self.assertFalse(verdict.passed)
        self.assertEqual("unexpected-journal-error", verdict.blockers[0].kind)

    def test_spice_vdagent_diagnostic_is_only_known_during_the_tty6_action(self):
        item = entry(
            "Error getting active session: No data available",
            "spice-vdagentd.service",
            priority=3,
        )
        outside = self.policy.classify((item,), scenario(), VERSIONS)
        wrong_action = self.policy.classify(
            (item,),
            scenario(),
            VERSIONS,
            action_scope="shortcut-super-u",
        )
        during_switch = self.policy.classify(
            (item,),
            scenario(),
            VERSIONS,
            action_scope="tty6-branding",
        )
        self.assertFalse(outside.passed)
        self.assertFalse(wrong_action.passed)
        self.assertTrue(during_switch.passed)
        self.assertEqual(
            "spice-vdagent-tty-switch-no-active-session",
            during_switch.known_diagnostics[0].rule_id,
        )

    def test_hidden_dash_null_icon_is_only_known_for_proven_actions(self):
        item = entry(DASH_NULL_ICON, "gnome-shell")
        outside = self.policy.classify((item,), scenario(), VERSIONS)
        during_super_i = self.policy.classify(
            (item,),
            scenario(),
            VERSIONS,
            action_scope="shortcut-super-i",
        )
        wrong_action = self.policy.classify(
            (item,), scenario(), VERSIONS, action_scope="shortcut-super-u"
        )
        during_about = self.policy.classify(
            (item,),
            scenario(),
            VERSIONS,
            action_scope="settings-about-branding",
        )
        self.assertFalse(outside.passed)
        self.assertFalse(wrong_action.passed)
        self.assertTrue(during_super_i.passed)
        self.assertTrue(during_about.passed)
        self.assertEqual(
            "gnome50-super-i-hidden-dash-null-icon",
            during_super_i.known_diagnostics[0].rule_id,
        )
        self.assertEqual(
            "gnome50-hidden-dash-null-icon",
            during_about.known_diagnostics[0].rule_id,
        )

    def test_hidden_dash_exception_still_fails_on_drift_count_or_version(self):
        item = entry(DASH_NULL_ICON, "gnome-shell")
        changed = entry(
            DASH_NULL_ICON.replace("firstIcon.icon is null", "firstIcon is null"),
            "gnome-shell",
        )
        action = {"action_scope": "settings-about-branding"}
        drifted = self.policy.classify((changed,), scenario(), VERSIONS, **action)
        excessive = self.policy.classify(
            (item, entry(DASH_NULL_ICON, "gnome-shell", cursor="cursor-2")),
            scenario(),
            VERSIONS,
            **action,
        )
        expired = self.policy.classify(
            (item,),
            scenario(),
            dict(VERSIONS, **{"gnome-shell": "51.0-1"}),
            **action,
        )
        self.assertFalse(drifted.passed)
        self.assertEqual("unexpected-journal-error", drifted.blockers[0].kind)
        self.assertFalse(excessive.passed)
        self.assertEqual("diagnostic-budget-exceeded", excessive.blockers[0].kind)
        self.assertFalse(expired.passed)
        self.assertIn("allowed 50.*", expired.blockers[0].reason)

    def test_spice_vdagent_tty_switch_budget_and_version_remain_fail_closed(self):
        items = tuple(
            entry(
                "Error getting active session: No data available",
                "spice-vdagentd.service",
                priority=3,
                cursor=f"spice-{number}",
            )
            for number in range(17)
        )
        excessive = self.policy.classify(
            items,
            scenario(),
            VERSIONS,
            action_scope="tty6-branding",
        )
        expired = self.policy.classify(
            (items[0],),
            scenario(),
            dict(VERSIONS, **{"spice-vdagent": "0.24.0-1"}),
            action_scope="tty6-branding",
        )
        self.assertFalse(excessive.passed)
        self.assertEqual(
            "diagnostic-budget-exceeded",
            excessive.blockers[0].kind,
        )
        self.assertFalse(expired.passed)
        self.assertIn("allowed 0.23.*", expired.blockers[0].reason)

    def test_unknown_priority_three_and_high_priority_segfault_block(self):
        entries = (
            entry(
                "Failed to initialize AnduinOS session",
                "anduinos-service",
                priority=3,
                cursor="priority-three",
            ),
            entry(
                "process segfault at 0000000000000000",
                "gnome-shell",
                priority=6,
                cursor="segfault",
            ),
        )
        verdict = self.policy.classify(entries, scenario(), VERSIONS)
        self.assertFalse(verdict.passed)
        self.assertEqual(2, len(verdict.blockers))

    def test_failed_system_and_user_units_always_block(self):
        verdict = self.policy.classify(
            (),
            scenario(),
            VERSIONS,
            failed_system_units=("broken.service loaded failed failed",),
            failed_user_units=("bad-user.service loaded failed failed",),
        )
        self.assertFalse(verdict.passed)
        self.assertEqual(
            ["failed-unit", "failed-unit"],
            [item.kind for item in verdict.blockers],
        )

    def test_duplicate_system_and_user_cursor_counts_once(self):
        system = entry(
            "g_variant_unref: assertion 'value != NULL' failed",
            "gsd-keyboard",
            scope="system",
        )
        user = entry(
            system.message,
            "gsd-keyboard",
            scope="user",
        )
        merged = merge_journal_entries((system, user))
        self.assertEqual(1, len(merged))
        self.assertEqual(("system", "user"), merged[0].scopes)
        verdict = self.policy.classify((system, user), scenario(), VERSIONS)
        self.assertTrue(verdict.passed)
        self.assertEqual(1, verdict.candidate_count)

    def test_malformed_json_evidence_fails_closed(self):
        with self.assertRaisesRegex(TestFailure, "Malformed system journal JSON"):
            parse_journal_jsonl("not-json", "system")

    def test_nonfatal_observation_does_not_block(self):
        item = entry(
            "Ordinary informational warning",
            "example",
            priority=5,
        )
        verdict = self.policy.classify((item,), scenario(), VERSIONS)
        self.assertTrue(verdict.passed)
        self.assertEqual(1, len(verdict.observations))


class JournalGateIntegrationTests(unittest.TestCase):
    def test_runner_keeps_known_diagnostics_as_visible_passing_evidence(self):
        raw_entries = "\n".join(
            json.dumps(
                {
                    "cursor": cursor,
                    "timestamp": "1786780000000000",
                    "priority": priority,
                    "message": message,
                    "identifiers": [component],
                }
            )
            for cursor, priority, component, message in (
                (
                    "gdm",
                    3,
                    "gdm-autologin]",
                    "gkr-pam: couldn't unlock the login keyring.",
                ),
                (
                    "keyboard",
                    4,
                    "gsd-keyboard",
                    "g_variant_unref: assertion 'value != NULL' failed",
                ),
                (
                    "shell",
                    4,
                    "gnome-shell",
                    "meta_window_set_stack_position_no_sync: assertion "
                    "'window->stack_position >= 0' failed",
                ),
            )
        )
        console = _JournalConsole(raw_entries)
        runner = object.__new__(ScenarioRunner)
        runner.defaults = SimpleNamespace(username="anduinostest")
        runner.journal_policy = JournalPolicy.load(POLICY_PATH)
        statuses = []
        runner.status = lambda case, message: statuses.append((case, message))
        vm = SimpleNamespace(serial=console)
        test_scenario = scenario()
        test_scenario.id = "journal-integration"

        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            runner._assert_journal_health(vm, test_scenario, artifacts)
            verdict = json.loads(
                (artifacts / "installed-journal-verdict.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertTrue(verdict["passed"])
            self.assertEqual(3, verdict["summary"]["known_diagnostics"])
            self.assertEqual(0, verdict["summary"]["blockers"])
            self.assertTrue(
                (artifacts / "installed-journal-functional-health.txt").is_file()
            )
            self.assertIn(
                "gsd-media-keys-service=active",
                (artifacts / "installed-journal-functional-health.txt").read_text(
                    encoding="utf-8"
                ),
            )
            self.assertEqual(
                json.loads(POLICY_PATH.read_text(encoding="utf-8")),
                json.loads(
                    (artifacts / "journal-policy.json").read_text(
                        encoding="utf-8"
                    )
                ),
            )
            self.assertIn(
                "KNOWN DIAGNOSTICS",
                (artifacts / "installed-system-journal-gate.txt").read_text(
                    encoding="utf-8"
                ),
            )
        self.assertTrue(any("0 blockers" in message for _, message in statuses))

    def test_runner_still_fails_an_unknown_error(self):
        raw = json.dumps(
            {
                "cursor": "unknown",
                "timestamp": "1786780000000000",
                "priority": 3,
                "message": "AnduinOS desktop service failed unexpectedly",
                "identifiers": ["anduinos-desktop"],
            }
        )
        console = _JournalConsole(raw)
        runner = object.__new__(ScenarioRunner)
        runner.defaults = SimpleNamespace(username="anduinostest")
        runner.journal_policy = JournalPolicy.load(POLICY_PATH)
        runner.status = lambda *_args: None
        vm = SimpleNamespace(serial=console)
        test_scenario = scenario()
        test_scenario.id = "journal-unknown"

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(TestFailure, "1 unexpected"):
                runner._assert_journal_health(
                    vm,
                    test_scenario,
                    Path(directory),
                )

    def test_geoclue_startup_timeout_remains_blocking_with_separate_attribution(self):
        policy = JournalPolicy.load(POLICY_PATH)
        geoclue_entries = (
            entry(
                "geoclue.service: start operation timed out. Terminating.",
                "systemd",
                priority=4,
                cursor="gc-1",
            ),
            entry(
                "geoclue.service: Failed with result 'timeout'.",
                "systemd",
                priority=4,
                cursor="gc-2",
            ),
            entry(
                "Failed to start geoclue.service - Location Lookup Service.",
                "systemd",
                priority=3,
                cursor="gc-3",
            ),
        )
        verdict = policy.classify(geoclue_entries, scenario(), VERSIONS, action_scope="shell-store-search")
        self.assertFalse(verdict.passed)
        self.assertTrue(all(is_geoclue_startup_timeout_finding(item) for item in verdict.blockers))
        self.assertTrue(all(is_background_service_timeout_finding(item) for item in verdict.blockers))
        classified = classify_scoped_journal_blockers(verdict)
        self.assertEqual("background-service-startup-timeout", classified["category"])
        self.assertTrue(classified["geoclue_timeout_detected"])
        self.assertEqual(["geoclue.service"], classified["services"])
        self.assertEqual([], classified["other_blockers"])

        mixed_entries = geoclue_entries + (
            entry("JS ERROR: TypeError: search actor missing", "gnome-shell", priority=3, cursor="gs-1"),
        )
        mixed_verdict = policy.classify(mixed_entries, scenario(), VERSIONS, action_scope="shell-store-search")
        self.assertFalse(mixed_verdict.passed)
        mixed_classified = classify_scoped_journal_blockers(mixed_verdict)
        self.assertEqual("mixed-journal-blockers", mixed_classified["category"])
        self.assertEqual(1, len(mixed_classified["other_blockers"]))
        self.assertTrue(mixed_classified["geoclue_timeout_detected"])

    def test_geoclue_diagnostics_script_compiles_and_parser_is_fail_safe(self):
        import os
        import shlex
        import subprocess

        script = render_geoclue_diagnostics_script()
        tokens = shlex.split(script)
        self.assertEqual(["python3", "-c"], tokens[:2])
        compile(tokens[2], "<geoclue-diagnostics>", "exec")
        self.assertIn("geoclue.service", tokens[2])
        self.assertIn("org.freedesktop.GeoClue2", tokens[2])
        self.assertIn("libglib2.0-0t64", tokens[2])
        self.assertIn("busctl", tokens[2])

        # Execute the inline script with stub commands including a `not-installed\t`
        # package (such as `dbus` on dbus-broker systems) to guarantee clean JSON.
        with tempfile.TemporaryDirectory() as directory:
            stubs = Path(directory)
            (stubs / "systemctl").write_text(
                "#!/bin/sh\n"
                "printf 'Id=geoclue.service\\nActiveState=active\\nSubState=running\\n"
                "Result=success\\nMainPID=0\\nExecMainStartTimestampMonotonic=9275965\\n"
                "ActiveEnterTimestampMonotonic=9325178\\n'\n",
                encoding="utf-8",
            )
            (stubs / "busctl").write_text(
                "#!/bin/sh\n"
                "printf 'org.freedesktop.GeoClue2 1813 geoclue geoclue :1.42 geoclue.service - -\\n'\n"
                "printf 'org.freedesktop.NetworkManager 900 NetworkManager root :1.5 NetworkManager.service - -\\n'\n",
                encoding="utf-8",
            )
            (stubs / "dpkg-query").write_text(
                "#!/bin/sh\n"
                "pkg=\"$3\"\n"
                "case \"$pkg\" in\n"
                "  dbus) printf 'not-installed\\t\\n' ;;\n"
                "  geoclue-2.0) printf 'installed\\t2.7.2-2ubuntu3\\n' ;;\n"
                "  libglib2.0-0t64) printf 'installed\\t2.90.0-1\\n' ;;\n"
                "  *) exit 1 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            (stubs / "journalctl").write_text(
                "#!/bin/sh\nprintf '[    9.325] host systemd[1]: Started geoclue.service.\\n'\n",
                encoding="utf-8",
            )
            for name in ("systemctl", "busctl", "dpkg-query", "journalctl"):
                (stubs / name).chmod(0o755)
            env = dict(os.environ, PATH=f"{stubs}:{os.environ.get('PATH', '')}")
            proc = subprocess.run(
                tokens,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(0, proc.returncode, proc.stderr)
            executed = parse_geoclue_diagnostics(proc.stdout)
            self.assertNotIn("parse_error", executed)
            self.assertEqual("active", executed["unit"]["ActiveState"])
            self.assertAlmostEqual(49.21, executed["startup_duration_ms"], places=2)
            self.assertEqual("2.7.2-2ubuntu3", executed["packages"]["geoclue-2.0"])
            self.assertEqual("2.90.0-1", executed["packages"]["libglib2.0-0t64"])
            self.assertNotIn("dbus", executed["packages"])
            self.assertIn("org.freedesktop.GeoClue2", executed["dbus_names"])

        sample = json.dumps(
            {
                "schema_version": 1,
                "unit": {"ActiveState": "active", "SubState": "running"},
                "startup_duration_ms": 49.2,
                "packages": {"geoclue-2.0": "2.7.2-2ubuntu3", "libglib2.0-0t64": "2.90.0-1"},
            }
        )
        parsed = parse_geoclue_diagnostics(sample)
        self.assertEqual(49.2, parsed["startup_duration_ms"])
        self.assertIn("parse_error", parse_geoclue_diagnostics(""))
        self.assertIn("parse_error", parse_geoclue_diagnostics("not-json"))

    def test_install_journal_health_captures_geoclue_diagnostics_and_stays_blocking(self):
        raw = json.dumps(
            {
                "cursor": "gc-boot",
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
        console = _JournalConsole(raw, geoclue_diag=geoclue_diag)
        runner = object.__new__(ScenarioRunner)
        runner.defaults = SimpleNamespace(username="anduinostest")
        runner.journal_policy = JournalPolicy.load(POLICY_PATH)
        runner.status = lambda *_args: None
        vm = SimpleNamespace(serial=console)
        test_scenario = scenario()
        test_scenario.id = "journal-geoclue"

        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            with self.assertRaisesRegex(TestFailure, "geoclue\\.service startup timeout"):
                runner._assert_journal_health(vm, test_scenario, artifacts)
            diag_path = artifacts / "installed-geoclue-diagnostics.json"
            self.assertTrue(diag_path.is_file())
            loaded = json.loads(diag_path.read_text(encoding="utf-8"))
            self.assertEqual("timeout", loaded["unit"]["Result"])
            self.assertEqual("2.90.0-1", loaded["packages"]["libglib2.0-0t64"])


class _JournalConsole:
    def __init__(self, system_journal: str, *, geoclue_diag: str = "{}"):
        self.system_journal = system_journal
        self.geoclue_diag = geoclue_diag

    def run(self, script, *, timeout=None, check=True):
        del timeout, check
        if "org.freedesktop.GeoClue2" in script and "geoclue.service" in script:
            return CommandResult(self.geoclue_diag, 0)
        if "journalctl --user -b --no-pager -o json" in script:
            return CommandResult("", 0)
        if "journalctl -b --no-pager -o json" in script:
            return CommandResult(self.system_journal, 0)
        if "systemctl --user --failed --no-legend --plain" in script:
            return CommandResult("", 0)
        if script == "systemctl --failed --no-legend --plain":
            return CommandResult("", 0)
        if "dpkg-query -W" in script:
            return CommandResult(
                "\n".join(f"{name}\t{version}" for name, version in VERSIONS.items()),
                0,
            )
        if "gnome-shell-pid=" in script:
            assert "systemctl --user is-active org.gnome.SettingsDaemon.MediaKeys.service" in script
            return CommandResult(
                "gnome-shell-pid=100\n"
                "gsd-keyboard-pid=101\n"
                "gsd-media-keys-pid=103\n"
                "gsd-media-keys-service=active\n"
                "gnome-keyring-pid=102\n"
                "input-sources=[('xkb', 'us'), ('ibus', 'rime')]",
                0,
            )
        raise AssertionError(f"Unexpected journal integration script: {script[:160]}")


if __name__ == "__main__":
    unittest.main()

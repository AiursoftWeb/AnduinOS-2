"""Blank-screen watchdog, text-mode LUKS unlock, and commit-on-success switch-back."""

from __future__ import annotations

from dataclasses import replace

from framework.grub import (
    render_installed_grub_instrumentation,
    render_installed_grub_restoration,
    switch_text_unlock_to_graphics,
    unlock_encrypted_grub_root,
    unlock_encrypted_grub_text_root,
    wait_for_grub_graphical_unlock_prompt,
)
from framework.qemu import haswell_cpu_model_if_supported

from .context import *  # noqa: F403


_WAIT_LOCAL_FS_SCRIPT = r"""
set -euo pipefail
for _ in $(seq 1 90); do
    if systemctl is-active --quiet local-fs.target && findmnt -no SOURCE /boot/efi >/dev/null 2>&1; then
        exit 0
    fi
    sleep 1
done
echo "Timed out waiting for local-fs.target and /boot/efi mount" >&2
exit 1
"""


_READ_UNLOCK_STATE_SCRIPT = r"""
set -euo pipefail
python3 - <<'PY'
import json
from pathlib import Path
from anduinos_secureboot.boot_chain import (
    UNLOCK_ENV_NAME,
    inspect_boot_display_state,
    read_unlock_env,
)

vendor = Path('/boot/efi/EFI/AnduinOS') / UNLOCK_ENV_NAME
fallback = Path('/boot/efi/EFI/BOOT') / UNLOCK_ENV_NAME
cp_cfg = Path('/etc/default/grub.d/99-anduinos-control-panel.cfg')
grub_cfg = Path('/boot/grub/grub.cfg')
payload = {
    'vendor_size': vendor.stat().st_size if vendor.is_file() else 0,
    'vendor_env': read_unlock_env(vendor) if vendor.is_file() else {},
    'fallback_exists': fallback.is_file(),
    'fallback_size': fallback.stat().st_size if fallback.is_file() else 0,
    'fallback_env': read_unlock_env(fallback) if fallback.is_file() else {},
    'control_panel_cfg': cp_cfg.read_text(encoding='utf-8') if cp_cfg.is_file() else '',
    'display_state': inspect_boot_display_state(),
    'grub_cfg_has_text_guard': (
        'anduinos_unlock_in_text' in grub_cfg.read_text(encoding='utf-8')
        and 'anduinos_unlock_mode' in grub_cfg.read_text(encoding='utf-8')
    ),
}
print(json.dumps(payload, sort_keys=True))
PY
"""


_EXERCISE_HELPERS_SCRIPT = r"""
set -euo pipefail
python3 - <<'PY'
import json
import subprocess
from pathlib import Path
from anduinos_secureboot.boot_chain import (
    UNLOCK_ENV_NAME,
    inspect_boot_display_state,
    read_unlock_env,
)

driver_helper = '/usr/libexec/anduinos-driver-center/driver-helper'
boot_helper = '/usr/libexec/anduinos-control-panel/boot-settings-helper'
cp_cfg = Path('/etc/default/grub.d/99-anduinos-control-panel.cfg')
vendor = Path('/boot/efi/EFI/AnduinOS') / UNLOCK_ENV_NAME
fallback = Path('/boot/efi/EFI/BOOT') / UNLOCK_ENV_NAME

# 1. Single-source read-only state must report text-console after Boot 2 watchdog
#    with no out_of_band drift key and no GRUB_TERMINAL_OUTPUT="console" in 99-cfg.
initial_state = inspect_boot_display_state()
assert initial_state['encrypted_unlock'] is True and initial_state['legacy_stub'] is False, initial_state
assert initial_state['effective_mode'] == 'text-console', initial_state
assert initial_state['effective_unlock_mode'] == 'text', initial_state
assert 'out_of_band' not in initial_state, initial_state

# 2. Control Panel list-systems must emit pure JSON including boot_display.
listed_proc = subprocess.run([boot_helper, 'list-systems'], capture_output=True, text=True, check=False)
assert listed_proc.returncode == 0, (listed_proc.returncode, listed_proc.stdout, listed_proc.stderr)
listed_data = json.loads(listed_proc.stdout)
assert listed_data.get('boot_display') == initial_state, (listed_data.get('boot_display'), initial_state)

# 3. Driver Center must not carry the removed reverse-call action.
removed_proc = subprocess.run([driver_helper, 'encryption-display'], capture_output=True, text=True, check=False)
assert removed_proc.returncode != 0, (removed_proc.returncode, removed_proc.stdout, removed_proc.stderr)

# 4. Legacy cleanup + resolution preservation: plant a leftover console line plus
#    Large text GRUB_GFXMODE in 99-cfg, save text-console, and verify console is
#    stripped while GRUB_GFXMODE is preserved and both ESP copies hold text/0.
cp_cfg.parent.mkdir(parents=True, exist_ok=True)
cp_cfg.write_text(
    '# Managed by AnduinOS Control Panel.\n'
    'ANDUINOS_BOOT_TIMEOUT_POLICY=automatic\n'
    'GRUB_GFXMODE="1440x900,1280x800,1280x720,1024x768,auto"\n'
    'GRUB_GFXPAYLOAD_LINUX="auto"\n'
    'GRUB_TERMINAL_OUTPUT="console"\n',
    encoding='utf-8',
)
cleanup_proc = subprocess.run(
    [boot_helper, 'set-settings', 'automatic', 'text-console'],
    capture_output=True, text=True, check=False,
)
assert cleanup_proc.returncode == 0, (cleanup_proc.returncode, cleanup_proc.stdout, cleanup_proc.stderr)
cleaned_cfg = cp_cfg.read_text(encoding='utf-8')
assert 'GRUB_TERMINAL_OUTPUT=' not in cleaned_cfg, cleaned_cfg
assert 'GRUB_GFXMODE="1440x900,1280x800,1280x720,1024x768,auto"' in cleaned_cfg, cleaned_cfg
assert read_unlock_env(vendor) == {'anduinos_unlock_mode': 'text', 'anduinos_unlock_gfx_pending': '0'}
if fallback.is_file():
    assert read_unlock_env(fallback) == {'anduinos_unlock_mode': 'text', 'anduinos_unlock_gfx_pending': '0'}

# 5. Fast-path toggles on encrypted UEFI mirror both ESP copies without writing
#    GRUB_TERMINAL_OUTPUT="console", preserving large-text for Boot 4 Switch back.
transitions = []
for cp_mode, expected_unlock_mode in (
    ('large-text', 'graphical'),
    ('text-console', 'text'),
):
    cp_proc = subprocess.run(
        [boot_helper, 'set-settings', 'automatic', cp_mode],
        capture_output=True, text=True, check=False,
    )
    assert cp_proc.returncode == 0, (cp_mode, cp_proc.returncode, cp_proc.stdout, cp_proc.stderr)
    cfg_text = cp_cfg.read_text(encoding='utf-8')
    assert 'GRUB_TERMINAL_OUTPUT=' not in cfg_text, cfg_text
    assert 'GRUB_GFXMODE="1440x900,1280x800,1280x720,1024x768,auto"' in cfg_text, cfg_text
    assert read_unlock_env(vendor) == {
        'anduinos_unlock_mode': expected_unlock_mode,
        'anduinos_unlock_gfx_pending': '0',
    }, (cp_mode, read_unlock_env(vendor))
    if fallback.is_file():
        assert read_unlock_env(fallback) == {
            'anduinos_unlock_mode': expected_unlock_mode,
            'anduinos_unlock_gfx_pending': '0',
        }, (cp_mode, read_unlock_env(fallback))
    after_state = inspect_boot_display_state()
    assert after_state['effective_mode'] == cp_mode, (cp_mode, after_state)
    assert after_state['effective_unlock_mode'] == expected_unlock_mode, (cp_mode, after_state)
    transitions.append({'mode': cp_mode, 'state': after_state})

print(json.dumps({
    'initial_state': initial_state,
    'driver_helper_removed_rc': removed_proc.returncode,
    'transitions': transitions,
}, sort_keys=True))
PY
"""


class EncryptedUnlockChecks:
    def _exercise_encrypted_unlock_text_fallback(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        """Simulate a Haswell blank-screen reboot and verify full text-fallback lifecycle."""

        passphrase = getattr(self, "disk_password", "")
        if not passphrase:
            raise TestFailure("Encrypted unlock fallback suite requires disk_password")

        # Emulate a Haswell CPU on Intel amd64 hosts to match legacy UEFI laptops.
        cpu_model = haswell_cpu_model_if_supported(
            base.architecture, vm.config.acceleration
        )
        if cpu_model is not None:
            vm.config = replace(vm.config, cpu_model=cpu_model)

        prompt_timeout = min(180.0, float(self.options.boot_timeout_seconds))
        unlock_timeout = max(180.0, float(self.options.boot_timeout_seconds))
        evidence: dict[str, object] = {
            "architecture": base.architecture.value,
            "cpu_model": vm.config.cpu_model or "default",
        }

        # Boot 1: Simulate a Haswell machine whose graphical unlock paints black.
        # Reach the graphical prompt (where GRUB has armed pending=1 on the ESP),
        # then cut power immediately without unlocking.
        self.phase_callback(
            base.scenario.id,
            "encrypted-unlock-text-fallback",
            "Boot 1: simulating blank-screen power-cut at graphical unlock",
        )
        vm.start(attach_iso=False, phase="boot1-gfx-abort")
        assert vm.qmp is not None and vm.serial is not None
        vm.serial.timeout = self.options.command_timeout_seconds
        try:
            boot1_detected = wait_for_grub_graphical_unlock_prompt(
                vm.qmp,
                vm.serial,
                prompt_timeout=prompt_timeout,
                artifacts=artifacts,
                screenshot_callback=vm.screenshot,
                screenshot_name="01-boot1-graphical-prompt",
            )
            evidence["boot1_graphical_prompt_seconds"] = round(boot1_detected, 2)
        finally:
            # Hard power-cut without unlocking simulates a user facing a blank screen.
            vm.stop()

        # Boot 2: Cold boot with NO hotkey. The 1-strike watchdog must auto-enter
        # text mode, decrypt LUKS2, keep the post-unlock GRUB menu on console, and
        # persist anduinos_unlock_mode=text.
        self.phase_callback(
            base.scenario.id,
            "encrypted-unlock-text-fallback",
            "Boot 2: verifying watchdog auto-fallback, text unlock, and desktop sync",
        )
        vm.start(attach_iso=False, phase="boot2-watchdog-text")
        assert vm.qmp is not None and vm.serial is not None
        vm.serial.timeout = self.options.command_timeout_seconds
        boot2_unlock = unlock_encrypted_grub_text_root(
            vm.qmp,
            vm.serial,
            passphrase,
            prompt_timeout=prompt_timeout,
            unlock_timeout=unlock_timeout,
            artifacts=artifacts,
            screenshot_callback=vm.screenshot,
            screenshot_prefix="02-boot2-text",
            require_no_hyperfluent_after_unlock=True,
        )
        evidence["boot2_text_unlock"] = boot2_unlock
        vm.serial.wait_for_shell(self.options.boot_timeout_seconds)
        vm.serial.run(_WAIT_LOCAL_FS_SCRIPT, timeout=120)
        restoration = vm.serial.run(render_installed_grub_restoration(), timeout=180)
        (artifacts / "boot2-grub-restoration.txt").write_text(
            restoration.stdout + "\n", encoding="utf-8"
        )

        state_boot2 = json.loads(
            vm.serial.run(_READ_UNLOCK_STATE_SCRIPT, timeout=60).stdout.strip().splitlines()[-1]
        )
        evidence["boot2_guest_state"] = state_boot2
        if state_boot2["vendor_size"] != 1024 or state_boot2["vendor_env"] != {
            "anduinos_unlock_mode": "text",
            "anduinos_unlock_gfx_pending": "0",
        }:
            raise TestFailure(f"Watchdog did not persist text mode cleanly: {state_boot2}")
        if not state_boot2["grub_cfg_has_text_guard"]:
            raise TestFailure("Installed /boot/grub/grub.cfg lacks post-unlock text-console guard")

        helper_result = json.loads(
            vm.serial.run(_EXERCISE_HELPERS_SCRIPT, timeout=180).stdout.strip().splitlines()[-1]
        )
        evidence["desktop_helper_sync"] = helper_result

        # Re-instrument /boot/grub/grub.cfg (update-grub regenerated it above) so
        # Boot 4 can inspect the final ESP state over the serial debug shell.
        vm.serial.run(
            render_installed_grub_instrumentation(
                base.architecture, mounted_target=False
            ),
            timeout=60,
        )
        _power_off(vm)

        # Boot 3: Select "Switch back to graphical unlock", wait for graphics, and
        # abort via power-cut WITHOUT unlocking. Commit-on-success must keep disk
        # on mode=text (zero dirty state).
        self.phase_callback(
            base.scenario.id,
            "encrypted-unlock-text-fallback",
            "Boot 3: verifying Switch back to graphical unlock abort leaves text mode intact",
        )
        vm.start(attach_iso=False, phase="boot3-switch-gfx-abort")
        assert vm.qmp is not None and vm.serial is not None
        vm.serial.timeout = self.options.command_timeout_seconds
        try:
            evidence["boot3_switch_abort"] = switch_text_unlock_to_graphics(
                vm.qmp,
                vm.serial,
                menu_timeout=min(120.0, prompt_timeout),
                gfx_timeout=min(120.0, prompt_timeout),
                artifacts=artifacts,
                screenshot_callback=vm.screenshot,
                screenshot_prefix="03-boot3-switch-abort",
            )
        finally:
            vm.stop()

        # Boot 4: Confirm the aborted switch-back returned cleanly to text mode
        # (5s fallback menu), select "Switch back to graphical unlock" again,
        # unlock in graphics, and verify commit-on-success persisted graphical.
        self.phase_callback(
            base.scenario.id,
            "encrypted-unlock-text-fallback",
            "Boot 4: verifying commit-on-success persists graphical mode after unlock",
        )
        vm.start(attach_iso=False, phase="boot4-switch-gfx-commit")
        assert vm.qmp is not None and vm.serial is not None
        vm.serial.timeout = self.options.command_timeout_seconds
        evidence["boot4_switch_commit"] = switch_text_unlock_to_graphics(
            vm.qmp,
            vm.serial,
            menu_timeout=min(120.0, prompt_timeout),
            gfx_timeout=min(120.0, prompt_timeout),
            artifacts=artifacts,
            screenshot_callback=vm.screenshot,
            screenshot_prefix="04-boot4-switch-commit",
        )
        unlock_encrypted_grub_root(
            vm.qmp,
            vm.serial,
            passphrase,
            prompt_timeout=min(60.0, prompt_timeout),
            unlock_timeout=unlock_timeout,
            artifacts=artifacts,
            screenshot_callback=vm.screenshot,
        )
        vm.serial.wait_for_shell(self.options.boot_timeout_seconds)
        vm.serial.run(_WAIT_LOCAL_FS_SCRIPT, timeout=120)
        restoration4 = vm.serial.run(render_installed_grub_restoration(), timeout=180)
        (artifacts / "boot4-grub-restoration.txt").write_text(
            restoration4.stdout + "\n", encoding="utf-8"
        )
        state_boot4 = json.loads(
            vm.serial.run(_READ_UNLOCK_STATE_SCRIPT, timeout=60).stdout.strip().splitlines()[-1]
        )
        evidence["boot4_guest_state"] = state_boot4
        if state_boot4["vendor_env"] != {
            "anduinos_unlock_mode": "graphical",
            "anduinos_unlock_gfx_pending": "0",
        }:
            raise TestFailure(
                f"Commit-on-success did not persist graphical unlock mode: {state_boot4}"
            )
        boot4_display = state_boot4.get("display_state") or {}
        if (
            boot4_display.get("configured_mode") != "large-text"
            or boot4_display.get("effective_mode") != "large-text"
            or boot4_display.get("effective_unlock_mode") != "graphical"
            or "out_of_band" in boot4_display
        ):
            raise TestFailure(
                f"Switch back did not immediately restore preserved graphical mode without desktop Apply: {boot4_display}"
            )

        (artifacts / "encrypted-unlock-text-fallback.json").write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        _power_off(vm)

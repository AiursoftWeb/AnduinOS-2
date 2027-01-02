"""Track F GRUB encrypted unlock: 1080p cap, Plan C keymap slots, silent Esc, ESP zero-write."""

from __future__ import annotations

from dataclasses import replace

from framework.grub import (
    render_installed_grub_instrumentation,
    render_installed_grub_restoration,
    unlock_encrypted_grub_root,
    unlock_encrypted_grub_text_root,
)
from framework.qemu import haswell_cpu_model_if_supported

from .context import *  # noqa: F403


# Independent German QWERTZ physical QKeyCode sequence for `Zebra-2026!#'`:
#   Z -> shift-y, - -> slash, ! -> shift-1, # -> backslash, ' -> shift-backslash
# Kept independent of unlock_keymap.py so acceptance verifies real firmware keycodes.
_DE_PASSPHRASE = "Zebra-2026!#'"
_DE_PHYSICAL_KEYS: tuple[str, ...] = (
    "shift-y", "e", "b", "r", "a", "slash",
    "2", "0", "2", "6",
    "shift-1", "backslash", "shift-backslash",
)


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
import hashlib
import json
from pathlib import Path
from anduinos_secureboot.boot_chain import (
    UNLOCK_ENV_NAME,
    inspect_boot_display_state,
    read_unlock_env,
)

def sha256_file(path: Path) -> str | None:
    if not path.is_file() or path.is_symlink():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()

vendor_dir = Path('/boot/efi/EFI/AnduinOS')
fallback_dir = Path('/boot/efi/EFI/BOOT')
vendor_stub = vendor_dir / 'grub.cfg'
vendor_env = vendor_dir / UNLOCK_ENV_NAME
fallback_env = fallback_dir / UNLOCK_ENV_NAME
cp_cfg = Path('/etc/default/grub.d/99-anduinos-control-panel.cfg')
grub_cfg = Path('/boot/grub/grub.cfg')
stub_text = vendor_stub.read_text(encoding='utf-8').strip() if vendor_stub.is_file() else ''
stub_parts = stub_text.split()

payload = {
    'esp_stub_args': len(stub_parts),
    'esp_stub_sha256': sha256_file(vendor_stub),
    'vendor_size': vendor_env.stat().st_size if vendor_env.is_file() else 0,
    'vendor_env': read_unlock_env(vendor_env) if vendor_env.is_file() else {},
    'vendor_env_sha256': sha256_file(vendor_env),
    'vendor_env_has_gfx_pending': (
        b'anduinos_unlock_gfx_pending' in vendor_env.read_bytes()
        if vendor_env.is_file() else False
    ),
    'fallback_exists': fallback_env.is_file(),
    'fallback_size': fallback_env.stat().st_size if fallback_env.is_file() else 0,
    'fallback_env': read_unlock_env(fallback_env) if fallback_env.is_file() else {},
    'fallback_env_sha256': sha256_file(fallback_env),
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


def _render_exercise_helpers_and_migration_script(
    current_password: str,
    de_password: str,
) -> str:
    """Exercise Control Panel display sync, Plan C keymap equivalence, and migration."""

    return (
        r"""
set -euo pipefail
python3 - <<'PY'
import hashlib
import json
import os
import subprocess
from pathlib import Path
from anduinos_secureboot.boot_chain import (
    UNLOCK_ENV_NAME,
    inspect_boot_display_state,
    read_unlock_env,
)
from anduinos_secureboot.unlock_keymap import (
    MODERN_RECOVERY_KEY_RE,
    generate_recovery_key,
    inspect_passphrase_keymap,
)

CURRENT_PW = __CURRENT_PW__
DE_PW = __DE_PW__

driver_helper = '/usr/libexec/anduinos-driver-center/driver-helper'
enc_helper = '/usr/libexec/anduinos-driver-center/encryption-helper'
boot_helper = '/usr/libexec/anduinos-control-panel/boot-settings-helper'
cp_cfg = Path('/etc/default/grub.d/99-anduinos-control-panel.cfg')
vendor = Path('/boot/efi/EFI/AnduinOS') / UNLOCK_ENV_NAME
fallback = Path('/boot/efi/EFI/BOOT') / UNLOCK_ENV_NAME
vendor_stub = Path('/boot/efi/EFI/AnduinOS/grub.cfg')

# 1. Verify deployed signed GRUB binary carries Track F 1080p cap, silent Esc,
#    and ZERO save_env ESP writes during boot.
grub_efis = sorted(Path('/boot/efi/EFI/AnduinOS').glob('grub*.efi'))
assert len(grub_efis) == 1, grub_efis
grub_efi_bytes = grub_efis[0].read_bytes()
idx = grub_efi_bytes.find(b'function anduinos_unlock')
assert idx != -1, 'missing embedded anduinos_unlock config in grub EFI'
end_nul = grub_efi_bytes.find(b'\x00', idx)
embedded_cfg = grub_efi_bytes[idx:] if end_nul == -1 else grub_efi_bytes[idx:end_nul]
assert b'set gfxmode=1920x1080,auto' in embedded_cfg, 'missing 1080p graphical unlock cap in grub EFI'
assert b'sleep --interruptible 1' in embedded_cfg, 'missing silent Esc window in grub EFI'
assert b'save_env' not in embedded_cfg, 'ESP write (save_env) must not be present in embedded unlock config'
assert b'save_env ' not in grub_efi_bytes, 'ESP write (save_env) must not be invoked in any embedded script'

# 2. Single-source read-only display state must match Track F (no legacy_stub / out_of_band).
initial_state = inspect_boot_display_state()
assert initial_state['encrypted_unlock'] is True, initial_state
assert initial_state['effective_unlock_mode'] == 'graphical', initial_state
assert 'legacy_stub' not in initial_state, initial_state
assert 'out_of_band' not in initial_state, initial_state

listed_proc = subprocess.run([boot_helper, 'list-systems'], capture_output=True, text=True, check=False)
assert listed_proc.returncode == 0, (listed_proc.returncode, listed_proc.stdout, listed_proc.stderr)
listed_data = json.loads(listed_proc.stdout)
assert listed_data.get('boot_display') == initial_state, (listed_data.get('boot_display'), initial_state)

removed_proc = subprocess.run([driver_helper, 'encryption-display'], capture_output=True, text=True, check=False)
assert removed_proc.returncode != 0, (removed_proc.returncode, removed_proc.stdout, removed_proc.stderr)

# 3. Control Panel display toggles: strip legacy console line, preserve GRUB_GFXMODE,
#    and write ONLY anduinos_unlock_mode (never anduinos_unlock_gfx_pending) to both ESP copies.
cp_cfg.parent.mkdir(parents=True, exist_ok=True)
cp_cfg.write_text(
    '# Managed by AnduinOS Control Panel.\n'
    'ANDUINOS_BOOT_TIMEOUT_POLICY=automatic\n'
    'GRUB_GFXMODE="1440x900,1280x800,1280x720,1024x768,auto"\n'
    'GRUB_GFXPAYLOAD_LINUX="auto"\n'
    'GRUB_TERMINAL_OUTPUT="console"\n',
    encoding='utf-8',
)
transitions = []
for cp_mode, expected_unlock_mode in (
    ('text-console', 'text'),
    ('large-text', 'graphical'),
):
    cp_proc = subprocess.run(
        [boot_helper, 'set-settings', 'automatic', cp_mode],
        capture_output=True, text=True, check=False,
    )
    assert cp_proc.returncode == 0, (cp_mode, cp_proc.returncode, cp_proc.stdout, cp_proc.stderr)
    cfg_text = cp_cfg.read_text(encoding='utf-8')
    assert 'GRUB_TERMINAL_OUTPUT=' not in cfg_text, cfg_text
    assert 'GRUB_GFXMODE="1440x900,1280x800,1280x720,1024x768,auto"' in cfg_text, cfg_text
    assert read_unlock_env(vendor) == {'anduinos_unlock_mode': expected_unlock_mode}, read_unlock_env(vendor)
    assert b'anduinos_unlock_gfx_pending' not in vendor.read_bytes()
    if fallback.is_file():
        assert read_unlock_env(fallback) == {'anduinos_unlock_mode': expected_unlock_mode}
    after_state = inspect_boot_display_state()
    assert after_state['effective_mode'] == cp_mode, (cp_mode, after_state)
    assert after_state['effective_unlock_mode'] == expected_unlock_mode, (cp_mode, after_state)
    transitions.append({'mode': cp_mode, 'state': after_state})

# 4. Plan C all-European XKB keymap equivalence & alpha48 recovery contract.
for layout, variant, sample, expect_slot in (
    ('de', '', DE_PW, True),
    ('de', 'nodeadkeys', 'Pass^2026`ok', True),
    ('fr', '', 'Azerty1234!*,?', True),
    ('es', '', "Hola?2026-_'", True),
    ('gb', '', 'Test@2026#"~', True),
    ('ru', '', 'AsciiPass2026!', False),
    ('ara', '', 'AsciiPass2026!', False),
):
    analysis = inspect_passphrase_keymap(sample, layout, variant)
    assert not analysis.unmappable_chars, (layout, variant, sample, analysis)
    assert analysis.needs_keymap_slot is expect_slot, (layout, variant, sample, analysis)

for layout, bad_pw, expect_unmappable in (
    ('de', 'Pass<2026>ok', ('<', '>')),
    ('de', 'Test@2026ok', ('@',)),
    ('de', 'Pass^2026ok', ('^',)),
    ('fr', 'Test@#2026ok', ('@', '#')),
    ('gb', 'Pass\\2026|ok', ('\\', '|')),
):
    bad = inspect_passphrase_keymap(bad_pw, layout, '')
    assert bad.us_equivalent is None and bad.unmappable_chars == expect_unmappable, (layout, bad)

gen_rec = generate_recovery_key()
assert MODERN_RECOVERY_KEY_RE.fullmatch(gen_rec), gen_rec

# 5. Live LUKS2 Token v2 + encryption-helper GNOME variant & fail-closed 0-write verification.
root_src = subprocess.check_output(['findmnt', '-n', '-o', 'SOURCE', '/'], text=True).strip()
root_dm = os.path.realpath(root_src.split('[', 1)[0])
luks_parents = subprocess.check_output(['lsblk', '-no', 'PKNAME', '-p', root_dm], text=True).strip().splitlines()
assert len(luks_parents) == 1, luks_parents
luks_dev = luks_parents[0].strip()

def luks_dump():
    raw = subprocess.check_output(['cryptsetup', 'luksDump', '--dump-json-metadata', luks_dev])
    return hashlib.sha256(raw).hexdigest(), json.loads(raw.decode('utf-8'))

hdr_before, dump_before = luks_dump()
tok0 = dump_before['tokens']['0']
assert tok0['type'] == 'anduinos-credentials' and tok0['version'] >= 2, tok0
assert tok0['recovery_format'] == 'alpha48' and tok0['pending'] is None, tok0
for human_role in ('password', 'recovery'):
    kdf = dump_before['keyslots'][tok0['roles'][human_role]]['kdf']
    assert kdf['type'] == 'argon2id' and kdf['memory'] == 65536, (human_role, kdf)

def run_enc(op, payload=None):
    cmd = [enc_helper]
    if op != 'encryption-inspect':
        cmd.append('--bypass-payment')
    cmd.append(op)
    raw = '' if payload is None else json.dumps(payload) + '\n'
    proc = subprocess.run(cmd, input=raw, capture_output=True, text=True, check=False)
    return proc.returncode, json.loads(proc.stdout)

# Verify GNOME '+' and canonical '(...)' variant layouts both normalize cleanly.
for raw_lay, norm_lay in (
    ('de+nodeadkeys', 'de(nodeadkeys)'),
    ('de(nodeadkeys)', 'de(nodeadkeys)'),
    ('fr+oss', 'fr(oss)'),
    ('us+intl', 'us(intl)'),
):
    rc, insp = run_enc('encryption-inspect', {'keyboard_layout': raw_lay})
    assert rc == 0 and insp['target_layout'] == norm_lay, (raw_lay, rc, insp)

# Verify invalid layouts and unmappable characters fail closed with 0 LUKS2 header writes.
for bad_lay in ('fr;id', '../de', '-de', 'de(bad+var)', 'nonexistent_layout_xyz'):
    rc, resp = run_enc('encryption-inspect', {'keyboard_layout': bad_lay})
    assert rc != 0 and resp.get('error') == 'invalid-request', (bad_lay, rc, resp)

rc_unmap, resp_unmap = run_enc('encryption-change', {
    'role': 'password',
    'authentication': 'password',
    'current': CURRENT_PW,
    'replacement': 'Pass<2026>ok',
    'legacy_recovery': '',
    'keyboard_layout': 'de',
})
assert rc_unmap != 0 and resp_unmap.get('error') == 'unmappable-characters', (rc_unmap, resp_unmap)
hdr_after_reject, _ = luks_dump()
assert hdr_after_reject == hdr_before, 'LUKS2 header mutated on rejected credential request!'

# 6. Exercise legacy $5 cleanup + in-place migrate-keymap + DE keymap password change.
orig_stub = vendor_stub.read_text(encoding='utf-8').strip()
vendor_stub.write_text(orig_stub + ' de\n', encoding='utf-8')
rc_leg, insp_leg = run_enc('encryption-inspect', {'keyboard_layout': 'de'})
assert rc_leg == 0 and insp_leg['has_legacy_boot_keyboard'] is True and insp_leg['needs_keymap_migration'] is True, insp_leg

rc_mig, resp_mig = run_enc('encryption-migrate-keymap', {
    'current': CURRENT_PW,
    'legacy_recovery': '',
    'keyboard_layout': 'de',
})
assert rc_mig == 0 and resp_mig.get('migrated') is True and resp_mig.get('legacy_keyboard_cleared') is True, (rc_mig, resp_mig)
assert len(vendor_stub.read_text(encoding='utf-8').strip().split()) == 5, vendor_stub.read_text(encoding='utf-8')

# Change disk password to German QWERTZ DE_PW so Boot 2 & Boot 3 unlock with physical DE keys!
rc_chg, resp_chg = run_enc('encryption-change', {
    'role': 'password',
    'authentication': 'password',
    'current': CURRENT_PW,
    'replacement': DE_PW,
    'legacy_recovery': '',
    'keyboard_layout': 'de',
})
assert rc_chg == 0 and resp_chg.get('changed') == 'password', (rc_chg, resp_chg)

_, dump_de = luks_dump()
tok_de = dump_de['tokens']['0']
assert tok_de['keymap_layout'] == 'de' and 'password_keymap' in tok_de['roles'] and tok_de['pending'] is None, tok_de
km_kdf = dump_de['keyslots'][tok_de['roles']['password_keymap']]['kdf']
assert km_kdf['type'] == 'argon2id' and km_kdf['memory'] == 65536, km_kdf

print(json.dumps({
    'initial_state': initial_state,
    'driver_helper_removed_rc': removed_proc.returncode,
    'transitions': transitions,
    'token_after_de_change': tok_de,
    'legacy_migration': resp_mig,
}, sort_keys=True))
PY
"""
        .replace("__CURRENT_PW__", repr(current_password))
        .replace("__DE_PW__", repr(de_password))
    )


_SET_TEXT_MODE_SCRIPT = r"""
set -euo pipefail
/usr/libexec/anduinos-control-panel/boot-settings-helper set-settings automatic text-console
python3 - <<'PY'
from pathlib import Path
from anduinos_secureboot.boot_chain import UNLOCK_ENV_NAME, read_unlock_env

vendor = Path('/boot/efi/EFI/AnduinOS') / UNLOCK_ENV_NAME
assert read_unlock_env(vendor) == {'anduinos_unlock_mode': 'text'}, read_unlock_env(vendor)
assert b'anduinos_unlock_gfx_pending' not in vendor.read_bytes()
PY
"""


_RESTORE_GRAPHICAL_MODE_SCRIPT = r"""
set -euo pipefail
/usr/libexec/anduinos-control-panel/boot-settings-helper set-settings automatic large-text
python3 - <<'PY'
import json
from pathlib import Path
from anduinos_secureboot.boot_chain import UNLOCK_ENV_NAME, inspect_boot_display_state, read_unlock_env

vendor = Path('/boot/efi/EFI/AnduinOS') / UNLOCK_ENV_NAME
env = read_unlock_env(vendor)
state = inspect_boot_display_state()
assert env == {'anduinos_unlock_mode': 'graphical'}, env
assert b'anduinos_unlock_gfx_pending' not in vendor.read_bytes()
assert state['configured_mode'] == 'large-text' and state['effective_mode'] == 'large-text', state
assert state['effective_unlock_mode'] == 'graphical', state
print(json.dumps({'vendor_env': env, 'display_state': state}, sort_keys=True))
PY
"""


class EncryptedUnlockChecks:
    def _exercise_encrypted_unlock_text_fallback(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        """Verify Track F GRUB unlock: 1080p cap, Plan C keymap slot, silent Esc, ESP zero-write."""

        passphrase = getattr(self, "disk_password", "")
        if not passphrase:
            raise TestFailure("Encrypted unlock fallback suite requires disk_password")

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

        # Boot 1: Graphical unlock (<= 1080p cap), verify Track F ESP zero-write
        # defaults, Control Panel sync, Plan C European keymap equivalence & migration,
        # and migrate overlay password to German QWERTZ for physical-key boots below.
        self.phase_callback(
            base.scenario.id,
            "encrypted-unlock-text-fallback",
            "Boot 1: graphical unlock (1080p cap), Plan C keymap/migration & ESP baseline",
        )
        vm.start(attach_iso=False, phase="boot1-gfx-plan-c")
        assert vm.qmp is not None and vm.serial is not None
        vm.serial.timeout = self.options.command_timeout_seconds
        unlock_encrypted_grub_root(
            vm.qmp,
            vm.serial,
            passphrase,
            prompt_timeout=prompt_timeout,
            unlock_timeout=unlock_timeout,
            artifacts=artifacts,
            screenshot_callback=vm.screenshot,
            enforce_1080p_cap=True,
        )
        vm.serial.wait_for_shell(self.options.boot_timeout_seconds)
        vm.serial.run(_WAIT_LOCAL_FS_SCRIPT, timeout=120)
        restoration1 = vm.serial.run(render_installed_grub_restoration(), timeout=180)
        (artifacts / "boot1-grub-restoration.txt").write_text(
            restoration1.stdout + "\n", encoding="utf-8"
        )

        state_boot1 = json.loads(
            vm.serial.run(_READ_UNLOCK_STATE_SCRIPT, timeout=60).stdout.strip().splitlines()[-1]
        )
        evidence["boot1_initial_state"] = state_boot1
        if state_boot1["esp_stub_args"] != 5:
            raise TestFailure(
                f"Fresh encrypted ESP stub must have 4 arguments (no legacy $5): {state_boot1}"
            )
        if state_boot1["vendor_size"] != 1024 or state_boot1["vendor_env_has_gfx_pending"]:
            raise TestFailure(
                f"Track F unlock-grubenv must be 1024B without gfx_pending: {state_boot1}"
            )
        if not state_boot1["grub_cfg_has_text_guard"]:
            raise TestFailure("Installed /boot/grub/grub.cfg lacks post-unlock text-console guard")

        helper_result = json.loads(
            vm.serial.run(
                _render_exercise_helpers_and_migration_script(passphrase, _DE_PASSPHRASE),
                timeout=240,
            ).stdout.strip().splitlines()[-1]
        )
        evidence["plan_c_and_helper_sync"] = helper_result

        state_before_esc = json.loads(
            vm.serial.run(_READ_UNLOCK_STATE_SCRIPT, timeout=60).stdout.strip().splitlines()[-1]
        )
        evidence["esp_before_silent_esc"] = {
            "stub_sha256": state_before_esc["esp_stub_sha256"],
            "vendor_env_sha256": state_before_esc["vendor_env_sha256"],
            "fallback_env_sha256": state_before_esc["fallback_env_sha256"],
        }

        vm.serial.run(
            render_installed_grub_instrumentation(
                base.architecture, mounted_target=False
            ),
            timeout=60,
        )
        _power_off(vm)

        # Boot 2: Silent Esc emergency text fallback + physical German QWERTZ unlock
        # + strict ESP zero-write verification (one-shot text, ESP stays graphical).
        self.phase_callback(
            base.scenario.id,
            "encrypted-unlock-text-fallback",
            "Boot 2: silent Esc text fallback + DE QWERTZ physical keys + ESP zero-write",
        )
        vm.start(attach_iso=False, phase="boot2-silent-esc-de")
        assert vm.qmp is not None and vm.serial is not None
        vm.serial.timeout = self.options.command_timeout_seconds
        boot2_unlock = unlock_encrypted_grub_text_root(
            vm.qmp,
            vm.serial,
            "",
            prompt_timeout=prompt_timeout,
            unlock_timeout=unlock_timeout,
            artifacts=artifacts,
            screenshot_callback=vm.screenshot,
            screenshot_prefix="02-boot2-silent-esc",
            require_no_hyperfluent_after_unlock=True,
            physical_keys=_DE_PHYSICAL_KEYS,
            trigger_silent_esc=True,
        )
        evidence["boot2_silent_esc_unlock"] = boot2_unlock
        vm.serial.wait_for_shell(self.options.boot_timeout_seconds)
        vm.serial.run(_WAIT_LOCAL_FS_SCRIPT, timeout=120)
        restoration2 = vm.serial.run(render_installed_grub_restoration(), timeout=180)
        (artifacts / "boot2-grub-restoration.txt").write_text(
            restoration2.stdout + "\n", encoding="utf-8"
        )

        state_after_esc = json.loads(
            vm.serial.run(_READ_UNLOCK_STATE_SCRIPT, timeout=60).stdout.strip().splitlines()[-1]
        )
        evidence["boot2_after_silent_esc"] = state_after_esc
        for field in ("esp_stub_sha256", "vendor_env_sha256", "fallback_env_sha256"):
            if state_after_esc[field] != state_before_esc[field]:
                raise TestFailure(
                    f"ESP file {field} changed during silent Esc boot "
                    f"(before={state_before_esc[field]}, after={state_after_esc[field]})"
                )
        if state_after_esc["display_state"].get("effective_unlock_mode") != "graphical":
            raise TestFailure(
                f"Silent Esc must be one-shot and keep persistent mode graphical: {state_after_esc}"
            )

        # Configure persistent text-console via Control Panel helper for Boot 3.
        vm.serial.run(_SET_TEXT_MODE_SCRIPT, timeout=120)
        state_before_text = json.loads(
            vm.serial.run(_READ_UNLOCK_STATE_SCRIPT, timeout=60).stdout.strip().splitlines()[-1]
        )
        vm.serial.run(
            render_installed_grub_instrumentation(
                base.architecture, mounted_target=False
            ),
            timeout=60,
        )
        _power_off(vm)

        # Boot 3: Persistent text-console mode (NO hotkey) + physical DE QWERTZ unlock
        # + ESP zero-write + restore graphical large-text mode.
        self.phase_callback(
            base.scenario.id,
            "encrypted-unlock-text-fallback",
            "Boot 3: persistent text-console unlock + DE QWERTZ keys + ESP zero-write",
        )
        vm.start(attach_iso=False, phase="boot3-persistent-text-de")
        assert vm.qmp is not None and vm.serial is not None
        vm.serial.timeout = self.options.command_timeout_seconds
        boot3_unlock = unlock_encrypted_grub_text_root(
            vm.qmp,
            vm.serial,
            "",
            prompt_timeout=prompt_timeout,
            unlock_timeout=unlock_timeout,
            artifacts=artifacts,
            screenshot_callback=vm.screenshot,
            screenshot_prefix="03-boot3-persistent-text",
            require_no_hyperfluent_after_unlock=True,
            physical_keys=_DE_PHYSICAL_KEYS,
            trigger_silent_esc=False,
        )
        evidence["boot3_persistent_text_unlock"] = boot3_unlock
        vm.serial.wait_for_shell(self.options.boot_timeout_seconds)
        vm.serial.run(_WAIT_LOCAL_FS_SCRIPT, timeout=120)
        restoration3 = vm.serial.run(render_installed_grub_restoration(), timeout=180)
        (artifacts / "boot3-grub-restoration.txt").write_text(
            restoration3.stdout + "\n", encoding="utf-8"
        )

        state_after_text = json.loads(
            vm.serial.run(_READ_UNLOCK_STATE_SCRIPT, timeout=60).stdout.strip().splitlines()[-1]
        )
        evidence["boot3_after_persistent_text"] = state_after_text
        for field in ("esp_stub_sha256", "vendor_env_sha256", "fallback_env_sha256"):
            if state_after_text[field] != state_before_text[field]:
                raise TestFailure(
                    f"ESP file {field} changed during persistent text boot "
                    f"(before={state_before_text[field]}, after={state_after_text[field]})"
                )

        restored_gfx = json.loads(
            vm.serial.run(_RESTORE_GRAPHICAL_MODE_SCRIPT, timeout=120).stdout.strip().splitlines()[-1]
        )
        evidence["restored_graphical_state"] = restored_gfx

        (artifacts / "encrypted-unlock-text-fallback.json").write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        _power_off(vm)

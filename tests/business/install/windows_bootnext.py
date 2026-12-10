"""Secure Boot + TPM 2.0 Windows BitLocker BootNext acceptance workflow."""

from __future__ import annotations

import hashlib

from .context import *  # noqa: F403
from assertions.windows_bootnext import (
    assert_tpm_bitlocker_happy,
    assert_windows_oracle_absent,
    parse_windows_oracle,
    validate_windows_grub_contract,
    validate_windows_rtc_contract,
)
from fixtures.windows_oracle import (
    build_windows_tpm_oracle,
    enroll_windows_oracle_db,
)


def windows_bootnext_post_install_check_ids() -> tuple[str, ...]:
    return (
        "windows.bootnext-contract",
        "windows.bootnext-tpm-pristine",
        "windows.return-to-anduinos",
    )


class WindowsBootNextChecks:
    def _run_firmware_capture(
        self,
        vm: QemuVm,
        artifacts: Path,
        *,
        phase: str,
        timeout: float = 120.0,
    ) -> str:
        """Boot without ISO and capture UEFI serial output until clean VM exit."""

        vm.start(attach_iso=False, phase=phase)
        assert vm.serial is not None
        try:
            with vm.serial.capture_output():
                try:
                    vm.wait(timeout)
                except ProtocolError:
                    try:
                        vm.screenshot(f"{phase}-timeout")
                    except Exception:
                        pass
                    raise TestFailure(
                        f"UEFI phase {phase!r} did not reset/shutdown within {timeout:.0f}s"
                    )
        finally:
            vm.stop()
        serial_path = artifacts / f"serial-{phase}.log"
        if not serial_path.is_file():
            raise TestFailure(f"Missing serial transcript for UEFI phase {phase!r}")
        return serial_path.read_text(encoding="utf-8", errors="replace")

    def _seed_fake_windows_esp(
        self,
        vm: QemuVm,
        scenario: Scenario,
        artifacts: Path,
        signed_oracle: Path,
    ) -> tuple[str, str]:
        """Partition vda1 as a disposable Windows ESP and register NVRAM Boot entry."""

        region = scenario_live_region(self.defaults, scenario)
        live_entry = self.inspection.live_entry(region.grub_entry)
        self._boot_live_session(
            vm,
            live_entry,
            region,
            artifacts,
            persistent=False,
            phase="live-windows-seed",
        )
        assert vm.serial is not None
        remote_efi = "/run/anduinos-fake-bootmgfw.efi"
        vm.serial.upload(signed_oracle, remote_efi, 0o644)
        expected_sha256 = hashlib.sha256(signed_oracle.read_bytes()).hexdigest()
        result = vm.serial.run(
            f"""
set -euo pipefail
test -b /dev/vda
test "$(sha256sum {remote_efi} | awk '{{print $1}}')" = {shlex.quote(expected_sha256)}
wipefs -af /dev/vda
sfdisk /dev/vda <<'EOF'
label: gpt
size=256M, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B, name="windows-esp"
EOF
udevadm settle
test -b /dev/vda1
mkfs.vfat -F 32 -n WIN_ESP /dev/vda1
mountpoint=$(mktemp -d /run/anduinos-win-esp.XXXXXX)
cleanup() {{ umount "$mountpoint" 2>/dev/null || true; rmdir "$mountpoint" 2>/dev/null || true; }}
trap cleanup EXIT
mount /dev/vda1 "$mountpoint"
install -D -m 0644 {remote_efi} "$mountpoint/EFI/Microsoft/Boot/bootmgfw.efi"
test "$(sha256sum "$mountpoint/EFI/Microsoft/Boot/bootmgfw.efi" | awk '{{print $1}}')" = {shlex.quote(expected_sha256)}
sync
umount "$mountpoint"
rmdir "$mountpoint"
rm -f {remote_efi}
efibootmgr --create --disk /dev/vda --part 1 --label "Windows Boot Manager" --loader '\\EFI\\Microsoft\\Boot\\bootmgfw.efi'
win_partuuid=$(blkid -s PARTUUID -o value /dev/vda1)
win_uuid=$(blkid -s UUID -o value /dev/vda1)
test -n "$win_partuuid"
test -n "$win_uuid"
printf 'WIN_ESP_PARTUUID=%s\\n' "$win_partuuid"
printf 'WIN_ESP_UUID=%s\\n' "$win_uuid"
efibootmgr --verbose
sync
""",
            timeout=180,
        )
        (artifacts / "windows-esp-seed.txt").write_text(
            result.stdout + "\n", encoding="utf-8"
        )
        partuuid_matches = re.findall(
            r"^WIN_ESP_PARTUUID=(\S+)$", result.stdout, re.MULTILINE
        )
        if len(partuuid_matches) != 1:
            raise TestFailure("Failed to capture fake Windows ESP PARTUUID")
        _power_off(vm)
        return partuuid_matches[0].strip(), expected_sha256

    def _run_windows_bootnext(
        self,
        vm: QemuVm,
        scenario: Scenario,
        artifacts: Path,
    ) -> None:
        assert vm.config.variables is not None
        oracle_dir = artifacts / "windows-oracle"
        suffix = "x64" if self.architecture is Architecture.AMD64 else "aa64"
        helper = f"bootnext{suffix}.efi"

        with self._check(scenario, "windows.oracle-baseline"):
            self.status(
                scenario.id,
                "Building signed fake Windows TPM oracle and capturing native PCR 4/7 baseline",
            )
            fixture = build_windows_tpm_oracle(self.architecture, oracle_dir)
            enroll_windows_oracle_db(
                vm.config.variables,
                fixture.cert_pem,
                fixture.owner_guid,
            )
            win_partuuid, oracle_sha256 = self._seed_fake_windows_esp(
                vm, scenario, artifacts, fixture.signed_efi
            )
            baseline_serial = self._run_firmware_capture(
                vm, artifacts, phase="windows-oracle-baseline"
            )
            baseline = parse_windows_oracle(baseline_serial)
            if baseline.secure_boot != 1:
                raise TestFailure(
                    "Fake Windows oracle baseline did not observe SecureBoot=1"
                )
            (artifacts / "windows-oracle-baseline.json").write_text(
                json.dumps(
                    {
                        "win_esp_partuuid": win_partuuid,
                        "oracle_sha256": oracle_sha256,
                        "secure_boot": baseline.secure_boot,
                        "pcr4": baseline.pcr4,
                        "pcr7": baseline.pcr7,
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            self._check_note(
                scenario,
                "windows.oracle-baseline",
                f"Direct Secure Boot baseline captured (PCR7={baseline.pcr7[:12]}…, PCR4={baseline.pcr4[:12]}…)",
            )

        # Run the full standard Live + GUI coexistence-style install + Secure Boot
        # MOK enrollment + target release contracts + Driver Center green check.
        boot_files = self._run_live_phase(
            vm,
            scenario,
            artifacts,
            config_overrides={
                "coexistence_stage": "b-separate",
                "existing_esp_path": "/dev/vda1",
            },
        )
        if boot_files is None:
            raise TestFailure("Windows BootNext install did not produce target boot files")
        self._run_target_phase(vm, scenario, boot_files, artifacts)

        with self._check(scenario, "windows.bootnext-contract"):
            self.status(
                scenario.id,
                "Verifying signed bootnext helper, 42_anduinos_windows, and arming GRUB next_entry",
            )
            region = scenario_live_region(self.defaults, scenario)
            live_entry = self.inspection.live_entry(region.grub_entry)
            self._boot_live_session(
                vm,
                live_entry,
                region,
                artifacts,
                persistent=False,
                phase="live-windows-arm",
            )
            assert vm.serial is not None
            inspect_res = vm.serial.run(
                f"""
set -euo pipefail
root_device=$(lsblk -pnro NAME,FSTYPE,TYPE,LABEL | awk '$2 == "ext4" && $3 == "part" && $4 != "AOS_RECOVERY" {{ print $1; exit }}')
esp_device=$(lsblk -pnro NAME,PARTLABEL,FSTYPE,TYPE | awk '$2 == "efi-system" && $3 == "vfat" && $4 == "part" {{ print $1; exit }}')
test -b "$root_device"
test -b "$esp_device"
mountpoint=$(mktemp -d /run/anduinos-target.XXXXXX)
esp_mnt=$(mktemp -d /run/anduinos-target-esp.XXXXXX)
win_mnt=$(mktemp -d /run/anduinos-win-check.XXXXXX)
mok_pem=$(mktemp /run/anduinos-mok.XXXXXX.pem)
cleanup() {{
    umount "$win_mnt" 2>/dev/null || true
    umount "$esp_mnt" 2>/dev/null || true
    umount "$mountpoint" 2>/dev/null || true
    rmdir "$win_mnt" "$esp_mnt" "$mountpoint" 2>/dev/null || true
    rm -f "$mok_pem"
}}
trap cleanup EXIT
mount "$root_device" "$mountpoint"
mount -o ro,nosuid,nodev,noexec "$esp_device" "$esp_mnt"
mount -o ro,nosuid,nodev,noexec /dev/vda1 "$win_mnt"
test -x "$mountpoint/etc/grub.d/42_anduinos_windows"
test ! -L "$mountpoint/etc/adjtime"
test -f "$mountpoint/etc/adjtime"
test "$(stat -c '%a' "$mountpoint/etc/adjtime")" = 644
test -s "$esp_mnt/EFI/AnduinOS/{helper}"
test -s "$mountpoint/var/lib/shim-signed/mok/MOK.der"
openssl x509 -inform DER -in "$mountpoint/var/lib/shim-signed/mok/MOK.der" -out "$mok_pem"
sbverify --cert "$mok_pem" "$esp_mnt/EFI/AnduinOS/{helper}"
grub-script-check "$mountpoint/boot/grub/grub.cfg"
test "$(sha256sum "$win_mnt/EFI/Microsoft/Boot/bootmgfw.efi" | awk '{{print $1}}')" = {shlex.quote(oracle_sha256)}
printf '=== 42_ANDUINOS_WINDOWS ===\\n'
cat "$mountpoint/etc/grub.d/42_anduinos_windows"
printf '=== ETC_ADJTIME ===\\n'
cat "$mountpoint/etc/adjtime"
printf '=== GRUB_CFG ===\\n'
cat "$mountpoint/boot/grub/grub.cfg"
printf '=== INSTRUMENTATION ===\\n'
{render_installed_grub_instrumentation(self.architecture, mounted_target=True)}
grub-editenv "$mountpoint/boot/grub/grubenv" set 'next_entry=Windows Boot Manager'
grub-editenv "$mountpoint/boot/grub/grubenv" list | grep -Fx 'next_entry=Windows Boot Manager'
sync
""",
                timeout=180,
            )
            (artifacts / "windows-bootnext-contract.txt").write_text(
                inspect_res.stdout + "\n", encoding="utf-8"
            )
            marker_script = "=== 42_ANDUINOS_WINDOWS ===\n"
            marker_adjtime = "=== ETC_ADJTIME ===\n"
            marker_cfg = "=== GRUB_CFG ===\n"
            marker_inst = "=== INSTRUMENTATION ===\n"
            if (
                marker_script not in inspect_res.stdout
                or marker_adjtime not in inspect_res.stdout
                or marker_cfg not in inspect_res.stdout
                or marker_inst not in inspect_res.stdout
            ):
                raise TestFailure("Missing GRUB/RTC contract output markers")
            after_script = inspect_res.stdout.split(marker_script, 1)[1]
            grub_script, after_adjtime = after_script.split(marker_adjtime, 1)
            adjtime_text, after_cfg = after_adjtime.split(marker_cfg, 1)
            grub_cfg = after_cfg.split(marker_inst, 1)[0]
            validate_windows_grub_contract(
                grub_script,
                grub_cfg,
                esp_partuuid=win_partuuid,
                architecture=self.architecture,
            )
            validate_windows_rtc_contract(adjtime_text)
            self._assert_live_cleanup(vm, artifacts)
            _power_off(vm)
            self._check_note(
                scenario,
                "windows.bootnext-contract",
                f"MOK-signed {helper} verified; 42_anduinos_windows targets {win_partuuid}; next_entry armed",
            )

        with self._check(scenario, "windows.bootnext-tpm-pristine"):
            self.status(
                scenario.id,
                "Booting AnduinOS GRUB -> Windows Boot Manager via BootNext + cold reset and verifying TPM PCR 4/7",
            )
            handoff_serial = self._run_firmware_capture(
                vm, artifacts, phase="windows-bootnext-handoff"
            )
            assert_windows_oracle_absent(handoff_serial)

            after_serial = self._run_firmware_capture(
                vm, artifacts, phase="windows-oracle-after-bootnext"
            )
            actual = parse_windows_oracle(after_serial)
            (artifacts / "windows-oracle-after-bootnext.json").write_text(
                json.dumps(
                    {
                        "baseline": {
                            "secure_boot": baseline.secure_boot,
                            "pcr4": baseline.pcr4,
                            "pcr7": baseline.pcr7,
                        },
                        "actual": {
                            "secure_boot": actual.secure_boot,
                            "pcr4": actual.pcr4,
                            "pcr7": actual.pcr7,
                        },
                        "pcr4_match": actual.pcr4 == baseline.pcr4,
                        "pcr7_match": actual.pcr7 == baseline.pcr7,
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            assert_tpm_bitlocker_happy(baseline, actual)
            self._check_note(
                scenario,
                "windows.bootnext-tpm-pristine",
                f"BootNext cold reset succeeded; TPM PCR7 & PCR4 bit-for-bit identical to native boot ({actual.pcr7[:12]}…)",
            )

        with self._check(scenario, "windows.return-to-anduinos"):
            self.status(
                scenario.id,
                "Verifying next boot returns cleanly to AnduinOS with BootNext cleared",
            )
            vm.start(attach_iso=False, phase="return-to-anduinos")
            assert vm.serial is not None
            vm.serial.timeout = self.options.command_timeout_seconds
            vm.serial.wait_for_shell(self.options.boot_timeout_seconds)
            ret_res = vm.serial.run(
                f"""
set -euo pipefail
for attempt in $(seq 1 180); do
    if mountpoint -q /boot/efi && systemctl is-active --quiet display-manager; then break; fi
    sleep 1
done
mountpoint -q /boot/efi
systemctl is-active --quiet display-manager
nvram=$(efibootmgr --verbose)
printf '%s\\n' "$nvram"
if printf '%s\\n' "$nvram" | grep -q '^BootNext:'; then
    echo 'BootNext was not consumed by firmware' >&2
    exit 1
fi
current=$(printf '%s\\n' "$nvram" | sed -n 's/^BootCurrent: *\\([0-9A-Fa-f]\\{{4\\}}\\)$/\\1/p')
first=$(printf '%s\\n' "$nvram" | sed -n 's/^BootOrder: *\\([0-9A-Fa-f]\\{{4\\}}\\).*$/\\1/p')
test -n "$current"
test "$current" = "$first"
printf '%s\\n' "$nvram" | grep -E "^Boot${{current}}\\*?[[:space:]]+AnduinOS[[:space:]]"
if grub-editenv /boot/grub/grubenv list | grep -Fq 'next_entry=Windows Boot Manager'; then
    echo 'GRUB did not clear one-shot next_entry' >&2
    exit 1
fi
mountpoint=$(mktemp -d /run/anduinos-win-final.XXXXXX)
cleanup() {{ umount "$mountpoint" 2>/dev/null || true; rmdir "$mountpoint" 2>/dev/null || true; }}
trap cleanup EXIT
mount -o ro,nosuid,nodev,noexec /dev/vda1 "$mountpoint"
test "$(sha256sum "$mountpoint/EFI/Microsoft/Boot/bootmgfw.efi" | awk '{{print $1}}')" = {shlex.quote(oracle_sha256)}
umount "$mountpoint"
rmdir "$mountpoint"
local_rtc=$(timedatectl show -p LocalRTC --value)
printf 'windows-dualboot-local-rtc=%s\\n' "$local_rtc"
test "$local_rtc" = yes
test ! -L /etc/adjtime && test -f /etc/adjtime
test "$(tail -n 1 /etc/adjtime)" = LOCAL
""",
                timeout=240,
            )
            (artifacts / "windows-return-to-anduinos.txt").write_text(
                ret_res.stdout + "\n", encoding="utf-8"
            )
            restored = vm.serial.run(render_installed_grub_restoration(), timeout=180)
            (artifacts / "return-to-anduinos-restoration.txt").write_text(
                restored.stdout + "\n", encoding="utf-8"
            )
            _power_off_clean_ext4(vm)
            self._check_note(
                scenario,
                "windows.return-to-anduinos",
                "Firmware returned cleanly to AnduinOS; BootNext consumed; BootOrder preserved; LocalRTC=yes",
            )

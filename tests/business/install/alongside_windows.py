"""Acceptance checks for the Install alongside Windows guided shell."""

from __future__ import annotations

from .context import *  # noqa: F403


def alongside_windows_post_install_check_ids() -> tuple[str, ...]:
    return (
        "alongside.windows-ntfs-preserved",
        "alongside.windows-esp-preserved",
    )


class AlongsideWindowsChecks:
    def _seed_windows_ntfs_disk(self, vm: QemuVm, artifacts: Path) -> str:
        """Seed a realistic Windows 11 GPT layout (ESP + 118 GiB NTFS + WinRE) on /dev/vda."""
        result = vm.serial.run(
            r"""
set -euo pipefail
sgdisk -Z /dev/vda >/dev/null
sgdisk -n 1:2048:+512M -t 1:ef00 -c 1:"EFI system partition" /dev/vda >/dev/null
sgdisk -n 2:0:+118G -t 2:0700 -c 2:"Basic data partition" /dev/vda >/dev/null
sgdisk -n 3:0:+800M -t 3:2700 -c 3:"Recovery" /dev/vda >/dev/null
partprobe /dev/vda
udevadm settle
mkfs.vfat -F 32 -n SYSTEM /dev/vda1 >/dev/null
mkfs.ntfs -Q -L Windows /dev/vda2 >/dev/null
mkfs.ntfs -Q -L Recovery /dev/vda3 >/dev/null

mnt=$(mktemp -d /run/anduinos-winseed.XXXXXX)
cleanup() { umount "$mnt" 2>/dev/null || true; rmdir "$mnt" 2>/dev/null || true; }
trap cleanup EXIT

mount /dev/vda1 "$mnt"
mkdir -p "$mnt/EFI/Microsoft/Boot"
printf 'ANDUINOS-ACCEPTANCE-WINDOWS-BOOTMGFW\n' > "$mnt/EFI/Microsoft/Boot/bootmgfw.efi"
umount "$mnt"

mount -t ntfs3 /dev/vda2 "$mnt"
mkdir -p "$mnt/Users/Anduin" "$mnt/Windows/System32"
printf 'AnduinOS Alongside Windows NTFS Sentinel\n' > "$mnt/Users/Anduin/hello.txt"
dd if=/dev/urandom of="$mnt/Users/Anduin/sentinel.bin" bs=1M count=8 status=none
sha=$(sha256sum "$mnt/Users/Anduin/hello.txt" "$mnt/Users/Anduin/sentinel.bin" | sha256sum | awk '{print $1}')
umount "$mnt"

printf 'WINDOWS_SENTINEL_SHA256=%s\n' "$sha"
""",
            timeout=240,
        )
        (artifacts / "windows-ntfs-seed.txt").write_text(
            result.stdout + "\n", encoding="utf-8"
        )
        matches = re.findall(
            r"^WINDOWS_SENTINEL_SHA256=([0-9a-f]{64})$",
            result.stdout,
            re.MULTILINE,
        )
        if len(matches) != 1:
            raise TestFailure("Failed to record Windows NTFS sentinel digest")
        return matches[0]

    def _verify_alongside_windows_preserved(
        self,
        vm: QemuVm,
        artifacts: Path,
        expected_sentinel_sha: str,
    ) -> None:
        result = vm.serial.run(
            r"""
set -euo pipefail
mnt=$(mktemp -d /run/anduinos-wincheck.XXXXXX)
cleanup() { umount "$mnt" 2>/dev/null || true; rmdir "$mnt" 2>/dev/null || true; }
trap cleanup EXIT

# Verify Windows Boot Manager was preserved alongside AnduinOS on the reused ESP
test -f /boot/efi/EFI/Microsoft/Boot/bootmgfw.efi
grep -Fx 'ANDUINOS-ACCEPTANCE-WINDOWS-BOOTMGFW' /boot/efi/EFI/Microsoft/Boot/bootmgfw.efi >/dev/null
test -d /boot/efi/EFI/AnduinOS

# Verify WinRE recovery partition (p3) is untouched and Windows NTFS (p2) was shrunk cleanly
size_p2=$(lsblk -dnbo SIZE /dev/vda2)
size_p3=$(lsblk -dnbo SIZE /dev/vda3)
test "$size_p2" -lt $((115 * 1024 * 1024 * 1024))
test "$size_p3" -ge $((750 * 1024 * 1024))

mount -t ntfs3 -o ro /dev/vda2 "$mnt"
sha=$(sha256sum "$mnt/Users/Anduin/hello.txt" "$mnt/Users/Anduin/sentinel.bin" | sha256sum | awk '{print $1}')
umount "$mnt"
printf 'POST_WINDOWS_SENTINEL_SHA256=%s\n' "$sha"
printf 'POST_P2_BYTES=%s\nPOST_P3_BYTES=%s\n' "$size_p2" "$size_p3"
""",
            timeout=180,
        )
        (artifacts / "windows-ntfs-verify.txt").write_text(
            result.stdout + "\n", encoding="utf-8"
        )
        matches = re.findall(
            r"^POST_WINDOWS_SENTINEL_SHA256=([0-9a-f]{64})$",
            result.stdout,
            re.MULTILINE,
        )
        if len(matches) != 1 or matches[0] != expected_sentinel_sha:
            raise TestFailure(
                "Windows NTFS sentinel files did not match after alongside-windows shrink"
            )

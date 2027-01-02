"""In-guest installation assertions."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

from framework.errors import TestFailure
from framework.model import Architecture, DiskBus, Firmware, Network, Scenario, SshPolicy
from framework.serial import SerialConsole


# Both boots must independently prove unsupported UEFI, not merely a disabled
# toggle or a failed mokutil command. These checks run in the guest as root.
_UNSUPPORTED_FIRMWARE_ASSERTION = r"""
set -e
python3 - <<'FIRMWARE'
import json
import os
from pathlib import Path
import subprocess
from anduinos_secureboot.firmware import probe_firmware
state = probe_firmware()
print(state.to_json())
assert state.uefi is True and state.status.value == "unsupported", state
assert state.reason == "secureboot-variable-absent", state
variables = Path('/sys/firmware/efi/efivars')
assert variables.is_dir()
assert 'SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c' not in os.listdir(variables)
result = subprocess.run(['mokutil', '--sb-state'], capture_output=True, text=True,
                        env=dict(os.environ, LC_ALL='C'), timeout=10)
print(json.dumps(dict(returncode=result.returncode, stdout=result.stdout, stderr=result.stderr)))
assert result.returncode == 255, result
assert "This system doesn't support Secure Boot" in result.stderr, result
assert not list(variables.glob('MokNew-*')), 'Unexpected MOK enrollment request'
FIRMWARE
"""

LIVE_ONLY_PACKAGES = (
    "anduinos-live-layers",
    "anduinos-rescue-center",
    "discover",
    "laptop-detect",
    "gparted",
    "anduinos-installer-beta",
    "anduinos-live-settings",
)

FORBIDDEN_IMAGE_PACKAGES = (
    # Ubuntu desktop metapackages and branding replaced by AnduinOS.
    "ubuntu-desktop",
    "ubuntu-desktop-minimal",
    "ubuntu-session",
    "yaru-theme-gnome-shell",
    "yaru-theme-unity",
    "yaru-theme-icon",
    "yaru-theme-gtk",
    "ubuntu-wallpapers",
    "ubuntu-wallpaper",
    # Snap and Ubuntu upgrade, telemetry, and reporting components.
    "snapd",
    "snap",
    "snap-store",
    "ubuntu-pro-client",
    "ubuntu-advantage-desktop-daemon",
    "ubuntu-advantage-tools",
    "ubuntu-pro-client-l10n",
    "ubuntu-release-upgrader-core",
    "ubuntu-release-upgrader-gtk",
    "update-notifier",
    "update-notifier-common",
    "update-manager",
    "update-manager-core",
    "apport",
    "popularity-contest",
    "ubuntu-report",
    "ubuntu-insights",
    "whoopsie",
    # Ubuntu extensions superseded by AnduinOS packages.
    "gnome-shell-ubuntu-extensions",
    "gnome-shell-extension-ubuntu-dock",
    "gnome-shell-extension-appindicator",
    "gnome-shell-extension-dash-to-panel",
    "gnome-shell-extension-desktop-icons-ng",
    "gnome-shell-extension-gtk4-desktop-icons-ng",
    # Retired installer stack.
    "ubiquity",
    "ubiquity-casper",
    "ubiquity-frontend-gtk",
    "ubiquity-ubuntu-artwork",
    "ubiquity-slideshow-ubuntu",
    "anduinos-installer-config",
    "anduinos-bwrap-hack",
    # Packages replaced by AnduinOS forks.
    "firefox",
    "software-properties-common",
    "software-properties-gtk",
    "firmware-sof-signed",
    "alsa-ucm-conf",
    "plymouth-theme-spinner",
    # AnduinOS permits exactly one early-boot generator stack.
    "casper",
    "initramfs-tools",
    "initramfs-tools-core",
    "initramfs-tools-bin",
    "busybox-initramfs",
    "finalrd",
    # Alternative terminals and unwanted desktop applications.
    "alacritty",
    "gnome-terminal",
    "tilix",
    "zutty",
    "xterm",
    "gnome-mahjongg",
    "gnome-mines",
    "gnome-sudoku",
    "aisleriot",
    "hitori",
    "gnome-initial-setup",
    "gnome-photos",
    "eog",
    "gnome-contacts",
    # A production image is not a native package build environment. Kernel
    # headers and the development/runtime tools explicitly owned by HWE
    # diagnostics, crash, and X11 remain intentional.
    "autoconf",
    "automake",
    "bison",
    "build-essential",
    "dkms",
    "dpkg-dev",
    "fakeroot",
    "flex",
    "gdb",
    "libcc1-0",
    "libcrypt-dev",
    "libfakeroot",
    "libtool",
    "lto-disabled-list",
    "make",
    "make-guile",
)

# Versioned compiler packages cannot be exhaustively enumerated without
# coupling the release test to one Ubuntu toolchain revision. These POSIX ERE
# fragments deliberately exclude runtime packages such as gcc-15-base,
# libgcc-s1, and libstdc++6.
FORBIDDEN_IMAGE_PACKAGE_PATTERNS = (
    r"libreoffice(-.*)?",
    r"(gcc|g\+\+)(-[0-9]+)?(-(x86-64|aarch64)-linux-gnu)?",
    r"lib(gcc|stdc\+\+)-[0-9]+-dev",
    r"lib(asan|tsan|ubsan|lsan|hwasan|itm|quadmath)[0-9]+",
)

_FORBIDDEN_IMAGE_PACKAGE_ERE = "^(" + "|".join(
    (*map(re.escape, FORBIDDEN_IMAGE_PACKAGES), *FORBIDDEN_IMAGE_PACKAGE_PATTERNS)
) + ")$"

RELEASE_CONTRACT_CHECKS = (
    "packages.installed-junk-absent",
    "apt.unattended-upgrades-policy",
    "system.inotify-max-user-instances",
    "system.sysctl-tweaks-priority",
    "system.user-shutdown-timeout",
    "system.background-maintenance-priority",
    "system.ntsync-autoload",
    "system.journald-disk-limit",
    "network.wifi-regdomain",
    "desktop.switcheroo-control",
    "desktop.control-panel-gaming",
    "desktop.driver-center-nvidia",
    "desktop.driver-center-fingerprint",
    "desktop.driver-center-displays",
    "desktop.driver-center-software-rendering",
    "desktop.app-center-search-provider",
    "desktop.swapcontrol-memory-protection",
    "storage.btrfs-nocow-policy",
    "storage.io-scheduler-rules",
    "hardware.controller-udev-rules",
    "terminal.ptyxis-initial-size",
    "desktop.mime-defaults",
    "desktop.torrent-client",
    "command.why-placeholder",
    "font.selection-contracts",
    "boot.plymouth-theme-selection",
    "boot.grub-policy",
)


def is_forbidden_image_package(package: str) -> bool:
    """Return whether one architecture-neutral binary package is forbidden."""

    return package in FORBIDDEN_IMAGE_PACKAGES or any(
        re.fullmatch(pattern, package)
        for pattern in FORBIDDEN_IMAGE_PACKAGE_PATTERNS
    )


def assert_no_image_junk(
    console: SerialConsole,
    evidence: Path,
    scope: str,
) -> None:
    """Prove the Live or installed package database contains no build junk."""

    if scope not in {"live", "installed"}:
        raise ValueError(f"Unknown package-junk assertion scope: {scope}")
    quoted_regex = shlex.quote(_FORBIDDEN_IMAGE_PACKAGE_ERE)
    quoted_scope = shlex.quote(scope)
    script = f"""
set -euo pipefail
installed_packages=$(
    dpkg-query -W -f='${{binary:Package}}\\t${{db:Status-Abbrev}}\\n' | \
        awk '$2 == "ii" {{ sub(/:.*/, "", $1); print $1 }}' | sort -u
)
violators=$(printf '%s\\n' "$installed_packages" | \
    grep -E {quoted_regex} || true)
printf 'scope=%s\\n' {quoted_scope}
printf 'installed-package-count=%s\\n' \
    "$(printf '%s\\n' "$installed_packages" | sed '/^$/d' | wc -l)"
if test -n "$violators"; then
    printf 'Forbidden packages remain in the %s image:\\n%s\\n' \
        {quoted_scope} "$violators" >&2
    exit 1
fi
printf 'forbidden-package-count=0\\n'
"""
    identifier = (
        "packages-live-image-junk-absent"
        if scope == "live"
        else "packages-installed-junk-absent"
    )
    _record(console, script, evidence / f"{identifier}.txt")


def assert_system_release(
    console: SerialConsole,
    evidence: Path,
    *,
    version: str,
    codename: str,
    phase: str,
) -> None:
    """Compare Live and installed identity with the input ISO, not package versions."""

    script = r"""
python3 - <<'RELEASE'
import json
import shlex
from pathlib import Path
result = {}
for name in ('/etc/os-release', '/usr/lib/os-release', '/etc/lsb-release'):
    values = {}
    for line in Path(name).read_text().splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, value = line.split('=', 1)
        words = shlex.split(value, comments=True)
        values[key] = words[0] if len(words) == 1 else ''
    result[name] = values
print(json.dumps(result))
RELEASE
"""
    result = console.run(script)
    (evidence / f"{phase}-system-release.json").write_text(
        result.stdout + "\n", encoding="utf-8"
    )
    validate_system_release(json.loads(result.stdout), version, codename)


def validate_system_release(identity: dict, version: str, codename: str) -> None:
    for path in ("/etc/os-release", "/usr/lib/os-release"):
        data = identity.get(path, {})
        expected = {
            "ID": "anduinos",
            "VERSION_CODENAME": codename,
            "UBUNTU_CODENAME": codename,
        }
        for key, value in expected.items():
            actual = data.get(key)
            if actual != value:
                raise TestFailure(f"{path}: {key}={actual!r}, ISO requires {value!r}")
        if not data.get("VERSION_ID"):
            raise TestFailure(f"{path}: VERSION_ID is missing or empty")
    lsb = identity.get("/etc/lsb-release", {})
    actual_codename = lsb.get("DISTRIB_CODENAME")
    if actual_codename != codename:
        raise TestFailure(f"/etc/lsb-release: DISTRIB_CODENAME={actual_codename!r}, ISO requires {codename!r}")
    if not lsb.get("DISTRIB_RELEASE"):
        raise TestFailure("/etc/lsb-release: DISTRIB_RELEASE is missing or empty")


def assert_live_environment(
    console: SerialConsole,
    scenario: Scenario,
    evidence: Path,
    expected_locale: str,
    expected_timezone: str,
    expected_keyboard: str,
    session_timeout_seconds: int = 120,
    *,
    check_region: bool = True,
) -> None:
    script = r"""
set -euo pipefail
ready=false
for _ in $(seq 1 90); do
    if systemctl is-active --quiet graphical.target && systemctl is-active --quiet gdm.service; then
        ready=true
        break
    fi
    sleep 1
done
if [ "$ready" != true ]; then
    systemctl --no-pager --full status graphical.target gdm.service || true
    exit 1
fi
systemctl is-active --quiet graphical.target
systemctl is-active --quiet gdm.service
printf 'graphical-target=active\ngdm=active\n'
if [ -d /sys/firmware/efi ]; then
    printf 'firmware=uefi\n'
else
    printf 'firmware=bios\n'
fi
systemd-detect-virt || true
ip -brief link
test -s /run/anduinos-live/environment
grep -Fxq 'ANDUINOS_LIVE=1' /run/anduinos-live/environment
test -s /cdrom/LiveOS/rootfs.squashfs
test -s /cdrom/LiveOS/initrd
test "$(findmnt -n -o FSTYPE /)" = overlay
modules=$(lsinitrd -m /cdrom/LiveOS/initrd)
for module in dmsquash-live dmsquash-live-autooverlay overlayfs anduinos-live-layers; do
    grep -Eq "^[[:space:]]*$module[[:space:]]*$" <<< "$modules"
done
dpkg-query -S /usr/sbin/update-initramfs | grep -Fxq 'dracut: /usr/sbin/update-initramfs'
initrd_listing=$(lsinitrd /cdrom/LiveOS/initrd)
for forbidden_path in \
    scripts/casper \
    scripts/casper-bottom \
    usr/share/initramfs-tools \
    usr/share/initramfs-tools-core; do
    ! grep -Fq "$forbidden_path" <<< "$initrd_listing"
done
for required_member in \
    var/lib/dracut/hooks/pre-pivot/90-anduinos-live-prepare.sh \
    usr/sbin/create-overlay \
    usr/sbin/create-overlay.upstream \
    usr/sbin/dmsquash-live-root; do
    grep -Fq "$required_member" <<< "$initrd_listing"
done
overlay_wrapper=$(lsinitrd -f usr/sbin/create-overlay /cdrom/LiveOS/initrd)
grep -Fq 'parted --script --fix "$block_device" print' <<< "$overlay_wrapper"
grep -Fq 'LABEL=ANDUINOS-PERSIST' <<< "$overlay_wrapper"
dpkg-query -W -f='${db:Status-Abbrev}' spice-vdagent | grep -q '^ii '
dpkg-query -W -f='${db:Status-Abbrev}' openssh-server | grep -q '^ii '
installer_version=$(dpkg-query -W -f='${Version}' anduinos-installer-beta)
dpkg --compare-versions "$installer_version" ge '2.0.4-1'
for package in anduinos-secureboot-toolkit anduinos-live-settings; do
    version=$(dpkg-query -W -f='${Version}' "$package")
    dpkg --compare-versions "$version" ge '2.0.4-1'
done
test -s /var/log/installer/firmware-initial.json
dpkg-query -W -f='${db:Status-Abbrev}' anduinos-rescue-center | grep -q '^ii '
test -x /usr/bin/anduinos-rescue-center
test -x /usr/libexec/anduinos-rescue-center-helper
test -s /usr/share/applications/com.anduinos.RescueCenter.desktop
test "$(systemctl is-enabled ssh.service 2>/dev/null || true)" = disabled
test "$(systemctl is-enabled ssh.socket 2>/dev/null || true)" = disabled
test -z "$(find /etc/ssh -maxdepth 1 \
    \( -name 'ssh_host_*_key' -o -name 'ssh_host_*_key.pub' \) -print -quit)"
printf 'dracut-live-contract=ok\n'
"""
    _record(
        console,
        script,
        evidence / "live-environment.txt",
        timeout=_command_timeout(console, max(300, session_timeout_seconds)),
    )
    if scenario.firmware is Firmware.BIOS:
        _record(
            console,
            "test ! -d /sys/firmware/efi; echo 'legacy BIOS confirmed'",
            evidence / "live-firmware.txt",
        )
    elif scenario.firmware is Firmware.UEFI_UNSUPPORTED:
        _record(console, _UNSUPPORTED_FIRMWARE_ASSERTION, evidence / "live-firmware.txt")
    else:
        expected = "enabled" if scenario.firmware.secure_boot else "disabled"
        _record(
            console,
            "set -e\n"
            "test -d /sys/firmware/efi\n"
            "state=$(mokutil --sb-state)\n"
            "printf '%s\\n' \"$state\"\n"
            f"printf '%s' \"$state\" | grep -qi 'SecureBoot {expected}'",
            evidence / "live-firmware.txt",
        )
    _assert_network(console, scenario.network, evidence)
    if check_region:
        assert_live_region(
            console,
            expected_locale,
            expected_timezone,
            expected_keyboard,
            evidence,
            session_timeout_seconds=session_timeout_seconds,
        )


def assert_live_identity(
    console: SerialConsole,
    evidence: Path,
    *,
    session_timeout_seconds: int = 120,
) -> None:
    """Prove the exact account, autologin, and privilege contract of Live."""

    if session_timeout_seconds < 1:
        raise ValueError("GNOME session timeout must be positive")
    script = f"""
set -uo pipefail
expected_user=live
expected_uid=1000
expected_full_name='AnduinOS Live session user'
expected_home=/home/live
expected_shell=/bin/bash
expected_hostname=anduinos

session_ready=false
session_pid=
session_deadline=$((SECONDS + {session_timeout_seconds}))
while (( SECONDS < session_deadline )); do
    session_pid=$(pgrep -n -u "$expected_uid" -x gnome-shell || true)
    if test -n "$session_pid" \
        && test -S "/run/user/$expected_uid/bus" \
        && test -r "/proc/$session_pid/environ"; then
        session_ready=true
        break
    fi
    sleep 1
done

# Live creates its account during boot. Sample identity after session readiness
# rather than retaining empty values captured by the early debug shell.
passwd_entry=$(getent passwd "$expected_user" || true)
account_name=$(printf '%s\n' "$passwd_entry" | cut -d: -f1)
account_uid=$(printf '%s\n' "$passwd_entry" | cut -d: -f3)
account_full_name=$(printf '%s\n' "$passwd_entry" | cut -d: -f5)
account_home=$(printf '%s\n' "$passwd_entry" | cut -d: -f6)
account_shell=$(printf '%s\n' "$passwd_entry" | cut -d: -f7)
static_hostname=$(cat /etc/hostname 2>/dev/null || true)
runtime_hostname=$(hostname 2>/dev/null || true)

sudo_output=$(runuser -u "$expected_user" -- sudo -n -p '' id -u 2>&1)
sudo_status=$?
marker=/run/anduinos-live/environment
marker_user=$(sed -n 's/^ANDUINOS_LIVE_USER=//p' "$marker" | tail -n1)
marker_hostname=$(sed -n 's/^ANDUINOS_LIVE_HOSTNAME=//p' "$marker" | tail -n1)
gdm_config=/etc/gdm3/custom.conf
autologin_enabled=$(sed -n 's/^[# ]*AutomaticLoginEnable[ ]*=[ ]*//p' "$gdm_config" | tail -n1)
autologin_user=$(sed -n 's/^[# ]*AutomaticLogin[ ]*=[ ]*//p' "$gdm_config" | tail -n1)
timed_login_enabled=$(sed -n 's/^[# ]*TimedLoginEnable[ ]*=[ ]*//p' "$gdm_config" | tail -n1)

printf 'account-name=%s\naccount-uid=%s\naccount-full-name=%s\n' \
    "$account_name" "$account_uid" "$account_full_name"
printf 'account-home=%s\naccount-shell=%s\n' "$account_home" "$account_shell"
printf 'static-hostname=%s\nruntime-hostname=%s\n' \
    "$static_hostname" "$runtime_hostname"
printf 'session-ready=%s\nsession-pid=%s\n' "$session_ready" "$session_pid"
printf 'sudo-status=%s\nsudo-output=%s\n' "$sudo_status" "$sudo_output"
printf 'marker-user=%s\nmarker-hostname=%s\n' "$marker_user" "$marker_hostname"
printf 'autologin-enabled=%s\nautologin-user=%s\ntimed-login-enabled=%s\n' \
    "$autologin_enabled" "$autologin_user" "$timed_login_enabled"
if test "$session_ready" != true; then
    loginctl --no-pager list-sessions 2>&1 | sed 's/^/loginctl: /' || true
    ps -eo user:24,pid,comm,args \
        | grep -E 'gnome-shell|gdm|anduinos-live-session' \
        | sed 's/^/process: /' || true
    systemctl --no-pager --full status \
        anduinos-live-session.service gdm.service 2>&1 \
        | sed 's/^/systemd: /' || true
    journalctl -b --no-pager -n 200 \
        -u anduinos-live-session.service -u gdm.service 2>&1 \
        | sed 's/^/journal: /' || true
fi

status=0
test "$account_name" = "$expected_user" || status=1
test "$account_uid" = "$expected_uid" || status=1
test "$account_full_name" = "$expected_full_name" || status=1
test "$account_home" = "$expected_home" || status=1
test "$account_shell" = "$expected_shell" || status=1
test "$static_hostname" = "$expected_hostname" || status=1
test "$runtime_hostname" = "$expected_hostname" || status=1
test "$session_ready" = true || status=1
test "$sudo_status" -eq 0 || status=1
test "$sudo_output" = 0 || status=1
test "$marker_user" = "$expected_user" || status=1
test "$marker_hostname" = "$expected_hostname" || status=1
test "$autologin_enabled" = true || status=1
test "$autologin_user" = "$expected_user" || status=1
test "$timed_login_enabled" = false || status=1
exit "$status"
"""
    _record(
        console,
        script,
        evidence / "live-identity.txt",
        timeout=session_timeout_seconds + 30,
    )


def assert_live_region(
    console: SerialConsole,
    expected_locale: str,
    expected_timezone: str,
    expected_keyboard: str,
    evidence: Path,
    *,
    session_timeout_seconds: int = 120,
) -> None:
    if session_timeout_seconds < 1:
        raise ValueError("GNOME session timeout must be positive")
    script = f"""
set -uo pipefail
localectl_output=$(localectl status 2>&1)
localectl_status=$?
system_locale=$(printf '%s\\n' "$localectl_output" | sed -n 's/^[[:space:]]*System Locale: LANG=//p')
x11_layout=$(printf '%s\\n' "$localectl_output" | sed -n 's/^[[:space:]]*X11 Layout: //p')
keyboard_file_layout=$(sed -n 's/^XKBLAYOUT="\\([^"]*\\)"$/\\1/p' /etc/default/keyboard)
marker_keyboard=$(sed -n 's/^ANDUINOS_LIVE_KEYBOARD=//p' /run/anduinos-live/environment | tail -n1)
timedatectl_output=$(timedatectl show -p Timezone --value 2>&1)
timedatectl_status=$?
timezone=$timedatectl_output
zone_target=$(readlink -f /etc/localtime)
session_user=
session_uid=
session_pid=
session_lang=
session_sources=
session_sources_status=1
session_ready=false
session_deadline=$((SECONDS + {session_timeout_seconds}))
while (( SECONDS < session_deadline )); do
    for runtime in $(find /run/user -mindepth 1 -maxdepth 1 -type d 2>/dev/null | sort -V -r); do
        uid=${{runtime##*/}}
        user=$(getent passwd "$uid" | cut -d: -f1)
        shell=$(getent passwd "$uid" | cut -d: -f7)
        test -n "$user" || continue
        case "$user:$shell" in
            gdm:*|gdm-greeter:*|*:/usr/sbin/nologin|*:/bin/false) continue ;;
        esac
        test -S "$runtime/bus" || continue
        wayland=
        for candidate in "$runtime"/wayland-[0-9]*; do
            test -S "$candidate" || continue
            wayland=${{candidate##*/}}
            break
        done
        test -n "$wayland" || continue
        pid=$(pgrep -n -u "$uid" -x gnome-shell || true)
        test -n "$pid" || continue
        test -r "/proc/$pid/environ" || continue
        lang=$(tr '\\0' '\\n' < "/proc/$pid/environ" | sed -n 's/^LANG=//p' | tail -n1)
        test -n "$lang" || continue
        session_user=$user
        session_uid=$uid
        session_pid=$pid
        session_lang=$lang
        session_ready=true
        break
    done
    test "$session_ready" = true && break
    sleep 1
done
if test "$session_ready" = true; then
    session_home=$(getent passwd "$session_uid" | cut -d: -f6)
    session_sources=$(runuser -u "$session_user" -- env \
        HOME="$session_home" \
        XDG_RUNTIME_DIR="/run/user/$session_uid" \
        DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$session_uid/bus" \
        gsettings get org.gnome.desktop.input-sources sources 2>&1)
    session_sources_status=$?
fi
printf 'localectl-status=%s\\ntimedatectl-status=%s\\n' \\
    "$localectl_status" "$timedatectl_status"
printf 'system-locale=%s\\ntimezone=%s\\nzone-target=%s\\n' \\
    "$system_locale" "$timezone" "$zone_target"
printf 'x11-layout=%s\\nkeyboard-file-layout=%s\\nmarker-keyboard=%s\\n' \\
    "$x11_layout" "$keyboard_file_layout" "$marker_keyboard"
printf 'session-ready=%s\\nsession-user=%s\\nsession-uid=%s\\nsession-pid=%s\\nsession-lang=%s\\n' \\
    "$session_ready" "$session_user" "$session_uid" "$session_pid" "$session_lang"
printf 'session-sources-status=%s\\nsession-sources=%s\\n' \\
    "$session_sources_status" "$session_sources"
printf '%s\\n' "$localectl_output" | sed 's/^/localectl-output: /'
if test "$session_ready" != true; then
    loginctl --no-pager list-sessions || true
    ps -eo user:24,pid,comm,args | grep -E 'gnome-shell|gdm' || true
    for runtime in $(find /run/user -mindepth 1 -maxdepth 1 -type d 2>/dev/null | sort -V -r); do
        uid=${{runtime##*/}}
        user=$(getent passwd "$uid" | cut -d: -f1)
        shell=$(getent passwd "$uid" | cut -d: -f7)
        printf 'candidate-runtime=%s uid=%s user=%s shell=%s\\n' \\
            "$runtime" "$uid" "$user" "$shell"
        stat -c 'candidate-bus-type=%F' "$runtime/bus" 2>&1 || true
        find "$runtime" -maxdepth 1 -name 'wayland-*' -printf 'candidate-wayland=%f type=%y\\n' 2>&1 || true
        pgrep -a -u "$uid" gnome-shell 2>&1 | sed 's/^/candidate-gnome-shell: /' || true
    done
fi
status=0
test "$localectl_status" -eq 0 || status=1
test "$timedatectl_status" -eq 0 || status=1
test "$system_locale" = {shlex.quote(expected_locale)} || status=1
test "$timezone" = {shlex.quote(expected_timezone)} || status=1
test "$zone_target" = /usr/share/zoneinfo/{shlex.quote(expected_timezone)} || status=1
test "$x11_layout" = {shlex.quote(expected_keyboard)} || status=1
test "$keyboard_file_layout" = {shlex.quote(expected_keyboard)} || status=1
test "$marker_keyboard" = {shlex.quote(expected_keyboard)} || status=1
test "$session_ready" = true || status=1
test "$session_lang" = {shlex.quote(expected_locale)} || status=1
test "$session_sources_status" -eq 0 || status=1
case "$session_sources" in
    *"'xkb',"*)
        printf '%s' "$session_sources" | \
            grep -Fq {shlex.quote("'xkb', '" + expected_keyboard + "'")} || status=1
        ;;
    *)
        # An empty per-user source list deliberately inherits localed's XKB
        # choice, already asserted above.
        ;;
esac
exit "$status"
"""
    _record(
        console,
        script,
        evidence / "live-locale-timezone.txt",
        timeout=session_timeout_seconds + 30,
    )


def assert_installed_region(
    console: SerialConsole,
    username: str,
    expected_locale: str,
    expected_timezone: str,
    evidence: Path,
) -> None:
    """Prove both installed configuration and the real GNOME session region."""

    quoted_user = shlex.quote(username)
    quoted_locale = shlex.quote(expected_locale)
    quoted_timezone = shlex.quote(expected_timezone)
    expected_language = expected_locale.removesuffix(".UTF-8")
    language_chain = f"{expected_language}:{expected_language.partition('_')[0]}"
    script = f"""
set -uo pipefail
localectl_output=$(localectl status 2>&1)
localectl_status=$?
system_locale=$(printf '%s\n' "$localectl_output" | sed -n 's/^[[:space:]]*System Locale: LANG=//p')
timezone=$(timedatectl show -p Timezone --value 2>&1)
timedatectl_status=$?
zone_target=$(readlink -f /etc/localtime)
configured_lang=$(sh -c '. /etc/default/locale; printf %s "$LANG"')
configured_language=$(sh -c '. /etc/default/locale; printf %s "$LANGUAGE"')
uid=$(id -u {quoted_user})
session_pid=$(pgrep -n -u "$uid" -x gnome-shell || true)
session_lang=
session_language=
if test -n "$session_pid" && test -r "/proc/$session_pid/environ"; then
    session_lang=$(tr '\0' '\n' < "/proc/$session_pid/environ" | sed -n 's/^LANG=//p' | tail -n1)
    session_language=$(tr '\0' '\n' < "/proc/$session_pid/environ" | sed -n 's/^LANGUAGE=//p' | tail -n1)
fi
normalized_expected=$(printf '%s' {quoted_locale} | tr '[:upper:]' '[:lower:]' | tr -d '._-')
generated_locale=$(locale -a | while IFS= read -r candidate; do
    normalized=$(printf '%s' "$candidate" | tr '[:upper:]' '[:lower:]' | tr -d '._-')
    if test "$normalized" = "$normalized_expected"; then
        printf '%s\n' "$candidate"
        break
    fi
done)
printf 'localectl-status=%s\ntimedatectl-status=%s\n' "$localectl_status" "$timedatectl_status"
printf 'system-locale=%s\nconfigured-lang=%s\nconfigured-language=%s\n' \
    "$system_locale" "$configured_lang" "$configured_language"
printf 'timezone=%s\nzone-target=%s\ngenerated-locale=%s\n' \
    "$timezone" "$zone_target" "$generated_locale"
printf 'session-pid=%s\nsession-lang=%s\nsession-language=%s\n' \
    "$session_pid" "$session_lang" "$session_language"
printf '%s\n' "$localectl_output" | sed 's/^/localectl-output: /'
status=0
test "$localectl_status" -eq 0 || status=1
test "$timedatectl_status" -eq 0 || status=1
test "$system_locale" = {quoted_locale} || status=1
test "$configured_lang" = {quoted_locale} || status=1
test "$configured_language" = {shlex.quote(language_chain)} || status=1
test "$timezone" = {quoted_timezone} || status=1
test "$zone_target" = /usr/share/zoneinfo/{quoted_timezone} || status=1
test -n "$generated_locale" || status=1
test -n "$session_pid" || status=1
exit "$status"
"""
    _record(
        console,
        script,
        evidence / "installed-locale-timezone-session.txt",
        timeout=60,
    )


def assert_installed_keyboard(
    console: SerialConsole,
    username: str,
    expected_keyboard: str,
    evidence: Path,
) -> None:
    """Prove the installed keyboard for the cross-policy regional scenario."""

    quoted_user = shlex.quote(username)
    quoted_keyboard = shlex.quote(expected_keyboard)
    quoted_xkb_source = shlex.quote("'xkb', '" + expected_keyboard + "'")
    script = f"""
set -uo pipefail
localectl_output=$(localectl status 2>&1)
localectl_status=$?
x11_layout=$(printf '%s\n' "$localectl_output" | sed -n 's/^[[:space:]]*X11 Layout: //p')
keyboard_file_layout=$(sed -n 's/^XKBLAYOUT="\\([^"]*\\)"$/\\1/p' /etc/default/keyboard)
uid=$(id -u {quoted_user})
session_home=$(getent passwd {quoted_user} | cut -d: -f6)
session_sources=$(runuser -u {quoted_user} -- env \
    HOME="$session_home" \
    XDG_RUNTIME_DIR="/run/user/$uid" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" \
    gsettings get org.gnome.desktop.input-sources sources 2>&1)
session_sources_status=$?
printf 'localectl-status=%s\nx11-layout=%s\nkeyboard-file-layout=%s\n' \
    "$localectl_status" "$x11_layout" "$keyboard_file_layout"
printf 'session-sources-status=%s\nsession-sources=%s\n' \
    "$session_sources_status" "$session_sources"
printf '%s\n' "$localectl_output" | sed 's/^/localectl-output: /'
status=0
test "$localectl_status" -eq 0 || status=1
test "$x11_layout" = {quoted_keyboard} || status=1
test "$keyboard_file_layout" = {quoted_keyboard} || status=1
test "$session_sources_status" -eq 0 || status=1
case "$session_sources" in
    *"'xkb',"*)
        printf '%s' "$session_sources" | grep -Fq {quoted_xkb_source} || status=1
        ;;
    *) ;;
esac
exit "$status"
"""
    _record(
        console,
        script,
        evidence / "installed-keyboard.txt",
        timeout=60,
    )


def assert_installed_environment(
    console: SerialConsole,
    scenario: Scenario,
    architecture: Architecture,
    username: str,
    expected_hostname: str,
    evidence: Path,
    *,
    session_timeout_seconds: int = 120,
) -> None:
    root_type = scenario.filesystem.value
    packages = " ".join(LIVE_ONLY_PACKAGES)
    ready_timeout = max(90, session_timeout_seconds)
    common = f"""
set -euo pipefail
ready=false
for _ in $(seq 1 {ready_timeout}); do
    if systemctl is-active --quiet graphical.target && systemctl is-active --quiet gdm.service; then
        ready=true
        break
    fi
    sleep 1
done
if [ "$ready" != true ]; then
    systemctl --no-pager --full status graphical.target gdm.service || true
    exit 1
fi
systemctl is-active --quiet graphical.target
systemctl is-active --quiet gdm.service
test "$(findmnt -n -o FSTYPE /)" = {root_type}
test "$(cat /etc/hostname)" = {expected_hostname}
test "$(hostname)" = {expected_hostname}
test -z "$(dpkg --audit)"
apt-get check
test ! -e /target
mount_targets=$(findmnt -rn -o TARGET)
if printf '%s\n' "$mount_targets" | grep -Eq '^/target($|/)|^/run/anduinos-target\\.'; then
    echo 'Installer temporary mount remains in installed system' >&2
    printf '%s\n' "$mount_targets" >&2
    exit 1
fi
grub-script-check /boot/grub/grub.cfg
grep -Eq '^[[:space:]]*set gfxmode=auto$' /boot/grub/grub.cfg
dpkg-query -W -f='${{db:Status-Abbrev}}' anduinos-hyperfluent-grub-theme | grep -q '^ii '
test -s /usr/share/grub/themes/anduinos-hyperfluent/theme.txt
test -s /etc/default/grub.d/30-anduinos-hyperfluent.cfg
grep -Fq 'anduinos-hyperfluent/theme.txt' /boot/grub/grub.cfg
! grub-editenv /boot/grub/grubenv list | grep -q '^menu_show_once='
! grub-editenv /boot/grub/grubenv list | grep -q '^recordfail='
for package in {packages}; do
    if dpkg-query -W -f='${{db:Status-Abbrev}}' "$package" 2>/dev/null | grep -q '^ii '; then
        echo "Live-only package remains: $package" >&2
        exit 1
    fi
done
dpkg-query -W -f='${{db:Status-Abbrev}}' openssh-server | grep -q '^ii '
dpkg-query -W -f='${{db:Status-Abbrev}}' os-prober | grep -q '^ii '
sshd -t
test -n "$(find /etc/ssh -maxdepth 1 -type f -name 'ssh_host_*_key' -print -quit)"
for package in open-vm-tools open-vm-tools-desktop xserver-xorg-video-vmware; do
    ! dpkg-query -W -f='${{db:Status-Abbrev}}' "$package" 2>/dev/null | grep -q '^ii '
done
id {username}
printf 'root-filesystem=%s\\n' "$(findmnt -n -o FSTYPE /)"
printf 'hostname=%s\\n' "$(hostname)"
printf 'graphical-target=active\\ngdm=active\\ndpkg-audit=clean\\n'
"""
    _record(
        console,
        common,
        evidence / "installed-common.txt",
        timeout=_command_timeout(console, ready_timeout + 120),
    )
    _assert_boot_packages(console, architecture, evidence)
    _assert_about_license_contract(console, scenario, evidence)
    _assert_optional_software(console, scenario, username, evidence)
    _assert_automatic_login_configuration(console, scenario, username, evidence)
    _assert_secure_boot(console, scenario, evidence)
    _assert_ssh_units(console, scenario.ssh, evidence)


def _assert_network(
    console: SerialConsole,
    network: Network,
    evidence: Path,
) -> None:
    source_probe = r"""
set -euo pipefail
source_file=$(find /etc/apt/sources.list.d -maxdepth 1 -type f -name '*.sources' -print | head -n1)
test -n "$source_file"
uri=$(awk '/^URIs:/ { print $2; exit }' "$source_file")
suite=$(awk '/^Suites:/ { print $2; exit }' "$source_file")
test -n "$uri"
test -n "$suite"
url="${uri%/}/dists/$suite/InRelease"
printf 'apt-probe=%s\n' "$url"
"""
    if network is Network.ONLINE:
        script = source_probe + r"""
curl --fail --location --silent --show-error --max-time 45 --output /dev/null "$url"
installer_endpoint=$(PYTHONPATH=/usr/lib/anduinos-installer-beta python3 - <<'PY'
from installer_core.network import _codename, probe_ubuntu_archive
from pathlib import Path
import sys

endpoint = probe_ubuntu_archive(_codename(Path('/etc/os-release')), log=lambda message: print(message, file=sys.stderr))
if endpoint is None:
    raise SystemExit(1)
print(endpoint)
PY
)
printf 'installer-network-probe=%s\n' "$installer_endpoint"
printf 'network=online\n'
"""
    elif network is Network.OFFLINE:
        script = source_probe + r"""
if curl --fail --location --silent --max-time 8 --output /dev/null "$url"; then
    echo 'Offline VM unexpectedly reached its package mirror' >&2
    exit 1
fi
carrier=$(cat /sys/class/net/e*/carrier 2>/dev/null | sort -u | tr '\n' ' ' || true)
test -z "$carrier" -o "$carrier" = "0 "
printf 'network=link-down\n'
"""
    else:
        script = source_probe + r"""
if curl --fail --location --silent --max-time 8 --output /dev/null "$url"; then
    echo 'Local-only Wi-Fi lab unexpectedly reached its package mirror' >&2
    exit 1
fi
carrier=$(cat /sys/class/net/e*/carrier 2>/dev/null | sort -u | tr '\n' ' ' || true)
test -z "$carrier" -o "$carrier" = "0 "
test -d /sys/module/mac80211_hwsim
test "$(find /sys/class/ieee80211 -mindepth 1 -maxdepth 1 | wc -l)" -eq 2
test "$(iw dev | awk '$1 == "Interface" { count++ } END { print count + 0 }')" -eq 2
test "$(iw dev | awk '$1 == "type" && $2 == "AP" { count++ } END { print count + 0 }')" -eq 1
test "$(iw dev | awk '$1 == "type" && $2 == "managed" { count++ } END { print count + 0 }')" -eq 1
if nmcli --terse --escape no --fields TYPE connection show --active | grep -Eq '^(802-11-wireless|wifi)$'; then
    echo 'Wi-Fi client connected before the installer UI supplied credentials' >&2
    exit 1
fi
printf 'network=local-wpa2-hwsim; ethernet=link-down; client=disconnected\n'
"""
    _record(console, script, evidence / "live-network.txt")


def _assert_boot_packages(
    console: SerialConsole,
    architecture: Architecture,
    evidence: Path,
) -> None:
    suffix, platform = (
        ("x64", "x86_64") if architecture is Architecture.AMD64 else ("aa64", "arm64")
    )
    old_packages = (
        "grub-common grub2-common shim-signed "
        f"grub-efi-{architecture.value} grub-efi-{architecture.value}-bin "
        f"grub-efi-{architecture.value}-unsigned grub-efi-{architecture.value}-signed"
    )
    if architecture is Architecture.AMD64:
        old_packages += " grub-pc grub-pc-bin"
    _record(
        console,
        "set -e\n"
        "boot_packages='anduinos-grub anduinos-shim-signed'\n"
        f"for old in {old_packages}; do\n"
        "  state=$(dpkg-query -W -f='${db:Status-Status}' \"$old\" 2>/dev/null || true)\n"
        "  test \"$state\" != installed\n"
        "done\n"
        "test ! -e /usr/lib/anduinos-grub/live\n"
        f"test ! -e /usr/lib/grub/{platform}-efi-signed/gcd{suffix}.efi.signed\n"
        f"test -s /usr/lib/anduinos-grub/grub{suffix}.efi\n"
        "for package in anduinos-core-system dracut dracut-core dracut-install $boot_packages; do\n"
        "  dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\\n' \"$package\" | grep '^ii '\n"
        "done\n"
        "if ! dpkg-query -W -f='${db:Status-Abbrev}' grub-common 2>/dev/null | grep -q '^ii '; then\n"
        "  dpkg-query -W -f='${db:Status-Abbrev}\\t${Provides}\\n' | "
        "awk -F '\\t' '$1 ~ /^ii / { n=split($2, values, \",\"); "
        "for (i=1; i<=n; i++) { gsub(/^[[:space:]]+/, \"\", values[i]); "
        "if (values[i] ~ /^grub-common([[:space:](]|$)/) found=1 } } "
        "END { exit !found }'\n"
        "fi\n"
        "kernel=$(find /boot -maxdepth 1 -type f -name 'vmlinuz-*' -printf '%f\\n' | sort -V | tail -n1)\n"
        "test -n \"$kernel\"\n"
        "version=${kernel#vmlinuz-}\n"
        "test -s \"/boot/$kernel\"\n"
        "test -s \"/boot/initrd.img-$version\"\n"
        "modules=$(lsinitrd -m \"/boot/initrd.img-$version\")\n"
        "for forbidden in dmsquash-live dmsquash-live-autooverlay anduinos-live-layers; do\n"
        "  ! printf '%s\\n' \"$modules\" | grep -Eq \"^[[:space:]]*$forbidden[[:space:]]*$\"\n"
        "done\n"
        "dpkg-query -S /usr/sbin/update-initramfs | "
        "grep -Fxq 'dracut: /usr/sbin/update-initramfs'\n"
        "printf 'kernel=%s\\ninitrd=%s\\n' \"$kernel\" \"initrd.img-$version\"",
        evidence / "installed-boot-packages.txt",
    )


def _about_license_contract_script(pro_entitlement: bool = False) -> str:
    if pro_entitlement:
        marker_check = (
            "test -f /etc/anduinos/pro-edition\n"
            "test ! -L /etc/anduinos/pro-edition\n"
            'test "$(stat -c \'%a\' /etc/anduinos/pro-edition)" = 644'
        )
        expected_state = "pro-unactivated"
        expected_is_pro = "True"
    else:
        marker_check = "test ! -e /etc/anduinos/pro-edition"
        expected_state = "community"
        expected_is_pro = "False"
    return (
        r"""
set -euo pipefail
dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' anduinos-about | grep '^ii '
test -x /usr/bin/aosver
test -x /usr/bin/anduinos-license
test -x /usr/libexec/anduinos-license/hardware-probe
test -x /usr/libexec/anduinos-license/license-helper
test -s /usr/share/anduinos/pro-public.key
test -s /usr/share/polkit-1/actions/com.anduinos.LicenseClient.policy
! dpkg-query -L anduinos-about | grep -Eq '\.desktop$'
! find /usr/share/applications -maxdepth 1 \( -iname '*aosver*' -o -iname '*anduinos-about*' \) | grep -q .
! systemctl list-unit-files --no-legend '*license*' '*aosver*' 2>/dev/null | grep -q .
"""
        + marker_check
        + "\n"
        + f"""test ! -e /etc/anduinos/license-signed.json
test ! -e /etc/anduinos/license-unsigned.bin
python3 - <<'ABOUT'
import json, subprocess
raw = subprocess.check_output(['aosver', '--json'], text=True)
data = json.loads(raw)
assert data['state'] == '{expected_state}', data
assert data['licensed'] is False, data
assert data['is_pro_edition'] is {expected_is_pro}, data
assert data['has_saved_code'] is False, data
assert data['hardware_mismatch'] is False, data
assert isinstance(data.get('os_version'), str) and data['os_version'], data
assert isinstance(data.get('kernel'), str) and data['kernel'], data
print('aosver-json-state=' + data['state'])
ABOUT
printf 'anduinos-about-contract=passed\\n'
"""
    )


def _assert_about_license_contract(
    console: SerialConsole,
    scenario: Scenario,
    evidence: Path,
) -> None:
    _record(
        console,
        _about_license_contract_script(scenario.pro_entitlement),
        evidence / "installed-about-license.txt",
    )

def assert_factory_recovery_contract(
    console: SerialConsole,
    scenario: Scenario,
    evidence: Path,
) -> None:
    script = _snapshots_manager_contract_script(scenario.snapshots_manager)
    _record(
        console,
        script,
        evidence / "installed-snapshots-manager.txt",
        timeout=_command_timeout(console, 240),
    )
    supported = scenario.pro_entitlement
    _record(console, _recovery_volume_contract_script(supported, encrypted=scenario.encrypted), evidence / "installed-recovery-volume.txt")
    if not scenario.pro_entitlement:
        _record(console, "set -e; ! blkid -t LABEL=AOS_RECOVERY -o device | grep -q .\n",
                evidence / "installed-no-recovery-partition.txt")
        _record(console, "set -eu; rootdev=$(findmnt -n -o SOURCE / | sed 's/\\[.*//'); "
                "test -n \"$rootdev\"; types=$(lsblk -s -n -o TYPE \"$rootdev\"); "
                "! printf '%s\\n' \"$types\" | grep -qx crypt\n",
                evidence / "installed-unencrypted-root.txt")


def _recovery_volume_contract_script(supported: bool, *, encrypted: bool = False) -> str:
    if not supported:
        return r"""
set -euo pipefail
! dpkg-query -W -f='${db:Status-Abbrev}' anduinos-recovery-env 2>/dev/null | grep -q '^ii '
test ! -e /var/lib/anduinos-recovery-env/volume.json
! grep -q 'menuentry.*--id anduinos-recovery-env' /boot/grub/grub.cfg
printf 'recovery-volume=not-provisioned\n'
"""
    return r"""
set -euo pipefail
dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' anduinos-recovery-env | grep '^ii '
apt-mark showmanual | grep -Fx anduinos-recovery-env
python3 - <<'RECOVERY'
import hashlib, json, subprocess, tempfile
from pathlib import Path
def output(*args):
    return subprocess.check_output(args, text=True).strip()
binding = json.loads(Path('/var/lib/anduinos-recovery-env/volume.json').read_text())
assert binding['schema'] == 1
assert binding['root_uuid'] == output('findmnt', '-n', '-o', 'UUID', '/')
devices = output('blkid', '-c', '/dev/null', '-t', 'UUID=' + binding['volume_uuid'], '-o', 'device').splitlines()
assert len(devices) == 1, devices
device = devices[0]
assert output('blkid', '-s', 'LABEL', '-o', 'value', device) == 'AOS_RECOVERY'
assert output('blkid', '-s', 'TYPE', '-o', 'value', device) == 'ext4'
assert int(output('blockdev', '--getsize64', device)) == 256 * 1024 * 1024
assert subprocess.run(['findmnt', '-n', '-S', device], capture_output=True).returncode == 1
assert binding['volume_uuid'] not in Path('/etc/fstab').read_text()
grub = Path('/boot/grub/grub.cfg').read_text()
assert grub.count('menuentry \'AnduinOS Recovery Environment\'') == 1
assert binding['volume_uuid'] in grub and binding['root_uuid'] in grub
payload = Path('/usr/lib/anduinos-recovery-env')
with tempfile.TemporaryDirectory(prefix='acceptance-recovery-') as directory:
    subprocess.run(['mount', '-t', 'ext4', '-o', 'ro,noload,nodev,nosuid,noexec', device, directory], check=True)
    try:
        deployed = Path(directory) / 'anduinos-recovery-env'
        assert json.loads((deployed / 'owner.json').read_text()) == binding
        manifest = json.loads((payload / 'manifest.json').read_text())
        assert json.loads((deployed / 'current/manifest.json').read_text()) == manifest
        assert manifest['architecture'] == output('dpkg', '--print-architecture')
        for name, expected in manifest['files'].items():
            for path in (payload / name, deployed / 'current' / name):
                with path.open('rb') as stream:
                    assert hashlib.file_digest(stream, 'sha256').hexdigest() == expected, path
    finally:
        subprocess.run(['umount', directory], check=True)
encrypted = __ENCRYPTED__
if encrypted:
    root_source = output('findmnt', '-n', '-o', 'SOURCE', '/').split('[')[0]
    rows = [line.split() for line in output('lsblk', '--raw', '-s', '-n', '-p', '-o', 'NAME,TYPE', root_source).splitlines()]
    assert [row[1] for row in rows] == ['crypt', 'part', 'disk'], rows
    luks_uuid = output('cryptsetup', 'luksUUID', rows[1][0])
    assert binding.get('luks_uuid') == luks_uuid, (binding, luks_uuid)
    assert f'anduinos.recovery.luks={luks_uuid}' in grub, grub
    assert 'newc:/anduinos-unlock.key:($system)$machine_key' in grub, grub
    redeploy = subprocess.run(['/usr/libexec/anduinos-recovery-env', 'deploy', '--if-present'], capture_output=True, text=True, check=False)
    assert redeploy.returncode == 0, (redeploy.returncode, redeploy.stdout, redeploy.stderr)
    assert json.loads(Path('/var/lib/anduinos-recovery-env/volume.json').read_text()) == binding
    with tempfile.TemporaryDirectory(prefix='acceptance-recovery-redeploy-') as directory:
        subprocess.run(['mount', '-t', 'ext4', '-o', 'ro,noload,nodev,nosuid,noexec', device, directory], check=True)
        try:
            assert json.loads((Path(directory) / 'anduinos-recovery-env/owner.json').read_text()) == binding
        finally:
            subprocess.run(['umount', directory], check=True)
    print('recovery-encrypted-binding=verified,redeploy-ok')
else:
    assert 'luks_uuid' not in binding, binding
print(json.dumps(binding, sort_keys=True))
print('recovery-volume=256MiB,unmounted,payload-verified,menu-present')
RECOVERY
""".replace("__ENCRYPTED__", repr(encrypted))



def _encrypted_storage_and_trim_contract_script(
    filesystem: str,
    *,
    expect_non_rotational: bool = False,
) -> str:
    """Return the installed LUKS2 encryption, TRIM passthrough, and swap contract."""

    return r"""
set -euo pipefail
python3 - <<'ENCRYPTED'
import json
import os
import re
import subprocess
from pathlib import Path
from uuid import UUID

def output(*args):
    return subprocess.check_output(args, text=True).strip()

filesystem = __FILESYSTEM__
expect_non_rotational = __EXPECT_NON_ROTATIONAL__
root_source = output('findmnt', '-n', '-o', 'SOURCE', '/').split('[')[0]
root_fs_uuid = str(UUID(output('findmnt', '-n', '-o', 'UUID', '/')))
assert root_source == '/dev/mapper/anduinos-root', root_source

rows = [
    line.split()
    for line in output('lsblk', '--raw', '-s', '-n', '-p', '-o', 'NAME,TYPE', root_source).splitlines()
]
assert [row[1] for row in rows] == ['crypt', 'part', 'disk'], rows
root_dm_real = os.path.realpath(root_source)
root_dm_name = Path(root_dm_real).name
container_dev = rows[1][0]
disk_dev = rows[2][0]
disk_name = Path(os.path.realpath(disk_dev)).name

subprocess.run(['cryptsetup', 'isLuks', '--type', 'luks2', container_dev], check=True)
luks_uuid = str(UUID(output('cryptsetup', 'luksUUID', container_dev)))
assert luks_uuid != root_fs_uuid, (luks_uuid, root_fs_uuid)

status = output('cryptsetup', 'status', 'anduinos-root')
assert re.search(r'^\s*type:\s+LUKS2\s*$', status, re.MULTILINE), status
flags_match = re.search(r'^\s*flags:\s*(.+)$', status, re.MULTILINE)
assert flags_match and 'discards' in flags_match.group(1).split(), status

root_table = output('dmsetup', 'table', 'anduinos-root')
root_table_tokens = set(root_table.split())
assert 'allow_discards' in root_table_tokens, root_table

disk_rotational = Path(f'/sys/block/{disk_name}/queue/rotational').read_text().strip()
if expect_non_rotational:
    assert disk_name.startswith('nvme'), (disk_name, container_dev)
    assert disk_rotational == '0', (disk_name, disk_rotational)
    assert {'no_read_workqueue', 'no_write_workqueue'}.issubset(root_table_tokens), root_table
else:
    assert disk_rotational == '1', (disk_name, disk_rotational)
    assert 'no_read_workqueue' not in root_table_tokens, root_table
    assert 'no_write_workqueue' not in root_table_tokens, root_table

dump = output('cryptsetup', 'luksDump', container_dev)
dump_flags = re.search(r'^Flags:\s*(.*)$', dump, re.MULTILINE)
assert dump_flags is None or 'allow-discards' not in dump_flags.group(1), dump
assert dump_flags is None or 'no-read-workqueue' not in dump_flags.group(1), dump
assert dump_flags is None or 'no-write-workqueue' not in dump_flags.group(1), dump

disk_gran = int(Path(f'/sys/block/{disk_name}/queue/discard_granularity').read_text().strip())
disk_max = int(Path(f'/sys/block/{disk_name}/queue/discard_max_bytes').read_text().strip())
dm_gran = int(Path(f'/sys/block/{root_dm_name}/queue/discard_granularity').read_text().strip())
dm_max = int(Path(f'/sys/block/{root_dm_name}/queue/discard_max_bytes').read_text().strip())
assert disk_gran > 0 and disk_max > 0, (disk_name, disk_gran, disk_max)
assert dm_gran > 0 and dm_max > 0, (root_dm_name, dm_gran, dm_max)

def parse_crypttab(text):
    return [
        line.split()
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith('#')
    ]

crypttab_entries = parse_crypttab(Path('/etc/crypttab').read_text(encoding='utf-8'))
root_entries = [entry for entry in crypttab_entries if entry[0] == 'anduinos-root']
assert len(root_entries) == 1 and len(root_entries[0]) == 4, root_entries
assert root_entries[0][1:3] == [f'UUID={luks_uuid}', 'none'], root_entries[0]
root_opts = set(root_entries[0][3].split(','))
assert {'luks', 'discard', 'x-initrd.attach'}.issubset(root_opts), root_opts
if expect_non_rotational:
    assert {'no-read-workqueue', 'no-write-workqueue'}.issubset(root_opts), root_opts
else:
    assert 'no-read-workqueue' not in root_opts and 'no-write-workqueue' not in root_opts, root_opts

initrd_path = f"/boot/initrd.img-{output('uname', '-r')}"
initrd_crypttab = output('lsinitrd', '-f', '/etc/crypttab', initrd_path)
initrd_root_entries = [entry for entry in parse_crypttab(initrd_crypttab) if entry[0] == 'anduinos-root']
assert len(initrd_root_entries) == 1 and len(initrd_root_entries[0]) == 4, initrd_root_entries
assert initrd_root_entries[0][1:3] == [f'UUID={luks_uuid}', 'none'], initrd_root_entries[0]
initrd_root_opts = set(initrd_root_entries[0][3].split(','))
assert {'luks', 'discard', 'x-initrd.attach'}.issubset(initrd_root_opts), initrd_root_opts
if expect_non_rotational:
    assert {'no-read-workqueue', 'no-write-workqueue'}.issubset(initrd_root_opts), initrd_root_opts
else:
    assert 'no-read-workqueue' not in initrd_root_opts and 'no-write-workqueue' not in initrd_root_opts, initrd_root_opts

initrd_inventory = output('lsinitrd', initrd_path)
for forbidden in ('etc/anduinos-luks/machine.key', 'anduinos-unlock.key', 'cryptsetup-keys.d/anduinos-root.key'):
    assert forbidden not in initrd_inventory, forbidden

machine_key = Path('/etc/anduinos-luks/machine.key')
assert not machine_key.is_symlink() and machine_key.is_file()
st = machine_key.stat()
assert st.st_size == 64 and st.st_uid == 0 and (st.st_mode & 0o777) == 0o600, st
subprocess.run(
    ['cryptsetup', 'open', '--type', 'luks2', '--test-passphrase', '--key-file', str(machine_key), container_dev],
    check=True,
)
assert not Path('/anduinos-unlock.key').exists()
assert not Path('/etc/cryptsetup-keys.d/anduinos-root.key').exists()

grub_enc = Path('/etc/default/grub.d/40-anduinos-encryption.cfg').read_text(encoding='utf-8')
assert 'GRUB_ENABLE_CRYPTODISK=y' in grub_enc
assert 'GRUB_ANDUINOS_CRYPT_HANDOFF=y' in grub_enc
assert f'rd.luks.uuid=luks-{luks_uuid}' in grub_enc
cmdline = Path('/proc/cmdline').read_text(encoding='utf-8')
assert f'rd.luks.uuid=luks-{luks_uuid}' in cmdline, cmdline

efi_stub = Path('/boot/efi/EFI/AnduinOS/grub.cfg').read_text(encoding='utf-8').strip()
expected_dir = '/@root/boot/grub' if filesystem == 'btrfs' else '/boot/grub'
luks_nodash = luks_uuid.replace('-', '')
assert f'anduinos_unlock {luks_nodash} {root_fs_uuid} {expected_dir}' in efi_stub, efi_stub
assert len(efi_stub.split()) == 5, f'Expected 4-arg anduinos_unlock stub (no legacy $5 keyboard): {efi_stub}'

grub_efis = sorted(Path('/boot/efi/EFI/AnduinOS').glob('grub*.efi'))
assert len(grub_efis) == 1, grub_efis
grub_efi_bytes = grub_efis[0].read_bytes()
idx = grub_efi_bytes.find(b'function anduinos_unlock')
assert idx != -1, 'missing embedded anduinos_unlock config in grub EFI'
end_nul = grub_efi_bytes.find(b'\x00', idx)
embedded_cfg = grub_efi_bytes[idx:] if end_nul == -1 else grub_efi_bytes[idx:end_nul]
assert b'set gfxmode=1920x1080,auto' in embedded_cfg, 'missing 1080p graphical unlock cap'
assert b'sleep --interruptible 1' in embedded_cfg, 'missing silent Esc text fallback window'
assert b'save_env' not in embedded_cfg, 'GRUB EFI embedded unlock config must not write to ESP (save_env found)'
assert b'save_env ' not in grub_efi_bytes, 'GRUB EFI must not invoke save_env in any embedded script'

luks_meta = json.loads(output('cryptsetup', 'luksDump', '--dump-json-metadata', container_dev))
tok0 = luks_meta.get('tokens', {}).get('0', {})
assert tok0.get('type') == 'anduinos-credentials' and tok0.get('version', 0) >= 2, tok0
assert tok0.get('recovery_format') == 'alpha48' and tok0.get('pending') is None, tok0
for human_role in ('password', 'recovery'):
    slot_id = tok0.get('roles', {}).get(human_role)
    assert slot_id in luks_meta.get('keyslots', {}), (human_role, tok0)
    kdf = luks_meta['keyslots'][slot_id]['kdf']
    assert kdf.get('type') == 'argon2id' and kdf.get('memory') == 65536, (human_role, kdf)

unlock_env = Path('/boot/efi/EFI/AnduinOS/unlock-grubenv')
assert not unlock_env.is_symlink() and unlock_env.is_file(), unlock_env
unlock_env_raw = unlock_env.read_bytes()
assert len(unlock_env_raw) == 1024 and unlock_env_raw.startswith(b'# GRUB Environment Block\n'), len(unlock_env_raw)
assert b'anduinos_unlock_gfx_pending' not in unlock_env_raw, unlock_env_raw[:160]
assert b'anduinos_unlock_mode=text' not in unlock_env_raw, unlock_env_raw[:160]
if Path('/boot/efi/EFI/BOOT/grub.cfg').is_file():
    fallback_env = Path('/boot/efi/EFI/BOOT/unlock-grubenv')
    assert not fallback_env.is_symlink() and fallback_env.is_file(), fallback_env
    assert len(fallback_env.read_bytes()) == 1024

grub_cfg = Path('/boot/grub/grub.cfg').read_text(encoding='utf-8')
assert 'anduinos_unlock_in_text' in grub_cfg and 'anduinos_unlock_mode' in grub_cfg, 'missing post-unlock text-console guard in grub.cfg'

if filesystem == 'btrfs':
    root_opts_live = output('findmnt', '-n', '-o', 'OPTIONS', '/').split(',')
    assert 'discard=async' in root_opts_live, root_opts_live

assert output('systemctl', 'is-enabled', 'fstrim.timer') == 'enabled'

probe = Path('/var/tmp/anduinos-trim-acceptance.bin')
try:
    with probe.open('wb') as stream:
        stream.write(b'\x5a' * (32 * 1024 * 1024))
        stream.flush()
        os.fsync(stream.fileno())
    subprocess.run(['sync'], check=True)
finally:
    probe.unlink(missing_ok=True)
subprocess.run(['sync'], check=True)

fstrim_root = output('fstrim', '-v', '/')
assert 'trimmed' in fstrim_root.lower() and 'not supported' not in fstrim_root.lower(), fstrim_root
fstrim_all = output('fstrim', '-av')
assert any(line.startswith('/:') and 'trimmed' in line.lower() for line in fstrim_all.splitlines()), fstrim_all

swap_entries = [entry for entry in crypttab_entries if entry[0] == 'anduinos-swap']
assert len(swap_entries) == 1 and len(swap_entries[0]) == 4, swap_entries
assert swap_entries[0][1].startswith('PARTUUID=') and swap_entries[0][2] == '/dev/urandom', swap_entries[0]
swap_opts = set(swap_entries[0][3].split(','))
assert {'swap', 'discard'}.issubset(swap_opts), swap_opts

fstab = Path('/etc/fstab').read_text(encoding='utf-8')
assert '/dev/mapper/anduinos-swap none swap sw,discard=once,pri=10 0 0' in fstab, fstab

swap_dm_real = os.path.realpath('/dev/mapper/anduinos-swap')
swap_dm_name = Path(swap_dm_real).name
swap_table = output('dmsetup', 'table', 'anduinos-swap')
assert 'allow_discards' in swap_table.split(), swap_table
swap_gran = int(Path(f'/sys/block/{swap_dm_name}/queue/discard_granularity').read_text().strip())
swap_max = int(Path(f'/sys/block/{swap_dm_name}/queue/discard_max_bytes').read_text().strip())
assert swap_gran > 0 and swap_max > 0, (swap_dm_name, swap_gran, swap_max)

swaps = [line.split() for line in output('swapon', '--show=NAME,TYPE,PRIO', '--noheadings').splitlines()]
swap_map = {row[0]: int(row[2]) for row in swaps if len(row) >= 3}
assert swap_map.get(swap_dm_real) == 10, (swap_dm_real, swap_map)
assert any(name.startswith('/dev/zram') and prio == 100 for name, prio in swap_map.items()), swap_map

sleep_policy = Path('/etc/systemd/sleep.conf.d/40-anduinos-encrypted-install.conf').read_text(encoding='utf-8')
for expected_line in ('AllowHibernation=no', 'AllowHybridSleep=no', 'AllowSuspendThenHibernate=no'):
    assert expected_line in sleep_policy, sleep_policy

print(f'luks-uuid={luks_uuid}')
print(f'root-dm={root_dm_name} discard_granularity={dm_gran} discard_max_bytes={dm_max}')
print(f'base-disk={disk_name} rotational={disk_rotational} discard_granularity={disk_gran} discard_max_bytes={disk_max}')
print(f'swap-dm={swap_dm_name} discard_granularity={swap_gran} discard_max_bytes={swap_max}')
print(f'fstrim-root={fstrim_root}')
print('encrypted-storage-trim=passed')
ENCRYPTED
""".replace("__FILESYSTEM__", repr(filesystem)).replace(
        "__EXPECT_NON_ROTATIONAL__",
        repr(bool(expect_non_rotational)),
    )


def assert_encrypted_storage_and_trim_contract(
    console: SerialConsole,
    scenario: Scenario,
    evidence: Path,
) -> None:
    """Verify LUKS2 root/swap encryption, discard passthrough, and real fstrim."""

    if not scenario.encrypted:
        raise TestFailure("Encrypted storage/TRIM check used for an unencrypted scenario")
    _record(
        console,
        _encrypted_storage_and_trim_contract_script(
            scenario.filesystem.value,
            expect_non_rotational=(
                getattr(scenario, "disk_bus", DiskBus.VIRTIO) is DiskBus.NVME
            ),
        ),
        evidence / "installed-encrypted-trim.txt",
        timeout=120,
    )

def _single_os_rtc_utc_contract_script() -> str:
    """Return the non-Windows installed-system UTC RTC regression script."""

    return r"""
set -euo pipefail
local_rtc=$(timedatectl show -p LocalRTC --value)
adjtime_present=no
if [ -e /etc/adjtime ] || [ -L /etc/adjtime ]; then
    adjtime_present=yes
fi
printf 'single-os-local-rtc=%s\nadjtime-present=%s\n' "$local_rtc" "$adjtime_present"
test "$local_rtc" = no
test "$adjtime_present" = no
"""


def assert_single_os_rtc_utc_contract(
    console: SerialConsole,
    evidence: Path,
) -> None:
    """Verify non-Windows installs keep default UTC RTC without /etc/adjtime."""

    _record(
        console,
        _single_os_rtc_utc_contract_script(),
        evidence / "system-single-os-rtc-utc.txt",
        timeout=60,
    )


def _snapshots_manager_contract_script(supported: bool) -> str:
    """Return the installed factory-recovery contract for one filesystem."""

    if supported:
        return r"""
set -euo pipefail
dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' anduinos-btrfs-snapshots-manager | grep '^ii '
manual_packages=$(apt-mark showmanual)
grep -Fxq 'anduinos-btrfs-snapshots-manager' <<< "$manual_packages"
test -f /usr/share/applications/org.anduinos.BtrfsSnapshotsManager.desktop
desktop-file-validate /usr/share/applications/org.anduinos.BtrfsSnapshotsManager.desktop
provisioner=/usr/libexec/anduinos-btrfs-snapshots-manager-provision-factory
store=/.snapshots/anduinos-btrfs-snapshots-manager
test -x "$provisioner"
factory_status=$("$provisioner" --check)
printf 'factory-status=%s\n' "$factory_status"
if [[ "$factory_status" =~ ^ready\ root\ ([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\;\ home\ ([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$ ]]; then
  root_id=${BASH_REMATCH[1]}
  home_id=${BASH_REMATCH[2]}
else
  echo "Factory recovery status did not identify exactly two baselines" >&2
  exit 1
fi
root_snapshot="$store/deployments/$root_id/root"
home_snapshot="$store/personal/snapshots/$home_id/home"
test -d "$root_snapshot"
test -d "$home_snapshot"
test "$(btrfs property get -ts "$root_snapshot" ro)" = 'ro=true'
test "$(btrfs property get -ts "$home_snapshot" ro)" = 'ro=true'
python3 - "$store" "$root_id" "$home_id" <<'PY'
import json
import re
import sys
from pathlib import Path

store = Path(sys.argv[1])
expected = (
    (store / "metadata", sys.argv[2], "New OS", "system"),
    (store / "personal" / "metadata", sys.argv[3], "New OS Home", "home"),
)
uuid_pattern = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
for metadata, expected_id, expected_title, scope in expected:
    records = []
    for path in sorted(metadata.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("kind") == "factory":
            records.append((path, record))
    if len(records) != 1:
        raise SystemExit(
            f"Expected exactly one {scope} factory record, found {len(records)}"
        )
    path, record = records[0]
    # Older images called the protected Home baseline "New OS Home".
    if scope == "home" and record.get("title") == "New OS":
        expected_title = "New OS"
    required = {
        "id": expected_id,
        "kind": "factory",
        "state": "ready",
        "title": expected_title,
        "pinned": True,
    }
    for field, value in required.items():
        if record.get(field) != value:
            raise SystemExit(
                f"Unexpected {scope} factory {field}: {record.get(field)!r}"
            )
    if path.stem != expected_id:
        raise SystemExit(f"{scope} factory record ID does not match its filename")
    snapshot_uuid = record.get("snapshot_uuid")
    if not isinstance(snapshot_uuid, str) or not uuid_pattern.fullmatch(snapshot_uuid):
        raise SystemExit(f"{scope} factory record has no valid snapshot UUID")
    print(f"factory-{scope}-id={expected_id}")
    print(f"factory-{scope}-title={expected_title}")
    print(f"factory-{scope}-uuid={snapshot_uuid}")
print("factory-record-count=2")
PY
printf '%s\n' 'factory-root-read-only=true' 'factory-home-read-only=true'
btrfs subvolume show --raw "$root_snapshot"
btrfs subvolume show --raw "$home_snapshot"
confirm=/usr/libexec/anduinos-btrfs-snapshots-manager-confirm
initrd="/boot/initrd.img-$(uname -r)"
test -x "$confirm"
test -s "$initrd"
installed_confirm_sha256=$(sha256sum "$confirm" | awk '{ print $1 }')
embedded_confirm_sha256=$(lsinitrd -f "$confirm" "$initrd" | sha256sum | awk '{ print $1 }')
test "$installed_confirm_sha256" = "$embedded_confirm_sha256"
embedded_confirm_mode=$(lsinitrd "$initrd" | awk '$NF == "usr/libexec/anduinos-btrfs-snapshots-manager-confirm" && !found { print $1; found=1 }')
test -n "$embedded_confirm_mode"
case "$embedded_confirm_mode" in
  *x*) echo "The initramfs confirmation payload must remain non-executable during Dracut assembly" >&2; exit 1 ;;
esac
printf 'installed-confirm-sha256=%s\nembedded-confirm-sha256=%s\nembedded-confirm-mode=%s\n' \
  "$installed_confirm_sha256" "$embedded_confirm_sha256" "$embedded_confirm_mode"
"""
    return r"""
set -euo pipefail
! dpkg-query -W -f='${db:Status-Abbrev}' anduinos-btrfs-snapshots-manager 2>/dev/null | grep -q '^ii '
test ! -e /usr/share/applications/org.anduinos.BtrfsSnapshotsManager.desktop
test ! -e /usr/libexec/anduinos-btrfs-snapshots-manager-provision-factory
test ! -e /.snapshots/anduinos-btrfs-snapshots-manager/metadata
test ! -e /.snapshots/anduinos-btrfs-snapshots-manager/personal/metadata
test -z "$(apt-get --simulate autoremove | sed -n 's/^Remv /Remv /p')"
printf 'factory-recovery=unsupported\nfactory-record-count=0\n'
"""


def _assert_optional_software(
    console: SerialConsole,
    scenario: Scenario,
    username: str,
    evidence: Path,
) -> None:
    # Reading dconf does not require a private session bus. Stonking uses
    # dbus-broker and does not install the dbus-daemon-only dbus-run-session.
    rime = f"""
set -euo pipefail
"""
    if scenario.rime:
        rime += f"""
dpkg-query -W -f='${{db:Status-Abbrev}} ${{Package}} ${{Version}}\\n' anduinos-rime | grep '^ii '
sources=$(runuser -u {username} -- env HOME=/home/{username} \\
    gsettings get org.gnome.desktop.input-sources sources)
printf 'input-sources=%s\\n' "$sources"
printf '%s' "$sources" | grep -q "'ibus', 'rime'"
"""
    else:
        rime += f"""
! dpkg-query -W -f='${{db:Status-Abbrev}}' anduinos-rime 2>/dev/null | grep -q '^ii '
sources=$(runuser -u {username} -- env HOME=/home/{username} \\
    gsettings get org.gnome.desktop.input-sources sources)
printf 'input-sources=%s\\n' "$sources"
! printf '%s' "$sources" | grep -q "'ibus', 'rime'"
"""
    if scenario.online_features:
        script = rime + r"""
dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' anduinos-multimedia-codecs | grep '^ii '
available_drivers=$(ubuntu-drivers list)
printf 'ubuntu-drivers-list=%s\\n' "$available_drivers"
test -z "$available_drivers"
"""
    else:
        script = rime + r"""
! dpkg-query -W -f='${db:Status-Abbrev}' anduinos-multimedia-codecs 2>/dev/null | grep -q '^ii '
printf 'downloaded-online-features=not-requested\n'
"""
    _record(console, script, evidence / "installed-optional-software.txt")


def _assert_automatic_login_configuration(
    console: SerialConsole,
    scenario: Scenario,
    username: str,
    evidence: Path,
) -> None:
    expected = "true" if scenario.automatic_login else "false"
    forbidden = (
        "false" if scenario.automatic_login else f"AutomaticLogin={username}"
    )
    script = f"""
set -euo pipefail
test -f /etc/gdm3/custom.conf
grep -Fx 'AutomaticLoginEnable={expected}' /etc/gdm3/custom.conf
"""
    if scenario.automatic_login:
        script += f"grep -Fx 'AutomaticLogin={username}' /etc/gdm3/custom.conf\n"
    else:
        script += f"! grep -Fx {forbidden!r} /etc/gdm3/custom.conf\n"
    script += f"""
password_hash=$(getent shadow {username} | cut -d: -f2)
test -n "$password_hash"
case "$password_hash" in '!'|'*'|'!!') exit 1;; esac
printf 'automatic-login={expected}\\npassword-hash=present\\n'
"""
    _record(console, script, evidence / "installed-gdm-policy.txt")


def assert_passwordless_sudo_behavior(
    console: SerialConsole,
    scenario: Scenario,
    username: str,
    evidence: Path,
) -> None:
    """Prove the installer sudo choice from the installed user's boundary."""

    quoted_username = shlex.quote(username)
    quoted_home = shlex.quote(f"/home/{username}")
    expected_rule = f"{username} ALL=(ALL:ALL) NOPASSWD: ALL"
    common = f"""
set -euo pipefail
user={quoted_username}
home={quoted_home}
policy=/etc/sudoers.d/90-anduinos-passwordless-admin
state=/var/lib/anduinos-passwordless-sudo/users
test "$(id -u "$user")" -gt 0
id -nG "$user" | tr ' ' '\n' | grep -Fx sudo
test -f "$state"
test ! -L "$state"
test "$(stat -c '%U:%G:%a' "$state")" = root:root:644
visudo --check --file /etc/sudoers
runuser -u "$user" -- sudo -K
set +e
sudo_output=$(runuser -u "$user" -- env -u SUDO_ASKPASS HOME="$home" \
    sudo -n -p '' id -u 2>&1)
sudo_status=$?
set -e
printf 'passwordless-sudo-selected=%s\n' \
    {str(scenario.passwordless_sudo).lower()!r}
printf 'sudo-noninteractive-status=%s\n' "$sudo_status"
printf 'sudo-noninteractive-output=%s\n' "$sudo_output"
"""
    if scenario.passwordless_sudo:
        script = common + f"""
test -f "$policy"
test ! -L "$policy"
test "$(stat -c '%U:%G:%a' "$policy")" = root:root:440
test "$(wc -c < "$policy")" -eq {len((expected_rule + chr(10)).encode())}
grep -Fx {shlex.quote(expected_rule)} "$policy"
test "$(cat "$state")" = "$user"
test "$(wc -c < "$state")" -eq {len((username + chr(10)).encode())}
test "$sudo_status" -eq 0
test "$sudo_output" = 0
printf 'SUDO_CONTRACT_SELECTED=enabled\n'
printf 'SUDO_CONTRACT_POLICY=valid\n'
printf 'SUDO_CONTRACT_STATE={username}\n'
printf 'SUDO_CONTRACT_NONINTERACTIVE=root\n'
"""
    else:
        script = common + r"""
test ! -e "$policy"
test ! -L "$policy"
test ! -s "$state"
test "$sudo_status" -ne 0
printf 'SUDO_CONTRACT_SELECTED=disabled\n'
printf 'SUDO_CONTRACT_POLICY=absent\n'
printf 'SUDO_CONTRACT_STATE=empty\n'
printf 'SUDO_CONTRACT_NONINTERACTIVE=denied\n'
"""
    destination = evidence / "installed-sudo-policy.txt"
    _record(console, script, destination)
    _validate_passwordless_sudo_evidence(
        destination.read_text(encoding="utf-8"),
        scenario.passwordless_sudo,
        username,
    )


def _validate_passwordless_sudo_evidence(
    output: str,
    enabled: bool,
    username: str,
) -> None:
    prefix = "SUDO_CONTRACT_"
    markers: dict[str, str] = {}
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line.startswith(prefix):
            continue
        key, separator, value = line.partition("=")
        if not separator or key in markers:
            raise TestFailure("Malformed or duplicate sudo contract marker")
        markers[key] = value
    expected = (
        {
            "SUDO_CONTRACT_SELECTED": "enabled",
            "SUDO_CONTRACT_POLICY": "valid",
            "SUDO_CONTRACT_STATE": username,
            "SUDO_CONTRACT_NONINTERACTIVE": "root",
        }
        if enabled
        else {
            "SUDO_CONTRACT_SELECTED": "disabled",
            "SUDO_CONTRACT_POLICY": "absent",
            "SUDO_CONTRACT_STATE": "empty",
            "SUDO_CONTRACT_NONINTERACTIVE": "denied",
        }
    )
    if markers != expected:
        raise TestFailure(
            "Installed sudo evidence contradicts the selected installer policy: "
            f"expected {expected!r}, observed {markers!r}"
        )


def _assert_release_contracts(
    console: SerialConsole,
    username: str,
    evidence: Path,
) -> None:
    for identifier in RELEASE_CONTRACT_CHECKS:
        assert_release_contract(console, username, evidence, identifier)


def assert_release_contract(
    console: SerialConsole,
    username: str,
    evidence: Path,
    identifier: str,
) -> None:
    """Execute one independently visible installed-system release contract."""

    if identifier == "packages.installed-junk-absent":
        assert_no_image_junk(console, evidence, "installed")
        return
    if identifier == "system.inotify-max-user-instances":
        script = r"""
set -euo pipefail
inotify_instances=$(sysctl -n fs.inotify.max_user_instances)
inotify_watches=$(sysctl -n fs.inotify.max_user_watches)
inotify_events=$(sysctl -n fs.inotify.max_queued_events)
printf 'inotify-instances=%s\n' "$inotify_instances"
printf 'inotify-watches=%s\n' "$inotify_watches"
printf 'inotify-events=%s\n' "$inotify_events"
test "$inotify_instances" = 524288
test "$inotify_watches" = 524288
test "$inotify_events" = 524288
"""
    elif identifier == "system.sysctl-tweaks-priority":
        script = r"""
set -euo pipefail
tweaks_conf=/etc/sysctl.d/60-anduinos-tweaks.conf
swap_conf=/etc/sysctl.d/70-anduinos-swap.conf
test -s "$tweaks_conf"
test ! -e /etc/sysctl.d/20-anduinos-tweaks.conf
test -s "$swap_conf"
test ! -e /etc/sysctl.d/30-anduinos-swap.conf
default_qdisc=$(sysctl -n net.core.default_qdisc)
tcp_cc=$(sysctl -n net.ipv4.tcp_congestion_control)
swappiness=$(sysctl -n vm.swappiness)
dirty_bg_bytes=$(sysctl -n vm.dirty_background_bytes)
dirty_bytes=$(sysctl -n vm.dirty_bytes)
dirty_bg_ratio=$(sysctl -n vm.dirty_background_ratio)
dirty_ratio=$(sysctl -n vm.dirty_ratio)
watermark_boost=$(sysctl -n vm.watermark_boost_factor)
watermark_scale=$(sysctl -n vm.watermark_scale_factor)
max_map_count=$(sysctl -n vm.max_map_count)
printf 'tweaks-conf=%s\nswap-conf=%s\ndefault-qdisc=%s\ntcp-congestion-control=%s\nvm-swappiness=%s\n' \
    "$tweaks_conf" "$swap_conf" "$default_qdisc" "$tcp_cc" "$swappiness"
printf 'dirty-bg-bytes=%s\ndirty-bytes=%s\ndirty-bg-ratio=%s\ndirty-ratio=%s\nwatermark-boost=%s\nwatermark-scale=%s\nmax-map-count=%s\n' \
    "$dirty_bg_bytes" "$dirty_bytes" "$dirty_bg_ratio" "$dirty_ratio" \
    "$watermark_boost" "$watermark_scale" "$max_map_count"
test "$default_qdisc" = fq
test "$tcp_cc" = bbr
test "$swappiness" = 100
test "$dirty_bg_bytes" = 67108864
test "$dirty_bytes" = 268435456
test "$dirty_bg_ratio" = 0
test "$dirty_ratio" = 0
test "$watermark_boost" = 0
test "$watermark_scale" = 125
test "$max_map_count" = 2147483642
"""
    elif identifier == "terminal.ptyxis-initial-size":
        quoted_username = shlex.quote(username)
        quoted_home = shlex.quote(f"/home/{username}")
        script = f"""
set -euo pipefail
get_ptyxis_setting() {{
    runuser -u {quoted_username} -- env HOME={quoted_home} \
        XDG_CONFIG_HOME={quoted_home}/.config \
        GSETTINGS_BACKEND=dconf \
        gsettings "$@" org.gnome.Ptyxis window-size
}}
ptyxis_type=$(get_ptyxis_setting range)
ptyxis_size=$(get_ptyxis_setting get)
defaults_version=$(dpkg-query -W -f='${{Version}}' anduinos-dconf-defaults)
printf 'anduinos-dconf-defaults-version=%s\n' "$defaults_version"
printf 'ptyxis-window-size-type=%s\n' "$ptyxis_type"
printf 'ptyxis-window-size=%s\n' "$ptyxis_size"
test "$ptyxis_type" = 'type (uu)'
test "$ptyxis_size" = '(uint32 80, uint32 24)'
"""
    elif identifier == "desktop.mime-defaults":
        script = f"""
set -euo pipefail
query_mime() {{
    runuser -u {username} -- env HOME=/home/{username} XDG_CONFIG_HOME=/home/{username}/.config \
        XDG_CURRENT_DESKTOP=GNOME XDG_DATA_DIRS=/usr/local/share:/usr/share \
        xdg-mime query default "$1"
}}
mime_image=$(query_mime image/png)
mime_video=$(query_mime video/mp4)
mime_deb=$(query_mime application/vnd.debian.binary-package)
printf 'image/png=%s\n' "$mime_image"
printf 'video/mp4=%s\n' "$mime_video"
printf 'application/vnd.debian.binary-package=%s\n' "$mime_deb"
test "$mime_image" = org.gnome.Loupe.desktop
test "$mime_video" = io.github.celluloid_player.Celluloid.desktop
test "$mime_deb" = gnome-software-local-file-packagekit.desktop
for desktop in org.gnome.Loupe.desktop io.github.celluloid_player.Celluloid.desktop \
    gnome-software-local-file-packagekit.desktop; do
    test -f "/usr/share/applications/$desktop"
done
"""
    elif identifier == "desktop.torrent-client":
        quoted_username = shlex.quote(username)
        quoted_home = shlex.quote(f"/home/{username}")
        script = rf"""
set -euo pipefail
codename=$(. /etc/os-release; printf '%s' "${{VERSION_CODENAME:-}}")
printf 'version-codename=%s\n' "$codename"
case "$codename" in
    noble|resolute)
        expected_pkg=transmission-gtk
        forbidden_pkg=anduinos-torrent-client
        expected_bin=/usr/bin/transmission-gtk
        forbidden_bin=/usr/bin/anduinos-torrent-client
        expected_desktop=transmission-gtk.desktop
        forbidden_desktop=com.anduinos.TorrentClient.desktop
        ;;
    stonking)
        expected_pkg=anduinos-torrent-client
        forbidden_pkg=transmission-gtk
        expected_bin=/usr/bin/anduinos-torrent-client
        forbidden_bin=/usr/bin/transmission-gtk
        expected_desktop=com.anduinos.TorrentClient.desktop
        forbidden_desktop=transmission-gtk.desktop
        ;;
    *)
        printf 'Unsupported VERSION_CODENAME for torrent client contract: %s\n' "$codename" >&2
        exit 1
        ;;
esac
printf 'expected-package=%s\nforbidden-package=%s\n' "$expected_pkg" "$forbidden_pkg"
printf 'expected-binary=%s\nexpected-desktop=%s\n' "$expected_bin" "$expected_desktop"
expected_status=$(dpkg-query -W -f='${{db:Status-Abbrev}} ${{Package}} ${{Version}}\n' "$expected_pkg" 2>/dev/null || true)
forbidden_status=$(dpkg-query -W -f='${{db:Status-Abbrev}} ${{Package}} ${{Version}}\n' "$forbidden_pkg" 2>/dev/null || true)
printf 'expected-package-status=%s\n' "${{expected_status:-<not-installed>}}"
printf 'forbidden-package-status=%s\n' "${{forbidden_status:-<not-installed>}}"
if ! printf '%s\n' "$expected_status" | grep -q '^ii '; then
    printf 'Expected torrent client package is not installed: %s\n' "$expected_pkg" >&2
    exit 1
fi
if printf '%s\n' "$forbidden_status" | grep -q '^ii '; then
    printf 'Forbidden torrent client package is unexpectedly installed: %s\n' "$forbidden_pkg" >&2
    exit 1
fi
test -x "$expected_bin"
test ! -e "$forbidden_bin"
test -f "/usr/share/applications/$expected_desktop"
desktop-file-validate "/usr/share/applications/$expected_desktop"
test ! -e "/usr/share/applications/$forbidden_desktop"
query_mime() {{
    runuser -u {quoted_username} -- env HOME={quoted_home} \
        XDG_CONFIG_HOME={quoted_home}/.config \
        XDG_CURRENT_DESKTOP=GNOME XDG_DATA_DIRS=/usr/local/share:/usr/share \
        xdg-mime query default "$1"
}}
mime_torrent=$(query_mime application/x-bittorrent)
mime_magnet=$(query_mime x-scheme-handler/magnet)
printf 'application/x-bittorrent=%s\n' "$mime_torrent"
printf 'x-scheme-handler/magnet=%s\n' "$mime_magnet"
test "$mime_torrent" = "$expected_desktop"
test "$mime_magnet" = "$expected_desktop"
"""
    elif identifier == "command.why-placeholder":
        script = r"""
set -euo pipefail
set +e
why_output=$(why 2>&1)
why_status=$?
set -e
printf 'why-exit=%s\n%s\n' "$why_status" "$why_output"
test "$why_status" = 1
printf '%s\n' "$why_output" | grep -Fx 'To use the full AnduinOS AI-powered assistant, install anduinos-why-ai:'
printf '%s\n' "$why_output" | grep -Fx '    sudo apt install anduinos-why-ai'
"""
    elif identifier == "font.selection-contracts":
        script = r"""
set -euo pipefail
chinese_font=$(fc-match -f '%{family}\n' 'sans-serif:lang=zh-cn:charset=53d8 89d2 6b21 4eae 91c7 4e4b 95e8' | head -n1)
emoji_font=$(fc-match -f '%{family}\n' 'emoji:charset=1f52b' | head -n1)
printf 'chinese-font=%s\nemoji-font=%s\n' "$chinese_font" "$emoji_font"
printf '%s' "$chinese_font" | grep -q 'Noto Sans CJK SC'
printf '%s' "$emoji_font" | grep -q 'Twemoji'
test -s /usr/share/fonts/Twemoji/twemoji-colr.ttf
grep -a -q COLR /usr/share/fonts/Twemoji/twemoji-colr.ttf
grep -a -q CPAL /usr/share/fonts/Twemoji/twemoji-colr.ttf
"""
    elif identifier == "system.user-shutdown-timeout":
        script = r"""
set -euo pipefail
dropin=/usr/lib/systemd/user.conf.d/20-anduinos-shutdown-timeout.conf
test -s "$dropin"
test ! -e /usr/lib/systemd/system.conf.d/20-anduinos-shutdown-timeout.conf
grep -Fx 'DefaultTimeoutStopSec=10s' "$dropin"
user_conf=$(systemd-analyze cat-config systemd/user.conf)
printf '%s\n' "$user_conf" | grep -Fq "# $dropin"
effective_user_stop=$(printf '%s\n' "$user_conf" | awk -F= '
    /^[[:space:]]*DefaultTimeoutStopSec[[:space:]]*=/ {
        val = $2
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", val)
    }
    END { print val }
')
system_stop=$(systemctl show -p DefaultTimeoutStopUSec --value)
printf 'user-dropin=%s\neffective-user-timeout-stop=%s\nsystem-timeout-stop=%s\n' \
    "$dropin" "$effective_user_stop" "$system_stop"
test "$effective_user_stop" = 10s
test "$system_stop" = '1min 30s'
"""
    elif identifier == "system.background-maintenance-priority":
        script = r"""
set -euo pipefail
for unit in apt-daily.service apt-daily-upgrade.service dpkg-db-backup.service; do
    dropin="/usr/lib/systemd/system/${unit}.d/20-anduinos-low-priority.conf"
    if [ ! -s "$dropin" ]; then
        printf 'Missing drop-in: %s\n' "$dropin" >&2
        exit 1
    fi
    cpu_weight=$(systemctl show -p CPUWeight --value "$unit")
    io_weight=$(systemctl show -p IOWeight --value "$unit")
    nice_val=$(systemctl show -p Nice --value "$unit")
    printf 'unit=%s cpu-weight=%s io-weight=%s nice=%s\n' \
        "$unit" "$cpu_weight" "$io_weight" "$nice_val"
    test "$cpu_weight" = 20
    test "$io_weight" = 20
    test "$nice_val" = 10
done
mandb_dropin=/usr/lib/systemd/system/man-db.service.d/20-anduinos-low-priority.conf
if [ ! -s "$mandb_dropin" ]; then
    printf 'Missing drop-in: %s\n' "$mandb_dropin" >&2
    exit 1
fi
mandb_cpu=$(systemctl show -p CPUWeight --value man-db.service)
mandb_io=$(systemctl show -p IOWeight --value man-db.service)
mandb_nice=$(systemctl show -p Nice --value man-db.service)
mandb_io_class=$(systemctl show -p IOSchedulingClass --value man-db.service)
printf 'unit=man-db.service cpu-weight=%s io-weight=%s nice=%s io-class=%s\n' \
    "$mandb_cpu" "$mandb_io" "$mandb_nice" "$mandb_io_class"
test "$mandb_cpu" = 20
test "$mandb_io" = 20
test "$mandb_nice" = 19
test "$mandb_io_class" = 3
"""
    elif identifier == "system.ntsync-autoload":
        quoted_username = shlex.quote(username)
        script = f"""
set -euo pipefail
conf=/usr/lib/modules-load.d/anduinos-ntsync.conf
if [ ! -s "$conf" ]; then
    printf 'Missing ntsync modules-load config: %s\\n' "$conf" >&2
    exit 1
fi
grep -Fx 'ntsync' "$conf"
modules_load_state=$(systemctl is-active systemd-modules-load.service)
ntsync_loaded=$(awk '$1 == "ntsync" {{ print $1 }}' /proc/modules)
test -c /dev/ntsync
ntsync_mode=$(stat -c '%a' /dev/ntsync)
nonroot_open=$(runuser -u {quoted_username} -- python3 -c 'import os; fd = os.open("/dev/ntsync", os.O_RDWR); os.close(fd); print("ok")')
printf 'modules-load=%s\\nntsync-module=%s\\ndev-ntsync-mode=%s\\nnonroot-open=%s\\n' \
    "$modules_load_state" "$ntsync_loaded" "$ntsync_mode" "$nonroot_open"
test "$modules_load_state" = active
test "$ntsync_loaded" = ntsync
test "$ntsync_mode" = 666
test "$nonroot_open" = ok
"""
    elif identifier == "system.journald-disk-limit":
        script = r"""
set -euo pipefail
dropin=/usr/lib/systemd/journald.conf.d/20-anduinos.conf
if [ ! -s "$dropin" ]; then
    printf 'Missing journald drop-in: %s\n' "$dropin" >&2
    exit 1
fi
grep -Fx 'SystemMaxUse=1000M' "$dropin"
journald_state=$(systemctl is-active systemd-journald.service)
journald_conf=$(systemd-analyze cat-config systemd/journald.conf)
printf '%s\n' "$journald_conf" | grep -Fq "# $dropin"
effective_max_use=$(printf '%s\n' "$journald_conf" | awk -F= '
    /^[[:space:]]*SystemMaxUse[[:space:]]*=/ {
        val = $2
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", val)
    }
    END { print val }
')
printf 'journald-state=%s\ndropin=%s\neffective-system-max-use=%s\n' \
    "$journald_state" "$dropin" "$effective_max_use"
test "$journald_state" = active
test "$effective_max_use" = 1000M
"""
    elif identifier == "network.wifi-regdomain":
        script = r"""
set -euo pipefail
dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' anduinos-network-tweaks | grep '^ii '
owner=$(dpkg -S /usr/lib/iw-set-regdomain | cut -d: -f1)
test "$owner" = anduinos-network-tweaks
script=/usr/lib/iw-set-regdomain
rules=/usr/lib/udev/rules.d/85-iw-regulatory.rules
test -x "$script"
test -s "$rules"
udevadm verify "$rules"
iw_bin=$(command -v iw)
test -x "$iw_bin"
path_enabled=$(systemctl is-enabled iw-set-regdomain.path)
path_active=$(systemctl is-active iw-set-regdomain.path)
test "$path_enabled" = enabled
test "$path_active" = active
if systemctl is-failed --quiet iw-set-regdomain.service; then
    echo "iw-set-regdomain.service is in failed state" >&2
    exit 1
fi
path_unit=$(systemctl cat iw-set-regdomain.path)
printf '%s\n' "$path_unit" | grep -Fx 'PathChanged=/etc/localtime'
printf '%s\n' "$path_unit" | grep -Fx 'PathChanged=/etc/iw-regdomain'
printf '%s\n' "$path_unit" | grep -Fx 'Unit=iw-set-regdomain.service'
svc_unit=$(systemctl cat iw-set-regdomain.service)
printf '%s\n' "$svc_unit" | grep -Fx 'ConditionPathExistsGlob=/sys/class/ieee80211/*'
printf '%s\n' "$svc_unit" | grep -Fx 'ExecStart=/usr/lib/iw-set-regdomain'

helper=/usr/libexec/anduinos-control-panel/wireless-region-helper
policy=/usr/share/polkit-1/actions/com.anduinos.ControlPanel.policy
test -x "$helper"
test -s "$policy"
grep -Fq 'id="com.anduinos.ControlPanel.manage-wireless-region"' "$policy"
grep -Fq '<annotate key="org.freedesktop.policykit.exec.path">/usr/libexec/anduinos-control-panel/wireless-region-helper</annotate>' "$policy"
python3 - <<'PY'
from anduinos_control_panel.topics import get_topic
from anduinos_control_panel.wireless_region import inspect_wireless_region

topic = get_topic("network.wireless-region")
assert topic is not None and topic.handler == "wireless-region", topic
state = inspect_wireless_region()
assert state.package_installed is True, state
assert state.path_unit_active is True, state
print(
    f"cp-wireless-region=ok mode={'auto' if state.automatic else state.override_country} "
    f"phy={state.has_wifi_hardware}"
)
PY

tmp=$(mktemp -d)
cleanup() {
    rm -rf "$tmp"
}
trap cleanup EXIT
log_file="$tmp/iw.log"
fake_iw="$tmp/iw"
cat <<EOF > "$fake_iw"
#!/bin/sh
printf '%s\n' "\$*" >> "$log_file"
EOF
chmod 0755 "$fake_iw"
mkdir -p "$tmp/ieee/phy0" "$tmp/ieee-empty"

assert_case() {
    tz_target="$1"
    expected="$2"
    override_path="${3:-$tmp/no-override}"
    ieee_dir="${4:-$tmp/ieee}"
    rm -f "$log_file" "$tmp/localtime"
    ln -s "$tz_target" "$tmp/localtime"
    INVOCATION_ID=acceptance-check \
    IW_SET_REGDOMAIN_LOCALTIME="$tmp/localtime" \
    IW_SET_REGDOMAIN_OVERRIDE="$override_path" \
    IW_SET_REGDOMAIN_IEEE80211_DIR="$ieee_dir" \
    IW_SET_REGDOMAIN_IW_BIN="$fake_iw" \
        "$script"
    actual=$(cat "$log_file" 2>/dev/null || true)
    if [ "$actual" != "$expected" ]; then
        printf 'iw-set-regdomain mismatch for %s: got=%s expected=%s\n' "$tz_target" "$actual" "$expected" >&2
        exit 1
    fi
}

assert_case /usr/share/zoneinfo/Asia/Shanghai "reg set CN"
assert_case /usr/share/zoneinfo/America/New_York "reg set US"
assert_case /usr/share/zoneinfo/Europe/Berlin "reg set DE"
assert_case /usr/share/zoneinfo/Asia/Tokyo "reg set JP"
assert_case /usr/share/zoneinfo/Etc/UTC ""
printf 'COUNTRY=GB\n' > "$tmp/override"
assert_case /usr/share/zoneinfo/Asia/Shanghai "reg set GB" "$tmp/override"
assert_case /usr/share/zoneinfo/Asia/Shanghai "" "$tmp/no-override" "$tmp/ieee-empty"

wait_regdom() {
    want="$1"
    got=""
    for _attempt in $(seq 1 20); do
        got=$(iw reg get | awk '/^global$/ { in_global = 1; next } in_global && /^country / { sub(/:$/, "", $2); print $2; exit }')
        if [ "$got" = "$want" ]; then
            printf '%s\n' "$got"
            return 0
        fi
        sleep 0.5
    done
    printf 'Expected live regulatory domain %s, got %s\n' "$want" "$got" >&2
    return 1
}

live_regdom=skipped-no-phy
helper_roundtrip=skipped-no-phy
if [ -d /sys/class/ieee80211 ] && find /sys/class/ieee80211 -mindepth 1 -maxdepth 1 | grep -q .; then
    lt_target=$(readlink -f /etc/localtime 2>/dev/null || true)
    lt_zone="${lt_target#/usr/share/zoneinfo/}"
    expected_cc=$(awk -F'\t' -v z="$lt_zone" '!/^#/ && $3 == z { print $1; exit }' /usr/share/zoneinfo/zone.tab || true)
    if [ -n "$expected_cc" ]; then
        live_regdom=$(wait_regdom "$expected_cc")
        probe_cc=JP
        if [ "$expected_cc" = JP ]; then
            probe_cc=US
        fi
        cleanup() {
            "$helper" auto >/dev/null 2>&1 || rm -f /etc/iw-regdomain
            rm -rf "$tmp"
        }
        "$helper" set "$probe_cc"
        grep -Fx "COUNTRY=$probe_cc" /etc/iw-regdomain
        swapped_cc=$(wait_regdom "$probe_cc")
        "$helper" auto
        test ! -e /etc/iw-regdomain
        restored_cc=$(wait_regdom "$expected_cc")
        helper_roundtrip="${expected_cc}->${swapped_cc}->${restored_cc}"
    else
        live_regdom="skipped-non-geo-$lt_zone"
        helper_roundtrip="skipped-non-geo-$lt_zone"
    fi
fi

printf 'package-owner=%s\npath-enabled=%s\npath-active=%s\nsandbox-cases=7-ok\nlive-regdom=%s\nhelper-roundtrip=%s\n' \
    "$owner" "$path_enabled" "$path_active" "$live_regdom" "$helper_roundtrip"
"""
    elif identifier == "desktop.switcheroo-control":
        script = r"""
set -euo pipefail
dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' switcheroo-control | grep '^ii '
enabled=$(systemctl is-enabled switcheroo-control.service)
active=$(systemctl is-active switcheroo-control.service)
has_dual_gpu=$(busctl --system get-property \
    net.hadess.SwitcherooControl \
    /net/hadess/SwitcherooControl \
    net.hadess.SwitcherooControl HasDualGpu)
switcheroo_list=$(switcherooctl list)
printf 'switcheroo-enabled=%s\nswitcheroo-active=%s\nhas-dual-gpu=%s\n' \
    "$enabled" "$active" "$has_dual_gpu"
printf 'switcherooctl-list:\n%s\n' "$switcheroo_list"
test "$enabled" = enabled
test "$active" = active
printf '%s\n' "$has_dual_gpu" | grep -Eq '^b (true|false)$'
"""
    elif identifier == "storage.btrfs-nocow-policy":
        script = r"""
set -euo pipefail
tmpfiles_conf=/usr/lib/tmpfiles.d/20-anduinos-btrfs-nocow.conf
test -s "$tmpfiles_conf"
active_rules=$(grep -Ev '^[[:space:]]*(#|$)' "$tmpfiles_conf")
printf 'tmpfiles-rules:\n%s\n' "$active_rules"
for expected_path in \
    /var/lib/libvirt/images \
    /var/tmp \
    /var/lib/postgresql \
    /var/lib/mariadb \
    /var/lib/mysql; do
    printf '%s\n' "$active_rules" | grep -Eq "^h[[:space:]]+${expected_path}[[:space:]]+-[[:space:]]+-[[:space:]]+-[[:space:]]+-[[:space:]]+\+C$"
done
for excluded_path in /var/lib/containers /var/lib/docker /home; do
    ! printf '%s\n' "$active_rules" | grep -Fq "$excluded_path"
done
systemd-tmpfiles --create "$tmpfiles_conf"
for db_dir in /var/lib/postgresql /var/lib/mariadb /var/lib/mysql; do
    test ! -e "$db_dir"
done
var_tmp_mode=$(stat -c '%a' /var/tmp)
printf 'var-tmp-mode=%s\n' "$var_tmp_mode"
test "$var_tmp_mode" = 1777
root_fstype=$(findmnt -n -o FSTYPE /)
printf 'root-fstype=%s\n' "$root_fstype"
if [ "$root_fstype" = btrfs ]; then
    libvirt_fstype=$(findmnt -n -o FSTYPE /var/lib/libvirt/images)
    libvirt_opts=$(findmnt -n -o OPTIONS /var/lib/libvirt/images)
    containers_fstype=$(findmnt -n -o FSTYPE /var/lib/containers)
    containers_opts=$(findmnt -n -o OPTIONS /var/lib/containers)
    libvirt_attrs=$(lsattr -d /var/lib/libvirt/images | awk '{print $1}')
    var_tmp_attrs=$(lsattr -d /var/tmp | awk '{print $1}')
    containers_attrs=$(lsattr -d /var/lib/containers | awk '{print $1}')
    printf 'libvirt-fstype=%s\nlibvirt-opts=%s\nlibvirt-attrs=%s\n' \
        "$libvirt_fstype" "$libvirt_opts" "$libvirt_attrs"
    printf 'containers-fstype=%s\ncontainers-opts=%s\ncontainers-attrs=%s\n' \
        "$containers_fstype" "$containers_opts" "$containers_attrs"
    printf 'var-tmp-attrs=%s\n' "$var_tmp_attrs"
    test "$libvirt_fstype" = btrfs
    printf '%s\n' "$libvirt_opts" | grep -Eq '(^|,)subvol=/@libvirt(,|$)'
    test "$containers_fstype" = btrfs
    printf '%s\n' "$containers_opts" | grep -Eq '(^|,)subvol=/@containers(,|$)'
    case "$libvirt_attrs" in *C*) ;; *) echo 'Missing +C on /var/lib/libvirt/images' >&2; exit 1 ;; esac
    case "$var_tmp_attrs" in *C*) ;; *) echo 'Missing +C on /var/tmp' >&2; exit 1 ;; esac
    case "$containers_attrs" in *C*) echo 'Unexpected +C on /var/lib/containers' >&2; exit 1 ;; esac
    libvirt_probe=$(mktemp /var/lib/libvirt/images/.anduinos-nocow-probe.XXXXXX)
    var_tmp_probe=$(mktemp /var/tmp/.anduinos-nocow-probe.XXXXXX)
    trap 'rm -f "$libvirt_probe" "$var_tmp_probe"' EXIT
    libvirt_file_attrs=$(lsattr "$libvirt_probe" | awk '{print $1}')
    var_tmp_file_attrs=$(lsattr "$var_tmp_probe" | awk '{print $1}')
    printf 'libvirt-probe-attrs=%s\nvar-tmp-probe-attrs=%s\n' \
        "$libvirt_file_attrs" "$var_tmp_file_attrs"
    case "$libvirt_file_attrs" in *C*) ;; *) echo 'New file in /var/lib/libvirt/images did not inherit +C' >&2; exit 1 ;; esac
    case "$var_tmp_file_attrs" in *C*) ;; *) echo 'New file in /var/tmp did not inherit +C' >&2; exit 1 ;; esac
    rm -f "$libvirt_probe" "$var_tmp_probe"
    trap - EXIT
fi
"""
    elif identifier == "storage.io-scheduler-rules":
        script = r"""
set -euo pipefail
rules=/usr/lib/udev/rules.d/60-anduinos-io-scheduler.rules
if [ ! -s "$rules" ]; then
    printf 'Missing udev I/O scheduler rules: %s\n' "$rules" >&2
    exit 1
fi
udevadm verify "$rules"
active_rules=$(grep -Ev '^[[:space:]]*(#|$)' "$rules")
printf 'io-scheduler-rules:\n%s\n' "$active_rules"
printf '%s\n' "$active_rules" | grep -Fq 'KERNEL=="nvme[0-9]*n[0-9]*"'
printf '%s\n' "$active_rules" | grep -Fq 'ATTR{queue/scheduler}="none"'
printf '%s\n' "$active_rules" | grep -Fq 'ATTR{queue/scheduler}="mq-deadline"'
printf '%s\n' "$active_rules" | grep -Fq 'ATTR{queue/scheduler}="bfq"'
modinfo bfq | grep -Eq '^alias:[[:space:]]+bfq-iosched$'
for dev in /sys/block/nvme* /sys/block/sd* /sys/block/mmcblk*; do
    [ -e "$dev/queue/scheduler" ] || continue
    name=$(basename "$dev")
    rot=$(cat "$dev/queue/rotational")
    sched=$(cat "$dev/queue/scheduler")
    printf 'block=%s rot=%s sched=%s\n' "$name" "$rot" "$sched"
    case "$name" in
        nvme*)
            if [ "$rot" = 0 ]; then
                printf '%s\n' "$sched" | grep -Fq '[none]'
            fi
            ;;
        sd*)
            if [ "$rot" = 0 ]; then
                printf '%s\n' "$sched" | grep -Fq '[mq-deadline]'
            elif [ "$rot" = 1 ]; then
                printf '%s\n' "$sched" | grep -Fq '[bfq]'
            fi
            ;;
        mmcblk*)
            if [ "$rot" = 0 ]; then
                printf '%s\n' "$sched" | grep -Fq '[mq-deadline]'
            fi
            ;;
    esac
done
"""
    elif identifier == "hardware.controller-udev-rules":
        script = r"""
set -euo pipefail
pkg_status=$(dpkg-query -W -f='${db:Status-Abbrev}' steam-devices)
printf 'steam-devices=%s\n' "$pkg_status"
printf '%s\n' "$pkg_status" | grep -Eq '^(ii|hi) '
input_rules=/usr/lib/udev/rules.d/60-steam-input.rules
vr_rules=/usr/lib/udev/rules.d/60-steam-vr.rules
for rules in "$input_rules" "$vr_rules"; do
    if [ ! -s "$rules" ]; then
        printf 'Missing controller udev rules: %s\n' "$rules" >&2
        exit 1
    fi
done
udevadm verify "$input_rules" "$vr_rules"
grep -Fq 'KERNEL=="uinput"' "$input_rules"
grep -Fq 'TAG+="uaccess"' "$input_rules"
grep -Fq 'OPTIONS+="static_node=uinput"' "$input_rules"
grep -Fq '057e' "$input_rules"
grep -Fq '0ce6' "$input_rules"
if modinfo uinput >/dev/null 2>&1 || [ -e /dev/uinput ]; then
    test -c /dev/uinput
fi
"""
    elif identifier == "desktop.control-panel-gaming":
        script = f"expected_user={shlex.quote(username)}\n" + r"""
set -euo pipefail
helper=/usr/libexec/anduinos-control-panel/gaming-helper
polkit=/usr/share/polkit-1/actions/com.anduinos.ControlPanel.policy
test -x "$helper"
grep -Fq 'id="com.anduinos.ControlPanel.manage-gaming"' "$polkit"
grep -Fq '<annotate key="org.freedesktop.policykit.exec.path">/usr/libexec/anduinos-control-panel/gaming-helper</annotate>' "$polkit"
codename=$(. /etc/os-release && printf '%s' "${VERSION_CODENAME:-}")
expect_gamemode=1
if [ "$codename" = resolute ] || [ "$codename" = noble ]; then
    expect_gamemode=0
fi
EXPECTED_USER="$expected_user" EXPECT_GAMEMODE="$expect_gamemode" python3 - <<'PY'
import grp, os, pwd
from anduinos_control_panel.gaming import inspect_gaming
from anduinos_control_panel.topics import get_topic
topic = get_topic("compatibility.gaming")
assert topic is not None and topic.handler == "gaming", topic
state = inspect_gaming()
expect_gamemode = os.environ["EXPECT_GAMEMODE"] == "1"
assert state.controller_rules_installed is True, state
assert state.gamemode_installed is expect_gamemode, (expect_gamemode, state)
assert state.split_lock_override_disabled is False, state
if expect_gamemode:
    gm_group = grp.getgrnam("gamemode")
    expected_user = os.environ["EXPECTED_USER"]
    pw = pwd.getpwnam(expected_user)
    assert 1000 <= pw.pw_uid <= 60000, pw
    assert expected_user in gm_group.gr_mem, (expected_user, gm_group.gr_mem)
print(
    f"gaming-contract=ok codename={os.environ.get('EXPECT_GAMEMODE')} "
    f"arch={state.arch} gamemode={state.gamemode_installed} ntsync={state.ntsync_available} "
    f"split_lock_supported={state.split_lock_supported} readiness_issue={state.readiness_issue}"
)
PY
if [ "$expect_gamemode" = 1 ]; then
    test -z "$(dpkg --print-foreign-architectures || true)"
    ! dpkg-query -W -f='${Package}:${Architecture}\n' '*:i386' 2>/dev/null | grep -q ':i386$'
fi
if [ -f /proc/sys/kernel/split_lock_mitigate ]; then
    dropin=/etc/sysctl.d/80-anduinos-gaming.conf
    test ! -e "$dropin"
    "$helper" set-split-lock off
    test -s "$dropin"
    test "$(stat -c '%a' "$dropin")" = 644
    test "$(sysctl -n kernel.split_lock_mitigate)" = 0
    "$helper" set-split-lock on
    test ! -e "$dropin"
    test "$(sysctl -n kernel.split_lock_mitigate)" = 1
    printf 'split-lock-roundtrip=ok\n'
fi
"""
    elif identifier == "desktop.driver-center-nvidia":
        quoted_username = shlex.quote(username)
        script = f"""
set -euo pipefail
dpkg-query -W -f='${{db:Status-Abbrev}} ${{Package}} ${{Version}}\\n' anduinos-driver-center | grep -Eq '^(ii|hi) '
helper=/usr/libexec/anduinos-driver-center/driver-helper
polkit=/usr/share/polkit-1/actions/com.anduinos.DriverCenter.policy
test -x "$helper"
test -s "$polkit"
grep -Fq 'id="com.anduinos.DriverCenter.manage-drivers"' "$polkit"
grep -Fq '<annotate key="org.freedesktop.policykit.exec.path">/usr/libexec/anduinos-driver-center/driver-helper</annotate>' "$polkit"

set +e
unpriv_out=$(runuser -u {quoted_username} -- "$helper" install xserver-xorg-video-nouveau 2>&1)
unpriv_rc=$?
set -e
test "$unpriv_rc" -eq 77

set +e
bad_pkg_out=$("$helper" install nonexistent-driver-package 2>&1)
bad_pkg_rc=$?
set -e
test "$bad_pkg_rc" -ne 0
printf '%s\\n' "$bad_pkg_out" | grep -Fq 'not offered by ubuntu-drivers'

python3 - <<'PY'
import importlib.machinery
import importlib.util
from types import SimpleNamespace
import apt
import apt_pkg

assert hasattr(apt_pkg, "SELSTATE_HOLD")
helper_path = "/usr/libexec/anduinos-driver-center/driver-helper"
loader = importlib.machinery.SourceFileLoader("anduinos_driver_helper", helper_path)
spec = importlib.util.spec_from_loader(loader.name, loader)
assert spec is not None
helper_mod = importlib.util.module_from_spec(spec)
loader.exec_module(helper_mod)

assert helper_mod.OPEN_SOURCE_NVIDIA_PACKAGE == "xserver-xorg-video-nouveau"
sample = [
    "nvidia-driver-595-open",
    "nvidia-dkms-595-open",
    "nvidia-kernel-common-595",
    "nvidia-kernel-source-595-open",
    "nvidia-utils-595",
    "nvidia-compute-utils-595",
    "nvidia-firmware-595",
    "nvidia-headless-no-dkms-595-server",
    "xserver-xorg-video-nvidia-595-server",
    "linux-modules-nvidia-595-open-generic-hwe-26.04",
    "libnvidia-gl-595:amd64",
    "libnvidia-compute-595:amd64",
    "libnvidia-egl-wayland1:amd64",
    "libnvidia-egl-gbm1:amd64",
    "nvidia-prime",
    "nvidia-settings",
    "nvidia-container-toolkit",
    "nvidia-container-toolkit-base",
    "libnvidia-container1",
    "libnvidia-container-tools",
    "linux-firmware-nvidia-graphics",
    "anduinos-desktop",
    "xserver-xorg-video-nouveau",
]
selected = set(helper_mod.nvidia_driver_purge_packages(sample))
for expected in (
    "nvidia-driver-595-open",
    "nvidia-dkms-595-open",
    "nvidia-kernel-common-595",
    "nvidia-headless-no-dkms-595-server",
    "xserver-xorg-video-nvidia-595-server",
    "linux-modules-nvidia-595-open-generic-hwe-26.04",
    "libnvidia-gl-595:amd64",
    "libnvidia-egl-wayland1:amd64",
    "nvidia-prime",
    "nvidia-settings",
):
    assert expected in selected, (expected, selected)
for forbidden in (
    "nvidia-container-toolkit",
    "nvidia-container-toolkit-base",
    "libnvidia-container1",
    "libnvidia-container-tools",
    "linux-firmware-nvidia-graphics",
    "anduinos-desktop",
    "xserver-xorg-video-nouveau",
):
    assert forbidden not in selected, (forbidden, selected)

installed_nv = helper_mod.nvidia_driver_purge_packages()
helper_mod.verify_nvidia_purge_plan(installed_nv)

try:
    helper_mod.verify_nvidia_purge_plan(["base-files"])
    raise AssertionError("Essential package removal was not refused")
except RuntimeError as exc:
    assert "Unsafe package removal refused" in str(exc), str(exc)

try:
    helper_mod.verify_nvidia_purge_plan(["python3-apt"])
    raise AssertionError("Reverse-dependent package removal was not refused")
except RuntimeError as exc:
    assert "anduinos-driver-center" in str(exc), str(exc)

class _HeldCache(dict):
    broken_count = 0
    def clear(self):
        pass
    def get_changes(self):
        return []

held_item = SimpleNamespace(
    name="nvidia-kernel-common-595",
    fullname="nvidia-kernel-common-595:amd64",
    installed=True,
    essential=False,
    _pkg=SimpleNamespace(selected_state=apt_pkg.SELSTATE_HOLD, important=False),
)
try:
    helper_mod.verify_nvidia_purge_plan(
        ["nvidia-kernel-common-595"],
        cache=_HeldCache({{"nvidia-kernel-common-595": held_item}}),
    )
    raise AssertionError("Held package removal was not refused")
except RuntimeError as exc:
    assert "held package" in str(exc), str(exc)

if not installed_nv:
    helper_mod.switch_to_open_source_nvidia()

routed = []
orig_available = helper_mod.available_driver_packages
orig_apt_update = helper_mod.apt_update
orig_run = helper_mod.run
orig_switch = helper_mod.switch_to_open_source_nvidia
try:
    helper_mod.available_driver_packages = lambda: {{"xserver-xorg-video-nouveau"}}
    helper_mod.apt_update = lambda: (_ for _ in ()).throw(AssertionError("apt_update must not run for open-source switch"))
    helper_mod.run = lambda *a, **kw: (_ for _ in ()).throw(AssertionError(f"unexpected subprocess: {{a!r}}"))
    helper_mod.switch_to_open_source_nvidia = lambda: routed.append(True)
    helper_mod.install_driver("xserver-xorg-video-nouveau")
finally:
    helper_mod.available_driver_packages = orig_available
    helper_mod.apt_update = orig_apt_update
    helper_mod.run = orig_run
    helper_mod.switch_to_open_source_nvidia = orig_switch
assert routed == [True], routed

print(f"driver-helper-contract=ok installed_nvidia_count={{len(installed_nv)}}")
PY

runuser -u {quoted_username} -- python3 - <<'PY'
from dataclasses import replace
import gettext
import subprocess
from anduinos_driver_center.core import (
    DriverOption,
    GraphicsScan,
    HardwareDevice,
    enrich_graphics_diagnostics,
    parse_ubuntu_driver_devices,
    scan_system,
)
from anduinos_secureboot import DkmsState, ModuleState, SecureBootStatus

graphics, secure_boot, _xbox, _dkms, _audio, _printing = scan_system()
assert graphics.error is None, graphics.error

class _StubRunner:
    def __init__(self, responses):
        self._responses = responses
    def run(self, argv, timeout=None):
        key = tuple(argv)
        rc, out, err = self._responses.get(key, (1, "", ""))
        return subprocess.CompletedProcess(list(argv), rc, out, err)

base_device = HardwareDevice(
    identifier="/sys/devices/pci0000:00/0000:00:01.0/0000:01:00.0",
    vendor="NVIDIA Corporation",
    model="GeForce RTX Test",
    active_driver=None,
    driver_state_known=True,
    active_driver_healthy=False,
    nvidia_module_available=True,
    options=(
        DriverOption("nvidia-driver-595-open", "NVIDIA open", recommended=True, free=False, builtin=False, installed=True),
        DriverOption("xserver-xorg-video-nouveau", "Nouveau", recommended=False, free=True, builtin=True, installed=False),
    ),
)

sb_blocked = replace(
    secure_boot,
    enabled=True,
    enrolled=False,
    enrollment_pending=False,
    status=SecureBootStatus.ENABLED,
)
sb_pending = replace(sb_blocked, enrollment_pending=True)
empty_dkms = DkmsState()
untrusted_dkms = DkmsState(
    modules=("nvidia.ko.zst",),
    untrusted_modules=("nvidia.ko.zst",),
    details=(ModuleState("nvidia.ko.zst", "/lib/modules/test/updates/dkms/nvidia.ko.zst", None, False, False),),
)
prebuilt_runner = _StubRunner({{
    ("modinfo", "-F", "filename", "nvidia"): (0, "/lib/modules/test/kernel/nvidia-595-open/nvidia.ko.zst\\n", ""),
}})

res_missing = enrich_graphics_diagnostics(
    GraphicsScan(devices=(replace(base_device, nvidia_module_available=False),)),
    sb_blocked, empty_dkms, prebuilt_runner,
).devices[0]
assert res_missing.nvidia_load_issue == "module-missing", res_missing

res_pending = enrich_graphics_diagnostics(
    GraphicsScan(devices=(base_device,)),
    sb_pending, untrusted_dkms, prebuilt_runner,
).devices[0]
assert res_pending.nvidia_load_issue == "secure-boot-pending", res_pending

res_blocked = enrich_graphics_diagnostics(
    GraphicsScan(devices=(base_device,)),
    sb_blocked, untrusted_dkms, prebuilt_runner,
).devices[0]
assert res_blocked.nvidia_load_issue == "secure-boot-blocked", res_blocked

res_prebuilt = enrich_graphics_diagnostics(
    GraphicsScan(devices=(base_device,)),
    sb_blocked, empty_dkms, prebuilt_runner,
).devices[0]
assert res_prebuilt.nvidia_load_issue == "unbound-driver", res_prebuilt

ubuntu_drivers_sample = "\\n".join([
    "== /sys/devices/pci0000:00/0000:00:01.0/0000:01:00.0 ==",
    "modalias : pci:v000010DEd00002584sv00000000sd00000000bc03sc00i00",
    "vendor   : NVIDIA Corporation",
    "model    : GeForce RTX Test",
    "driver   : nvidia-driver-595-open - distro non-free recommended",
    "driver   : xserver-xorg-video-nouveau - distro free builtin",
])
post_purge_runner = _StubRunner({{
    ("lspci", "-k", "-s", "0000:01:00.0"): (0, "01:00.0 VGA compatible controller: NVIDIA\\n\\tKernel driver in use: nvidia\\n", ""),
    ("modinfo", "-F", "version", "nvidia"): (1, "", "modinfo: ERROR: Module nvidia not found."),
    ("modinfo", "-F", "filename", "nvidia"): (1, "", "modinfo: ERROR: Module nvidia not found."),
    ("dpkg-query", "-W", "-f=${{db:Status-Abbrev}}", "nvidia-driver-595-open"): (1, "", ""),
    ("dpkg-query", "-W", "-f=${{db:Status-Abbrev}}", "xserver-xorg-video-nouveau"): (1, "", ""),
}})
parsed = parse_ubuntu_driver_devices(ubuntu_drivers_sample, post_purge_runner)
assert len(parsed) == 1, parsed
post_purge = parsed[0]
assert post_purge.active_driver == "nvidia", post_purge
assert post_purge.active_driver_healthy is True, post_purge
assert post_purge.restart_required is True, post_purge
assert post_purge.active_driver_error is None, post_purge

zh_t = gettext.translation("anduinos-driver-center", "/usr/share/locale", languages=["zh_CN"])
for msgid in (
    "Switch to Open Source",
    "NVIDIA kernel module is blocked by Secure Boot",
):
    translated = zh_t.gettext(msgid)
    assert translated and translated != msgid, (msgid, translated)

print(f"driver-center-diagnostics-contract=ok live_devices={{len(graphics.devices)}}")
PY
"""
    elif identifier == "apt.unattended-upgrades-policy":
        script = r"""
set -euo pipefail
policy=/etc/apt/apt.conf.d/52anduinos-unattended-upgrades
sources=/etc/apt/sources.list.d/anduinos.sources
test -s "$policy"
test -s "$sources"
test -x /usr/bin/unattended-upgrade

python3 - <<'PY'
from pathlib import Path
import re
import runpy
from types import SimpleNamespace
from urllib.parse import urlparse
import apt_pkg

os_release = Path("/etc/os-release").read_text(encoding="utf-8")
codename = None
for key in ("UBUNTU_CODENAME", "VERSION_CODENAME"):
    m = re.search(rf"^{key}=['\"]?([^'\"\n]+)['\"]?$", os_release, re.M)
    if m:
        codename = m.group(1).strip()
        break
assert codename, "Missing codename in /etc/os-release"

sources_text = Path("/etc/apt/sources.list.d/anduinos.sources").read_text(encoding="utf-8")
uri_match = re.search(r"^URIs:\s*(\S+)", sources_text, re.M)
assert uri_match, "Missing URIs in /etc/apt/sources.list.d/anduinos.sources"
apkg_host = urlparse(uri_match.group(1)).hostname
assert apkg_host, f"Could not parse host from {uri_match.group(1)}"

mod = runpy.run_path("/usr/bin/unattended-upgrade", run_name="policy_contract")
ns = mod["substitute"].__globals__
ns["DISTRO_ID"] = "AnduinOS"
ns["DISTRO_CODENAME"] = codename
system_rules = mod["get_allowed_origins"]()

apt_pkg.config.clear("Unattended-Upgrade")
apt_pkg.read_config_file(apt_pkg.config, "/etc/apt/apt.conf.d/52anduinos-unattended-upgrades")
rules = mod["get_allowed_origins"]()
assert len(rules) == 6, f"Expected 6 unattended-upgrades rules, got {len(rules)}: {rules}"

def allowed(origin, suite, site=apkg_host, active_rules=None):
    rec = SimpleNamespace(
        origin=origin,
        archive=suite,
        site=site,
        label=origin,
        component="main",
        codename=suite,
    )
    return mod["is_allowed_origin"](rec, rules if active_rules is None else active_rules)

for active_rules in (system_rules, rules):
    assert allowed("Ubuntu", codename, "archive.ubuntu.com", active_rules)
    assert allowed("Ubuntu", codename + "-security", "security.ubuntu.com", active_rules)
    assert allowed("Ubuntu", codename + "-updates", "archive.ubuntu.com", active_rules)
    assert allowed("Ubuntu", codename + "-updates", "mirrors.ustc.edu.cn", active_rules)
    assert allowed("Ubuntu", codename + "-backports", "archive.ubuntu.com", active_rules)
    assert not allowed("Ubuntu", codename + "-proposed", "archive.ubuntu.com", active_rules)
    for suffix in ("-addon", "-webapps"):
        suite = codename + suffix
        assert allowed("Aiursoft Apkg", suite, apkg_host, active_rules)
        assert not allowed("Aiursoft Apkg", suite, "third-party.example", active_rules)
        assert not allowed("Unrelated vendor", suite, apkg_host, active_rules)

print(
    f"unattended-upgrades-policy=ok codename={codename} host={apkg_host} "
    f"policy_rules={len(rules)} system_rules={len(system_rules)}"
)
PY
"""
    elif identifier == "desktop.driver-center-fingerprint":
        quoted_username = shlex.quote(username)
        script = f"""
set -euo pipefail
for pkg in fprintd libpam-fprintd libfprint-2-2 libfprint-2-tod1 anduinos-driver-center; do
    dpkg-query -W -f='${{db:Status-Abbrev}} ${{Package}} ${{Version}}\\n' "$pkg" | grep -Eq '^(ii|hi) '
done
load_state=$(systemctl show -p LoadState --value fprintd.service)
active_state=$(systemctl show -p ActiveState --value fprintd.service)
printf 'fprintd-load=%s\\nfprintd-active=%s\\n' "$load_state" "$active_state"
test "$load_state" = loaded
test "$active_state" != failed

helper=/usr/libexec/anduinos-driver-center/driver-helper
test -x "$helper"
set +e
unpriv_out=$(runuser -u {quoted_username} -- "$helper" install-fingerprint 2>&1)
unpriv_rc=$?
set -e
test "$unpriv_rc" -eq 77

python3 - <<'PY'
from pathlib import Path
import subprocess
import tempfile
from anduinos_driver_center.fingerprint import (
    FINGERPRINT_PACKAGES,
    fingerprint_state,
    google_driver_search_url,
    linux_hardware_url,
)

# Real VM without fingerprint hardware: packages & service healthy, sidebar hidden.
live = fingerprint_state()
assert live.packages_installed, live
assert live.service_healthy, live
assert not live.detected, live

class _FakeRunner:
    def __init__(self, responses):
        self._responses = responses
    def run(self, command, timeout=10):
        return self._responses.get(tuple(command), subprocess.CompletedProcess([], 1, "", ""))

def _res(rc, out="", err=""):
    return subprocess.CompletedProcess([], rc, out, err)

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    dev = root / "1-4"
    dev.mkdir()
    (dev / "idVendor").write_text("27c6\\n")
    (dev / "idProduct").write_text("5335\\n")
    (dev / "manufacturer").write_text("Shenzhen Goodix Technology Co.,Ltd.\\n")
    (dev / "product").write_text("Goodix Fingerprint Device\\n")

    healthy_resp = {{
        ("systemctl", "show", "-p", "LoadState", "-p", "ActiveState", "--value", "fprintd.service"): _res(0, "loaded\\ninactive\\n"),
        ("busctl", "call", "net.reactivated.Fprint", "/net/reactivated/Fprint/Manager", "net.reactivated.Fprint.Manager", "GetDevices"): _res(0, "ao 0\\n"),
    }}
    for p in FINGERPRINT_PACKAGES:
        healthy_resp[("dpkg-query", "-W", "-f=${{db:Status-Abbrev}}", p)] = _res(0, "ii ")
        healthy_resp[("dpkg-query", "-W", "-f=${{Version}}", p)] = _res(0, "1.0")
    unsupported = fingerprint_state(_FakeRunner(healthy_resp), sysfs_root=root)
    assert unsupported.detected and unsupported.has_unsupported and not unsupported.has_unverified, unsupported
    assert not unsupported.needs_attention, unsupported
    assert linux_hardware_url(unsupported.unsupported_devices[0].usb_id) == "https://linux-hardware.org/?id=usb:27c6-5335"
    assert "27c6%3A5335" in google_driver_search_url(unsupported.unsupported_devices[0])

    missing_resp = {{
        ("systemctl", "show", "-p", "LoadState", "-p", "ActiveState", "--value", "fprintd.service"): _res(0, "not-found\\ninactive\\n"),
    }}
    unverified = fingerprint_state(_FakeRunner(missing_resp), sysfs_root=root)
    assert unverified.detected and unverified.has_unverified and not unverified.has_unsupported, unverified
    assert unverified.needs_attention, unverified

print("driver-center-fingerprint=passed")
PY
"""
    elif identifier == "desktop.driver-center-displays":
        script = r"""
set -euo pipefail
dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' anduinos-driver-center | grep -Eq '^(ii|hi) '

python3 - <<'PY'
import gettext
from anduinos_driver_center.displays import (
    DisplayInfo,
    DisplaysState,
    displays_state,
    parse_mutter_display_config,
)
from anduinos_driver_center.displays_ui import (
    displays_navigation_summary,
    displays_navigation_tone,
    displays_overview_description,
)

# Calling displays_state() outside a desktop session must fail gracefully.
live = displays_state()
assert isinstance(live, DisplaysState), live

# Verify Mutter DisplayConfig parsing and the >= 75 Hz refresh-rate policy.
raw_warn = (
    1,
    [(
        ("DP-1", "PHL", "27M2N6500P", "0000"),
        [
            ("2560x1440@280.001", 2560, 1440, 280.001, 1.0, [1.0], {}),
            ("2560x1440@120.000", 2560, 1440, 120.0, 1.0, [1.0], {}),
            ("2560x1440@59.950", 2560, 1440, 59.95, 1.0, [1.0], {"is-current": True}),
        ],
        {
            "is-builtin": False,
            "display-name": 'Philips 27"',
            "min-refresh-rate": 48,
            "color-mode": 0,
            "supported-color-modes": [0, 2, 1],
        },
    )],
    [(0, 0, 1.0, 0, True, [("DP-1", "PHL", "27M2N6500P", "0000")], {})],
    {"layout-mode": 1},
)
warn_state = parse_mutter_display_config(raw_warn)
assert warn_state.available and warn_state.has_refresh_rate_warning, warn_state
d = warn_state.displays[0]
assert d.product == "27M2N6500P" and d.is_primary, d
assert d.vrr_supported and d.min_refresh_hz == 48 and d.hdr_supported and not d.hdr_enabled, d
assert displays_navigation_tone(warn_state) == "warning"
assert "60 Hz" in displays_navigation_summary(warn_state) and "280 Hz" in displays_navigation_summary(warn_state)
assert "Philips" in displays_overview_description(warn_state)

# 120 Hz on a 280 Hz monitor clears the warning; 60 Hz native monitor never warns.
ok_120 = DisplayInfo("DP-1", "Philips 27\"", 2560, 1440, 120.0, 280.0)
ok_60 = DisplayInfo("HDMI-1", "Office 60Hz", 1920, 1080, 60.0, 60.0)
warn_75 = DisplayInfo("HDMI-1", "Panel 75Hz", 1920, 1080, 60.0, 75.0)
ok_75 = DisplayInfo("HDMI-1", "Panel 75Hz", 1920, 1080, 75.0, 75.0)
assert not ok_120.refresh_rate_warning and not ok_60.refresh_rate_warning
assert warn_75.refresh_rate_warning and not ok_75.refresh_rate_warning
assert displays_navigation_tone(DisplaysState(displays=(ok_120, ok_60), available=True)) is None

# Verify compiled zh_CN localization is installed on the target image.
zh = gettext.translation("anduinos-driver-center", "/usr/share/locale", languages=["zh_CN"])
assert zh.gettext("Displays") == "显示器", zh.gettext("Displays")
assert zh.gettext("Refresh rate may be set too low") == "刷新率可能设置过低"

print("driver-center-displays=passed")
PY
"""
    elif identifier == "desktop.driver-center-software-rendering":
        script = r"""
set -euo pipefail
dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' anduinos-driver-center | grep -Eq '^(ii|hi) '

python3 - <<'PY'
import gettext
import subprocess
from anduinos_driver_center.core import (
    SoftwareRenderingState,
    detect_software_rendering,
    is_llvmpipe_renderer,
    parse_gl_renderer,
)

# 1. Live VM exemption: inside QEMU/KVM, systemd-detect-virt succeeds and
#    detect_software_rendering() must skip without false-positive warning.
virt = subprocess.run(["systemd-detect-virt"], capture_output=True, text=True, check=False)
live = detect_software_rendering()
assert isinstance(live, SoftwareRenderingState), live
if virt.returncode == 0:
    assert live.virtualized is True and live.active is False, (virt.stdout, live)
    assert bool(live.virtualization), live

# 2. Deterministic precision matrix via injectable Runner.
class _FakeRunner:
    def __init__(self, responses):
        self._responses = responses

    def run(self, argv, timeout=None):
        key = tuple(argv)
        if key in self._responses:
            rc, out = self._responses[key]
        else:
            rc, out = (127, "")
        return subprocess.CompletedProcess(argv, rc, out, "")

# Bare metal + llvmpipe via glxinfo -> active warning.
bare_llvmpipe = detect_software_rendering(_FakeRunner({
    ("systemd-detect-virt",): (1, "none\n"),
    ("glxinfo", "-B"): (0, "OpenGL renderer string: llvmpipe (LLVM 19.1.7, 256 bits)\n"),
}))
assert bare_llvmpipe.active is True and bare_llvmpipe.virtualized is False, bare_llvmpipe
assert bare_llvmpipe.renderer and is_llvmpipe_renderer(bare_llvmpipe.renderer), bare_llvmpipe

# Bare metal + real GPU -> no warning.
bare_gpu = detect_software_rendering(_FakeRunner({
    ("systemd-detect-virt",): (1, "none\n"),
    ("glxinfo", "-B"): (0, "OpenGL renderer string: NVIDIA GeForce RTX 4090/PCIe/SSE2\n"),
}))
assert bare_gpu.active is False and bare_gpu.virtualized is False, bare_gpu
assert parse_gl_renderer("OpenGL renderer string: Mesa Intel(R) Graphics\n") == "Mesa Intel(R) Graphics"

# Bare metal + glxinfo missing + eglinfo llvmpipe fallback -> active warning.
bare_egl = detect_software_rendering(_FakeRunner({
    ("systemd-detect-virt",): (1, "none\n"),
    ("eglinfo", "-B"): (0, "OpenGL renderer string: llvmpipe (LLVM 19.1.7, 128 bits)\n"),
}))
assert bare_egl.active is True and bare_egl.virtualized is False, bare_egl

# Container / VM -> exempt (active=False, virtualized=True).
container = detect_software_rendering(_FakeRunner({
    ("systemd-detect-virt",): (0, "docker\n"),
    ("glxinfo", "-B"): (0, "OpenGL renderer string: llvmpipe (LLVM 19.1.7, 256 bits)\n"),
}))
assert container.active is False and container.virtualized is True and container.virtualization == "docker", container

# Unknown virtualization probe -> fail-closed (no false warning).
unknown = detect_software_rendering(_FakeRunner({
    ("systemd-detect-virt",): (2, "\n"),
    ("glxinfo", "-B"): (0, "OpenGL renderer string: llvmpipe (LLVM 19.1.7, 256 bits)\n"),
}))
assert unknown.active is False and unknown.virtualized is False, unknown

# 3. Verify compiled zh_CN localization is installed on the target image.
zh = gettext.translation("anduinos-driver-center", "/usr/share/locale", languages=["zh_CN"])
for msgid in ("Software rendering", "Graphics acceleration unavailable"):
    translated = zh.gettext(msgid)
    assert translated and translated != msgid, (msgid, translated)

print(
    f"driver-center-software-rendering=passed live_virtualized={live.virtualized} "
    f"live_virt={live.virtualization or 'none'} live_active={live.active}"
)
PY
"""
    elif identifier == "desktop.app-center-search-provider":
        script = r"""
set -euo pipefail
if dpkg-query -W -f='${db:Status-Abbrev}\n' anduinos-app-center 2>/dev/null | grep -Eq '^(ii|hi)$'; then
    dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' anduinos-app-center
    exe=/usr/libexec/anduinos-app-center/search-provider
    dbus_svc=/usr/share/dbus-1/services/com.anduinos.AppCenter.SearchProvider.service
    provider_ini=/usr/share/gnome-shell/search-providers/com.anduinos.AppCenter.search-provider.ini
    test -x "$exe"
    test -s "$dbus_svc"
    test -s "$provider_ini"
    grep -Fxq 'DesktopId=com.anduinos.AppCenter.desktop' "$provider_ini"
    grep -Fxq 'BusName=com.anduinos.AppCenter.SearchProvider' "$provider_ini"
    grep -Fxq 'ObjectPath=/com/anduinos/AppCenter/SearchProvider' "$provider_ini"
    grep -Fxq 'Version=2' "$provider_ini"
    grep -Fxq 'DefaultDisabled=false' "$provider_ini"
    grep -Fq 'Name=com.anduinos.AppCenter.SearchProvider' "$dbus_svc"
    grep -Fq "Exec=$exe" "$dbus_svc"

    python3 - <<'PY'
import gzip
import platform
import subprocess
import sys
import tempfile
from pathlib import Path
from anduinos_app_center.flatpak_env import FlatpakEnvironment
from anduinos_app_center.search_provider import (
    BUS_NAME,
    OBJECT_PATH,
    AppCenterSearchProvider,
)

# Zero-GTK guarantee: importing SearchProvider2 must not pull in GTK4/Adwaita.
assert "gi.repository.Gtk" not in sys.modules, "search_provider must stay zero-GTK"
assert "gi.repository.Adw" not in sys.modules, "search_provider must stay zero-Adwaita"
assert BUS_NAME == "com.anduinos.AppCenter.SearchProvider"
assert OBJECT_PATH == "/com/anduinos/AppCenter/SearchProvider"

# Offline FTS5 SearchProvider2 contract: searching 'boxes' hits 'GNOME Boxes',
# installed apps and native Firefox are excluded.
sample_xml = '''<?xml version="1.0" encoding="UTF-8"?>
<components version="0.14" origin="flathub">
  <component type="desktop-application">
    <id>org.gnome.Boxes</id>
    <name>GNOME Boxes</name>
    <summary>Virtualization made simple</summary>
    <keywords><keyword>boxes</keyword><keyword>vm</keyword></keywords>
  </component>
  <component type="desktop-application">
    <id>org.mozilla.firefox</id>
    <name>Firefox</name>
    <summary>Web Browser</summary>
  </component>
</components>
'''
arch = "aarch64" if platform.machine() == "aarch64" else "x86_64"
with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    sys_root = root / "sys-flatpak"
    usr_root = root / "usr-flatpak"
    active_dir = sys_root / "appstream" / "flathub" / arch / "active"
    active_dir.mkdir(parents=True, exist_ok=True)
    with gzip.open(active_dir / "appstream.xml.gz", "wb") as gz:
        gz.write(sample_xml.encode("utf-8"))
    env = FlatpakEnvironment(
        system_root=sys_root,
        user_root=usr_root,
        runner=lambda cmd, _t: subprocess.CompletedProcess(cmd, 1, "", "offline"),
    )
    provider = AppCenterSearchProvider(
        lambda: None,
        flatpak_env=env,
        cache_root=root / "cache",
        locale_tag="en_US",
        installed_ids_fn=set,
        spawn_fn=lambda argv, ts: None,
    )
    ids = provider.search_result_ids(["boxes"])
    assert ids and ids[0] == "org.gnome.Boxes", ids
    metas = provider.result_metas(["org.gnome.Boxes"])
    assert len(metas) == 1 and metas[0]["name"].unpack() == "GNOME Boxes", metas
    assert provider.search_result_ids(["firefox"]) == []

print("app-center-search-provider=passed backend=anduinos-app-center")
PY
else
    # Transition compatibility for 2.0/2.1 images still shipping gnome-software by default.
    dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' gnome-software | grep -Eq '^(ii|hi) '
    gs_ini=/usr/share/gnome-shell/search-providers/org.gnome.Software-search-provider.ini
    test -s "$gs_ini"
    grep -Fxq 'DesktopId=org.gnome.Software.desktop' "$gs_ini"
    printf 'app-center-search-provider=passed backend=gnome-software transition-compat=yes\n'
fi
"""
    elif identifier == "desktop.swapcontrol-memory-protection":
        script = r"""
set -euo pipefail
for pkg in anduinos-swapcontrol-gtk anduinos-uresourced systemd-oomd; do
    dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' "$pkg" | grep -Eq '^(ii|hi) '
done

helper=/usr/lib/anduinos-swapcontrol/helper
polkit=/usr/share/polkit-1/actions/com.anduinos.swapcontrol.policy
uresourced_helper=/usr/lib/anduinos-uresourced/helper
test -x "$helper"
test -s "$polkit"
test -x "$uresourced_helper"

grep -Fq 'id="com.anduinos.swapcontrol.manage-memory"' "$polkit"
grep -Fq '<annotate key="org.freedesktop.policykit.exec.path">/usr/lib/anduinos-swapcontrol/helper</annotate>' "$polkit"
grep -Fq 'install-memory-protection)' "$helper"
grep -Fq '/usr/bin/apt-get update' "$helper"
grep -Fq '/usr/bin/apt-get install -y anduinos-uresourced' "$helper"

set +e
"$helper" install-memory-protection extra-unexpected-arg >/dev/null 2>&1
extra_rc=$?
set -e
test "$extra_rc" -eq 2

systemctl is-active --quiet uresourced.service

python3 - <<'PY'
import gettext
import json
import subprocess

raw = subprocess.check_output(["/usr/lib/anduinos-uresourced/helper", "status"], text=True)
data = json.loads(raw)
assert data["values"]["enabled"] is True, data
assert data["system_active"] is True, data

zh_t = gettext.translation("swapcontrol-gtk", "/usr/share/locale", languages=["zh_CN"])
for msgid in (
    "Install Memory Protection",
    "Memory Protection is not installed",
    "Installing Memory Protection…",
):
    translated = zh_t.gettext(msgid)
    assert translated and translated != msgid, (msgid, translated)

print("swapcontrol-memory-protection-contract=ok")
PY
"""
    elif identifier == "boot.plymouth-theme-selection":
        script = r"""
set -euo pipefail
plymouth_theme=$(readlink -f /etc/alternatives/default.plymouth)
printf 'plymouth-theme=%s\n' "$plymouth_theme"
test "$plymouth_theme" = /usr/share/plymouth/themes/anduinos/anduinos.plymouth
test -s /usr/share/plymouth/themes/anduinos/watermark.png
"""
    elif identifier == "boot.grub-policy":
        script = r"""
set -euo pipefail
dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' anduinos-grub | grep '^ii '
policy_mod=/usr/lib/python3/dist-packages/anduinos_boot_policy.py
helper=/usr/libexec/anduinos-control-panel/boot-settings-helper
polkit=/usr/share/polkit-1/actions/com.anduinos.ControlPanel.policy
grub_cfg=/boot/grub/grub.cfg
cp_cfg=/etc/default/grub.d/99-anduinos-control-panel.cfg

test -s "$policy_mod"
test -x "$helper"
test -s "$polkit"
grep -Fq 'id="com.anduinos.ControlPanel.manage-boot-settings"' "$polkit"
grep -Fq '<annotate key="org.freedesktop.policykit.exec.path">/usr/libexec/anduinos-control-panel/boot-settings-helper</annotate>' "$polkit"

grep -Eq '^[[:space:]]*ANDUINOS_BOOT_TIMEOUT_POLICY=automatic([[:space:]]|$)' /etc/default/grub
test ! -e "$cp_cfg"

test -f "$grub_cfg"
test ! -L "$grub_cfg"
test "$(stat -c '%a' "$grub_cfg")" = 600
grub-script-check "$grub_cfg"
grep -Fq '### BEGIN ANDUINOS_BOOT_POLICY ###' "$grub_cfg"
grep -Fq '### END ANDUINOS_BOOT_POLICY ###' "$grub_cfg"

cleanup() {
    if [ -e "$cp_cfg" ]; then
        rm -f "$cp_cfg"
        ANDUINOS_OS_PROBER_CACHE_ONLY=1 /usr/sbin/update-grub >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

python3 - <<'PY'
import json
import os
from pathlib import Path
import stat
import subprocess

grub_cfg = Path("/boot/grub/grub.cfg")
cp_cfg = Path("/etc/default/grub.d/99-anduinos-control-panel.cfg")
helper = "/usr/libexec/anduinos-control-panel/boot-settings-helper"

def run(*argv: str, env: dict[str, str] | None = None) -> str:
    res = subprocess.run(
        list(argv),
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        timeout=120,
    )
    if res.returncode != 0:
        raise AssertionError(
            f"Command {argv!r} failed ({res.returncode}):\n"
            f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
        )
    return res.stdout

def inspect() -> dict:
    return json.loads(
        run("python3", "-m", "anduinos_boot_policy", "inspect", "--no-logind")
    )

def check_grub_cfg_mode() -> None:
    st = os.lstat(grub_cfg)
    assert stat.S_ISREG(st.st_mode), f"{grub_cfg} is not a regular file"
    mode = stat.S_IMODE(st.st_mode)
    assert mode == 0o600, f"{grub_cfg} mode is {oct(mode)}, expected 0o600"

fs_set = set(run("/usr/sbin/grub-probe", "--target=fs", "/boot/grub").split())
abs_set = set(run("/usr/sbin/grub-probe", "--target=abstraction", "/boot/grub").split())
readonly_storage = bool(
    (fs_set & {"btrfs", "cpiofs", "newc", "odc", "romfs", "squash4", "tarfs", "zfs"})
    or (abs_set & {"cryptodisk", "diskfilter", "lvm"})
)
has_foreign_installer_script = any(
    (Path("/etc/grub.d") / name).is_file()
    and "menuentry " in (Path("/etc/grub.d") / name).read_text(encoding="utf-8", errors="replace")
    for name in ("42_anduinos_windows", "43_anduinos_linux")
)

initial = inspect()
assert initial["grub_cfg_status"] == "synced", initial
assert initial["requested"]["mode"] == "automatic", initial
assert initial["external_timeout_sections"] == [], initial

caps = initial["capabilities"]
eff = initial["effective"]
assert eff["externally_managed"] is False, initial
assert eff["legacy_pending_confirmation"] is False, initial
assert eff["failure_timeout"] == 30, initial

cfg_text = grub_cfg.read_text(encoding="utf-8", errors="replace")
if readonly_storage:
    assert caps["persistent_environment"] == "unavailable", (fs_set, abs_set, caps)
    assert caps["boot_failure_detection"] == "unavailable", (fs_set, abs_set, caps)
    assert initial["boot_state"] == "unknown", initial
    assert "save_env recordfail" not in cfg_text, (
        "Read-only /boot/grub must not emit save_env recordfail"
    )
else:
    assert caps["persistent_environment"] == "available", (fs_set, abs_set, caps)
    assert caps["boot_failure_detection"] == "available", (fs_set, abs_set, caps)
    assert initial["boot_state"] == "healthy", initial

if has_foreign_installer_script:
    assert eff["multiple_operating_systems"] is True, initial
expected_multi = eff["multiple_operating_systems"]
expected_auto_timeout = 10 if expected_multi else 3
expected_auto_visibility = "visible" if (expected_multi or readonly_storage) else "hidden"
assert eff["normal_timeout"] == expected_auto_timeout, initial
assert eff["predicted_timeout"] == expected_auto_timeout, initial
assert eff["menu_visibility"] == expected_auto_visibility, initial

listed = json.loads(run(helper, "list-systems"))
assert listed["inspection"]["policy_engine_installed"] is True, listed
assert listed["inspection"]["grub_cfg_status"] == "synced", listed
assert len(listed["entries"]) >= 1, listed

run(helper, "set-settings", "0", "automatic")
check_grub_cfg_mode()
run("grub-script-check", str(grub_cfg))
cp_text = cp_cfg.read_text(encoding="utf-8")
assert "ANDUINOS_BOOT_TIMEOUT_POLICY=explicit\n" in cp_text, cp_text
assert "GRUB_TIMEOUT=0\n" in cp_text, cp_text
assert "GRUB_RECORDFAIL_TIMEOUT=0" not in cp_text, cp_text

explicit = inspect()
assert explicit["grub_cfg_status"] == "synced", explicit
assert explicit["requested"]["mode"] == "explicit", explicit
assert explicit["effective"]["multiple_operating_systems"] is expected_multi, explicit
assert explicit["effective"]["normal_timeout"] == 0, explicit
assert explicit["effective"]["normal_style"] == "menu", explicit
assert explicit["effective"]["predicted_timeout"] == 0, explicit
assert explicit["effective"]["menu_visibility"] == "hidden", explicit
assert explicit["effective"]["failure_timeout"] == 30, explicit
assert explicit["effective"]["externally_managed"] is False, explicit

cp_cfg.unlink()
cache_env = {**os.environ, "ANDUINOS_OS_PROBER_CACHE_ONLY": "1"}
run("/usr/sbin/update-grub", env=cache_env)
check_grub_cfg_mode()
run("grub-script-check", str(grub_cfg))

restored = inspect()
assert restored["grub_cfg_status"] == "synced", restored
assert restored["requested"]["mode"] == "automatic", restored
assert restored["effective"]["multiple_operating_systems"] is expected_multi, restored
assert restored["effective"]["normal_timeout"] == expected_auto_timeout, restored
assert restored["effective"]["predicted_timeout"] == expected_auto_timeout, restored
assert restored["effective"]["menu_visibility"] == expected_auto_visibility, restored
assert restored["effective"]["failure_timeout"] == 30, restored

print(
    f"boot-policy=ok fs={sorted(fs_set)} abs={sorted(abs_set)} "
    f"multi_os={expected_multi} auto={expected_auto_timeout}s/{expected_auto_visibility} "
    f"explicit_0s=0s/menu(hidden) mode=600"
)
PY
"""
    else:
        raise ValueError(f"Unknown release contract: {identifier}")
    filename = identifier.replace(".", "-") + ".txt"
    _record(console, script, evidence / filename)


def _assert_secure_boot(
    console: SerialConsole,
    scenario: Scenario,
    evidence: Path,
) -> None:
    if scenario.firmware is Firmware.BIOS:
        script = "test ! -d /sys/firmware/efi; echo 'firmware=bios'"
    elif scenario.firmware is Firmware.UEFI_UNSUPPORTED:
        script = _UNSUPPORTED_FIRMWARE_ASSERTION
    elif scenario.firmware.secure_boot:
        script = r"""
set -e
mokutil --sb-state | tee /dev/stderr | grep -qi 'SecureBoot enabled'
test -z "$(mokutil --list-new 2>/dev/null)"
certificate=/var/lib/shim-signed/mok/MOK.der
test -s "$certificate"
expected_fingerprint=$(openssl x509 -inform DER -in "$certificate" -noout -fingerprint -sha1 | cut -d= -f2 | tr -d ':' | tr '[:lower:]' '[:upper:]')
enrolled=$(mokutil --list-enrolled)
normalized_enrolled=$(printf '%s' "$enrolled" | tr -d ':' | tr '[:lower:]' '[:upper:]')
printf '%s' "$normalized_enrolled" | grep -Fq "$expected_fingerprint"
printf '%s\n' "$enrolled"
if command -v dkms >/dev/null && [ -d /var/lib/dkms ]; then
    dkms_state=$(dkms status)
    printf '%s\n' "$dkms_state"
    if [ -n "$dkms_state" ] && printf '%s\n' "$dkms_state" | grep -Evq ':[[:space:]]+installed([[:space:]]|$)'; then
        echo 'DKMS contains a module that is not fully installed' >&2
        exit 1
    fi
fi
certificate_serial=$(openssl x509 -inform DER -in "$certificate" -noout -serial | cut -d= -f2 | tr '[:lower:]' '[:upper:]')
while IFS= read -r module; do
    test -n "$module" || continue
    module_serial=$(modinfo -F sig_key "$module" | tr -d ': ' | tr '[:lower:]' '[:upper:]')
    test "$module_serial" = "$certificate_serial"
    printf 'verified-module=%s\n' "$module"
done < <(find /lib/modules -path '*/updates/dkms/*.ko*' -type f -print)
"""
    else:
        script = r"""
set -e
mokutil --sb-state | tee /dev/stderr | grep -qi 'SecureBoot disabled'
test -z "$(mokutil --list-new 2>/dev/null)"
printf 'mok-enrollment=not-pending\n'
"""
    _record(console, script, evidence / "installed-secure-boot.txt")


def _assert_ssh_units(
    console: SerialConsole,
    policy: SshPolicy,
    evidence: Path,
) -> None:
    if policy is SshPolicy.ENABLED:
        expected = r"""
systemctl is-enabled ssh.socket | grep -qx enabled
systemctl is-active ssh.socket | grep -qx active
ss -H -ltn 'sport = :22' | grep -q .
sshd -T | grep -iqx 'passwordauthentication yes'
sshd -T | grep -iqx 'permitrootlogin no'
"""
    else:
        expected = r"""
! systemctl is-enabled ssh.service 2>/dev/null | grep -qx enabled
! systemctl is-enabled ssh.socket 2>/dev/null | grep -qx enabled
! ss -H -ltn 'sport = :22' | grep -q .
"""
    _record(
        console,
        "set -e\n"
        + expected
        + "sshd -T | grep -iE '^(passwordauthentication|permitrootlogin) '",
        evidence / "installed-ssh.txt",
    )


def _command_timeout(console: SerialConsole, minimum: int) -> int:
    raw = getattr(console, "timeout", None)
    configured = (
        int(raw)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool)
        else 0
    )
    return max(minimum, configured)


def _record(
    console: SerialConsole,
    script: str,
    destination: Path,
    *,
    timeout: float | None = None,
) -> None:
    result = console.run(script, check=False, timeout=timeout)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(result.stdout + "\n", encoding="utf-8")
    if result.returncode != 0:
        raise TestFailure(
            f"Guest assertion {destination.name} failed with exit "
            f"{result.returncode}:\n{result.stdout[-8000:]}"
        )

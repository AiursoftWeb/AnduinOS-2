#!/usr/bin/env bash
# Stage 1: run control and replacement on different disposable QEMU disks.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export PATH=/usr/bin:/bin:$PATH
export DEBIAN_FRONTEND=noninteractive

if [[ ${1:-} == --check ]]; then
    bash -n "$0" build.sh args.sh clean_all.sh
    grep -Fxq 'export TARGET_UBUNTU_VERSION="resolute"' args.sh
    python3 -c 'import json; assert any(c["id"] == "bios-offline-btrfs" and "amd64" in c["architectures"] for c in json.load(open("tests/cases/install.json"))["cases"])'
    echo 'Static checks passed; no ISO or VM was run.'
    exit 0
fi
[[ $# == 0 && ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]] || {
    echo 'Run this build only on a disposable GitHub-hosted runner.' >&2; exit 2;
}
[[ $(dpkg --print-architecture) == amd64 && -d /run/systemd/system ]]
sudo -n true

# Reclaim unused SDKs only on the disposable hosted VM.
sudo rm -rf /usr/local/lib/android /usr/share/dotnet /opt/ghc
sudo apt-get update
sudo apt-get install -y --no-install-recommends lsb-release locales gettext \
    python3-gi gir1.2-atspi-2.0 python3-pil qemu-system-x86 qemu-system-gui \
    qemu-system-modules-spice qemu-utils openssh-client xvfb xdotool virt-viewer dbus-daemon acl gir1.2-spiceclientglib-2.0
sudo locale-gen en_US.UTF-8
[[ $(lsb_release -cs) == resolute ]]
df -h .
if [[ -c /dev/kvm ]] && ! [[ -r /dev/kvm && -w /dev/kvm ]]; then
    sudo setfacl -m "u:$(id -un):rw" /dev/kvm
fi
if [[ -r /dev/kvm && -w /dev/kvm ]]; then
    echo 'KVM is accessible.'
else
    echo 'KVM is unavailable. The upstream QEMU harness will use slower TCG.'
fi
# Check a real QMP greeting with the same SPICE backend before assembling the ISO.
python3 - <<'PYQMP'
import os, socket, subprocess, tempfile, time
accel = "kvm" if os.access("/dev/kvm", os.R_OK | os.W_OK) else "tcg"
with tempfile.TemporaryDirectory(prefix="moa-qmp-", dir="/tmp") as tmp:
    qmp, spice = f"{tmp}/qmp.sock", f"{tmp}/spice.sock"
    cmd = ["qemu-system-x86_64", "-nodefaults", "-machine", "q35", "-accel", accel,
           "-m", "256", "-display", "none", "-S", "-qmp", f"unix:{qmp},server=on,wait=off",
           "-spice", f"unix=on,addr={spice},disable-ticketing=on",
           "-chardev", "spicevmc,id=vdagent,name=vdagent", "-device", "virtio-serial-pci",
           "-device", "virtserialport,chardev=vdagent,name=com.redhat.spice.0"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.monotonic() + 10
        while proc.poll() is None and not os.path.exists(qmp) and time.monotonic() < deadline:
            time.sleep(0.1)
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(3)
            conn.connect(qmp)
            with conn.makefile("rb") as stream:
                if b'"QMP"' not in stream.readline():
                    raise RuntimeError("QEMU did not return its QMP greeting")
        print(f"QMP/SPICE smoke check passed with {accel}")
    finally:
        if proc.poll() is None:
            proc.terminate()
        try:
            output = proc.communicate(timeout=5)[0]
        except subprocess.TimeoutExpired:
            proc.kill()
            output = proc.communicate()[0]
        if output:
            print(output, end="")
PYQMP
export TARGET_ARCH=amd64
# The signed Resolute base-files used by the control currently declares 2.0.6.
# Set ISO metadata to the same version on this disposable checkout only. The
# independent ISO/live/installed comparisons remain unchanged.
control_version=2.0.6
args_backup=$(mktemp)
cp -p args.sh "$args_backup"
restore_args() {
    cp -p "$args_backup" args.sh
    rm -f "$args_backup"
}
trap restore_args EXIT
grep -Fxq 'export TARGET_BUILD_VERSION="2.0.7"' args.sh
sed -i "s/^export TARGET_BUILD_VERSION=.*/export TARGET_BUILD_VERSION=\"$control_version\"/" args.sh
grep -Fxq "export TARGET_BUILD_VERSION=\"$control_version\"" args.sh
bash ci/prepare-pair.sh
# The approved emblem overlay, pinned to the reviewed commit, is added to both
# test images so the review run shows it where the system uses it.
git fetch --no-tags --depth=1 https://github.com/mohamedalgepry/moalgebry-os.git c46b52fcc500286a03fa3883e5e14bef00bd3ebd
git archive c46b52fcc500286a03fa3883e5e14bef00bd3ebd mods/87-branding-package | tar -x
# Both variants get the same emblem overlay, so the only intended manifest
# difference between them stays the installer package.
failures=0
for variant in control replacement; do
    echo "=== $variant installer ==="
    printf '%s\n' "$variant" > mods/79-ci-installer-pair/variant
    make
    shopt -s nullglob
    isos=(dist/*-amd64.iso)
    [[ ${#isos[@]} == 1 && -s ${isos[0]} ]]
    sha256sum "${isos[0]}"
    mkdir -p test-results
    git show HEAD:tests/assertions/guest/ui/installer.py > tests/assertions/guest/ui/installer.py
    git show HEAD:tests/assertions/install.py > tests/assertions/install.py
    python3 ci/about-diagnostics.py
    python3 ci/declare-community-edition.py
    python3 ci/disk-diagnostics.py
    python3 ci/match-control-driver.py "$variant" image/LiveOS/filesystem.manifest tests/assertions/guest/ui/installer.py
    capture_env=()
    if [[ $variant == replacement ]]; then
        # Screenshot hooks exist only in this disposable checkout.
        python3 ci/add-screenshots.py
        python3 ci/desktop-capture.py
        capture_env=(CI_DESKTOP_CAPTURE=1)
    fi
    make clean
    if env "${capture_env[@]}" python3 tests/run.py --iso "${isos[0]}" --arch amd64 \
        --case bios-offline-btrfs --no-tui --artifacts "test-results/installer-$variant" 2>&1 | tee "test-results/$variant.log"; then
        echo "$variant full acceptance passed"
    else
        failures=$((failures + 1))
        python3 ci/installer-diagnostics.py "test-results/installer-$variant"
        while IFS= read -r -d '' log; do
            printf '\n--- %s ---\n' "$log"
            tail -n 40 "$log"
        done < <(find "test-results/installer-$variant" -name 'qemu-*.log' -print0)
    fi
    python3 tests/run.py clean-disks --root test-results
    rm -- "${isos[0]}"
done
# Collect only the PNG captures the review needs; the workflow uploads nothing
# else.
mkdir -p test-screenshots
capture_root=test-results/installer-replacement/bios-offline-btrfs
if [[ -d $capture_root ]]; then
    for path in "$capture_root"/ci-screen-*.png "$capture_root"/ci-desktop-*.png \
                "$capture_root"/live-desktop.png "$capture_root"/installer-complete.png \
                "$capture_root"/installed-desktop.png; do
        [[ -f $path && ! -L $path ]] || continue
        cp -- "$path" test-screenshots/
    done
fi
printf 'screenshots collected: %s\n' "$(find test-screenshots -name '*.png' | wc -l)"
[[ $failures == 0 ]]

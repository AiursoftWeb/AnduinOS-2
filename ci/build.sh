#!/usr/bin/env bash
# Stage 1 control run: build the unchanged upstream installer and install to a
# disposable QEMU disk. This does not qualify the replacement package.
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
sudo apt-get install -y --no-install-recommends lsb-release locales \
    python3-gi gir1.2-atspi-2.0 python3-pil qemu-system-x86 qemu-system-gui \
    qemu-utils openssh-client xvfb xdotool virt-viewer dbus-daemon acl gir1.2-spiceclientglib-2.0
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
export TARGET_ARCH=amd64
make
shopt -s nullglob
isos=(dist/*-amd64.iso)
[[ ${#isos[@]} == 1 && -s ${isos[0]} ]]
sha256sum "${isos[0]}"
# Free build space before creating guest disks; leave the ISO in dist/.
make clean
mkdir -p test-results
trap 'python3 tests/run.py clean-disks --root test-results || true' EXIT
python3 tests/run.py --iso "${isos[0]}" --arch amd64 \
    --case bios-offline-btrfs --no-tui --artifacts test-results/installer-control 2>&1 | tee test-results/installer-control.log

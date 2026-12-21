#!/usr/bin/env bash
# Build a read-only compressed real Windows 10 golden qcow2 image + matching OVMF_VARS.fd
# for fast CoW dual-boot E2E testing. Not wired into `make test`.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT_DIR="${1:-/home/cici/real-windows-e2e-harness}"
WIN_ISO="${2:-$OUT_DIR/win10-eval.iso}"
DISK_SIZE="${DISK_SIZE:-120G}"
OVMF_CODE="${OVMF_CODE:-/usr/share/OVMF/OVMF_CODE_4M.fd}"
OVMF_VARS_SRC="${OVMF_VARS_SRC:-/usr/share/OVMF/OVMF_VARS_4M.fd}"

mkdir -p "$OUT_DIR/unattend"
cp "$SCRIPT_DIR/autounattend.xml" "$OUT_DIR/unattend/autounattend.xml"
genisoimage -o "$OUT_DIR/unattend.iso" -J -r -V UNATTEND "$OUT_DIR/unattend" 2>/dev/null \
  || mkisofs -o "$OUT_DIR/unattend.iso" -J -r -V UNATTEND "$OUT_DIR/unattend"

if [ ! -f "$WIN_ISO" ]; then
  echo "[ERROR] Windows ISO not found: $WIN_ISO" >&2
  echo "Download Windows 10 Enterprise 22H2 Eval ISO first, e.g.:" >&2
  echo "  aria2c -x 16 -s 16 -d $OUT_DIR -o win10-eval.iso 'https://go.microsoft.com/fwlink/p/?LinkID=2208844'" >&2
  exit 1
fi

RAW_QCOW="$OUT_DIR/win10-build.qcow2"
GOLDEN_QCOW="$OUT_DIR/win10-golden.qcow2"
GOLDEN_VARS="$OUT_DIR/OVMF_VARS-golden.fd"
QMP_SOCK="$OUT_DIR/build-qmp.sock"

rm -f "$RAW_QCOW" "$QMP_SOCK"
chmod u+w "$GOLDEN_QCOW" "$GOLDEN_VARS" 2>/dev/null || true
rm -f "$GOLDEN_QCOW" "$GOLDEN_VARS"

qemu-img create -f qcow2 "$RAW_QCOW" "$DISK_SIZE"
cp "$OVMF_VARS_SRC" "$GOLDEN_VARS"

echo "[BUILD] Starting UEFI KVM QEMU for unattended Windows 10 installation..."
qemu-system-x86_64 \
  -enable-kvm \
  -machine q35,accel=kvm \
  -cpu host,hv_relaxed,hv_spinlocks=0x1fff,hv_vapic,hv_time \
  -smp 4 \
  -m 8192 \
  -drive if=pflash,format=raw,readonly=on,file="$OVMF_CODE" \
  -drive if=pflash,format=raw,file="$GOLDEN_VARS" \
  -device ahci,id=ahci \
  -drive id=disk,file="$RAW_QCOW",if=none,format=qcow2,cache=writeback \
  -device ide-hd,drive=disk,bus=ahci.0 \
  -drive id=cd1,file="$WIN_ISO",if=none,media=cdrom,readonly=on \
  -device ide-cd,drive=cd1,bus=ahci.1,bootindex=1 \
  -drive id=cd2,file="$OUT_DIR/unattend.iso",if=none,media=cdrom,readonly=on \
  -device ide-cd,drive=cd2,bus=ahci.2 \
  -device virtio-vga,xres=1280,yres=800 \
  -device qemu-xhci -device usb-tablet -device usb-kbd \
  -netdev user,id=net0 -device e1000e,netdev=net0 \
  -vnc 127.0.0.1:45 \
  -qmp unix:"$QMP_SOCK",server,nowait \
  -display none \
  > "$OUT_DIR/build-qemu.log" 2>&1 &
QEMU_PID=$!

# Press Space/Enter during initial UEFI boot to trigger "Press any key to boot from CD..."
for _ in $(seq 1 12); do
  if [ -S "$QMP_SOCK" ]; then
    python3 "$SCRIPT_DIR/qmp.py" "$QMP_SOCK" key spc || true
    python3 "$SCRIPT_DIR/qmp.py" "$QMP_SOCK" key ret || true
  fi
  sleep 1
done

echo "[BUILD] QEMU PID=$QEMU_PID (VNC on 127.0.0.1:5945). Waiting for installation & FirstLogonCommands shutdown..."
echo "[BUILD] Note: Windows 10 22H2 OOBE may require clicking Region/Keyboard/Skip (1070,708 x3)."
wait "$QEMU_PID"

echo "[BUILD] Compressing golden image to $GOLDEN_QCOW..."
qemu-img convert -O qcow2 -c "$RAW_QCOW" "$GOLDEN_QCOW"
rm -f "$RAW_QCOW" "$QMP_SOCK"
chmod 444 "$GOLDEN_QCOW" "$GOLDEN_VARS"
ls -lh "$GOLDEN_QCOW" "$GOLDEN_VARS"
echo "[BUILD] Golden image sealed read-only."

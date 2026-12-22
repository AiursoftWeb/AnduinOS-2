#!/usr/bin/env python3
"""Standalone real-Windows + AnduinOS dual-boot E2E harness (CoW overlay).

Intentionally NOT wired into `make test`. Invoke manually when validating
installer changes against a real pre-installed Windows golden qcow2 image.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from qmp import QmpClient

DEFAULT_HARNESS_DIR = Path("/home/cici/real-windows-e2e-harness")
OVMF_CODE = Path("/usr/share/OVMF/OVMF_CODE_4M.fd")


def _wait_for_socket(sock: Path, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if sock.exists():
            return
        time.sleep(0.2)
    raise TimeoutError(f"QMP socket did not appear: {sock}")


def _wait_process_exit(proc: subprocess.Popen, timeout: float = 30.0) -> None:
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(timeout=10.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5.0)


def _launch_qemu(
    *,
    disk_qcow2: Path,
    ovmf_vars: Path,
    qmp_sock: Path,
    log_path: Path,
    iso_path: Path | None = None,
    hostshare_dir: Path | None = None,
    vnc_display: int = 44,
) -> subprocess.Popen:
    qmp_sock.unlink(missing_ok=True)
    cmd = [
        "qemu-system-x86_64",
        "-enable-kvm",
        "-machine", "q35,accel=kvm",
        "-cpu", "host,hv_relaxed,hv_spinlocks=0x1fff,hv_vapic,hv_time",
        "-smp", "4",
        "-m", "8192",
        "-drive", f"if=pflash,format=raw,readonly=on,file={OVMF_CODE}",
        "-drive", f"if=pflash,format=raw,file={ovmf_vars}",
        "-device", "ahci,id=ahci",
        "-drive", f"id=disk,file={disk_qcow2},if=none,format=qcow2,cache=writeback",
        "-device", f"ide-hd,drive=disk,bus=ahci.0,bootindex={'2' if iso_path else '1'}",
        "-device", "virtio-vga,xres=1280,yres=800",
        "-device", "qemu-xhci",
        "-device", "usb-tablet",
        "-device", "usb-kbd",
        "-netdev", "user,id=net0",
        "-device", "e1000e,netdev=net0",
        "-vnc", f"127.0.0.1:{vnc_display}",
        "-qmp", f"unix:{qmp_sock},server,nowait",
        "-display", "none",
    ]
    if iso_path is not None:
        cmd.extend([
            "-drive", f"id=cd1,file={iso_path},if=none,media=cdrom,readonly=on",
            "-device", "ide-cd,drive=cd1,bus=ahci.1,bootindex=1",
        ])
    if hostshare_dir is not None:
        cmd.extend([
            "-virtfs",
            f"local,path={hostshare_dir},mount_tag=hostshare,security_model=none,id=hostshare",
        ])

    log_file = open(log_path, "wb")
    proc = subprocess.Popen(cmd, stdout=log_file, stderr=subprocess.STDOUT)
    _wait_for_socket(qmp_sock)
    return proc


def _hot_install_debs(qmp: QmpClient, share_dir: Path, debs: list[Path]) -> None:
    copied = []
    for deb in debs:
        dst = share_dir / deb.name
        shutil.copy2(deb, dst)
        copied.append(f"/mnt/{deb.name}")

    script = share_dir / "hot-upgrade.sh"
    script.write_text(
        "#!/bin/bash\n"
        "set -euxo pipefail\n"
        "{\n"
        "  sudo pkill -f anduinos-installer || true\n"
        f"  sudo dpkg -i {' '.join(copied)}\n"
        "} > /mnt/hot-upgrade.log 2>&1\n"
        "gsettings set org.gnome.desktop.notifications show-banners false || true\n"
        "nohup anduinos-installer-beta > /mnt/installer.log 2>&1 &\n"
        "disown\n",
        encoding="utf-8",
    )
    os.chmod(script, 0o755)

    # Close bundled installer window, open terminal via Start menu, mount 9p share and install debs.
    qmp.click(1147, 48)
    time.sleep(1.0)
    qmp.click(555, 775)
    time.sleep(2.0)
    qmp.type_text("terminal")
    time.sleep(1.0)
    qmp.key("ret")
    time.sleep(3.0)
    qmp.type_text("sudo mount -t 9p -o trans=virtio hostshare /mnt && bash /mnt/hot-upgrade.sh")
    qmp.key("ret")
    time.sleep(10.0)


def run_e2e(args: argparse.Namespace) -> int:
    golden_disk = Path(args.golden_disk).resolve()
    golden_vars = Path(args.golden_vars).resolve()
    iso_path = Path(args.iso).resolve()
    debs = [Path(p).resolve() for p in (args.deb or [])]

    for required in (golden_disk, golden_vars, iso_path, *debs):
        if not required.exists():
            print(f"[ERROR] Missing required file: {required}", file=sys.stderr)
            return 2

    out_dir = Path(args.out_dir).resolve() if args.out_dir else (
        DEFAULT_HARNESS_DIR / "runs" / datetime.now().strftime("%Y%m%d-%H%M%S")
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    work_dir = Path(tempfile.mkdtemp(prefix="real-win-e2e-", dir=str(out_dir.parent)))
    overlay_qcow2 = work_dir / "overlay.qcow2"
    vars_copy = work_dir / "OVMF_VARS.fd"
    qmp_sock = work_dir / "qmp.sock"
    share_dir = work_dir / "share"
    share_dir.mkdir()

    try:
        print(f"[E2E] Creating 0.1s CoW overlay from {golden_disk}...")
        subprocess.run(
            ["qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b", str(golden_disk), str(overlay_qcow2)],
            check=True,
        )
        shutil.copyfile(golden_vars, vars_copy)
        os.chmod(vars_copy, 0o644)

        # Phase 1: Boot AnduinOS Live ISO and install alongside real Windows.
        print(f"[E2E] Phase 1: Booting AnduinOS Live ISO ({iso_path.name})...")
        proc = _launch_qemu(
            disk_qcow2=overlay_qcow2,
            ovmf_vars=vars_copy,
            qmp_sock=qmp_sock,
            log_path=out_dir / "01-live-qemu.log",
            iso_path=iso_path,
            hostshare_dir=share_dir if debs else None,
            vnc_display=args.vnc,
        )
        qmp = QmpClient(qmp_sock)
        time.sleep(args.live_boot_wait)

        if debs:
            print(f"[E2E] Hot-installing {len(debs)} .deb package(s) inside Live session...")
            _hot_install_debs(qmp, share_dir, debs)

        # Select Chinese (Simplified) -> Keyboard -> Edition -> Drivers -> Disk Selection
        qmp.click(520, 270)
        time.sleep(1.0)
        for _ in range(4):
            qmp.click(1066, 686)
            time.sleep(2.0)
        time.sleep(1.0)
        qmp.screenshot_png(out_dir / "01-disk-detected.png")

        # Select /dev/sda -> Next -> Select "Install alongside Windows" -> Next
        qmp.click(600, 260)
        time.sleep(1.0)
        qmp.click(1066, 686)
        time.sleep(2.0)
        qmp.click(600, 415)
        time.sleep(1.0)
        qmp.screenshot_png(out_dir / "02-strategy-alongside.png")

        qmp.click(1066, 686)
        time.sleep(6.0)
        qmp.screenshot_png(out_dir / "03-alongside-slider.png")

        # Check backup ack -> Next (Swap) -> Next (Account)
        qmp.click(455, 515)
        time.sleep(1.0)
        qmp.click(1066, 686)
        time.sleep(3.0)
        qmp.click(1066, 686)
        time.sleep(2.0)

        # Fill account form (Anduin / TestPass1234) -> Timezone -> Region -> Review
        qmp.type_text("Anduin")
        time.sleep(0.5)
        qmp.click(550, 360)
        time.sleep(0.4)
        qmp.type_text("TestPass1234")
        time.sleep(0.4)
        qmp.click(550, 430)
        time.sleep(0.4)
        qmp.type_text("TestPass1234")
        time.sleep(0.5)
        qmp.key("tab")
        time.sleep(1.5)
        # Account -> Timezone -> Region -> Review
        for _ in range(3):
            qmp.click(1066, 686)
            time.sleep(2.5)

        # Click Apply Layout & Install until the red confirm modal button is visibly on screen at (640, 485)
        from PIL import Image
        modal_opened = False
        modal_shot = out_dir / "03b-confirm-modal.png"
        for attempt in range(4):
            qmp.click(1066, 686)
            time.sleep(2.5)
            qmp.screenshot_png(modal_shot)
            r, g, b = Image.open(modal_shot).getpixel((640, 485))[:3]
            if r > 65 and (r - b) > 15:
                modal_opened = True
                break
        if not modal_opened:
            raise RuntimeError(f"Confirm modal did not appear after clicking Apply (see {modal_shot})")
        qmp.click(640, 485)
        print(f"[E2E] Installation started; waiting {args.install_wait}s for completion...")
        time.sleep(args.install_wait)
        qmp.screenshot_png(out_dir / "04-install-complete.png")

        qmp.powerdown()
        _wait_process_exit(proc, timeout=25.0)

        # Phase 2: Pure UEFI disk boot -> capture GRUB -> boot AnduinOS desktop.
        print("[E2E] Phase 2: Booting installed AnduinOS from shared Windows ESP...")
        proc = _launch_qemu(
            disk_qcow2=overlay_qcow2,
            ovmf_vars=vars_copy,
            qmp_sock=qmp_sock,
            log_path=out_dir / "02-anduinos-qemu.log",
            vnc_display=args.vnc,
        )
        qmp = QmpClient(qmp_sock)
        time.sleep(4.0)
        qmp.key("down")
        time.sleep(0.5)
        qmp.key("up")
        time.sleep(0.5)
        qmp.screenshot_png(out_dir / "05-grub-menu.png")

        qmp.key("ret")
        time.sleep(25.0)
        qmp.click(640, 385)
        time.sleep(1.0)
        qmp.type_text("TestPass1234")
        time.sleep(0.4)
        qmp.key("ret")
        time.sleep(8.0)
        qmp.screenshot_png(out_dir / "06-anduinos-desktop.png")

        qmp.powerdown()
        _wait_process_exit(proc, timeout=25.0)

        # Phase 3: Reboot -> select Windows Boot Manager -> verify real Windows + MyThesis.txt.
        print("[E2E] Phase 3: Rebooting into real Windows via GRUB Windows Boot Manager...")
        proc = _launch_qemu(
            disk_qcow2=overlay_qcow2,
            ovmf_vars=vars_copy,
            qmp_sock=qmp_sock,
            log_path=out_dir / "03-windows-qemu.log",
            vnc_display=args.vnc,
        )
        qmp = QmpClient(qmp_sock)
        time.sleep(4.0)
        for _ in range(3):
            qmp.key("down")
            time.sleep(0.5)
        qmp.screenshot_png(out_dir / "07-grub-win-selected.png")
        qmp.key("ret")

        print(f"[E2E] Waiting {args.win_boot_wait}s for real Windows boot (including any post-ntfsresize chkdsk)...")
        time.sleep(args.win_boot_wait)

        # Open MyThesis.txt and Disk Management via Win+R Run dialog (immune to Edge/icon layout)
        qmp.key("meta_l-r")
        time.sleep(1.5)
        qmp.type_text(r"notepad C:\Users\Anduin\Desktop\MyThesis.txt")
        time.sleep(0.5)
        qmp.key("ret")
        time.sleep(3.0)
        qmp.key("meta_l-r")
        time.sleep(1.5)
        qmp.type_text("diskmgmt.msc")
        time.sleep(0.5)
        qmp.key("ret")
        time.sleep(5.0)
        qmp.screenshot_png(out_dir / "08-real-windows-after-dualboot.png")

        qmp.powerdown()
        _wait_process_exit(proc, timeout=25.0)

        print(f"[E2E] DONE! Screenshots saved to {out_dir}")
        for png in sorted(out_dir.glob("*.png")):
            print(f"  - {png.name} ({png.stat().st_size // 1024} KiB)")
        return 0
    finally:
        if args.keep_overlay:
            print(f"[E2E] Keeping CoW overlay workspace: {work_dir}")
        else:
            shutil.rmtree(work_dir, ignore_errors=True)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run manual real-Windows + AnduinOS dual-boot E2E test using a CoW qcow2 overlay."
    )
    parser.add_argument("--iso", required=True, help="Path to target AnduinOS amd64 Live ISO")
    parser.add_argument("--deb", action="append", help="Optional .deb package(s) to hot-install in Live session")
    parser.add_argument("--golden-disk", default=str(DEFAULT_HARNESS_DIR / "win10-golden.qcow2"))
    parser.add_argument("--golden-vars", default=str(DEFAULT_HARNESS_DIR / "OVMF_VARS-golden.fd"))
    parser.add_argument("--out-dir", help="Directory to store screenshots and QEMU logs")
    parser.add_argument("--vnc", type=int, default=44, help="VNC display number (default: 44 -> port 5944)")
    parser.add_argument("--live-boot-wait", type=int, default=40, help="Seconds to wait for Live desktop")
    parser.add_argument("--install-wait", type=int, default=190, help="Seconds to wait for installer completion")
    parser.add_argument("--win-boot-wait", type=int, default=45, help="Seconds to wait for Windows boot")
    parser.add_argument("--keep-overlay", action="store_true", help="Keep temporary CoW overlay after run")
    return parser.parse_args(argv)


if __name__ == "__main__":
    raise SystemExit(run_e2e(parse_args(sys.argv[1:])))

# Manual Real-Windows Dual-Boot E2E Harness

This directory is **intentionally standalone** and is **NOT** executed by `make test` or CI.
Community contributors do **not** need a Windows ISO to run `make test`.

## Purpose

Validate the AnduinOS installer's **"Install alongside Windows"** flow against a **real**
Microsoft Windows 10/11 UEFI GPT installation (real Windows-formatted `SYSTEM` ESP, real NTFS
system volume, real `Windows Boot Manager`, and a real user file `C:\Users\Anduin\Desktop\MyThesis.txt`),
using a read-only compressed `qcow2` golden base image and 0.1-second copy-on-write (CoW) overlays.

## One-time Golden Image Creation (on test workstation)

```bash
./build-golden-image.sh /home/cici/real-windows-e2e-harness /path/to/win10-eval.iso
```

Produces read-only (`0444`):
- `win10-golden.qcow2`
- `OVMF_VARS-golden.fd`

## Running a Real-Windows Dual-Boot E2E Check (~4 minutes)

```bash
python3 run-e2e.py \
  --iso /home/cici/Downloads/AnduinOS-2.0.7-amd64.iso \
  --deb /path/to/anduinos-installer-beta.deb
```

Outputs 8 numbered screenshots covering:
1. `01-disk-detected.png` — Live installer detecting the real Windows disk
2. `02-strategy-alongside.png` — "Install alongside Windows" card selected
3. `03-alongside-slider.png` — Live `ntfsresize --info` probe and single slider
4. `04-install-complete.png` — 100% installation complete
5. `05-grub-menu.png` — Dual-boot GRUB menu (`AnduinOS GNU/Linux` + `Windows Boot Manager`)
6. `06-anduinos-desktop.png` — Newly installed AnduinOS desktop
7. `07-grub-win-selected.png` — Selecting `Windows Boot Manager` in GRUB
8. `08-real-windows-after-dualboot.png` — Real Windows 10 booted back with `MyThesis.txt` intact + Disk Management showing the shrunk C: drive

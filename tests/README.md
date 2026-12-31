# ISO Acceptance Tests

Black-box QEMU acceptance suite for AnduinOS ISOs (`amd64` and `arm64`). Every
run executes the unit tests first, then boots the supplied ISO in disposable
virtual machines and emits structured `summary.json`, `junit.xml`, screenshots,
serial logs, and per-check evidence under `test-results/`.

---

## 1. Quick Start

### Prerequisites

- **Core host packages**: `python3-gi`, `gir1.2-atspi-2.0`, `python3-pil`,
  `qemu-system-x86` / `qemu-system-arm`, `qemu-utils`, `ovmf` / `qemu-efi-aarch64`,
  `openssh-client`, `squashfs-tools`, `xorriso`, `mtools`, `sbsigntool`,
  `ffmpeg`, `dpkg-dev`.
- **Headless SPICE display checks**: `Xvfb`, `dbus-run-session`,
  `virt-viewer` (`remote-viewer`), `xdotool`.
- **Windows BitLocker BootNext + TPM 2.0 scenario** (`uefi-sb-windows-bootnext`):
  `swtpm`, `clang`, `lld`, `openssl`, `sbsigntool`, `python3-virt-firmware`.

### Common Commands

```bash
# Complete release matrix for the newest ISO in dist/ (sequential default)
make test

# Complete release matrix on a multi-core KVM host (~4.6x faster with 4 workers)
make test ISO=dist/your-image-amd64.iso ARCH=amd64 JOBS=4

# Plain persistent output (ideal for CI, SSH, or log files)
make test ISO=dist/your-image-amd64.iso ARCH=amd64 JOBS=4 TEST_ARGS="--no-tui"

# Targeted regression (repeats --case; explicitly NOT a release verdict)
make test ISO=dist/your-image-amd64.iso TEST_ARGS="--case uefi-sb-offline-btrfs --no-tui"

# Rufus ISO-mode Live USB regression only (NOT a release verdict)
make test TEST_ARGS="--live-usb-only --no-tui"

# Unit tests only (fast host check; does NOT certify an ISO)
PYTHONPATH=tests python3 -m unittest discover -s tests/unit -p 'test_*.py' -q

# Reclaim orphaned disposable disks without starting QEMU
python3 tests/run.py clean-disks --dry-run
python3 tests/run.py clean-disks
```

Pass `ISO=/path/to/image.iso` and `ARCH=amd64|arm64` whenever the newest ISO in
`dist/` cannot be inferred automatically. `--case` cannot be combined with
`--live-usb-only`; unknown or architecture-incompatible case IDs fail closed.

---

## 2. Three-Tier Hierarchy & Layout

The dashboard, `summary.json` (schema v2), and `junit.xml` all use the same
three-level model:

1. **Case** (e.g., `iso-media`, `uefi-sb-online-btrfs`) — one media verification
   or one full OS installation configuration from `cases/install.json`.
2. **Suite** (e.g., `installation`, `desktop-theme`, `factory-reset-repeat`) —
   either the installation itself or a disposable qcow2 overlay suite from
   `cases/desktop.json` running on top of a promoted read-only installation base.
3. **Check** (e.g., `live-boot`, `installer-ui`, `appearance.theme-firefox`) —
   an individual assertion boundary. Every declared check must pass; failed,
   blocked, or unexecuted checks block release.

```text
tests/
├── cases/       Declarative installation matrix (install.json) & desktop suites (desktop.json)
├── assertions/  Product assertions, journal policy, and guest-side AT-SPI/workload drivers
├── business/    Scenario orchestration (acceptance.py, parallel.py, live_usb.py, install/, desktop/)
├── fixtures/    Deterministic test apps, media, fonts, GRUB reference frames, and C UEFI oracle
├── framework/   QEMU, firmware, storage, serial/QMP/SPICE control, supervisor, TUI, and reporting
├── unit/        Fast fail-closed contract tests (run automatically before QEMU)
└── run.py       Singular crash-supervised CLI entry point
```

The JSON inventories under `cases/` are authoritative: declared checks without
an implementation fail unit tests, and architecture contracts in
`tests/unit/test_architecture.py` keep the six-layer layout and singular `make
test` target intact.

---

## 3. Parallel Execution, Storage Safety & Performance

### Multi-Process `--jobs N` / `JOBS=N`

- `--jobs 1` (default) executes scenarios sequentially in matrix order.
- `--jobs N` (`N > 1`) schedules installation cases **longest-first (LPT)**—starting
  the heaviest suite-bearing scenarios (`uefi-sb-online-btrfs`, `ssh-toggle`,
  `ssh-enabled`, `offline-btrfs`) immediately—across `spawn`-isolated worker
  processes.
- Each worker runs in its own process group inside the top-level supervisor's
  Unix session and sets Linux `PR_SET_PDEATHSIG(SIGKILL)`. `Ctrl+C`, `SIGTERM`,
  or a native crash (`SIGSEGV`) reaps all QEMU / `swtpm` / `Xvfb` / `remote-viewer`
  helpers and reclaims disposable disks without stalling sibling workers.
- Live TTY mode shows an **Active workers** panel and `[W#]` slot badges when
  `workers > 1`; `--no-tui` prefixes lines with `[W1]`..`[WN]`. Report output
  (`summary.json` and `junit.xml`) always preserves the original deterministic
  matrix ordering.

### Fail-Closed Disk & RAM Budgeting

- Target disks default to `--disk-backend auto`, which chooses `tmpfs` (`/dev/shm`)
  only when `MemAvailable` and free tmpfs space safely cover `jobs * 12 GiB`
  (enforced via QEMU `RLIMIT_FSIZE`) plus guest RAM, persistent-live media, and
  host headroom; otherwise it falls back automatically to the persistent
  `--artifacts` filesystem.
- Two-install coexistence scenarios (`112 GiB` sparse disks) always use
  persistent storage (requiring at least `122 GiB` free with the default `10 GiB`
  reserve).
- Guest UI drivers are packaged as deterministic `driver.tar.xz` archives,
  transferred via single-layer framed Base64 with per-chunk SHA-256 checks, and
  cached in volatile guest `/run/anduinos-acceptance-driver-cache/<sha256>.tar.xz`
  so repeated invocations on the same VM skip re-upload without touching the
  target disk.
- Promoted `0400` installation bases undergo O(1) permission/size/mtime checks
  before and after each dependent overlay suite, followed by one full `SHA-256`
  and `qemu-img check` (`base-integrity-final.json`) before base deletion.

---

## 4. Acceptance Principles & Boundaries

### ISO-Driven Oracle (No Host/Codename Hardcoding)

- Each `make test` run judges a single supplied ISO against the common matrix.
  The ISO's `/.disk/info` supplies the expected OS version and Ubuntu codename;
  both Live and installed `/etc/os-release`, `/usr/lib/os-release`, and
  `/etc/lsb-release` must match it.
- Release sign-off covers all four combinations (`Resolute`/`Stonking` ×
  `amd64`/`arm64`) as separate `make test` runs with separately archived
  evidence.
- Suite-dependent contracts read guest state directly (for example,
  `desktop.torrent-client` reads `VERSION_CODENAME` from `/etc/os-release` and
  enforces `transmission-gtk` on Resolute vs `anduinos-torrent-client` on
  Stonking, failing closed on unknown codenames).
- Known diagnostics in `assertions/journal-policy.json` require narrow
  component, capability/topology, and occurrence evidence (for example, the
  single ACPI `PCI: OF: of_root node is NULL` kernel message requires verified
  ACPI-only sysfs topology with bound storage/network/display drivers); a suite
  name alone never waives an error.

### Architecture Symmetry

- Every UEFI installation case and shared desktop suite runs on both `amd64`
  and `arm64`, including Wi-Fi credential migration, cross-language
  installation, small disks, sequential coexistence, Windows BootNext, and
  encrypted LUKS2.
- Only genuinely architecture-specific items differ: the three legacy BIOS
  cases, `uefi-nosb-online-btrfs-intel-media`, and `public-spotify` (upstream
  Flathub publishes x86_64 only) are `amd64`-only. `public-ghex` and
  `shell-store-search` (Inkscape, offline cached) run natively on both
  architectures.

---

## 5. Coverage Domains

### Live Media, Firmware & Installation Matrix (`cases/install.json`)

- **ISO Media (`iso-media`)**: boots default and custom FAT-labeled Rufus
  ISO-mode USB copies under UEFI Secure Boot and verifies To Go optical-media
  rejection warning + power-off.
- **Live & Regional Contracts**: checks Live temporary overlays plus one
  persistent writable hybrid reboot (`uefi-nosb-offline-btrfs`), GRUB
  locale/timezone/keyboard propagation (including Japanese Live → Chinese Rime
  installed), mainland China software-source selection when presented, and
  `live.offline-no-notifications` (Look-Glass observer with strict whitelist for
  GNOME Software update reminder and native installer-ready attention notice).
- **Firmware & Secure Boot**:
  - `uefi-unsupported-offline-{btrfs,ext4}` run on non-Secure-Boot OVMF/AAVMF
    (`--uefi-unsupported-code`) and require absent `SecureBoot` EFI variable,
    `mokutil` exit `255`, and skipped Secure Boot recommendation in the GUI.
  - Secure Boot cases complete MokManager enrollment (`123456`) and verify
    `secure-boot.first-boot-green` (unified certificate, DKMS signing config,
    and all six healthy Driver Center rows without performing repair).
  - Offline Secure Boot Btrfs and offline non-SB ext4 also verify vendor
    registration, delete only the AnduinOS NVRAM entry, and assert default
    firmware fallback boot (`EFI/BOOT`).
- **Encrypted Installation & TRIM (`uefi-nosb-offline-{btrfs,ext4}-encrypted`)**:
  full Pro LUKS2 installation with `discard=unmap`, recovery-key gate,
  graphical GRUB passphrase unlock via QMP, encrypted Recovery Environment
  binding, and `storage.encrypted-trim` (`allow_discards`, `fstrim`, disabled
  hibernation).
- **Sequential AnduinOS Coexistence** (`uefi-nosb-coexistence-*`):
  three offline 112 GiB scenarios covering occupied-ESP rejection (all A
  partition SHA-256 hashes unchanged), separate-ESP dual install with B → A
  GRUB chainload, and 96 GiB → 40 GiB offline ext4 shrink with read-only
  `e2fsck -f -n` + `fsck.fat -n` integrity checks and file-manifest verification.
- **Windows BitLocker BootNext + TPM 2.0 (`uefi-sb-windows-bootnext`)**:
  compiles and signs `fixtures/windows_tpm_oracle.c` as `/EFI/Microsoft/Boot/bootmgfw.efi`,
  enrolls its disposable key into firmware `db`, baselines direct-boot TPM 2.0
  PCR 4 and PCR 7 under `swtpm`, installs AnduinOS alongside the ESP, and proves
  `bootnext{x64,aa64}.efi` performs a genuine UEFI `BootNext` cold reset with
  bit-identical PCR 4/7 plus local-time RTC alignment (`/etc/adjtime` +
  `LocalRTC=yes`, vs `system.single-os-rtc-utc` on all single-OS installs).
- **Online Test Mirror (`apt.test-mirror`)**: after original installed contracts
  and factory baselines pass on `Network.ONLINE` cases, switches only Ubuntu's
  `URIs` in `ubuntu.sources` to `https://mirror.aiursoft.com/ubuntu/` for
  downstream online overlays (factory resets still restore the product's
  original sources). Local-only `Network.WIFI` (`mac80211_hwsim`) stays offline
  and verifies credential migration into the installed system.

### Desktop, Recovery & Ecosystem Suites (`cases/desktop.json`)

- **Recovery, Rollback & Factory Reset** (`business/desktop/lifecycle.py`,
  `factory_reset.py`, `rescue.py`, `recovery.py`, `rollback.py`,
  `home_recovery.py`, `file_history.py`):
  - `automatic-snapshot-timer`, `system-lifecycle` (Dracut trigger deferral on
    kernel/theme reinstall + ordinary reboot), `btrfs-rollback`,
    `btrfs-home-rollback`, `btrfs-file-history` (File Time Machine Deleted
    Across History recovery, Nautilus `Previous Versions…` non-destructive copy
    restore + extension boundaries, and `@root` read-only System File History
    Safety Boundary via Nautilus + Polkit), and `recovery-kernel-rollback`
    (dedicated Recovery Environment restore after all installed kernels/initrds
    are corrupted).
  - Three cross-kernel overlays on `uefi-sb-online-btrfs`:
    `btrfs-cross-kernel-rollback`, `btrfs-failed-target-rollback` (auto-revert
    after broken `fstab`), and `btrfs-default-kernel-rollback`.
  - Four factory-reset overlays on `uefi-nosb-online-btrfs-ssh-enabled`:
    `factory-reset-preserve-home`, `factory-reset-erase-home` (switches to
    password SSH after control key removal), `factory-reset-repeat`, and
    `factory-reset-power-loss` (masks confirmation via GRUB editor, cuts power
    at durable apply checkpoint, verifies automatic fallback). Supports both
    recovery protocol 2 (single boot) and protocol 3 (product-owned reset with
    QEMU `-no-reboot`).
  - Offline Rescue Center overlays on `uefi-sb-online-btrfs`:
    `rescue-center-offline-restore`, `rescue-boot-repair`, and
    `rescue-boot-reject-source` (real QMP pointer clicks, offline NIC).
- **Desktop Shell, Theme, Input, Files & Ecosystem**:
  - `accounts-gdm`, `unlock-theme` (Looking Glass stylesheet ownership across
    lock/unlock in dark & light modes), `desktop-theme` (GTK, Qt6, Firefox),
    `input-and-appearance` (Rime Chinese input, Swap Control, AnduinOS
    first-party GUI launch smoke),
    `localization.english-fallback` (Croatian `--help` smoke), `voice-typing`
    (offline calibration, top-panel overlap clearance, `en-short.wav`
    transcription).
  - `shell-shortcuts`, `shell-start-menu`, `shell-panel-taskbar` (including
    `panel.autohide-drag-recovery`), `shell-desktop-shortcut`,
    `shell-store-search`, `file-integration` (image/video thumbnails & open,
    `files.copy-path-context-menu` clipboard verification, `.deb` in Software),
    `public-ecosystem` (CPU-Z Windows `.exe` fixture, Nextcloud PPA),
    `public-ghex`, and `public-spotify` (`amd64`).
  - **Headless SPICE**: `SpiceDisplayController` launches `Xvfb` with atomic
    `-displayfd` and isolates `remote-viewer` / cursor observers with a
    client-only ALSA null config (`spice-alsa.conf`) in dedicated process groups
    inside the worker session. Installed graphical checks hold a temporary GNOME
    idle inhibitor and release it before shutdown.

---

## 6. Artifacts & Orphan Disk Reclamation

Each run writes `summary.json`, `junit.xml`, screenshots, serial transcripts,
and structured diagnostics under `test-results/<timestamp>/`. Disposable disks
(`target.qcow2`, `overlay.qcow2`, `live-media.raw`) and UEFI VARS copies are
deleted immediately after each VM stops, including on interruption.

Before a new run begins, `make test` automatically acquires a kernel `flock`
lease on `test-results/.anduinos-test-disks.lock` and reclaims any disposable
disks orphaned by an uncatchable `SIGKILL`, power loss, or host reboot—leaving
logs, screenshots, structured evidence, foreign-owned paths, symlinks, and
explicitly retained debug disks untouched.

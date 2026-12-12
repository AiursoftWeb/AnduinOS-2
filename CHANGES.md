# moalgebry changes from AnduinOS 2

## 2026-12-12: installer control test

- Added `ci/build.sh`, a test-only script that builds the upstream ISO on
  a disposable runner and attempts the ordinary amd64 offline Btrfs install
  using the existing QEMU harness. No installer, source, or package logic changed.
- Updated `ci/build.sh` to explicitly install Ubuntu's QEMU SPICE module,
  verify QMP/SPICE before ISO assembly, and retain QEMU stderr in the job log
  on failure. The workflow and upstream installer are unchanged.
- Updated `ci/build.sh` to label this control ISO 2.0.6 in the disposable
  runner checkout, matching the published AnduinOS `base-files` release
  metadata. The checked-in configuration and all VM assertions stay unchanged.
- Added `ci/installer-diagnostics.py` and called it from `ci/build.sh` on
  failure. It exposes the existing structured installer UI driver error in
  the job log when a later guest journal tail hides it. No test is relaxed.
- Added `ci/match-control-driver.py` and called it from the control runner.
  For the exact published 2.1.0-25 installer, it uses the historical BIOS
  navigation in the disposable checkout. The later UEFI recommendation page
  does not exist in that installer. Keyboard, actual installation, and boot
  checks are retained; no installer or tracked test code was changed.
- Diagnostic output now includes the virtual guest's disk-selection
  accessibility snapshot on failure; selection and checks are unchanged.

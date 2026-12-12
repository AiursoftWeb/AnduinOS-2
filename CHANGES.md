# moalgebry changes from AnduinOS 2

## 2026-12-12: installer control test

- Added `ci/build.sh`, a test-only script that builds the upstream ISO on
  a disposable runner and attempts the ordinary amd64 offline Btrfs install
  using the existing QEMU harness. No installer, source, or package logic changed.

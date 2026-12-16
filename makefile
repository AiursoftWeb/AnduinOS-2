# Makefile —— AnduinOS build orchestrator
SHELL         := /usr/bin/env bash
.DEFAULT_GOAL := current

DEPS_COMMON := \
  binutils \
  curl \
  debootstrap \
  fonts-unifont \
  gnupg \
  isomd5sum \
  squashfs-tools \
  sbsigntool \
  xorriso \
  grub2-common \
  mtools \
  dosfstools \
  util-linux

# Pick arch-specific GRUB packages at run time so the same Makefile works on
# both amd64 and arm64 build hosts. amd64 uses grub-pc-bin for its El Torito
# image. Signed EFI payloads are ISO build inputs, independent of the host's
# installed boot stack.
DEPS_amd64 := \
  grub-pc-bin

# Both architectures obtain official signed Live EFI inputs in the separate
# Ubuntu workshop. ARM64 needs no target-EFI packages on the build host;
# the installed rootfs independently carries the native AnduinOS boot stack.
DEPS_arm64 :=

HOST_ARCH ?= $(shell dpkg --print-architecture)
TARGET_ARCH ?= $(shell env -u TARGET_ARCH bash -c 'source ./args.sh; printf "%s\n" "$$TARGET_ARCH"')
DEPS_CROSS :=
ifneq ($(HOST_ARCH),$(TARGET_ARCH))
DEPS_CROSS += qemu-user-binfmt
endif
DEPS := $(DEPS_COMMON) $(DEPS_$(TARGET_ARCH)) $(DEPS_CROSS)

.PHONY: current clean bootstrap menuconfig buildtorrent test help

help:
	@echo "Usage:"
	@echo "  make          (or make current)   Build current language"
	@echo "  make menuconfig                   Configure build options (TUI)"
	@echo "  make clean                        Remove build artifacts"
	@echo "  make bootstrap                    Validate environment and deps"
	@echo "  make buildtorrent                 Generate torrents for dist/*.iso"
	@echo "  make test                         Test the newest ISO in dist/"
	@echo "  make test ISO=... ARCH=... JOBS=4 Test an explicit ISO in parallel"

bootstrap:
	@if [ "$$(id -u)" -eq 0 ]; then \
	  echo "Error: Do not run as root"; \
	  exit 1; \
	fi
	@if ! lsb_release -i | grep -qE "(Ubuntu|Debian|Tuxedo|Anduin)"; then \
	  echo "Error: Unsupported OS — only Ubuntu, Debian, Tuxedo or AnduinOS allowed"; \
	  exit 1; \
	fi
	@if [ ! -d /run/systemd/system ]; then \
	  echo "Error: /run/systemd/system is missing; build machine must boot systemd."; \
	  echo "APKG AutoEnable=\"true\" packages skip unit enablement without /run/systemd/system."; \
	  exit 1; \
	fi
	@host=$$(lsb_release -cs); \
	target=$$(grep -oP 'export TARGET_UBUNTU_VERSION="\K[^"]+' args.sh); \
	if [ "$$host" != "$$target" ]; then \
	  echo "Error: Host codename '$$host' != target '$$target'"; \
	  echo "Build machine must run the same Ubuntu release as the target ISO."; \
	  exit 1; \
	fi

	@missing="" ; \
	for pkg in $(DEPS); do \
	  if [[ "$$pkg" == grub2-common || "$$pkg" == grub-pc-bin ]] && \
	     [[ "$$(dpkg-query -W -f='$${db:Status-Status}' anduinos-grub 2>/dev/null)" == installed ]]; then \
	    continue; \
	  fi; \
	  if ! dpkg -s $$pkg >/dev/null 2>&1; then \
	    missing="$$missing $$pkg"; \
	  fi; \
	done; \
	if [ -n "$$missing" ]; then \
	  echo "Missing packages:$$missing"; \
	  echo "Installing missing dependencies..."; \
	  sudo apt-get update && sudo apt-get install -y$$missing; \
	else \
	  echo "[MAKE] All required packages are already installed."; \
	fi

menuconfig:
	@./menuconfig.sh

current: bootstrap
	@echo "[MAKE] Building current language..."
	@./build.sh

buildtorrent:
	@if [ ! -d dist ]; then \
	  echo "[ERROR] dist/ directory not found. Run 'make' first."; \
	  exit 1; \
	fi; \
	shopt -s nullglob; isos=(dist/*.iso); \
	if [ $${#isos[@]} -eq 0 ]; then \
	  echo "[ERROR] No ISO files found in dist/."; \
	  exit 1; \
	fi; \
	if ! command -v mktorrent &>/dev/null; then \
	  echo "[MAKE] Installing mktorrent..."; \
	  sudo apt-get update && sudo apt-get install -y mktorrent; \
	fi; \
	tracker=$$(mktemp); \
	curl -fsSL -o "$$tracker" https://raw.githubusercontent.com/ngosang/trackerslist/master/trackers_best.txt; \
	mapfile -t raw < "$$tracker"; \
	rm "$$tracker"; \
	announce_args=(); \
	for t in "$${raw[@]}"; do \
	  [ -n "$$t" ] && announce_args+=(-a "$$t"); \
	done; \
	for iso in "$${isos[@]}"; do \
	  base="$${iso%.iso}"; \
	  echo "[MAKE] Generating torrent for $$(basename "$$iso")..."; \
	  rm -f "$${base}.torrent"; \
	  mktorrent "$${announce_args[@]}" -o "$${base}.torrent" "$$iso"; \
	done; \
	echo "[MAKE] Torrent generation complete."

test:
	@python3 -c 'import gi; gi.require_version("Atspi", "2.0"); from gi.repository import Atspi' || { echo "[TEST] Install python3-gi and gir1.2-atspi-2.0 to run the acceptance tests." >&2; exit 1; }
	@python3 tests/run.py clean-disks --root test-results
	@PYTHONPATH=tests python3 -m unittest discover -s tests/unit -p 'test_*.py' -q
	@iso='$(ISO)'; arch='$(ARCH)'; \
	if [ -z "$$iso" ]; then \
		iso=$$(find dist -maxdepth 1 -type f -name '*.iso' -printf '%T@ %p\n' 2>/dev/null | sort -nr | sed -n '1s/^[^ ]* //p'); \
		if [ -z "$$iso" ]; then \
			echo "[ERROR] No ISO found in dist/. Build one or pass ISO=/path/to/image.iso"; \
			exit 2; \
		fi; \
		echo "[TEST] Auto-selected newest ISO: $$iso"; \
	fi; \
	if [ -z "$$arch" ]; then \
		case "$$(basename "$$iso")" in \
			*amd64*.iso) arch=amd64 ;; \
			*arm64*.iso|*aarch64*.iso) arch=arm64 ;; \
			*) echo "[ERROR] Cannot infer architecture from $$iso; pass ARCH=amd64|arm64"; exit 2 ;; \
		esac; \
	fi; \
	python3 tests/run.py --iso "$$iso" --arch "$$arch" \
		$(if $(JOBS),--jobs '$(JOBS)') \
		$(TEST_ARGS)

clean:
	@echo "[MAKE] Cleaning build artifacts..."
	@./clean_all.sh
	@echo "[MAKE] Clean complete."

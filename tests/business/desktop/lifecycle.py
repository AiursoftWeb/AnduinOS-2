"""Automatic snapshot timer, upgrades, ordinary reboot, Btrfs rollback, and SSH/power helpers."""

from contextlib import nullcontext

from .context import *  # noqa: F403
from framework.grub import _GraphicalGrubMenuEditor
from .factory_reset import (
    _revert_checkpoint_probe_command,
    _unconfirmed_checkpoint_probe_command,
)
from .rescue import _validate_rescue_pointer_trace


class LifecycleChecks:
    def _exercise_automatic_snapshot_timer(self, vm, base, artifacts):
        assert vm.serial is not None
        remote = "/run/anduinos-automatic-snapshot-test"
        vm.serial.run(f"install -d -m 0755 {remote}/evidence")
        vm.serial.upload(
            self.framework_root / "assertions/guest/automatic_snapshot_workload.py",
            f"{remote}/workload.py", 0o644,
        )
        result = vm.serial.run(
            f"python3 {remote}/workload.py {remote}/evidence", timeout=300, check=False,
        )
        (artifacts / "automatic-snapshots-output.txt").write_text(result.stdout + "\n")
        _retrieve_tree(vm.serial, remote, artifacts / "guest-automation-evidence")
        vm.screenshot("automatic-snapshot-timer")
        if result.returncode:
            raise TestFailure("Automatic snapshot timer checks failed:\n" + result.stdout[-8000:])

    def _armed_recovery_protocol(self, vm, artifacts):
        """Read the armed transaction rather than guessing from the ISO suite."""
        result = vm.serial.run(
            "cat /.snapshots/anduinos-btrfs-snapshots-manager/"
            "transactions/pending-rollback.json"
        )
        transaction = _json_object(result.stdout)
        (artifacts / "armed-transaction.json").write_text(
            json.dumps(transaction, indent=2) + "\n"
        )
        protocol = transaction.get("recovery_protocol_version")
        schema = transaction.get("schema_version")
        if (transaction.get("phase") != "armed"
                or (schema, protocol) not in ((4, 2), (5, 2), (6, 2), (7, 3))):
            raise TestFailure(f"Unsupported armed recovery protocol: {protocol!r}")
        return protocol

    def _finish_recovery_restart(self, vm, artifacts, phase, protocol):
        """Observe the product reboot; never manufacture it with QMP reset.

        QEMU's existing -no-reboot makes a guest reset exit cleanly. Restart
        only after that exit, keeping the same disk, firmware trust and normal
        GRUB selection. Protocol 2 continues into userspace without this reset.
        """
        if protocol == 2:
            return
        assert vm.serial is not None
        with vm.serial.capture_output():
            status = vm.wait(timeout=self.options.boot_timeout_seconds * 2)
        if status != 0:
            raise TestFailure(f"Recovery QEMU exited abnormally: {status}")
        assert vm.qmp is not None
        reset = vm.qmp.wait_for_guest_reset()
        (artifacts / f"{phase}-product-restart.json").write_text(json.dumps({
            "protocol": protocol, "qemu_exit_status": status,
            "host_requested_reset": False, "iso_attached": False,
            "qmp_shutdown": reset,
        }, indent=2) + "\n")
        vm.stop()
        vm.start(attach_iso=False, phase=phase)

    def _mask_confirmation_for_one_boot(self, vm, artifacts, kernel_line):
        """Fault injection only: retain a target boot at its durable checkpoint."""
        assert vm.serial is not None and vm.qmp is not None
        tty = "ttyS0" if vm.config.architecture.value == "amd64" else "ttyAMA0"
        with vm.serial.capture_output():
            editor = _GraphicalGrubMenuEditor(vm.qmp, scratch_dir=artifacts)
            try:
                editor.wait_for_top_menu(timeout=60)
                editor.open_editor()
                for _ in range(kernel_line):
                    editor.move_editor_cursor_down()
                editor.move_editor_cursor_to_end()
                editor.type_text_verified(
                    f" console={tty},115200 "
                    "systemd.mask=anduinos-btrfs-snapshots-manager-confirm.service"
                )
                vm.screenshot("target-confirmation-masked-once")
                vm.qmp.send_key("f10", hold_ms=150)
            finally:
                editor.close()


    def _login_gdm_over_ssh(self, vm: QemuVm, key: Path, *, timeout: float) -> None:
        """Verify the restored graphical session without a debug serial shell."""

        assert vm.qmp is not None and vm.serial is not None
        ready = (
            "set -e; "
            "uid=$(id -u); runtime=/run/user/$uid; "
            "test -S \"$runtime/bus\"; "
            "find \"$runtime\" -maxdepth 1 -type s "
            "-name 'wayland-[0-9]*' | grep -q .; "
            f"pgrep -u {shlex.quote(self.username)} -x gnome-shell >/dev/null; "
            "printf 'graphical-user=ready\\n'"
        )
        effective_timeout = scale_for_acceleration(
            vm, kvm=float(timeout), non_kvm=max(timeout, 360.0)
        )
        deadline = time.monotonic() + effective_timeout
        next_input = 0.0
        attempts = 0
        # Keep one UART reader through keyboard input and polling gaps, too:
        # unread PL011 output can block both the guest and QMP requests.
        with vm.serial.capture_output():
            while time.monotonic() < deadline:
                if "graphical-user=ready" in self._ssh(
                    vm, key, ready, timeout=15, check=False, capture_serial=False
                ):
                    return
                now = time.monotonic()
                if now >= next_input and attempts < 3:
                    if attempts == 0:
                        vm.qmp.send_key("ret")
                        time.sleep(2)
                    else:
                        vm.qmp.send_key("ctrl-a")
                        time.sleep(1)
                    vm.qmp.type_text(self.password, interval=0.06)
                    vm.qmp.send_key("ret")
                    attempts += 1
                    next_input = time.monotonic() + 15
                time.sleep(2)
        raise TestFailure(
            "The Rescue Center restored the system, but a GNOME user session "
            f"did not start after GDM login; attempts={attempts}"
        )

    def _exercise_kernel_theme_upgrade(self, vm, base, artifacts):
        assert vm.serial is not None
        remote = "/run/anduinos-kernel-theme-upgrade.sh"
        vm.serial.upload(
            self.framework_root / "assertions/guest/kernel_theme_upgrade.sh",
            remote,
            0o755,
        )
        result = vm.serial.run(f"bash {remote}", timeout=900, check=False)
        (artifacts / "kernel-theme-upgrade.txt").write_text(result.stdout + "\n")
        if result.returncode != 0:
            raise TestFailure(
                "Theme configuration with a pending kernel failed:\n"
                + result.stdout[-8000:]
            )

    def _exercise_ordinary_reboot(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        """Prove that the same VM model can complete an ordinary guest reboot."""

        assert vm.serial is not None and vm.qmp is not None
        remote = "/run/anduinos-feature-lifecycle"
        vm.serial.run(f"install -d -m 0755 {remote}")
        key = self._prepare_power_control(vm, artifacts, remote)
        before = self._ssh(
            vm,
            key,
            "set -e; printf 'boot-id=%s\\n' "
            "\"$(cat /proc/sys/kernel/random/boot_id)\"; "
            "systemctl is-active graphical.target; systemctl is-active gdm; "
            "sudo -n /usr/local/sbin/anduinos-acceptance-package-health",
        )
        before_id = _last_value(before, "boot-id")
        (artifacts / "lifecycle-before-reboot.txt").write_text(
            before + "\n", encoding="utf-8"
        )

        self.phase_callback(
            base.scenario.id,
            "system-lifecycle",
            "Requesting ordinary guest reboot",
        )
        request = self._ssh(
            vm,
            key,
            "sudo -n /usr/local/sbin/anduinos-acceptance-reboot",
        )
        (artifacts / "lifecycle-reboot-request.txt").write_text(
            request + "\n", encoding="utf-8"
        )
        started = time.monotonic()
        self._wait_for_power_transition(
            vm,
            key,
            artifacts,
            "lifecycle-ordinary-reboot",
            timeout=150,
        )
        shutdown_seconds = time.monotonic() - started
        vm.stop()

        # This boot is deliberately untouched: no GRUB edit and no debug
        # shell.  SSH was installed in the disposable overlay before reboot.
        vm.start(attach_iso=False, phase="lifecycle-reboot")
        self._ssh_eventually(
            vm,
            key,
            self._graphical_boot_ready_command(),
            timeout=self.options.boot_timeout_seconds,
        )
        after = self._ssh(
            vm,
            key,
            "set -e; printf 'boot-id=%s\\n' "
            "\"$(cat /proc/sys/kernel/random/boot_id)\"; "
            "systemctl is-active graphical.target; systemctl is-active gdm; "
            "sudo -n /usr/local/sbin/anduinos-acceptance-package-health; "
            "printf 'ordinary-reboot=ok\\n'",
            timeout=180,
        )
        after_id = _last_value(after, "boot-id")
        _validate_distinct_boot_ids(before_id, after_id)
        (artifacts / "lifecycle-after-reboot.txt").write_text(
            after
            + f"\nbefore-boot-id={before_id}\nafter-boot-id={after_id}\n"
            + f"guest-shutdown-seconds={shutdown_seconds:.3f}\n",
            encoding="utf-8",
        )
        vm.screenshot("lifecycle-after-ordinary-reboot")
        # The successful second boot is intentionally free of the injected
        # serial debug shell, so the generic serial-based suite cleanup cannot
        # be used.  Flush through the authenticated guest channel, then close
        # the disposable VM through QMP.
        self._ssh(vm, key, "sync")
        vm.stop()
    def _exercise_btrfs_rollback(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        """Install Docker after a real snapshot, restore it, and boot twice."""

        assert vm.serial is not None and vm.qmp is not None
        title = "AnduinOS acceptance before Docker"
        root_sentinel = "/etc/anduinos-acceptance-after-snapshot"
        home_sentinel = f"/home/{self.username}/anduinos-acceptance-user-data"
        remote = "/run/anduinos-feature-btrfs"
        vm.serial.run(f"install -d -m 0777 {remote}/evidence")
        self.driver.upload(vm.serial, remote)

        precondition = vm.serial.run(
            "set -euo pipefail\n"
            "test \"$(findmnt -n -o FSTYPE /)\" = btrfs\n"
            "test \"$(findmnt -n -o FSROOT /)\" = /@root\n"
            "! dpkg-query -W -f='${db:Status-Abbrev}' docker.io 2>/dev/null "
            "| grep -q '^ii '\n"
            "test ! -e /usr/bin/docker\n"
            "anduinos-btrfs-snapshots-manager-cli status --json\n"
            "btrfs subvolume show /\n"
            "btrfs subvolume list /\n",
            timeout=120,
        )
        (artifacts / "btrfs-before.txt").write_text(
            precondition.stdout + "\n", encoding="utf-8"
        )

        key = self._prepare_power_control(vm, artifacts, remote)

        created = vm.serial.run(
            "anduinos-btrfs-snapshots-manager-cli create --json "
            f"{shlex.quote(title)} "
            f"{shlex.quote('Acceptance baseline before installing docker.io')}",
            timeout=300,
        )
        (artifacts / "btrfs-snapshot-created.json").write_text(
            created.stdout + "\n", encoding="utf-8"
        )
        deployment = _json_object(created.stdout)
        deployment_id = str(deployment.get("id") or deployment.get("deployment_id") or "")
        if not deployment_id:
            raise TestFailure("Snapshot manager did not return a deployment ID")
        verified = vm.serial.run(
            "anduinos-btrfs-snapshots-manager-cli verify "
            f"{shlex.quote(deployment_id)} --json",
            timeout=300,
        )
        (artifacts / "btrfs-snapshot-verified.json").write_text(
            verified.stdout + "\n", encoding="utf-8"
        )

        changed = vm.serial.run(
            "set -euo pipefail\n"
            "export DEBIAN_FRONTEND=noninteractive\n"
            "apt-get install --yes docker.io\n"
            "dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\\n' "
            "docker.io | grep '^ii '\n"
            "test -x /usr/bin/docker\n"
            "systemctl enable --now docker.service\n"
            "systemctl is-active --quiet docker.service\n"
            f"printf 'root changes must roll back\\n' > {root_sentinel}\n"
            f"printf 'home data must survive\\n' > {home_sentinel}\n"
            f"chown {shlex.quote(self.username)}:{shlex.quote(self.username)} "
            f"{home_sentinel}\n"
            f"test -f {root_sentinel}\n"
            f"test -f {home_sentinel}\n",
            timeout=1200,
        )
        (artifacts / "btrfs-after-docker-install.txt").write_text(
            changed.stdout + "\n", encoding="utf-8"
        )

        arm = _desktop_command(
            self.username,
            (
                "python3",
                f"{remote}/atspi_driver.py",
                "snapshot-restore-arm",
                "--expected",
                title,
                "--evidence",
                f"{remote}/evidence",
            ),
            managed=True,
        )
        armed = _run_with_qmp_key_requests(
            vm,
            arm,
            timeout=300,
            secret_text=self.password,
        )
        (artifacts / "btrfs-restore-atspi-events.jsonl").write_text(
            armed.stdout + "\n", encoding="utf-8"
        )
        _retrieve_tree(vm.serial, remote, artifacts / "guest-btrfs-evidence")
        if armed.returncode != 0:
            raise TestFailure(
                "The real snapshot-manager UI could not arm the selected restore:\n"
                + armed.stdout[-8000:]
            )

        protocol = self._armed_recovery_protocol(vm, artifacts)

        # The UI has proved that the exact transaction is armed. Trigger an
        # ordinary systemd reboot through the pre-snapshot, least-privilege
        # control channel; do not boot a debug kernel or manipulate subvolumes.
        # QEMU's -no-reboot turns that guest reboot into a process exit, making
        # the product-owned GRUB/initramfs recovery boot explicit and observable.
        self.phase_callback(base.scenario.id, "btrfs-rollback", "Rebooting into armed rollback")
        reboot_request = self._ssh(
            vm,
            key,
            "sudo -n /usr/local/sbin/anduinos-acceptance-reboot",
        )
        (artifacts / "btrfs-rollback-reboot-request.txt").write_text(
            reboot_request + "\n", encoding="utf-8"
        )
        self._wait_for_power_transition(
            vm,
            key,
            artifacts,
            "btrfs-rollback-reboot",
            # systemd's default stop timeout alone is 90 seconds.  The
            # delayed request and the final firmware reset need their own
            # margin; cutting QEMU off at 90 seconds can manufacture a
            # failure immediately before systemd kills a stuck service.
            timeout=150,
        )
        vm.stop()
        vm.start(attach_iso=False, phase="rollback-apply")
        self._finish_recovery_restart(vm, artifacts, "rollback-target", protocol)
        self._ssh_eventually(
            vm,
            key,
            self._graphical_boot_ready_command(),
            timeout=self.options.boot_timeout_seconds * 2,
        )
        first_boot = self._ssh(
            vm,
            key,
            self._rollback_health_command(
                root_sentinel,
                home_sentinel,
                deployment_id,
            ),
            timeout=300,
        )
        _validate_rollback_health(first_boot)
        (artifacts / "btrfs-after-rollback-first-boot.txt").write_text(
            first_boot + "\n", encoding="utf-8"
        )
        first_boot_id = _last_value(
            self._ssh(
                vm,
                key,
                "printf 'boot-id=%s\\n' \"$(cat /proc/sys/kernel/random/boot_id)\"",
            ),
            "boot-id",
        )

        self.phase_callback(base.scenario.id, "btrfs-rollback", "Performing ordinary reboot")
        second_reboot_request = self._ssh(
            vm,
            key,
            "sudo -n /usr/local/sbin/anduinos-acceptance-reboot",
        )
        (artifacts / "btrfs-ordinary-reboot-request.txt").write_text(
            second_reboot_request + "\n", encoding="utf-8"
        )
        self._wait_for_power_transition(
            vm,
            key,
            artifacts,
            "btrfs-ordinary-reboot",
            timeout=150,
        )
        vm.stop()
        vm.start(attach_iso=False, phase="rollback-second-boot")
        self._ssh_eventually(
            vm,
            key,
            self._graphical_boot_ready_command(),
            timeout=self.options.boot_timeout_seconds,
        )
        second_boot = self._ssh(
            vm,
            key,
            self._rollback_health_command(
                root_sentinel,
                home_sentinel,
                deployment_id,
            ),
            timeout=300,
        )
        _validate_rollback_health(second_boot)
        second_boot_id = _last_value(
            self._ssh(
                vm,
                key,
                "printf 'boot-id=%s\\n' \"$(cat /proc/sys/kernel/random/boot_id)\"",
            ),
            "boot-id",
        )
        _validate_distinct_boot_ids(first_boot_id, second_boot_id)
        (artifacts / "btrfs-after-rollback-second-boot.txt").write_text(
            second_boot + f"\nfirst-boot-id={first_boot_id}\n"
            f"second-boot-id={second_boot_id}\n",
            encoding="utf-8",
        )
        status = self._ssh(
            vm,
            key,
            "sudo -n /usr/local/sbin/anduinos-acceptance-rollback-state "
            + shlex.quote(deployment_id),
            timeout=180,
        )
        (artifacts / "btrfs-rollback-state.txt").write_text(
            status + "\n", encoding="utf-8"
        )

        # Prove the post-rollback graphical system, not merely sshd, is usable.
        vm.qmp.send_key("ret")
        time.sleep(1)
        vm.qmp.type_text(self.password, interval=0.06)
        vm.qmp.send_key("ret")
        graphical = self._ssh_eventually(
            vm,
            key,
            "set -e; systemctl is-active --quiet graphical.target; "
            "systemctl is-active --quiet gdm; "
            "loginctl list-sessions --no-legend | while read -r session rest; do "
            "test \"$(loginctl show-session \"$session\" -p Type --value)\" = wayland "
            "&& loginctl show-session \"$session\" -p Name --value; done | "
            f"grep -Fx {shlex.quote(self.username)}",
            timeout=180,
        )
        (artifacts / "btrfs-rollback-graphical-session.txt").write_text(
            graphical + "\n", encoding="utf-8"
        )
        vm.screenshot("btrfs-rollback-installed-gnome")
        poweroff_request = self._ssh(
            vm,
            key,
            "sudo -n /usr/local/sbin/anduinos-acceptance-poweroff",
        )
        (artifacts / "btrfs-poweroff-request.txt").write_text(
            poweroff_request + "\n", encoding="utf-8"
        )
        self._wait_for_power_transition(
            vm,
            key,
            artifacts,
            "btrfs-final-poweroff",
            timeout=150,
        )
        vm.stop()


    def _prepare_power_control(
        self,
        vm: QemuVm,
        artifacts: Path,
        remote: str,
    ) -> Path:
        """Install an overlay-local, least-privilege reboot control channel."""

        assert vm.serial is not None
        key = artifacts / "control-key"
        subprocess.run(
            ("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)),
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=30,
        )
        vm.serial.upload(key.with_suffix(".pub"), f"{remote}/control-key.pub", 0o644)
        vm.serial.upload(
            self.btrfs_rollback_oracle,
            f"{remote}/btrfs_rollback_oracle.py",
            0o644,
        )
        vm.serial.run(
            "set -euo pipefail\n"
            f"home=$(getent passwd {shlex.quote(self.username)} | cut -d: -f6)\n"
            f"install -d -m 0700 -o {shlex.quote(self.username)} "
            f"-g {shlex.quote(self.username)} \"$home/.ssh\"\n"
            f"cat {remote}/control-key.pub >> \"$home/.ssh/authorized_keys\"\n"
            f"chown {shlex.quote(self.username)}:{shlex.quote(self.username)} "
            "\"$home/.ssh/authorized_keys\"\n"
            "chmod 0600 \"$home/.ssh/authorized_keys\"\n"
            "cat > /usr/local/sbin/anduinos-acceptance-reboot <<'EOF'\n"
            "#!/bin/sh\n"
            "set -eu\n"
            # The controlled boot uses systemd.debug_shell=ttyS*.  That unit
            # deliberately has no shutdown dependencies and IgnoreOnIsolate,
            # so it is not part of the product's ordinary reboot contract.
            "systemctl stop debug-shell.service 2>/dev/null || true\n"
            "exec /usr/bin/systemd-run --unit=anduinos-acceptance-reboot "
            "--on-active=2s /usr/bin/systemctl --no-block "
            "--check-inhibitors=no reboot\n"
            "EOF\n"
            "cat > /usr/local/sbin/anduinos-acceptance-poweroff <<'EOF'\n"
            "#!/bin/sh\n"
            "set -eu\n"
            "systemctl stop debug-shell.service 2>/dev/null || true\n"
            "exec /usr/bin/systemd-run --unit=anduinos-acceptance-poweroff "
            "--on-active=2s /usr/bin/systemctl --no-block "
            "--check-inhibitors=no poweroff\n"
            "EOF\n"
            "cat > /usr/local/sbin/anduinos-acceptance-package-health <<'EOF'\n"
            "#!/bin/sh\n"
            "set -eu\n"
            "test -z \"$(dpkg --audit)\"\n"
            "apt-get check\n"
            "printf 'dpkg=ok\\napt=ok\\n'\n"
            "EOF\n"
            "cat > /usr/local/sbin/anduinos-acceptance-boot-health <<'EOF'\n"
            "#!/bin/sh\n"
            "set -eu\n"
            "test -s /boot/grub/grub.cfg\n"
            "grub-script-check /boot/grub/grub.cfg\n"
            "kernel=$(readlink -f /boot/vmlinuz)\n"
            "initrd=$(readlink -f /boot/initrd.img)\n"
            "test -s \"$kernel\"\n"
            "test -s \"$initrd\"\n"
            "lsinitrd \"$initrd\" >/dev/null\n"
            "printf 'boot-artifacts=ok\\n'\n"
            "EOF\n"
            "install -d -m 0755 /usr/local/lib/anduinos-acceptance\n"
            f"install -m 0755 {remote}/btrfs_rollback_oracle.py "
            "/usr/local/lib/anduinos-acceptance/btrfs_rollback_oracle.py\n"
            "btrfs subvolume get-default / > "
            "/usr/local/lib/anduinos-acceptance/btrfs-default.expected\n"
            "cat > /usr/local/sbin/anduinos-acceptance-rollback-state <<'EOF'\n"
            "#!/bin/bash\n"
            "set -euo pipefail\n"
            "test \"$#\" -eq 1\n"
            "expected_target=$1\n"
            "[[ \"$expected_target\" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-"
            "[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]]\n"
            "test \"$(findmnt -n -o FSTYPE /)\" = btrfs\n"
            "test \"$(findmnt -n -o FSROOT /)\" = /@root\n"
            "expected_default=$(cat "
            "/usr/local/lib/anduinos-acceptance/btrfs-default.expected)\n"
            "observed_default=$(btrfs subvolume get-default /)\n"
            "test \"$observed_default\" = \"$expected_default\"\n"
            "printf 'btrfs-default-subvolume=unchanged\\n'\n"
            "root_details=$(btrfs subvolume show --raw /)\n"
            "printf '%s\\n' \"$root_details\"\n"
            "printf '%s\\n' \"$root_details\" | "
            "grep -Eq '^[[:space:]]*Name:[[:space:]]+@root$'\n"
            "subvolumes=$(btrfs subvolume list /)\n"
            "printf '%s\\n' \"$subvolumes\"\n"
            "! printf '%s\\n' \"$subvolumes\" | "
            "grep -Eq '@root\\.snapshots-manager-(old|new)-'\n"
            "printf 'btrfs-staging-roots=absent\\n'\n"
            "standard_env=$(grub-editenv /boot/grub/grubenv list)\n"
            "! printf '%s\\n' \"$standard_env\" | "
            "grep -Eq '^(recordfail|menu_show_once)='\n"
            "recovery_env=/boot/efi/EFI/anduinos/btrfs-snapshots-manager-grubenv\n"
            "test -s \"$recovery_env\"\n"
            "recovery_selection=$(grub-editenv \"$recovery_env\" list)\n"
            "test -z \"$recovery_selection\"\n"
            "printf 'recovery-grubenv=empty\\n'\n"
            "unit=anduinos-btrfs-snapshots-manager-confirm.service\n"
            "test \"$(systemctl show \"$unit\" -p Result --value)\" = success\n"
            "test \"$(systemctl show \"$unit\" -p ExecMainStatus --value)\" = 0\n"
            "printf 'confirm-service=success\\n'\n"
            "/usr/bin/python3 "
            "/usr/local/lib/anduinos-acceptance/btrfs_rollback_oracle.py "
            "\"$expected_target\"\n"
            "journalctl -b -u \"$unit\" --no-pager\n"
            "EOF\n"
            "cat > /usr/local/sbin/anduinos-acceptance-rescue-state <<'EOF'\n"
            "#!/bin/bash\n"
            "set -euo pipefail\n"
            "test \"$#\" -eq 1\n"
            "expected_target=$1\n"
            "[[ \"$expected_target\" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-"
            "[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]]\n"
            "store=/.snapshots/anduinos-btrfs-snapshots-manager\n"
            "test \"$(jq -r .current_head_id \"$store/history/system-lineage.json\")\" "
            "= \"$expected_target\"\n"
            "test ! -e \"$store/offline-transactions/pending.json\"\n"
            "jq -r .phase \"$store/offline-transactions/history/\"*.json "
            "| grep -q '^completed$'\n"
            "jq -r 'select(.kind == \"pre-rollback\" and .state == \"ready\") "
            "| .id' \"$store/metadata/\"*.json | grep -q .\n"
            "! btrfs subvolume list / | "
            "grep -Eq '@root[.]rescue-center-(old|new)-'\n"
            "printf 'rescue-state=healthy\\n'\n"
            "EOF\n"
            "chmod 0755 /usr/local/sbin/anduinos-acceptance-reboot "
            "/usr/local/sbin/anduinos-acceptance-poweroff "
            "/usr/local/sbin/anduinos-acceptance-package-health "
            "/usr/local/sbin/anduinos-acceptance-boot-health "
            "/usr/local/sbin/anduinos-acceptance-rollback-state "
            "/usr/local/sbin/anduinos-acceptance-rescue-state\n"
            f"printf '%s ALL=(root) NOPASSWD: "
            f"/usr/local/sbin/anduinos-acceptance-reboot, "
            f"/usr/local/sbin/anduinos-acceptance-poweroff, "
            f"/usr/local/sbin/anduinos-acceptance-package-health, "
            f"/usr/local/sbin/anduinos-acceptance-boot-health, "
            f"/usr/local/sbin/anduinos-acceptance-rollback-state, "
            f"/usr/local/sbin/anduinos-acceptance-rescue-state\\n' "
            f"{shlex.quote(self.username)} "
            "> /etc/sudoers.d/anduinos-acceptance-power\n"
            "chmod 0440 /etc/sudoers.d/anduinos-acceptance-power\n"
            "visudo -cf /etc/sudoers.d/anduinos-acceptance-power\n"
            # This is an overlay-local harness channel, not a product SSH
            # assertion.  A persistent service is intentional here: QEMU's
            # host forwarding accepts a TCP connection even while a restored
            # guest has no listener, which can make a socket-activation probe
            # block during the recovery boot.  The dedicated service and key
            # are both captured by the pre-mutation snapshot and discarded
            # with the feature overlay.
            # An installation with SSH disabled may not have generated host
            # keys. This is the disposable control channel, not the product's
            # SSH-enable assertion; initialize its keys before starting it.
            "ssh-keygen -A\n"
            "systemctl enable --now ssh.service\n",
            timeout=60,
        )
        self._ssh_eventually(vm, key, "id -un | grep -Fx " + shlex.quote(self.username))
        return key

    def _wait_for_power_transition(
        self,
        vm: QemuVm,
        key: Path,
        artifacts: Path,
        label: str,
        *,
        timeout: float,
    ) -> None:
        """Wait for QEMU exit and retain systemd state if shutdown stalls."""

        if vm.process is None:
            raise TestFailure("Power transition was requested before QEMU started")
        deadline = time.monotonic() + timeout
        diagnostic_at = time.monotonic() + min(15.0, timeout / 3)
        diagnostic_path = artifacts / f"{label}-diagnostics.txt"
        diagnostic_written = False
        assert vm.serial is not None
        # The guest can block on an unread UART while sshd is shutting down.
        # Keep one passive reader; diagnostics below must use SSH, not serial.run.
        with vm.serial.capture_output():
            while time.monotonic() < deadline:
                if vm.process.poll() is not None:
                    return
                if not diagnostic_written and time.monotonic() >= diagnostic_at:
                    diagnostic_written = True
                    output = self._collect_power_transition_diagnostics(
                        vm, key, timeout=min(30.0, max(0.1, deadline - time.monotonic())),
                    )
                    diagnostic_path.write_text(output + "\n", encoding="utf-8")
                time.sleep(0.5)
        if not diagnostic_written:
            diagnostic_path.write_text(
                "QEMU remained alive but the diagnostic collection deadline "
                "was not reached.\n",
                encoding="utf-8",
            )
        raise TestFailure(
            f"Guest {label.replace('-', ' ')} did not stop QEMU within "
            f"{timeout:.0f} seconds; see {diagnostic_path.name}"
        )

    def _collect_power_transition_diagnostics(
        self, vm: QemuVm, key: Path, *, timeout: float,
    ) -> str:
        """Try SSH diagnostics while the caller continuously captures the UART."""

        command = (
            "set +e; "
            "date --iso-8601=seconds; uptime; "
            "printf '\\n== system state ==\\n'; "
            "systemctl is-system-running; "
            "systemctl show -p ActiveState -p SubState -p Job "
            "reboot.target poweroff.target shutdown.target final.target; "
            "printf '\\n== acceptance units ==\\n'; "
            "systemctl status anduinos-acceptance-reboot.timer "
            "anduinos-acceptance-reboot.service "
            "anduinos-acceptance-poweroff.timer "
            "anduinos-acceptance-poweroff.service --no-pager; "
            "printf '\\n== jobs ==\\n'; systemctl list-jobs --no-pager; "
            "printf '\\n== failed units ==\\n'; "
            "systemctl list-units --state=failed --no-pager; "
            "printf '\\n== inhibitors ==\\n'; loginctl list-inhibitors --no-pager; "
            "printf '\\n== processes ==\\n'; "
            "ps -eo pid,ppid,state,wchan:32,comm,args --sort=pid; "
            "printf '\\n== transition journal ==\\n'; "
            "journalctl -b --since '-3 min' --no-pager "
            "-u anduinos-acceptance-reboot.timer "
            "-u anduinos-acceptance-reboot.service "
            "-u anduinos-acceptance-poweroff.timer "
            "-u anduinos-acceptance-poweroff.service "
            "-u systemd-logind.service"
        )
        try:
            output = self._ssh(
                vm, key, command, timeout=timeout, check=False, capture_serial=False,
            )
            return "Collected over SSH; UART retained in the serial log.\n" + output
        except Exception as error:
            return (
                "SSH diagnostic collection failed while QEMU remained alive: "
                f"{type(error).__name__}: {error}\n"
                "UART output remains available in the serial log."
            )

    @staticmethod
    def _graphical_boot_ready_command() -> str:
        """Do not confuse early sshd availability with a completed boot."""

        return (
            "systemctl is-active --quiet graphical.target && "
            "systemctl is-active --quiet gdm"
        )

    @staticmethod
    def _rollback_health_command(
        root_sentinel: str,
        home_sentinel: str,
        deployment_id: str,
    ) -> str:
        return (
            "set -euo pipefail; "
            "test \"$(findmnt -n -o FSTYPE /)\" = btrfs; "
            "test \"$(findmnt -n -o FSROOT /)\" = /@root; "
            "! dpkg-query -W -f='${db:Status-Abbrev}' docker.io 2>/dev/null "
            "| grep -q '^ii '; "
            "test ! -e /usr/bin/docker; "
            f"test ! -e {shlex.quote(root_sentinel)}; "
            f"test -f {shlex.quote(home_sentinel)}; "
            "sudo -n /usr/local/sbin/anduinos-acceptance-package-health; "
            "printf 'docker=absent\\nroot-sentinel=absent\\n"
            "home-sentinel=present\\n'; "
            "systemctl is-active --quiet graphical.target; "
            "sudo -n /usr/local/sbin/anduinos-acceptance-boot-health; "
            "sudo -n /usr/local/sbin/anduinos-acceptance-rollback-state "
            f"{shlex.quote(deployment_id)}; "
            "printf 'rollback-health=ok\\n'"
        )

    def _ssh_eventually(
        self,
        vm: QemuVm,
        key: Path,
        command: str,
        *,
        timeout: float = 120,
    ) -> str:
        # SSH does not consume the UART. Keep draining it so firmware or
        # kernel output cannot block QEMU while we wait for the guest.
        # No active serial commands run inside this context.
        assert vm.serial is not None
        with vm.serial.capture_output():
            deadline = time.monotonic() + timeout
            last = ""
            while time.monotonic() < deadline:
                process = getattr(vm, "process", None)
                if process is not None:
                    returncode = process.poll()
                    if returncode is not None:
                        raise TestFailure(
                            "QEMU exited while waiting for SSH control after boot "
                            f"(exit code {returncode})"
                        )
                remaining = deadline - time.monotonic()
                # A restored graphical session can saturate the disposable VM.
                # Allow SSH key exchange and PAM more time than a TCP connect;
                # the overall deadline still bounds a genuinely broken boot.
                attempt_timeout = max(1.0, min(30.0, remaining))
                try:
                    return self._ssh(
                        vm, key, command, timeout=attempt_timeout, capture_serial=False,
                    )
                except (TestFailure, subprocess.TimeoutExpired) as error:
                    last = f"{type(error).__name__}: {error}"
                    time.sleep(2)
            raise TestFailure("SSH control did not become healthy after boot: " + last[-4000:])

    def _ssh(
        self,
        vm: QemuVm,
        key: Path,
        command: str,
        *,
        timeout: float = 60,
        check: bool = True,
        capture_serial: bool = True,
    ) -> str:
        invocation = (
            "ssh",
            "-F",
            "/dev/null",
            "-i",
            str(key),
            "-p",
            str(vm.config.ssh_forward_port),
            "-o",
            "BatchMode=yes",
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "UserKnownHostsFile=/dev/null",
            "-o",
            "ConnectTimeout=10",
            "-o",
            "ConnectionAttempts=1",
            "-o",
            "ServerAliveInterval=5",
            "-o",
            "ServerAliveCountMax=1",
            f"{self.username}@127.0.0.1",
            command,
        )
        # Ordinary SSH checks can also fill the guest UART after boot. Callers
        # already holding the passive reader explicitly leave it in charge.
        assert vm.serial is not None
        with vm.serial.capture_output() if capture_serial else nullcontext():
            result = subprocess.run(
                invocation,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                # A successful helper may return machine-readable JSON. SSH
                # host-key notices belong to diagnostics, not that response.
                stderr=subprocess.PIPE,
                text=True,
                check=False,
                timeout=timeout,
            )
        if check and result.returncode != 0:
            raise TestFailure(
                f"Feature SSH control failed with {result.returncode}:\n"
                + (result.stdout + result.stderr)[-8000:]
            )
        return result.stdout

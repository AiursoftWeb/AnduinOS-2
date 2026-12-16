"""Factory reset (preserve Home, erase Home, power loss, repeat) checks."""

import os
import tempfile
from contextlib import nullcontext

from .context import *  # noqa: F403


def _unconfirmed_checkpoint_probe_command() -> str:
    # The v3 target boots its normal initrd: dracut's checkpoint reaches this
    # boot's journal, but is not guaranteed to be forwarded to the UART.
    # Require both the exact journal event and the durable transaction for
    # this boot before cutting power. Confirmation remains masked meanwhile.
    transaction = "/.snapshots/anduinos-btrfs-snapshots-manager/transactions/pending-rollback.json"
    return (
        "set -e; "
        "sudo -n journalctl -b -t dracut-pre-mount -o cat --no-pager "
        "| grep -Fx 'SNAPSHOTS-MANAGER-CHECKPOINT booted-unconfirmed-recorded'; "
        "sudo -n jq -e --arg boot \"$(cat /proc/sys/kernel/random/boot_id)\" "
        + shlex.quote(
            '.phase == "booted-unconfirmed" and '
            '.checkpoint == "booted-unconfirmed-recorded" and .target_boot_id == $boot'
        ) + " " + shlex.quote(transaction) + " >/dev/null; "
        "test \"$(systemctl show anduinos-btrfs-snapshots-manager-confirm.service "
        "-p LoadState --value)\" = masked; "
        "printf 'unconfirmed-current-boot=verified\\n'"
    )


def _revert_checkpoint_probe_command(protocol=2) -> str:
    history_probe = (
        "jq -e '.phase == \"reverted\" and "
        ".checkpoint == \"reverted-recorded\"' "
        "/.snapshots/anduinos-btrfs-snapshots-manager/"
        "rollback-history/*.json >/dev/null"
    )
    return (
        "set -e; "
        # v3 reboots immediately after recording revert. That initrd never
        # reaches journald; the durable history is the authoritative evidence.
        + ("sudo -n journalctl -b -t dracut-pre-mount -o cat --no-pager "
           "| grep -Fx 'SNAPSHOTS-MANAGER-CHECKPOINT reverted-recorded'; "
           if protocol == 2 else "")
        +
        "sudo -n sh -c " + shlex.quote(history_probe) + "; "
        "printf 'reverted-history=verified\\n'"
    )



class FactoryResetChecks:
    def _exercise_factory_reset_preserve_home(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        self._exercise_factory_reset(
            vm,
            base,
            artifacts,
            suite_id="factory-reset-preserve-home",
            erase_home=False,
            interrupt_after_apply=False,
        )

    def _exercise_factory_reset_erase_home(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        self._exercise_factory_reset(
            vm,
            base,
            artifacts,
            suite_id="factory-reset-erase-home",
            erase_home=True,
            interrupt_after_apply=False,
        )

    def _exercise_factory_reset_power_loss(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        self._exercise_factory_reset(
            vm,
            base,
            artifacts,
            suite_id="factory-reset-power-loss",
            erase_home=True,
            interrupt_after_apply=True,
        )

    def _exercise_factory_reset_repeat(
        self, vm: QemuVm, base: PromotedBase, artifacts: Path,
    ) -> None:
        """Two real UI resets of the same isolated disk, without Internet."""
        if not vm.config.restrict_network:
            raise TestFailure("Repeated factory recovery requires QEMU network isolation")
        (artifacts / "network-isolation.txt").write_text(
            "QEMU user networking: restrict=on; only explicit SSH forwarding allowed.\n",
            encoding="utf-8",
        )
        workloads: list[dict] = []
        for erase_home, name in ((False, "preserve"), (True, "erase")):
            round_artifacts = artifacts / name
            round_artifacts.mkdir()
            self._exercise_factory_reset(
                vm, base, round_artifacts,
                suite_id=f"factory-reset-repeat-{name}",
                erase_home=erase_home, interrupt_after_apply=False,
                workloads=workloads,
            )
        vm.stop()

    def _exercise_factory_reset(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
        *,
        suite_id: str,
        erase_home: bool,
        interrupt_after_apply: bool,
        workloads: list[dict] | None = None,
    ) -> None:
        """Exercise the dedicated factory workflow, including atomic fallback."""

        assert vm.serial is not None and vm.qmp is not None
        root_sentinel = f"/etc/anduinos-acceptance-{suite_id}"
        home_sentinel = f"/home/{self.username}/anduinos-acceptance-{suite_id}"
        remote = f"/run/anduinos-feature-{suite_id}"
        vm.serial.run(f"install -d -m 0777 {shlex.quote(remote)}/evidence")
        self.driver.upload(vm.serial, remote)
        key = self._prepare_power_control(vm, artifacts, remote)
        workload_source = (
            Path(__file__).resolve().parents[2]
            / "assertions/guest/factory_reset_workload.py"
        ).read_text(encoding="utf-8") if workloads is not None else ""
        mutation = (
            "PYTHONPATH=" + shlex.quote(remote) + " python3 -c "
            + shlex.quote(workload_source)
            + " prepare --home " + shlex.quote(home_sentinel + ".d")
            + ' --factory-root "$root_factory"\n'
            if workloads is not None else ""
        )

        prepared = vm.serial.run(
            "set -euo pipefail\n"
            "store=/.snapshots/anduinos-btrfs-snapshots-manager\n"
            "test \"$(findmnt -n -o FSTYPE /)\" = btrfs\n"
            "test \"$(findmnt -n -o FSROOT /)\" = /@root\n"
            "root_factory=$(jq -r 'select(.kind == \"factory\" and "
            ".state == \"ready\" and .pinned == true and .title == \"New OS\") | .id' "
            "\"$store/metadata/\"*.json)\n"
            "home_factory=$(jq -r 'select(.kind == \"factory\" and "
            ".state == \"ready\" and .pinned == true and (.title == \"New OS\" or .title == \"New OS Home\")) | .id' "
            "\"$store/personal/metadata/\"*.json)\n"
            "test \"$(printf '%s\\n' \"$root_factory\" | grep -c .)\" = 1\n"
            "test \"$(printf '%s\\n' \"$home_factory\" | grep -c .)\" = 1\n"
            f"printf 'root mutation must disappear\\n' > {shlex.quote(root_sentinel)}\n"
            f"printf 'home mutation contract\\n' > {shlex.quote(home_sentinel)}\n"
            f"chown {shlex.quote(self.username)}:{shlex.quote(self.username)} "
            f"{shlex.quote(home_sentinel)}\n"
            + mutation +
            # This is fixture setup, not the factory-reset action under test.
            # busctl's implicit 25-second limit can expire during the helper's
            # durable Btrfs sync on a slow host even when creation completes.
            # Call the same product D-Bus method with an explicit bounded wait.
            "personal=$(busctl --system --timeout=180 --json=short call "
            "org.anduinos.BtrfsSnapshotsManager "
            "/org/anduinos/BtrfsSnapshotsManager "
            "org.anduinos.BtrfsSnapshotsManager.Helper "
            "CreatePersonalSnapshot ssb "
            "'Factory reset acceptance Home history' "
            "'Home history retained across rollback' false)\n"
            "test \"$(printf '%s\\n' \"$personal\" | jq -er '.data[0] | booleans | tostring')\" = true\n"
            "personal_id=$(printf '%s\\n' \"$personal\" | jq -er '.data[1] | fromjson | .id')\n"
            f"test -f {shlex.quote(root_sentinel)}\n"
            f"test -f {shlex.quote(home_sentinel)}\n"
            "test -f \"$store/personal/metadata/$personal_id.json\"\n"
            "printf 'factory-root-id=%s\\nfactory-home-id=%s\\n"
            "personal-snapshot-id=%s\\n' "
            "\"$root_factory\" \"$home_factory\" \"$personal_id\"\n"
            "status=$(anduinos-btrfs-snapshots-manager-cli status --json)\n"
            "printf '%s\\n' \"$status\"\n"
            "if printf '%s' \"$status\" | jq -e '.home_rollback_available == true' >/dev/null; then "
            "printf 'home-history-policy=preserve\\n'; fi\n",
            timeout=300,
        )
        (artifacts / "factory-reset-before.txt").write_text(
            prepared.stdout + "\n", encoding="utf-8"
        )
        factory_root_id = _last_value(prepared.stdout, "factory-root-id")
        factory_home_id = _last_value(prepared.stdout, "factory-home-id")
        personal_snapshot_id = _last_value(prepared.stdout, "personal-snapshot-id")
        preserve_history = "home-history-policy=preserve" in prepared.stdout
        if workloads is not None:
            workload = json.loads(_last_value(prepared.stdout, "factory-workload"))
            workload.update(personal_snapshot_id=personal_snapshot_id,
                            factory_root_id=factory_root_id, factory_home_id=factory_home_id)
            if workloads and any(workloads[0][field] != workload[field] for field in
                                 ("factory_root_id", "factory_home_id", "version", "sha256")):
                raise TestFailure("Second reset does not reuse the original factory baseline")
            workloads.append(workload)

        command = [
            "python3",
            f"{remote}/atspi_driver.py",
            "factory-reset-arm",
            "--evidence",
            f"{remote}/evidence",
        ]
        if erase_home:
            command.append("--erase-home")
        armed = _run_with_qmp_key_requests(
            vm,
            # The GUI must belong to the desktop user's session manager so
            # Polkit can reach its real GNOME authentication agent. Merely
            # copying the session bus into a serial runuser process is not
            # equivalent to a desktop launch.
            _desktop_command(self.username, tuple(command), managed=True),
            timeout=300,
            secret_text=self.password,
        )
        (artifacts / "factory-reset-atspi-events.jsonl").write_text(
            armed.stdout + "\n", encoding="utf-8"
        )
        _retrieve_tree(vm.serial, remote, artifacts / "guest-factory-reset-evidence")
        _retrieve_file(
            vm.serial,
            "/tmp/anduinos-factory-reset.stdout",
            artifacts / "factory-reset-app.stdout",
        )
        if armed.returncode != 0:
            raise TestFailure(
                "The dedicated factory-reset UI could not arm recovery:\n"
                + armed.stdout[-8000:]
            )

        protocol = self._armed_recovery_protocol(vm, artifacts)

        if interrupt_after_apply:
            # A normal product boot has no serial console. This fault-only
            # overlay exposes the durable checkpoint and suppresses userspace
            # confirmation for this boot, avoiding a host scheduling race.
            # Do not alter the kernel, initramfs, snapshots, or transaction.
            fault_source = (Path(__file__).resolve().parents[2]
                            / "assertions/guest/recovery_power_loss.py").read_text()
            fault_command = "python3 -c " + shlex.quote(fault_source)
            fault_arch = shlex.quote(vm.config.architecture.value)
            observation = vm.serial.run(
                "set -e; " + fault_command + " prepare " + fault_arch + f" {protocol}"
                + "; grub-script-check /boot/grub/grub.cfg", timeout=30)
            (artifacts / "power-loss-instrumentation.txt").write_text(observation.stdout)

        # Repeated recovery has two round-specific artifact/sentinel names,
        # but both rounds belong to one declared feature suite.
        progress_suite = "factory-reset-repeat" if workloads is not None else suite_id
        self.phase_callback(base.scenario.id, progress_suite, "Rebooting into factory recovery")
        request = self._ssh(
            vm,
            key,
            "sudo -n /usr/local/sbin/anduinos-acceptance-reboot",
        )
        (artifacts / "factory-reset-reboot-request.txt").write_text(
            request + "\n", encoding="utf-8"
        )
        self._wait_for_power_transition(
            vm,
            key,
            artifacts,
            f"{suite_id}-reboot",
            timeout=150,
        )
        vm.stop()
        vm.start(attach_iso=False, phase=f"{suite_id}-apply")
        self._finish_recovery_restart(vm, artifacts, f"{suite_id}-target", protocol)

        if interrupt_after_apply:
            if protocol == 3:
                self._mask_confirmation_for_one_boot(
                    vm, artifacts,
                    int(_last_value(observation.stdout, "target-editor-kernel-line")),
                )
                checkpoint = self._ssh_password_eventually(
                    vm, _unconfirmed_checkpoint_probe_command(),
                    timeout=self.options.boot_timeout_seconds,
                )
                (artifacts / "power-loss-unconfirmed-evidence.txt").write_text(checkpoint)
            else:
                assert vm.serial is not None
                vm.serial.wait_for_text(
                    "SNAPSHOTS-MANAGER-CHECKPOINT booted-unconfirmed-recorded",
                    timeout=self.options.boot_timeout_seconds,
                )
            (artifacts / "factory-reset-power-loss.txt").write_text(
                "QEMU stopped after verifying the durable "
                "booted-unconfirmed-recorded checkpoint.\n",
                encoding="utf-8",
            )
            vm.stop()
            vm.start(attach_iso=False, phase=f"{suite_id}-revert")
            self._finish_recovery_restart(vm, artifacts, f"{suite_id}-fallback", protocol)
            # The fallback boots its original GRUB entry, which does not have
            # the fault-only serial console argument. Read the exact checkpoint
            # from this boot's durable journal and transaction history instead.
            reverted = self._ssh_eventually(
                vm, key, _revert_checkpoint_probe_command(protocol),
                timeout=self.options.boot_timeout_seconds,
            )
            (artifacts / "power-loss-revert-evidence.txt").write_text(reverted)
            restored = self._ssh_eventually(
                vm, key, "set -e; "
                + ("sudo -n " + fault_command + " restore " + fault_arch + "; "
                   if protocol == 2 else "")
                + "sudo -n grub-script-check /boot/grub/grub.cfg",
                timeout=self.options.boot_timeout_seconds)
            (artifacts / "power-loss-instrumentation-restored.txt").write_text(restored)
            # The mask was a boot argument, not a permanent unit override.
            # A clean boot removes it and lets the normal confirmation service
            # reconcile the reverted transaction before the health oracle.
            self._ssh(vm, key, "sudo -n /usr/local/sbin/anduinos-acceptance-reboot")
            self._wait_for_power_transition(vm, key, artifacts,
                                            "power-loss-clean-boot", timeout=150)
            vm.stop()
            vm.start(attach_iso=False, phase="power-loss-clean-boot")
            expected_root = True
            expected_home = True
            expected_history = True
            expected_transaction = "reverted"
        else:
            expected_root = False
            expected_home = not erase_home
            expected_history = preserve_history or not erase_home
            expected_transaction = "confirmed"

        health_command = self._factory_reset_health_command(
            root_sentinel=root_sentinel,
            home_sentinel=home_sentinel,
            personal_snapshot_id=personal_snapshot_id,
            factory_root_id=factory_root_id,
            factory_home_id=factory_home_id,
            root_present=expected_root,
            home_present=expected_home,
            personal_history_present=expected_history,
            transaction=expected_transaction,
        )
        if erase_home and not interrupt_after_apply:
            health = self._ssh_password_eventually(
                vm,
                health_command,
                timeout=self.options.boot_timeout_seconds * 2,
            )
            try:
                self._ssh(vm, key, "true", timeout=20)
            except TestFailure:
                health += "\nold-home-key=absent\n"
            else:
                raise TestFailure(
                    "Factory reset with Home erasure preserved the pre-reset SSH key"
                )
        else:
            health = self._ssh_eventually(
                vm,
                key,
                health_command,
                timeout=self.options.boot_timeout_seconds * 2,
            )
        _validate_factory_reset_health(
            health,
            root_present=expected_root,
            home_present=expected_home,
            personal_history_present=expected_history,
            transaction=expected_transaction,
        )
        (artifacts / "factory-reset-after.txt").write_text(
            health + "\n", encoding="utf-8"
        )
        if workloads is not None:
            # Only after an ordinary boot and successful recovery checks, add
            # a runtime-only serial channel for GDM input and the next round.
            tty = "ttyS0" if vm.config.architecture.value == "amd64" else "ttyAMA0"
            override = ("[Unit]\nConditionPathExists=\nConditionPathExists=/dev/" + tty
                        + "\n[Service]\nTTYPath=/dev/" + tty + "\n")
            setup = (
                "set -e; install -d /run/systemd/system/debug-shell.service.d; "
                "printf %s " + shlex.quote(override)
                + " > /run/systemd/system/debug-shell.service.d/acceptance.conf; "
                f"systemctl stop serial-getty@{tty}.service; "
                "systemctl daemon-reload; systemctl start debug-shell.service"
            )
            setup_command = "sudo -n bash -c " + shlex.quote(setup)
            if erase_home:
                self._ssh_password(vm, setup_command)
            else:
                self._ssh(vm, key, setup_command)
            assert vm.serial is not None
            vm.serial.wait_for_shell(self.options.boot_timeout_seconds)
            _login_gdm(vm, self.username, self.password,
                       timeout=self.options.boot_timeout_seconds)
            (artifacts / "desktop-login.txt").write_text(
                f"graphical-user={_graphical_user(vm.serial)}\n", encoding="utf-8"
            )
            # History browsing requires the real active local user, not the
            # remote control session used to check boot/recovery health.
            # Factory recovery correctly removes helpers added to /usr/local
            # after the factory snapshot. Refresh only the read-only observer
            # in this boot's /run, after product health has already passed.
            vm.serial.run(f"install -d -m 0755 {shlex.quote(remote)}")
            vm.serial.upload(
                self.btrfs_rollback_oracle,
                f"{remote}/btrfs_rollback_oracle.py",
                0o644,
            )
            verify = ("sudo -n env PYTHONPATH=" + shlex.quote(remote)
                      + " python3 -c " + shlex.quote(workload_source))
            verify += " verify --workloads " + shlex.quote(json.dumps(workloads))
            if erase_home:
                verify += " --erase-home"
                evidence = self._ssh_password(vm, verify)
            else:
                evidence = self._ssh(vm, key, verify)
            (artifacts / "factory-workload-after.txt").write_text(
                evidence + "\n", encoding="utf-8"
            )
        vm.screenshot(f"{suite_id}-completed")
        if erase_home and not interrupt_after_apply:
            self._ssh_password(vm, "sync", timeout=180)
        else:
            self._ssh(vm, key, "sync", timeout=180)
        if workloads is None:
            vm.stop()

    @staticmethod
    def _factory_reset_health_command(
        *,
        root_sentinel: str,
        home_sentinel: str,
        personal_snapshot_id: str,
        factory_root_id: str,
        factory_home_id: str,
        root_present: bool,
        home_present: bool,
        personal_history_present: bool,
        transaction: str,
    ) -> str:
        root_test = "test -f" if root_present else "test ! -e"
        home_test = "test -f" if home_present else "test ! -e"
        history_test = "test -f" if personal_history_present else "test ! -e"
        confirmation = (
            "test \"$(systemctl show "
            "anduinos-btrfs-snapshots-manager-confirm.service "
            "-p Result --value)\" = success; "
            "test \"$(systemctl show "
            "anduinos-btrfs-snapshots-manager-confirm.service "
            "-p ExecMainStatus --value)\" = 0; "
            if transaction == "confirmed"
            else ""
        )
        return (
            "set -euo pipefail; "
            "store=/.snapshots/anduinos-btrfs-snapshots-manager; "
            f"factory_root_id={shlex.quote(factory_root_id)}; "
            f"factory_home_id={shlex.quote(factory_home_id)}; "
            f"personal_id={shlex.quote(personal_snapshot_id)}; "
            "test \"$(findmnt -n -o FSTYPE /)\" = btrfs; "
            "test \"$(findmnt -n -o FSROOT /)\" = /@root; "
            f"{root_test} {shlex.quote(root_sentinel)}; "
            f"{home_test} {shlex.quote(home_sentinel)}; "
            f"sudo -n {history_test} \"$store/personal/metadata/$personal_id.json\"; "
            "test -z \"$(sudo -n dpkg --audit)\"; "
            "sudo -n apt-get check >/dev/null; "
            "test -s /boot/grub/grub.cfg; "
            "sudo -n grub-script-check /boot/grub/grub.cfg; "
            "test -s /boot/vmlinuz; test -s /boot/initrd.img; "
            "sudo -n lsinitrd /boot/initrd.img >/dev/null; "
            "systemctl is-active --quiet graphical.target; "
            "systemctl is-active --quiet gdm; "
            "status=$(sudo -n anduinos-btrfs-snapshots-manager-cli status --json); "
            "test \"$(printf '%s' \"$status\" | jq -r '.pending')\" = null; "
            "test \"$(printf '%s' \"$status\" | jq -r --arg id \"$factory_root_id\" "
            "'[.deployments[] | select(.id == $id and .kind == \"factory\" and "
            ".state == \"ready\" and .pinned == true and .title == \"New OS\")] | length')\" = 1; "
            "sudo -n jq -e --arg id \"$factory_home_id\" "
            "'.id == $id and .kind == \"factory\" and .state == \"ready\" and "
            ".pinned == true and (.title == \"New OS\" or .title == \"New OS Home\")' "
            "\"$store/personal/metadata/$factory_home_id.json\" >/dev/null; "
            "sudo -n test -d \"$store/deployments/$factory_root_id/root\"; "
            "sudo -n test -d \"$store/personal/snapshots/$factory_home_id/home\"; "
            "subvolumes=$(sudo -n btrfs subvolume list /); "
            "! printf '%s\\n' \"$subvolumes\" | "
            "grep -Eq '@(root|home)\\.snapshots-manager-(old|new)-'; "
            "recovery_env=/boot/efi/EFI/anduinos/btrfs-snapshots-manager-grubenv; "
            "test -s \"$recovery_env\"; "
            "test -z \"$(sudo -n grub-editenv \"$recovery_env\" list)\"; "
            + confirmation
            + f"printf 'root-sentinel={'present' if root_present else 'absent'}\\n"
            f"home-sentinel={'present' if home_present else 'absent'}\\n"
            f"home-history={'present' if personal_history_present else 'absent'}\\n"
            "factory-root=healthy\\nfactory-home=healthy\\n"
            "recovery-pending=absent\\nbtrfs-staging-roots=absent\\n"
            f"factory-transaction={transaction}\\nfactory-reset-health=ok\\n'"
        )

    def _ssh_password_eventually(
        self,
        vm: QemuVm,
        command: str,
        *,
        timeout: float,
    ) -> str:
        # Clearing Home removes the control key, but password SSH still leaves
        # the UART unread. Drain it throughout retries, as for key-based SSH.
        assert vm.serial is not None
        with vm.serial.capture_output():
            deadline = time.monotonic() + timeout
            last = ""
            while time.monotonic() < deadline:
                process = getattr(vm, "process", None)
                if process is not None and process.poll() is not None:
                    raise TestFailure(
                        "QEMU exited while waiting for password SSH after factory reset"
                    )
                try:
                    return self._ssh_password(
                        vm,
                        command,
                        timeout=max(1.0, min(20.0, deadline - time.monotonic())),
                        capture_serial=False,
                    )
                except (TestFailure, subprocess.TimeoutExpired) as error:
                    last = f"{type(error).__name__}: {error}"
                    time.sleep(2)
            raise TestFailure(
                "Password SSH did not become healthy after factory reset: " + last[-4000:]
            )

    def _ssh_password(
        self,
        vm: QemuVm,
        command: str,
        *,
        timeout: float = 60,
        capture_serial: bool = True,
    ) -> str:
        invocation = (
            "ssh",
            "-F",
            "/dev/null",
            "-p",
            str(vm.config.ssh_forward_port),
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "UserKnownHostsFile=/dev/null",
            "-o",
            "PreferredAuthentications=password",
            "-o",
            "PubkeyAuthentication=no",
            "-o",
            "NumberOfPasswordPrompts=1",
            "-o",
            "ConnectTimeout=10",
            "-o",
            "ConnectionAttempts=1",
            f"{self.username}@127.0.0.1",
            command,
        )
        assert vm.serial is not None
        with tempfile.TemporaryDirectory(prefix="anduinos-factory-askpass-") as directory, (
            vm.serial.capture_output() if capture_serial else nullcontext()
        ):
            askpass = Path(directory) / "askpass"
            askpass.write_text(
                "#!/bin/sh\nprintf '%s\\n' \"$ANDUINOS_ACCEPTANCE_SSH_PASSWORD\"\n",
                encoding="utf-8",
            )
            askpass.chmod(0o700)
            environment = os.environ.copy()
            environment.update(
                {
                    "DISPLAY": environment.get("DISPLAY") or ":0",
                    "SSH_ASKPASS": str(askpass),
                    "SSH_ASKPASS_REQUIRE": "force",
                    "ANDUINOS_ACCEPTANCE_SSH_PASSWORD": self.password,
                }
            )
            result = subprocess.run(
                invocation,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
                timeout=timeout,
                env=environment,
            )
        if result.returncode != 0:
            raise TestFailure(
                f"Factory-reset password SSH failed with {result.returncode}:\n"
                + result.stdout[-8000:]
            )
        return result.stdout

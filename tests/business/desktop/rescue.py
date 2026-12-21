"""Rescue Center boot repair and offline system restoration checks."""

from .context import *  # noqa: F403
from framework.errors import ProtocolError
from framework.grub import boot_iso_with_debug_shell
from framework.model import Architecture


def _validate_rescue_pointer_trace(path: Path, *, required=None) -> None:
    required = required or {
        "rescue-select-installation",
        "rescue-open-snapshots",
        "rescue-select-snapshot",
        "rescue-confirm-restore",
    }
    completed = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        if event.get("event") != "host-qmp-request":
            continue
        if event.get("kind") == "click" and event.get("completed") is True:
            completed.add(str(event.get("request") or ""))
    missing = sorted(required - completed)
    if missing:
        raise TestFailure(
            "Rescue Center was not driven through every required real pointer "
            f"action: missing {missing!r}"
        )



class RescueChecks:
    def _exercise_rescue_boot_repair(self, vm, base, artifacts):
        self._exercise_rescue_boot(vm, base, artifacts, damage="cache")

    def _exercise_rescue_boot_reject_source(self, vm, base, artifacts):
        self._exercise_rescue_boot(vm, base, artifacts, damage="source")

    def _exercise_rescue_boot_mok_enroll(self, vm, base, artifacts):
        """Simulate cleared Secure Boot MOK (BIOS reset / motherboard swap) and recover via Live Rescue Center."""
        assert vm.serial is not None and vm.qmp is not None
        assert vm.config.variables is not None and vm.config.firmware_selection is not None
        remote = "/usr/local/lib/anduinos-rescue-mok-acceptance"
        vm.serial.run(f"install -d -m 0755 {remote}; install -d -m 0777 {remote}/evidence")
        key = self._prepare_power_control(vm, artifacts, remote)
        system_name = vm.serial.run(
            ". /etc/os-release; printf '%s\\n' \"$PRETTY_NAME\""
        ).stdout.strip().splitlines()[-1]
        expected_fp = vm.serial.run(
            "set -euo pipefail\n"
            "cert=/var/lib/anduinos-grub/certificate.der\n"
            "test -s \"$cert\"\n"
            "openssl x509 -inform DER -in \"$cert\" -noout -fingerprint -sha1 "
            "| cut -d= -f2 | tr -d ':' | tr '[:lower:]' '[:upper:]'\n"
        ).stdout.strip().splitlines()[-1]
        if len(expected_fp) != 40:
            raise TestFailure(f"Unexpected target MOK SHA-1 fingerprint: {expected_fp!r}")
        (artifacts / "rescue-mok-expected-fingerprint.txt").write_text(expected_fp + "\n", encoding="utf-8")
        _power_off(vm)

        # Replace OVMF_VARS with a fresh Microsoft-only Secure Boot template:
        # Secure Boot stays enabled, but AnduinOS MOK trust is completely gone.
        shutil.copyfile(vm.config.firmware_selection.variables_template, vm.config.variables)
        vm.config.variables.chmod(0o600)

        vm.start(attach_iso=True, phase="rescue-mok-live")
        assert vm.qmp is not None and vm.serial is not None
        boot_iso_with_debug_shell(
            vm.qmp, vm.serial, base.architecture,
            firmware_delay=self.options.firmware_delay_seconds,
            spice_socket=vm.spice_socket, scratch_dir=artifacts,
        )
        vm.serial.timeout = self.options.command_timeout_seconds
        vm.serial.wait_for_shell(self.options.boot_timeout_seconds)
        preflight = vm.serial.run(
            "set -euo pipefail\n"
            "test -s /run/anduinos-live/environment\n"
            "mokutil --sb-state | grep -Fx 'SecureBoot enabled'\n"
            "enrolled=$(mokutil --list-enrolled 2>/dev/null | tr -d ':' | tr '[:lower:]' '[:upper:]' || true)\n"
            f"! grep -Fq {shlex.quote(expected_fp)} <<< \"$enrolled\"\n"
            "dpkg-query -W -f='${Package} ${Version} ${db:Status-Status}\\n' anduinos-rescue-center\n"
        )
        (artifacts / "rescue-mok-live-preflight.txt").write_text(preflight.stdout, encoding="utf-8")
        self._wait_for_graphical_identity(vm, "live", timeout=self.options.boot_timeout_seconds)
        live_remote = "/run/anduinos-mok-rescue-acceptance"
        vm.serial.run(f"install -d -m 0777 {live_remote}/evidence")
        self.driver.upload(vm.serial, live_remote)
        vm.serial.run(_desktop_command("live", (
            "sh", "-c", "exec setsid --fork anduinos-rescue-center "
            ">/tmp/anduinos-mok-rescue.log 2>&1",
        )))
        trace = artifacts / "rescue-mok-pointer-requests.jsonl"
        diagnosis = _run_with_qmp_key_requests(
            vm, _desktop_command("live", (
                "python3", f"{live_remote}/atspi_driver.py", "rescue-center-mok-enroll",
                "--system-name", system_name, "--expected", "diagnosis",
                "--evidence", f"{live_remote}/evidence",
            ), managed=True), timeout=300, request_trace=trace,
        )
        (artifacts / "rescue-mok-diagnosis-events.jsonl").write_text(diagnosis.stdout, encoding="utf-8")
        vm.screenshot("rescue-mok-live-diagnosis")
        if diagnosis.returncode:
            raise TestFailure("Live MOK diagnosis GUI failed:\n" + diagnosis.stdout[-8000:])

        enrolled = _run_with_qmp_key_requests(
            vm, _desktop_command("live", (
                "python3", f"{live_remote}/atspi_driver.py", "rescue-center-mok-enroll",
                "--system-name", system_name, "--expected", "enroll",
                "--evidence", f"{live_remote}/evidence",
            ), managed=True), timeout=300, request_trace=trace,
        )
        (artifacts / "rescue-mok-ui-events.jsonl").write_text(enrolled.stdout, encoding="utf-8")
        _retrieve_tree(vm.serial, live_remote, artifacts / "rescue-mok-live-evidence")
        vm.screenshot("rescue-mok-gui-result")
        if enrolled.returncode:
            raise TestFailure("Live MOK enrollment GUI failed:\n" + enrolled.stdout[-8000:])
        _validate_rescue_pointer_trace(trace, required={
            "rescue-select-installation", "rescue-open-boot",
            "rescue-enroll-mok", "rescue-confirm-mok",
        })
        queued_check = vm.serial.run(
            "set -euo pipefail\n"
            "pending=$(mokutil --list-new 2>/dev/null | tr -d ':' | tr '[:lower:]' '[:upper:]')\n"
            f"grep -Fq {shlex.quote(expected_fp)} <<< \"$pending\"\n"
            "efibootmgr --verbose | grep -E '^Boot[0-9A-Fa-f]{4}\\*[[:space:]]+AnduinOS[[:space:]]+' "
            "| grep -Fqi '\\\\EFI\\\\AnduinOS\\\\shim'\n"
            "printf 'mok-pending-verified=true\\nnvram-entry-restored=true\\n'\n"
        )
        (artifacts / "rescue-mok-pending-check.txt").write_text(queued_check.stdout, encoding="utf-8")
        _power_off(vm)

        # Boot without ISO: shim launches MokManager so the queued MOK is confirmed via 123456.
        vm.start(attach_iso=False, phase="rescue-mok-manager")
        assert vm.qmp is not None and vm.serial is not None
        try:
            with vm.serial.capture_output():
                delay = self.options.firmware_delay_seconds + (
                    18 if base.architecture is Architecture.ARM64 else 8
                )
                time.sleep(delay)
                vm.screenshot("rescue-mok-manager")
                for key_name, pause in (
                    ("down", 0.5), ("ret", 1.0),
                    ("down", 0.5), ("ret", 1.0),
                    ("down", 0.5), ("ret", 1.0),
                ):
                    vm.qmp.send_key(key_name)
                    time.sleep(pause)
                vm.qmp.type_text("123456", interval=0.08)
                vm.qmp.send_key("ret")
                time.sleep(1)
                vm.qmp.send_key("ret")
                try:
                    vm.wait(180)
                except ProtocolError:
                    vm.screenshot("rescue-mok-manager-timeout")
                    raise TestFailure("MokManager did not reboot after Rescue Center MOK enrollment")
        finally:
            vm.stop()

        # Final normal boot with Secure Boot enabled and no Live ISO attached.
        vm.start(attach_iso=False, phase="rescue-mok-recovered")
        recovered = self._ssh_eventually(
            vm, key,
            "set -euo pipefail; "
            "mokutil --sb-state | grep -Fx 'SecureBoot enabled'; "
            "enrolled=$(mokutil --list-enrolled | tr -d ':' | tr '[:lower:]' '[:upper:]'); "
            f"grep -Fq {shlex.quote(expected_fp)} <<< \"$enrolled\"; "
            "test -z \"$(mokutil --list-new 2>/dev/null)\"; "
            "efibootmgr --verbose | grep -E '^Boot[0-9A-Fa-f]{4}\\*[[:space:]]+AnduinOS[[:space:]]+' "
            "| grep -Fqi '\\\\EFI\\\\AnduinOS\\\\shim'; "
            "systemctl is-active --quiet graphical.target; "
            "printf 'mok-rescue-recovered=true\\n'",
            timeout=self.options.boot_timeout_seconds,
        )
        (artifacts / "rescue-mok-recovered.txt").write_text(recovered + "\n", encoding="utf-8")
        self._login_gdm_over_ssh(vm, key, timeout=120)
        vm.screenshot("rescue-mok-recovered-gnome")
        self._ssh(vm, key, "sudo -n /usr/local/sbin/anduinos-acceptance-poweroff")
        self._wait_for_power_transition(vm, key, artifacts, "rescue-mok-poweroff", timeout=150)
        vm.stop()

    def _exercise_rescue_boot(self, vm, base, artifacts, *, damage):
        """Exercise the ISO's actual boot repair, including independent readback."""
        assert vm.serial is not None and vm.qmp is not None
        remote = "/usr/local/lib/anduinos-rescue-acceptance"
        oracle = self.framework_root / "assertions/guest/rescue_boot.py"
        vm.serial.run(f"install -d -m 0755 {remote}; install -d -m 0777 {remote}/evidence")
        key = self._prepare_power_control(vm, artifacts, remote)
        self.driver.upload(vm.serial, remote)
        vm.serial.upload(oracle, f"{remote}/rescue_boot.py", 0o644)
        system_name = vm.serial.run(
            ". /etc/os-release; printf '%s\\n' \"$PRETTY_NAME\""
        ).stdout.strip().splitlines()[-1]
        # Persist only a read-only verification command for the final normal boot.
        vm.serial.run(
            f"printf '%s ALL=(root) NOPASSWD: /usr/bin/python3 {remote}/rescue_boot.py boot {remote}/before.json\\n' "
            f"{shlex.quote(self.username)} > /etc/sudoers.d/anduinos-rescue-acceptance; "
            "chmod 0440 /etc/sudoers.d/anduinos-rescue-acceptance; "
            "visudo -cf /etc/sudoers.d/anduinos-rescue-acceptance"
        )
        injected = vm.serial.run(
            f"python3 {remote}/rescue_boot.py {damage} {remote}/before.json", timeout=180,
        )
        (artifacts / "rescue-boot-injection.txt").write_text(injected.stdout)
        _retrieve_file(vm.serial, f"{remote}/before.json", artifacts / "rescue-boot-before.json")
        vm.screenshot("rescue-boot-fault-injected")
        _power_off(vm)

        vm.start(attach_iso=True, phase="rescue-boot-live")
        assert vm.qmp is not None and vm.serial is not None
        boot_iso_with_debug_shell(
            vm.qmp, vm.serial, base.architecture,
            firmware_delay=self.options.firmware_delay_seconds,
            spice_socket=vm.spice_socket, scratch_dir=artifacts,
        )
        vm.serial.timeout = self.options.command_timeout_seconds
        vm.serial.wait_for_shell(self.options.boot_timeout_seconds)
        preflight = vm.serial.run(
            "set -e; test -s /run/anduinos-live/environment; "
            "mokutil --sb-state | grep -Fx 'SecureBoot enabled'; "
            "dpkg-query -W -f='${Package} ${Version} ${db:Status-Status}\\n' "
            "anduinos-rescue-center anduinos-secureboot-toolkit; "
            "test -x /usr/bin/anduinos-rescue-center"
        )
        (artifacts / "rescue-boot-live-packages.txt").write_text(preflight.stdout)
        self._wait_for_graphical_identity(vm, "live", timeout=self.options.boot_timeout_seconds)
        live_remote = "/run/anduinos-boot-rescue-acceptance"
        vm.serial.run(f"install -d -m 0777 {live_remote}/evidence")
        self.driver.upload(vm.serial, live_remote)
        vm.serial.upload(oracle, f"{live_remote}/rescue_boot.py", 0o644)
        vm.serial.upload(artifacts / "rescue-boot-before.json", f"{live_remote}/before.json", 0o644)
        vm.serial.run(_desktop_command("live", (
            "sh", "-c", "exec setsid --fork anduinos-rescue-center "
            ">/tmp/anduinos-boot-rescue.log 2>&1",
        )))
        expected = "Boot repair finished" if damage == "cache" else "Boot repair failed"
        trace = artifacts / "rescue-boot-pointer-requests.jsonl"
        diagnosis = _run_with_qmp_key_requests(
            vm, _desktop_command("live", (
                "python3", f"{live_remote}/atspi_driver.py", "rescue-center-boot",
                "--system-name", system_name, "--expected", "diagnosis",
                "--evidence", f"{live_remote}/evidence",
            ), managed=True), timeout=300, request_trace=trace,
        )
        (artifacts / "rescue-boot-diagnosis-events.jsonl").write_text(diagnosis.stdout)
        vm.screenshot("rescue-boot-live-diagnosis")
        if diagnosis.returncode:
            raise TestFailure("Live boot diagnosis GUI failed:\n" + diagnosis.stdout[-8000:])
        result = _run_with_qmp_key_requests(
            vm, _desktop_command("live", (
                "python3", f"{live_remote}/atspi_driver.py", "rescue-center-boot",
                "--system-name", system_name, "--expected", expected,
                "--evidence", f"{live_remote}/evidence",
            ), managed=True), timeout=1200, request_trace=trace,
        )
        (artifacts / "rescue-boot-ui-events.jsonl").write_text(result.stdout)
        _retrieve_tree(vm.serial, live_remote, artifacts / "rescue-boot-live-evidence")
        vm.screenshot("rescue-boot-gui-result")
        if result.returncode:
            raise TestFailure("Live boot repair GUI failed:\n" + result.stdout[-8000:])
        _validate_rescue_pointer_trace(trace, required={
            "rescue-select-installation", "rescue-open-boot",
            "rescue-rebuild-boot", "rescue-confirm-boot",
        })
        verified = vm.serial.run(
            f"python3 {live_remote}/rescue_boot.py live {live_remote}/before.json", timeout=180,
        )
        (artifacts / "rescue-boot-independent-readback.txt").write_text(verified.stdout)
        _power_off(vm)
        if damage == "source":
            return

        # Keep the same firmware variables, remove ISO, and let normal BootOrder
        # select the disk. No file picker, BootNext, GRUB injection or repair here.
        vm.start(attach_iso=False, phase="rescue-boot-repaired")
        booted = self._ssh_eventually(
            vm, key,
            f"sudo -n /usr/bin/python3 {remote}/rescue_boot.py boot {remote}/before.json",
            timeout=self.options.boot_timeout_seconds,
        )
        (artifacts / "rescue-boot-vendor-startup.txt").write_text(booted)
        self._login_gdm_over_ssh(vm, key, timeout=120)
        desktop_environment = (
            'export XDG_RUNTIME_DIR=/run/user/$(id -u); '
            'export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus; '
            'export WAYLAND_DISPLAY=$(find "$XDG_RUNTIME_DIR" -maxdepth 1 '
            '-type s -name "wayland-[0-9]*" -printf "%f\\n" | head -n1); '
        )
        desktop_service = (
            'systemd-run --user --collect --quiet '
            '--setenv=XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" '
            '--setenv=DBUS_SESSION_BUS_ADDRESS="$DBUS_SESSION_BUS_ADDRESS" '
            '--setenv=WAYLAND_DISPLAY="$WAYLAND_DISPLAY" '
        )
        # Keep the real window in its own desktop service, so completion of
        # the read-only driver does not close it before the host screenshot.
        self._ssh(vm, key, desktop_environment + desktop_service +
                  'anduinos-driver-center --page secure-boot')
        ui = self._ssh(vm, key, desktop_environment + desktop_service + '--wait --pipe ' +
            f'python3 {remote}/atspi_driver.py secure-boot-green --evidence {remote}/evidence',
            timeout=180, check=False)
        (artifacts / "rescue-boot-health-ui.jsonl").write_text(ui)
        tree = self._ssh(vm, key, f"cat {remote}/evidence/secure-boot-accessibility.txt")
        (artifacts / "rescue-boot-health-accessibility.txt").write_text(tree)
        vm.screenshot("rescue-boot-six-green")
        if not any(line.startswith('{"event": "secure-boot-green"') for line in ui.splitlines()):
            raise TestFailure("Repaired boot did not show six healthy rows:\n" + ui[-8000:])
        self._ssh(vm, key, "sudo -n /usr/local/sbin/anduinos-acceptance-poweroff")
        self._wait_for_power_transition(vm, key, artifacts, "rescue-boot-poweroff", timeout=150)
        vm.stop()

    def _exercise_rescue_center_offline_restore(
        self,
        vm: QemuVm,
        base: PromotedBase,
        artifacts: Path,
    ) -> None:
        """Damage an installed desktop and restore it from the real Live ISO."""

        assert vm.serial is not None and vm.qmp is not None
        suite_id = "rescue-center-offline-restore"
        title = "Rescue Center acceptance baseline"
        root_sentinel = "/etc/anduinos-rescue-center-damaged"
        home_sentinel = f"/home/{self.username}/anduinos-rescue-home-survives"
        remote = "/run/anduinos-feature-rescue-center"
        vm.serial.run(f"install -d -m 0777 {remote}")
        key = self._prepare_power_control(vm, artifacts, remote)
        system_name = vm.serial.run(
            ". /etc/os-release; printf '%s\\n' \"$PRETTY_NAME\""
        ).stdout.strip().splitlines()[-1]
        if not system_name:
            raise TestFailure("The installed system has no PRETTY_NAME")

        created = vm.serial.run(
            "set -euo pipefail\n"
            "test \"$(findmnt -n -o FSTYPE /)\" = btrfs\n"
            "test \"$(findmnt -n -o FSROOT /)\" = /@root\n"
            "test -x /usr/bin/gnome-shell\n"
            "! dpkg-query -W -f='${db:Status-Abbrev}' anduinos-rescue-center "
            "2>/dev/null | grep -q '^ii '\n"
            "anduinos-btrfs-snapshots-manager-cli create --json "
            f"{shlex.quote(title)} "
            f"{shlex.quote('Baseline for Live Rescue Center acceptance')}\n",
            timeout=300,
        )
        deployment = _json_object(created.stdout)
        deployment_id = str(
            deployment.get("id") or deployment.get("deployment_id") or ""
        )
        if not re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
            deployment_id,
        ):
            raise TestFailure("Rescue baseline did not return a deployment ID")
        (artifacts / "rescue-baseline-created.json").write_text(
            created.stdout + "\n", encoding="utf-8"
        )

        damaged = vm.serial.run(
            "set -euo pipefail\n"
            f"printf '%s\\n' 'root damage must disappear' > {root_sentinel}\n"
            f"printf '%s\\n' 'home data must survive rescue' > {home_sentinel}\n"
            f"chown {shlex.quote(self.username)}:{shlex.quote(self.username)} "
            f"{home_sentinel}\n"
            "dpkg --force-depends --remove gnome-shell\n"
            "! dpkg-query -W -f='${db:Status-Abbrev}' gnome-shell "
            "2>/dev/null | grep -q '^ii '\n"
            "test ! -e /usr/bin/gnome-shell\n"
            f"test -f {root_sentinel}\n"
            f"test -f {home_sentinel}\n"
            "sync\n"
            "printf 'critical-package=gnome-shell\\n'\n"
            "printf 'desktop-damage=package-removed\\n'\n"
            f"printf 'deployment-id=%s\\n' {shlex.quote(deployment_id)}\n"
        )
        (artifacts / "rescue-damaged-system.txt").write_text(
            damaged.stdout + "\n", encoding="utf-8"
        )
        _power_off(vm)

        self.phase_callback(
            base.scenario.id,
            suite_id,
            "Proving the damaged installation cannot start GNOME",
        )
        vm.start(attach_iso=False, phase="rescue-damaged-boot")
        broken = self._ssh_eventually(
            vm,
            key,
            "set -euo pipefail; "
            "! dpkg-query -W -f='${db:Status-Abbrev}' gnome-shell "
            "2>/dev/null | grep -q '^ii '; "
            "test ! -e /usr/bin/gnome-shell; "
            "sleep 15; "
            "! pgrep -x gnome-shell >/dev/null; "
            "printf 'critical-package=absent\\n"
            "graphical-shell=unavailable\\n'",
            timeout=self.options.boot_timeout_seconds,
        )
        (artifacts / "rescue-damaged-boot.txt").write_text(
            broken + "\n", encoding="utf-8"
        )
        vm.screenshot("rescue-damaged-boot")
        self._ssh(
            vm,
            key,
            "sudo -n /usr/local/sbin/anduinos-acceptance-poweroff",
        )
        self._wait_for_power_transition(
            vm,
            key,
            artifacts,
            "rescue-damaged-poweroff",
            timeout=150,
        )
        vm.stop()

        self.phase_callback(
            base.scenario.id,
            suite_id,
            "Booting the Live ISO and restoring the damaged installation",
        )
        vm.start(attach_iso=True, phase="rescue-live")
        assert vm.qmp is not None and vm.serial is not None
        boot_iso_with_debug_shell(
            vm.qmp,
            vm.serial,
            base.architecture,
            firmware_delay=self.options.firmware_delay_seconds,
            spice_socket=vm.spice_socket,
            scratch_dir=artifacts,
        )
        vm.serial.timeout = self.options.command_timeout_seconds
        vm.serial.wait_for_shell(self.options.boot_timeout_seconds)
        live_preflight = vm.serial.run(
            "set -euo pipefail\n"
            "test -s /run/anduinos-live/environment\n"
            "dpkg-query -W -f='${db:Status-Abbrev} ${Version}\\n' "
            "anduinos-rescue-center | grep '^ii '\n"
            "test -x /usr/bin/anduinos-rescue-center\n"
            "helper=/usr/libexec/anduinos-rescue-center-live-helper\n"
            "test -x \"$helper\"\n"
            "probe=$(\"$helper\" probe)\n"
            "printf 'probe=%s\\n' \"$probe\"\n"
            "test \"$(printf '%s' \"$probe\" | jq '[.disks[].partitions[] "
            "| select(.os_kind == \"anduinos\")] | length')\" = 1\n"
            "printf 'live-rescue-preflight=ready\\n'\n",
            timeout=300,
        )
        (artifacts / "rescue-live-preflight.txt").write_text(
            live_preflight.stdout + "\n", encoding="utf-8"
        )
        live_user = "live"
        session = self._wait_for_graphical_identity(
            vm, live_user, timeout=self.options.boot_timeout_seconds,
        )
        (artifacts / "rescue-live-session.txt").write_text(
            session + "\n", encoding="utf-8"
        )
        live_remote = "/run/anduinos-live-rescue-acceptance"
        vm.serial.run(f"install -d -m 0777 {live_remote}/evidence")
        self.driver.upload(vm.serial, live_remote)
        launched = vm.serial.run(
            _desktop_command(
                live_user,
                (
                    "sh",
                    "-c",
                    "exec setsid --fork anduinos-rescue-center "
                    ">/tmp/anduinos-rescue-center-acceptance.log 2>&1",
                ),
            ),
            timeout=120,
        )
        (artifacts / "rescue-center-launch.txt").write_text(
            launched.stdout + "\n", encoding="utf-8"
        )
        pointer_trace = artifacts / "rescue-center-pointer-requests.jsonl"
        driver_command = _desktop_command(
            live_user,
            (
                "python3",
                f"{live_remote}/atspi_driver.py",
                "rescue-center-offline-restore",
                "--expected",
                title,
                "--system-name",
                system_name,
                "--evidence",
                f"{live_remote}/evidence",
            ),
            managed=True,
        )
        restored_by_ui = _run_with_qmp_key_requests(
            vm,
            driver_command,
            timeout=1200,
            request_trace=pointer_trace,
        )
        (artifacts / "rescue-center-ui-events.jsonl").write_text(
            restored_by_ui.stdout + "\n", encoding="utf-8"
        )
        _retrieve_tree(
            vm.serial,
            live_remote,
            artifacts / "guest-rescue-center-evidence",
        )
        if restored_by_ui.returncode != 0:
            raise TestFailure(
                "The Rescue Center GUI could not restore the damaged system:\n"
                + restored_by_ui.stdout[-8000:]
            )
        _validate_rescue_pointer_trace(pointer_trace)
        vm.screenshot("rescue-live-after-restore")
        _power_off(vm)

        self.phase_callback(
            base.scenario.id,
            suite_id,
            "Booting the restored installation and verifying GNOME",
        )
        vm.start(attach_iso=False, phase="rescue-restored")
        restored = self._ssh_eventually(
            vm,
            key,
            "set -euo pipefail; "
            "systemctl is-active --quiet graphical.target; "
            "systemctl is-active --quiet gdm; "
            "test \"$(dpkg-query -W -f='${db:Status-Abbrev}' gnome-shell)\" = 'ii '; "
            "test -x /usr/bin/gnome-shell; "
            f"test ! -e {shlex.quote(root_sentinel)}; "
            f"test \"$(cat {shlex.quote(home_sentinel)})\" = "
            "'home data must survive rescue'; "
            "! dpkg-query -W -f='${db:Status-Abbrev}' anduinos-rescue-center "
            "2>/dev/null | grep -q '^ii '; "
            "test \"$(findmnt -n -o FSTYPE /)\" = btrfs; "
            "test \"$(findmnt -n -o FSROOT /)\" = /@root; "
            "sudo -n /usr/local/sbin/anduinos-acceptance-rescue-state "
            f"{shlex.quote(deployment_id)}; "
            "sudo -n /usr/local/sbin/anduinos-acceptance-package-health; "
            "printf 'root-repaired=yes\\nhome-preserved=yes\\n"
            "offline-transaction=archived\\ngraphical-boot=ready\\n'",
            timeout=self.options.boot_timeout_seconds * 2,
        )
        (artifacts / "rescue-restored-system.txt").write_text(
            restored + "\n", encoding="utf-8"
        )
        self._login_gdm_over_ssh(vm, key, timeout=120)
        vm.screenshot("rescue-restored-gnome")
        self._ssh(vm, key, "sync")
        vm.stop()

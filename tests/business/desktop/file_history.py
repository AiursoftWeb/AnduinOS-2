"""Black-box acceptance checks for File Time Machine, Nautilus File History, and @root System History."""

from .context import *  # noqa: F403


class FileHistoryChecks:
    _FILE_HISTORY_HELPER = "/usr/local/lib/anduinos-acceptance/file_history_workload.py"
    _HOME_SNAPSHOT_TITLE = "Acceptance File Time Machine baseline"
    _HOME_EDITED_REL = "anduinos-acceptance-file-history/edited.txt"
    _SYSTEM_SENTINEL = "/etc/anduinos-acceptance-system-history.conf"

    def _ensure_file_history_workload(self, vm: QemuVm, remote: str) -> None:
        assert vm.serial is not None
        helper_dir = str(Path(self._FILE_HISTORY_HELPER).parent)
        vm.serial.run(
            f"install -d -m 0755 {shlex.quote(helper_dir)} && "
            f"install -d -m 0777 {shlex.quote(remote)}/evidence"
        )
        self.driver.upload(vm.serial, remote)
        vm.serial.upload(
            self.framework_root / "assertions/guest/file_history_workload.py",
            self._FILE_HISTORY_HELPER,
            0o755,
        )

    def _stop_file_history_apps(self, vm: QemuVm) -> None:
        assert vm.serial is not None
        # Note: Linux /proc/<pid>/comm truncates process names to 15 chars, so
        # `pkill -x anduinos-btrfs-snapshots-manager` would never match. Match
        # the full executable path via `-f` instead so stale GApplication
        # windows cannot bleed across checks.
        vm.serial.run(
            _desktop_command(
                self.username,
                ("pkill", "-f", "/usr/bin/anduinos-btrfs-snapshots-manager"),
            ),
            timeout=30,
            check=False,
        )
        vm.serial.run(
            _desktop_command(self.username, ("pkill", "-x", "nautilus")),
            timeout=30,
            check=False,
        )
        vm.serial.run("sleep 0.5", timeout=15, check=False)

    def _exercise_btrfs_file_time_machine(
        self, vm: QemuVm, base: PromotedBase, artifacts: Path
    ) -> None:
        """Create a Home snapshot, delete a file, and recover it via Deleted Across History."""

        assert vm.serial is not None and vm.qmp is not None
        remote = "/run/anduinos-feature-file-time-machine"
        self._ensure_file_history_workload(vm, remote)
        self._stop_file_history_apps(vm)

        prepared = vm.serial.run(
            f"python3 {shlex.quote(self._FILE_HISTORY_HELPER)} prepare-home {shlex.quote(self.username)}",
            timeout=300,
        )
        (artifacts / "file-time-machine-before.json").write_text(
            prepared.stdout + "\n", encoding="utf-8"
        )

        command = _desktop_command(
            self.username,
            (
                "python3",
                f"{remote}/atspi_driver.py",
                "btrfs-file-time-machine",
                "--expected",
                self._HOME_SNAPSHOT_TITLE,
                "--evidence",
                f"{remote}/evidence",
            ),
            managed=True,
        )
        result = _run_with_qmp_key_requests(
            vm,
            command,
            timeout=300,
            secret_text=self.password,
        )
        (artifacts / "file-time-machine-atspi-events.jsonl").write_text(
            result.stdout + "\n", encoding="utf-8"
        )
        _retrieve_tree(vm.serial, remote, artifacts / "guest-file-time-machine-evidence")
        _retrieve_file(
            vm.serial,
            "/tmp/anduinos-snapshots-manager.stdout",
            artifacts / "file-time-machine-app.stdout",
        )
        if result.returncode != 0:
            raise TestFailure(
                "File Time Machine GUI recovery failed:\n" + result.stdout[-8000:]
            )
        _validate_file_time_machine_events(result.stdout, self._HOME_SNAPSHOT_TITLE)
        verified = vm.serial.run(
            f"python3 {shlex.quote(self._FILE_HISTORY_HELPER)} verify-time-machine",
            timeout=120,
        )
        (artifacts / "file-time-machine-after.txt").write_text(
            verified.stdout + "\n", encoding="utf-8"
        )
        if "file-time-machine=verified" not in verified.stdout.splitlines():
            raise TestFailure("File Time Machine outcome was not verified")
        vm.screenshot("btrfs-file-time-machine")
        self._stop_file_history_apps(vm)

    def _exercise_nautilus_file_history(
        self, vm: QemuVm, base: PromotedBase, artifacts: Path
    ) -> None:
        """Open Previous Versions… from Nautilus's context menu and Restore as Copy."""

        assert vm.serial is not None and vm.qmp is not None
        remote = "/run/anduinos-feature-nautilus-file-history"
        self._ensure_file_history_workload(vm, remote)
        self._stop_file_history_apps(vm)
        vm.serial.run(
            "test -f /usr/local/lib/anduinos-acceptance/file-history.json "
            f"|| python3 {shlex.quote(self._FILE_HISTORY_HELPER)} prepare-home {shlex.quote(self.username)}",
            timeout=300,
        )

        command = _desktop_command(
            self.username,
            (
                "python3",
                f"{remote}/atspi_driver.py",
                "nautilus-file-history",
                "--filename",
                self._HOME_EDITED_REL,
                "--evidence",
                f"{remote}/evidence",
            ),
            managed=True,
        )
        result = _run_with_qmp_key_requests(
            vm,
            command,
            timeout=300,
            secret_text=self.password,
        )
        (artifacts / "nautilus-file-history-atspi-events.jsonl").write_text(
            result.stdout + "\n", encoding="utf-8"
        )
        _retrieve_tree(vm.serial, remote, artifacts / "guest-nautilus-file-history-evidence")
        _retrieve_file(
            vm.serial,
            "/tmp/anduinos-nautilus.stdout",
            artifacts / "nautilus-file-history-nautilus.stdout",
        )
        if result.returncode != 0:
            raise TestFailure(
                "Nautilus File History context menu workflow failed:\n"
                + result.stdout[-8000:]
            )
        _validate_nautilus_file_history_events(
            result.stdout,
            self.username,
            self._HOME_EDITED_REL,
        )
        verified = vm.serial.run(
            f"python3 {shlex.quote(self._FILE_HISTORY_HELPER)} verify-nautilus-history",
            timeout=120,
        )
        (artifacts / "nautilus-file-history-after.txt").write_text(
            verified.stdout + "\n", encoding="utf-8"
        )
        if "nautilus-file-history=verified" not in verified.stdout.splitlines():
            raise TestFailure("Nautilus File History outcome was not verified")
        vm.screenshot("nautilus-file-history")
        self._stop_file_history_apps(vm)

    def _exercise_btrfs_system_file_history(
        self, vm: QemuVm, base: PromotedBase, artifacts: Path
    ) -> None:
        """Open @root System File History via Nautilus + Polkit and verify read-only boundary."""

        assert vm.serial is not None and vm.qmp is not None
        remote = "/run/anduinos-feature-system-file-history"
        self._ensure_file_history_workload(vm, remote)
        self._stop_file_history_apps(vm)

        prepared = vm.serial.run(
            f"python3 {shlex.quote(self._FILE_HISTORY_HELPER)} prepare-system",
            timeout=300,
        )
        (artifacts / "system-file-history-before.json").write_text(
            prepared.stdout + "\n", encoding="utf-8"
        )

        command = _desktop_command(
            self.username,
            (
                "python3",
                f"{remote}/atspi_driver.py",
                "btrfs-system-file-history",
                "--filename",
                self._SYSTEM_SENTINEL,
                "--evidence",
                f"{remote}/evidence",
            ),
            managed=True,
        )
        result = _run_with_qmp_key_requests(
            vm,
            command,
            timeout=300,
            secret_text=self.password,
        )
        (artifacts / "system-file-history-atspi-events.jsonl").write_text(
            result.stdout + "\n", encoding="utf-8"
        )
        _retrieve_tree(vm.serial, remote, artifacts / "guest-system-file-history-evidence")
        _retrieve_file(
            vm.serial,
            "/tmp/anduinos-snapshots-manager.stdout",
            artifacts / "system-file-history-app.stdout",
        )
        if result.returncode != 0:
            raise TestFailure(
                "@root System File History inspection failed:\n" + result.stdout[-8000:]
            )
        _validate_system_file_history_events(result.stdout, self._SYSTEM_SENTINEL)
        verified = vm.serial.run(
            f"python3 {shlex.quote(self._FILE_HISTORY_HELPER)} verify-system-history",
            timeout=120,
        )
        (artifacts / "system-file-history-after.txt").write_text(
            verified.stdout + "\n", encoding="utf-8"
        )
        if "system-file-history=verified" not in verified.stdout.splitlines():
            raise TestFailure("@root System File History outcome was not verified")
        vm.screenshot("btrfs-system-file-history")
        self._stop_file_history_apps(vm)

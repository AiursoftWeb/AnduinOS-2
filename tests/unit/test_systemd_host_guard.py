"""Guardrails requiring a booted systemd host during ISO rootfs assembly."""

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]


class SystemdHostGuardTests(unittest.TestCase):
    def test_makefile_bootstrap_requires_systemd_runtime_directory(self) -> None:
        makefile = (ROOT / "makefile").read_text(encoding="utf-8")
        bootstrap = makefile.split("bootstrap:", 1)[1].split("menuconfig:", 1)[0]
        self.assertIn("[ ! -d /run/systemd/system ]", bootstrap)
        self.assertIn("exit 1", bootstrap)

    def test_build_mount_folders_verifies_systemd_runtime_inside_chroot(self) -> None:
        build = (ROOT / "build.sh").read_text(encoding="utf-8")
        mount_fn = build.split("function mount_folders()", 1)[1].split(
            "function setup_apt()", 1
        )[0]
        bind_pos = mount_fn.index("sudo mount --bind /run new_building_os/run")
        check_pos = mount_fn.index("[ ! -d new_building_os/run/systemd/system ]")
        self.assertGreater(check_pos, bind_pos)
        self.assertIn("exit 1", mount_fn[check_pos:])

    def test_host_check_mod_rejects_chroot_without_systemd_runtime(self) -> None:
        script = (ROOT / "mods/00-check-host-mod/install.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn("[ ! -d /run/systemd/system ]", script)
        self.assertIn("exit 1", script)


if __name__ == "__main__":
    unittest.main()

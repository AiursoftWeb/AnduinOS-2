"""Deployment of the modular AT-SPI driver into a disposable guest."""

from dataclasses import dataclass
import hashlib
from pathlib import Path
import shlex
import tarfile
import tempfile


GUEST_DRIVER_CACHE_DIR = "/run/anduinos-acceptance-driver-cache"


@dataclass(frozen=True)
class GuestUiDriver:
    source: Path

    @property
    def entry_point(self) -> Path:
        return self.source / "atspi_driver.py"

    def upload(self, console, remote_directory: str) -> None:
        """Upload the entry point and its sibling ``ui`` package.

        The compressed driver archive is cached by exact SHA-256 inside the
        guest's ephemeral ``/run`` tmpfs so repeat uploads within the same VM
        boot extract locally in milliseconds without re-sending over serial or
        writing to the target disk.
        """

        package = self.source / "ui"
        modules = sorted(package.glob("*.py"))
        if not self.entry_point.is_file() or not modules:
            raise FileNotFoundError("The packaged AT-SPI guest driver is incomplete")
        remote = shlex.quote(remote_directory)
        cache_dir = shlex.quote(GUEST_DRIVER_CACHE_DIR)
        with tempfile.TemporaryDirectory(prefix="anduinos-guest-driver-") as directory:
            archive = Path(directory) / "driver.tar.xz"
            with tarfile.open(archive, "w:xz") as bundle:
                for source in (self.entry_point, *modules):
                    name = source.relative_to(self.source).as_posix()
                    info = bundle.gettarinfo(str(source), arcname=name)
                    info.mode = 0o755 if source == self.entry_point else 0o644
                    info.mtime = 0
                    info.uid = 0
                    info.gid = 0
                    info.uname = "root"
                    info.gname = "root"
                    with source.open("rb") as stream:
                        bundle.addfile(info, stream)
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            cache_path = f"{GUEST_DRIVER_CACHE_DIR}/{digest}.tar.xz"
            quoted_cache = shlex.quote(cache_path)
            probe = console.run(
                "set -euo pipefail\n"
                f"install -d -m 0755 {remote}/ui {cache_dir}\n"
                f"if [ -f {quoted_cache} ] && "
                f'[ "$(sha256sum {quoted_cache} | cut -d\' \' -f1)" = "{digest}" ]; then\n'
                f"    tar --no-same-owner -xJf {quoted_cache} -C {remote}\n"
                "    printf 'driver-cache=hit\\n'\n"
                "else\n"
                "    printf 'driver-cache=miss\\n'\n"
                "fi"
            )
            stdout = getattr(probe, "stdout", "")
            if isinstance(stdout, str) and "driver-cache=hit" in stdout:
                return
            console.upload(archive, cache_path, 0o644)
            console.run(
                f"tar --no-same-owner -xJf {quoted_cache} -C {remote}"
            )

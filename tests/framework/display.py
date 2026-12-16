"""Host-driven SPICE display resizing for KVM/virtio desktop acceptance."""

from __future__ import annotations

import os
import select
import shutil
import signal
import subprocess
import time
from pathlib import Path

from .errors import ConfigurationError, TestFailure
from .process_lifecycle import parent_death_preexec


def headless_spice_environment(
    artifacts: Path, environment: dict[str, str]
) -> dict[str, str]:
    """Keep SPICE's implicit volume probes away from the host sound server."""

    # spice-gtk 0.42 probes host volume even with enable-audio=false. In a
    # headless session, ALSA's PipeWire fallback can block its main loop and
    # prevent display/cursor events. Give only this client a null PCM device;
    # the guest display, input and resolution assertions remain unchanged.
    artifacts.mkdir(parents=True, exist_ok=True)
    configuration = artifacts / "spice-alsa.conf"
    configuration.write_text("pcm.!default { type null }\n", encoding="utf-8")
    return {**environment, "ALSA_CONFIG_PATH": str(configuration)}


class SpiceDisplayController:
    """Run a real SPICE GTK client on a private X server and resize it."""

    def __init__(self, socket_path: Path, artifacts: Path):
        self.socket_path = socket_path
        self.artifacts = artifacts
        self.display = ""
        self.environment = dict(os.environ)
        self.xvfb: subprocess.Popen[bytes] | None = None
        self.viewer: subprocess.Popen[bytes] | None = None
        self.window: str | None = None
        self._viewer_log = None
        self._xvfb_log = None

    @staticmethod
    def required_commands() -> tuple[str, ...]:
        return ("Xvfb", "dbus-run-session", "remote-viewer", "xdotool")

    @classmethod
    def validate_dependencies(cls) -> None:
        missing = [item for item in cls.required_commands() if shutil.which(item) is None]
        if missing:
            raise ConfigurationError(
                "Desktop resolution gate requires: " + ", ".join(missing)
            )

    def start(self) -> None:
        self.validate_dependencies()
        self.environment = headless_spice_environment(self.artifacts, self.environment)
        self._xvfb_log = (self.artifacts / "spice-xvfb.log").open("wb")
        read_fd, write_fd = os.pipe()
        try:
            self.xvfb = subprocess.Popen(
                (
                    "Xvfb",
                    "-displayfd",
                    str(write_fd),
                    "-screen",
                    "0",
                    "1920x1200x24",
                    "-nolisten",
                    "tcp",
                ),
                stdin=subprocess.DEVNULL,
                stdout=self._xvfb_log,
                stderr=subprocess.STDOUT,
                pass_fds=(write_fd,),
                process_group=0,
                preexec_fn=parent_death_preexec(),
            )
            os.close(write_fd)
            write_fd = -1
            display_number = self._read_display_fd(read_fd, 15.0)
        except Exception:
            if write_fd >= 0:
                os.close(write_fd)
            os.close(read_fd)
            self.stop()
            raise
        os.close(read_fd)
        self.display = f":{display_number}"
        self.environment["DISPLAY"] = self.display
        x_socket = Path("/tmp/.X11-unix") / f"X{display_number}"
        self._wait_for(lambda: x_socket.exists(), 15, "private X server")
        self._wait_for(lambda: self.socket_path.exists(), 15, "QEMU SPICE socket")
        self._viewer_log = (self.artifacts / "spice-viewer.log").open("wb")
        connection = self.artifacts / "spice-connection.vv"
        connection.write_text(
            "[virt-viewer]\n"
            "type=spice\n"
            f"unix-path={self.socket_path}\n"
            "delete-this-file=0\n",
            encoding="utf-8",
        )
        self.viewer = subprocess.Popen(
            (
                "dbus-run-session",
                "--",
                "env",
                "GDK_BACKEND=x11",
                "remote-viewer",
                "--title",
                "AnduinOS acceptance display",
                "--zoom",
                "100",
                "--auto-resize=always",
                "--spice-disable-audio",
                "--spice-disable-usbredir",
                str(connection),
            ),
            env=self.environment,
            stdin=subprocess.DEVNULL,
            stdout=self._viewer_log,
            stderr=subprocess.STDOUT,
            process_group=0,
            preexec_fn=parent_death_preexec(),
        )
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self.viewer.poll() is not None:
                raise TestFailure("remote-viewer exited before opening the SPICE display")
            result = subprocess.run(
                (
                    "xdotool",
                    "search",
                    "--onlyvisible",
                    "--name",
                    "AnduinOS acceptance display",
                ),
                env=self.environment,
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=5,
            )
            windows = [line for line in result.stdout.splitlines() if line.strip()]
            if windows:
                self.window = windows[-1].strip()
                return
            time.sleep(0.25)
        windows = self._visible_windows()
        (self.artifacts / "spice-x11-windows.txt").write_text(
            windows, encoding="utf-8"
        )
        raise TestFailure(
            "remote-viewer did not expose its SPICE window; inspect "
            "spice-x11-windows.txt and spice-viewer.log"
        )

    def resize(self, width: int, height: int) -> None:
        if self.window is None:
            raise RuntimeError("SPICE viewer has not started")
        result = subprocess.run(
            ("xdotool", "windowsize", self.window, str(width), str(height)),
            env=self.environment,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=10,
        )
        if result.returncode != 0:
            raise TestFailure("Cannot resize SPICE client: " + result.stdout.strip())

    def stop(self) -> None:
        for process in (self.viewer, self.xvfb):
            if process is None:
                continue
            # Killing dbus-run-session alone orphans its bus and activated
            # services. Each client owns a process group; reap its helpers even
            # if the launcher has already exited.
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.wait(timeout=5)
        self.viewer = None
        self.xvfb = None
        for stream_name in ("_viewer_log", "_xvfb_log"):
            stream = getattr(self, stream_name)
            if stream is not None:
                stream.close()
                setattr(self, stream_name, None)

    def _visible_windows(self) -> str:
        result = subprocess.run(
            ("xdotool", "search", "--onlyvisible", "--name", "."),
            env=self.environment,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=5,
        )
        rows: list[str] = []
        for identifier in result.stdout.splitlines():
            if not identifier.strip().isdigit():
                continue
            title = subprocess.run(
                ("xdotool", "getwindowname", identifier.strip()),
                env=self.environment,
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=5,
            ).stdout.strip()
            rows.append(f"{identifier.strip()}\t{title}")
        return "\n".join(rows) + ("\n" if rows else "")

    @staticmethod
    def _wait_for(predicate, timeout: float, label: str) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.1)
        raise TestFailure(f"Timed out waiting for {label}")

    def _read_display_fd(self, read_fd: int, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        chunks = bytearray()
        while time.monotonic() < deadline:
            remaining = max(0.05, min(0.25, deadline - time.monotonic()))
            ready, _, _ = select.select([read_fd], [], [], remaining)
            if ready:
                chunk = os.read(read_fd, 64)
                if not chunk:
                    break
                chunks.extend(chunk)
                if b"\n" in chunks:
                    break
            elif self.xvfb is not None and self.xvfb.poll() is not None:
                break
        value = chunks.decode("ascii", errors="replace").strip()
        if value.isdigit():
            return value
        raise TestFailure(
            "Xvfb did not advertise a private X display number via -displayfd"
        )

    def __enter__(self) -> "SpiceDisplayController":
        self.start()
        return self

    def __exit__(self, _kind, _value, _traceback) -> None:
        self.stop()

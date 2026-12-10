"""Unit tests for framework socket and VM lifecycle resource safety."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from framework.errors import ProtocolError
from framework.model import Architecture, Firmware, Network
from framework.qemu import QemuConfig, QemuVm
from framework.qmp import QmpClient
from framework.serial import SerialConsole


class FrameworkLifecycleTests(unittest.TestCase):
    def test_serial_connect_closes_failed_sockets_and_log_on_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            console = SerialConsole(root / "missing.sock", root / "serial.log", timeout=0.25)
            created: list[Mock] = []

            def make_socket(*_args, **_kwargs):
                sock = Mock()
                sock.connect.side_effect = FileNotFoundError("not ready")
                created.append(sock)
                return sock

            clock = [0.0]

            def advance(seconds: float) -> None:
                clock[0] += seconds

            with (
                patch("framework.serial.socket.socket", side_effect=make_socket),
                patch("framework.serial.time.monotonic", side_effect=lambda: clock[0]),
                patch("framework.serial.time.sleep", side_effect=advance),
            ):
                with self.assertRaisesRegex(ProtocolError, "Cannot connect to serial socket"):
                    console.connect()

            self.assertGreaterEqual(len(created), 2)
            for sock in created:
                sock.close.assert_called_once()
            self.assertIsNone(console._socket)
            self.assertIsNone(console._log)

    def test_qmp_connect_closes_failed_sockets_on_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = QmpClient(Path(tmp) / "missing.sock", timeout=0.25)
            created: list[Mock] = []

            def make_socket(*_args, **_kwargs):
                sock = Mock()
                sock.connect.side_effect = FileNotFoundError("not ready")
                created.append(sock)
                return sock

            clock = [0.0]

            def advance(seconds: float) -> None:
                clock[0] += seconds

            with (
                patch("framework.qmp.socket.socket", side_effect=make_socket),
                patch("framework.qmp.time.monotonic", side_effect=lambda: clock[0]),
                patch("framework.qmp.time.sleep", side_effect=advance),
            ):
                with self.assertRaisesRegex(ProtocolError, "Cannot connect to QMP socket"):
                    client.connect()

            self.assertGreaterEqual(len(created), 2)
            for sock in created:
                sock.close.assert_called()
            self.assertIsNone(client._socket)
            self.assertIsNone(client._stream)

    def test_qmp_connect_closes_stream_and_socket_on_bad_greeting(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = QmpClient(Path(tmp) / "qmp.sock", timeout=1.0)
            sock = Mock()
            stream = Mock()
            sock.makefile.return_value = stream

            with (
                patch("framework.qmp.socket.socket", return_value=sock),
                patch.object(client, "_read_message", return_value={"unexpected": {}}),
            ):
                with self.assertRaisesRegex(ProtocolError, "QMP greeting is missing"):
                    client.connect()

            stream.close.assert_called_once()
            sock.close.assert_called()
            self.assertIsNone(client._socket)
            self.assertIsNone(client._stream)

    def test_qemu_start_stops_process_and_cleans_runtime_when_qmp_connect_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = QemuConfig(
                architecture=Architecture.AMD64,
                firmware=Firmware.BIOS,
                network=Network.OFFLINE,
                memory_mib=2048,
                cpus=2,
                disk_gib=25,
                ssh_forward_port=2222,
                iso=root / "test.iso",
                disk=root / "disk.qcow2",
                variables=None,
                firmware_selection=None,
                artifacts=root / "artifacts",
                qemu_binary="/usr/bin/qemu-system-x86_64",
                acceleration="tcg,thread=multi",
            )
            vm = QemuVm(config)
            process = Mock()
            process.poll.side_effect = [None, 0, 0]
            qmp = Mock()
            qmp.connect.side_effect = ProtocolError("QMP timed out")

            with (
                patch("framework.qemu.subprocess.Popen", return_value=process),
                patch("framework.qemu.QmpClient", return_value=qmp),
            ):
                with self.assertRaisesRegex(ProtocolError, "QMP timed out"):
                    vm.start(attach_iso=True, phase="live")

            self.assertFalse(vm.is_kvm)
            self.assertIsNone(vm.process)
            self.assertIsNone(vm.qmp)
            self.assertIsNone(vm.serial)
            self.assertIsNone(vm._log)
            self.assertIsNone(vm._runtime)
            self.assertFalse(vm.live_media_attached)
            qmp.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()

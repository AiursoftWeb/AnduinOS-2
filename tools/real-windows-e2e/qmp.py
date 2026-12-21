#!/usr/bin/env python3
"""Minimal QMP client for driving QEMU VMs in the manual real-Windows E2E harness."""

from __future__ import annotations

import json
import socket
import sys
import time
from pathlib import Path

SHIFT_MAP = {
    "!": "1", "@": "2", "#": "3", "$": "4", "%": "5",
    "^": "6", "&": "7", "*": "8", "(": "9", ")": "0",
    "_": "minus", "+": "equal", "{": "bracket_left", "}": "bracket_right",
    "|": "backslash", ":": "semicolon", '"': "apostrophe",
    "<": "comma", ">": "dot", "?": "slash", "~": "grave_accent",
}
CHAR_MAP = {
    " ": "spc", "-": "minus", "=": "equal",
    "[": "bracket_left", "]": "bracket_right", "\\": "backslash",
    ";": "semicolon", "'": "apostrophe", ",": "comma",
    ".": "dot", "/": "slash", "`": "grave_accent",
}


class QmpClient:
    def __init__(self, sock_path: str | Path) -> None:
        self.sock_path = str(sock_path)

    def _connect(self) -> socket.socket:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(15.0)
        sock.connect(self.sock_path)
        sock.recv(4096)
        self._send(sock, {"execute": "qmp_capabilities"})
        return sock

    @staticmethod
    def _send(sock: socket.socket, payload: dict) -> dict:
        sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        buf = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                return {}
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if not line.strip():
                    continue
                msg = json.loads(line.decode("utf-8"))
                if "return" in msg or "error" in msg:
                    return msg

    def key(self, combo: str) -> None:
        sock = self._connect()
        try:
            keys = [{"type": "qcode", "data": part} for part in combo.split("-")]
            self._send(sock, {"execute": "send-key", "arguments": {"keys": keys}})
        finally:
            sock.close()

    def type_text(self, text: str, delay: float = 0.03) -> None:
        sock = self._connect()
        try:
            for ch in text:
                if "a" <= ch <= "z" or "0" <= ch <= "9":
                    keys = [{"type": "qcode", "data": ch}]
                elif "A" <= ch <= "Z":
                    keys = [
                        {"type": "qcode", "data": "shift"},
                        {"type": "qcode", "data": ch.lower()},
                    ]
                elif ch in CHAR_MAP:
                    keys = [{"type": "qcode", "data": CHAR_MAP[ch]}]
                elif ch in SHIFT_MAP:
                    keys = [
                        {"type": "qcode", "data": "shift"},
                        {"type": "qcode", "data": SHIFT_MAP[ch]},
                    ]
                else:
                    raise ValueError(f"Unsupported character for QMP typing: {ch!r}")
                self._send(sock, {"execute": "send-key", "arguments": {"keys": keys}})
                time.sleep(delay)
        finally:
            sock.close()

    def click(self, x: int, y: int, width: int = 1280, height: int = 800) -> None:
        sock = self._connect()
        try:
            ax = int(x * 32767 / width)
            ay = int(y * 32767 / height)
            self._send(sock, {"execute": "input-send-event", "arguments": {"events": [
                {"type": "abs", "data": {"axis": "x", "value": ax}},
                {"type": "abs", "data": {"axis": "y", "value": ay}},
            ]}})
            time.sleep(0.08)
            self._send(sock, {"execute": "input-send-event", "arguments": {"events": [
                {"type": "btn", "data": {"down": True, "button": "left"}},
            ]}})
            time.sleep(0.06)
            self._send(sock, {"execute": "input-send-event", "arguments": {"events": [
                {"type": "btn", "data": {"down": False, "button": "left"}},
            ]}})
        finally:
            sock.close()

    def double_click(self, x: int, y: int, width: int = 1280, height: int = 800) -> None:
        self.click(x, y, width, height)
        time.sleep(0.15)
        self.click(x, y, width, height)

    def screenshot_png(self, png_path: str | Path) -> None:
        from PIL import Image

        png = Path(png_path)
        ppm = png.with_suffix(".ppm")
        sock = self._connect()
        try:
            self._send(sock, {"execute": "screendump", "arguments": {"filename": str(ppm)}})
        finally:
            sock.close()
        Image.open(ppm).save(png)
        ppm.unlink(missing_ok=True)

    def powerdown(self) -> None:
        sock = self._connect()
        try:
            self._send(sock, {"execute": "system_powerdown"})
        finally:
            sock.close()


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print("Usage: qmp.py <qmp.sock> <key|type|click|dclick|shot|powerdown> [args...]", file=sys.stderr)
        return 2
    client = QmpClient(argv[1])
    cmd = argv[2]
    if cmd == "key":
        client.key(argv[3])
    elif cmd == "type":
        client.type_text(argv[3])
    elif cmd == "click":
        client.click(int(argv[3]), int(argv[4]))
    elif cmd == "dclick":
        client.double_click(int(argv[3]), int(argv[4]))
    elif cmd == "shot":
        client.screenshot_png(argv[3])
    elif cmd == "powerdown":
        client.powerdown()
    else:
        print(f"Unknown command: {cmd}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

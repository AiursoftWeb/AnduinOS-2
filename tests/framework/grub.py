"""Boot through the product GRUB entries with reversible test instrumentation."""

from __future__ import annotations

import shlex
import tempfile
import time
from dataclasses import dataclass
from collections.abc import Callable, Sequence
from pathlib import Path

from .errors import ProtocolError
from .model import Architecture
from .qmp import QmpClient
from .serial import SerialConsole
from .spice_input import SpiceInputClient
from .visual import (
    GrubMenuLayout,
    grub_editor_left_cursor_y,
    grub_editor_layout,
    grub_frame_difference,
    grub_frame_size,
    grub_menu_layout,
    grub_text_menu_visible,
    grub_text_unlock_prompt_visible,
    grub_unlock_prompt_visible,
    hyperfluent_grub_visible,
)


@dataclass(frozen=True)
class InstalledBootFiles:
    """Exact target-owned kernel paths discovered after installation."""

    kernel: str
    initrd: str


def debug_kernel_arguments(architecture: Architecture) -> str:
    tty = "ttyS0" if architecture is Architecture.AMD64 else "ttyAMA0"
    return (
        f" console={tty},115200"
        f" systemd.mask=serial-getty@{tty}.service"
        f" systemd.debug_shell={tty}"
    )


def uses_graphical_grub_synchronization(architecture: Architecture) -> bool:
    """Use menu/editor synchronization for the AMD64 serial-debug path."""

    return architecture is Architecture.AMD64


def boot_iso_with_debug_shell(
    qmp: QmpClient,
    console: SerialConsole,
    architecture: Architecture,
    *,
    firmware_delay: float,
    menu_entry_index: int = 0,
    menu_path: tuple[int, int] | None = None,
    kernel_arguments: tuple[str, ...] = (),
    extra_kernel_arguments: tuple[str, ...] = (),
    serial_debug: bool = True,
    require_bios_resolution: bool = False,
    spice_socket: Path | None = None,
    scratch_dir: Path | None = None,
) -> None:
    """Boot the ISO with a serial test channel when requested.

    AMD64 regional entries are exercised through the real menu and editor.
    The longer To Go entry and ARM64 use the inspected ISO kernel arguments
    through GRUB's command prompt, avoiding source-line-position assumptions.
    Linux then proves the resulting command line in the guest.
    """

    if menu_path is None:
        menu_path = (0, menu_entry_index)
    top_index, child_index = menu_path
    if not (
        (top_index == 0 and 0 <= child_index < 28)
        or (top_index == 1 and 0 <= child_index < 4)
    ):
        raise ProtocolError(f"Unsafe ISO GRUB menu path: {menu_path}")
    suffix = (
        (" " + " ".join(extra_kernel_arguments))
        if extra_kernel_arguments
        else ""
    ) + (debug_kernel_arguments(architecture) if serial_debug else "")
    # Uninstrumented media checks must execute the real menu guard on either
    # architecture, rather than bypassing it through the command prompt.
    if uses_graphical_grub_synchronization(architecture) or not serial_debug:
        # The VM is released only after QMP is connected. Observe the menu as
        # soon as it appears; a fixed firmware sleep can miss its countdown.
        editor = _GraphicalGrubMenuEditor(qmp, scratch_dir=scratch_dir)
        try:
            editor.wait_for_top_menu(timeout=30)
            if editor.current_frame is None or not hyperfluent_grub_visible(
                editor.current_frame
            ):
                raise ProtocolError(
                    "ISO GRUB reached its text fallback instead of rendering "
                    "the HyperFluent theme"
                )
            if require_bios_resolution:
                width, height = grub_frame_size(editor.current_frame)
                if width < 800 or height < 600:
                    raise ProtocolError(
                        "BIOS ISO GRUB menu is below 800x600 "
                        f"({width}x{height}); inspect supported VBE modes"
                    )
            if menu_path == (1, 3) and serial_debug:
                # The To Go entry contains an optical-media guard before its
                # linux command. Its source lines and visual wrapping are not
                # a stable way to locate that command in GRUB's editor. Use
                # the kernel arguments inspected from this exact ISO instead;
                # the separate optical-media test exercises the real guard.
                if spice_socket is None or not kernel_arguments:
                    raise ProtocolError(
                        "Persistent Live boot needs its inspected kernel arguments "
                        "and private SPICE input"
                    )
                _boot_iso_from_grub_prompt(
                    qmp, spice_socket, architecture,
                    kernel_arguments=kernel_arguments,
                    extra_kernel_arguments=extra_kernel_arguments,
                    serial_debug=serial_debug,
                    menu_is_ready=True,
                )
                return
            if top_index == 0:
                editor.enter_language_submenu()
            else:
                for _ in range(top_index):
                    editor.move_top_selection_down()
                editor.enter_advanced_submenu()
            for _ in range(child_index):
                editor.move_selection_down(
                    minimum_visible_unselected_entries=0
                )
            if not serial_debug and not suffix:
                # Preserve the entry exactly as a user boots it. In
                # particular, adding console=ttyS0 hides early tty0 warnings
                # from the graphical display under test.
                qmp.send_key("ret", hold_ms=150)
                return
            editor.open_editor()
            # Each ISO locale entry has setparams, a blank row, gfxpayload,
            # linux and initrd. Three Down presses place the cursor on linux;
            # End moves to the logical line end even when it wraps visually.
            for _ in range(3):
                editor.move_editor_cursor_down()
            editor.move_editor_cursor_to_end()
            editor.type_text_verified(suffix)
            qmp.send_key("f10", hold_ms=150)
        finally:
            editor.close()
        return

    if spice_socket is None:
        raise ProtocolError("ARM GRUB requires its private SPICE input channel")
    # Keep the firmware UART draining while observing the graphical menu.
    with console.capture_output():
        # Firmware handing off to GRUB does not mean its menu accepts input yet.
        # Use the same visible-menu gate and countdown cancellation as AMD64.
        editor = _GraphicalGrubMenuEditor(qmp, scratch_dir=scratch_dir)
        try:
            editor.wait_for_top_menu(timeout=30)
        finally:
            editor.close()
        _boot_iso_from_grub_prompt(
            qmp, spice_socket, architecture,
            kernel_arguments=kernel_arguments,
            extra_kernel_arguments=extra_kernel_arguments,
            serial_debug=serial_debug,
            menu_is_ready=True,
        )
    console.wait_for_kernel_console(timeout=120)


def _boot_iso_from_grub_prompt(
    qmp: QmpClient,
    spice_socket: Path,
    architecture: Architecture,
    *,
    kernel_arguments: tuple[str, ...],
    extra_kernel_arguments: tuple[str, ...],
    serial_debug: bool,
    menu_is_ready: bool,
) -> None:
    """Boot the inspected ISO kernel without depending on editor line counts."""

    # Keep the tested amd64 entry's real boot behavior. ARM's long-standing
    # serial bootstrap deliberately omits splash until its console is ready.
    excluded = {"---"} if architecture is Architecture.AMD64 else {
        "quiet", "splash", "---"
    }
    arguments = tuple(item for item in kernel_arguments if item not in excluded)
    if not arguments:
        arguments = (
            "root=live:CDLABEL=AOS_LIVE",
            "rd.live.dir=LiveOS",
            "rd.live.squashimg=rootfs.squashfs",
            "rd.overlay",
            "rd.anduinos.live=1",
            "rd.anduinos.media-check=1",
        )
    arguments += extra_kernel_arguments
    commands = (
        "linux /LiveOS/vmlinuz "
        + " ".join(arguments)
        + (debug_kernel_arguments(architecture) if serial_debug else ""),
        "initrd /LiveOS/initrd",
    )
    keyboard = SpiceInputClient(spice_socket, timeout=30)
    keyboard.connect(require_agent=False)
    command_line = _GraphicalGrubCommandLine(qmp, keyboard)
    try:
        command_line.open(timeout=120, menu_is_ready=menu_is_ready)
        for command in commands:
            command_line.submit(command, timeout=120)
        command_line.boot()
    finally:
        command_line.close()
        keyboard.close()


MAX_GRAPHICAL_UNLOCK_WIDTH = 1920
MAX_GRAPHICAL_UNLOCK_HEIGHT = 1080


def _assert_graphical_unlock_resolution_cap(frame: Path) -> tuple[int, int]:
    """Enforce Track F's 1080p graphical unlock cap (gfxmode=1920x1080,auto)."""

    width, height = grub_frame_size(frame)
    if width > MAX_GRAPHICAL_UNLOCK_WIDTH or height > MAX_GRAPHICAL_UNLOCK_HEIGHT:
        raise ProtocolError(
            "Graphical GRUB LUKS2 unlock exceeded the 1080p readability cap: "
            f"{width}x{height} > {MAX_GRAPHICAL_UNLOCK_WIDTH}x{MAX_GRAPHICAL_UNLOCK_HEIGHT}"
        )
    return width, height


def _submit_grub_unlock_input(
    qmp: QmpClient,
    passphrase: str,
    physical_keys: Sequence[str] | None,
    *,
    interval: float = 0.08,
) -> None:
    if physical_keys is not None:
        for key in physical_keys:
            qmp.send_key(key, hold_ms=10)
            time.sleep(interval)
    else:
        qmp.type_text(passphrase, interval=interval)
    qmp.send_key("ret", hold_ms=150)


def wait_for_grub_graphical_unlock_prompt(
    qmp: QmpClient,
    console: SerialConsole,
    *,
    prompt_timeout: float,
    artifacts: Path,
    screenshot_callback: Callable[[str], object] | None = None,
    screenshot_name: str = "grub-unlock-prompt",
    enforce_1080p_cap: bool = True,
) -> float:
    """Wait until two consecutive frames show the graphical GRUB LUKS2 unlock prompt."""

    started = time.monotonic()
    with console.capture_output(), tempfile.TemporaryDirectory(
        prefix="anduinos-grub-unlock-wait-", dir=artifacts
    ) as scratch:
        scratch_dir = Path(scratch)
        frame_index = 0
        prompt_deadline = time.monotonic() + prompt_timeout
        stable_prompt_frames = 0
        while time.monotonic() < prompt_deadline:
            if console.has_kernel_console_marker:
                raise ProtocolError(
                    "Encrypted target emitted a kernel console marker before GRUB unlock"
                )
            frame_index += 1
            frame = scratch_dir / f"wait-{frame_index:04d}.ppm"
            qmp.screendump(frame)
            if grub_unlock_prompt_visible(frame):
                if enforce_1080p_cap:
                    _assert_graphical_unlock_resolution_cap(frame)
                stable_prompt_frames += 1
                if stable_prompt_frames >= 2:
                    if screenshot_callback is not None:
                        screenshot_callback(screenshot_name)
                    return time.monotonic() - started
                time.sleep(0.5)
            else:
                stable_prompt_frames = 0
                time.sleep(0.25)
    if screenshot_callback is not None:
        screenshot_callback(f"{screenshot_name}-missing")
    raise ProtocolError(
        "Timed out waiting for the graphical GRUB LUKS2 unlock prompt"
    )


def unlock_encrypted_grub_text_root(
    qmp: QmpClient,
    console: SerialConsole,
    passphrase: str,
    *,
    prompt_timeout: float,
    unlock_timeout: float,
    artifacts: Path,
    screenshot_callback: Callable[[str], object] | None = None,
    screenshot_prefix: str = "grub-text",
    max_attempts: int = 2,
    require_no_hyperfluent_after_unlock: bool = True,
    physical_keys: Sequence[str] | None = None,
    trigger_silent_esc: bool = False,
    esc_fallback_delay: float = 3.0,
) -> dict[str, object]:
    """Observe text-mode LUKS2 unlock, submit passphrase, and verify text post-unlock menu."""

    if not passphrase and not physical_keys:
        raise ProtocolError("Encrypted target boot requires a non-empty disk passphrase")
    started = time.monotonic()
    prompt_detected_at: float | None = None
    text_menu_seen = False
    post_unlock_text_menu_seen = False
    attempts_used = 0
    esc_presses = 0
    last_esc_at = 0.0
    with console.capture_output(), tempfile.TemporaryDirectory(
        prefix="anduinos-grub-text-unlock-", dir=artifacts
    ) as scratch:
        scratch_dir = Path(scratch)
        frame_index = 0

        def next_frame() -> Path:
            nonlocal frame_index
            frame_index += 1
            destination = scratch_dir / f"text-{frame_index:04d}.ppm"
            qmp.screendump(destination)
            return destination

        prompt_deadline = time.monotonic() + prompt_timeout
        stable_prompt_frames = 0
        while time.monotonic() < prompt_deadline:
            if console.has_kernel_console_marker:
                raise ProtocolError(
                    "Encrypted target emitted a kernel console marker before text GRUB unlock"
                )
            if trigger_silent_esc and not text_menu_seen and stable_prompt_frames == 0:
                handoff_seen = getattr(console, "has_firmware_handoff_marker", None)
                ready_for_esc = (
                    True
                    if handoff_seen is True
                    else (
                        handoff_seen is None
                        or (time.monotonic() - started) >= esc_fallback_delay
                    )
                )
                now = time.monotonic()
                if ready_for_esc and (now - last_esc_at) >= 0.15:
                    qmp.send_key("esc", hold_ms=40)
                    esc_presses += 1
                    last_esc_at = now
            frame = next_frame()
            if grub_unlock_prompt_visible(frame):
                if screenshot_callback is not None:
                    screenshot_callback(f"{screenshot_prefix}-unexpected-graphical")
                raise ProtocolError(
                    "Expected text-mode GRUB LUKS2 unlock fallback, observed graphical unlock prompt"
                )
            if grub_text_menu_visible(frame):
                if not text_menu_seen:
                    text_menu_seen = True
                    if screenshot_callback is not None:
                        screenshot_callback(f"{screenshot_prefix}-fallback-menu")
                stable_prompt_frames = 0
                time.sleep(0.25)
                continue
            if grub_text_unlock_prompt_visible(frame):
                stable_prompt_frames += 1
                if stable_prompt_frames >= 2:
                    prompt_detected_at = time.monotonic() - started
                    break
                time.sleep(0.4)
            else:
                stable_prompt_frames = 0
                time.sleep(0.1 if trigger_silent_esc else 0.25)
        if prompt_detected_at is None:
            if screenshot_callback is not None:
                screenshot_callback(f"{screenshot_prefix}-prompt-missing")
            raise ProtocolError(
                "Timed out waiting for the text-mode GRUB LUKS2 unlock prompt"
            )
        if screenshot_callback is not None:
            screenshot_callback(f"{screenshot_prefix}-unlock-prompt")

        total_deadline = time.monotonic() + unlock_timeout
        per_attempt_window = max(60.0, unlock_timeout / max(1, max_attempts))
        for attempt in range(1, max_attempts + 1):
            attempts_used = attempt
            _submit_grub_unlock_input(qmp, passphrase, physical_keys, interval=0.08)
            attempt_deadline = min(total_deadline, time.monotonic() + per_attempt_window)
            while time.monotonic() < attempt_deadline:
                if console.has_kernel_console_marker:
                    elapsed = round(time.monotonic() - started, 2)
                    evidence = {
                        "mode": "text",
                        "triggered_by": "silent-esc" if trigger_silent_esc else "configured-text",
                        "esc_presses": esc_presses,
                        "physical_keymap_input": physical_keys is not None,
                        "text_menu_seen": text_menu_seen,
                        "post_unlock_text_menu_seen": post_unlock_text_menu_seen,
                        "prompt_detected_seconds": round(prompt_detected_at, 2),
                        "attempts": attempts_used,
                        "kernel_console_reached": True,
                        "elapsed_seconds": elapsed,
                    }
                    (artifacts / f"{screenshot_prefix}-unlock.txt").write_text(
                        "\n".join(f"{key}={value}" for key, value in evidence.items()) + "\n",
                        encoding="utf-8",
                    )
                    return evidence
                frame = next_frame()
                if require_no_hyperfluent_after_unlock and hyperfluent_grub_visible(frame):
                    if screenshot_callback is not None:
                        screenshot_callback(f"{screenshot_prefix}-unexpected-hyperfluent")
                    raise ProtocolError(
                        "Post-unlock GRUB menu switched back to graphical HyperFluent theme instead of staying on text console"
                    )
                if not post_unlock_text_menu_seen and grub_text_menu_visible(frame):
                    post_unlock_text_menu_seen = True
                    if screenshot_callback is not None:
                        screenshot_callback(f"{screenshot_prefix}-post-unlock-menu")
                time.sleep(0.35)
            if attempt < max_attempts:
                if screenshot_callback is not None:
                    screenshot_callback(f"{screenshot_prefix}-retry-{attempt}")
        if screenshot_callback is not None:
            screenshot_callback(f"{screenshot_prefix}-timeout")
        raise ProtocolError(
            f"Text-mode GRUB LUKS2 unlock did not reach Linux kernel console after {attempts_used} attempt(s)"
        )


def switch_text_unlock_to_graphics(
    qmp: QmpClient,
    console: SerialConsole,
    *,
    menu_timeout: float,
    gfx_timeout: float,
    artifacts: Path,
    screenshot_callback: Callable[[str], object] | None = None,
    screenshot_prefix: str = "grub-switch-gfx",
) -> dict[str, float]:
    """Select 'Switch back to graphical unlock' from the text-mode menu."""

    started = time.monotonic()
    with console.capture_output(), tempfile.TemporaryDirectory(
        prefix="anduinos-grub-switch-gfx-", dir=artifacts
    ) as scratch:
        scratch_dir = Path(scratch)
        frame_index = 0

        def next_frame() -> Path:
            nonlocal frame_index
            frame_index += 1
            destination = scratch_dir / f"switch-{frame_index:04d}.ppm"
            qmp.screendump(destination)
            return destination

        menu_deadline = time.monotonic() + menu_timeout
        menu_detected_at: float | None = None
        while time.monotonic() < menu_deadline:
            if console.has_kernel_console_marker:
                raise ProtocolError(
                    "Encrypted target reached kernel console before text unlock menu appeared"
                )
            frame = next_frame()
            if grub_unlock_prompt_visible(frame):
                if screenshot_callback is not None:
                    screenshot_callback(f"{screenshot_prefix}-unexpected-graphical")
                raise ProtocolError(
                    "Expected text-mode unlock menu before switching back to graphics, observed graphical prompt"
                )
            if grub_text_menu_visible(frame):
                menu_detected_at = time.monotonic() - started
                break
            time.sleep(0.1)
        if menu_detected_at is None:
            if screenshot_callback is not None:
                screenshot_callback(f"{screenshot_prefix}-menu-missing")
            raise ProtocolError("Timed out waiting for the text-mode GRUB unlock menu")

        # Stop countdown immediately and highlight "Switch back to graphical unlock".
        qmp.send_key("down", hold_ms=100)
        time.sleep(0.25)
        if screenshot_callback is not None:
            screenshot_callback(f"{screenshot_prefix}-menu-selected")
        qmp.send_key("ret", hold_ms=120)

        gfx_deadline = time.monotonic() + gfx_timeout
        stable_gfx = 0
        while time.monotonic() < gfx_deadline:
            if console.has_kernel_console_marker:
                raise ProtocolError(
                    "Encrypted target reached kernel console without showing graphical unlock prompt"
                )
            frame = next_frame()
            if grub_unlock_prompt_visible(frame):
                stable_gfx += 1
                if stable_gfx >= 2:
                    if screenshot_callback is not None:
                        screenshot_callback(f"{screenshot_prefix}-graphical-prompt")
                    return {
                        "menu_detected_seconds": round(menu_detected_at, 2),
                        "graphical_ready_seconds": round(time.monotonic() - started, 2),
                    }
                time.sleep(0.4)
            else:
                stable_gfx = 0
                time.sleep(0.25)
        if screenshot_callback is not None:
            screenshot_callback(f"{screenshot_prefix}-graphical-missing")
        raise ProtocolError(
            "Selecting 'Switch back to graphical unlock' did not show the graphical prompt"
        )


def unlock_encrypted_grub_root(
    qmp: QmpClient,
    console: SerialConsole,
    passphrase: str,
    *,
    prompt_timeout: float,
    unlock_timeout: float,
    artifacts: Path,
    screenshot_callback: Callable[[str], object] | None = None,
    max_attempts: int = 2,
    physical_keys: Sequence[str] | None = None,
    enforce_1080p_cap: bool = True,
) -> None:
    """Observe the graphical GRUB LUKS2 prompt and submit the disk passphrase."""

    if not passphrase and not physical_keys:
        raise ProtocolError("Encrypted target boot requires a non-empty disk passphrase")
    started = time.monotonic()
    prompt_detected_at: float | None = None
    prompt_resolution: tuple[int, int] | None = None
    attempts_used = 0
    with console.capture_output(), tempfile.TemporaryDirectory(
        prefix="anduinos-grub-unlock-", dir=artifacts
    ) as scratch:
        scratch_dir = Path(scratch)
        frame_index = 0

        def next_frame() -> Path:
            nonlocal frame_index
            frame_index += 1
            destination = scratch_dir / f"unlock-{frame_index:04d}.ppm"
            qmp.screendump(destination)
            return destination

        prompt_deadline = time.monotonic() + prompt_timeout
        stable_prompt_frames = 0
        while time.monotonic() < prompt_deadline:
            if console.has_kernel_console_marker:
                raise ProtocolError(
                    "Encrypted target emitted a kernel console marker before GRUB unlock"
                )
            frame = next_frame()
            if grub_unlock_prompt_visible(frame):
                prompt_resolution = (
                    _assert_graphical_unlock_resolution_cap(frame)
                    if enforce_1080p_cap
                    else grub_frame_size(frame)
                )
                stable_prompt_frames += 1
                if stable_prompt_frames >= 2:
                    prompt_detected_at = time.monotonic() - started
                    break
                time.sleep(0.5)
            else:
                stable_prompt_frames = 0
                time.sleep(0.25)
        if prompt_detected_at is None:
            if screenshot_callback is not None:
                screenshot_callback("grub-unlock-prompt-missing")
            raise ProtocolError(
                "Timed out waiting for the graphical GRUB LUKS2 unlock prompt"
            )
        if screenshot_callback is not None:
            screenshot_callback("grub-unlock-prompt")

        total_deadline = time.monotonic() + unlock_timeout
        per_attempt_window = max(60.0, unlock_timeout / max(1, max_attempts))
        res_line = (
            f"resolution={prompt_resolution[0]}x{prompt_resolution[1]}\n"
            if prompt_resolution is not None
            else ""
        )
        for attempt in range(1, max_attempts + 1):
            attempts_used = attempt
            _submit_grub_unlock_input(qmp, passphrase, physical_keys, interval=0.08)
            attempt_deadline = min(total_deadline, time.monotonic() + per_attempt_window)
            while time.monotonic() < attempt_deadline:
                if console.has_kernel_console_marker:
                    elapsed = round(time.monotonic() - started, 2)
                    (artifacts / "grub-unlock.txt").write_text(
                        f"prompt_detected_seconds={prompt_detected_at:.2f}\n"
                        f"{res_line}"
                        f"attempts={attempts_used}\n"
                        f"kernel_console_reached=yes\n"
                        f"elapsed_seconds={elapsed:.2f}\n",
                        encoding="utf-8",
                    )
                    return
                time.sleep(0.5)
            if attempt < max_attempts:
                if screenshot_callback is not None:
                    screenshot_callback(f"grub-unlock-retry-{attempt}")
                # Wait briefly for cryptomount's retry prompt if the first entry
                # raced the graphical prompt initialization.
                retry_wait = min(total_deadline, time.monotonic() + 15.0)
                while time.monotonic() < retry_wait:
                    if console.has_kernel_console_marker:
                        elapsed = round(time.monotonic() - started, 2)
                        (artifacts / "grub-unlock.txt").write_text(
                            f"prompt_detected_seconds={prompt_detected_at:.2f}\n"
                            f"{res_line}"
                            f"attempts={attempts_used}\n"
                            f"kernel_console_reached=yes\n"
                            f"elapsed_seconds={elapsed:.2f}\n",
                            encoding="utf-8",
                        )
                        return
                    if grub_unlock_prompt_visible(next_frame()):
                        break
                    time.sleep(0.5)
        if screenshot_callback is not None:
            screenshot_callback("grub-unlock-timeout")
        raise ProtocolError(
            f"GRUB LUKS2 unlock did not reach Linux kernel console after {attempts_used} attempt(s)"
        )


def render_installed_grub_instrumentation(
    architecture: Architecture,
    *,
    mounted_target: bool,
) -> str:
    """Render a fail-closed, reversible edit of generated installed GRUB."""

    root_assignment = (
        'acceptance_root="$mountpoint"' if mounted_target else "acceptance_root=/"
    )
    suffix = shlex.quote(debug_kernel_arguments(architecture))
    return f"""
set -euo pipefail
{root_assignment}
cfg="${{acceptance_root%/}}/boot/grub/grub.cfg"
backup="$cfg.anduinos-acceptance-original"
temporary="$cfg.anduinos-acceptance-new"
test -s "$cfg"
test ! -e "$backup"
test ! -e "$temporary"
! grep -Fq 'systemd.debug_shell=' "$cfg"
cp --preserve=mode,ownership,timestamps "$cfg" "$backup"
suffix={suffix}
awk -v suffix="$suffix" '
    /^[[:space:]]*linux[[:space:]]/ {{ print $0 suffix; next }}
    {{ print }}
' "$backup" > "$temporary"
chmod --reference="$backup" "$temporary"
chown --reference="$backup" "$temporary"
original_linux=$(grep -Ec '^[[:space:]]*linux[[:space:]]' "$backup")
instrumented_linux=$(grep -Ec '^[[:space:]]*linux[[:space:]].*systemd[.]debug_shell=' "$temporary")
test "$original_linux" -gt 0
test "$instrumented_linux" -eq "$original_linux"
mv "$temporary" "$cfg"
grub-script-check "$cfg"
printf 'original-sha256=%s\n' "$(sha256sum "$backup" | awk '{{print $1}}')"
printf 'instrumented-sha256=%s\n' "$(sha256sum "$cfg" | awk '{{print $1}}')"
printf 'instrumented-linux-lines=%s\n' "$instrumented_linux"
grep -E '^[[:space:]]*linux[[:space:]].*systemd[.]debug_shell=' "$cfg" \
    | sed 's/^/instrumented-entry=/'
sync
"""


def render_installed_grub_restoration(*, mounted_target: bool = False) -> str:
    """Render byte-for-byte restoration after the serial shell is available."""

    root_assignment = (
        'acceptance_root="$mountpoint"' if mounted_target else "acceptance_root=/"
    )
    return f"""
set -euo pipefail
{root_assignment}
cfg="${{acceptance_root%/}}/boot/grub/grub.cfg"
backup="$cfg.anduinos-acceptance-original"
temporary="$cfg.anduinos-acceptance-new"
test -s "$cfg"
test -s "$backup"
instrumented_sha256=$(sha256sum "$cfg" | awk '{{print $1}}')
original_sha256=$(sha256sum "$backup" | awk '{{print $1}}')
rm -f "$temporary"
mv "$backup" "$cfg"
grub-script-check "$cfg"
! grep -Fq 'systemd.debug_shell=' "$cfg"
restored_sha256=$(sha256sum "$cfg" | awk '{{print $1}}')
test "$restored_sha256" = "$original_sha256"
grub-editenv "${{acceptance_root%/}}/boot/grub/grubenv" unset recordfail menu_show_once
printf 'instrumented-sha256=%s\n' "$instrumented_sha256"
printf 'restored-sha256=%s\n' "$restored_sha256"
printf 'byte-for-byte-restored=yes\n'
sync
"""


class _GraphicalGrubCommandLine:
    """Gate blind SPICE key delivery with semantic framebuffer repainting."""

    def __init__(self, qmp: QmpClient, keyboard: SpiceInputClient):
        self.qmp = qmp
        self.keyboard = keyboard
        self._temporary = tempfile.TemporaryDirectory(prefix="anduinos-grub-prompt-")
        self._counter = 0
        self.current_frame: Path | None = None

    def close(self) -> None:
        self._temporary.cleanup()

    def capture(self) -> Path:
        self._counter += 1
        destination = Path(self._temporary.name) / f"frame-{self._counter:04d}.ppm"
        self.qmp.screendump(destination)
        return destination

    def open(self, *, timeout: float, menu_is_ready: bool = False) -> None:
        # ARM may still be in a nested menu, so Escape normalizes it first.
        # AMD64 has already observed and cancelled the top-level countdown.
        if not menu_is_ready:
            self.keyboard.send_boot_key("esc")
        self.keyboard.send_boot_key("c")
        self._wait_for_stable_prompt(timeout=timeout, changed_from=None)

    def submit(self, command: str, *, timeout: float) -> None:
        if self.current_frame is None:
            raise ProtocolError("GRUB command line was not synchronized")
        before = self.current_frame
        # Long GRUB lines contain shifted characters (for example CDLABEL
        # and underscores).  SPICE's asynchronous key events can overtake a
        # shift release and corrupt subsequent characters.  QMP waits for
        # each emulated key release before sending the next one.
        self.qmp.type_text(command)
        self.keyboard.send_boot_key("ret")
        self._wait_for_stable_prompt(timeout=timeout, changed_from=before)

    def boot(self) -> None:
        if self.current_frame is None:
            raise ProtocolError("GRUB command line was not synchronized")
        self.qmp.type_text("boot")
        self.keyboard.send_boot_key("ret")

    def _wait_for_stable_prompt(
        self,
        *,
        timeout: float,
        changed_from: Path | None,
    ) -> None:
        deadline = time.monotonic() + timeout
        previous: Path | None = None
        stable_frames = 0
        while time.monotonic() < deadline:
            frame = self.capture()
            # Menus and entry editors have strong border geometry. A command
            # line has neither; rejecting both prevents an ignored `c` key or
            # accidental `e` shortcut from releasing the next command.
            if (
                grub_menu_layout(frame) is not None
                or grub_editor_layout(frame) is not None
            ):
                previous = None
                stable_frames = 0
                time.sleep(0.1)
                continue
            if (
                changed_from is not None
                and grub_frame_difference(changed_from, frame) < 64
            ):
                previous = frame
                stable_frames = 0
                time.sleep(0.1)
                continue
            if previous is not None and grub_frame_difference(previous, frame) <= 200:
                stable_frames += 1
            else:
                stable_frames = 1
            previous = frame
            if stable_frames >= 3:
                self.current_frame = frame
                return
            time.sleep(0.1)
        raise ProtocolError("Timed out waiting for a stable GRUB command prompt")


class _GraphicalGrubMenuEditor:
    """Synchronize menu/editor transitions through QEMU screendumps."""

    def __init__(self, qmp: QmpClient, *, scratch_dir: Path | None = None):
        self.qmp = qmp
        self._temporary = tempfile.TemporaryDirectory(
            prefix="anduinos-grub-menu-", dir=scratch_dir,
        )
        self._counter = 0
        self.current_frame: Path | None = None
        self._editor_cursor_y: int | None = None

    def close(self) -> None:
        self._temporary.cleanup()

    def capture(self) -> Path:
        self._counter += 1
        destination = Path(self._temporary.name) / f"frame-{self._counter:04d}.ppm"
        self.qmp.screendump(destination)
        return destination

    def wait_for_top_menu(self, timeout: float) -> None:
        """Observe the real menu and hold it before its countdown expires."""

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            frame = self.capture()
            layout = grub_menu_layout(frame)
            if layout is not None and layout.visible_unselected_entries <= 6:
                self.current_frame = frame
                self._editor_cursor_y = None
                # The menu's ten-second countdown is the only race here.
                # Cancel it immediately, then prove both key transitions
                # through the visible selection before navigating further.
                self.cancel_timeout()
                return
            time.sleep(0.1)
        raise ProtocolError("Top-level GRUB menu was not observed before boot")

    def enter_language_submenu(self) -> None:
        if self.current_frame is None:
            raise ProtocolError("Graphical GRUB menu was not synchronized")
        top_frame = self.current_frame
        self.qmp.send_key("ret")
        # The number of visible locales depends on the firmware video mode:
        # a 640x480 BIOS menu shows only three entries in total. Require a
        # painted menu whose contents changed substantially from the top menu
        # instead of assuming a fixed number of visible rows.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            frame = self.capture()
            layout = grub_menu_layout(frame)
            if (
                layout is not None
                and layout.visible_unselected_entries >= 1
                and grub_frame_difference(top_frame, frame) >= 500
            ):
                self.current_frame = frame
                return
            time.sleep(0.1)
        raise ProtocolError("GRUB did not enter the language submenu")

    def enter_advanced_submenu(self) -> None:
        if self.current_frame is None:
            raise ProtocolError("Graphical GRUB menu was not synchronized")
        self.qmp.send_key("ret")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            frame = self.capture()
            layout = grub_menu_layout(frame)
            # Four advanced entries can scroll on smaller firmware displays.
            # Require a changed submenu rather than a fixed visible row count.
            if (layout is not None and layout.visible_unselected_entries >= 1
                    and grub_frame_difference(self.current_frame, frame) >= 500):
                self.current_frame = frame
                return
            time.sleep(0.1)
        raise ProtocolError("GRUB did not enter the advanced submenu")

    def cancel_timeout(self) -> None:
        """Cancel GRUB's countdown and restore the first top-level entry."""

        if self.current_frame is None:
            raise ProtocolError("Graphical GRUB menu was not synchronized")
        original = grub_menu_layout(self.current_frame)
        if original is None or original.visible_unselected_entries > 6:
            raise ProtocolError("Current framebuffer is not the top GRUB menu")
        self.qmp.send_key("down")
        moved = self._wait_for_top_menu_highlight(
            lambda layout: layout.highlight_center != original.highlight_center,
            "GRUB top-level selection did not move while cancelling its timeout",
        )
        self.qmp.send_key("up")
        restored = self._wait_for_top_menu_highlight(
            lambda layout: layout.highlight_center == original.highlight_center,
            "GRUB top-level selection was not restored after cancelling its timeout",
        )
        if moved.highlight_center == restored.highlight_center:
            raise ProtocolError("GRUB timeout cancellation did not traverse two entries")

    def _wait_for_top_menu_highlight(self, predicate, error: str) -> GrubMenuLayout:
        # The signed GRUB path has taken 6-12 seconds to repaint one accepted
        # key under KVM.  Continue polling the semantic highlight rather than
        # treating that latency as lost input or using a fixed sleep.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            frame = self.capture()
            layout = grub_menu_layout(frame)
            if (
                layout is not None
                and layout.visible_unselected_entries <= 6
                and predicate(layout)
            ):
                self.current_frame = frame
                return layout
            time.sleep(0.1)
        raise ProtocolError(error)

    def move_top_selection_down(self) -> None:
        if self.current_frame is None:
            raise ProtocolError("Graphical GRUB menu was not synchronized")
        previous = grub_menu_layout(self.current_frame)
        if previous is None or previous.visible_unselected_entries > 6:
            raise ProtocolError("Current framebuffer is not the top GRUB menu")
        self.qmp.send_key("down")
        self._wait_for_top_menu_highlight(
            lambda layout: layout.highlight_center != previous.highlight_center,
            "GRUB top-level selection did not move",
        )

    def move_selection_down(
        self,
        *,
        minimum_visible_unselected_entries: int = 8,
    ) -> None:
        if self.current_frame is None:
            raise ProtocolError("Graphical GRUB submenu was not synchronized")
        previous = grub_menu_layout(self.current_frame)
        if previous is None:
            raise ProtocolError("Current framebuffer is not a GRUB menu")
        self.qmp.send_key("down")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            frame = self.capture()
            layout = grub_menu_layout(frame)
            if (
                layout is not None
                and layout.visible_unselected_entries
                >= minimum_visible_unselected_entries
                # Once the highlight reaches the bottom of a scrollable
                # submenu, Down changes the visible entries but keeps the
                # highlight at the same screen coordinate.
                and (
                    layout.highlight_center != previous.highlight_center
                    or grub_frame_difference(self.current_frame, frame) >= 100
                )
            ):
                self.current_frame = frame
                return
            time.sleep(0.1)
        raise ProtocolError("GRUB submenu selection did not move")

    def open_editor(self) -> None:
        if self.current_frame is None:
            raise ProtocolError("Graphical GRUB submenu was not synchronized")
        before = self.current_frame
        self.qmp.send_key("e")
        deadline = time.monotonic() + 30
        stable_frames = 0
        previous_editor: Path | None = None
        while time.monotonic() < deadline:
            frame = self.capture()
            layout = grub_editor_layout(frame)
            # The entry has four logical commands, but a locale/timezone-rich
            # linux line may occupy two or more visual rows.  The editor
            # oracle already rejects blank and crowded menu frames; requiring
            # exactly four visual text bands creates a resolution-dependent
            # false failure.
            if layout is not None and layout.visible_command_lines >= 4:
                if (
                    previous_editor is not None
                    and grub_frame_difference(previous_editor, frame) <= 20
                ):
                    stable_frames += 1
                else:
                    stable_frames = 1
                previous_editor = frame
                if (
                    stable_frames >= 3
                    and grub_frame_difference(before, frame) >= 100
                ):
                    self.current_frame = frame
                    self._editor_cursor_y = None
                    return
            else:
                stable_frames = 0
                previous_editor = None
            time.sleep(0.1)
        raise ProtocolError(
            "GRUB did not paint a stable complete menuentry editor"
        )

    def move_editor_cursor_down(self) -> None:
        if self.current_frame is None:
            raise ProtocolError("GRUB editor was not synchronized")
        if grub_editor_layout(self.current_frame) is None:
            raise ProtocolError("Current framebuffer is not a GRUB editor")
        if self._editor_cursor_y is None:
            # The underline cursor blinks.  Observe its actual pre-key
            # position first; otherwise the unchanged old cursor can be
            # mistaken for an acknowledgement of the first Down press.
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                frame = self.capture()
                observed = grub_editor_left_cursor_y(frame)
                if observed is not None:
                    self.current_frame = frame
                    self._editor_cursor_y = observed
                    break
                time.sleep(0.05)
            else:
                raise ProtocolError("GRUB editor cursor was not visible before Down")
        previous_y = self._editor_cursor_y
        assert previous_y is not None
        before = self.current_frame
        self.qmp.send_key("down")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            frame = self.capture()
            current_y = grub_editor_left_cursor_y(frame)
            # A wrapped kernel argument can contain a unique underline-like
            # glyph stroke in the left command column.  If the real blinking
            # cursor was absent from the baseline frame, that later stroke can
            # become the static oracle's best candidate and have a greater Y
            # coordinate than the real cursor after Down.  Direction is not a
            # reliable property of two independently observed candidates;
            # require an actual position change plus a framebuffer repaint.
            if (
                current_y is not None
                and current_y != previous_y
                and grub_frame_difference(before, frame) >= 8
            ):
                self.current_frame = frame
                self._editor_cursor_y = current_y
                return
            time.sleep(0.05)
        raise ProtocolError("GRUB editor cursor did not move to the next line")

    def move_editor_cursor_to_end(self) -> None:
        """Wait until GRUB has applied End to the selected linux line."""

        if self.current_frame is None or self._editor_cursor_y is None:
            raise ProtocolError("GRUB editor cursor is not synchronized")
        before = self.current_frame
        previous_y = self._editor_cursor_y
        self.qmp.send_key("end")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            frame = self.capture()
            observed_left_y = grub_editor_left_cursor_y(frame)
            if (
                grub_editor_layout(frame) is not None
                # Wrapped kernel arguments start again in GRUB's left command
                # column.  A unique stroke in that text can resemble the
                # underline cursor, so require the cursor to leave its exact
                # pre-End row instead of requiring the entire column to have
                # no cursor-like strokes at all.
                and observed_left_y != previous_y
                and grub_frame_difference(before, frame) >= 8
            ):
                self.current_frame = frame
                self._editor_cursor_y = None
                return
            time.sleep(0.05)
        raise ProtocolError("GRUB editor cursor did not move to the line end")

    def type_text_verified(self, value: str) -> None:
        """Inject editor text one character at a time with framebuffer ACKs."""

        if self.current_frame is None or not value:
            raise ProtocolError("GRUB editor is not ready for verified text input")
        for index, character in enumerate(value):
            before = self.current_frame
            self.qmp.type_text(character, interval=0)
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                frame = self.capture()
                if (
                    grub_editor_layout(frame) is not None
                    and grub_frame_difference(before, frame) >= 2
                ):
                    self.current_frame = frame
                    break
                time.sleep(0.03)
            else:
                raise ProtocolError(
                    "GRUB did not paint verified text character "
                    f"{index + 1}/{len(value)}"
                )

    def wait_for_change(
        self,
        before: Path,
        *,
        timeout: float,
        minimum_change: int,
    ) -> Path:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            frame = self.capture()
            if grub_frame_difference(before, frame) >= minimum_change:
                self.current_frame = frame
                return frame
            time.sleep(0.1)
        raise ProtocolError("GRUB framebuffer did not reflect the requested action")

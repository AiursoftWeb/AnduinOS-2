"""Deterministic visual assertions over QEMU screendumps."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from .errors import TestFailure


@dataclass(frozen=True)
class GrubMenuLayout:
    """Resolution-independent geometry of one painted GRUB menu."""

    top: int
    bottom: int
    highlight_center: int
    visible_unselected_entries: int


@dataclass(frozen=True)
class GrubEditorLayout:
    """Geometry and command content of a painted GRUB entry editor."""

    top: int
    bottom: int
    visible_command_lines: int
    left: int = 0
    right: int = 0


def grub_frame_difference(first: Path, second: Path) -> int:
    """Count changed foreground pixels while ignoring color-only firmware noise."""

    before_width, before_height, before_rgb = _read_ppm_rgb(first)
    after_width, after_height, after_rgb = _read_ppm_rgb(second)
    if (before_width, before_height) != (after_width, after_height):
        return before_width * before_height
    if _is_hyperfluent_frame(before_width, before_height, before_rgb):
        # The themed selection bar is gray on dark blue: its movement may not
        # cross the stock menu's foreground threshold of 96. Include both the
        # menu and centered editor, but omit the independently ticking footer.
        left, right = before_width * 6 // 100, before_width * 76 // 100
        top, bottom = before_height * 24 // 100, before_height * 77 // 100
        changed = 0
        for y in range(top, bottom):
            for x in range(left, right):
                offset = (y * before_width + x) * 3
                if max(
                    abs(before_rgb[offset + channel] - after_rgb[offset + channel])
                    for channel in range(3)
                ) >= 18:
                    changed += 1
        return changed
    before = before_rgb[0::3]
    after = after_rgb[0::3]
    first_mask = bytes(value >= 96 for value in before)
    second_mask = bytes(value >= 96 for value in after)
    return sum(left != right for left, right in zip(first_mask, second_mask, strict=True))


def grub_menu_layout(frame: Path) -> GrubMenuLayout | None:
    """Return semantic menu geometry; editor and firmware frames return None."""

    width, height, rgb = _read_ppm_rgb(frame)
    if width < 320 or height < 200:
        return None
    if _is_hyperfluent_frame(width, height, rgb):
        return _hyperfluent_menu_layout(width, height, rgb)
    grayscale = rgb[0::3]
    if sum(value <= 48 for value in grayscale) < width * height * 3 // 4:
        return None
    wide_rows: list[int] = []
    # Stock GRUB places the lower border according to its active video mode.
    # The release ISO can put it below 87.5% at 1920x1080; the help text is
    # not a full-width band, so scan the entire frame for real borders.
    for y in range(height):
        row = grayscale[y * width : (y + 1) * width]
        if sum(96 <= value <= 240 for value in row) >= width * 7 // 10:
            wide_rows.append(y)
    wide_bands = _integer_bands(wide_rows, maximum_gap=0)
    if len(wide_bands) < 3:
        return None
    top = wide_bands[0][0]
    bottom = wide_bands[-1][1]
    interior = wide_bands[1:-1]
    highlight = max(interior, key=lambda band: band[1] - band[0])
    if highlight[1] - highlight[0] + 1 < 8 or bottom - top < height // 4:
        return None

    active_rows: list[int] = []
    # Stay comfortably inside the vertical border; its two antialiased pixels
    # otherwise make every interior scanline look like one giant text band.
    left = width // 20
    right = width - left
    for y in range(top + 4, bottom - 3):
        if highlight[0] <= y <= highlight[1]:
            continue
        row = grayscale[y * width + left : y * width + right]
        if sum(value >= 96 for value in row) >= max(3, width // 1000):
            active_rows.append(y)
    entry_bands = _integer_bands(active_rows, maximum_gap=2)
    return GrubMenuLayout(
        top=top,
        bottom=bottom,
        highlight_center=(highlight[0] + highlight[1]) // 2,
        visible_unselected_entries=len(entry_bands),
    )


def grub_unlock_prompt_visible(frame: Path) -> bool:
    """Require the graphical LUKS unlock terminal box with its cryptomount prompt."""

    width, height, rgb = _read_ppm_rgb(frame)
    if width < 640 or height < 400:
        return False
    if _is_hyperfluent_frame(width, height, rgb):
        return False
    for x_percent, y_percent in ((2, 10), (98, 10), (2, 90), (98, 90)):
        offset = ((height * y_percent // 100) * width + width * x_percent // 100) * 3
        red, green, blue = rgb[offset : offset + 3]
        if not (red <= 45 and green <= 65 and blue <= 90 and blue >= red + 6):
            return False

    border_left = width * 15 // 100
    border_right = width * 85 // 100
    border_min_pixels = (border_right - border_left) * 7 // 10
    top_border_y: int | None = None
    for y in range(height * 25 // 100, height * 36 // 100):
        accent = 0
        for x in range(border_left, border_right):
            offset = (y * width + x) * 3
            red, green, blue = rgb[offset : offset + 3]
            if blue >= 165 and green >= 85 and red <= 95 and blue >= red + 100:
                accent += 1
        if accent >= border_min_pixels:
            top_border_y = y
            break
    if top_border_y is None:
        return False

    text_left = width * 8 // 100
    text_right = width * 70 // 100
    min_bright = max(4, width // 300)
    active_rows: list[int] = []
    for y in range(top_border_y + 4, min(height - 8, top_border_y + 240)):
        bright = 0
        for x in range(text_left, text_right):
            offset = (y * width + x) * 3
            if min(rgb[offset : offset + 3]) >= 145:
                bright += 1
        if bright >= min_bright:
            active_rows.append(y)
    # The unlock banner prints a 3-line instruction block (whose glyph rows sit
    # 1-2px apart in anduinos-unicode-16.pf2), followed by a blank line (~17px)
    # and cryptomount's "Enter passphrase..." prompt below it.
    blocks = [
        band
        for band in _integer_bands(active_rows, maximum_gap=6)
        if band[1] - band[0] + 1 >= 6
    ]
    if len(blocks) < 2 or len(active_rows) < 34:
        return False
    return any(
        next_band[0] - prev_band[1] - 1 >= 14
        for prev_band, next_band in zip(blocks, blocks[1:])
    )


def _text_console_geometry(frame: Path) -> tuple[int, int, list[int], list[int]] | None:
    """Inspect a black-background UEFI text console frame (non-graphical)."""

    width, height, rgb = _read_ppm_rgb(frame)
    if width < 640 or height < 400:
        return None
    if _is_hyperfluent_frame(width, height, rgb):
        return None
    # UEFI SimpleTextOutput paints light text on a pure black background.
    # Reject blue graphical unlock (#101b2b) or any colored theme background.
    for x_percent, y_percent in ((2, 2), (98, 2), (2, 98), (98, 98)):
        offset = ((height * y_percent // 100) * width + width * x_percent // 100) * 3
        red, green, blue = rgb[offset : offset + 3]
        if max(red, green, blue) > 24:
            return None

    bright_rows: list[int] = []
    wide_rows: list[int] = []
    min_text_pixels = max(4, width // 300)
    wide_threshold = width * 55 // 100
    total_bright = 0
    for y in range(height):
        row_start = y * width * 3
        bright = 0
        for x in range(width):
            offset = row_start + x * 3
            red, green, _blue = rgb[offset : offset + 3]
            # Text console foreground glyphs and borders are white/light-gray
            # or Debian cyan (0, 152, 152); exclude flat ANSI blue background.
            if max(red, green) >= 140:
                bright += 1
        total_bright += bright
        if bright >= min_text_pixels:
            bright_rows.append(y)
        if bright >= wide_threshold:
            wide_rows.append(y)
    if total_bright < 80 or total_bright > width * height * 35 // 100:
        return None
    return width, height, bright_rows, wide_rows


def grub_text_console_frame(frame: Path) -> bool:
    """Return True for a non-graphical black-background UEFI text console screen."""

    return _text_console_geometry(frame) is not None


def grub_text_menu_visible(frame: Path) -> bool:
    """Detect GRUB's classic text-console menu (box borders or highlight bar)."""

    geometry = _text_console_geometry(frame)
    if geometry is None:
        return False
    _width, _height, _bright_rows, wide_rows = geometry
    # Stock GRUB text menu renders both horizontal frame borders and a solid
    # light highlight bar spanning the selected entry.
    bands = _integer_bands(wide_rows, maximum_gap=2)
    return len(bands) >= 2


def grub_text_unlock_prompt_visible(frame: Path) -> bool:
    """Detect the plain-text LUKS unlock instructions and cryptomount prompt."""

    geometry = _text_console_geometry(frame)
    if geometry is None:
        return False
    _width, height, bright_rows, wide_rows = geometry
    # Reject the text menu box (which has wide border/selection bars).
    if len(_integer_bands(wide_rows, maximum_gap=2)) >= 2:
        return False
    upper_rows = [y for y in bright_rows if y < height * 70 // 100]
    blocks = [
        band
        for band in _integer_bands(upper_rows, maximum_gap=4)
        if band[1] - band[0] + 1 >= 5
    ]
    # Prompt displays banner/instructions + blank line + cryptomount prompt.
    return len(blocks) >= 2 and len(upper_rows) >= 20


def hyperfluent_grub_visible(frame: Path) -> bool:
    """Require the actual branded artwork, not GRUB's functional text fallback."""

    return _is_hyperfluent_frame(*_read_ppm_rgb(frame))


def grub_frame_size(frame: Path) -> tuple[int, int]:
    """Return the video mode actually painted by GRUB, not a config promise."""

    width, height, _ = _read_ppm_rgb(frame)
    return width, height


def grub_editor_layout(frame: Path) -> GrubEditorLayout | None:
    """Return a semantic editor layout; blank, menu, and boot frames fail."""

    width, height, rgb = _read_ppm_rgb(frame)
    if _is_hyperfluent_frame(width, height, rgb):
        return _hyperfluent_editor_layout(width, height, rgb)
    grayscale = rgb[0::3]
    wide_rows = [
        y
        for y in range(height)
        if sum(
            96 <= value <= 240
            for value in grayscale[y * width : (y + 1) * width]
        )
        >= width * 7 // 10
    ]
    border_bands = _integer_bands(wide_rows, maximum_gap=0)
    if len(border_bands) != 2:
        return None
    top = border_bands[0][0]
    bottom = border_bands[1][1]
    if bottom - top < height // 4:
        return None
    active_rows: list[int] = []
    # Stay comfortably inside both vertical borders.  The first command starts
    # at a fixed x~=14 in stock GRUB but extends far past this inset, while the
    # remaining linux/initrd lines are already indented.
    left = width // 20
    right = width - left
    for y in range(top + 4, bottom - 4):
        row = grayscale[y * width + left : y * width + right]
        if sum(value >= 96 for value in row) >= max(3, width // 1000):
            active_rows.append(y)
    command_bands = _integer_bands(active_rows, maximum_gap=2)
    # Supported locale entries contain setparams, gfxpayload, linux and initrd.
    # Entry contents are not limited to four commands: a real To Go entry
    # includes an optical-media guard before linux/initrd. The two editor
    # borders distinguish it from a painted menu; do not reject a valid
    # editor just because product logic added lines to the entry.
    if len(command_bands) < 3:
        return None
    return GrubEditorLayout(
        top=top,
        bottom=bottom,
        visible_command_lines=len(command_bands),
        left=width // 40,
        right=width - width // 40,
    )


def grub_editor_left_cursor_y(frame: Path) -> int | None:
    """Locate GRUB's underline cursor beside the active editor's left edge."""

    layout = grub_editor_layout(frame)
    if layout is None:
        return None
    width, _height, grayscale = _read_ppm_grayscale(frame)
    # The left-anchored theme starts near 7% of the screen; stock GRUB's
    # synthetic inset is only 2.5%. The old centered-theme threshold missed
    # the real cursor after moving the editor beside the menu.
    themed = layout.left >= width // 20
    scan_left = layout.left if themed else 0
    scan_right = min(width, scan_left + width // 16)
    minimum_width = max(6, width // 240)
    maximum_width = max(24, width // 40)
    candidates: list[tuple[int, int, int]] = []
    for y in range(layout.top + 4, layout.bottom - 4):
        row = grayscale[y * width : (y + 1) * width]
        start: int | None = None
        for x in range(scan_left, scan_right):
            painted = row[x] >= 96
            if painted and start is None:
                start = x
            elif not painted and start is not None:
                run_width = x - start
                if minimum_width <= run_width <= maximum_width:
                    candidates.append((start, x - 1, y))
                start = None
    groups: dict[tuple[int, int], list[int]] = {}
    for left, right, y in candidates:
        # Stock GRUB keeps a roughly 26 px text inset even at 640x480.
        # A purely proportional limit (640 // 35 == 18) misses its cursor.
        if left <= (layout.left + width // 35 if themed else max(32, width // 35)):
            groups.setdefault((left, right), []).append(y)
    candidates: list[tuple[int, int, int]] = []
    for (left, right), rows in groups.items():
        bands = [
            (top, bottom)
            for top, bottom in _integer_bands(rows, maximum_gap=0)
            if 2 <= bottom - top + 1 <= 4
        ]
        # Horizontal strokes in the first command's glyphs recur at multiple
        # heights with the same x-range.  GRUB's underline cursor is one
        # unique solid band and is wider than those nearby glyph strokes.
        if len(bands) == 1:
            top, bottom = bands[0]
            candidates.append((right - left + 1, -left, (top + bottom) // 2))
    if candidates:
        best = max(candidates)
        competing_widths = [width for width, left, _y in candidates if (width, left) != best[:2]]
        if not competing_widths or best[0] >= max(competing_widths) + 2:
            return best[2]
    return None


def _integer_bands(values: list[int], *, maximum_gap: int) -> list[tuple[int, int]]:
    bands: list[list[int]] = []
    for value in values:
        if not bands or value - bands[-1][-1] > maximum_gap + 1:
            bands.append([])
        bands[-1].append(value)
    return [(band[0], band[-1]) for band in bands]


def _is_hyperfluent_frame(width: int, height: int, rgb: bytes) -> bool:
    """Identify the packaged blue artwork, not a generic dark firmware page."""

    if width < 640 or height < 400:
        return False
    # UEFI text console (including Debian/Ubuntu menu_color_normal=cyan/blue)
    # leaves pure-black outer margins, whereas HyperFluent fills the frame.
    if all(
        max(
            rgb[
                ((height * y_percent // 100) * width + width * x_percent // 100) * 3 :
                ((height * y_percent // 100) * width + width * x_percent // 100) * 3 + 3
            ]
        )
        <= 8
        for x_percent, y_percent in ((2, 2), (98, 2), (2, 98), (98, 98))
    ):
        return False
    for x_percent, y_percent in ((85, 50), (75, 55), (82, 65)):
        offset = ((height * y_percent // 100) * width + width * x_percent // 100) * 3
        red, green, blue = rgb[offset : offset + 3]
        if blue >= 95 and blue >= red + 65 and blue >= green + 35:
            return True
    return False


def _hyperfluent_menu_layout(width: int, height: int, rgb: bytes) -> GrubMenuLayout | None:
    """Recognize visible rows and the selection bar in HyperFluent's viewport."""

    top, bottom = height * 40 // 100, height * 77 // 100
    left, right = width * 11 // 100, width * 44 // 100
    text_rows: list[int] = []
    for y in range(top, bottom):
        bright = 0
        for x in range(left, right):
            offset = (y * width + x) * 3
            if min(rgb[offset : offset + 3]) >= 145:
                bright += 1
        if bright >= max(5, width // 240):
            text_rows.append(y)
    entries = [
        band for band in _integer_bands(text_rows, maximum_gap=2)
        if 6 <= band[1] - band[0] + 1 <= 30
    ]
    if not 2 <= len(entries) <= 7:
        return None

    selection_rows: list[int] = []
    sample_x = width * 44 // 100
    for y in range(top, bottom):
        offset = (y * width + sample_x) * 3
        red, green, blue = rgb[offset : offset + 3]
        if 38 <= red <= 110 and 45 <= green <= 130 and 55 <= blue <= 150:
            selection_rows.append(y)
    selections = [
        band for band in _integer_bands(selection_rows, maximum_gap=1)
        if 18 <= band[1] - band[0] + 1 <= 65
    ]
    if len(selections) != 1:
        return None
    highlight_center = sum(selections[0]) // 2
    if not any(abs(highlight_center - sum(band) // 2) <= 25 for band in entries):
        return None
    return GrubMenuLayout(
        top=height * 39 // 100,
        bottom=height * 81 // 100,
        highlight_center=highlight_center,
        visible_unselected_entries=len(entries) - 1,
    )


def _hyperfluent_editor_layout(width: int, height: int, rgb: bytes) -> GrubEditorLayout | None:
    """Recognize GRUB's editor overlay, whether centered or left-anchored."""

    gray_rows: list[tuple[int, int, int]] = []
    blue_rows: list[tuple[int, int, int]] = []
    # At 1440x900 the left-anchored editor's lower border is near 76% of the
    # screen. The previous 75% cutoff saw only the upper border.
    for y in range(height // 4, height * 83 // 100):
        gray_pixels: list[int] = []
        blue_pixels: list[int] = []
        for x in range(width // 40, width - width // 40):
            offset = (y * width + x) * 3
            red, green, blue = rgb[offset : offset + 3]
            gray = (
                min(red, green, blue) >= 145
                and max(red, green, blue) - min(red, green, blue) <= 20
            )
            # Installed GRUB can use its blue terminal palette for the editor
            # instead of the Live menu's gray. The complete frame geometry
            # and command rows below still distinguish it from menu artwork.
            blue_border = blue >= 150 and red <= 65 and green <= 110
            if gray:
                gray_pixels.append(x)
            if blue_border:
                blue_pixels.append(x)
        if len(gray_pixels) >= width * 2 // 5:
            gray_rows.append((y, gray_pixels[0], gray_pixels[-1]))
        if blue_pixels:
            # The wallpaper is blue too. Require one continuous box edge,
            # rather than extending its bounds to unrelated artwork pixels.
            left, right = max(
                _integer_bands(blue_pixels, maximum_gap=0),
                key=lambda band: band[1] - band[0],
            )
            if right - left + 1 >= width * 2 // 5:
                blue_rows.append((y, left, right))
    # Keep palette candidates separate: mixing gray edges with blue artwork
    # can reject an otherwise complete gray editor. Prefer the original path.
    border_rows = gray_rows
    border_bands = _integer_bands([row[0] for row in border_rows], maximum_gap=0)
    # GRUB's blue box has two strokes separated by two raster rows. Treat
    # those strokes as one edge, while keeping the top and bottom distinct.
    if len(border_bands) != 2:
        border_rows = blue_rows
        border_bands = _integer_bands([row[0] for row in border_rows], maximum_gap=2)
    if len(border_bands) != 2:
        return None
    top, bottom = border_bands[0][0], border_bands[1][1]
    left = min(row[1] for row in border_rows)
    right = max(row[2] for row in border_rows)
    if bottom - top < height // 5:
        return None
    active_rows: list[int] = []
    for y in range(top + 4, bottom - 4):
        bright = 0
        for x in range(left + 4, right - 4):
            offset = (y * width + x) * 3
            if min(rgb[offset : offset + 3]) >= 96:
                bright += 1
        if bright >= max(3, width // 1000):
            active_rows.append(y)
    command_bands = _integer_bands(active_rows, maximum_gap=2)
    if len(command_bands) < 3:
        return None
    return GrubEditorLayout(
        top=top,
        bottom=bottom,
        visible_command_lines=len(command_bands),
        left=left,
        right=right,
    )


def _read_ppm_grayscale(path: Path) -> tuple[int, int, bytes]:
    width, height, rgb = _read_ppm_rgb(path)
    return width, height, rgb[0::3]


def _read_ppm_rgb(path: Path) -> tuple[int, int, bytes]:
    """Read QEMU's P6 screendump without invoking an image-codec extension."""

    try:
        with path.open("rb") as stream:
            def token() -> bytes:
                while True:
                    value = stream.read(1)
                    if not value:
                        raise TestFailure(f"Truncated PPM header: {path.name}")
                    if value == b"#":
                        stream.readline()
                        continue
                    if not value.isspace():
                        break
                result = bytearray(value)
                while True:
                    value = stream.read(1)
                    if not value or value.isspace():
                        return bytes(result)
                    result.extend(value)
                    if len(result) > 32:
                        raise TestFailure(
                            f"Unsafe PPM header token in {path.name}"
                        )

            magic = token()
            width_token = token()
            height_token = token()
            maximum_token = token()
            if magic != b"P6" or maximum_token != b"255":
                raise TestFailure(f"Unsupported PPM screendump: {path.name}")
            try:
                width = int(width_token)
                height = int(height_token)
            except ValueError as error:
                raise TestFailure(f"Invalid PPM dimensions: {path.name}") from error
            if (
                not 1 <= width <= 16384
                or not 1 <= height <= 16384
                or width * height > 64 * 1024 * 1024
            ):
                raise TestFailure(f"Unsafe PPM dimensions: {width}x{height}")
            expected = width * height * 3
            rgb = stream.read(expected + 1)
    except OSError as error:
        raise TestFailure(f"Cannot read PPM screendump {path.name}: {error}") from error
    if len(rgb) != expected:
        raise TestFailure(
            f"Incomplete PPM screendump {path.name}: {len(rgb)}/{expected} RGB bytes"
        )
    return width, height, rgb


def assert_font_fixture(screenshot: Path, report: Path) -> None:
    """Reject monochrome/tofu rendering of the acceptance font fixture."""

    with Image.open(screenshot) as source:
        image = source.convert("RGB")
    width, height = image.size
    pixels = _pixels(image)
    green = sum(
        1
        for red, value, blue in pixels
        if value >= 90 and value >= red + 25 and value >= blue + 10
    )
    white = sum(1 for red, value, blue in pixels if min(red, value, blue) >= 235)
    lower = image.crop((0, height // 2, width, height))
    lower_dark = sum(
        1
        for red, value, blue in _pixels(lower)
        if max(red, value, blue) <= 100
    )
    values = {
        "width": width,
        "height": height,
        "green_pixels": green,
        "white_pixels": white,
        "lower_half_dark_pixels": lower_dark,
    }
    report.write_text(json.dumps(values, indent=2) + "\n", encoding="utf-8")
    minimum_area = max(100, width * height // 5000)
    if green < minimum_area:
        raise TestFailure(
            "The rendered pistol is not green; Twemoji color rendering was not observed "
            f"({green} green pixels, expected at least {minimum_area})"
        )
    if white < width * height // 2:
        raise TestFailure("The deterministic full-screen font fixture was not visible")
    if lower_dark < minimum_area:
        raise TestFailure("The Chinese acceptance phrase produced no visible glyphs")


def assert_pointer_motion(before: Path, after: Path, report: Path) -> None:
    """Prove that GDM painted a movable cursor at two requested positions."""

    with Image.open(before) as source:
        first = source.convert("RGB")
    with Image.open(after) as source:
        second = source.convert("RGB")
    if first.size != second.size:
        raise TestFailure("GDM pointer frames have different dimensions")
    width, height = first.size
    first_pixels = first.load()
    second_pixels = second.load()
    changed: list[tuple[int, int]] = []
    for y in range(int(height * 0.25), int(height * 0.75)):
        for x in range(width):
            if max(
                abs(first_pixels[x, y][channel] - second_pixels[x, y][channel])
                for channel in range(3)
            ) >= 30:
                changed.append((x, y))
    left = sum(
        1
        for x, y in changed
        if width * 0.12 <= x <= width * 0.38
        and height * 0.32 <= y <= height * 0.68
    )
    right = sum(
        1
        for x, y in changed
        if width * 0.62 <= x <= width * 0.88
        and height * 0.32 <= y <= height * 0.68
    )
    values = {
        "screen_size": [width, height],
        "changed_pixels": len(changed),
        "left_target_changed_pixels": left,
        "right_target_changed_pixels": right,
    }
    report.write_text(json.dumps(values, indent=2) + "\n", encoding="utf-8")
    if left < 12 or right < 12:
        raise TestFailure(
            "Moving the absolute pointer did not repaint a cursor at both GDM "
            f"target positions (left={left}, right={right})"
        )
    if len(changed) > width * height // 25:
        raise TestFailure(
            "GDM pointer frames changed too broadly for a cursor-only oracle "
            f"({len(changed)} pixels)"
        )


def assert_start_button_logo(
    frame: Path,
    template: Path,
    bounds: list[object],
    report: Path,
) -> None:
    """Match the rendered Start button to the installed AnduinOS SVG template."""

    _assert_anduinos_logo(
        frame,
        template,
        bounds,
        report,
        context="Start button",
        allow_bottom_panel_fallback=True,
    )


def assert_settings_about_logo(
    frame: Path,
    templates: list[Path],
    bounds: list[object],
    report: Path,
) -> None:
    """Match Settings' visible system logo to one shipped light/dark asset."""

    if len(templates) != 2 or len(set(templates)) != 2:
        raise TestFailure(
            "GNOME Settings did not return both installed About logo variants"
        )
    attempts: list[dict[str, str]] = []
    for index, template in enumerate(templates):
        attempt_report = report.with_name(f"{report.stem}-{index}{report.suffix}")
        try:
            _assert_anduinos_logo(
                frame,
                template,
                bounds,
                attempt_report,
                context="GNOME Settings About logo",
                allow_bottom_panel_fallback=False,
                search_entire_frame=True,
            )
        except TestFailure as error:
            attempts.append({"template": str(template), "error": str(error)})
            continue
        report.write_text(
            json.dumps(
                {
                    "matched_template": str(template),
                    "analysis": str(attempt_report),
                    "failed_variants": attempts,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        return
    report.write_text(
        json.dumps({"failed_variants": attempts}, indent=2) + "\n",
        encoding="utf-8",
    )
    raise TestFailure(
        "The visible GNOME Settings About logo matched neither installed "
        f"AnduinOS asset: {attempts}"
    )


def assert_swapcontrol_green(frame: Path, report: Path) -> None:
    """Require Swap Control's dashboard to paint a substantial green region."""

    with Image.open(frame) as source:
        image = source.convert("RGB")
    width, height = image.size
    green_points = []
    for y in range(height):
        for x in range(width):
            red, green, blue = image.getpixel((x, y))
            if green >= 90 and green >= red + 24 and green >= blue + 8:
                green_points.append((x, y))
    if green_points:
        xs = [point[0] for point in green_points]
        ys = [point[1] for point in green_points]
        bounds = [min(xs), min(ys), max(xs) + 1, max(ys) + 1]
    else:
        bounds = [0, 0, 0, 0]
    values = {
        "screen_size": [width, height],
        "green_pixels": len(green_points),
        "green_fraction": round(len(green_points) / (width * height), 5),
        "green_bounds": bounds,
    }
    report.write_text(json.dumps(values, indent=2) + "\n", encoding="utf-8")
    green_width = bounds[2] - bounds[0]
    green_height = bounds[3] - bounds[1]
    if len(green_points) < max(500, width * height // 2000):
        raise TestFailure(
            "Swap Control did not paint enough of its green dashboard state: "
            f"{values}"
        )
    if green_width < 60 or green_height < 60:
        raise TestFailure(
            "Swap Control green pixels did not form a substantial UI region: "
            f"{values}"
        )


def assert_cpu_z_thumbnail(frame: Path, report: Path) -> None:
    """Require CPU-Z's embedded white-chip-on-purple icon, not a generic icon."""

    try:
        with Image.open(frame) as source:
            image = source.convert("RGB")
    except (OSError, ValueError) as error:
        raise TestFailure(f"CPU-Z thumbnail is not a readable image: {error}")
    width, height = image.size
    pixels = _pixels(image)
    white = sum(1 for red, green, blue in pixels if min(red, green, blue) >= 235)
    purple = sum(
        1
        for red, green, blue in pixels
        if blue >= 75 and blue >= red + 35 and blue >= green + 55
    )
    center = image.getpixel((width // 2, height // 2))
    corners = (
        image.getpixel((0, 0)),
        image.getpixel((width - 1, 0)),
        image.getpixel((0, height - 1)),
        image.getpixel((width - 1, height - 1)),
    )
    values = {
        "image_size": [width, height],
        "white_pixels": white,
        "purple_pixels": purple,
        "center_rgb": list(center),
        "corner_rgb": [list(value) for value in corners],
    }
    report.write_text(json.dumps(values, indent=2) + "\n", encoding="utf-8")
    area = width * height
    if width < 128 or height < 128 or width != height:
        raise TestFailure(f"CPU-Z thumbnail has an implausible size: {width}x{height}")
    if white < area // 8 or purple < area // 2:
        raise TestFailure(
            "CPU-Z thumbnail does not contain its embedded white/purple artwork: "
            f"{values}"
        )
    if min(center) < 235:
        raise TestFailure("CPU-Z thumbnail lost the white center of its chip icon")
    if any(
        not (blue >= 75 and blue >= red + 35 and blue >= green + 55)
        for red, green, blue in corners
    ):
        raise TestFailure("CPU-Z thumbnail lost its purple corner background")


def _wechat_qr_candidates(screen: Image.Image) -> list[dict[str, object]]:
    """Locate dense square black/white patterns with a green login label below.

    Search pixels rather than compositor metadata: native Wayland clients do
    not expose EWMH geometry, and WeChat follows the desktop's dark theme.
    """
    width, height = screen.size
    pixels = list(_pixels(screen))
    binary = [max(pixel) < 100 for pixel in pixels]
    rows = [sum(binary[y * width + x] != binary[y * width + x - 1]
                for x in range(1, width)) for y in range(height)]
    columns = [sum(binary[y * width + x] != binary[(y - 1) * width + x]
                   for y in range(1, height)) for x in range(width)]
    row_bands = _integer_bands([i for i, count in enumerate(rows) if count >= 10], maximum_gap=3)
    column_bands = _integer_bands([i for i, count in enumerate(columns) if count >= 10], maximum_gap=3)
    candidates = []
    for top, bottom in row_bands:
        for left, right in column_bands:
            w, h = right - left + 1, bottom - top + 1
            if not (90 <= w <= 500 and 90 <= h <= 500 and 0.8 <= w / h <= 1.25):
                continue
            qr = list(_pixels(screen.crop((left, top, right + 1, bottom + 1))))
            dark = sum(max(pixel) < 100 for pixel in qr)
            light = sum(min(pixel) > 205 for pixel in qr)
            mask = [max(pixel) < 100 for pixel in qr]
            horizontal = sum(mask[y * w + x] != mask[y * w + x - 1]
                             for y in range(h) for x in range(1, w))
            vertical = sum(mask[y * w + x] != mask[(y - 1) * w + x]
                           for y in range(1, h) for x in range(w))
            label = screen.crop((max(0, left - w // 3), bottom + 1,
                                 min(width, right + 1 + w // 3), min(height, bottom + 1 + h)))
            green = sum(g >= 100 and g >= r + 35 and g >= b + 20 for r, g, b in _pixels(label))
            if (0.2 <= dark / (w * h) <= 0.7 and light >= w * h * 0.25
                    and horizontal >= 500 and vertical >= 500 and green >= 50):
                candidates.append({"qr_bounds": [left, top, w, h], "dark_pixels": dark,
                                   "light_pixels": light, "horizontal_transitions": horizontal,
                                   "vertical_transitions": vertical, "green_label_pixels": green})
    return candidates


def assert_wechat_login_window(
    frame: Path,
    report: Path,
    evidence: object,
) -> None:
    """Require visible QR login content on either supported compositor path."""

    if not isinstance(evidence, dict):
        raise TestFailure("WeChat visual evidence is not an object")
    window = evidence.get("main_window")
    if evidence.get("observation") == "gnome-shell-taskbar+visual":
        try:
            with Image.open(frame) as source:
                screen = source.convert("RGB")
        except (OSError, ValueError) as error:
            raise TestFailure(f"WeChat screenshot is unreadable: {error}") from error
        candidates = _wechat_qr_candidates(screen)
        report.write_text(json.dumps({"screen_size": list(screen.size),
                                     "qr_candidates": candidates}, indent=2) + "\n", encoding="utf-8")
        if len(candidates) != 1:
            raise TestFailure("WeChat screen does not contain exactly one visible QR login UI")
        return
    if not isinstance(window, dict):
        raise TestFailure("WeChat visual evidence has no main X11 window")
    try:
        left = int(window["x"])
        top = int(window["y"])
        width = int(window["width"])
        height = int(window["height"])
    except (KeyError, TypeError, ValueError) as error:
        raise TestFailure("WeChat returned malformed X11 window geometry") from error
    try:
        with Image.open(frame) as source:
            screen = source.convert("RGB")
    except (OSError, ValueError) as error:
        raise TestFailure(f"WeChat screenshot is unreadable: {error}") from error
    screen_width, screen_height = screen.size
    if (
        width < 200
        or height < 250
        or left < 0
        or top < 0
        or left + width > screen_width
        or top + height > screen_height
    ):
        raise TestFailure(
            f"WeChat returned unusable visible window geometry: {[left, top, width, height]}"
        )
    crop = screen.crop((left, top, left + width, top + height))
    candidates = _wechat_qr_candidates(crop)
    if len(candidates) == 1:
        report.write_text(json.dumps({"window": window, "qr_candidates": candidates}, indent=2)
                          + "\n", encoding="utf-8")
        return
    qr = crop.crop(
        (
            round(width * 0.15),
            round(height * 0.10),
            round(width * 0.85),
            round(height * 0.62),
        )
    )
    qr_pixels = _pixels(qr)
    crop_pixels = _pixels(crop)
    dark = sum(max(pixel) < 70 for pixel in qr_pixels)
    light = sum(min(pixel) > 215 for pixel in qr_pixels)
    green = sum(
        green >= 130 and green >= red + 50 and green >= blue + 35
        for red, green, blue in crop_pixels
    )
    bright = sum(min(pixel) > 205 for pixel in crop_pixels)
    binary = [max(pixel) < 100 for pixel in qr_pixels]
    qr_width, qr_height = qr.size
    horizontal_transitions = sum(
        binary[row * qr_width + column]
        != binary[row * qr_width + column - 1]
        for row in range(qr_height)
        for column in range(1, qr_width)
    )
    vertical_transitions = sum(
        binary[row * qr_width + column]
        != binary[(row - 1) * qr_width + column]
        for row in range(1, qr_height)
        for column in range(qr_width)
    )
    values = {
        "screen_size": [screen_width, screen_height],
        "window": window,
        "crop_size": [width, height],
        "qr_region_size": [qr_width, qr_height],
        "qr_dark_pixels": dark,
        "qr_light_pixels": light,
        "qr_horizontal_transitions": horizontal_transitions,
        "qr_vertical_transitions": vertical_transitions,
        "green_pixels": green,
        "bright_window_pixels": bright,
    }
    report.write_text(json.dumps(values, indent=2) + "\n", encoding="utf-8")
    qr_area = max(1, qr_width * qr_height)
    window_area = width * height
    if (
        dark < qr_area * 0.05
        or light < qr_area * 0.40
        or horizontal_transitions < 500
        or vertical_transitions < 500
        or green < 50
        or (bright < window_area * 0.50 and not _wechat_qr_candidates(crop))
    ):
        raise TestFailure(
            "The mapped WeChat window does not visibly contain its QR login UI"
        )


def assert_fixture_quadrants(frame: Path, report: Path) -> None:
    """Require the project-owned red/green/blue/yellow fixture composition."""

    try:
        with Image.open(frame) as source:
            image = source.convert("RGB")
    except (OSError, ValueError) as error:
        raise TestFailure(f"Fixture visual evidence is not a readable image: {error}")
    width, height = image.size
    points: dict[str, list[tuple[int, int]]] = {
        "red": [],
        "green": [],
        "blue": [],
        "yellow": [],
    }
    for y in range(height):
        for x in range(width):
            red, green, blue = image.getpixel((x, y))
            if red >= 150 and red >= green + 60 and red >= blue + 40:
                points["red"].append((x, y))
            elif green >= 130 and green >= red + 50 and green >= blue + 20:
                points["green"].append((x, y))
            elif blue >= 150 and blue >= red + 50 and blue >= green + 40:
                points["blue"].append((x, y))
            elif red >= 150 and green >= 130 and blue <= 110:
                points["yellow"].append((x, y))
    minimum = max(200, width * height // 500)
    counts = {name: len(values) for name, values in points.items()}
    centroids = {
        name: [
            round(sum(x for x, _y in values) / len(values), 2),
            round(sum(y for _x, y in values) / len(values), 2),
        ]
        for name, values in points.items()
        if values
    }
    stable_colors = ("red", "green", "yellow")
    if any(counts[name] < minimum for name in stable_colors):
        values = {
            "image_size": [width, height],
            "minimum_pixels_per_color": minimum,
            "color_pixels": counts,
            "centroids": centroids,
        }
        report.write_text(json.dumps(values, indent=2) + "\n", encoding="utf-8")
        raise TestFailure(
            "The visible file fixture lost one or more content quadrants: "
            f"{counts}"
        )
    red_center = centroids["red"]
    green_center = centroids["green"]
    yellow_center = centroids["yellow"]
    horizontal = green_center[0] - red_center[0]
    vertical = yellow_center[1] - green_center[1]
    expected_blue = (red_center[0], yellow_center[1])
    blue_region = [
        point
        for point in points["blue"]
        if abs(point[0] - expected_blue[0]) <= max(30, horizontal * 0.65)
        and abs(point[1] - expected_blue[1]) <= max(30, vertical * 0.65)
    ]
    blue_local_center = (
        [
            round(sum(x for x, _y in blue_region) / len(blue_region), 2),
            round(sum(y for _x, y in blue_region) / len(blue_region), 2),
        ]
        if blue_region
        else []
    )
    values = {
        "image_size": [width, height],
        "minimum_pixels_per_color": minimum,
        "color_pixels": counts,
        "centroids": centroids,
        "expected_blue_centroid": [round(value, 2) for value in expected_blue],
        "local_blue_pixels": len(blue_region),
        "local_blue_centroid": blue_local_center,
    }
    report.write_text(json.dumps(values, indent=2) + "\n", encoding="utf-8")
    if len(blue_region) < minimum:
        raise TestFailure(
            "The visible file fixture lost one or more content quadrants: "
            f"global={counts}, local_blue={len(blue_region)}"
        )
    blue_center = blue_local_center
    if not (
        horizontal > 30
        and vertical > 30
        and red_center[0] < green_center[0]
        and blue_center[0] < yellow_center[0]
        and red_center[1] < blue_center[1]
        and green_center[1] < yellow_center[1]
        and abs(red_center[1] - green_center[1]) <= vertical * 0.4 + 12
        and abs(green_center[0] - yellow_center[0]) <= horizontal * 0.4 + 12
        and abs(red_center[0] - blue_center[0]) <= horizontal * 0.4 + 12
        and abs(blue_center[1] - yellow_center[1]) <= vertical * 0.4 + 12
    ):
        raise TestFailure(
            "The visible file fixture colors do not retain their 2x2 layout: "
            f"{centroids}"
        )


def _assert_anduinos_logo(
    frame: Path,
    template: Path,
    bounds: list[object],
    report: Path,
    *,
    context: str,
    allow_bottom_panel_fallback: bool,
    search_entire_frame: bool = False,
) -> None:
    """Locate a rendered AnduinOS wordmark using semantic screen bounds."""

    if (
        len(bounds) != 4
        or any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in bounds)
    ):
        raise TestFailure(f"The {context} returned malformed AT-SPI bounds")
    raw_bounds = [round(float(value)) for value in bounds]
    left, top, width, height = raw_bounds
    with Image.open(frame) as source:
        screen = source.convert("RGB")
    with Image.open(template) as source:
        logo = source.convert("RGBA")
    screen_width, screen_height = screen.size
    logo_width, logo_height = logo.size
    semantic_size_usable = width >= logo_width and height >= logo_height
    semantic_bounds_usable = semantic_size_usable and not (
        left < 0
        or top < 0
        or height < logo_height
        or left + width > screen_width
        or top + height > screen_height
    )
    if search_entire_frame:
        if not semantic_size_usable:
            raise TestFailure(
                f"The {context} returned unusable AT-SPI dimensions: {raw_bounds}"
            )
        # GTK4 on Wayland exposes reliable control dimensions and WINDOW
        # coordinates, but deliberately reports (0, 0) for SCREEN coordinates.
        # Search the captured frame for the exact rendered asset instead of
        # pretending that an application-relative origin is global.
        left = 0
        top = 0
        width = screen_width
        height = screen_height
    elif not semantic_bounds_usable and allow_bottom_panel_fallback:
        # GNOME Shell 50 exposes the exact named Start toggle but may publish
        # a zero-sized component rectangle for panel actors.  Fall back to a
        # normalized bottom-panel search, then let the installed SVG's shape
        # and colors determine the exact location.  No absolute screen pixel
        # or product-specific taskbar coordinate is assumed.
        left = 0
        top = round(screen_height * 0.7)
        width = screen_width
        height = screen_height - top
    elif not semantic_bounds_usable:
        raise TestFailure(
            f"The {context} returned unusable AT-SPI bounds: {raw_bounds}"
        )

    logo_pixels = logo.load()
    opaque = [
        (x, y, logo_pixels[x, y][:3])
        for y in range(logo_height)
        for x in range(logo_width)
        if logo_pixels[x, y][3] >= 160
    ]
    # Match the blue layered mark independently from the black/white wordmark.
    # The latter changes with the light/dark asset while the mark remains a
    # stable product identity and gives a reliable foreground mask.
    mask = {
        (x, y)
        for y in range(logo_height)
        for x in range(logo_width)
        if logo_pixels[x, y][3] >= 64
        and logo_pixels[x, y][2] >= 120
        and logo_pixels[x, y][2] >= logo_pixels[x, y][0] + 35
        and logo_pixels[x, y][2] >= logo_pixels[x, y][1] + 20
    }
    if len(opaque) < 32 or len(mask) < 32:
        raise TestFailure(
            f"The installed {context} template has too little AnduinOS content"
        )
    if len(opaque) > 500:
        stride = max(1, len(opaque) // 500)
        opaque = opaque[::stride][:500]

    screen_pixels = screen.load()
    best = {
        "mask_iou": 0.0,
        "color_inlier_fraction": 0.0,
        "mean_rgb_error": 765.0,
        "position": [left, top],
    }
    anchor_x, anchor_y = min(
        mask,
        key=lambda point: abs(point[0] - logo_width / 2)
        + abs(point[1] - logo_height / 2),
    )
    candidate_positions = set()
    for actual_y in range(top, top + height):
        for actual_x in range(left, left + width):
            red, green, blue = screen_pixels[actual_x, actual_y]
            if blue < 120 or blue < red + 35 or blue < green + 20:
                continue
            candidate_x = actual_x - anchor_x
            candidate_y = actual_y - anchor_y
            if (
                left <= candidate_x <= left + width - logo_width
                and top <= candidate_y <= top + height - logo_height
            ):
                candidate_positions.add((candidate_x, candidate_y))
    if not candidate_positions:
        raise TestFailure(
            f"The {context} search region contains no AnduinOS-blue pixels"
        )
    # A full Wayland frame can contain a blue wallpaper, so do not run the
    # expensive mask oracle for every blue pixel. Rank candidates first using
    # sparse samples from both the layered mark and the ANDUINOS wordmark.
    probe_stride = max(1, len(opaque) // 32)
    probes = opaque[::probe_stride][:32]
    ranked_candidates = []
    for candidate_x, candidate_y in candidate_positions:
        errors = []
        for x, y, expected in probes:
            actual = screen_pixels[candidate_x + x, candidate_y + y]
            errors.append(
                sum(
                    abs(actual[channel] - expected[channel])
                    for channel in range(3)
                )
            )
        inlier_fraction = sum(error <= 105 for error in errors) / len(errors)
        mean_error = sum(errors) / len(errors)
        if inlier_fraction >= 0.2 and mean_error <= 300:
            ranked_candidates.append(
                (inlier_fraction, -mean_error, candidate_x, candidate_y)
            )
    ranked_candidates.sort(reverse=True)
    ranked_candidates = ranked_candidates[:128]
    for _probe_inliers, _probe_error, candidate_x, candidate_y in ranked_candidates:
        actual_mask = set()
        for y in range(logo_height):
            for x in range(logo_width):
                red, green, blue = screen_pixels[candidate_x + x, candidate_y + y]
                if blue >= 120 and blue >= red + 35 and blue >= green + 20:
                    actual_mask.add((x, y))
        union = mask | actual_mask
        iou = len(mask & actual_mask) / len(union) if union else 0.0
        total_error = 0
        inliers = 0
        for x, y, expected in opaque:
            actual = screen_pixels[candidate_x + x, candidate_y + y]
            error = sum(
                abs(actual[channel] - expected[channel]) for channel in range(3)
            )
            total_error += error
            if error <= 105:
                inliers += 1
        inlier_fraction = inliers / len(opaque)
        mean_error = total_error / len(opaque)
        score = (iou, inlier_fraction, -mean_error)
        current = (
            best["mask_iou"],
            best["color_inlier_fraction"],
            -best["mean_rgb_error"],
        )
        if score > current:
            best = {
                "mask_iou": round(iou, 4),
                "color_inlier_fraction": round(inlier_fraction, 4),
                "mean_rgb_error": round(mean_error, 2),
                "position": [candidate_x, candidate_y],
            }
    values = {
        "screen_size": [screen_width, screen_height],
        "atspi_bounds": raw_bounds,
        "semantic_bounds_usable": semantic_bounds_usable,
        "search_bounds": [left, top, width, height],
        "template_size": [logo_width, logo_height],
        "template_mask_pixels": len(mask),
        "blue_anchor_candidates": len(candidate_positions),
        "ranked_candidates": len(ranked_candidates),
        **best,
    }
    report.write_text(json.dumps(values, indent=2) + "\n", encoding="utf-8")
    if (
        best["mask_iou"] < 0.55
        or best["color_inlier_fraction"] < 0.55
        or best["mean_rgb_error"] > 145
    ):
        raise TestFailure(
            f"The visible {context} did not match the installed AnduinOS logo: "
            f"{best}"
        )


def assert_theme_transition(light: Path, dark: Path, report: Path) -> None:
    """Require a centered application surface to visibly change light to dark."""

    with Image.open(light) as source:
        light_image = source.convert("RGB")
    with Image.open(dark) as source:
        dark_image = source.convert("RGB")
    if light_image.size != dark_image.size:
        raise TestFailure("Theme fixture frames have different dimensions")
    width, height = light_image.size
    # Each fixture is maximized or compositor-centered. Staying well inside
    # the center avoids wallpaper, the taskbar, title-bar controls, and shadows.
    bounds = (
        int(width * 0.32),
        int(height * 0.32),
        int(width * 0.68),
        int(height * 0.68),
    )
    light_region = light_image.crop(bounds)
    dark_region = dark_image.crop(bounds)
    light_luma = [_luminance(pixel) for pixel in _pixels(light_region)]
    dark_luma = [_luminance(pixel) for pixel in _pixels(dark_region)]
    light_median = _median(light_luma)
    dark_median = _median(dark_luma)
    bright_fraction = sum(value >= 170 for value in light_luma) / len(light_luma)
    dark_fraction = sum(value <= 100 for value in dark_luma) / len(dark_luma)
    values = {
        "screen_size": [width, height],
        "normalized_region": [0.32, 0.32, 0.68, 0.68],
        "light_median_luminance": round(light_median, 2),
        "dark_median_luminance": round(dark_median, 2),
        "light_bright_fraction": round(bright_fraction, 4),
        "dark_dark_fraction": round(dark_fraction, 4),
        "median_delta": round(light_median - dark_median, 2),
    }
    report.write_text(json.dumps(values, indent=2) + "\n", encoding="utf-8")
    if bright_fraction < 0.55:
        raise TestFailure(
            "The fixture's light frame did not paint a predominantly light "
            f"application surface ({bright_fraction:.3f})"
        )
    if dark_fraction < 0.55:
        raise TestFailure(
            "The fixture's dark frame did not paint a predominantly dark "
            f"application surface ({dark_fraction:.3f})"
        )
    if light_median - dark_median < 70:
        raise TestFailure(
            "The same application surface did not visibly transition from "
            f"light to dark (median delta {light_median - dark_median:.1f})"
        )


def _pixels(image: Image.Image):
    modern = getattr(image, "get_flattened_data", None)
    return modern() if modern is not None else image.getdata()


def _luminance(pixel: tuple[int, int, int]) -> float:
    red, green, blue = pixel
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def plymouth_match(frame: Path, watermark: Path) -> dict[str, object]:
    """Match the unscaled AnduinOS watermark near Plymouth's bottom center."""

    with Image.open(frame) as source:
        screen = source.convert("RGB")
    with Image.open(watermark) as source:
        logo = source.convert("RGBA")
    width, height = screen.size
    logo_width, logo_height = logo.size
    if logo_width > width or logo_height > height:
        return {"matched": False, "reason": "watermark larger than screen"}

    # Fully opaque samples are stable across firmware backgrounds and avoid
    # having to guess the RGB value under antialiased transparent edge pixels.
    candidates = [
        (x, y, logo.getpixel((x, y))[:3])
        for y in range(0, logo_height, 3)
        for x in range(0, logo_width, 3)
        if logo.getpixel((x, y))[3] >= 250
    ]
    if len(candidates) > 240:
        stride = max(1, len(candidates) // 240)
        candidates = candidates[::stride][:240]
    if not candidates:
        return {"matched": False, "reason": "watermark has no opaque samples"}

    center = (width - logo_width) // 2
    x_min = max(0, center - 24)
    x_max = min(width - logo_width, center + 24)
    y_min = max(0, int(height * 0.68) - logo_height)
    y_max = height - logo_height
    best_fraction = 0.0
    best_mean_error = 765.0
    best_position = (center, y_max)
    screen_pixels = screen.load()
    for top in range(y_min, y_max + 1):
        for left in range(x_min, x_max + 1, 2):
            inliers = 0
            total_error = 0
            for offset_x, offset_y, expected in candidates:
                actual = screen_pixels[left + offset_x, top + offset_y]
                error = sum(abs(actual[index] - expected[index]) for index in range(3))
                total_error += error
                if error <= 75:
                    inliers += 1
            fraction = inliers / len(candidates)
            mean_error = total_error / len(candidates)
            if (fraction, -mean_error) > (best_fraction, -best_mean_error):
                best_fraction = fraction
                best_mean_error = mean_error
                best_position = (left, top)
    return {
        "matched": best_fraction >= 0.72 and best_mean_error <= 95,
        "fraction": round(best_fraction, 4),
        "mean_rgb_error": round(best_mean_error, 2),
        "position": list(best_position),
        "screen_size": [width, height],
        "watermark_size": [logo_width, logo_height],
        "samples": len(candidates),
    }

"""Snapshots, fonts, files, editors, executables, and Rime behavior."""

from .core import *  # noqa: F403
from .installer import wait_application


def verify_snapshots_manager(evidence: Path) -> None:
    dismiss_initial_setup()
    subprocess.Popen(
        ["gtk-launch", "org.anduinos.BtrfsSnapshotsManager"],
        stdin=subprocess.DEVNULL,
        stdout=open("/tmp/anduinos-snapshots-manager.stdout", "wb"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    application = wait_application(
        (
            "Disk Snapshots Manager",
            "BtrfsSnapshotsManager",
            "anduinos-btrfs-snapshots-manager",
        ),
        timeout=180,
    )
    find("snapshots_manager", timeout=60)
    dump_accessibility(evidence / "snapshots-manager.txt")
    event("snapshots-manager", application=application)


def _snapshot_rows(title: str) -> list:
    """Count accessible row objects, not repeated paths through the AT-SPI graph."""
    rows = []
    for item in visible_nodes():
        if (role(item) == "list item" and name(item) == title and showing(item)
                and item not in rows):
            rows.append(item)
    return rows


HOME_RECOVERY_TAB_CANDIDATES = (
    "User Data",
    "用户数据",
    "Personal Files Recovery",
    "恢复个人文件",
)
SYSTEM_ROLLBACK_BUTTON_CANDIDATES = (
    "Roll Back…",
    "回滚…",
    "Roll Back",
    "回滚",
)
SNAPSHOT_ACTIONS_BUTTON_CANDIDATES = (
    "Snapshot Actions",
    "快照操作",
)
HOME_ROLLBACK_MENU_CANDIDATES = (
    "Roll Back Entire Home…",
    "回滚整个主目录…",
)


def _node_description(node) -> str:
    try:
        return (node.get_description() or "").strip()
    except Exception:
        return ""


def _row_rollback_buttons(snapshot) -> list:
    buttons = []
    for item in walk(snapshot, maximum=200):
        if (
            role(item) in {"button", "push button"}
            and name(item) in SYSTEM_ROLLBACK_BUTTON_CANDIDATES
            and showing(item)
            and item not in buttons
        ):
            buttons.append(item)
    return buttons


def _row_overflow_menu_buttons(snapshot) -> list:
    named_toggles = []
    named_buttons = []
    toggle_fallback = []
    expected = {semantic_name(label) for label in SNAPSHOT_ACTIONS_BUTTON_CANDIDATES}
    for item in walk(snapshot, maximum=200):
        if not showing(item):
            continue
        item_role = role(item)
        if item_role not in {"toggle button", "button", "push button", "menu button"}:
            continue
        labels = [name(item), _node_description(item)]
        if any(semantic_name(label) in expected for label in labels if label):
            # GTK 4.22 GtkMenuButton exposes an outer "button" wrapper and an
            # inner actionable "toggle button" child that share the same
            # accessible label ("Snapshot Actions" / "快照操作"). Prefer the
            # single inner toggle button so the pair does not count as two.
            if item_role == "toggle button":
                if item not in named_toggles:
                    named_toggles.append(item)
            elif item not in named_buttons:
                named_buttons.append(item)
        elif item_role == "toggle button" and item not in toggle_fallback:
            toggle_fallback.append(item)
    return named_toggles or named_buttons or toggle_fallback


def _locate_home_rollback_menu_item(menu_items: list) -> tuple[int, str, str]:
    """Locate 'Roll Back Entire Home…' inside a Home snapshot's overflow popover."""

    expected = {semantic_name(label) for label in HOME_ROLLBACK_MENU_CANDIDATES}
    for index, item in enumerate(menu_items):
        labels = [name(node) for node in walk(item, maximum=40) if name(node)]
        for label in labels:
            if semantic_name(_strip_gtk_mnemonic(label)) in expected:
                if not enabled(item):
                    raise UiFailure(
                        f"Home rollback menu item is disabled: {label!r}"
                    )
                return index, "accessible-label", label

    # GTK 4.22 can export GtkPopoverMenu GtkModelButton rows with empty
    # accessible names. On Home snapshots, snapshot_page.rs builds three
    # distinct menu sections:
    #   section 0: general actions (Rename / Keep Forever / Verify / Properties)
    #   section 1: singleton "Roll Back Entire Home…"
    #   section 2: singleton "Delete Snapshot"
    section_groups: list[list[int]] = []
    previous_parent = object()
    for index, item in enumerate(menu_items):
        try:
            parent = item.get_parent()
        except Exception:
            parent = None
        if not section_groups or parent != previous_parent:
            section_groups.append([index])
            previous_parent = parent
        else:
            section_groups[-1].append(index)

    if (
        len(section_groups) == 3
        and len(section_groups[0]) >= 3
        and len(section_groups[1]) == 1
        and len(section_groups[2]) == 1
    ):
        target_index = section_groups[1][0]
        if not enabled(menu_items[target_index]):
            raise UiFailure("Home rollback overflow menu item is disabled")
        return target_index, "popover-section", ""

    raise UiFailure(
        "Home snapshot overflow menu did not expose a unique Roll Back Entire Home item: "
        f"menu_item_count={len(menu_items)}, section_sizes={[len(g) for g in section_groups]!r}"
    )


def _open_home_overflow_rollback(
    snapshot,
    title: str,
    application: str,
    evidence: Path,
) -> tuple[str, str]:
    menu_buttons = _row_overflow_menu_buttons(snapshot)
    if len(menu_buttons) != 1:
        dump_accessibility(evidence / "snapshot-restore-overflow-button-failure.txt")
        raise UiFailure(
            f"Home snapshot {title!r} exposes {len(menu_buttons)} overflow action buttons"
        )
    if not perform_action(actionable(menu_buttons[0]), 0):
        raise UiFailure(
            f"Could not open overflow actions menu for Home snapshot {title!r}"
        )

    deadline = time.monotonic() + 15
    menus = []
    menu_items = []
    while time.monotonic() < deadline:
        menus = _nautilus_context_menus(application)
        if menus:
            menu_items = _nautilus_menu_items(menus[0])
            if menu_items:
                break
        time.sleep(0.2)
    if not menus or not menu_items:
        dump_accessibility(evidence / "snapshot-restore-overflow-menu-missing.txt")
        raise UiFailure(
            f"Home snapshot {title!r} overflow actions popover did not open"
        )

    dump_accessibility(evidence / "snapshot-restore-overflow-menu.txt")
    target_index, match_strategy, accessible_label = _locate_home_rollback_menu_item(
        menu_items
    )
    target_item = menu_items[target_index]
    activated = False
    try:
        activated = bool(perform_action(actionable(target_item), 0))
    except UiFailure:
        activated = False
    if not activated:
        try:
            if target_item.is_component():
                bounds = target_item.get_extents(Atspi.CoordType.SCREEN)
                if bounds.x > 0 and bounds.y > 0 and bounds.width > 0 and bounds.height > 0:
                    request_node_click(
                        target_item,
                        "home-rollback-menu-item-click",
                        button="left",
                        semantic_target="Roll Back Entire Home…",
                    )
                    activated = True
        except Exception:
            activated = False
    if not activated:
        for step in range(target_index + 1):
            event(
                "qmp-key",
                request=f"home-rollback-menu-down-{step + 1}",
                key="down",
            )
            time.sleep(0.1)
        event("qmp-key", request="home-rollback-menu-activate", key="ret")
        activated = True

    return accessible_label or "Roll Back Entire Home…", match_strategy


def _activate_sidebar_item(node) -> bool:
    """Select a GTK4 ListBoxRow sidebar item or activate a legacy sidebar button."""
    current = node
    for _ in range(8):
        try:
            parent = current.get_parent()
            if parent is None:
                break
            if parent.is_selection():
                if parent.select_child(current.get_index_in_parent()):
                    return True
            current = parent
        except Exception:
            break
    return bool(perform_action(actionable(node), 0))


def arm_snapshot_restore(title: str, evidence: Path, *, home_only: bool = False) -> None:
    """Choose one exact deployment in the real GUI and arm its rollback."""

    dismiss_initial_setup()
    subprocess.Popen(
        ["gtk-launch", "org.anduinos.BtrfsSnapshotsManager"],
        stdin=subprocess.DEVNULL,
        stdout=open("/tmp/anduinos-snapshots-manager.stdout", "ab"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    application = wait_application(
        (
            "Disk Snapshots Manager",
            "BtrfsSnapshotsManager",
            "anduinos-btrfs-snapshots-manager",
        ),
        timeout=90,
    )
    if home_only:
        tab = find_candidates(
            HOME_RECOVERY_TAB_CANDIDATES,
            label="Home recovery tab",
            timeout=30,
        )
        if not _activate_sidebar_item(tab):
            raise UiFailure("Could not open Home recovery tab")
        event("snapshot-scope-selected", scope="home")
    deadline = time.monotonic() + 90
    snapshot = None
    while time.monotonic() < deadline:
        # Ignore implementation labels and repeated references to the same
        # accessible object. Distinct same-title rows remain ambiguous.
        rows = _snapshot_rows(title)
        if len(rows) == 1:
            snapshot = rows[0]
            break
        if len(rows) > 1:
            dump_accessibility(evidence / "snapshot-restore-ambiguous.txt")
            raise UiFailure(
                f"Multiple snapshot rows have the exact title {title!r}"
            )
        time.sleep(0.5)
    if snapshot is None:
        dump_accessibility(evidence / "snapshot-restore-missing.txt")
        raise UiFailure(f"Snapshot {title!r} did not appear in the recovery UI")

    # Invoke the Roll Back action *inside this exact row*. A global text lookup
    # would silently choose the first snapshot's control when multiple rows are
    # present and could roll back to the wrong deployment.
    rollback_buttons = _row_rollback_buttons(snapshot)
    if home_only and not rollback_buttons:
        button_label, match_strategy = _open_home_overflow_rollback(
            snapshot,
            title,
            application,
            evidence,
        )
        event(
            "snapshot-rollback-click",
            title=title,
            row_role=role(snapshot),
            button=button_label,
            source="row-overflow-menu",
            match_strategy=match_strategy,
        )
    else:
        if len(rollback_buttons) != 1:
            dump_accessibility(evidence / "snapshot-restore-button-failure.txt")
            raise UiFailure(
                f"Snapshot {title!r} exposes {len(rollback_buttons)} semantic "
                "Roll Back buttons"
            )
        target = actionable(rollback_buttons[0])
        if not perform_action(target, 0):
            raise UiFailure(f"Could not invoke Roll Back for snapshot {title!r}")
        event(
            "snapshot-rollback-click",
            title=title,
            row_role=role(snapshot),
            button=name(rollback_buttons[0]),
            source="row-button",
        )
    _authenticate_snapshot_polkit_if_present("preflight")
    confirmation = find_candidates(
        (f"Roll Back to {title}?", f"回滚到 {title}？"),
        label=f"rollback confirmation for {title}",
        timeout=30,
    )
    event(
        "snapshot-rollback-confirmation",
        title=title,
        accessible_name=name(confirmation),
    )
    dump_accessibility(evidence / "snapshot-restore-confirmation.txt")
    click("snapshot_prepare_restart", timeout=30)
    _authenticate_snapshot_polkit_if_present("prepare-restart")
    find("snapshot_armed", timeout=90)
    find("snapshot_restart_now", timeout=30, require_enabled=True)
    dump_accessibility(evidence / "snapshot-rollback-armed.txt")
    event(
        "snapshot-rollback-armed",
        title=title,
        restart="automatic-countdown-visible",
    )


def arm_factory_reset(erase_home: bool, evidence: Path) -> None:
    """Arm the dedicated factory-reset path and verify its Home choice."""

    dismiss_initial_setup()
    subprocess.Popen(
        ["/usr/bin/anduinos-btrfs-snapshots-manager", "--factory-reset"],
        stdin=subprocess.DEVNULL,
        stdout=open("/tmp/anduinos-factory-reset.stdout", "ab"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    wait_application(
        (
            "Disk Snapshots Manager",
            "BtrfsSnapshotsManager",
            "anduinos-btrfs-snapshots-manager",
        ),
        timeout=90,
    )
    _authenticate_snapshot_polkit_if_present("factory-readiness")
    find("factory_reset_confirmation", timeout=90)
    assert_toggle(
        "factory_reset_erase_home",
        sensitive=True,
        active=False,
    )
    if erase_home:
        set_toggle("factory_reset_erase_home", True)
        assert_toggle(
            "factory_reset_erase_home",
            sensitive=True,
            active=True,
        )
    dump_accessibility(evidence / "factory-reset-confirmation.txt")
    event("factory-reset-confirmation", erase_home=erase_home)
    click_button("factory_reset_submit", timeout=30)
    _authenticate_snapshot_polkit_if_present("factory-schedule")
    find("snapshot_armed", timeout=90)
    find("snapshot_restart_now", timeout=30, require_enabled=True)
    dump_accessibility(evidence / "factory-reset-armed.txt")
    event(
        "factory-reset-armed",
        erase_home=erase_home,
        restart="automatic-countdown-visible",
    )


def _authenticate_snapshot_polkit_if_present(stage: str) -> None:
    """Complete either privileged transition without exposing the secret."""

    if find_optional("polkit", timeout=8) is None:
        return
    event("snapshot-polkit-required", stage=stage)
    # The password is deliberately never passed into this process or its
    # serial transcript. The host recognizes this opaque request and types
    # its in-memory secret directly through QMP.
    event("qmp-secret", request="snapshot-polkit-password")
    event("qmp-key", request="snapshot-polkit-submit", key="ret")
    wait_absent("polkit", timeout=90)
    event("snapshot-polkit-authenticated", stage=stage)


def verify_font_rendering(evidence: Path) -> None:
    """Open the production GTK/Pango stack and expose exact text over AT-SPI."""

    dismiss_initial_setup()
    fixture = Path(__file__).resolve().parent.parent / "font_fixture.py"
    if not fixture.is_file():
        raise UiFailure(f"Font rendering fixture is missing: {fixture}")
    output_path = Path("/tmp/anduinos-font-fixture.stdout")
    output_stream = output_path.open("wb")
    process = subprocess.Popen(
        [sys.executable, str(fixture)],
        stdin=subprocess.DEVNULL,
        stdout=output_stream,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if any(
            name(item) == "AnduinOS Font Rendering Fixture"
            for item in visible_nodes()
        ):
            break
        if process.poll() is not None:
            output_stream.close()
            output = output_path.read_text(encoding="utf-8", errors="replace")
            raise UiFailure(
                f"Font fixture exited with {process.returncode}: {output[-4000:]}"
            )
        time.sleep(0.25)
    else:
        output_stream.close()
        raise UiFailure("AT-SPI did not discover the font fixture window")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        visible_names = {name(item) for item in visible_nodes() if name(item)}
        if {"🤓 🍔 🔫 👽 ✨", "变角次亮采之门"} <= visible_names:
            (evidence / "font-rendering-text.txt").write_text(
                "🤓 🍔 🔫 👽 ✨\n变角次亮采之门\n",
                encoding="utf-8",
            )
            break
        time.sleep(0.25)
    else:
        dump_accessibility(evidence / "font-rendering-failure.txt")
        raise UiFailure("Font fixture did not expose the exact test strings")
    dump_accessibility(evidence / "font-rendering.txt")
    event(
        "font-rendering",
        application="AnduinOS Font Rendering Fixture",
        emoji="🤓 🍔 🔫 👽 ✨",
        chinese="变角次亮采之门",
    )


def _select_download_in_nautilus(filename: str) -> tuple[Path, list]:
    """Select one exact Downloads item and return its accessible candidates."""

    downloads = Path.home() / "Downloads"
    target_path = downloads / filename
    if not target_path.is_file():
        raise UiFailure(f"Desktop fixture is missing: {target_path}")
    subprocess.Popen(
        ["nautilus", "--new-window", "--select", str(target_path)],
        stdin=subprocess.DEVNULL,
        stdout=open("/tmp/anduinos-nautilus.stdout", "ab"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    wait_application(("Files", "Nautilus", "文件"), timeout=90)
    deadline = time.monotonic() + 60
    candidates = []
    while time.monotonic() < deadline:
        candidates = [
            item
            for item in visible_nodes()
            if name(item) == filename or name(item).startswith(filename + ".")
        ]
        if candidates:
            priority = {"table row": 0, "table cell": 1, "label": 2}
            candidates.sort(key=lambda item: priority.get(role(item), 3))
            break
        time.sleep(0.25)
    if not candidates:
        raise UiFailure(f"Nautilus did not expose {filename!r}")
    return target_path, candidates


def _open_download_in_nautilus(
    filename: str,
    expected: str | None,
    evidence: Path,
) -> None:
    """Open one selected Nautilus item through real host-delivered input."""

    target_path, candidates = _select_download_in_nautilus(filename)

    opened = False
    activation_method = ""
    # Wayland may deliberately withhold global coordinates. When it does
    # expose trustworthy screen bounds, ask the host SPICE client to deliver
    # the complete physical double-click. AT-SPI is only the semantic target
    # oracle; it must not synthesize the activation itself.
    for file_node in candidates:
        try:
            if not file_node.is_component():
                continue
            bounds = file_node.get_extents(Atspi.CoordType.SCREEN)
            if (
                # GTK4/Wayland may expose widget-relative rectangles such as
                # [0, 0, 662, 44] even when SCREEN was requested. Treat an
                # origin on either zero axis as non-global; the real trace
                # proved that accepting it double-clicks QEMU's top edge.
                bounds.x <= 0
                or bounds.y <= 0
                or bounds.width <= 0
                or bounds.height <= 0
            ):
                continue
            request_node_double_click(
                file_node,
                f"open-{filename}-double-click",
                semantic_target=filename,
            )
            event(
                "nautilus-open-attempt",
                filename=filename,
                method="host-spice-double-click",
                bounds=[bounds.x, bounds.y, bounds.width, bounds.height],
            )
            opened = True
            activation_method = "host-spice-double-click"
            break
        except Exception:
            continue

    # If Wayland hides coordinates, use Nautilus' coordinate-free keyboard
    # activation. The CLI selected the exact fixture before this point. Cycle
    # the real focus chain with QMP Tab until the selected row/content view is
    # observably focused, then let QMP deliver Enter. Never treat an AT-SPI
    # Action.do_action() return value as evidence that the file was opened.
    if not opened:
        selected_row = None
        for file_node in candidates:
            if role(file_node) != "table row":
                continue
            try:
                parent = file_node.get_parent()
                index = file_node.get_index_in_parent()
                if parent is None or not parent.is_selection():
                    continue
                if not parent.select_child(index):
                    continue
            except Exception:
                continue
            time.sleep(0.2)
            selected = has_state(file_node, Atspi.StateType.SELECTED)
            if not selected:
                continue
            selected_row = file_node
            break

        if selected_row is not None:
            for focus_attempt in range(40):
                if focus_within(selected_row):
                    event(
                        "qmp-key",
                        request=f"open-{filename}-ret",
                        key="ret",
                    )
                    event(
                        "nautilus-open-attempt",
                        filename=filename,
                        method="selected-item-qmp-enter",
                        focused=True,
                        focus_tabs=focus_attempt,
                    )
                    opened = True
                    activation_method = "selected-item-qmp-enter"
                    break
                event(
                    "qmp-key",
                    request=f"focus-{filename}-{focus_attempt}-tab",
                    key="tab",
                )
                time.sleep(0.2)

    if not opened:
        focused = [
            {
                "application": owning_application(item),
                "role": role(item),
                "name": name(item),
            }
            for item in visible_nodes()
            if has_state(item, Atspi.StateType.FOCUSED)
        ]
        raise UiFailure(
            "Nautilus could not focus the selected fixture for real host input: "
            f"{filename!r}; focused={focused!r}"
        )
    if expected is None:
        # Give Nautilus enough time to present any warning and, more
        # importantly, enough time for an incorrectly launched fixture to
        # expose either its process or its accessible GTK window.
        time.sleep(6)
        fixture_names = set(aliases("appimage_fixture"))
        fixture_window_visible = any(
            name(item) in fixture_names for item in visible_nodes()
        )
        filename_bytes = filename.encode("utf-8")
        target_resolved = target_path.resolve()
        direct_processes = []
        referencing_processes = []
        for command_line in Path("/proc").glob("[0-9]*/cmdline"):
            try:
                value = command_line.read_bytes()
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                continue
            if filename_bytes not in value:
                continue
            process = command_line.parent
            arguments = [item for item in value.split(b"\0") if item]
            try:
                executable = (process / "exe").resolve(strict=True)
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                executable = None
            direct = False
            if executable is not None:
                try:
                    direct = executable.samefile(target_resolved)
                except (FileNotFoundError, OSError):
                    direct = False
            if not direct and arguments:
                try:
                    argument_zero = Path(os.fsdecode(arguments[0]))
                    if argument_zero.is_absolute():
                        direct = argument_zero.samefile(target_resolved)
                except (FileNotFoundError, OSError, UnicodeError):
                    direct = False
            observation = {
                "pid": int(process.name),
                "argv0": os.fsdecode(arguments[0]) if arguments else "",
                "executable": str(executable) if executable is not None else "",
            }
            referencing_processes.append(observation)
            if direct:
                direct_processes.append(observation)
        process_running = bool(direct_processes)
        executable = os.access(target_path, os.X_OK)
        dump_accessibility(evidence / f"{filename}-blocked.txt")
        event(
            "nautilus-open-blocked",
            filename=filename,
            activation_method=activation_method,
            executable=executable,
            fixture_window_visible=fixture_window_visible,
            process_running=process_running,
            direct_processes=direct_processes,
            referencing_processes=referencing_processes,
        )
        if executable or fixture_window_visible or process_running:
            raise UiFailure(
                "Nautilus crossed the non-executable AppImage boundary: "
                f"executable={executable}, "
                f"fixture_window_visible={fixture_window_visible}, "
                f"process_running={process_running}"
            )
        # Nautilus is allowed to explain why execution was refused. Dismiss
        # that transient surface through real host input so it cannot obscure
        # the following independent PE dispatch check.
        event(
            "qmp-key",
            request=f"dismiss-{filename}-warning",
            key="esc",
        )
        time.sleep(0.5)
        return

    observed = name(find(expected, timeout=90))
    dump_accessibility(evidence / f"{filename}-opened.txt")
    event(
        "nautilus-open",
        filename=filename,
        activation_method=activation_method,
        observed=observed,
    )


def verify_appimage_file(evidence: Path) -> None:
    dismiss_initial_setup()
    Path("/tmp/anduinos-nautilus.stdout").unlink(missing_ok=True)
    try:
        _open_download_in_nautilus(
            "AnduinOS-Acceptance.AppImage",
            "appimage_fixture",
            evidence,
        )
    finally:
        subprocess.run(
            ["pkill", "-f", "AnduinOS-Acceptance.AppImage"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        subprocess.run(
            ["pkill", "-x", "zenity"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def verify_non_executable_appimage_file(evidence: Path) -> None:
    dismiss_initial_setup()
    Path("/tmp/anduinos-nautilus.stdout").unlink(missing_ok=True)
    _open_download_in_nautilus(
        "AnduinOS-Blocked.AppImage",
        None,
        evidence,
    )


def verify_file_thumbnail(filename: str, evidence: Path) -> None:
    """Require Nautilus to generate a content thumbnail for one exact URI."""

    dismiss_initial_setup()
    target_path, candidates = _select_download_in_nautilus(filename)
    uri = target_path.resolve().as_uri()
    digest = hashlib.md5(uri.encode("utf-8"), usedforsecurity=False).hexdigest()
    cache_roots = (
        Path.home() / ".cache" / "thumbnails" / size
        for size in ("normal", "large", "x-large", "xx-large")
    )
    thumbnail = None
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        for root in cache_roots:
            candidate = root / f"{digest}.png"
            if candidate.is_file() and candidate.stat().st_size > 128:
                thumbnail = candidate
                break
        if thumbnail is not None:
            break
        # Recreate the generator because cache_roots is deliberately lazy.
        cache_roots = (
            Path.home() / ".cache" / "thumbnails" / size
            for size in ("normal", "large", "x-large", "xx-large")
        )
        time.sleep(0.5)
    if thumbnail is None:
        dump_accessibility(evidence / f"{filename}-thumbnail-missing.txt")
        raise UiFailure(f"Nautilus generated no thumbnail for {filename!r}")
    visible = [
        {"name": name(item), "role": role(item)}
        for item in candidates
        if showing(item)
    ]
    if not visible:
        raise UiFailure(f"Nautilus hid {filename!r} while generating its thumbnail")
    dump_accessibility(evidence / f"{filename}-thumbnail-visible.txt")
    event(
        "file-thumbnail",
        filename=filename,
        uri=uri,
        cache_path=str(thumbnail),
        cache_size=thumbnail.stat().st_size,
        visible_nodes=visible,
    )


_CLIPBOARD_READER_SCRIPT = """
import json
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk


class ClipboardReader(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(application_id="com.anduinos.AcceptanceClipboardReader")
        self.started = False
        self.finished = False

    def do_activate(self) -> None:
        window = Gtk.ApplicationWindow(
            application=self,
            title="AnduinOS Clipboard Probe",
        )
        window.set_default_size(220, 96)

        def start_read(*_args) -> bool:
            if self.started or self.finished:
                return False
            self.started = True
            clipboard = window.get_display().get_clipboard()
            mimes = list(clipboard.get_formats().get_mime_types())

            def on_text(source, result) -> None:
                text = None
                error = ""
                try:
                    text = source.read_text_finish(result)
                except Exception as exc:
                    error = str(exc)
                self.finished = True
                print(
                    json.dumps(
                        {
                            "text": text,
                            "mimes": mimes,
                            "error": error,
                            "active": bool(window.is_active()),
                        },
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
                self.quit()

            clipboard.read_text_async(None, on_text)
            return False

        def on_active(*_args) -> None:
            if window.is_active() and not self.started:
                GLib.timeout_add(50, start_read)

        def on_timeout() -> bool:
            if not self.finished:
                self.finished = True
                print(
                    json.dumps(
                        {
                            "text": None,
                            "mimes": [],
                            "error": "clipboard read timed out",
                            "active": bool(window.is_active()),
                        },
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
                self.quit()
            return False

        window.connect("notify::is-active", on_active)
        window.present()
        GLib.timeout_add(800, start_read)
        GLib.timeout_add(5000, on_timeout)


ClipboardReader().run()
"""


def _read_desktop_clipboard() -> dict[str, object]:
    """Read the real desktop clipboard through an independent GTK4 client."""

    result = subprocess.run(
        (sys.executable, "-c", _CLIPBOARD_READER_SCRIPT),
        check=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=15,
    )
    for line in reversed(result.stdout.splitlines()):
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    raise UiFailure(
        "Independent GTK4 clipboard probe returned no structured result: "
        f"rc={result.returncode}, stdout={result.stdout[-500:]!r}, "
        f"stderr={result.stderr[-500:]!r}"
    )


def _nautilus_extension_library(application: str) -> str:
    """Confirm the running Nautilus process mapped the Copy Path extension."""

    pids: list[int] = []
    for root in children(desktop()):
        if name(root) != application:
            continue
        try:
            pid = int(root.get_process_id())
        except Exception:
            continue
        if pid > 0 and pid not in pids:
            pids.append(pid)
    pattern = re.compile(
        r"(/\S*/nautilus/extensions-4/libnautilus-copy-file-path\.so)\b"
    )
    for pid in pids:
        try:
            mappings = Path(f"/proc/{pid}/maps").read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError:
            continue
        match = pattern.search(mappings)
        if match is not None:
            return match.group(1)
    raise UiFailure(
        "Running Nautilus process did not map libnautilus-copy-file-path.so: "
        f"application={application!r}, pids={pids!r}"
    )


def _nautilus_context_menus(application: str) -> list:
    return [
        item
        for item in visible_application_nodes(application)
        if role(item) == "menu"
    ]


def _nautilus_menu_items(menu_node) -> list:
    items = []
    for item in walk(menu_node, maximum=500):
        if role(item) == "menu item" and showing(item) and item not in items:
            items.append(item)
    return items


def _strip_gtk_mnemonic(label: str) -> str:
    cleaned = re.sub(r"\s*\(_?[A-Za-z]\)$", "", label.strip())
    return cleaned.replace("_", "").strip()


def _has_shortcut_token(shortcut_value: str, token: str) -> bool:
    wanted = token.casefold()
    return any(part.casefold() == wanted for part in shortcut_value.split())


def _locate_copy_path_menu_item(menu_items: list) -> tuple[int, str, str]:
    """Resolve the Copy Path item in Nautilus's real popover context menu."""

    expected_labels = {semantic_name(value) for value in aliases("copy_path")}
    for index, item in enumerate(menu_items):
        labels = [
            name(node)
            for node in walk(item, maximum=40)
            if name(node)
        ]
        for label in labels:
            if semantic_name(_strip_gtk_mnemonic(label)) in expected_labels:
                if not enabled(item):
                    raise UiFailure(f"Copy Path menu item is disabled: {label!r}")
                return index, "accessible-label", label

    # GTK 4.22 exposes GtkPopoverMenu GtkModelButton rows as role="menu item"
    # with empty accessible names because their internal accel labels are not
    # exported to AT-SPI. Nautilus still preserves its menu section structure
    # and keyshortcuts attributes: extensions appear in their own section
    # strictly between the Delete ("Move to Trash") section and the terminal
    # Alt+Enter ("Properties") section. On Btrfs systems, Disk Snapshots
    # Manager also contributes a File History item to that section, so Copy
    # Path exposes an Alt+p mnemonic to identify itself unambiguously.
    sections: list[int] = []
    shortcuts: list[str] = []
    previous_parent = None
    section_index = -1
    for item in menu_items:
        try:
            parent = item.get_parent()
        except Exception:
            parent = None
        if section_index < 0 or parent != previous_parent:
            section_index += 1
            previous_parent = parent
        sections.append(section_index)
        try:
            attrs = item.get_attributes() or {}
        except Exception:
            attrs = {}
        shortcuts.append(str(attrs.get("keyshortcuts", "")))

    properties_sections = sorted(
        {
            sections[index]
            for index, value in enumerate(shortcuts)
            if "Alt+Enter" in value
        }
    )
    if len(properties_sections) != 1:
        raise UiFailure(
            "Nautilus context menu did not expose a unique Properties section: "
            f"shortcuts={shortcuts!r}"
        )
    properties_section = properties_sections[0]
    delete_sections = sorted(
        {
            sections[index]
            for index, value in enumerate(shortcuts)
            if "Delete" in value and sections[index] < properties_section
        }
    )
    if not delete_sections:
        raise UiFailure(
            "Nautilus context menu did not expose the Delete section before Properties: "
            f"shortcuts={shortcuts!r}"
        )
    delete_section = delete_sections[-1]
    section_extension_indices = [
        index
        for index in range(len(menu_items))
        if delete_section < sections[index] < properties_section
    ]
    mnemonic_indices = [
        index
        for index in section_extension_indices
        if _has_shortcut_token(shortcuts[index], "Alt+p")
    ]
    if len(mnemonic_indices) == 1:
        target_index = mnemonic_indices[0]
    elif len(mnemonic_indices) > 1:
        raise UiFailure(
            "Nautilus context menu exposed multiple Alt+p extension items "
            f"between Delete and Properties: mnemonic_indices={mnemonic_indices!r}, "
            f"sections={sections!r}, shortcuts={shortcuts!r}"
        )
    else:
        extension_indices = [
            index
            for index in section_extension_indices
            if shortcuts[index] == ""
        ]
        if len(extension_indices) != 1:
            raise UiFailure(
                "Nautilus context menu did not expose a unique Copy Path extension item "
                f"between Delete and Properties: extension_indices={extension_indices!r}, "
                f"sections={sections!r}, shortcuts={shortcuts!r}"
            )
        target_index = extension_indices[0]
    if not enabled(menu_items[target_index]):
        raise UiFailure("Nautilus Copy Path extension menu item is disabled")
    return target_index, "extensions-section", ""


def verify_copy_path_context_menu(evidence: Path) -> None:
    """Open Nautilus's file context menu, invoke Copy Path, and verify clipboard."""

    dismiss_initial_setup()
    filename = "AnduinOS-Image.png"
    target_expected = str((Path.home() / "Downloads" / filename).resolve())
    initial_clipboard = _read_desktop_clipboard()
    if initial_clipboard.get("text") == target_expected:
        raise UiFailure(
            "Desktop clipboard already contained the target path before Copy Path ran"
        )

    target_path, candidates = _select_download_in_nautilus(filename)
    expected_path = str(target_path.resolve())
    application = owning_application(candidates[0])
    extension_library = _nautilus_extension_library(application)

    open_method = ""
    for file_node in candidates:
        try:
            if not file_node.is_component():
                continue
            bounds = file_node.get_extents(Atspi.CoordType.SCREEN)
            if (
                bounds.x <= 0
                or bounds.y <= 0
                or bounds.width <= 0
                or bounds.height <= 0
            ):
                continue
            request_node_click(
                file_node,
                "copy-path-context-menu-right-click",
                button="right",
                semantic_target=filename,
            )
            open_method = "host-spice-right-click"
            break
        except Exception:
            continue

    if not open_method:
        selected_row = None
        for file_node in candidates:
            if role(file_node) != "table row":
                continue
            selected = has_state(file_node, Atspi.StateType.SELECTED)
            if not selected:
                try:
                    parent = file_node.get_parent()
                    index = file_node.get_index_in_parent()
                    if parent is not None and parent.is_selection():
                        parent.select_child(index)
                        time.sleep(0.2)
                        selected = has_state(file_node, Atspi.StateType.SELECTED)
                except Exception:
                    continue
            if selected:
                selected_row = file_node
                break
        if selected_row is not None:
            for focus_attempt in range(40):
                if focus_within(selected_row):
                    event(
                        "qmp-key",
                        request="copy-path-context-menu-open",
                        key="shift-f10",
                        filename=filename,
                        focus_tabs=focus_attempt,
                    )
                    open_method = "selected-item-qmp-shift-f10"
                    break
                event(
                    "qmp-key",
                    request=f"copy-path-focus-{focus_attempt}-tab",
                    key="tab",
                )
                time.sleep(0.2)

    if not open_method:
        raise UiFailure(
            f"Nautilus could not focus {filename!r} to open its context menu"
        )

    deadline = time.monotonic() + 15
    menus = []
    menu_items = []
    while time.monotonic() < deadline:
        menus = _nautilus_context_menus(application)
        if menus:
            menu_items = _nautilus_menu_items(menus[0])
            if menu_items:
                break
        time.sleep(0.2)
    if not menus or not menu_items:
        dump_accessibility(evidence / "copy-path-context-menu-missing.txt")
        raise UiFailure(
            f"Nautilus did not open a visible context menu for {filename!r}"
        )

    def _dismiss_open_context_menu() -> None:
        if not _nautilus_context_menus(application):
            return
        event("qmp-key", request="copy-path-context-menu-cleanup-escape", key="esc")
        dismiss_deadline = time.monotonic() + 3
        while time.monotonic() < dismiss_deadline:
            if not _nautilus_context_menus(application):
                break
            time.sleep(0.15)

    dump_accessibility(evidence / "copy-path-context-menu-open.txt")
    try:
        try:
            target_index, match_strategy, accessible_label = _locate_copy_path_menu_item(
                menu_items
            )
        except UiFailure:
            dump_accessibility(evidence / "copy-path-menu-item-missing.txt")
            raise

        target_item = menu_items[target_index]
        event(
            "copy-path-menu-observed",
            filename=filename,
            application=application,
            extension_library=extension_library,
            open_method=open_method,
            match_strategy=match_strategy,
            accessible_name=accessible_label,
            menu_item_count=len(menu_items),
            target_index=target_index,
            enabled=enabled(target_item),
            showing=showing(target_item),
        )

        activation_method = ""
        down_presses = 0
        try:
            if target_item.is_component():
                item_bounds = target_item.get_extents(Atspi.CoordType.SCREEN)
                if (
                    item_bounds.x > 0
                    and item_bounds.y > 0
                    and item_bounds.width > 0
                    and item_bounds.height > 0
                ):
                    request_node_click(
                        target_item,
                        "copy-path-menu-item-click",
                        button="left",
                        semantic_target="copy_path",
                    )
                    activation_method = "host-spice-left-click"
        except Exception:
            activation_method = ""

        if not activation_method:
            def focused_indices() -> list[int]:
                open_menus = _nautilus_context_menus(application)
                if not open_menus:
                    return []
                current_items = _nautilus_menu_items(open_menus[0])
                return [
                    idx
                    for idx, item in enumerate(current_items)
                    if has_state(item, Atspi.StateType.FOCUSED)
                ]

            current_focused = focused_indices()
            while current_focused != [target_index]:
                if down_presses >= len(menu_items) + 2:
                    dump_accessibility(evidence / "copy-path-menu-focus-failed.txt")
                    raise UiFailure(
                        f"Nautilus context menu never focused Copy Path item {target_index}: "
                        f"focused={current_focused!r}"
                    )
                before_focused = current_focused
                down_presses += 1
                event(
                    "qmp-key",
                    request=f"copy-path-menu-down-{down_presses}",
                    key="down",
                )
                step_deadline = time.monotonic() + 5
                while time.monotonic() < step_deadline:
                    current_focused = focused_indices()
                    if current_focused != before_focused:
                        break
                    time.sleep(0.1)
                else:
                    dump_accessibility(evidence / "copy-path-menu-focus-stalled.txt")
                    raise UiFailure(
                        "Nautilus context menu focus did not advance after Down: "
                        f"focused={current_focused!r}"
                    )
            event("qmp-key", request="copy-path-menu-activate", key="ret")
            activation_method = "menu-item-qmp-keyboard"

        close_deadline = time.monotonic() + 15
        while time.monotonic() < close_deadline:
            if not _nautilus_context_menus(application):
                break
            time.sleep(0.2)
        else:
            dump_accessibility(evidence / "copy-path-menu-still-open.txt")
            raise UiFailure("Nautilus context menu remained open after activating Copy Path")
    except Exception:
        _dismiss_open_context_menu()
        raise

    clipboard: dict[str, object] = {}
    clipboard_deadline = time.monotonic() + 5
    while time.monotonic() < clipboard_deadline:
        clipboard = _read_desktop_clipboard()
        if clipboard.get("text") == expected_path:
            break
        time.sleep(0.25)
    (evidence / "copy-path-clipboard.json").write_text(
        json.dumps(
            {
                "expected_path": expected_path,
                "before": initial_clipboard,
                "after": clipboard,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    observed_text = clipboard.get("text")
    observed_mimes = clipboard.get("mimes")
    if not isinstance(observed_mimes, list):
        observed_mimes = []
    forbidden_mimes = {"x-special/gnome-copied-files", "text/uri-list"}
    has_plain_text = any(
        mime in {"text/plain;charset=utf-8", "text/plain"}
        for mime in observed_mimes
    )
    if (
        observed_text != expected_path
        or not has_plain_text
        or bool(forbidden_mimes.intersection(observed_mimes))
    ):
        dump_accessibility(evidence / "copy-path-clipboard-failed.txt")
        raise UiFailure(
            "Copy Path did not write the exact plain-text path to the clipboard: "
            f"expected={expected_path!r}, observed={observed_text!r}, "
            f"mimes={observed_mimes!r}"
        )

    dump_accessibility(evidence / "copy-path-context-menu-after.txt")
    event(
        "copy-path-context-menu",
        filename=filename,
        application=application,
        extension_library=extension_library,
        open_method=open_method,
        activation_method=activation_method,
        match_strategy=match_strategy,
        accessible_name=accessible_label,
        menu_item_count=len(menu_items),
        target_index=target_index,
        down_presses=down_presses,
        menu_closed=True,
        expected_path=expected_path,
        clipboard_text=observed_text,
        clipboard_mimes=observed_mimes,
    )


def verify_image_open(evidence: Path) -> None:
    dismiss_initial_setup()
    filename = "AnduinOS-Image.png"
    _open_download_in_nautilus(filename, filename, evidence)
    application = wait_application(("loupe", "image viewer", "图像查看器"), timeout=90)
    running = subprocess.run(
        ("pgrep", "-x", "loupe"),
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    ).returncode == 0
    windows = sorted(
        {
            name(item)
            for item in visible_nodes()
            if owning_application(item) == application and name(item)
        }
    )
    if not running or not windows:
        raise UiFailure("Loupe did not expose the opened image fixture")
    event(
        "image-opened",
        filename=filename,
        application=application,
        process_running=running,
        visible_names=windows,
    )


def _gdbus_call(*arguments: str) -> str:
    result = subprocess.run(
        ("gdbus", "call", "--session", *arguments),
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=15,
    )
    if result.returncode != 0:
        raise UiFailure("D-Bus query failed: " + result.stdout)
    return result.stdout


def verify_video_open(evidence: Path) -> None:
    dismiss_initial_setup()
    filename = "AnduinOS-Video.mp4"
    _open_download_in_nautilus(filename, filename, evidence)
    application = wait_application(("celluloid",), timeout=90)
    names = _gdbus_call(
        "--dest",
        "org.freedesktop.DBus",
        "--object-path",
        "/org/freedesktop/DBus",
        "--method",
        "org.freedesktop.DBus.ListNames",
    )
    matches = sorted(
        set(
            re.findall(
                r"org\.mpris\.MediaPlayer2\.[^'\s,)]*celluloid[^'\s,)]*",
                names,
                re.IGNORECASE,
            )
        )
    )
    if len(matches) != 1:
        raise UiFailure(f"Celluloid exposed no unique MPRIS identity: {matches!r}")
    destination = matches[0]

    def property_value(property_name: str) -> str:
        return _gdbus_call(
            "--dest",
            destination,
            "--object-path",
            "/org/mpris/MediaPlayer2",
            "--method",
            "org.freedesktop.DBus.Properties.Get",
            "org.mpris.MediaPlayer2.Player",
            property_name,
        )

    metadata = property_value("Metadata")
    if filename not in metadata:
        raise UiFailure("Celluloid MPRIS metadata does not identify the fixture")
    position = 0
    status = ""
    deadline = time.monotonic() + 30
    requested_play = False
    while time.monotonic() < deadline:
        status_output = property_value("PlaybackStatus")
        status_match = re.search(r"(?:Playing|Paused|Stopped)", status_output)
        status = status_match.group(0) if status_match else ""
        position_output = property_value("Position")
        position_match = re.search(r"(?:u?int64)\s+(\d+)", position_output)
        position = int(position_match.group(1)) if position_match else 0
        if position > 100_000:
            break
        if status == "Paused" and not requested_play:
            event("qmp-key", request="celluloid-start-playback", key="spc")
            requested_play = True
        time.sleep(0.5)
    if position <= 100_000:
        raise UiFailure(
            f"Celluloid playback never advanced: status={status!r}, position={position}"
        )
    event(
        "video-opened",
        filename=filename,
        application=application,
        mpris_destination=destination,
        playback_status=status,
        position_microseconds=position,
        metadata_identifies_fixture=True,
    )


def verify_deb_software(evidence: Path) -> None:
    dismiss_initial_setup()
    filename = "anduinos-acceptance-fixture_1.0_all.deb"
    _open_download_in_nautilus(filename, filename, evidence)
    application = wait_application(("gnome-software", "software", "软件"), timeout=120)
    deadline = time.monotonic() + 120
    details = []
    while time.monotonic() < deadline:
        details = [
            name(item)
            for item in visible_nodes()
            if owning_application(item) == application
            and (
                "anduinos acceptance fixture" in name(item).casefold()
                or "anduinos-acceptance-fixture" in name(item).casefold()
            )
        ]
        if details:
            break
        time.sleep(0.5)
    installed = subprocess.run(
        ("dpkg-query", "-W", "-f=${db:Status-Abbrev}", "anduinos-acceptance-fixture"),
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    ).stdout.strip().startswith("ii ")
    if not details or installed:
        dump_accessibility(evidence / "deb-software-page-missing.txt")
        raise UiFailure(
            f"GNOME Software did not expose the harmless DEB without installing it: "
            f"details={details!r}, installed={installed}"
        )
    event(
        "deb-software",
        filename=filename,
        application=application,
        detail_names=sorted(set(details)),
        package_installed=installed,
    )


def verify_chinese_editor(evidence: Path) -> None:
    """Edit and save the exact acceptance phrase in GNOME Text Editor."""

    dismiss_initial_setup()
    filename = "AnduinOS-Chinese.txt"
    target_path = Path.home() / "Downloads" / filename
    _open_download_in_nautilus(filename, filename, evidence)
    application = wait_application(
        ("gnome-text-editor", "text editor", "文本编辑器"),
        timeout=90,
    )
    deadline = time.monotonic() + 60
    editables = []
    while time.monotonic() < deadline:
        editables = []
        for item in visible_nodes():
            if owning_application(item) != application:
                continue
            try:
                if item.is_editable_text() and showing(item):
                    editables.append(item)
            except Exception:
                continue
        if editables:
            break
        time.sleep(0.25)
    if not editables:
        dump_accessibility(evidence / "chinese-editor-missing.txt")
        raise UiFailure("GNOME Text Editor exposed no editable document surface")

    def editable_area(item) -> int:
        try:
            bounds = item.get_extents(Atspi.CoordType.WINDOW)
            return max(0, bounds.width) * max(0, bounds.height)
        except Exception:
            return 0

    target = max(editables, key=editable_area)
    expected = "变角次亮采之门"
    try:
        target.grab_focus()
    except Exception:
        pass
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if has_state(target, Atspi.StateType.FOCUSED):
            break
        time.sleep(0.1)
    else:
        raise UiFailure("GNOME Text Editor document surface did not gain focus")

    text_interface = target.get_text()
    initial_count = Atspi.Text.get_character_count(text_interface)
    initial = Atspi.Text.get_text(text_interface, 0, initial_count)
    if initial:
        raise UiFailure(
            f"GNOME Text Editor fixture was not initially empty: {initial!r}"
        )
    # Type every non-ASCII character through Linux's standard Unicode input
    # sequence. The host supplies the physical Ctrl+Shift+U, hexadecimal code
    # point, and Enter events; AT-SPI only verifies focus and the final text.
    for index, character in enumerate(expected):
        event(
            "qmp-key",
            request=f"chinese-editor-unicode-{index}-start",
            key="ctrl-shift-u",
        )
        event("qmp-text", request=f"chinese-editor-unicode-{index}-codepoint")
        event(
            "qmp-key",
            request=f"chinese-editor-unicode-{index}-commit",
            key="ret",
        )
    deadline = time.monotonic() + 30
    observed = ""
    while time.monotonic() < deadline:
        count = Atspi.Text.get_character_count(text_interface)
        observed = Atspi.Text.get_text(text_interface, 0, count)
        observed = unicodedata.normalize("NFC", observed)
        if observed == expected:
            break
        time.sleep(0.1)
    else:
        raise UiFailure(
            f"GNOME Text Editor returned {observed!r}, expected {expected!r}"
        )
    # Ctrl+S is the application's real save action and is independent of
    # window geometry. The exact bytes below remain the pass condition.
    save_name = "Ctrl+S"
    # GNOME Text Editor deliberately enables GtkSourceBuffer's implicit
    # trailing newline by default. The visible document remains exactly the
    # requested seven characters; its normal serialized form contains one
    # additional LF and nothing else.
    serialized = (expected + "\n").encode("utf-8")
    saved = b""
    save_attempts = 0
    for save_attempts in range(1, 4):
        event(
            "qmp-key",
            request="chinese-editor-save",
            key="ctrl-s",
            attempt=save_attempts,
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                saved = target_path.read_bytes()
            except OSError:
                saved = b""
            if saved == serialized:
                break
            time.sleep(0.25)
        if saved == serialized:
            break
    if saved != serialized:
        raise UiFailure(
            "GNOME Text Editor did not save the exact normalized UTF-8 text "
            f"with its one implicit trailing newline after {save_attempts} attempts; "
            f"observed {len(saved)} bytes with SHA-256 {hashlib.sha256(saved).hexdigest()}"
        )
    running = subprocess.run(
        ("pgrep", "-f", "(^|/)gnome-text-editor( |$)"),
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    ).returncode == 0
    if not running:
        raise UiFailure("GNOME Text Editor exited while saving the fixture")
    dump_accessibility(evidence / "chinese-editor-saved.txt")
    event(
        "chinese-editor",
        filename=filename,
        application=application,
        expected=expected,
        observed=observed,
        save_accessible_name=save_name,
        character_count=len(observed),
        utf8_sha256=hashlib.sha256(saved).hexdigest(),
        implicit_trailing_newline=True,
        save_attempts=save_attempts,
        process_running=running,
        saved=True,
    )


def verify_windows_executable_file(evidence: Path) -> None:
    dismiss_initial_setup()
    Path("/tmp/anduinos-nautilus.stdout").unlink(missing_ok=True)
    _open_download_in_nautilus("cpu-z.exe", "cpuz_recommendation", evidence)
    find("mission_center", timeout=30)
    event("cpu-z-recommendation", application="AnduinOS Windows EXE Runner")


def verify_windows_executable_thumbnail(evidence: Path) -> None:
    verify_file_thumbnail("cpu-z.exe", evidence)


def verify_public_cpuz_file(filename: str, evidence: Path) -> None:
    """Preview and dispatch the pinned public CPU-Z binary on a clean system."""

    if filename != "cpuz_x64.exe":
        raise UiFailure(f"Unsupported public CPU-Z member: {filename!r}")
    dismiss_initial_setup()
    Path("/tmp/anduinos-nautilus.stdout").unlink(missing_ok=True)
    verify_file_thumbnail(filename, evidence)
    _open_download_in_nautilus(filename, "cpuz_installing", evidence)

    reason = find("cpuz_native_reason", timeout=30)
    controls = {
        key: find(key, timeout=30)
        for key in ("cancel", "force_run", "cpux_get")
    }
    control_evidence = {
        key: {
            "name": name(node),
            "role": role(node),
            "enabled": enabled(node),
            "showing": showing(node),
        }
        for key, node in controls.items()
    }
    if any(
        value["role"] not in {"button", "push button"}
        or value["enabled"] is not True
        or value["showing"] is not True
        for value in control_evidence.values()
    ):
        dump_accessibility(evidence / "cpuz-recommendation-controls-failed.txt")
        raise UiFailure(
            "CPU-Z native recommendation has unusable semantic controls: "
            f"{control_evidence!r}"
        )

    bottles = subprocess.run(
        ("flatpak", "info", "com.usebottles.bottles"),
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0
    runner = subprocess.run(
        ("pgrep", "-af", "anduinos-exe-runner"),
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    runner_lines = [
        line
        for line in runner.stdout.splitlines()
        if filename in line and "pgrep -af" not in line
    ]
    if bottles or not runner_lines:
        dump_accessibility(evidence / "cpuz-runner-precondition-failed.txt")
        raise UiFailure(
            "CPU-Z did not reach its native-alternative EXE Runner page: "
            f"bottles_installed={bottles}, runner_lines={runner_lines!r}"
        )
    dump_accessibility(evidence / "cpuz-runner-opened.txt")
    event(
        "cpu-z-public-recommendation",
        filename=filename,
        application="AnduinOS Windows EXE Runner",
        heading=name(find("cpuz_installing", timeout=3)),
        reason=name(reason),
        controls=control_evidence,
        bottles_installed=bottles,
        runner_processes=runner_lines,
    )


def _rime_fixture_entry(evidence: Path):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        for window in visible_nodes():
            if name(window) != "AnduinOS Rime Input Fixture":
                continue
            editables = []
            for item in walk(window, maximum=1000):
                try:
                    if item.is_editable_text() and showing(item):
                        editables.append(item)
                except Exception:
                    continue
            if len(editables) == 1:
                return editables[0]
            if editables:
                dump_accessibility(evidence / "rime-input-ambiguous.txt")
                raise UiFailure(
                    f"Rime fixture exposed {len(editables)} editable controls"
                )
        time.sleep(0.25)
    dump_accessibility(evidence / "rime-input-missing.txt")
    raise UiFailure("AT-SPI did not discover the Rime input fixture")


def prepare_rime_input(evidence: Path) -> None:
    dismiss_initial_setup()
    target = _rime_fixture_entry(evidence)
    if not target.set_text_contents(""):
        raise UiFailure("Could not clear the Rime input fixture")
    focused = has_state(target, Atspi.StateType.FOCUSED)
    if not focused:
        try:
            target.grab_focus()
        except Exception:
            pass
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if has_state(target, Atspi.StateType.FOCUSED):
            break
        time.sleep(0.1)
    else:
        raise UiFailure("Rime input fixture never received keyboard focus")
    dump_accessibility(evidence / "rime-input-prepared.txt")
    event("rime-input-prepared", focused=True)


def assert_rime_input(expected: str, evidence: Path) -> None:
    target = _rime_fixture_entry(evidence)
    # Atspi.Accessible.get_text() returns the Text interface in current GI.
    # Calling the old range-taking form on Accessible itself fails on GNOME 50.
    text_interface = target.get_text()
    count = Atspi.Text.get_character_count(text_interface)
    # Accessible and Text both export a method named get_text. Invoke the
    # interface method explicitly so PyGObject cannot resolve the proxy back
    # to Accessible.get_text() and reject the range arguments.
    observed = Atspi.Text.get_text(text_interface, 0, count)
    normalized_expected = unicodedata.normalize("NFC", expected)
    normalized_observed = unicodedata.normalize("NFC", observed)
    (evidence / "rime-input-result.json").write_text(
        json.dumps(
            {
                "expected": normalized_expected,
                "observed": normalized_observed,
                "exact": normalized_observed == normalized_expected,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    if normalized_observed != normalized_expected:
        dump_accessibility(evidence / "rime-input-wrong-text.txt")
        raise UiFailure(
            f"Rime produced {normalized_observed!r}, expected "
            f"{normalized_expected!r}"
        )
    event("rime-input-result", expected=normalized_expected, observed=normalized_observed)
__all__ = tuple(name for name in globals() if not name.startswith("__"))

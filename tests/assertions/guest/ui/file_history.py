"""File Time Machine, Nautilus File History, and @root System File History UI drivers."""

from .core import *  # noqa: F403
from .files import (
    HOME_RECOVERY_TAB_CANDIDATES,
    _activate_sidebar_item,
    _authenticate_snapshot_polkit_if_present,
    _has_shortcut_token,
    _nautilus_context_menus,
    _nautilus_menu_items,
    _node_description,
    _snapshot_rows,
    _strip_gtk_mnemonic,
)
from .installer import wait_application


SNAPSHOTS_APP_CANDIDATES = (
    "Disk Snapshots Manager",
    "BtrfsSnapshotsManager",
    "anduinos-btrfs-snapshots-manager",
)
BROWSE_FILES_BUTTON_CANDIDATES = (
    "Browse Files",
    "浏览文件",
)
OPEN_FOLDER_BUTTON_CANDIDATES = (
    "Open Folder",
    "打开文件夹",
)
DELETED_ACROSS_HISTORY_PREFIXES = (
    "Deleted Across History",
    "跨快照找删",
)
RESTORE_COPY_HERE_PREFIXES = (
    "Restore Copy Here",
    "恢复副本到原位置",
)
RESTORE_AS_COPY_CANDIDATES = (
    "Restore as Copy",
    "恢复为副本",
)
DIFF_VS_CURRENT_CANDIDATES = (
    "Diff vs Current",
    "与当前对比",
)
DIFF_VS_LIVE_SYSTEM_CANDIDATES = (
    "Diff vs Live System",
    "与运行中系统对比",
)
FILE_HISTORY_WINDOW_CANDIDATES = (
    "File History",
    "文件历史",
)
SYSTEM_FILE_HISTORY_WINDOW_CANDIDATES = (
    "System File History",
    "系统文件历史",
)
SYSTEM_LEASE_BADGE_CANDIDATES = (
    "System Snapshot · Administrator Read-Only Lease",
    "系统快照 · 管理员只读租约",
)
SYSTEM_SAFETY_BOUNDARY_CANDIDATES = (
    "Safety Boundary: To protect system integrity, desktop browsing never overwrites live @root files directly. Export a copy or use atomic System Rollback.",
    "安全边界：为保护系统完整性，桌面端浏览绝不直接覆盖运行中的 @root 文件。请导出副本或使用原子系统回滚。",
)
EXPORT_COPY_TO_HOME_CANDIDATES = (
    "Export Copy to Home…",
    "导出副本到主目录…",
)
FORBIDDEN_SYSTEM_OVERWRITE_LABELS = (
    "Replace Current…",
    "替换当前…",
    "Restore as Copy",
    "恢复为副本",
    "Restore Copy Here",
    "恢复副本到原位置",
)
NAUTILUS_PREVIOUS_VERSIONS_CANDIDATES = (
    "Previous Versions…",
    "历史版本…",
)
NAUTILUS_SYSTEM_FILE_HISTORY_CANDIDATES = (
    "View System File History…",
    "查看系统文件历史…",
)
NAUTILUS_HISTORY_EXTENSION = Path(
    "/usr/share/nautilus-python/extensions/"
    "anduinos_btrfs_snapshots_manager_file_history.py"
)


def _select_path_in_nautilus(target_path: Path) -> list:
    """Launch Nautilus selecting one exact path and return accessible row candidates."""

    if not target_path.exists():
        raise UiFailure(f"Nautilus target is missing: {target_path}")
    filename = target_path.name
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
        raise UiFailure(f"Nautilus did not expose {str(target_path)!r}")
    return candidates


def _nautilus_python_library(application: str) -> str:
    """Confirm the running Nautilus process mapped the Python extension loader."""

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
        r"(/\S*/nautilus/extensions-4/libnautilus-python\.so\S*)\b"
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
        "Running Nautilus process did not map libnautilus-python.so: "
        f"application={application!r}, pids={pids!r}"
    )


def _locate_nautilus_file_history_item(
    menu_items: list,
    candidates: tuple[str, ...],
) -> tuple[int, str, str]:
    """Locate our File History extension item in Nautilus's real context menu."""

    expected_labels = {semantic_name(value) for value in candidates}
    for index, item in enumerate(menu_items):
        labels = [name(node) for node in walk(item, maximum=40) if name(node)]
        for label in labels:
            if semantic_name(_strip_gtk_mnemonic(label)) in expected_labels:
                if not enabled(item):
                    raise UiFailure(
                        f"Nautilus File History menu item is disabled: {label!r}"
                    )
                return index, "accessible-label", label

    # GTK 4.22 can export GtkPopoverMenu GtkModelButton rows with empty
    # accessible names. Nautilus places extension items in their own section
    # strictly before the terminal Alt+Enter ("Properties") section (and after
    # Delete when Delete is present). Copy Path uses Alt+p while Disk Snapshots
    # Manager File History exposes no mnemonic shortcut.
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
    if delete_sections:
        lower_section = delete_sections[-1]
        section_extension_indices = [
            index
            for index in range(len(menu_items))
            if lower_section < sections[index] < properties_section
        ]
    else:
        # Read-only @root files (such as /etc/*) omit "Move to Trash"; the
        # extension section is the immediately preceding section before
        # Properties (containing Copy Path with Alt+p and View System File History…).
        ext_section = properties_section - 1
        section_extension_indices = [
            index
            for index in range(len(menu_items))
            if sections[index] == ext_section
        ]

    plain_extension_indices = [
        index
        for index in section_extension_indices
        if not _has_shortcut_token(shortcuts[index], "Alt+p")
        and shortcuts[index] == ""
    ]
    if len(plain_extension_indices) != 1:
        raise UiFailure(
            "Nautilus context menu did not expose a unique File History extension item: "
            f"plain_extension_indices={plain_extension_indices!r}, "
            f"sections={sections!r}, shortcuts={shortcuts!r}"
        )
    target_index = plain_extension_indices[0]
    if not enabled(menu_items[target_index]):
        raise UiFailure("Nautilus File History extension menu item is disabled")
    return target_index, "extensions-section", ""


def _open_and_invoke_nautilus_history_menu(
    target_path: Path,
    *,
    candidates: tuple[str, ...],
    request_prefix: str,
    evidence: Path,
) -> dict[str, object]:
    """Open Nautilus on target_path and trigger our File History context menu item."""

    if not NAUTILUS_HISTORY_EXTENSION.is_file():
        raise UiFailure(
            f"Nautilus file history extension is missing: {NAUTILUS_HISTORY_EXTENSION}"
        )
    filename = target_path.name
    node_candidates = _select_path_in_nautilus(target_path)
    application = owning_application(node_candidates[0])
    python_loader = _nautilus_python_library(application)

    open_method = ""
    for file_node in node_candidates:
        try:
            if not file_node.is_component():
                continue
            bounds = file_node.get_extents(Atspi.CoordType.SCREEN)
            if bounds.x <= 0 or bounds.y <= 0 or bounds.width <= 0 or bounds.height <= 0:
                continue
            request_node_click(
                file_node,
                f"{request_prefix}-right-click",
                button="right",
                semantic_target=filename,
            )
            open_method = "host-spice-right-click"
            break
        except Exception:
            continue

    if not open_method:
        selected_row = None
        for file_node in node_candidates:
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
                        request=f"{request_prefix}-open",
                        key="shift-f10",
                        filename=filename,
                        focus_tabs=focus_attempt,
                    )
                    open_method = "selected-item-qmp-shift-f10"
                    break
                event(
                    "qmp-key",
                    request=f"{request_prefix}-focus-{focus_attempt}-tab",
                    key="tab",
                )
                time.sleep(0.2)

    if not open_method:
        raise UiFailure(
            f"Nautilus could not focus {str(target_path)!r} to open its context menu"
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
        dump_accessibility(evidence / f"{request_prefix}-menu-missing.txt")
        raise UiFailure(
            f"Nautilus did not open a visible context menu for {str(target_path)!r}"
        )

    def _dismiss() -> None:
        if not _nautilus_context_menus(application):
            return
        event("qmp-key", request=f"{request_prefix}-cleanup-escape", key="esc")
        dismiss_deadline = time.monotonic() + 3
        while time.monotonic() < dismiss_deadline:
            if not _nautilus_context_menus(application):
                break
            time.sleep(0.15)

    dump_accessibility(evidence / f"{request_prefix}-menu-open.txt")
    try:
        target_index, match_strategy, accessible_label = (
            _locate_nautilus_file_history_item(menu_items, candidates)
        )
        target_item = menu_items[target_index]
        event(
            f"{request_prefix}-menu-observed",
            target=str(target_path),
            filename=filename,
            application=application,
            extension_loader=python_loader,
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
                bounds = target_item.get_extents(Atspi.CoordType.SCREEN)
                if bounds.x > 0 and bounds.y > 0 and bounds.width > 0 and bounds.height > 0:
                    request_node_click(
                        target_item,
                        f"{request_prefix}-menu-item-click",
                        button="left",
                        semantic_target=candidates[0],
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
                    dump_accessibility(evidence / f"{request_prefix}-focus-failed.txt")
                    raise UiFailure(
                        f"Nautilus context menu never focused item {target_index}: "
                        f"focused={current_focused!r}"
                    )
                before_focused = current_focused
                down_presses += 1
                event(
                    "qmp-key",
                    request=f"{request_prefix}-menu-down-{down_presses}",
                    key="down",
                )
                step_deadline = time.monotonic() + 5
                while time.monotonic() < step_deadline:
                    current_focused = focused_indices()
                    if current_focused != before_focused:
                        break
                    time.sleep(0.1)
                else:
                    dump_accessibility(evidence / f"{request_prefix}-focus-stalled.txt")
                    raise UiFailure(
                        f"Nautilus context menu focus stalled after Down: {current_focused!r}"
                    )
            event("qmp-key", request=f"{request_prefix}-menu-activate", key="ret")
            activation_method = "menu-item-qmp-keyboard"

        close_deadline = time.monotonic() + 15
        while time.monotonic() < close_deadline:
            if not _nautilus_context_menus(application):
                break
            time.sleep(0.2)
    except Exception:
        _dismiss()
        raise

    return {
        "application": application,
        "extension_loader": python_loader,
        "open_method": open_method,
        "activation_method": activation_method,
        "match_strategy": match_strategy,
        "accessible_name": accessible_label,
        "menu_item_count": len(menu_items),
        "target_index": target_index,
        "down_presses": down_presses,
    }


def _find_button_by_prefixes(
    application: str,
    prefixes: tuple[str, ...],
    *,
    label: str,
    timeout: float = 30,
    require_enabled: bool = True,
):
    folded = tuple(prefix.casefold() for prefix in prefixes)
    deadline = time.monotonic() + timeout
    last_buttons: list[str] = []
    while time.monotonic() < deadline:
        nodes = visible_application_nodes(application)
        last_buttons = [
            name(item)
            for item in nodes
            if role(item) in {"button", "push button", "toggle button"} and name(item)
        ][-40:]
        for item in nodes:
            if role(item) not in {"button", "push button", "toggle button"}:
                continue
            item_name = name(item).casefold()
            if not any(item_name.startswith(prefix) for prefix in folded):
                continue
            if require_enabled and not enabled(item):
                continue
            return item
        time.sleep(0.25)
    raise UiFailure(
        f"Timed out waiting for {label!r} ({prefixes!r}); visible_buttons={last_buttons!r}"
    )


def _select_list_item_containing(
    application: str,
    needle: str,
    *,
    timeout: float = 30,
):
    deadline = time.monotonic() + timeout
    last_rows: list[str] = []
    while time.monotonic() < deadline:
        nodes = visible_application_nodes(application)
        rows = [item for item in nodes if role(item) == "list item" and showing(item)]
        last_rows = [
            name(item) or " ".join(name(n) for n in walk(item, maximum=25) if name(n))
            for item in rows
        ][-30:]
        for row in rows:
            texts = [name(row)] + [
                name(child) for child in walk(row, maximum=40) if name(child)
            ]
            if any(needle in text for text in texts if text):
                _activate_sidebar_item(row)
                return row
        time.sleep(0.25)
    raise UiFailure(
        f"List row containing {needle!r} did not appear; rows={last_rows!r}"
    )


def _row_open_folder_button(row):
    """Return the inline Open Folder button belonging to one directory row."""

    expected = {semantic_name(label) for label in OPEN_FOLDER_BUTTON_CANDIDATES}
    for item in walk(row, maximum=60):
        if not showing(item):
            continue
        if role(item) not in {"button", "push button"}:
            continue
        labels = [name(item), _node_description(item)]
        if any(semantic_name(label) in expected for label in labels if label):
            return item
    return None


def _window_frame(
    application: str,
    titles: tuple[str, ...],
    *,
    label: str,
    timeout: float = 45,
):
    """Locate the specific top-level window frame matching one of titles."""

    expected = {semantic_name(title) for title in titles}
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for item in visible_application_nodes(application):
            if role(item) not in {"frame", "window", "dialog"}:
                continue
            if semantic_name(name(item)) in expected:
                return item
        time.sleep(0.25)
    raise UiFailure(f"Timed out waiting for {label!r} window frame ({titles!r})")


def _forbidden_overwrite_controls_in(root_node) -> list[str]:
    """Return any visible direct-overwrite button labels inside root_node."""

    forbidden_folded = {
        semantic_name(label) for label in FORBIDDEN_SYSTEM_OVERWRITE_LABELS
    }
    observed: list[str] = []
    for item in walk(root_node, maximum=1200):
        if not showing(item):
            continue
        if role(item) not in {"button", "push button"}:
            continue
        button_label = name(item)
        if button_label and semantic_name(button_label) in forbidden_folded:
            if button_label not in observed:
                observed.append(button_label)
    return observed


def verify_btrfs_file_time_machine(title: str, evidence: Path) -> None:
    """Open File Time Machine in User Data, switch to Deleted Across History, and recover."""

    dismiss_initial_setup()
    subprocess.Popen(
        ["gtk-launch", "org.anduinos.BtrfsSnapshotsManager"],
        stdin=subprocess.DEVNULL,
        stdout=open("/tmp/anduinos-snapshots-manager.stdout", "ab"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    application = wait_application(SNAPSHOTS_APP_CANDIDATES, timeout=90)
    tab = find_candidates(
        HOME_RECOVERY_TAB_CANDIDATES,
        label="User Data tab",
        timeout=30,
    )
    if not _activate_sidebar_item(tab):
        raise UiFailure("Could not open User Data tab")

    deadline = time.monotonic() + 90
    snapshot = None
    while time.monotonic() < deadline:
        rows = _snapshot_rows(title)
        if len(rows) == 1:
            snapshot = rows[0]
            break
        if len(rows) > 1:
            dump_accessibility(evidence / "file-time-machine-ambiguous.txt")
            raise UiFailure(f"Multiple personal snapshots share title {title!r}")
        time.sleep(0.5)
    if snapshot is None:
        dump_accessibility(evidence / "file-time-machine-missing-snapshot.txt")
        raise UiFailure(f"Personal snapshot {title!r} did not appear in User Data")

    browse_buttons = [
        item
        for item in walk(snapshot, maximum=200)
        if role(item) in {"button", "push button"}
        and name(item) in BROWSE_FILES_BUTTON_CANDIDATES
        and showing(item)
    ]
    if len(browse_buttons) != 1:
        dump_accessibility(evidence / "file-time-machine-browse-missing.txt")
        raise UiFailure(
            f"Personal snapshot {title!r} exposes {len(browse_buttons)} Browse Files buttons"
        )
    if not perform_action(actionable(browse_buttons[0]), 0):
        raise UiFailure(f"Could not open Browse Files for snapshot {title!r}")

    # Wait for the File Time Machine browser to load the user's home folder,
    # enter the exact acceptance folder via its own inline Open Folder button
    # (every directory row exposes an inline Open Folder button, so a global
    # lookup would enter row 0 such as .cache instead), verify the folder
    # breadcrumb, switch to Deleted Across History, and recover deleted.txt.
    folder_row = _select_list_item_containing(
        application,
        "anduinos-acceptance-file-history",
        timeout=45,
    )
    open_folder_btn = _row_open_folder_button(folder_row)
    if open_folder_btn is None:
        open_folder_btn = _find_button_by_prefixes(
            application,
            OPEN_FOLDER_BUTTON_CANDIDATES,
            label="Open Folder",
            timeout=30,
        )
    if not perform_action(actionable(open_folder_btn), 0):
        raise UiFailure("Could not open acceptance folder in File Time Machine")
    _find_button_by_prefixes(
        application,
        ("anduinos-acceptance-file-history",),
        label="acceptance folder breadcrumb",
        timeout=30,
    )

    deleted_toggle = _find_button_by_prefixes(
        application,
        DELETED_ACROSS_HISTORY_PREFIXES,
        label="Deleted Across History",
        timeout=30,
    )
    if not perform_action(actionable(deleted_toggle), 0):
        raise UiFailure("Could not activate Deleted Across History mode")

    _select_list_item_containing(application, "deleted.txt", timeout=45)
    dump_accessibility(evidence / "file-time-machine-deleted-across-history.txt")

    restore_btn = _find_button_by_prefixes(
        application,
        RESTORE_COPY_HERE_PREFIXES,
        label="Restore Copy Here",
        timeout=30,
    )
    restore_label = name(restore_btn)
    if not perform_action(actionable(restore_btn), 0):
        raise UiFailure("Could not invoke Restore Copy Here in File Time Machine")

    restored_path = Path.home() / "anduinos-acceptance-file-history" / "deleted.txt"
    restore_deadline = time.monotonic() + 30
    while time.monotonic() < restore_deadline:
        if restored_path.is_file():
            break
        time.sleep(0.25)
    if not restored_path.is_file():
        dump_accessibility(evidence / "file-time-machine-restore-failed.txt")
        raise UiFailure(
            f"File Time Machine did not restore {str(restored_path)!r} within 30s"
        )
    dump_accessibility(evidence / "file-time-machine-after-restore.txt")
    event(
        "btrfs-file-time-machine",
        application=application,
        snapshot_title=title,
        deleted_mode_label=name(deleted_toggle),
        restore_button=restore_label,
        restored_path=str(restored_path),
    )


def verify_nautilus_file_history(relative_path: str, evidence: Path) -> None:
    """Right-click a Home file in Nautilus -> Previous Versions… -> Restore as Copy."""

    dismiss_initial_setup()
    target_path = (Path.home() / relative_path).resolve()
    before_files = {p.name for p in target_path.parent.iterdir()}
    menu_meta = _open_and_invoke_nautilus_history_menu(
        target_path,
        candidates=NAUTILUS_PREVIOUS_VERSIONS_CANDIDATES,
        request_prefix="nautilus-file-history",
        evidence=evidence,
    )

    bsm_app = wait_application(SNAPSHOTS_APP_CANDIDATES, timeout=90)
    find_candidates(
        FILE_HISTORY_WINDOW_CANDIDATES,
        label="File History window",
        timeout=30,
    )
    diff_btn = _find_button_by_prefixes(
        bsm_app,
        DIFF_VS_CURRENT_CANDIDATES,
        label="Diff vs Current",
        timeout=30,
    )
    restore_copy_btn = _find_button_by_prefixes(
        bsm_app,
        RESTORE_AS_COPY_CANDIDATES,
        label="Restore as Copy",
        timeout=30,
    )
    dump_accessibility(evidence / "nautilus-file-history-timeline.txt")
    if not perform_action(actionable(restore_copy_btn), 0):
        raise UiFailure("Could not invoke Restore as Copy in File History timeline")

    created_copy = ""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        after_files = {p.name for p in target_path.parent.iterdir()}
        added = sorted(after_files - before_files)
        if added:
            created_copy = added[0]
            break
        time.sleep(0.25)
    if not created_copy:
        dump_accessibility(evidence / "nautilus-file-history-restore-missing.txt")
        raise UiFailure(
            f"Restore as Copy did not create a non-destructive copy beside {str(target_path)!r}"
        )
    dump_accessibility(evidence / "nautilus-file-history-after-restore.txt")
    event(
        "nautilus-file-history",
        target=str(target_path),
        filename=target_path.name,
        snapshots_application=bsm_app,
        diff_button=name(diff_btn),
        restore_button=name(restore_copy_btn),
        created_copy=created_copy,
        **menu_meta,
    )


def verify_btrfs_system_file_history(target_path_str: str, evidence: Path) -> None:
    """Open @root System File History via Nautilus, authenticate Polkit, and verify read-only boundary."""

    dismiss_initial_setup()
    target_path = Path(target_path_str)
    menu_meta = _open_and_invoke_nautilus_history_menu(
        target_path,
        candidates=NAUTILUS_SYSTEM_FILE_HISTORY_CANDIDATES,
        request_prefix="nautilus-system-history",
        evidence=evidence,
    )

    _authenticate_snapshot_polkit_if_present("system-file-history")
    bsm_app = wait_application(SNAPSHOTS_APP_CANDIDATES, timeout=90)
    sys_frame = _window_frame(
        bsm_app,
        SYSTEM_FILE_HISTORY_WINDOW_CANDIDATES,
        label="System File History",
        timeout=45,
    )
    lease_badge = find_candidates(
        SYSTEM_LEASE_BADGE_CANDIDATES,
        label="Administrator read-only lease badge",
        timeout=30,
    )
    diff_btn = _find_button_by_prefixes(
        bsm_app,
        DIFF_VS_LIVE_SYSTEM_CANDIDATES,
        label="Diff vs Live System",
        timeout=30,
    )
    boundary = find_candidates(
        SYSTEM_SAFETY_BOUNDARY_CANDIDATES,
        label="System File History safety boundary",
        timeout=30,
    )
    export_btn = _find_button_by_prefixes(
        bsm_app,
        EXPORT_COPY_TO_HOME_CANDIDATES,
        label="Export Copy to Home…",
        timeout=30,
    )

    forbidden_observed = _forbidden_overwrite_controls_in(sys_frame)
    dump_accessibility(evidence / "btrfs-system-file-history.txt")
    if forbidden_observed:
        raise UiFailure(
            "System File History crossed the @root read-only safety boundary by "
            f"exposing direct overwrite controls: {forbidden_observed!r}"
        )

    event(
        "btrfs-system-file-history",
        target=str(target_path),
        filename=target_path.name,
        snapshots_application=bsm_app,
        lease_badge=name(lease_badge),
        diff_button=name(diff_btn),
        safety_boundary=name(boundary),
        export_button=name(export_btn),
        forbidden_overwrite_controls=forbidden_observed,
        **menu_meta,
    )


__all__ = tuple(name for name in globals() if not name.startswith("__"))

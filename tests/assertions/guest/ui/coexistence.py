"""Manual A/B layouts through the same controls used by a human installer."""

from .core import *  # noqa: F403


def dropdown_display_text(node) -> tuple[str, ...]:
    """Read the collapsed face, never an option in an open/hidden popup."""
    if not showing(node) or has_state(node, Atspi.StateType.EXPANDED):
        return ()
    pending = [node]
    values = []
    excluded = {"list", "list box", "list item", "menu", "menu item",
                "popup menu", "window", "dialog"}
    for _ in range(100):
        if not pending:
            return tuple(values)
        item = pending.pop()
        if not showing(item):
            continue
        if role(item) in excluded:
            return ()
        if name(item):
            values.append(name(item))
        pending.extend(children(item))
    raise UiFailure("Unexpectedly large ESP dropdown accessible tree")


def accessible_identity(node):
    """Identify a remote object, not its label or local Python proxy."""
    try:
        bus, path = node.app.bus_name, node.path
        if bus and path:
            return (bus, path)
    except Exception:
        pass
    return None


def in_storage_editor(node):
    """Reject other windows and hidden/stale navigation pages."""
    storage = False
    seen = set()
    for _ in range(50):
        identity = accessible_identity(node)
        if identity is None or identity in seen:
            return False
        seen.add(identity)
        if role(node) == "grouping" and name(node) in ("Advanced Storage", "高级存储"):
            storage = showing(node)
        if role(node) == "frame":
            return storage and showing(node) and name(node) in (
                "AnduinOS Installer", "AnduinOS 安装程序",
            )
        try:
            node = node.get_parent()
        except Exception:
            return False
        if node is None:
            return False
    return False


def selected_esp_dropdown(expected_path: str):
    deadline = time.monotonic() + 30
    diagnostic = []
    while time.monotonic() < deadline:
        matches = {}
        diagnostic = []
        for item in visible_nodes():
            if role(item) != "combo box":
                continue
            displayed = dropdown_display_text(item)
            if not any(re.search(re.escape(expected_path) + r"(?=\s|\(|$)", value)
                       for value in displayed):
                continue
            identity = accessible_identity(item)
            scoped = in_storage_editor(item)
            diagnostic.append({"identity": identity, "displayed": displayed,
                               "in_storage_editor": scoped})
            if identity is not None and scoped:
                matches.setdefault(identity, item)
        if len(matches) == 1:
            return next(iter(matches.values()))
        time.sleep(0.25)
    event("esp-selector-ambiguous", expected_path=expected_path, candidates=diagnostic)
    raise UiFailure(f"Cannot identify the ESP selector reusing {expected_path}: {diagnostic!r}")


def focus_partition_creator() -> None:
    for attempt in range(80):
        if any(
            role(node) == "spin button"
            and matches(node, aliases("partition_size"))
            and in_storage_editor(node)
            and focus_within(node)
            for node in visible_nodes()
        ):
            return
        event("qmp-key", request=f"focus-partition-size-{attempt}", key="tab")
        time.sleep(0.3)
    raise UiFailure("Could not focus/scroll the partition size input")


def select_new_esp(expected_path: str) -> None:
    dropdown = selected_esp_dropdown(expected_path)
    # Existing partition rows can put this selector below the scroll viewport.
    # Follow keyboard focus until GTK scrolls the real selector into view.
    for attempt in range(80):
        if focus_within(dropdown):
            break
        event("qmp-key", request=f"focus-esp-selector-{attempt}", key="tab")
        time.sleep(0.3)
        dropdown = selected_esp_dropdown(expected_path)
    else:
        raise UiFailure("Could not focus/scroll the existing ESP dropdown")
    # GTK4/Wayland may expose widget-local (0, 0) as SCREEN coordinates.
    # The exact dropdown already owns keyboard focus; use its normal keyboard
    # interaction and verify the selected value instead of guessing pixels.
    event("qmp-key", request="open-esp-selector", key="spc")
    choices = ("Create a new ESP partition", "创建新的 ESP 分区")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        nodes = [item for item in visible_nodes() if name(item) in choices]
        if nodes:
            # The editor puts "Create a new ESP partition" first. Selection is
            # accepted only after the collapsed face confirms that exact text.
            event("qmp-key", request="choose-first-esp-option", key="home")
            time.sleep(0.3)
            event("qmp-key", request="choose-new-esp", key="ret")
            break
        time.sleep(0.25)
    else:
        raise UiFailure("New ESP option was not exposed by the dropdown")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        displayed = dropdown_display_text(dropdown)
        if any(value in choices for value in displayed) and not any(
            re.search(re.escape(expected_path) + r"(?=\s|\(|$)", value)
            for value in displayed
        ):
            event("coexistence-new-esp-selected")
            return
        time.sleep(0.25)
    raise UiFailure("ESP dropdown did not select a new independent ESP")


def select_ext4_root():
    def dropdown(timeout: float = 30.0):
        options = {"Btrfs (recommended)", "Btrfs（推荐）", "ext4 (classic)", "ext4（经典版）"}
        deadline = time.monotonic() + timeout
        diagnostic = []
        while True:
            matches = {}
            diagnostic = []
            null_identity = False
            for node in visible_nodes():
                if role(node) != "combo box":
                    continue
                displayed = dropdown_display_text(node)
                if not options.intersection(displayed):
                    continue
                identity = accessible_identity(node)
                scoped = in_storage_editor(node)
                diagnostic.append({
                    "identity": identity,
                    "displayed": displayed,
                    "in_storage_editor": scoped,
                })
                if scoped:
                    if identity is None:
                        null_identity = True
                    else:
                        matches.setdefault(identity, node)
            if not null_identity and len(matches) == 1:
                return next(iter(matches.values()))
            if time.monotonic() >= deadline:
                event("root-filesystem-selector-ambiguous", candidates=diagnostic)
                raise UiFailure(
                    f"Cannot uniquely identify the manual root filesystem selector: {diagnostic!r}"
                )
            time.sleep(0.25)
    selected = dropdown()
    for attempt in range(80):
        selected = dropdown()
        if focus_within(selected):
            break
        event("qmp-key", request=f"focus-root-filesystem-{attempt}", key="tab")
        time.sleep(0.3)
    else:
        raise UiFailure("Cannot focus the root filesystem selector")
    event("qmp-key", request="open-root-filesystem", key="spc")
    ext4_choices = ("ext4 (classic)", "ext4（经典版）")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if any(name(item) in ext4_choices for item in visible_nodes()):
            event("qmp-key", request="first-root-filesystem", key="home")
            time.sleep(0.3)
            event("qmp-key", request="choose-ext4-root", key="down")
            time.sleep(0.3)
            event("qmp-key", request="accept-ext4-root", key="ret")
            break
        time.sleep(0.25)
    else:
        raise UiFailure("ext4 root option was not exposed by the dropdown")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if any(text.startswith("ext4") for text in dropdown_display_text(selected)):
            event("coexistence-ext4-root-selected")
            return
        time.sleep(0.25)
    raise UiFailure("Root filesystem did not change to ext4")


def _click_partition_resize_button(expected_path):
    """Activate Change Size on the exact partition row, never an ext4 RE row."""
    path_token = re.compile(re.escape(expected_path) + r"(?=\s|·|$)")
    other_path = re.compile(r"/dev/vda[1-9][0-9]*")
    nodes = visible_nodes()
    row_labels = [node for node in nodes if path_token.search(name(node))]
    if not row_labels:
        raise UiFailure("Original ext4 partition is not visible in the editor")
    for label in row_labels:
        ancestor = label
        for _ in range(8):
            try:
                ancestor = ancestor.get_parent()
            except Exception:
                ancestor = None
            if ancestor is None:
                break
            subtree = list(walk(ancestor, maximum=120))
            paths_in_subtree = {
                match.group(0)
                for item in subtree
                for match in other_path.finditer(name(item))
            }
            if paths_in_subtree != {expected_path}:
                break
            buttons = [
                item
                for item in subtree
                if role(item) in {"button", "push button"}
                and showing(item)
                and matches(item, aliases("change_partition_size"))
            ]
            if len(buttons) == 1:
                if not perform_action(actionable(buttons[0]), 0):
                    raise UiFailure(f"Could not open resize dialog for {expected_path}")
                return
            if len(buttons) > 1:
                raise UiFailure(f"Multiple Change Size buttons matched {expected_path}")
    all_resize_buttons = [
        item
        for item in nodes
        if role(item) in {"button", "push button"}
        and showing(item)
        and matches(item, aliases("change_partition_size"))
    ]
    if len(all_resize_buttons) > 1:
        raise UiFailure(
            f"Multiple Change Size buttons exist and none scoped uniquely to {expected_path}"
        )
    click_button("change_partition_size")


def plan_ext4_shrink(expected_path):
    if not re.fullmatch(r"/dev/vda[1-9][0-9]*", expected_path):
        raise UiFailure("Unsafe ext4 acceptance target")
    _click_partition_resize_button(expected_path)
    # Only the modal spin button, never the partition-creation spin behind it.
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        for node in visible_nodes():
            if not matches(node, aliases("partition_size")):
                continue
            found = False
            ancestor = node
            for _ in range(30):
                if role(ancestor) in {"dialog", "alert"}:
                    found = True
                    break
                ancestor = ancestor.get_parent()
                if ancestor is None:
                    break
            if not found:
                continue
            if node.is_value() and node.set_current_value(40 * 1024):
                if int(node.get_current_value()) != 40 * 1024:
                    raise UiFailure("Resize target did not become 40 GiB")
                set_toggle("resize_backup", True)
                click_button("plan_resize")
                event("ext4-shrink-planned", path=expected_path, target_mib=40 * 1024)
                return
        time.sleep(0.25)
    raise UiFailure("ext4 shrink dialog did not expose its size control")


def configure_coexistence(config: dict[str, object], evidence: Path) -> bool:
    """Return False only after observing the occupied-ESP rejection."""
    from .installer import (
        assert_automatic_disk_layout,
        confirm_unencrypted_installation,
        wait_page,
    )

    stage = config.get("coexistence_stage")
    shrinking = config.get("storage_mode") == "coexistence-ext4-shrink"
    if stage not in ("a", "b-shared", "b-separate"):
        raise UiFailure(f"Invalid coexistence stage: {stage!r}")
    set_toggle("manual_strategy", True)
    click("next")
    wait_page("advanced_storage")
    click("edit_storage")
    if stage == "a":
        click("initialize_gpt")
        click("confirm_initialize_gpt")
    else:
        expected_esp = str(config["existing_esp_path"])
        selected_esp_dropdown(expected_esp)
        if shrinking:
            plan_ext4_shrink(str(config["resize_ext4_path"]))
        if stage == "b-separate":
            select_new_esp(expected_esp)
    # Ordinary coexistence leaves room for B. The shrink case deliberately
    # makes A 96 GiB so B cannot fit until the declared 40 GiB shrink executes.
    # Swap and optional RE are carved from the planned Root container on the
    # unified disk-layout page rather than added in Advanced Storage.
    root_mib = 96 * 1024 if shrinking and stage == "a" else 50 * 1024
    sizes = (root_mib,) if stage == "b-shared" else (1024, root_mib)
    for size in sizes:
        focus_partition_creator()
        set_numeric_value("partition_size", size)
        click_button("add_partition")
    if shrinking or str(config.get("filesystem")) == "ext4":
        select_ext4_root()
    dump_accessibility(evidence / "manual-coexistence-layout.txt")
    find("next", timeout=30, require_enabled=True)
    click("next")
    if stage != "b-shared":
        assert_automatic_disk_layout(config, evidence)
        click("next")
        confirm_unencrypted_installation(evidence)
        wait_page("user")
        event("coexistence-layout", stage=stage, root_mib=root_mib,
              new_esp_mib=1024)
        return True
    find("esp_replacement_warning", timeout=90)
    dump_accessibility(evidence / "occupied-esp-dialog.txt")
    event("coexistence-esp-conflict-dialog")
    request_dialog_focused_activation(
        "esp_replacement_warning", "esp_conflict_back", "decline-esp-replacement", timeout=30
    )
    wait_absent("esp_replacement_warning")
    wait_page("advanced_storage")
    if enabled(control("next")):
        raise UiFailure("Next remains enabled after rejecting the occupied ESP")
    if find_optional("disk_layout", 1) or find_optional("user", 1) or find_optional("progress", 1):
        raise UiFailure("Occupied ESP advanced past manual partitioning")
    dump_accessibility(evidence / "occupied-esp-blocked.txt")
    event("coexistence-esp-rejected", next_enabled=False, stage="advanced-storage")
    return False

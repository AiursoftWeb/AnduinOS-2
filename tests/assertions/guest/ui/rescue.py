"""Drive the Live-only Rescue Center with real host pointer requests."""

from .core import *  # noqa: F403


def _parent(node):
    try:
        return node.get_parent()
    except Exception:
        return None


def _ancestor_containing(node, candidate_name: str, candidate_role: str = ""):
    current = node
    for _ in range(10):
        if current is None:
            break
        descendants = tuple(walk(current, maximum=200))
        if any(
            name(item) == candidate_name
            and (not candidate_role or role(item) == candidate_role)
            for item in descendants
        ):
            return current
        current = _parent(current)
    raise UiFailure(
        f"Could not associate {candidate_name!r} with {name(node)!r}"
    )


def _named_descendant(container, candidate_name: str, candidate_role: str = ""):
    for item in walk(container, maximum=300):
        if name(item) != candidate_name:
            continue
        if candidate_role and role(item) != candidate_role:
            continue
        if showing(item) and enabled(item):
            return item
    raise UiFailure(
        f"Could not find enabled {candidate_name!r} below {name(container)!r}"
    )


def _rescue_window_origin(target) -> tuple[float, float]:
    """Locate a GTK Wayland frame or modal dialog via Shell geometry."""

    frame = target
    while frame is not None and role(frame) not in {"frame", "dialog"}:
        frame = _parent(frame)
    if frame is None:
        raise UiFailure("Rescue control has no accessible window frame")
    window = frame.get_extents(Atspi.CoordType.WINDOW)
    if window.width < 200 or window.height < 100:
        raise UiFailure("Rescue window returned invalid local dimensions")

    matches = []
    # GNOME Shell marks a Wayland window's compositor node as not SHOWING
    # outside Overview even while the GTK window itself is visibly painted.
    for item in walk(desktop()):
        if name(item) != "Wayland window" or owning_application(item) != "gnome-shell":
            continue
        rectangle = item.get_extents(Atspi.CoordType.SCREEN)
        width_extra = rectangle.width - window.width
        height_extra = rectangle.height - window.height
        # Mutter's accessible window includes its shadow.  The real GTK
        # window is centered in that rectangle (50 px larger on both axes in
        # the observed Live session); reject unrelated compositor surfaces.
        if not (0 <= width_extra <= 100 and 0 <= height_extra <= 100):
            continue
        if rectangle.x < 0 or rectangle.y < 0:
            continue
        matches.append(
            (
                rectangle.x + width_extra / 2,
                rectangle.y + height_extra / 2,
            )
        )
    if len(matches) != 1:
        raise UiFailure(
            f"Expected one matching Wayland window for {name(frame)!r}, "
            f"found {len(matches)}"
        )
    return matches[0]


def _scroll_rescue_target_into_view(target) -> None:
    """Expose an off-screen row before asking QEMU to click its coordinates."""

    frame = target
    while frame is not None and role(frame) not in {"frame", "dialog"}:
        frame = _parent(frame)
    if frame is None:
        raise UiFailure("Rescue control has no accessible window frame")

    def inside_window() -> bool:
        window = frame.get_extents(Atspi.CoordType.WINDOW)
        bounds = target.get_extents(Atspi.CoordType.WINDOW)
        return (
            bounds.width >= 2
            and bounds.height >= 2
            and bounds.x >= 0
            and bounds.y >= 0
            and bounds.x + bounds.width <= window.width
            and bounds.y + bounds.height <= window.height
        )

    for attempt in range(4):
        if inside_window():
            return
        window = frame.get_extents(Atspi.CoordType.WINDOW)
        origin_x, origin_y = _rescue_window_origin(target)
        event(
            "qmp-scroll",
            request=f"rescue-scroll-snapshots-{attempt}",
            x_px=round(origin_x + window.width / 2, 3),
            y_px=round(origin_y + window.height / 2, 3),
            steps=4,
        )
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if inside_window():
                return
            time.sleep(0.1)
    raise UiFailure(f"Rescue control {name(target)!r} remains outside its window")


def restore_offline_system(
    system_name: str,
    snapshot_title: str,
    evidence: Path,
) -> None:
    """Restore one exact snapshot using only real pointer requests."""

    select_rescue_installation(system_name)

    snapshots = find_candidates(
        ("Open Snapshots & restore page", "Snapshots & restore"),
        label="Rescue Center snapshot page",
        timeout=180,
        require_enabled=True,
    )
    _scroll_rescue_target_into_view(snapshots)
    request_node_click(
        snapshots,
        "rescue-open-snapshots",
        semantic_target="Open Snapshots & restore page",
        window_origin=_rescue_window_origin(snapshots),
    )

    snapshot = find_candidates(
        (snapshot_title,),
        label="selected Rescue Center snapshot",
        timeout=180,
        require_enabled=True,
    )
    row = _ancestor_containing(snapshot, "Restore")
    restore = _named_descendant(row, "Restore")
    request_node_click(
        restore,
        "rescue-select-snapshot",
        semantic_target=f"Restore snapshot:{snapshot_title}",
        window_origin=_rescue_window_origin(restore),
    )

    confirmation = find_candidates(
        (f"Restore {snapshot_title}?",),
        label="offline restore confirmation",
        timeout=60,
    )
    protect = find_candidates(
        ("Create a safety snapshot of the current system first",),
        label="offline restore safety snapshot",
        timeout=30,
        require_enabled=True,
    )
    if not checked(protect):
        raise UiFailure("Rescue Center safety snapshot is not enabled by default")
    event(
        "rescue-safety-snapshot",
        checked=True,
        confirmation=name(confirmation),
    )
    submit = find_candidates(
        ("Restore system",),
        label="offline restore submit button",
        timeout=30,
        require_enabled=True,
    )
    request_node_click(
        submit,
        "rescue-confirm-restore",
        semantic_target="Restore system",
        window_origin=_rescue_window_origin(submit),
    )

    complete = find_candidates(
        ("System restore complete",),
        label="offline restore completion",
        timeout=900,
    )
    dump_accessibility(evidence / "rescue-center-restored.txt")
    event(
        "rescue-offline-restore-complete",
        system=system_name,
        snapshot=snapshot_title,
        heading=name(complete),
        safety_snapshot=True,
    )


def select_rescue_installation(system_name: str) -> None:
    # Autostart may finish after an initial accessibility scan. Observe the
    # welcome page and its asynchronous close before sending rescue input.
    find_candidates(
        aliases("welcome"), label="automatic Live installer", timeout=180,
    )
    for item in visible_nodes():
        if role(item) != "frame" or name(item) != "AnduinOS Installer":
            continue
        close = _named_descendant(item, "Close", "button")
        if not perform_action(close, 0):
            raise UiFailure("Could not close the Live installer before rescue")
        break
    wait_absent("welcome", timeout=180)

    find_candidates(
        ("Find the system you want to repair",),
        label="Rescue Center installation chooser",
        timeout=180,
    )
    installation = find_candidates(
        (system_name,),
        label="detected AnduinOS installation",
        timeout=180,
        require_enabled=True,
    )
    request_node_click(
        installation,
        "rescue-select-installation",
        semantic_target=f"installation:{system_name}",
        window_origin=_rescue_window_origin(installation),
    )


def repair_offline_boot(system_name: str, expected: str, evidence: Path) -> None:
    """Repair the selected installation via real pointer input only."""
    if expected == "diagnosis":
        select_rescue_installation(system_name)
        actions = ((("Open Boot repair page", "Boot repair"), "rescue-open-boot"),)
    else:
        actions = (
            (("Rebuild AnduinOS boot",), "rescue-rebuild-boot"),
            (("Repair boot",), "rescue-confirm-boot"),
        )
    for candidates, request in actions:
        if request == "rescue-confirm-boot":
            confirmation = find_candidates(("Rebuild boot for this installation?",),
                                           label="boot repair confirmation", timeout=60)
            dialog = _ancestor_containing(confirmation, "Repair boot", "button")
            target = _named_descendant(dialog, "Repair boot", "button")
        else:
            target = find_candidates(candidates, label=request, timeout=180, require_enabled=True)
        _scroll_rescue_target_into_view(target)
        dump_accessibility(evidence / f"{request}.txt")
        request_node_click(target, request, semantic_target=name(target),
                           window_origin=_rescue_window_origin(target))
    if expected == "diagnosis":
        find_candidates(("Rebuild AnduinOS boot",), label="repairable diagnosis",
                        timeout=180, require_enabled=True)
        dump_accessibility(evidence / "rescue-boot-diagnosis.txt")
        return
    result = find_candidates(
        ("Boot repair finished", "Boot repair failed", "Boot repair needs review"),
        label="boot repair result", timeout=900,
    )
    dump_accessibility(evidence / "rescue-boot-result.txt")
    if name(result) != expected:
        raise UiFailure(f"Expected {expected!r}, got {name(result)!r}")
    if expected == "Boot repair failed":
        find_candidates(("Package bootloader payload was modified",),
                        label="untrusted package payload rejection", timeout=30)
    event("rescue-boot-result", result=name(result))


def enroll_offline_boot_mok(system_name: str, phase: str, evidence: Path) -> None:
    """Queue the selected installation's public MOK certificate via real pointer input."""
    if phase == "diagnosis":
        select_rescue_installation(system_name)
        target = find_candidates(
            ("Open Boot repair page", "Boot repair"),
            label="rescue-open-boot",
            timeout=180,
            require_enabled=True,
        )
        _scroll_rescue_target_into_view(target)
        dump_accessibility(evidence / "rescue-open-boot.txt")
        request_node_click(
            target,
            "rescue-open-boot",
            semantic_target=name(target),
            window_origin=_rescue_window_origin(target),
        )
        find_candidates(("Not enrolled",), label="missing MOK trust pill", timeout=180)
        find_candidates(
            ("Enroll boot certificate",),
            label="MOK enrollment CTA",
            timeout=60,
            require_enabled=True,
        )
        dump_accessibility(evidence / "rescue-mok-diagnosis.txt")
        return

    enroll_btn = find_candidates(
        ("Enroll boot certificate",),
        label="rescue-enroll-mok",
        timeout=60,
        require_enabled=True,
    )
    _scroll_rescue_target_into_view(enroll_btn)
    request_node_click(
        enroll_btn,
        "rescue-enroll-mok",
        semantic_target=name(enroll_btn),
        window_origin=_rescue_window_origin(enroll_btn),
    )
    confirmation = find_candidates(
        ("Enroll this system's boot certificate?",),
        label="MOK enrollment confirmation",
        timeout=60,
    )
    dialog = _ancestor_containing(confirmation, "Enroll certificate", "button")
    confirm_btn = _named_descendant(dialog, "Enroll certificate", "button")
    dump_accessibility(evidence / "rescue-mok-confirm.txt")
    request_node_click(
        confirm_btn,
        "rescue-confirm-mok",
        semantic_target=name(confirm_btn),
        window_origin=_rescue_window_origin(confirm_btn),
    )
    queued = find_candidates(
        ("Boot certificate queued for enrollment",),
        label="MOK queued dialog",
        timeout=180,
    )
    dump_accessibility(evidence / "rescue-mok-queued.txt")
    event("rescue-mok-queued", heading=name(queued))

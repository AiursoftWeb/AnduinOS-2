"""GNOME session shortcuts, branding, localization, and appearance."""

import shlex
import shutil

from .core import *  # noqa: F403
from .installer import wait_application
from .shell_common import (
    _close_arcmenu,
    _desktop_default_icon_snapshot,
    _open_arcmenu,
    _overview_nodes,
    _wait_shell_named,
    NETWORK_STATS_UUID,
    SHELL_WINDOW_ALPHA,
    SHELL_WINDOW_BETA,
)


def _focused_in(node) -> bool:
    return has_state(node, Atspi.StateType.FOCUSED) or has_state(
        node, Atspi.StateType.ACTIVE
    ) or any(
        has_state(item, Atspi.StateType.FOCUSED)
        or has_state(item, Atspi.StateType.ACTIVE)
        for item in walk(node, maximum=1000)
    )


def _fixture_focus() -> str:
    for item in visible_nodes():
        if name(item) in {SHELL_WINDOW_ALPHA, SHELL_WINDOW_BETA} and _focused_in(item):
            return name(item)
    return ""


def _wait_fixture_focus(expected: str, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        last = _fixture_focus()
        if last == expected:
            return
        time.sleep(0.1)
    raise UiFailure(f"Fixture focus is {last!r}, expected {expected!r}")


def _wait_any_fixture_focus(timeout: float = 30) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        focused = _fixture_focus()
        if focused in {SHELL_WINDOW_ALPHA, SHELL_WINDOW_BETA}:
            return focused
        time.sleep(0.1)
    raise UiFailure("Neither deterministic shortcut fixture window received focus")


def exercise_alt_tab(evidence: Path) -> None:
    dismiss_initial_setup()
    find(SHELL_WINDOW_ALPHA, timeout=60)
    find(SHELL_WINDOW_BETA, timeout=60)
    before = _wait_any_fixture_focus()
    after = SHELL_WINDOW_ALPHA if before == SHELL_WINDOW_BETA else SHELL_WINDOW_BETA
    event("shortcut-focus", shortcut="alt-tab", phase="before", window=before)
    event("qmp-key", request="shortcut-alt-tab-forward", key="alt-tab")
    _wait_fixture_focus(after)
    event("shortcut-focus", shortcut="alt-tab", phase="after", window=after)
    dump_accessibility(evidence / "alt-tab-other-window-focused.txt")
    event("qmp-key", request="shortcut-alt-tab-restore", key="alt-tab")
    _wait_fixture_focus(before)
    event("shortcut-focus", shortcut="alt-tab", phase="restored", window=before)


def _wait_overview(visible: bool, timeout: float = 30) -> list[tuple[str, str]]:
    deadline = time.monotonic() + timeout
    nodes: list[tuple[str, str]] = []
    while time.monotonic() < deadline:
        nodes = _overview_nodes()
        if bool(nodes) is visible:
            return nodes
        time.sleep(0.1)
    raise UiFailure(
        f"Overview visibility did not become {visible}; panel nodes={nodes!r}"
    )


def assert_initial_overview_hidden(evidence: Path) -> None:
    # This is deliberately an observation-only check.  In particular, do not
    # dismiss Initial Setup or send Escape/Super: either action could hide an
    # Overview that the product incorrectly opened after login.
    markers = _wait_shell_named("start_button", True, timeout=60)
    observations = 0
    overview_nodes: list[tuple[str, str]] = []
    while observations < 8:
        overview_nodes = _overview_nodes()
        if overview_nodes:
            dump_accessibility(evidence / "initial-overview-visible.txt")
            event(
                "initial-overview",
                phase="post-login",
                visible=True,
                stable_observations=observations,
                overview_nodes=overview_nodes,
                shell_ready_markers=[(role(item), name(item)) for item in markers],
            )
            raise UiFailure("GNOME Overview opened automatically after login")
        observations += 1
        time.sleep(0.25)
    dump_accessibility(evidence / "initial-desktop-accessibility.txt")
    event(
        "initial-overview",
        phase="post-login",
        visible=False,
        stable_observations=observations,
        overview_nodes=[],
        shell_ready_markers=[(role(item), name(item)) for item in markers],
    )


def exercise_super_tab(evidence: Path) -> None:
    dismiss_initial_setup()
    _wait_overview(False, timeout=10)
    event("overview", phase="before", visible=False)
    event("qmp-key", request="shortcut-super-tab-show", key="meta_l-tab")
    nodes = _wait_overview(True)
    event("overview", phase="shown", visible=True, nodes=nodes)
    dump_accessibility(evidence / "super-tab-overview-shown.txt")
    event("qmp-key", request="shortcut-super-tab-hide", key="meta_l-tab")
    _wait_overview(False)
    event("overview", phase="restored", visible=False)


def _settings_focused() -> tuple[str, str] | None:
    for item in visible_nodes():
        application = owning_application(item)
        if not any(
            token in application.casefold()
            for token in ("gnome-control-center", "settings", "设置")
        ):
            continue
        if role(item) in {"frame", "window", "dialog"} and _focused_in(item):
            return application, name(item)
    return None


def exercise_super_i(evidence: Path) -> None:
    dismiss_initial_setup()
    event("qmp-key", request="shortcut-super-i", key="meta_l-i")
    deadline = time.monotonic() + 60
    observed = None
    while time.monotonic() < deadline:
        observed = _settings_focused()
        if observed is not None:
            break
        time.sleep(0.2)
    if observed is None:
        raise UiFailure("Super+I did not open a focused GNOME Settings window")
    dump_accessibility(evidence / "super-i-settings-focused.txt")
    event(
        "shortcut-window",
        shortcut="super-i",
        application=observed[0],
        window=observed[1],
        focused=True,
    )


def exercise_settings_about_branding(evidence: Path) -> None:
    """Open GNOME Settings' real About page and identify its painted logo."""

    dismiss_initial_setup()
    environment = [
        f"--setenv={key}={value}"
        for key in (
            "HOME",
            "XDG_RUNTIME_DIR",
            "DBUS_SESSION_BUS_ADDRESS",
            "WAYLAND_DISPLAY",
            "DISPLAY",
            "NO_AT_BRIDGE",
            "XDG_CURRENT_DESKTOP",
            "XDG_SESSION_DESKTOP",
            "DESKTOP_SESSION",
            "GDMSESSION",
        )
        if (value := os.environ.get(key)) is not None
    ]
    runtime_text = os.environ.get("XDG_RUNTIME_DIR", "")
    runtime = Path(runtime_text)
    if not runtime_text or not runtime.is_dir():
        raise UiFailure("The graphical user's XDG runtime directory is unavailable")
    unit = f"anduinos-acceptance-settings-about-{os.getpid()}"
    application_log = runtime / f"{unit}.log"
    application_log.unlink(missing_ok=True)
    launched = subprocess.run(
        [
            "systemd-run",
            "--user",
            f"--unit={unit}",
            "--collect",
            "--property=Type=exec",
            f"--property=StandardOutput=append:{application_log}",
            f"--property=StandardError=append:{application_log}",
            *environment,
            "--",
            "gnome-control-center",
            "system",
            "about",
        ],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if launched.returncode != 0:
        raise UiFailure(
            "Could not launch GNOME Settings About page: " + launched.stdout
        )
    application = wait_application(
        ("gnome-control-center", "Settings", "设置"), timeout=90
    )

    expected_names = {value.casefold() for value in aliases("system_logo")}
    about_names = {value.casefold() for value in aliases("about_page")}
    os_label_names = {value.casefold() for value in aliases("operating_system")}
    deadline = time.monotonic() + 120
    logo = None
    logo_bounds = None
    operating_system = ""
    while time.monotonic() < deadline:
        settings_nodes = [
            item
            for item in visible_nodes()
            if owning_application(item) == application
            or any(
                token in owning_application(item).casefold()
                for token in ("gnome-control-center", "settings", "设置")
            )
        ]
        visible_names = [name(item) for item in settings_nodes if name(item)]
        has_about = any(value.casefold() in about_names for value in visible_names)
        has_os_label = any(
            value.casefold() in os_label_names for value in visible_names
        )
        os_names = [value for value in visible_names if "anduinos" in value.casefold()]
        named_images = [
            item
            for item in settings_nodes
            if role(item) in {"image", "icon"}
            and name(item).casefold() in expected_names
        ]
        geometric_images = []
        for item in settings_nodes:
            if role(item) not in {"image", "icon"}:
                continue
            try:
                # Mutter/Wayland deliberately withholds global window
                # positions. WINDOW coordinates remain truthful and are paired
                # with a host-side full-frame asset search.
                bounds = item.get_extents(Atspi.CoordType.WINDOW)
            except Exception:
                continue
            if (
                min(bounds.x, bounds.y) >= 0
                and bounds.width >= 100
                and bounds.height >= 20
                and bounds.width >= bounds.height * 2
            ):
                geometric_images.append((item, bounds))
        candidates = named_images
        if len(candidates) != 1 and len(geometric_images) == 1:
            candidates = [geometric_images[0][0]]
        if has_about and has_os_label and os_names:
            operating_system = max(os_names, key=len)
            if len(candidates) == 1:
                logo = candidates[0]
                logo_bounds = logo.get_extents(Atspi.CoordType.WINDOW)
            # GTK may paint GtkPicture without publishing an AT-SPI image.
            # The host must still match the actual screenshot to our asset.
            break
        time.sleep(0.25)
    if not operating_system:
        dump_accessibility(evidence / "settings-about-missing.txt")
        application_output = (
            application_log.read_text(encoding="utf-8", errors="replace")
            if application_log.exists()
            else ""
        )
        raise UiFailure(
            "GNOME Settings did not expose its About identity and system logo:\n"
            + application_output[-4000:]
        )

    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf

    assets = []
    for variant, asset in (
        ("light", Path("/usr/share/pixmaps/ubuntu-logo-text.svg")),
        ("dark", Path("/usr/share/pixmaps/ubuntu-logo-text-dark.svg")),
    ):
        if not asset.is_file():
            raise UiFailure(f"GNOME Settings About asset is missing: {asset}")
        source = asset.read_text(encoding="utf-8", errors="replace")
        markers = []
        if 'aria-label="ANDUINOS"' in source:
            markers.append("ANDUINOS")
        if 'export-batch-name="anduinos"' in source:
            markers.append("anduinos")
        if markers != ["ANDUINOS", "anduinos"]:
            raise UiFailure(f"About asset does not identify AnduinOS: {asset}")
        template = evidence / f"settings-about-{variant}-logo.png"
        if logo_bounds is not None:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                str(asset), logo_bounds.width, logo_bounds.height, True
            )
        else:
            # GtkPicture uses the SVG's intrinsic size in the tested layout.
            # These are asset dimensions, never fabricated AT-SPI coordinates.
            pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(asset))
        if not pixbuf.savev(str(template), "png", [], []):
            raise UiFailure(f"Could not render GNOME Settings About asset: {asset}")
        assets.append(
            {
                "path": str(asset),
                "sha256": hashlib.sha256(asset.read_bytes()).hexdigest(),
                "brand_markers": markers,
                "rendered_template": str(template),
                "rendered_size": [pixbuf.get_width(), pixbuf.get_height()],
            }
        )
    dump_accessibility(evidence / "settings-about-visible.txt")
    event(
        "settings-about-branding",
        application=application,
        page="about",
        operating_system=operating_system,
        logo_name=name(logo) if logo is not None else None,
        logo_role=role(logo) if logo is not None else None,
        coordinate_space="window" if logo_bounds is not None else "asset",
        bounds=(
            [logo_bounds.x, logo_bounds.y, logo_bounds.width, logo_bounds.height]
            if logo_bounds is not None
            else [0, 0, pixbuf.get_width(), pixbuf.get_height()]
        ),
        assets=assets,
    )


def exercise_localization_zh_cn(evidence: Path) -> None:
    """Observe Chinese text on Settings, DING, and ArcMenu in one real session."""

    # This leaves the real About page visible.  Its existing branding oracle
    # also proves that these labels belong to GNOME Settings rather than to a
    # synthetic test window; this check independently requires the Chinese
    # labels instead of accepting the English aliases used by the branding test.
    exercise_settings_about_branding(evidence)
    settings_names = sorted({name(item) for item in visible_nodes() if name(item)})
    # GNOME 51 names the row “操作系统名称”; older Settings uses “操作系统”.
    # Accept either exact Chinese label, never an English or substring match.
    os_labels = {"操作系统", "操作系统名称"} & set(settings_names)
    settings_required = {"关于"}
    if not settings_required <= set(settings_names) or not os_labels:
        dump_accessibility(evidence / "localization-settings-failed.txt")
        raise UiFailure(
            "GNOME Settings About is not localized to Simplified Chinese: "
            f"labels={settings_names!r}"
        )
    subprocess.run(
        ("pkill", "-f", "(^|/)gnome-control-center( |$)"),
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    time.sleep(1)

    _frame, desktop_icons = _desktop_default_icon_snapshot()
    desktop_labels = sorted(item["name"] for item in desktop_icons)
    if desktop_labels != ["主目录", "回收站"]:
        raise UiFailure(
            "DING default icons are not localized to Simplified Chinese: "
            f"{desktop_labels!r}"
        )

    menu_nodes = _open_arcmenu("localization-start-menu-open")
    try:
        menu_labels = sorted({name(item) for item in menu_nodes})
        menu_required = {"已固定", "所有应用程序"}
        if not menu_required <= set(menu_labels):
            dump_accessibility(evidence / "localization-arcmenu-failed.txt")
            raise UiFailure(
                "ArcMenu is not localized to Simplified Chinese: "
                f"missing={sorted(menu_required - set(menu_labels))!r}"
            )
    finally:
        _close_arcmenu("localization-start-menu-close")

    dump_accessibility(evidence / "localization-zh-cn.txt")
    event(
        "localization-zh-cn",
        settings_labels=sorted(settings_required | os_labels),
        desktop_labels=desktop_labels,
        arcmenu_labels=menu_labels,
    )


def observe_installed_region_zh_cn(evidence: Path) -> None:
    """Observe Simplified Chinese in the already-running GNOME Shell.

    OOBE intentionally owns the foreground on first login, so DING is not a
    valid installation-boundary oracle.  DING localization and geometry are
    exercised later by the desktop feature suites after first-boot setup.
    """

    deadline = time.monotonic() + 120
    while True:
        shell_nodes = visible_application_nodes("gnome-shell")
        markers = sorted(
            {
                (role(item), name(item))
                for item in shell_nodes
                if (role(item), name(item))
                in {("menu", "系统"), ("toggle button", "显示应用")}
            }
        )
        shell_expected = [("menu", "系统"), ("toggle button", "显示应用")]
        setup_expected = [
            ("button", "开始设置"),
            ("frame", "AnduinOS 设置"),
            ("label", "欢迎回家。"),
        ]
        setup_markers: list[tuple[str, str]] = []
        if markers == [("menu", "系统")]:
            # OOBE can cover the dock on first login, hiding Show Applications.
            # In that state, verify Chinese in the actual foreground setup window
            # instead of requiring a shell control that is not visible.
            for frame in visible_nodes():
                if (role(frame), name(frame)) != ("frame", "AnduinOS 设置"):
                    continue
                observed = {
                    (role(item), name(item))
                    for item in walk(frame)
                    if showing(item)
                }
                setup_markers = sorted(observed.intersection(set(setup_expected)))
                if setup_markers == setup_expected:
                    break
        if markers == shell_expected or (
            markers == [("menu", "系统")] and setup_markers == setup_expected
        ):
            break
        if time.monotonic() >= deadline:
            dump_accessibility(evidence / "installed-region-zh-cn-failed.txt")
            raise UiFailure(
                "GNOME Shell is not visibly localized to Simplified Chinese; "
                f"markers={markers!r}, setup_markers={setup_markers!r}"
            )
        time.sleep(0.25)
    (evidence / "installed-region-zh-cn.txt").write_text(
        "\n".join(
            f"{item_role}\t{item_name}"
            for item_role, item_name in [*markers, *setup_markers]
        )
        + "\n",
        encoding="utf-8",
    )
    event(
        "installed-region-zh-cn",
        application="gnome-shell",
        markers=[
            {"role": item_role, "name": item_name}
            for item_role, item_name in markers
        ],
        setup_markers=[
            {"role": item_role, "name": item_name}
            for item_role, item_name in setup_markers
        ],
    )


def exercise_swapcontrol_green(evidence: Path) -> None:
    """Launch Swap Control and expose its real default Dashboard to the host."""

    dismiss_initial_setup()
    environment = [
        f"--setenv={key}={value}"
        for key in (
            "HOME",
            "XDG_RUNTIME_DIR",
            "DBUS_SESSION_BUS_ADDRESS",
            "WAYLAND_DISPLAY",
            "DISPLAY",
            "NO_AT_BRIDGE",
            "XDG_CURRENT_DESKTOP",
            "XDG_SESSION_DESKTOP",
            "DESKTOP_SESSION",
            "GDMSESSION",
        )
        if (value := os.environ.get(key)) is not None
    ]
    unit = f"anduinos-acceptance-swapcontrol-{os.getpid()}"
    launched = subprocess.run(
        [
            "systemd-run",
            "--user",
            f"--unit={unit}",
            "--collect",
            "--property=Type=exec",
            *environment,
            "--",
            "swapcontrol-gtk",
        ],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if launched.returncode != 0:
        raise UiFailure("Could not launch Swap Control: " + launched.stdout)
    application = wait_application(
        ("swapcontrol-gtk", "Virtual Memory Control", "虚拟内存控制"),
        timeout=90,
    )
    authentication = "not-present"
    if find_optional("polkit", timeout=3) is not None:
        event(
            "secret-focus",
            request="swapcontrol-auth-password",
            target="password",
            method="polkit-initial-password-focus",
        )
        _request_secret_delivery(
            "password",
            "swapcontrol-auth-password",
            verify_character_count=False,
        )
        event("qmp-key", request="swapcontrol-auth-submit", key="ret")
        wait_absent("polkit", timeout=15)
        authentication = "authenticated"
    event("swapcontrol-authentication", outcome=authentication)
    marker_aliases = {
        "dashboard": {"Overview", "概览", "Dashboard", "仪表板"},
        "memory-overview": {"Memory Overview", "内存概览"},
        "swap": {"Disk Swap", "磁盘交换", "Swap", "Virtual Memory", "虚拟内存"},
        "zram": {
            "Memory Compression",
            "内存压缩",
            "ZRAM",
            "Zram",
            "Compressed Memory Segments",
            "压缩内存段",
        },
    }
    deadline = time.monotonic() + 60
    observed: dict[str, str] = {}
    frame = None
    while time.monotonic() < deadline:
        nodes = [
            item
            for item in visible_nodes()
            if owning_application(item) == application
            or "swapcontrol" in owning_application(item).casefold()
        ]
        names = {name(item) for item in nodes if name(item)}
        observed = {
            marker: sorted(names & aliases)[0]
            for marker, aliases in marker_aliases.items()
            if names & aliases
        }
        frames = [
            item
            for item in nodes
            if role(item) in {"frame", "window"}
        ]
        if set(observed) == set(marker_aliases) and len(frames) == 1:
            frame = frames[0]
            break
        time.sleep(0.25)
    if frame is None:
        dump_accessibility(evidence / "swapcontrol-dashboard-missing.txt")
        raise UiFailure(
            "Swap Control did not expose its default Dashboard: "
            f"markers={observed!r}"
        )
    bounds = frame.get_extents(Atspi.CoordType.WINDOW)
    if bounds.width < 640 or bounds.height < 400:
        raise UiFailure(
            "Swap Control returned an implausible Dashboard window: "
            f"{bounds.width}x{bounds.height}"
        )
    dump_accessibility(evidence / "swapcontrol-dashboard-visible.txt")
    event(
        "swapcontrol-dashboard",
        application=application,
        page="dashboard",
        markers=sorted(observed),
        observed_labels=observed,
        authentication=authentication,
        accessibility_focus=_focused_in(frame),
        coordinate_space="window",
        bounds=[bounds.x, bounds.y, bounds.width, bounds.height],
    )


def _extension_state(identifier: str) -> str:
    result = subprocess.run(
        ("gnome-extensions", "show", identifier),
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env={**os.environ, "LC_ALL": "C"},
    )
    if result.returncode != 0:
        raise UiFailure(f"Could not inspect extension {identifier}: {result.stdout}")
    match = re.search(r"^\s*State:\s*(\S+)", result.stdout, re.MULTILINE)
    if match is None:
        raise UiFailure(f"Extension state is absent: {result.stdout}")
    return match.group(1).upper()


def _network_stats_nodes() -> list[tuple[str, str]]:
    pattern = re.compile(r"(?:↕|↑|↓|Σ).*(?:bit|byte|[KMG]?B|/s)", re.IGNORECASE)
    return [
        (role(item), name(item))
        for item in visible_nodes()
        if owning_application(item) == "gnome-shell" and pattern.search(name(item))
    ]


def _wait_network_stats(active: bool, timeout: float = 45) -> tuple[str, list[tuple[str, str]]]:
    deadline = time.monotonic() + timeout
    last_state = ""
    nodes: list[tuple[str, str]] = []
    while time.monotonic() < deadline:
        last_state = _extension_state(NETWORK_STATS_UUID)
        nodes = _network_stats_nodes()
        active_states = {"ACTIVE", "ENABLED"}
        inactive_states = {"INITIALIZED", "INACTIVE", "DISABLED"}
        expected_states = active_states if active else inactive_states
        if last_state in expected_states and bool(nodes) is active:
            return last_state, nodes
        time.sleep(0.25)
    raise UiFailure(
        f"Network Stats active={active} was not visible; state={last_state}, nodes={nodes!r}"
    )


def exercise_super_u(evidence: Path) -> None:
    dismiss_initial_setup()
    before_state, _ = _wait_network_stats(False, timeout=15)
    event("network-stats", phase="before", state=before_state, visible=False)
    event("qmp-key", request="shortcut-super-u-show", key="meta_l-u")
    active_state, nodes = _wait_network_stats(True)
    event("network-stats", phase="shown", state=active_state, visible=True, nodes=nodes)
    dump_accessibility(evidence / "super-u-network-stats-shown.txt")
    event("qmp-key", request="shortcut-super-u-hide", key="meta_l-u")
    final_state, _ = _wait_network_stats(False)
    event("network-stats", phase="restored", state=final_state, visible=False)


def _pictures_directory() -> Path:
    result = subprocess.run(
        ("xdg-user-dir", "PICTURES"),
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    value = result.stdout.strip()
    if result.returncode != 0 or not value:
        raise UiFailure(f"Could not locate Pictures: {result.stdout!r}")
    return Path(value)


def _wait_screenshot_modes(timeout: float = 30) -> list[str]:
    expected = (
        {"selection", "选区"},
        {"screen", "屏幕"},
        {"window", "窗口"},
    )
    deadline = time.monotonic() + timeout
    last: list[str] = []
    while time.monotonic() < deadline:
        last = [
            name(item)
            for item in visible_nodes()
            if owning_application(item) == "gnome-shell"
            and role(item) == "label"
            and name(item)
        ]
        matched = [
            next((label for label in last if label.casefold() in names), "")
            for names in expected
        ]
        if all(matched):
            return matched
        time.sleep(0.1)
    raise UiFailure(
        "GNOME screenshot UI did not expose all three semantic modes; "
        f"labels={last!r}"
    )


def exercise_screenshot_shortcut(evidence: Path) -> None:
    dismiss_initial_setup()
    pictures = _pictures_directory()
    before = {str(path) for path in pictures.rglob("*.png")} if pictures.exists() else set()
    event("qmp-key", request="shortcut-screenshot-open", key="meta_l-shift-s")
    modes = _wait_screenshot_modes()
    dump_accessibility(evidence / "screenshot-ui-shown.txt")
    event(
        "screenshot-ui",
        visible=True,
        modes=modes,
        completion="focused-default-action",
    )
    event("qmp-key", request="shortcut-screenshot-capture", key="ret")
    deadline = time.monotonic() + 45
    created: list[Path] = []
    while time.monotonic() < deadline:
        current = list(pictures.rglob("*.png")) if pictures.exists() else []
        created = [path for path in current if str(path) not in before]
        if len(created) == 1 and created[0].stat().st_size > 1024:
            if created[0].read_bytes()[:8] == b"\x89PNG\r\n\x1a\n":
                break
        time.sleep(0.25)
    else:
        raise UiFailure(f"Screenshot shortcut created no unique valid PNG: {created!r}")
    result = {
        "path": str(created[0]),
        "size": created[0].stat().st_size,
        "png_signature": True,
    }
    (evidence / "screenshot-result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    event("screenshot-created", **result)


FIRST_PARTY_GUI_APPS: tuple[tuple[str, str, bool], ...] = (
    ("control-panel", "anduinos-control-panel", True),
    ("control-panel-startup-boot", "anduinos-control-panel --topic system.startup-boot", True),
    ("control-panel-wireless-region", "anduinos-control-panel --topic network.wireless-region", True),
    ("appearance", "anduinos-appearance", True),
    ("about", "aosver", True),
    ("oobe", "anduinos-oobe", True),
    ("driver-center", "anduinos-driver-center", True),
    ("offline-updater", "anduinos-offline-updater", True),
    ("snapshots-manager", "anduinos-btrfs-snapshots-manager", True),
    ("ufwall-gtk", "ufwall-gtk", True),
    ("yubikey-manager", "anduinos-yubikey-manager", True),
    ("torrent-client", "anduinos-torrent-client", False),
    ("app-center", "anduinos-app-center", False),
)

_FIRST_PARTY_GUI_FATAL_RE = re.compile(
    r"Traceback \(most recent call last\):|"
    r"panicked at|"
    r"Theme parsing error|"
    r"(?:Gtk|Gdk|GLib|GLib-GObject|Adwaita)-CRITICAL"
)


def _same_process_group(candidate_pid: int, pgid: int) -> bool:
    if candidate_pid <= 0:
        return False
    if candidate_pid == pgid:
        return True
    try:
        return os.getpgid(candidate_pid) == pgid
    except OSError:
        return False


def _find_process_windows(pgid: int) -> list[tuple[str, str, list[int]]]:
    """Locate visible top-level AT-SPI windows belonging to ``pgid``."""

    found: list[tuple[str, str, list[int]]] = []
    for app_node in children(desktop()):
        try:
            app_pid = app_node.get_process_id()
        except Exception:
            continue
        if not _same_process_group(app_pid, pgid):
            continue
        app_name = name(app_node)
        for item in walk(app_node, maximum=2000):
            if role(item) not in {"frame", "window"} or not showing(item):
                continue
            try:
                bounds = item.get_extents(Atspi.CoordType.WINDOW)
            except Exception:
                continue
            if bounds.width >= 300 and bounds.height >= 200:
                found.append((
                    app_name,
                    name(item),
                    [bounds.x, bounds.y, bounds.width, bounds.height],
                ))
    return found


def _find_process_window(
    pgid: int,
    *,
    expect_modal_subwindow: bool = False,
) -> tuple[str, str, list[int]] | None:
    """Locate the target visible top-level AT-SPI window for ``pgid``."""

    windows = _find_process_windows(pgid)
    if not windows:
        return None
    if expect_modal_subwindow:
        if len(windows) < 2:
            return None
        for entry in windows:
            lowered = entry[1].lower()
            if "control panel" not in lowered and "控制面板" not in entry[1]:
                return entry
        return windows[-1]
    return windows[0]


def _terminate_process_group(process: subprocess.Popen[object], pgid: int) -> None:
    """Stop the launched GUI app cleanly and wait for its AT-SPI node to exit."""

    if process.poll() is None:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if _find_process_window(pgid) is None:
            return
        time.sleep(0.1)


def _first_party_gui_fatal_lines(output: str) -> list[str]:
    return [
        line.strip()
        for line in output.splitlines()
        if _FIRST_PARTY_GUI_FATAL_RE.search(line)
    ]


def _visible_process_labels(pgid: int) -> set[str]:
    """Collect visible accessible labels owned by process group ``pgid``."""

    labels: set[str] = set()
    for app_node in children(desktop()):
        try:
            app_pid = app_node.get_process_id()
        except Exception:
            continue
        if not _same_process_group(app_pid, pgid):
            continue
        for item in walk(app_node, maximum=2500):
            if showing(item):
                text = name(item)
                if text:
                    labels.add(text)
    return labels


def _driver_center_software_rendering_warnings_in_vm(pgid: int) -> list[str]:
    """Return any false-positive llvmpipe warning labels shown inside a VM."""

    import gettext

    virt = subprocess.run(
        ["systemd-detect-virt"],
        capture_output=True,
        text=True,
        check=False,
    )
    if virt.returncode != 0:
        return []
    translate = gettext.translation(
        "anduinos-driver-center", "/usr/share/locale", fallback=True
    ).gettext
    scanning_labels = {
        "Scanning for drivers",
        translate("Scanning for drivers"),
    }
    deadline = time.monotonic() + 12.0
    labels = _visible_process_labels(pgid)
    while time.monotonic() < deadline and (labels & scanning_labels):
        time.sleep(0.4)
        labels = _visible_process_labels(pgid)
    forbidden = {
        "Software rendering",
        "Graphics acceleration unavailable",
        translate("Software rendering"),
        translate("Graphics acceleration unavailable"),
    }
    return sorted(labels & forbidden)


def exercise_first_party_gui_smoke(evidence: Path) -> None:
    """Launch each installed AnduinOS first-party GUI app on real Wayland."""

    dismiss_initial_setup()
    verified: list[str] = []
    skipped: list[str] = []
    failures: list[str] = []
    for app_id, command, required in FIRST_PARTY_GUI_APPS:
        argv_parts = shlex.split(command)
        executable = shutil.which(argv_parts[0]) if argv_parts else None
        if executable is None:
            if required:
                failures.append(f"{app_id}: required command {command!r} is not installed")
                event(
                    "first-party-gui-app",
                    app=app_id,
                    command=command,
                    status="failed",
                    reason="not-installed",
                )
            else:
                skipped.append(app_id)
                event(
                    "first-party-gui-app",
                    app=app_id,
                    command=command,
                    status="skipped-not-installed",
                )
            continue

        expect_modal = app_id in {
            "control-panel-startup-boot",
            "control-panel-wireless-region",
        }
        log_path = evidence / f"first-party-gui-{app_id}.log"
        started = time.monotonic()
        with log_path.open("w+", encoding="utf-8") as log_file:
            process = subprocess.Popen(
                [executable, *argv_parts[1:]],
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            pgid = process.pid
            try:
                window: tuple[str, str, list[int]] | None = None
                deadline = time.monotonic() + 45.0
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        break
                    window = _find_process_window(
                        pgid, expect_modal_subwindow=expect_modal
                    )
                    if window is not None:
                        break
                    time.sleep(0.2)
                elapsed = time.monotonic() - started
                exit_before_settle = process.poll()
                if exit_before_settle is not None:
                    log_file.flush()
                    log_text = log_path.read_text(encoding="utf-8", errors="replace")
                    failures.append(
                        f"{app_id}: exited prematurely with code {exit_before_settle}: "
                        f"{log_text.strip()[-400:]}"
                    )
                    event(
                        "first-party-gui-app",
                        app=app_id,
                        command=command,
                        status="failed",
                        reason=f"exited-{exit_before_settle}",
                    )
                    continue
                if window is None:
                    dump_accessibility(evidence / f"first-party-gui-{app_id}-missing.txt")
                    log_file.flush()
                    log_text = log_path.read_text(encoding="utf-8", errors="replace")
                    failures.append(
                        f"{app_id}: no visible Wayland window mapped within 45s: "
                        f"{log_text.strip()[-400:]}"
                    )
                    event(
                        "first-party-gui-app",
                        app=app_id,
                        command=command,
                        status="failed",
                        reason="window-timeout",
                    )
                    continue

                time.sleep(1.0)
                exit_after_settle = process.poll()
                polkit_prompt = find_optional("polkit", timeout=0.0) is not None
                log_file.flush()
                log_text = log_path.read_text(encoding="utf-8", errors="replace")
                fatal_lines = _first_party_gui_fatal_lines(log_text)
                if exit_after_settle is not None:
                    failures.append(
                        f"{app_id}: crashed during settle with code {exit_after_settle}: "
                        f"{log_text.strip()[-400:]}"
                    )
                    event(
                        "first-party-gui-app",
                        app=app_id,
                        command=command,
                        status="failed",
                        reason=f"crashed-{exit_after_settle}",
                    )
                    continue
                if polkit_prompt:
                    failures.append(f"{app_id}: triggered an unexpected Polkit prompt on launch")
                    event(
                        "first-party-gui-app",
                        app=app_id,
                        command=command,
                        status="failed",
                        reason="unexpected-polkit",
                    )
                    continue
                if fatal_lines:
                    failures.append(
                        f"{app_id}: emitted fatal stderr diagnostics: {fatal_lines[:5]!r}"
                    )
                    event(
                        "first-party-gui-app",
                        app=app_id,
                        command=command,
                        status="failed",
                        reason="fatal-stderr",
                        fatal_lines=fatal_lines[:5],
                    )
                    continue

                extra_fields: dict[str, object] = {}
                if app_id == "driver-center":
                    sw_warnings = _driver_center_software_rendering_warnings_in_vm(pgid)
                    if sw_warnings:
                        dump_accessibility(evidence / "first-party-gui-driver-center-sw-warn.txt")
                        failures.append(
                            "driver-center: showed unexpected llvmpipe software rendering "
                            f"warning inside a virtual machine: {sw_warnings!r}"
                        )
                        event(
                            "first-party-gui-app",
                            app=app_id,
                            command=command,
                            status="failed",
                            reason="unexpected-software-rendering-warning-in-vm",
                            warnings=sw_warnings,
                        )
                        continue
                    extra_fields["software_rendering_warning_absent"] = True

                atspi_app, window_title, bounds = window
                verified.append(app_id)
                event(
                    "first-party-gui-app",
                    app=app_id,
                    command=command,
                    status="passed",
                    application=atspi_app,
                    window_title=window_title,
                    bounds=bounds,
                    startup_seconds=round(elapsed, 3),
                    **extra_fields,
                )
            finally:
                _terminate_process_group(process, pgid)

    event(
        "first-party-gui-smoke",
        verified_apps=verified,
        skipped_apps=skipped,
        failed_count=len(failures),
    )
    if failures:
        raise UiFailure(
            "First-party AnduinOS GUI smoke failed:\n- " + "\n- ".join(failures)
        )


_APPEARANCE_SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("theme", ("Theme & Wallpaper", "主题与壁纸")),
    ("layout", ("Desktop Layout", "桌面布局")),
    ("taskbar", ("Taskbar", "任务栏")),
    ("desktop", ("Desktop & Windows", "窗口与桌面")),
    ("advanced", ("Backup & Advanced", "备份与高级")),
)
_APPEARANCE_ACCENT_LABELS: dict[str, tuple[str, ...]] = {
    "blue": ("Blue", "蓝色"),
    "teal": ("Teal", "青色"),
    "green": ("Green", "绿色"),
}


def _node_description(node) -> str:
    try:
        return (node.get_description() or "").strip()
    except Exception:
        return ""


def _find_process_app_root(pgid: int):
    for app_node in children(desktop()):
        try:
            app_pid = app_node.get_process_id()
        except Exception:
            continue
        if _same_process_group(app_pid, pgid):
            return app_node
    return None


def _node_matches_candidates(
    node,
    expected: set[str],
    *,
    check_description: bool = False,
    include_descendants: bool = False,
) -> bool:
    values = [name(node).casefold()]
    if check_description:
        values.append(_node_description(node).casefold())
    if include_descendants:
        for child in walk(node, maximum=60):
            child_name = name(child).casefold()
            if child_name:
                values.append(child_name)
    return any(value in expected for value in values if value)


def _find_in_process_app(
    pgid: int,
    candidates: tuple[str, ...],
    *,
    roles: set[str] | None = None,
    check_description: bool = False,
    include_descendants: bool = False,
    require_enabled: bool = False,
    timeout: float = 15.0,
):
    expected = {item.casefold() for item in candidates}
    deadline = time.monotonic() + timeout
    last_visible: list[str] = []
    while time.monotonic() < deadline:
        root = _find_process_app_root(pgid)
        if root is not None:
            nodes = [item for item in walk(root, maximum=4000) if showing(item)]
            last_visible = [
                f"{role(item)}:{name(item) or _node_description(item)}"
                for item in nodes
                if name(item) or _node_description(item)
            ][-60:]
            for item in nodes:
                if roles is not None and role(item) not in roles:
                    continue
                if require_enabled and not enabled(item):
                    continue
                if _node_matches_candidates(
                    item,
                    expected,
                    check_description=check_description,
                    include_descendants=include_descendants,
                ):
                    return item
        time.sleep(0.15)
    raise UiFailure(
        f"Timed out waiting for Appearance control {candidates!r} "
        f"(roles={sorted(roles) if roles else 'any'}); visible={last_visible!r}"
    )


def _activate_appearance_node(node, label: str) -> str:
    if role(node) == "list item":
        try:
            parent = node.get_parent()
            index = node.get_index_in_parent()
            if parent is not None and index >= 0 and parent.is_selection():
                if parent.select_child(index):
                    time.sleep(0.35)
                    return "select_child"
        except Exception:
            pass
    activated = perform_named_activation(node)
    if activated is not None:
        time.sleep(0.35)
        return activated
    target = actionable(node)
    activated = perform_named_activation(target)
    if activated is not None:
        time.sleep(0.35)
        return activated
    if perform_action(target, 0):
        time.sleep(0.35)
        return "action-0"
    raise UiFailure(f"Could not activate Appearance control {label!r}")


def _activate_switch_row(node, label: str) -> str:
    # AdwSwitchRow exposes both its outer row and an inner leaf GtkSwitch with
    # role "switch"; the inner leaf owns the AT-SPI toggle action (see
    # toggle_secure_shell in accounts.py).
    descendants = list(walk(node, maximum=100))[1:]
    leaves = [
        item
        for item in descendants
        if role(item) in {"switch", "toggle button", "check box"}
        and showing(item)
        and not any(
            role(child) in {"switch", "toggle button", "check box"}
            for child in list(walk(item, maximum=60))[1:]
        )
    ]
    for candidate in leaves:
        target = actionable(candidate)
        activated = perform_named_activation(target)
        if activated is not None:
            time.sleep(0.35)
            return f"leaf-{activated}"
        if perform_action(target, 0):
            time.sleep(0.35)
            return "leaf-action-0"
    return _activate_appearance_node(node, label)


def _gsettings_read(schema: str, key: str) -> str:
    result = subprocess.run(
        ("gsettings", "get", schema, key),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    return result.stdout.strip()


def _gsettings_write(schema: str, key: str, value: str) -> None:
    if not value:
        return
    subprocess.run(
        ("gsettings", "set", schema, key, value),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def _dconf_read_raw(path: str) -> str:
    result = subprocess.run(
        ("dconf", "read", path),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    return result.stdout.strip()


def _dconf_restore_raw(path: str, raw: str) -> None:
    if raw:
        subprocess.run(
            ("dconf", "write", path, raw),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        subprocess.run(
            ("dconf", "reset", path),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


def _panel_size_heights(raw: str) -> set[int]:
    return {int(match) for match in re.findall(r":\s*(\d+)", raw)}


def _wait_for_condition(predicate, *, timeout: float, message: str):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(0.15)
    raise UiFailure(f"{message} (last={last!r})")


def exercise_appearance_settings_controls(evidence: Path) -> None:
    """Exercise AnduinOS Appearance 5-section interactive controls on real Wayland."""

    dismiss_initial_setup()
    executable = shutil.which("anduinos-appearance")
    if executable is None:
        raise UiFailure("anduinos-appearance executable is not installed")

    dtp_panel_sizes_key = "/org/gnome/shell/extensions/dash-to-panel/panel-sizes"
    dtp_positions_key = "/org/gnome/shell/extensions/dash-to-panel/panel-element-positions"
    arc_layout_key = "/org/gnome/shell/extensions/arcmenu/menu-layout"
    arc_height_key = "/org/gnome/shell/extensions/arcmenu/menu-height"
    arc_loc_key = "/org/gnome/shell/extensions/arcmenu/force-menu-location"
    arc_icon_key = "/org/gnome/shell/extensions/arcmenu/menu-button-icon-size"

    saved_gsettings = {
        ("org.gnome.desktop.interface", "accent-color"): _gsettings_read(
            "org.gnome.desktop.interface", "accent-color"
        ),
        ("org.gnome.desktop.interface", "gtk-theme"): _gsettings_read(
            "org.gnome.desktop.interface", "gtk-theme"
        ),
        ("org.gnome.desktop.interface", "icon-theme"): _gsettings_read(
            "org.gnome.desktop.interface", "icon-theme"
        ),
        ("org.gnome.desktop.wm.preferences", "button-layout"): _gsettings_read(
            "org.gnome.desktop.wm.preferences", "button-layout"
        ),
        ("org.gnome.mutter", "center-new-windows"): _gsettings_read(
            "org.gnome.mutter", "center-new-windows"
        ),
    }
    saved_dconf = {
        key: _dconf_read_raw(key)
        for key in (
            dtp_panel_sizes_key,
            dtp_positions_key,
            arc_layout_key,
            arc_height_key,
            arc_loc_key,
            arc_icon_key,
        )
    }

    log_path = evidence / "appearance-settings-controls.log"
    with log_path.open("w+", encoding="utf-8") as log_file:
        process = subprocess.Popen(
            [executable],
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        pgid = process.pid
        try:
            window = None
            deadline = time.monotonic() + 45.0
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    break
                window = _find_process_window(pgid)
                if window is not None:
                    break
                time.sleep(0.2)
            if process.poll() is not None or window is None:
                dump_accessibility(evidence / "appearance-controls-launch-failed.txt")
                log_file.flush()
                raise UiFailure(
                    "anduinos-appearance did not map a visible Wayland window: "
                    + log_path.read_text(encoding="utf-8", errors="replace")[-600:]
                )

            # 1. Verify all 5 sidebar sections are visible.
            verified_sections: list[str] = []
            for section_key, labels in _APPEARANCE_SECTIONS:
                _find_in_process_app(
                    pgid,
                    labels,
                    roles={"list item"},
                    include_descendants=True,
                    timeout=15.0,
                )
                verified_sections.append(section_key)

            # 2. Theme & Wallpaper: 9-color Accent Color live sync + restore.
            initial_accent = saved_gsettings[
                ("org.gnome.desktop.interface", "accent-color")
            ].strip("'")
            target_accent = "green" if initial_accent != "green" else "teal"
            target_dot = _find_in_process_app(
                pgid,
                _APPEARANCE_ACCENT_LABELS[target_accent],
                roles={"toggle button"},
                check_description=True,
                require_enabled=True,
                timeout=15.0,
            )
            _activate_appearance_node(target_dot, f"accent-{target_accent}")
            _wait_for_condition(
                lambda: _gsettings_read("org.gnome.desktop.interface", "accent-color")
                == f"'{target_accent}'",
                timeout=10.0,
                message=f"accent-color did not update to {target_accent!r}",
            )
            initial_gtk = saved_gsettings[
                ("org.gnome.desktop.interface", "gtk-theme")
            ].strip("'")
            if initial_gtk.startswith("Fluent"):
                _wait_for_condition(
                    lambda: f"-{target_accent}"
                    in _gsettings_read("org.gnome.desktop.interface", "gtk-theme"),
                    timeout=10.0,
                    message=f"Fluent gtk-theme did not sync with accent {target_accent!r}",
                )
            restore_accent = initial_accent if initial_accent in _APPEARANCE_ACCENT_LABELS else "blue"
            restore_dot = _find_in_process_app(
                pgid,
                _APPEARANCE_ACCENT_LABELS[restore_accent],
                roles={"toggle button"},
                check_description=True,
                require_enabled=True,
                timeout=15.0,
            )
            _activate_appearance_node(restore_dot, f"accent-{restore_accent}")
            _wait_for_condition(
                lambda: _gsettings_read("org.gnome.desktop.interface", "accent-color")
                == f"'{restore_accent}'",
                timeout=10.0,
                message=f"accent-color did not restore to {restore_accent!r}",
            )

            # 3. Taskbar Size (Compact=38px) preserved across Desktop Layout switch.
            taskbar_row = _find_in_process_app(
                pgid,
                dict(_APPEARANCE_SECTIONS)["taskbar"],
                roles={"list item"},
                include_descendants=True,
            )
            _activate_appearance_node(taskbar_row, "section-taskbar")
            compact_btn = _find_in_process_app(
                pgid,
                ("Compact", "紧凑"),
                roles={"toggle button"},
                include_descendants=True,
                require_enabled=True,
            )
            _activate_appearance_node(compact_btn, "taskbar-compact")
            _wait_for_condition(
                lambda: 38 in _panel_size_heights(_dconf_read_raw(dtp_panel_sizes_key)),
                timeout=10.0,
                message="Taskbar Compact preset did not write 38px panel size",
            )

            layout_row = _find_in_process_app(
                pgid,
                dict(_APPEARANCE_SECTIONS)["layout"],
                roles={"list item"},
                include_descendants=True,
            )
            _activate_appearance_node(layout_row, "section-layout")
            separated_card = _find_in_process_app(
                pgid,
                ("Separated", "分离"),
                roles={"button"},
                include_descendants=True,
                require_enabled=True,
            )
            _activate_appearance_node(separated_card, "layout-separated")
            _wait_for_condition(
                lambda: "centerMonitor" in _dconf_read_raw(dtp_positions_key),
                timeout=10.0,
                message="Separated layout did not update panel-element-positions",
            )
            if 38 not in _panel_size_heights(_dconf_read_raw(dtp_panel_sizes_key)):
                raise UiFailure(
                    "Switching to Separated layout clobbered Compact (38px) taskbar size: "
                    + _dconf_read_raw(dtp_panel_sizes_key)
                )

            classic_card = _find_in_process_app(
                pgid,
                ("Classic", "经典"),
                roles={"button"},
                include_descendants=True,
                require_enabled=True,
            )
            _activate_appearance_node(classic_card, "layout-classic")
            _wait_for_condition(
                lambda: "centerMonitor" not in _dconf_read_raw(dtp_positions_key),
                timeout=10.0,
                message="Classic layout did not restore panel-element-positions",
            )
            if 38 not in _panel_size_heights(_dconf_read_raw(dtp_panel_sizes_key)):
                raise UiFailure(
                    "Switching back to Classic layout clobbered Compact (38px) taskbar size: "
                    + _dconf_read_raw(dtp_panel_sizes_key)
                )

            taskbar_row = _find_in_process_app(
                pgid,
                dict(_APPEARANCE_SECTIONS)["taskbar"],
                roles={"list item"},
                include_descendants=True,
            )
            _activate_appearance_node(taskbar_row, "section-taskbar-restore")
            standard_btn = _find_in_process_app(
                pgid,
                ("Standard", "标准"),
                roles={"toggle button"},
                include_descendants=True,
                require_enabled=True,
            )
            _activate_appearance_node(standard_btn, "taskbar-standard")
            _wait_for_condition(
                lambda: 48 in _panel_size_heights(_dconf_read_raw(dtp_panel_sizes_key)),
                timeout=10.0,
                message="Taskbar Standard preset did not restore 48px panel size",
            )

            # 4. Desktop & Windows: DING controls sensitive + Window Buttons + Center New Windows.
            desktop_row = _find_in_process_app(
                pgid,
                dict(_APPEARANCE_SECTIONS)["desktop"],
                roles={"list item"},
                include_descendants=True,
            )
            _activate_appearance_node(desktop_row, "section-desktop")
            _find_in_process_app(
                pgid,
                ("Show Home Folder", "显示主目录"),
                roles={"list item", "switch"},
                include_descendants=True,
                require_enabled=True,
            )
            _find_in_process_app(
                pgid,
                ("Icon Size", "图标大小"),
                roles={"list item"},
                include_descendants=True,
                require_enabled=True,
            )
            left_btn = _find_in_process_app(
                pgid,
                ("Left Side", "左侧"),
                roles={"toggle button"},
                include_descendants=True,
                require_enabled=True,
            )
            _activate_appearance_node(left_btn, "window-buttons-left")
            _wait_for_condition(
                lambda: _gsettings_read("org.gnome.desktop.wm.preferences", "button-layout")
                == "'close,minimize,maximize:'",
                timeout=10.0,
                message="Window buttons Left Side did not update button-layout",
            )
            right_btn = _find_in_process_app(
                pgid,
                ("Right Side", "右侧"),
                roles={"toggle button"},
                include_descendants=True,
                require_enabled=True,
            )
            _activate_appearance_node(right_btn, "window-buttons-right")
            _wait_for_condition(
                lambda: _gsettings_read("org.gnome.desktop.wm.preferences", "button-layout")
                == "':minimize,maximize,close'",
                timeout=10.0,
                message="Window buttons Right Side did not restore button-layout",
            )

            initial_center = saved_gsettings[("org.gnome.mutter", "center-new-windows")]
            expected_flipped = "false" if initial_center == "true" else "true"
            center_row = _find_in_process_app(
                pgid,
                ("Center New Windows", "新窗口居中打开"),
                roles={"list item", "switch"},
                include_descendants=True,
                require_enabled=True,
            )
            _activate_switch_row(center_row, "center-new-windows-toggle")
            _wait_for_condition(
                lambda: _gsettings_read("org.gnome.mutter", "center-new-windows")
                == expected_flipped,
                timeout=10.0,
                message="Center New Windows switch did not toggle org.gnome.mutter",
            )
            center_row = _find_in_process_app(
                pgid,
                ("Center New Windows", "新窗口居中打开"),
                roles={"list item", "switch"},
                include_descendants=True,
                require_enabled=True,
            )
            _activate_switch_row(center_row, "center-new-windows-restore")
            _wait_for_condition(
                lambda: _gsettings_read("org.gnome.mutter", "center-new-windows")
                == initial_center,
                timeout=10.0,
                message="Center New Windows switch did not restore org.gnome.mutter",
            )

            # 5. Backup & Advanced section renders cleanly.
            advanced_row = _find_in_process_app(
                pgid,
                dict(_APPEARANCE_SECTIONS)["advanced"],
                roles={"list item"},
                include_descendants=True,
            )
            _activate_appearance_node(advanced_row, "section-advanced")
            _find_in_process_app(
                pgid,
                ("Export GNOME settings", "导出 GNOME 设置"),
                roles={"list item", "label"},
                include_descendants=True,
            )
            _find_in_process_app(
                pgid,
                ("Reset desktop settings", "重置桌面设置"),
                roles={"list item", "label"},
                include_descendants=True,
            )

            if process.poll() is not None:
                raise UiFailure(
                    f"anduinos-appearance exited unexpectedly with code {process.returncode}"
                )
            if find_optional("polkit", timeout=0.0) is not None:
                raise UiFailure("anduinos-appearance triggered an unexpected Polkit prompt")
            log_file.flush()
            fatal_lines = _first_party_gui_fatal_lines(
                log_path.read_text(encoding="utf-8", errors="replace")
            )
            if fatal_lines:
                raise UiFailure(
                    f"anduinos-appearance emitted fatal stderr diagnostics: {fatal_lines[:5]!r}"
                )

            event(
                "appearance-settings-controls",
                sections_verified=verified_sections,
                accent_tested=target_accent,
                accent_restored=restore_accent,
                compact_size_preserved_across_layout=True,
                window_buttons_toggled=True,
                center_new_windows_toggled=True,
                ding_controls_sensitive=True,
                fatal_stderr_count=0,
            )
        finally:
            _terminate_process_group(process, pgid)
            for (schema, key), val in saved_gsettings.items():
                _gsettings_write(schema, key, val)
            for path, raw in saved_dconf.items():
                _dconf_restore_raw(path, raw)


__all__ = tuple(name for name in globals() if not name.startswith("__"))

"""Desktop session, shortcut, localization, and file evidence oracles."""

import hashlib
import re

from framework.errors import TestFailure
from .catalog import _CPU_Z_MEMBER
from .events import _all_event_objects, _one_event


def _locale_fallback_script() -> str:
    """Probe installed applications' gettext initialization without opening UI."""
    return r"""
set -eu
probe_locale=$(mktemp -d)
trap 'rm -r -- "$probe_locale"' EXIT
localedef --no-archive -i hr_HR -f UTF-8 "$probe_locale/hr_HR.utf8"
export LOCPATH="$probe_locale"
python3 -c 'import locale; locale.setlocale(locale.LC_ALL, "hr_HR.UTF-8")'
failed=0
for app in ufwall-gtk swapcontrol-gtk anduinos-yubikey-manager \
    anduinos-btrfs-snapshots-manager anduinos-control-panel \
    aosver anduinos-license; do
    status=0
    output=$(env LC_ALL=hr_HR.UTF-8 LANG=hr_HR.UTF-8 LANGUAGE=hr \
        timeout --kill-after=2s 10s "$app" --help 2>&1) || status=$?
    printf 'locale-fallback-app=%s status=%s\n%s\n' "$app" "$status" "$output"
    if [ "$status" -ne 0 ] || [ -z "$output" ] || \
        printf '%s\n' "$output" | grep -Eq 'panicked at|Traceback \(most recent call last\)'; then
        failed=1
    fi
done
test "$failed" -eq 0
printf 'locale-fallback=passed\n'
"""


def _validate_alt_tab_events(output: str) -> None:
    events = _all_event_objects(output)
    before, before_event = _one_event(
        events,
        context="Alt+Tab",
        event="shortcut-focus",
        shortcut="alt-tab",
        phase="before",
    )
    forward, _ = _one_event(
        events,
        context="Alt+Tab",
        event="qmp-key",
        request="shortcut-alt-tab-forward",
        key="alt-tab",
    )
    after, after_event = _one_event(
        events,
        context="Alt+Tab",
        event="shortcut-focus",
        shortcut="alt-tab",
        phase="after",
    )
    restore_key, _ = _one_event(
        events,
        context="Alt+Tab",
        event="qmp-key",
        request="shortcut-alt-tab-restore",
        key="alt-tab",
    )
    restored, restored_event = _one_event(
        events,
        context="Alt+Tab",
        event="shortcut-focus",
        shortcut="alt-tab",
        phase="restored",
    )
    fixtures = {
        "AnduinOS Shortcut Window Alpha",
        "AnduinOS Shortcut Window Beta",
    }
    first = before_event.get("window")
    second = after_event.get("window")
    final = restored_event.get("window")
    if {first, second} != fixtures or first == second or final != first:
        raise TestFailure(
            "Alt+Tab did not switch between both fixed fixture windows and restore focus"
        )
    if not before < forward < after < restore_key < restored:
        raise TestFailure("Alt+Tab focus transitions are out of order")


def _validate_super_tab_events(output: str) -> None:
    events = _all_event_objects(output)
    before, _ = _one_event(
        events, context="Super+Tab", event="overview", phase="before", visible=False
    )
    show_key, _ = _one_event(
        events,
        context="Super+Tab",
        event="qmp-key",
        request="shortcut-super-tab-show",
        key="meta_l-tab",
    )
    shown, shown_event = _one_event(
        events, context="Super+Tab", event="overview", phase="shown", visible=True
    )
    nodes = shown_event.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        raise TestFailure("Super+Tab did not expose the semantic Overview panel")
    hide_key, _ = _one_event(
        events,
        context="Super+Tab",
        event="qmp-key",
        request="shortcut-super-tab-hide",
        key="meta_l-tab",
    )
    restored, _ = _one_event(
        events,
        context="Super+Tab",
        event="overview",
        phase="restored",
        visible=False,
    )
    if not before < show_key < shown < hide_key < restored:
        raise TestFailure("Super+Tab Overview transitions are out of order")


def _validate_initial_overview_events(output: str) -> None:
    events = _all_event_objects(output)
    _, value = _one_event(
        events,
        context="Initial Overview",
        event="initial-overview",
        phase="post-login",
    )
    if value.get("visible") is not False or value.get("overview_nodes") != []:
        raise TestFailure("GNOME Overview was visible automatically after login")
    markers = value.get("shell_ready_markers")
    if not isinstance(markers, list) or not markers:
        raise TestFailure(
            "Initial Overview absence was observed before GNOME Shell became accessible"
        )
    stable = value.get("stable_observations")
    if not isinstance(stable, int) or isinstance(stable, bool) or stable < 8:
        raise TestFailure(
            "Initial Overview absence was not stable for eight observations"
        )


def _validate_super_i_events(output: str) -> None:
    events = _all_event_objects(output)
    key, _ = _one_event(
        events,
        context="Super+I",
        event="qmp-key",
        request="shortcut-super-i",
        key="meta_l-i",
    )
    opened, value = _one_event(
        events,
        context="Super+I",
        event="shortcut-window",
        shortcut="super-i",
        focused=True,
    )
    application = value.get("application")
    if not isinstance(application, str) or not any(
        token in application.casefold()
        for token in ("gnome-control-center", "settings", "设置")
    ):
        raise TestFailure("Super+I focused an unrelated application")
    if not key < opened:
        raise TestFailure("Super+I reported Settings before the physical shortcut")


def _validate_settings_about_events(output: str) -> dict[str, object]:
    events = _all_event_objects(output)
    _, value = _one_event(
        events,
        context="GNOME Settings About branding",
        event="settings-about-branding",
    )
    application = value.get("application")
    operating_system = value.get("operating_system")
    bounds = value.get("bounds")
    assets = value.get("assets")
    if not isinstance(application, str) or not any(
        token in application.casefold()
        for token in ("gnome-control-center", "settings", "设置")
    ):
        raise TestFailure("The About branding probe observed an unrelated application")
    if (
        not isinstance(operating_system, str)
        or "anduinos" not in operating_system.casefold()
        or "ubuntu" in operating_system.casefold()
    ):
        raise TestFailure("GNOME Settings did not visibly identify AnduinOS")
    if (
        value.get("page") != "about"
        or not (
            (value.get("coordinate_space") == "window"
             and isinstance(value.get("logo_name"), str)
             and value.get("logo_role") in {"image", "icon"})
            or (value.get("coordinate_space") == "asset"
                and value.get("logo_name") is None
                and value.get("logo_role") is None)
        )
        or not isinstance(bounds, list)
        or len(bounds) != 4
        or any(
            isinstance(item, bool) or not isinstance(item, (int, float))
            for item in bounds
        )
        or bounds[0] < 0
        or bounds[1] < 0
        or bounds[2] < 100
        or bounds[3] < 20
    ):
        raise TestFailure("GNOME Settings returned no usable semantic About logo")
    expected_assets = {
        "/usr/share/pixmaps/ubuntu-logo-text.svg",
        "/usr/share/pixmaps/ubuntu-logo-text-dark.svg",
    }
    if not isinstance(assets, list) or len(assets) != 2:
        raise TestFailure("GNOME Settings returned no complete About asset pair")
    observed_assets: set[str] = set()
    for asset in assets:
        if not isinstance(asset, dict):
            raise TestFailure("GNOME Settings returned malformed About asset evidence")
        path = asset.get("path")
        digest = asset.get("sha256")
        rendered = asset.get("rendered_template")
        markers = asset.get("brand_markers")
        if (
            not isinstance(path, str)
            or not isinstance(digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", digest) is None
            or not isinstance(rendered, str)
            or not rendered.startswith("/")
            or markers != ["ANDUINOS", "anduinos"]
        ):
            raise TestFailure(
                "GNOME Settings About asset has no verifiable AnduinOS identity"
            )
        observed_assets.add(path)
    if observed_assets != expected_assets:
        raise TestFailure("GNOME Settings used an unexpected About logo asset pair")
    return value


def _validate_localization_zh_cn_events(output: str) -> None:
    events = _all_event_objects(output)
    _, value = _one_event(
        events,
        context="Simplified Chinese desktop localization",
        event="localization-zh-cn",
    )
    expected = {
        "settings_labels": {"关于"},
        "desktop_labels": {"主目录", "回收站"},
        "arcmenu_labels": {"已固定", "所有应用程序"},
    }
    for field, required in expected.items():
        observed = value.get(field)
        if not isinstance(observed, list) or not required <= set(observed):
            raise TestFailure(
                f"Simplified Chinese localization is incomplete for {field}: "
                f"{observed!r}"
            )

    # Keep the host oracle aligned with the actual old/new Chinese row labels.
    # A Chinese page title alone must not hide an untranslated OS information row.
    if not {"操作系统", "操作系统名称"} & set(value["settings_labels"]):
        raise TestFailure(
            "Simplified Chinese localization is incomplete for settings_labels: "
            f"{value['settings_labels']!r}"
        )


def _validate_swapcontrol_events(output: str) -> dict[str, object]:
    events = _all_event_objects(output)
    _, value = _one_event(
        events,
        context="Swap Control dashboard",
        event="swapcontrol-dashboard",
    )
    application = value.get("application")
    markers = value.get("markers")
    labels = value.get("observed_labels")
    bounds = value.get("bounds")
    if (
        not isinstance(application, str)
        or "swapcontrol" not in application.casefold()
        or value.get("page") != "dashboard"
        or markers != ["dashboard", "memory-overview", "swap", "zram"]
        or not isinstance(labels, dict)
        or set(labels) != set(markers)
        or any(not isinstance(label, str) or not label for label in labels.values())
        or value.get("authentication")
        not in {"authenticated", "not-present"}
        or not isinstance(value.get("accessibility_focus"), bool)
        or value.get("coordinate_space") != "window"
        or not isinstance(bounds, list)
        or len(bounds) != 4
        or any(
            isinstance(item, bool) or not isinstance(item, (int, float))
            for item in bounds
        )
        or bounds[2] < 640
        or bounds[3] < 400
    ):
        raise TestFailure("Swap Control did not expose its real dashboard surface")
    _, authentication = _one_event(
        events,
        context="Swap Control authentication",
        event="swapcontrol-authentication",
        outcome=value["authentication"],
    )
    if value["authentication"] == "authenticated":
        _one_event(
            events,
            context="Swap Control authentication focus",
            event="secret-focus",
            request="swapcontrol-auth-password",
            target="password",
            method="polkit-initial-password-focus",
        )
        _one_event(
            events,
            context="Swap Control authentication secret",
            event="qmp-secret",
            request="swapcontrol-auth-password",
        )
        _one_event(
            events,
            context="Swap Control authentication submission",
            event="qmp-key",
            request="swapcontrol-auth-submit",
            key="ret",
        )
    return value


def _validate_thumbnail_events(
    output: str,
    filename: str,
    username: str,
) -> dict[str, object]:
    events = _all_event_objects(output)
    _, value = _one_event(
        events,
        context=f"Nautilus thumbnail for {filename}",
        event="file-thumbnail",
        filename=filename,
    )
    expected_uri = f"file:///home/{username}/Downloads/{filename}"
    cache_path = value.get("cache_path")
    visible = value.get("visible_nodes")
    if (
        value.get("uri") != expected_uri
        or not isinstance(cache_path, str)
        or re.fullmatch(
            rf"/home/{re.escape(username)}/\.cache/thumbnails/"
            r"(?:normal|large|x-large|xx-large)/[0-9a-f]{32}\.png",
            cache_path,
        )
        is None
        or isinstance(value.get("cache_size"), bool)
        or not isinstance(value.get("cache_size"), int)
        or value["cache_size"] <= 128
        or not isinstance(visible, list)
        or not visible
        or not any(
            isinstance(item, dict) and item.get("name") == filename
            for item in visible
        )
    ):
        raise TestFailure(f"Nautilus returned invalid thumbnail evidence for {filename}")
    return value


def _validate_cpu_z_events(output: str, username: str) -> dict[str, object]:
    events = _all_event_objects(output)
    thumbnail_index, _ = _one_event(
        events,
        context="public CPU-Z thumbnail",
        event="file-thumbnail",
        filename=_CPU_Z_MEMBER,
    )
    thumbnail = _validate_thumbnail_events(output, _CPU_Z_MEMBER, username)
    opened_index, opened = _one_event(
        events,
        context="public CPU-Z Nautilus activation",
        event="nautilus-open",
        filename=_CPU_Z_MEMBER,
    )
    launcher_index, launcher = _one_event(
        events,
        context="public CPU-Z EXE Runner",
        event="cpu-z-public-recommendation",
        filename=_CPU_Z_MEMBER,
        application="AnduinOS Windows EXE Runner",
        bottles_installed=False,
    )
    observed = opened.get("observed")
    allowed = {
        "Looking for CPU-Z / GPU-Z / HWiNFO?",
        "正在寻找 CPU-Z / GPU-Z / HWiNFO？",
        "Installing CPU-Z?",
        "正在安装 CPU-Z？",
    }
    processes = launcher.get("runner_processes")
    if observed not in allowed:
        raise TestFailure(
            "The real CPU-Z file opened an unrelated desktop surface: "
            f"{observed!r}"
        )
    if (
        not isinstance(processes, list)
        or not processes
        or not all(
            isinstance(value, str)
            and "anduinos-exe-runner" in value
            and _CPU_Z_MEMBER in value
            for value in processes
        )
    ):
        raise TestFailure("The CPU-Z launcher event has no real handler process")
    if launcher.get("heading") not in allowed:
        raise TestFailure("The CPU-Z native recommendation has the wrong heading")
    reasons = {
        "Windows utilities like CPU-Z / GPU-Z / HWiNFO need direct hardware or native filesystem access that a compatibility sandbox cannot provide. We recommend using Mission Center on AnduinOS.",
        "像 CPU-Z / GPU-Z / HWiNFO 这类 Windows 工具需要直接访问硬件或原生文件系统，兼容沙盒无法提供。建议在 AnduinOS 上使用 Mission Center。",
        "CPU-X is a native Linux application that perfectly mirrors CPU-Z in functionality and interface, without the need for Windows sandboxing.",
        "CPU-X 是一款原生 Linux 应用程序，在功能和界面方面完美复刻了 CPU-Z，且无需依赖 Windows 沙盒环境。",
    }
    if launcher.get("reason") not in reasons:
        raise TestFailure("The CPU-Z recommendation did not explain the native alternative")
    controls = launcher.get("controls")
    if not isinstance(controls, dict) or set(controls) != {
        "cancel",
        "force_run",
        "cpux_get",
    }:
        raise TestFailure("The CPU-Z recommendation omitted a required action")
    allowed_names = {
        "cancel": {"Cancel", "取消"},
        "force_run": {"Force Run Anyway", "仍要强制运行"},
        "cpux_get": {
            "Get Mission Center",
            "获取 Mission Center",
            "Get CPU-X",
            "获取 CPU-X",
        },
    }
    for key, names in allowed_names.items():
        value = controls.get(key)
        if (
            not isinstance(value, dict)
            or value.get("name") not in names
            or value.get("role") not in {"button", "push button"}
            or value.get("enabled") is not True
            or value.get("showing") is not True
        ):
            raise TestFailure(f"The CPU-Z recommendation action {key!r} is unusable")
    if not thumbnail_index < opened_index < launcher_index:
        raise TestFailure(
            "CPU-Z evidence is out of order; preview must precede desktop dispatch"
        )
    return thumbnail


def _validate_copy_path_events(
    output: str,
    filename: str,
    username: str,
) -> dict[str, object]:
    events = _all_event_objects(output)
    observed_index, observed = _one_event(
        events,
        context=f"Nautilus Copy Path context menu for {filename}",
        event="copy-path-menu-observed",
        filename=filename,
    )
    result_index, value = _one_event(
        events,
        context=f"Nautilus Copy Path clipboard result for {filename}",
        event="copy-path-context-menu",
        filename=filename,
    )
    if not observed_index < result_index:
        raise TestFailure(
            "Copy Path evidence is out of order; menu observation must precede activation"
        )
    expected_path = f"/home/{username}/Downloads/{filename}"
    extension_library = observed.get("extension_library")
    open_method = observed.get("open_method")
    match_strategy = observed.get("match_strategy")
    if (
        not isinstance(extension_library, str)
        or re.fullmatch(
            r"/usr/lib/[^/]+/nautilus/extensions-4/libnautilus-copy-file-path\.so",
            extension_library,
        )
        is None
        or observed.get("showing") is not True
        or observed.get("enabled") is not True
        or open_method not in {"host-spice-right-click", "selected-item-qmp-shift-f10"}
        or match_strategy not in {"accessible-label", "extensions-section"}
        or isinstance(observed.get("menu_item_count"), bool)
        or not isinstance(observed.get("menu_item_count"), int)
        or observed["menu_item_count"] < 3
        or isinstance(observed.get("target_index"), bool)
        or not isinstance(observed.get("target_index"), int)
        or not 0 <= observed["target_index"] < observed["menu_item_count"]
    ):
        raise TestFailure(
            f"Nautilus returned invalid Copy Path menu evidence for {filename}"
        )
    if match_strategy == "accessible-label" and observed.get("accessible_name") not in {
        "Copy Path",
        "Copy _Path",
        "复制路径",
        "复制路径(P)",
        "复制路径(_P)",
    }:
        raise TestFailure(
            f"Nautilus Copy Path exposed an unexpected menu label: {observed.get('accessible_name')!r}"
        )

    if open_method == "host-spice-right-click":
        open_index, _ = _one_event(
            events,
            context=f"Nautilus Copy Path right-click for {filename}",
            event="qmp-click",
            request="copy-path-context-menu-right-click",
            button="right",
            target=filename,
        )
    else:
        open_index, _ = _one_event(
            events,
            context=f"Nautilus Copy Path Shift+F10 for {filename}",
            event="qmp-key",
            request="copy-path-context-menu-open",
            key="shift-f10",
        )
    if not open_index < observed_index:
        raise TestFailure(
            "Copy Path context menu was not opened by real host input before observation"
        )

    activation_method = value.get("activation_method")
    if activation_method == "host-spice-left-click":
        activate_index, _ = _one_event(
            events,
            context=f"Nautilus Copy Path menu click for {filename}",
            event="qmp-click",
            request="copy-path-menu-item-click",
            button="left",
            target="copy_path",
        )
        if not observed_index < activate_index < result_index:
            raise TestFailure(
                "Copy Path pointer click did not occur between menu observation and clipboard result"
            )
    elif activation_method == "menu-item-qmp-keyboard":
        activate_index, _ = _one_event(
            events,
            context=f"Nautilus Copy Path keyboard activation for {filename}",
            event="qmp-key",
            request="copy-path-menu-activate",
            key="ret",
        )
        down_presses = value.get("down_presses")
        down_events = [
            index
            for index, item in enumerate(events)
            if observed_index < index < activate_index
            and item.get("event") == "qmp-key"
            and item.get("key") == "down"
            and isinstance(item.get("request"), str)
            and item["request"].startswith("copy-path-menu-down-")
        ]
        if (
            not observed_index < activate_index < result_index
            or isinstance(down_presses, bool)
            or not isinstance(down_presses, int)
            or down_presses < 0
            or len(down_events) != down_presses
        ):
            raise TestFailure(
                "Copy Path keyboard navigation was not delivered by real host input"
            )
    else:
        raise TestFailure(
            f"Copy Path used an unsupported activation method: {activation_method!r}"
        )

    mimes = value.get("clipboard_mimes")
    if (
        value.get("extension_library") != extension_library
        or value.get("open_method") != open_method
        or value.get("match_strategy") != match_strategy
        or value.get("menu_closed") is not True
        or value.get("expected_path") != expected_path
        or value.get("clipboard_text") != expected_path
        or not isinstance(mimes, list)
        or not any(
            mime in {"text/plain;charset=utf-8", "text/plain"} for mime in mimes
        )
        or any(
            mime in {"x-special/gnome-copied-files", "text/uri-list"}
            for mime in mimes
        )
    ):
        raise TestFailure(
            f"Copy Path did not copy the exact plain-text path for {filename}"
        )
    return value


def _validate_image_open_events(output: str) -> dict[str, object]:
    events = _all_event_objects(output)
    _, value = _one_event(
        events,
        context="Loupe image fixture",
        event="image-opened",
        filename="AnduinOS-Image.png",
    )
    application = value.get("application")
    visible = value.get("visible_names")
    if (
        not isinstance(application, str)
        or not any(
            token in application.casefold()
            for token in ("loupe", "image viewer", "图像查看器")
        )
        or value.get("process_running") is not True
        or not isinstance(visible, list)
        or not visible
    ):
        raise TestFailure("Loupe did not return a real visible image window")
    return value


def _validate_video_open_events(output: str) -> dict[str, object]:
    events = _all_event_objects(output)
    _, value = _one_event(
        events,
        context="Celluloid video fixture",
        event="video-opened",
        filename="AnduinOS-Video.mp4",
    )
    application = value.get("application")
    destination = value.get("mpris_destination")
    position = value.get("position_microseconds")
    if (
        not isinstance(application, str)
        or "celluloid" not in application.casefold()
        or not isinstance(destination, str)
        or not destination.startswith("org.mpris.MediaPlayer2.")
        or "celluloid" not in destination.casefold()
        or isinstance(position, bool)
        or not isinstance(position, int)
        or position <= 100_000
        or value.get("metadata_identifies_fixture") is not True
        or value.get("playback_status") not in {"Playing", "Paused"}
    ):
        raise TestFailure("Celluloid did not play the exact video fixture")
    return value


def _validate_deb_software_events(output: str) -> dict[str, object]:
    events = _all_event_objects(output)
    _, value = _one_event(
        events,
        context="GNOME Software local DEB",
        event="deb-software",
        filename="anduinos-acceptance-fixture_1.0_all.deb",
    )
    application = value.get("application")
    details = value.get("detail_names")
    if (
        not isinstance(application, str)
        or not any(
            token in application.casefold() for token in ("software", "软件")
        )
        or not isinstance(details, list)
        or not details
        or value.get("package_installed") is not False
    ):
        raise TestFailure("GNOME Software did not expose the harmless DEB safely")
    return value


def _validate_chinese_editor_events(output: str) -> dict[str, object]:
    events = _all_event_objects(output)
    _, value = _one_event(
        events,
        context="GNOME Text Editor Chinese fixture",
        event="chinese-editor",
        filename="AnduinOS-Chinese.txt",
    )
    expected = "变角次亮采之门"
    application = value.get("application")
    if (
        not isinstance(application, str)
        or not any(
            token in application.casefold()
            for token in ("gnome-text-editor", "text editor", "文本编辑器")
        )
        or value.get("expected") != expected
        or value.get("observed") != expected
        or value.get("character_count") != len(expected)
        or value.get("utf8_sha256")
        != hashlib.sha256((expected + "\n").encode("utf-8")).hexdigest()
        or value.get("implicit_trailing_newline") is not True
        or not 1 <= value.get("save_attempts", 0) <= 3
        or value.get("process_running") is not True
        or value.get("saved") is not True
    ):
        raise TestFailure(
            "GNOME Text Editor did not preserve the exact normalized Chinese text"
        )
    save_events = [
        event
        for event in events
        if event.get("event") == "qmp-key"
        and event.get("request") == "chinese-editor-save"
        and event.get("key") == "ctrl-s"
    ]
    if not 1 <= len(save_events) <= 3:
        raise TestFailure("GNOME Text Editor Ctrl+S action was not sent")
    if [event.get("attempt") for event in save_events] != list(
        range(1, len(save_events) + 1)
    ) or value.get("save_attempts") != len(save_events):
        raise TestFailure("GNOME Text Editor save retries were not bounded and ordered")
    for index, _character in enumerate(expected):
        required = (
            ("qmp-key", f"chinese-editor-unicode-{index}-start", "ctrl-shift-u"),
            ("qmp-text", f"chinese-editor-unicode-{index}-codepoint", None),
            ("qmp-key", f"chinese-editor-unicode-{index}-commit", "ret"),
        )
        for event_name, request, key in required:
            matches = [
                event
                for event in events
                if event.get("event") == event_name
                and event.get("request") == request
                and (key is None or event.get("key") == key)
            ]
            if len(matches) != 1:
                raise TestFailure(
                    "GNOME Text Editor Unicode text was not delivered by host input"
                )
    return value


def _validate_super_u_events(output: str) -> None:
    events = _all_event_objects(output)
    before, before_event = _one_event(
        events,
        context="Super+U",
        event="network-stats",
        phase="before",
        visible=False,
    )
    show_key, _ = _one_event(
        events,
        context="Super+U",
        event="qmp-key",
        request="shortcut-super-u-show",
        key="meta_l-u",
    )
    shown, shown_event = _one_event(
        events,
        context="Super+U",
        event="network-stats",
        phase="shown",
        visible=True,
    )
    hide_key, _ = _one_event(
        events,
        context="Super+U",
        event="qmp-key",
        request="shortcut-super-u-hide",
        key="meta_l-u",
    )
    restored, restored_event = _one_event(
        events,
        context="Super+U",
        event="network-stats",
        phase="restored",
        visible=False,
    )
    inactive = {"INITIALIZED", "INACTIVE", "DISABLED"}
    active = {"ACTIVE", "ENABLED"}
    if before_event.get("state") not in inactive:
        raise TestFailure("Network Stats did not begin inactive")
    if shown_event.get("state") not in active:
        raise TestFailure("Super+U did not activate Network Stats")
    if not isinstance(shown_event.get("nodes"), list) or not shown_event["nodes"]:
        raise TestFailure("Super+U produced no visible semantic Network Stats node")
    if restored_event.get("state") not in inactive:
        raise TestFailure("A second Super+U did not restore Network Stats")
    if not before < show_key < shown < hide_key < restored:
        raise TestFailure("Super+U Network Stats transitions are out of order")


def _validate_screenshot_shortcut_events(output: str) -> dict[str, object]:
    events = _all_event_objects(output)
    open_key, _ = _one_event(
        events,
        context="Super+Shift+S",
        event="qmp-key",
        request="shortcut-screenshot-open",
        key="meta_l-shift-s",
    )
    interface, ui = _one_event(
        events,
        context="Super+Shift+S",
        event="screenshot-ui",
        visible=True,
    )
    modes = ui.get("modes")
    if (
        not isinstance(modes, list)
        or len(modes) != 3
        or any(not isinstance(mode, str) or not mode for mode in modes)
        or ui.get("completion") != "focused-default-action"
    ):
        raise TestFailure("The screenshot interface did not expose all three modes")
    capture_key, _ = _one_event(
        events,
        context="Super+Shift+S",
        event="qmp-key",
        request="shortcut-screenshot-capture",
        key="ret",
    )
    created, result = _one_event(
        events,
        context="Super+Shift+S",
        event="screenshot-created",
        png_signature=True,
    )
    path = result.get("path")
    size = result.get("size")
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or not path.casefold().endswith(".png")
        or isinstance(size, bool)
        or not isinstance(size, int)
        or size <= 1024
    ):
        raise TestFailure("The screenshot shortcut returned invalid PNG metadata")
    if not open_key < interface < capture_key < created:
        raise TestFailure("Super+Shift+S capture events are out of order")
    return result


def _validate_unlock_theme(snapshot: object, *, locked: bool, theme: str, pid: int) -> None:
    """Require actual theme loading and mode ownership, not just preferences."""
    if not isinstance(snapshot, dict) or snapshot.get("pid") != pid or snapshot.get("greeter") is not False:
        raise TestFailure("Unlock theme observer lost the original user Shell")
    if snapshot.get("locked") is not locked or snapshot.get("selected") != theme:
        raise TestFailure("Unlock theme mode or selected theme does not match")
    if snapshot.get("unlockEnabled") is not True:
        raise TestFailure("Default account did not enable the unlock theme")
    application = snapshot.get("application")
    if not isinstance(application, str) or not application.endswith(f"/{theme}/gnome-shell/gnome-shell.css"):
        raise TestFailure("Fluent application stylesheet is not loaded")
    stylesheets = snapshot.get("stylesheets")
    if not isinstance(stylesheets, list) or any(not isinstance(path, str) for path in stylesheets):
        raise TestFailure("Unlock theme stylesheet inventory is missing")
    readability = any(path.endswith("/unlock-theme@anduinos.com/readability.css") for path in stylesheets)
    if (snapshot.get("unlockActive") is not locked or
            snapshot.get("desktopActive") is not (not locked) or readability is not locked):
        raise TestFailure("Unlock/desktop theme ownership did not transfer correctly")


_UNLOCK_PAM_FAILURE_RE = re.compile(
    r"(?:"
    r"pam_unix\([^)]*:auth\):\s*authentication failure"
    r"|gdm-password\]:.*authentication failure"
    r"|pam_authenticate\b.*\bfailed\b"
    r"|PAM:\s*Authentication failure"
    r"|Failed password for"
    r"|maximum number of authentication retries"
    r"|authentication failure;"
    r")",
    re.IGNORECASE,
)
_UNLOCK_AUTH_ERROR_TEXT_RE = re.compile(
    r"(?:"
    r"password authentication"
    r"|didn['’]t work"
    r"|authentication failed"
    r"|incorrect password"
    r"|try again"
    r"|密码验证失败"
    r"|验证失败"
    r"|认证失败"
    r"|密码错误"
    r")",
    re.IGNORECASE,
)
_FORBIDDEN_UNLOCK_DIAGNOSTIC_KEYS = frozenset(
    {"password", "secret", "passwordtext", "entrytext", "plaintext"}
)


def _unlock_password_entry_ready(snapshot: object) -> bool:
    """Return True only when the lockscreen password entry is mapped, focused, and editable."""
    if not isinstance(snapshot, dict):
        return False
    if (
        snapshot.get("locked") is not True
        or snapshot.get("greeter") is not False
        or snapshot.get("dialogVisible") is not True
        or snapshot.get("authPromptVisible") is not True
        or snapshot.get("passwordFocused") is not True
        or snapshot.get("passwordEntryMapped") is not True
        or snapshot.get("passwordEntryReactive") is not True
        or snapshot.get("passwordEntryEditable") is not True
        or snapshot.get("verificationStatus") == 5
    ):
        return False
    if "passwordEntryReady" in snapshot and snapshot.get("passwordEntryReady") is not True:
        return False
    return True


def _unlock_auth_error_message(snapshot: object) -> tuple[str | None, bool]:
    """Return (message, is_error) from the read-only Shell observer snapshot."""
    if not isinstance(snapshot, dict):
        return None, False
    raw_message = snapshot.get("authMessage")
    if not isinstance(raw_message, str) or not raw_message.strip():
        return None, False
    message = raw_message.strip()
    style = snapshot.get("authMessageStyle")
    style_is_error = (
        snapshot.get("authMessageIsError") is True
        or (
            isinstance(style, str)
            and any(token in style.casefold() for token in ("warning", "error"))
        )
    )
    text_is_error = bool(_UNLOCK_AUTH_ERROR_TEXT_RE.search(message))
    return message, bool(style_is_error or text_is_error)


def _unlock_pam_failure_lines(journal_text: str) -> list[str]:
    """Extract deduplicated PAM authentication failure lines from scoped journal text."""
    seen: set[str] = set()
    matches: list[str] = []
    for raw_line in journal_text.splitlines():
        line = raw_line.strip()
        if not line or line in seen:
            continue
        if _UNLOCK_PAM_FAILURE_RE.search(line):
            seen.add(line)
            matches.append(line)
    return matches


def _sanitize_unlock_diagnostics(payload: object, *, secret: str = "") -> object:
    """Recursively strip forbidden secret keys and redact any accidental password occurrences."""
    if isinstance(payload, dict):
        sanitized: dict[str, object] = {}
        for key, value in payload.items():
            key_text = str(key)
            if key_text.casefold() in _FORBIDDEN_UNLOCK_DIAGNOSTIC_KEYS:
                continue
            sanitized[key_text] = _sanitize_unlock_diagnostics(value, secret=secret)
        return sanitized
    if isinstance(payload, list):
        return [_sanitize_unlock_diagnostics(item, secret=secret) for item in payload]
    if isinstance(payload, tuple):
        return [_sanitize_unlock_diagnostics(item, secret=secret) for item in payload]
    if isinstance(payload, str):
        if secret:
            return payload.replace(secret, "[REDACTED]")
        return payload
    return payload


def _classify_unlock_outcome(
    *,
    variant: str,
    round_index: int,
    expected_theme: str,
    pid: int,
    expected_password_length: int,
    observed_password_length: int | None,
    input_delivered: bool,
    snapshot: object,
    pam_failure_lines: tuple[str, ...] | list[str] = (),
    auth_message: str | None = None,
    auth_message_is_error: bool = False,
) -> tuple[str, str]:
    """Classify lockscreen unlock results without conflating PAM rejection with theme failure."""
    label = f"{variant} round {round_index}"
    if not input_delivered:
        return (
            "password-input-not-delivered",
            f"Lockscreen password input was not delivered for {label} "
            f"(expected length {expected_password_length}, observed length "
            f"{observed_password_length})",
        )
    locked = snapshot.get("locked") if isinstance(snapshot, dict) else None
    if locked is not False:
        snap_message, snap_is_error = _unlock_auth_error_message(snapshot)
        effective_message = auth_message if auth_message else snap_message
        effective_is_error = bool(auth_message_is_error or snap_is_error)
        if pam_failure_lines or (effective_message and effective_is_error):
            return (
                "authentication-failed",
                f"Lockscreen authentication failed for {label}: credentials were "
                f"rejected by PAM (pam_failures={len(pam_failure_lines)}, "
                f"auth_message={effective_message!r})",
            )
        verification_status = (
            snapshot.get("verificationStatus") if isinstance(snapshot, dict) else None
        )
        return (
            "unlock-timeout-session-locked",
            f"Lockscreen session remained locked after credential submission for {label} "
            f"(locked={locked!r}, verificationStatus={verification_status!r})",
        )
    try:
        _validate_unlock_theme(snapshot, locked=False, theme=expected_theme, pid=pid)
    except TestFailure as error:
        return (
            "theme-not-restored-after-unlock",
            f"Lockscreen unlocked for {label}, but desktop theme was not restored: {error}",
        )
    return ("passed", f"Lockscreen unlocked and restored {expected_theme} for {label}")


def _validate_unlock_outcome(
    *,
    variant: str,
    round_index: int,
    expected_theme: str,
    pid: int,
    expected_password_length: int,
    observed_password_length: int | None,
    input_delivered: bool,
    snapshot: object,
    pam_failure_lines: tuple[str, ...] | list[str] = (),
    auth_message: str | None = None,
    auth_message_is_error: bool = False,
) -> tuple[str, str]:
    """Raise a specifically attributed TestFailure unless both unlock and theme restoration passed."""
    category, detail = _classify_unlock_outcome(
        variant=variant,
        round_index=round_index,
        expected_theme=expected_theme,
        pid=pid,
        expected_password_length=expected_password_length,
        observed_password_length=observed_password_length,
        input_delivered=input_delivered,
        snapshot=snapshot,
        pam_failure_lines=pam_failure_lines,
        auth_message=auth_message,
        auth_message_is_error=auth_message_is_error,
    )
    if category != "passed":
        raise TestFailure(f"[{category}] {detail}")
    return category, detail


_FIRST_PARTY_GUI_APP_SPECS: tuple[tuple[str, str, bool], ...] = (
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
_REQUIRED_FIRST_PARTY_GUI_APPS = frozenset(
    app_id for app_id, _command, required in _FIRST_PARTY_GUI_APP_SPECS if required
)
_OPTIONAL_FIRST_PARTY_GUI_APPS = frozenset(
    app_id for app_id, _command, required in _FIRST_PARTY_GUI_APP_SPECS if not required
)


def _validate_first_party_gui_smoke_events(output: str) -> dict[str, object]:
    """Require every installed AnduinOS first-party GUI app to map a clean Wayland window."""

    events = _all_event_objects(output)
    _, summary = _one_event(
        events,
        context="first-party GUI smoke summary",
        event="first-party-gui-smoke",
    )
    verified = summary.get("verified_apps")
    skipped = summary.get("skipped_apps")
    failed_count = summary.get("failed_count")
    if (
        not isinstance(verified, list)
        or not isinstance(skipped, list)
        or failed_count != 0
        or any(not isinstance(item, str) for item in verified + skipped)
    ):
        raise TestFailure(
            f"First-party GUI smoke returned an invalid summary: {summary!r}"
        )
    missing_required = sorted(_REQUIRED_FIRST_PARTY_GUI_APPS - set(verified))
    if missing_required:
        raise TestFailure(
            "First-party GUI smoke missed required apps: "
            f"{missing_required!r}"
        )
    expected_commands = {
        app_id: command for app_id, command, _required in _FIRST_PARTY_GUI_APP_SPECS
    }
    observed_apps: dict[str, dict[str, object]] = {}
    for item in events:
        if item.get("event") != "first-party-gui-app":
            continue
        app_id = item.get("app")
        if not isinstance(app_id, str) or app_id not in expected_commands:
            raise TestFailure(f"Unexpected first-party GUI app event: {item!r}")
        if app_id in observed_apps:
            raise TestFailure(f"Duplicate first-party GUI app event for {app_id!r}")
        observed_apps[app_id] = item
    if set(observed_apps) != set(expected_commands):
        raise TestFailure(
            "First-party GUI smoke did not report every declared app: "
            f"missing={sorted(set(expected_commands) - set(observed_apps))!r}"
        )
    for app_id, item in observed_apps.items():
        if item.get("command") != expected_commands[app_id]:
            raise TestFailure(
                f"First-party GUI app {app_id!r} ran unexpected command {item.get('command')!r}"
            )
        status = item.get("status")
        if status == "skipped-not-installed":
            if app_id not in _OPTIONAL_FIRST_PARTY_GUI_APPS or app_id not in skipped:
                raise TestFailure(f"Required first-party GUI app {app_id!r} was skipped")
            continue
        bounds = item.get("bounds")
        if (
            status != "passed"
            or app_id not in verified
            or not isinstance(item.get("application"), str)
            or not isinstance(item.get("window_title"), str)
            or not isinstance(bounds, list)
            or len(bounds) != 4
            or any(
                isinstance(coord, bool) or not isinstance(coord, (int, float))
                for coord in bounds
            )
            or bounds[2] < 300
            or bounds[3] < 200
        ):
            raise TestFailure(
                f"First-party GUI app {app_id!r} did not expose a valid Wayland window: {item!r}"
            )
    return summary


_EXPECTED_APPEARANCE_SECTIONS = [
    "theme",
    "layout",
    "taskbar",
    "desktop",
    "advanced",
]


def _validate_appearance_settings_events(output: str) -> dict[str, object]:
    """Require real Wayland interactive verification of AnduinOS Appearance controls."""

    events = _all_event_objects(output)
    _, summary = _one_event(
        events,
        context="AnduinOS Appearance interactive controls",
        event="appearance-settings-controls",
    )
    if summary.get("sections_verified") != _EXPECTED_APPEARANCE_SECTIONS:
        raise TestFailure(
            f"Appearance controls did not verify all 5 sections: {summary!r}"
        )
    accent_tested = summary.get("accent_tested")
    accent_restored = summary.get("accent_restored")
    if (
        not isinstance(accent_tested, str)
        or not isinstance(accent_restored, str)
        or not accent_tested
        or accent_tested == accent_restored
    ):
        raise TestFailure(
            f"Appearance controls did not test and restore an accent color transition: {summary!r}"
        )
    for flag in (
        "compact_size_preserved_across_layout",
        "window_buttons_toggled",
        "center_new_windows_toggled",
        "ding_controls_sensitive",
    ):
        if summary.get(flag) is not True:
            raise TestFailure(
                f"Appearance controls failed required verification {flag!r}: {summary!r}"
            )
    if summary.get("fatal_stderr_count") != 0:
        raise TestFailure(
            f"Appearance controls reported fatal stderr diagnostics: {summary!r}"
        )
    return summary


__all__ = tuple(name for name in globals() if name.startswith("_"))

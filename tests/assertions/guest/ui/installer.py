"""Native installer navigation, Wi-Fi, plan, and completion behavior."""

from .core import *  # noqa: F403


def dump_accessible_text(destination: Path) -> str:
    values = []
    for item in visible_nodes():
        try:
            if not item.is_text():
                continue
            count = item.get_character_count()
            value = item.get_text(0, count)
        except Exception:
            continue
        value = (value or "").strip()
        if value and value not in values:
            values.append(value)
    content = "\n\n".join(values)
    destination.write_text(content + "\n", encoding="utf-8")
    return content


def _summary_row_matches(
    rows: tuple[tuple[str, ...], ...],
    key: str,
    expected_value: str,
) -> bool:
    """Match a key/value pair inside one grouped Adw.ActionRow list item."""

    key_cf = key.casefold()
    value_cf = expected_value.casefold()
    for texts in rows:
        has_key = False
        has_value = False
        for text in texts:
            text_cf = text.casefold()
            if text_cf == key_cf:
                has_key = True
                continue
            if (
                text_cf == value_cf
                or text_cf.startswith(value_cf + " ")
                or text_cf.startswith(value_cf + "(")
                or text_cf.startswith(value_cf + "（")
            ):
                has_value = True
        if has_key and has_value:
            return True
    return False


def assert_summary_plan(config: dict[str, object]) -> None:
    nodes = visible_nodes()
    content_cf = "\n".join(name(item) for item in nodes if name(item)).casefold()
    rows = tuple(
        tuple(
            dict.fromkeys(
                name(child)
                for child in walk(item, maximum=40)
                if showing(child) and name(child)
            )
        )
        for item in nodes
        if role(item) == "list item"
    )

    def require(*variants: str) -> None:
        for variant in variants:
            if variant.casefold() in content_cf:
                return
            if ": " in variant:
                key, expected_value = variant.split(": ", 1)
                if _summary_row_matches(rows, key, expected_value):
                    return
        raise UiFailure(f"Installation summary is missing: {variants!r}")

    filesystem = str(config["filesystem"])
    require(f"Filesystem: {filesystem}", f"文件系统: {filesystem}")
    if bool(config.get("encrypted", False)):
        require("Disk encryption: LUKS2", "磁盘加密: LUKS2")
    expected_hostname = str(config["hostname"]).casefold()
    require(
        f"Computer Name: {expected_hostname}",
        f"计算机名称: {expected_hostname}",
    )
    if str(config["ssh"]) == "enabled":
        require("SSH password login: enabled", "SSH 密码登录: 已启用")
    else:
        require("SSH password login: disabled", "SSH 密码登录: 已禁用")
    if bool(config["automatic_login"]):
        require("Automatic desktop login: enabled", "自动登录桌面: 已启用")
    else:
        require("Automatic desktop login: disabled", "自动登录桌面: 已禁用")
    if bool(config["passwordless_sudo"]):
        require(
            "Account security: password required for login; sudo does not require a password",
            "账户安全: 登录需要密码; sudo 不需要密码",
        )
    else:
        require(
            "Account security: password required for login; sudo requires the account password",
            "账户安全: 登录需要密码; sudo 需要账户密码",
        )
    if str(config["network"]) != "online":
        require("Install input method: do not install", "安装输入法: 不安装")
        require("System updates: do not install", "系统更新: 不安装")
        require("Third-party drivers: do not install", "第三方驱动程序: 不安装")
        require(
            "Extended multimedia formats: do not install",
            "扩展多媒体格式: 不安装",
        )
    else:
        if bool(config["rime"]):
            require(
                "Install input method: AnduinOS Rime",
                "安装输入法: AnduinOS Rime",
            )
        else:
            require("Install input method: do not install", "安装输入法: 不安装")
        require("System updates: download and install", "系统更新: 下载并安装")
        if bool(config["online_features"]) or bool(config.get("intel_media")):
            require(
                "Third-party drivers: detect and install",
                "第三方驱动程序: 检测并安装",
            )
        else:
            require("Third-party drivers: do not install", "第三方驱动程序: 不安装")
        if bool(config["online_features"]):
            require(
                "Extended multimedia formats: download and install",
                "扩展多媒体格式: 下载并安装",
            )
        else:
            require(
                "Extended multimedia formats: do not install",
                "扩展多媒体格式: 不安装",
            )
    event("summary-plan", filesystem=filesystem, hostname=expected_hostname)


def connect_wifi_from_installer(config: dict[str, object], evidence: Path) -> None:
    """Associate through the real installer row and protected password dialog."""

    ssid = str(config.get("wifi_ssid", ""))
    if not ssid or len(ssid.encode("utf-8")) > 32:
        raise UiFailure("Wi-Fi scenario has no valid SSID")
    application = find("network", timeout=30).get_application()
    application_name = name(application) if application is not None else ""
    app_scope = application_name or None
    scan_deadline = time.monotonic() + 60
    last_refresh = time.monotonic()
    while time.monotonic() < scan_deadline:
        node_reader = globals().get("visible_application_nodes")
        nodes = (
            node_reader(app_scope)
            if app_scope and node_reader is not None
            else visible_nodes()
        )
        if any(name(item) == ssid for item in nodes):
            break
        if time.monotonic() - last_refresh >= 15:
            refresh_btn = globals().get("find_optional", lambda *_a, **_k: None)(
                "refresh_wifi", 0.25
            )
            if refresh_btn is not None and globals().get("enabled", lambda _n: False)(
                refresh_btn
            ):
                globals().get("perform_named_activation", lambda _n: None)(refresh_btn)
                last_refresh = time.monotonic()
        time.sleep(0.5)
    click_exact_name(
        ssid,
        timeout=180,
        application_name=app_scope,
    )
    password_length = config.get("wifi_password_length")
    if isinstance(password_length, bool) or not isinstance(password_length, int):
        raise UiFailure("Wi-Fi scenario has no safe password-length contract")
    request_wifi_secret("wifi-password", password_length)
    click("connect", timeout=30)

    deadline = time.monotonic() + 90
    active_uuid = ""
    active_device = ""
    ui_connected = False
    while time.monotonic() < deadline:
        result = subprocess.run(
            (
                "nmcli",
                "--terse",
                "--escape",
                "no",
                "--fields",
                "UUID,TYPE,DEVICE",
                "connection",
                "show",
                "--active",
            ),
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        matches = []
        for line in result.stdout.splitlines():
            fields = line.split(":")
            if len(fields) == 3 and fields[1] in ("802-11-wireless", "wifi"):
                matches.append((fields[0].lower(), fields[2]))
        if len(matches) == 1:
            active_uuid, active_device = matches[0]
            state = subprocess.run(
                ("nmcli", "--get-values", "GENERAL.STATE", "device", "show", active_device),
                check=False,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=10,
            ).stdout.strip()
            if not state.startswith("100"):
                active_uuid = ""
                active_device = ""
                time.sleep(0.5)
                continue
            link = subprocess.run(
                ("iw", "dev", active_device, "link"),
                check=False,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=10,
            ).stdout
            if re.search(
                rf"^\s*SSID: {re.escape(ssid)}$",
                link,
                re.MULTILINE,
            ):
                ssid_nodes = [
                    item for item in visible_nodes() if name(item) == ssid
                ]
                for ssid_node in ssid_nodes:
                    current = ssid_node
                    for _ in range(6):
                        values = [name(item) for item in walk(current, maximum=100)]
                        if any(
                            any(label.casefold() in value.casefold() for label in aliases("connected"))
                            for value in values
                            if value
                        ):
                            ui_connected = True
                            break
                        try:
                            current = current.get_parent()
                        except Exception:
                            current = None
                        if current is None:
                            break
                    if ui_connected:
                        break
        if active_uuid and ui_connected:
            break
        time.sleep(0.5)
    if not active_uuid:
        dump_accessibility(evidence / "wifi-connect-failure.txt")
        raise UiFailure("Installer Wi-Fi action did not activate a connection")
    if not ui_connected:
        dump_accessibility(evidence / "wifi-connect-failure.txt")
        raise UiFailure("Installer Wi-Fi row did not expose its Connected state")
    event(
        "wifi-connected",
        ssid=ssid,
        uuid=active_uuid,
        device=active_device,
        ui_connected=True,
        secret_transport="qmp-protected-entry",
    )


def assert_step_completed(key: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    last_previous: str | None = None
    while True:
        nodes = [item for item in visible_nodes() if name(item)]
        found = False
        for index, item in enumerate(nodes):
            if not matches(item, aliases(key)):
                continue
            found = True
            previous = name(nodes[index - 1]) if index else ""
            if previous == "✓":
                event("step-complete", step=key)
                return
            last_previous = previous
        if time.monotonic() >= deadline:
            if found:
                raise UiFailure(
                    f"Installer step did not complete: {key} ({last_previous!r})"
                )
            raise UiFailure(f"Installer completion page is missing step: {key}")
        time.sleep(0.25)


def wait_step_started(key: str, timeout: float = 60) -> None:
    """Require the privileged executor to advance beyond a pending row."""
    deadline = time.monotonic() + timeout
    last_symbol = "missing"
    while time.monotonic() < deadline:
        nodes = [item for item in visible_nodes() if name(item)]
        for index, item in enumerate(nodes):
            if not matches(item, aliases(key)):
                continue
            last_symbol = name(nodes[index - 1]) if index else ""
            if last_symbol in ("●", "✓", "!", "×"):
                event("step-started", step=key, status_symbol=last_symbol)
                return
        time.sleep(0.25)
    raise UiFailure(
        f"Installer executor did not start step {key}: {last_symbol!r}"
    )


def wait_page(key: str, timeout: float = 60) -> None:
    node = find(key, timeout=timeout)
    event("page", page=key, accessible_name=name(node))


def assert_automatic_disk_layout(config: dict[str, object], evidence: Path) -> None:
    wait_page("disk_layout")
    names = tuple(name(item) for item in visible_nodes() if name(item))
    filesystem = str(config["filesystem"])
    expected_prefix = "EXT4 ·" if filesystem == "ext4" else "Btrfs ·"
    layout = next(
        (
            value
            for value in names
            if value.startswith(expected_prefix)
            and re.search(r"/dev/(?:vda|nvme\d+n\d+)$", value)
        ),
        None,
    )
    swap_size = next(
        (
            int(match.group(1))
            for value in names
            if (match := re.fullmatch(r"([1-9]\d*) GiB", value)) is not None
        ),
        None,
    )
    if layout is None or swap_size is None:
        dump_accessibility(evidence / "disk-layout.txt")
        raise UiFailure(
            "Automatic disk layout does not expose the selected filesystem "
            "and a non-zero whole-GiB Swap size"
        )
    find("recommended_swap", timeout=10)
    find("zram_swap_contract", timeout=10)
    if not config.get("bypass_payment", False):
        find("next", timeout=10, require_enabled=True)
        if any(
            value in names
            for value in (
                *aliases("disk_password"),
                *aliases("confirm_disk_password"),
                *aliases("recovery_environment"),
            )
        ):
            dump_accessibility(evidence / "disk-layout-free-entitlement.txt")
            raise UiFailure("Free installation exposed Pro disk encryption or RE controls")
    elif str(config["firmware"]).startswith("uefi"):
        if not any(value in names for value in aliases("disk_password")):
            dump_accessibility(evidence / "disk-layout-pro-entitlement.txt")
            raise UiFailure("Pro installation did not expose the disk password input")
    event(
        "disk-layout",
        filesystem=filesystem,
        layout=layout,
        swap_size_gib=swap_size,
        swap_policy="recommended",
        zram_ram_percent=50,
        zram_algorithm="lz4",
        zram_priority=100,
        disk_swap_priority=10,
    )


def confirm_supported_disk_capacity(
    config: dict[str, object], evidence: Path
) -> None:
    """Accept the installer's warning for supported but sub-recommended disks."""
    disk_gib = int(config["disk_gib"])
    if not 25 <= disk_gib < 50:
        return
    find("capacity_minimum", timeout=30)
    find("capacity_below_recommended", timeout=30)
    dump_accessibility(evidence / "automatic-disk-capacity-warning.txt")
    click("continue")
    event(
        "automatic-capacity-warning-confirmed",
        disk_gib=disk_gib,
        minimum_gib=25,
        recommended_gib=50,
    )


def configure_disk_encryption(
    config: dict[str, object], evidence: Path
) -> None:
    """Configure LUKS2 disk encryption and verify the recovery-key gate."""

    disk_password = str(config.get("disk_password", ""))
    if not disk_password:
        raise UiFailure("Encrypted scenario has no disk password configured")
    set_text("disk_password", disk_password)
    set_text("confirm_disk_password", disk_password)
    find("recovery_key_saved", timeout=15)
    find("encrypt_disk_swap", timeout=15)
    assert_toggle("encrypt_disk_swap", sensitive=True, active=True)
    if enabled(control("next")):
        dump_accessibility(evidence / "disk-layout-encryption-gate-failure.txt")
        raise UiFailure(
            "Encrypted installation allowed continuing before confirming the "
            "emergency recovery key"
        )
    set_toggle("recovery_key_saved", True)
    find("next", timeout=15, require_enabled=True)
    dump_accessibility(evidence / "disk-layout-encrypted.txt")
    event(
        "disk-encryption-configured",
        encrypted_swap=True,
        recovery_key_confirmed=True,
    )


def confirm_unencrypted_installation(evidence: Path) -> None:
    """Follow the optional blank-password warning without changing the layout."""

    # Older installers and layouts without encryption proceed straight to the
    # account page. Observe the actual UI rather than assuming a package/suite
    # version or automatically dismissing an unrelated modal dialog.
    next_step = find_candidates(
        aliases("user") + aliases("unencrypted_installation_warning"),
        label="user page or unencrypted-installation confirmation",
    )
    if matches(next_step, aliases("unencrypted_installation_warning")):
        dump_accessibility(evidence / "unencrypted-installation-warning.txt")
        request_dialog_focused_activation(
            "disk_encryption", "continue", "confirm-unencrypted-installation",
        )
        event("unencrypted-installation-confirmed")


def confirm_manual_partition_notice(evidence: Path) -> None:
    """Acknowledge the known advisory before the separate destructive dialog."""

    # Older installers go straight to manual-layout confirmation. Observe the
    # actual modal; never press Return in an unknown dialog or skip confirmation.
    next_dialog = find_candidates(
        aliases("manual_layout_confirmation") + aliases("optional_partition_review"),
        label="manual-layout confirmation or optional-partition review",
    )
    if matches(next_dialog, aliases("optional_partition_review")):
        dump_accessibility(evidence / "manual-optional-partitions.txt")
        request_dialog_focused_activation(
            "optional_partition_review", "continue_optional_partitions",
            "confirm-manual-optional-partitions",
        )
        event("manual-optional-partitions-confirmed")


def configure_manual_small_disk(config: dict[str, object], evidence: Path) -> None:
    """Exercise the intentionally undisclosed expert escape hatch on 23 GiB."""
    assert_toggle("btrfs", sensitive=False, active=False)
    assert_toggle("ext4", sensitive=False, active=False)
    if enabled(control("next")):
        raise UiFailure("Automatic installation continued below 25 GiB")
    event("automatic-capacity-blocked", disk_gib=config["disk_gib"])

    set_toggle("manual_strategy", True)
    click("next")
    wait_page("advanced_storage")
    if find_optional("edit_storage", 1.0) is not None:
        click("edit_storage")
    click("initialize_gpt")
    click("confirm_initialize_gpt")

    # 1 GiB ESP + 21 GiB Root container; Swap and optional RE are carved
    # from the planned Root on the unified disk-layout page.
    from .coexistence import add_partition_with_size
    known_rows: set[str] = set()
    for size_mib in (1024, 21 * 1024):
        add_partition_with_size(size_mib, known_rows=known_rows)
    find("next", timeout=30, require_enabled=True)
    click("next")
    find("capacity_minimum", timeout=30)
    find("capacity_below_minimum", timeout=30)
    dump_accessibility(evidence / "manual-small-disk-warning.txt")
    click("continue")
    assert_automatic_disk_layout(config, evidence)
    click("next")
    confirm_unencrypted_installation(evidence)
    wait_page("user")
    event(
        "manual-small-disk",
        disk_gib=23,
        esp_mib=1024,
        root_mib=21 * 1024,
        severe_warning_confirmed=True,
    )


def wait_application(candidates: tuple[str, ...], timeout: float = 90) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        applications = [name(item) for item in children(desktop())]
        for application in applications:
            if any(value.casefold() in application.casefold() for value in candidates):
                return application
        time.sleep(0.25)
    raise UiFailure(f"AT-SPI did not discover application {candidates!r}")


def _installer_processes() -> list[tuple[int, list[bytes]]]:
    processes: list[tuple[int, list[bytes]]] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            args = [arg for arg in (entry / "cmdline").read_bytes().split(b"\0") if arg]
        except OSError:
            continue
        if any(
            arg == b"anduinos-installer-beta"
            or arg.endswith(b"/anduinos-installer-beta")
            or arg.endswith(b"/anduinos-installer-beta/create-live-shortcut")
            or arg.endswith(b"/anduinos-installer-beta/main.py")
            for arg in args
        ):
            processes.append((int(entry.name), args))
    return processes


INSTALLER_AT_SPI_APPLICATIONS = (
    "main.py",
    "anduinos-installer-beta",
    "com.anduinos.InstallerBeta",
    "com.anduinos.InstallerBeta.ProTest",
)


def _kill_mismatched_installer_processes() -> None:
    mismatched = [
        pid
        for pid, args in _installer_processes()
        if b"--bypass-payment" not in args
    ]
    for pid in mismatched:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    if mismatched:
        deadline = time.monotonic() + 15
        remaining = set(mismatched)
        while remaining:
            alive = {pid for pid, _ in _installer_processes()}
            remaining &= alive
            if not remaining:
                break
            if time.monotonic() >= deadline:
                raise UiFailure("Existing installer process did not close")
            time.sleep(0.25)


def launch_installer(bypass_payment: bool = False) -> subprocess.Popen | None:
    shell = wait_application(("gnome-shell", "GNOME Shell"))
    event("desktop", application=shell)
    process = None
    with application_scope(INSTALLER_AT_SPI_APPLICATIONS):
        welcome = find_optional("welcome", 2)
        if welcome is not None and bypass_payment:
            pid = welcome.get_application().get_process_id()
            command = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            if b"--bypass-payment" not in command:
                if not any(b"anduinos-installer-beta" in arg for arg in command):
                    raise UiFailure("Welcome window is not the expected installer")
                os.kill(pid, signal.SIGTERM)
                deadline = time.monotonic() + 15
                while find_optional("welcome", 0.25) is not None:
                    if time.monotonic() >= deadline:
                        raise UiFailure("Existing installer did not close")
                welcome = None
        if bypass_payment:
            _kill_mismatched_installer_processes()
        if welcome is None and _installer_processes():
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                welcome = find_optional("welcome", 0.5)
                if welcome is not None:
                    break
                if not _installer_processes():
                    break
                time.sleep(0.25)
        if welcome is None:
            process = subprocess.Popen(
                ["anduinos-installer-beta"] + (["--bypass-payment"] if bypass_payment else []),
                stdin=subprocess.DEVNULL,
                stdout=open("/tmp/anduinos-installer-ui.stdout", "wb"),
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            welcome = find("welcome", timeout=180)
        if bypass_payment:
            _kill_mismatched_installer_processes()
    application = welcome.get_application()
    app_name = name(application) or ""
    set_default_application_scope(app_name or INSTALLER_AT_SPI_APPLICATIONS)
    event("installer", application=app_name or "unnamed", window=name(welcome))
    return process


def choose_chinese() -> None:
    node = None
    for candidate in visible_nodes():
        if matches(candidate, ("Chinese (Simplified)", "中文(简体)", "中文（简体）")):
            node = candidate
            break
    if node is None:
        raise UiFailure("Simplified Chinese is not visible in the language list")
    selected = False
    current = node
    for _ in range(8):
        try:
            parent = current.get_parent()
            if parent is None:
                break
            if parent.is_selection():
                selected = bool(parent.select_child(current.get_index_in_parent()))
                if selected:
                    break
            current = parent
        except Exception:
            break
    if not selected:
        target = actionable(node)
        selected = bool(perform_action(target, 0))
    if not selected:
        raise UiFailure("Could not select Simplified Chinese")
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if any(name(item) == "欢迎使用 AnduinOS" for item in visible_nodes()):
            event("language", locale="zh_CN.UTF-8")
            return
        time.sleep(0.25)
    raise UiFailure("Simplified Chinese selection did not update the installer")


def show_installer_output() -> None:
    """Open output once, through either the old tab or the new toggle."""
    if find_optional("copy_log", 0.25) is None:
        click("output_tab", timeout=90)
    find("copy_log", timeout=60)


def save_installer_log(destination: Path, evidence: Path) -> None:
    """Use the actual save chooser; older installers save without a dialog."""
    click("save_log")
    with application_scope(None):
        _save_installer_log_desktop(destination, evidence)


def _save_installer_log_desktop(destination: Path, evidence: Path) -> None:
    deadline = time.monotonic() + 120
    chooser = None
    while time.monotonic() < deadline:
        if destination.is_file() and destination.stat().st_size:
            return
        chooser = next((node for node in visible_nodes()
                        if role(node) in {"dialog", "file chooser", "frame"}
                        and semantic_name(name(node)) in {
                            semantic_name(value) for value in aliases("save_log")
                        }), None)
        if chooser is not None:
            break
        time.sleep(0.25)
    if chooser is None:
        dump_accessibility(evidence / "save-log-missing.txt")
        raise UiFailure("Save Log opened no chooser and wrote no non-empty log")

    # Both GTK's chooser and the GNOME portal expose the filename entry.
    # Scope the lookup to the chooser so no installer account field is edited.
    filename_names = {semantic_name(value) for value in (
        "Name:", "Name", "名称:", "名称：", "名称", "名字:", "名字：",
        "Filename", "File name", "文件名", "文件名:", "文件名：",
        "ファイル名", "ファイル名:", "ファイル名：", "名前", "名前:", "名前：",
    )}
    chooser_nodes = [node for node in walk(chooser) if showing(node)]
    entry = next((node for node in chooser_nodes
                  if node.is_editable_text()
                  and semantic_name(name(node)) in filename_names), None)
    if entry is None:
        # The portal may expose Name as a sibling label of an unnamed entry.
        for index, node in enumerate(chooser_nodes):
            if semantic_name(name(node)) not in filename_names:
                continue
            entry = next((field for field in chooser_nodes[index + 1:index + 8]
                          if field.is_editable_text()), None)
            if entry is not None:
                break
    # Nautilus rejects slashes in its filename field. Its save chooser starts
    # in the live user's home; this transcript is saved there and checked below.
    filename = destination.name if role(chooser) == "frame" else str(destination)
    if entry is None or not entry.set_text_contents(filename):
        dump_accessibility(evidence / "save-log-chooser.txt")
        raise UiFailure("Save Log chooser has no writable filename entry")
    event("set-text", target="installer-log-destination", path=str(destination))
    time.sleep(0.25)
    dump_accessibility(evidence / "save-log-chooser.txt")
    button = dialog_control("save_log", "file_save")
    if perform_named_activation(button) is None:
        request_dialog_focused_activation(
            "save_log", "file_save", "installer-save-log", timeout=60,
        )
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if destination.is_file() and destination.stat().st_size:
            # The new installer confirms the asynchronous write in a modal.
            # Dismiss it before inspecting steps or switching to the result.
            find("log_saved", timeout=30)
            button = dialog_control("log_saved", "dialog_ok")
            if perform_named_activation(button) is None:
                request_dialog_focused_activation(
                    "log_saved", "dialog_ok", "installer-log-saved", timeout=60,
                )
            time.sleep(0.35)
            return
        time.sleep(0.25)
    dump_accessibility(evidence / "save-log-failed.txt")
    raise UiFailure("Save Log did not create a non-empty installer log")


def install(config: dict[str, object], evidence: Path) -> None:
    saved_log = Path.home() / "anduinos-install.log"
    saved_log.unlink(missing_ok=True)

    def save_executor_output() -> str:
        # Both success and failure must preserve the executor transcript.  A
        # red result without its privileged-step log is not actionable and can
        # hide the original error behind the final UI banner.
        show_installer_output()
        dump_accessibility(evidence / "output.txt")
        save_installer_log(saved_log, evidence)
        output = saved_log.read_text(encoding="utf-8")
        (evidence / "installer-output.txt").write_text(output, encoding="utf-8")
        return output

    launch_installer(bool(config.get("bypass_payment", False)))
    choose_chinese()
    click("next")

    firmware = str(config["firmware"])
    network = str(config["network"])
    if firmware == "uefi-nosb":
        next_page = "secure_boot"
    elif firmware == "bios":
        next_page = "uefi_recommendation"
    else:
        next_page = "keyboard"
    node = find_candidates(
        ALIASES[next_page] + ALIASES["firmware_complete"],
        label="firmware detection or its next page", timeout=60,
    )
    # Older installers require Continue; new installers advance automatically.
    # The expected next page is still required below in either case.
    if matches(node, ALIASES["firmware_complete"]):
        if find_optional("firmware_continue") is not None:
            click("firmware_continue")
    if firmware == "uefi-nosb":
        wait_page("secure_boot")
        click("skip")
    elif firmware == "bios":
        wait_page("uefi_recommendation")
        click("skip")
    # Confirm/apply the physical keyboard before any Wi-Fi password dialog.
    wait_page("keyboard")
    click("next")

    if network == "offline":
        wait_page("network")
        click("next")
    elif network == "wifi":
        wait_page("network")
        connect_wifi_from_installer(config, evidence)
        click("next")

    # Optional input methods are software downloads, not physical layouts.
    wait_page("software")
    online = network == "online"
    rime = bool(config["rime"])
    assert_toggle("rime", sensitive=online, active=online)
    if online:
        set_toggle("rime", rime)
    elif rime:
        raise UiFailure("Offline scenario cannot request AnduinOS Rime")
    if not online:
        find("offline_input")
    assert_toggle("updates", sensitive=online, active=online)
    if online and (bool(config["online_features"]) or bool(config.get("intel_media"))):
        set_toggle("drivers", True)
    else:
        assert_toggle("drivers", sensitive=online, active=False)
    if online and bool(config["online_features"]):
        set_toggle("multimedia", True)
    else:
        assert_toggle("multimedia", sensitive=online, active=False)
    if not online:
        find("offline_base")
    click("next")

    next_page = find_candidates(
        ALIASES["edition"] + ALIASES["disk"],
        label="edition selection or installation disk",
        timeout=120,
    )
    if matches(next_page, ALIASES["edition"]):
        event("page", page="edition", accessible_name=name(next_page))
        dump_accessibility(evidence / "edition.txt")
        click("next")
    wait_page("disk", 120)
    disk_node = None
    disk_target = None
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline and disk_target is None:
        for item in visible_nodes():
            try:
                is_action = item.is_action() and action_count(item) > 0
            except Exception:
                is_action = False
            if not is_action or role(item) not in {"toggle button", "button"}:
                continue
            descendant = next(
                (
                    candidate
                    for candidate in walk(item, maximum=200)
                    if re.match(
                        r"^/dev/(?:vda|nvme\d+n\d+)\s+·",
                        name(candidate),
                    )
                ),
                None,
            )
            if descendant is not None:
                disk_node = descendant
                disk_target = item
                break
        if disk_target is None:
            time.sleep(0.5)
    if disk_node is None or disk_target is None:
        dump_accessibility(evidence / "disk-page.txt")
        raise UiFailure("No actionable install target disk appeared")
    if not perform_action(disk_target, 0):
        raise UiFailure("Could not select the target disk")
    find("next", timeout=30, require_enabled=True)
    event(
        "disk",
        accessible_name=name(disk_node),
        target_role=role(disk_target),
        target_name=name(disk_target),
        selection_method="atspi-action",
    )
    click("next")

    wait_page("strategy")
    filesystem = str(config["filesystem"])
    if str(config.get("storage_mode")) == "manual-small-disk":
        configure_manual_small_disk(config, evidence)
    elif str(config.get("storage_mode")) == "alongside-windows":
        from .coexistence import configure_alongside_windows

        configure_alongside_windows(config, evidence)
    elif str(config.get("storage_mode", "")).startswith("coexistence-") or str(config.get("storage_mode")) == "windows-bootnext":
        from .coexistence import configure_coexistence

        if not configure_coexistence(config, evidence):
            return
    else:
        set_toggle(filesystem, True)
        click("next")
        confirm_supported_disk_capacity(config, evidence)
        assert_automatic_disk_layout(config, evidence)
        if bool(config.get("encrypted", False)):
            configure_disk_encryption(config, evidence)
            click("next")
            wait_page("user")
        else:
            click("next")
            confirm_unencrypted_installation(evidence)
            wait_page("user")
    set_text("full_name", str(config["full_name"]))
    set_text("username", str(config["username"]))
    set_text("password", str(config["password"]))
    set_text("confirm_password", str(config["password"]))
    set_text("hostname", str(config["hostname"]))
    click("next")

    wait_page("advanced")
    assert_toggle("sudo", sensitive=True, active=False)
    assert_toggle("automatic_login", sensitive=True, active=False)
    set_toggle("sudo", bool(config["passwordless_sudo"]))
    set_toggle("automatic_login", bool(config["automatic_login"]))
    ssh_enabled = str(config["ssh"]) == "enabled"
    set_toggle("ssh", ssh_enabled)
    click("next")

    wait_page("timezone")
    click("next")
    next_page = find_candidates(
        ALIASES["software_sources"] + ALIASES["summary"],
        label="software source selection or installation summary", timeout=90,
    )
    if matches(next_page, ALIASES["software_sources"]):
        event("page", page="software_sources", accessible_name=name(next_page))
        assert_toggle("global_sources", sensitive=True, active=True)
        assert_toggle("mainland_sources", sensitive=True, active=False)
        dump_accessibility(evidence / "software-sources.txt")
        event("software-source", selection="global", method="default-verified")
        click("next")
    wait_page("summary")
    assert_summary_plan(config)
    dump_accessibility(evidence / "summary.txt")
    click_button("install")
    confirmation_dialog = (
        "manual_layout_confirmation"
        if str(config.get("storage_mode")) in ("manual-small-disk", "windows-bootnext")
        or str(config.get("storage_mode", "")).startswith(("coexistence-", "alongside-"))
        else "erase_disk_confirmation"
    )
    if confirmation_dialog == "manual_layout_confirmation":
        confirm_manual_partition_notice(evidence)
    request_dialog_focused_activation(
        confirmation_dialog,
        "confirm",
        "installer-confirm-installation",
        timeout=120,
    )
    # The presentation-first UI hides the step list until Output is opened.
    # The NavigationPage still exposes its title through accessibility.
    wait_page("progress", timeout=30)
    show_installer_output()
    try:
        wait_step_started("detect_boot_environment", timeout=60)
    except UiFailure as error:
        # Preflight or launcher failures can precede every step-status event.
        # Preserve the real executor output instead of reporting only an idle
        # first row and losing the original error.
        dump_accessibility(evidence / "failure.txt")
        output = save_executor_output()
        raise UiFailure(
            "Installer did not start its first step:\n" + output[-8000:]
        ) from error

    deadline = time.monotonic() + float(config["install_timeout_seconds"])
    while time.monotonic() < deadline:
        if (
            find_optional("failed", 0.25) is not None
            or find_optional("incomplete", 0.25) is not None
        ):
            dump_accessibility(evidence / "failure.txt")
            # A completed system with an incomplete feature is also a release
            # failure. Do not wait until the full installation timeout or
            # silently count the partial-completion banner as success.
            # on_done() schedules the terminal ERROR line on the GTK main
            # context after exposing the failure banner. Give that append one
            # event-loop turn before saving the real output page.
            time.sleep(0.5)
            output = save_executor_output()
            raise UiFailure(
                "Installer reached its failure state:\n" + output[-8000:]
            )
        if find_optional("complete", 0.25) is not None:
            dump_accessibility(evidence / "complete.txt")
            # The final page hides the scrollable executor log. Open Output
            # through the real control so the host harness
            # can verify command execution and fatal-error markers instead of
            # trusting only the green completion banner.
            output = save_executor_output()
            if "Traceback (most recent call last)" in output:
                raise UiFailure("Installer output contains a Python traceback")
            if bool(config["online_features"]) or bool(config.get("intel_media")):
                assert_step_completed("driver_step")
            if bool(config.get("intel_media")):
                assert_step_completed("intel_media_step")
            if network == "wifi":
                assert_step_completed("wifi_migration")
            # Match the old tab exactly: a fuzzy "Complete" lookup also
            # matches the new "Installation complete" status label.
            complete_tab_names = {
                semantic_name(value) for value in aliases("complete_tab")
            }
            if any(semantic_name(name(node)) in complete_tab_names
                   for node in visible_nodes()):
                click("complete_tab")
            else:
                click("output_tab")
            find("complete", timeout=120)
            event("installation-complete")
            return
    dump_accessibility(evidence / "timeout.txt")
    raise UiFailure("Timed out waiting for installation completion")


def prepare_secure_shell(evidence: Path) -> None:
    dismiss_initial_setup()
    # GNOME 50 deliberately does not register Secure Shell as a command-line
    # subpage.  The System panel exposes it through on_secure_shell_row_clicked,
    # so follow the same path a user does instead of inventing a private route.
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
    subprocess.run(
        [
            "systemd-run",
            "--user",
            "--unit=anduinos-acceptance-control-center",
            "--collect",
            "--quiet",
            "--property=StandardOutput=append:/tmp/gnome-control-center.stdout",
            "--property=StandardError=append:/tmp/gnome-control-center.stdout",
            *environment,
            "--",
            "gnome-control-center",
            "system",
        ],
        check=True,
    )
    wait_application(("gnome-control-center", "Settings", "设置"), timeout=90)
    dump_accessibility(evidence / "secure-shell-system-panel.txt")
    event("secure-shell-system-panel-ready")
__all__ = tuple(name for name in globals() if not name.startswith("__"))

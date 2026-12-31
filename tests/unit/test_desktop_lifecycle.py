"""Reboot, Btrfs rollback, and SSH recovery oracles."""

from contextlib import nullcontext

from unit.support import *  # noqa: F403
from business.desktop.rescue import _validate_rescue_pointer_trace
from assertions.guest.ui import rescue as rescue_ui
from assertions.guest.ui import session as session_ui
from assertions.guest.ui import shell as shell_ui
from assertions.guest.ui import core as ui_core


class DesktopLifecycleOracleTests(FeatureOracleCase):
    def test_restarted_restore_requires_a_distinct_boot_and_the_target_kernel(self):
        oracle = runpy.run_path(str(ROOT / "assertions/guest/btrfs_rollback_oracle.py"))
        validate = oracle["validate_restart"]
        value = {
            "schema_version": 7, "recovery_protocol_version": 3, "phase": "confirmed",
            "applying_boot_id": "11111111-1111-4111-8111-111111111111",
            "target_boot_id": "22222222-2222-4222-8222-222222222222",
            "target_kernel_release": os.uname().release,
        }
        validate(value)
        for mutation, error in (
            ({"target_boot_id": value["applying_boot_id"]}, "apply kernel"),
            ({"target_boot_id": None}, "target boot ID"),
            ({"target_kernel_release": "wrong-kernel"}, "running kernel"),
            ({"recovery_protocol_version": 2}, "disagree"),
            ({"phase": "booted-unconfirmed"}, "not confirmed"),
        ):
            with self.subTest(mutation=mutation), self.assertRaisesRegex(RuntimeError, error):
                validate(value | mutation)

    def test_legacy_restore_records_retain_their_protocol_two_contract(self):
        validate = runpy.run_path(str(ROOT / "assertions/guest/btrfs_rollback_oracle.py"))["validate_restart"]
        for schema in (4, 5, 6):
            value = {"schema_version": schema, "recovery_protocol_version": 2}
            validate(value)
            with self.subTest(schema=schema), self.assertRaisesRegex(RuntimeError, "disagree"):
                validate(value | {"recovery_protocol_version": 3})

    def test_installed_region_waits_for_chinese_shell_registration(self):
        markers = (("menu", "系统"), ("toggle button", "显示应用"))
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(session_ui, "visible_application_nodes", side_effect=[(), markers]),
            patch.object(session_ui, "role", side_effect=lambda item: item[0]),
            patch.object(session_ui, "name", side_effect=lambda item: item[1]),
            patch.object(session_ui.time, "monotonic", side_effect=[0, 1]),
            patch.object(session_ui.time, "sleep") as pause,
            patch.object(session_ui, "event") as record,
        ):
            session_ui.observe_installed_region_zh_cn(Path(directory))
        pause.assert_called_once_with(0.25)
        self.assertEqual("installed-region-zh-cn", record.call_args.args[0])

    def test_installed_region_waits_for_the_foreground_chinese_setup(self):
        system = (("menu", "系统"),)
        setup = (("frame", "AnduinOS 设置"), ("button", "开始设置"), ("label", "欢迎回家。"))
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(session_ui, "visible_application_nodes", return_value=system),
            patch.object(session_ui, "visible_nodes", side_effect=[(), (setup[0],)]),
            patch.object(session_ui, "walk", return_value=setup),
            patch.object(session_ui, "showing", return_value=True),
            patch.object(session_ui, "role", side_effect=lambda item: item[0]),
            patch.object(session_ui, "name", side_effect=lambda item: item[1]),
            patch.object(session_ui.time, "monotonic", side_effect=[0, 1]),
            patch.object(session_ui.time, "sleep") as pause,
            patch.object(session_ui, "event"),
        ):
            session_ui.observe_installed_region_zh_cn(Path(directory))
        pause.assert_called_once_with(0.25)

    def test_installed_region_still_rejects_a_persistently_english_shell(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(session_ui, "visible_application_nodes", return_value=(("menu", "System"),)),
            patch.object(session_ui, "role", side_effect=lambda item: item[0]),
            patch.object(session_ui, "name", side_effect=lambda item: item[1]),
            patch.object(session_ui.time, "monotonic", side_effect=[0, 121]),
            patch.object(session_ui, "dump_accessibility") as diagnostic,
            patch.object(session_ui, "event") as record,
        ):
            with self.assertRaisesRegex(session_ui.UiFailure, "not visibly localized"):
                session_ui.observe_installed_region_zh_cn(Path(directory))
        diagnostic.assert_called_once()
        record.assert_not_called()

    def test_rescue_center_workflow_is_offline_safe_and_shell_valid(self):
        deployment_id = "11111111-2222-4333-8444-555555555555"
        commands = []

        class Serial:
            timeout = 30

            def run(self, command, **_kwargs):
                commands.append(command)
                if "snapshots-manager-cli create" in command:
                    stdout = json.dumps({"id": deployment_id})
                elif "PRETTY_NAME" in command:
                    stdout = "AnduinOS Test\n"
                else:
                    stdout = ""
                return SimpleNamespace(stdout=stdout, returncode=0)

            def wait_for_shell(self, _timeout):
                return None

        serial = Serial()
        vm = SimpleNamespace(
            serial=serial,
            qmp=object(),
            spice_socket=Path("/tmp/rescue-test-spice.sock"),
            start=Mock(),
            stop=Mock(),
            screenshot=Mock(),
        )
        base = SimpleNamespace(
            architecture=Architecture.AMD64,
            scenario=SimpleNamespace(id="bios-online-btrfs"),
        )
        runner = object.__new__(FeatureSuiteRunner)
        runner.username = "acceptance"
        runner.password = "secret"
        runner.options = SimpleNamespace(
            firmware_delay_seconds=1,
            command_timeout_seconds=30,
            boot_timeout_seconds=120,
        )
        runner.phase_callback = Mock()
        runner.driver = SimpleNamespace(upload=Mock())
        runner._prepare_power_control = Mock(return_value=Path("/tmp/control-key"))
        runner._login_gdm_over_ssh = Mock()
        runner._ssh = Mock(return_value="poweroff-requested")
        runner._wait_for_power_transition = Mock()
        runner._wait_for_graphical_identity = Mock(return_value="graphical-user=live\n")
        restored_commands = []
        runner._ssh_eventually = Mock(
            side_effect=lambda _vm, _key, command, **_kwargs: (
                restored_commands.append(command) or "restored"
            )
        )

        with tempfile.TemporaryDirectory() as directory:
            pointer_trace = Path(directory) / "rescue-center-pointer-requests.jsonl"

            def run_ui(_vm, _command, **kwargs):
                commands.append(_command)
                self.assertEqual(pointer_trace, kwargs["request_trace"])
                with pointer_trace.open("w", encoding="utf-8") as stream:
                    for request in (
                        "rescue-select-installation",
                        "rescue-open-snapshots",
                        "rescue-select-snapshot",
                        "rescue-confirm-restore",
                    ):
                        stream.write(json.dumps({
                            "event": "host-qmp-request",
                            "kind": "click",
                            "request": request,
                            "completed": True,
                        }) + "\n")
                return SimpleNamespace(stdout="gui-restored", returncode=0)

            with (
                patch("business.desktop.rescue._power_off"),
                patch("business.desktop.rescue.boot_iso_with_debug_shell"),
                patch("business.desktop.rescue._run_with_qmp_key_requests", side_effect=run_ui),
                patch("business.desktop.rescue._retrieve_tree"),
            ):
                runner._exercise_rescue_center_offline_restore(
                    vm, base, Path(directory)
                )

        for command in [*commands, *restored_commands]:
            syntax = subprocess.run(
                ("bash", "-n"),
                input=command,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(0, syntax.returncode, syntax.stderr)
        joined = "\n".join(commands)
        self.assertIn("/usr/libexec/anduinos-rescue-center-live-helper", joined)
        self.assertNotIn("restore-snapshot", joined)
        self.assertIn("dpkg --force-depends --remove gnome-shell", joined)
        self.assertIn("rescue-center-offline-restore", joined)
        self.assertIn("--system-name 'AnduinOS Test'", joined)
        self.assertIn("home data must survive rescue", "\n".join(restored_commands))
        runner.driver.upload.assert_called_once()
        vm.start.assert_any_call(attach_iso=True, phase="rescue-live")
        vm.start.assert_any_call(attach_iso=False, phase="rescue-damaged-boot")
        vm.start.assert_any_call(attach_iso=False, phase="rescue-restored")
        runner._login_gdm_over_ssh.assert_called_once_with(
            vm, Path("/tmp/control-key"), timeout=120
        )
        self.assertEqual(2, vm.stop.call_count)

    def test_rescue_gdm_login_uses_ssh_after_debug_serial_disappears(self):
        runner = object.__new__(FeatureSuiteRunner)
        runner.username = "acceptance"
        runner.password = "secret"
        runner._ssh = Mock(
            side_effect=["", "graphical-user=ready\n"]
        )
        qmp = SimpleNamespace(
            send_key=Mock(),
            type_text=Mock(),
        )
        # The UART remains connected after its debug shell disappears.
        vm = SimpleNamespace(
            qmp=qmp, serial=SimpleNamespace(capture_output=nullcontext)
        )
        with patch("business.desktop.lifecycle.time.sleep"):
            runner._login_gdm_over_ssh(vm, Path("/tmp/key"), timeout=120)
        qmp.send_key.assert_any_call("ret")
        qmp.type_text.assert_called_once_with("secret", interval=0.06)
        self.assertIn("wayland-[0-9]", runner._ssh.call_args.args[2])

    def test_rescue_center_requires_every_real_pointer_action(self):
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "trace.jsonl"
            trace.write_text(json.dumps({
                "event": "host-qmp-request",
                "kind": "click",
                "request": "rescue-select-installation",
                "completed": True,
            }) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(TestFailure, "required real pointer"):
                _validate_rescue_pointer_trace(trace)

    def test_panel_remove_retries_only_when_real_context_menu_is_absent(self):
        launcher = object()
        item = object()
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.object(shell_ui, "dismiss_initial_setup"),
                patch.object(
                    shell_ui, "_wait_taskbar_fixture",
                    side_effect=[launcher, launcher, None],
                ),
                patch.object(shell_ui, "request_node_click") as pointer,
                patch.object(
                    shell_ui, "_wait_shell_named",
                    side_effect=[shell_ui.UiFailure("menu absent"), [item]],
                ),
                patch.object(shell_ui, "name", return_value="从任务栏中移除"),
                patch.object(shell_ui, "dump_accessibility"),
                patch.object(
                    shell_ui, "activate_shell_context_action",
                    return_value="从任务栏中移除",
                ),
                patch.object(shell_ui, "event"),
            ):
                shell_ui.exercise_panel_remove(Path(directory))
        self.assertEqual(2, pointer.call_count)
        self.assertEqual(
            ["panel-remove-context", "panel-remove-context-retry"],
            [call.args[1] for call in pointer.call_args_list],
        )

    def test_rescue_center_guest_driver_follows_new_pages_and_requires_safety_default(self):
        labels = []
        clicks = []
        installer = {"seen": False, "visible": False, "closed": False}
        frame = ("frame", "AnduinOS Installer")

        def find(candidates, **_kwargs):
            labels.append(candidates[0])
            if candidates[0] == "Welcome to AnduinOS":
                installer.update(seen=True, visible=True)
            elif candidates[0] == "Find the system you want to repair" and not installer["seen"]:
                # Autostart finishes after the initial accessibility scan.
                installer["visible"] = True
            return candidates[0]

        def close(_node, _index):
            self.assertEqual("Close", _node)
            installer["visible"] = False
            return True

        def wait_closed(_key, **_kwargs):
            self.assertFalse(installer["visible"])
            installer["closed"] = True

        def click(_node, request, **_kwargs):
            self.assertTrue(installer["closed"], "The Live installer still blocks the rescue pointer")
            clicks.append(request)

        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.object(rescue_ui, "visible_nodes", side_effect=lambda: (frame,) if installer["visible"] else ()),
                patch.object(rescue_ui, "role", side_effect=lambda item: item[0]),
                patch.object(rescue_ui, "name", side_effect=lambda item: item[1]),
                patch.object(rescue_ui, "perform_action", side_effect=close),
                patch.object(rescue_ui, "wait_absent", side_effect=wait_closed),
                patch.object(rescue_ui, "find_candidates", side_effect=find),
                patch.object(rescue_ui, "request_node_click", side_effect=click),
                patch.object(rescue_ui, "_rescue_window_origin", return_value=(0, 0)),
                patch.object(rescue_ui, "_scroll_rescue_target_into_view"),
                patch.object(rescue_ui, "_ancestor_containing", return_value="snapshot row"),
                patch.object(rescue_ui, "_named_descendant", side_effect=lambda _parent, text, *_args: text),
                patch.object(rescue_ui, "checked", return_value=True),
                patch.object(rescue_ui, "dump_accessibility"),
                patch.object(rescue_ui, "event"),
            ):
                rescue_ui.restore_offline_system("AnduinOS Test", "Baseline", Path(directory))

        self.assertIn("Find the system you want to repair", labels)
        self.assertIn("Welcome to AnduinOS", labels)
        self.assertIn("Open Snapshots & restore page", labels)
        self.assertEqual(clicks, [
            "rescue-select-installation", "rescue-open-snapshots",
            "rescue-select-snapshot", "rescue-confirm-restore",
        ])

        installer.update(seen=False, visible=False, closed=False)
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.object(rescue_ui, "visible_nodes", side_effect=lambda: (frame,) if installer["visible"] else ()),
                patch.object(rescue_ui, "role", side_effect=lambda item: item[0]),
                patch.object(rescue_ui, "name", side_effect=lambda item: item[1]),
                patch.object(rescue_ui, "perform_action", side_effect=close),
                patch.object(rescue_ui, "wait_absent", side_effect=wait_closed),
                patch.object(rescue_ui, "find_candidates", side_effect=find),
                patch.object(rescue_ui, "request_node_click", side_effect=click),
                patch.object(rescue_ui, "_rescue_window_origin", return_value=(0, 0)),
                patch.object(rescue_ui, "_scroll_rescue_target_into_view"),
                patch.object(rescue_ui, "_ancestor_containing", return_value="snapshot row"),
                patch.object(rescue_ui, "_named_descendant", side_effect=lambda _parent, text, *_args: text),
                patch.object(rescue_ui, "checked", return_value=False),
            ):
                with self.assertRaisesRegex(rescue_ui.UiFailure, "not enabled by default"):
                    rescue_ui.restore_offline_system("AnduinOS Test", "Baseline", Path(directory))

    def test_rescue_pointer_maps_gtk_window_coordinates_to_screen(self):
        window = SimpleNamespace(x=0, y=0, width=900, height=640)
        compositor = SimpleNamespace(x=165, y=31, width=950, height=690)
        row = SimpleNamespace(x=32, y=211, width=836, height=56)
        frame = SimpleNamespace(get_extents=Mock(return_value=window))
        shell_window = SimpleNamespace(get_extents=Mock(return_value=compositor))
        target = SimpleNamespace(get_extents=Mock(return_value=row))
        with (
            patch.object(rescue_ui, "role", return_value="frame"),
            patch.object(rescue_ui, "walk", return_value=(shell_window,)),
            patch.object(rescue_ui, "desktop"),
            patch.object(rescue_ui, "name", return_value="Wayland window"),
            patch.object(rescue_ui, "owning_application", return_value="gnome-shell"),
            patch.object(ui_core, "event") as record,
            patch.object(ui_core, "name", return_value="AnduinOS 2.0.3"),
            patch.object(ui_core, "role", return_value="list item"),
            patch.object(ui_core, "owning_application", return_value="python3"),
        ):
            origin = rescue_ui._rescue_window_origin(frame)
            ui_core.request_node_click(target, "rescue-select-installation", window_origin=origin)
        self.assertEqual((190, 56), origin)
        self.assertEqual(640, record.call_args.kwargs["x_px"])
        self.assertEqual(295, record.call_args.kwargs["y_px"])

    def test_rescue_scrolls_offscreen_snapshot_action_before_click(self):
        window = SimpleNamespace(x=0, y=0, width=900, height=640)
        hidden = SimpleNamespace(x=32, y=735, width=836, height=56)
        visible = SimpleNamespace(x=32, y=535, width=836, height=56)
        frame = SimpleNamespace(get_extents=Mock(return_value=window))
        target = SimpleNamespace(
            get_parent=Mock(return_value=frame),
            get_extents=Mock(return_value=hidden),
        )
        requests = []

        def record(kind, **values):
            requests.append((kind, values))
            target.get_extents.return_value = visible

        with (
            patch.object(rescue_ui, "role", side_effect=lambda item: "frame" if item is frame else "list item"),
            patch.object(rescue_ui, "name", return_value="Manage Btrfs snapshots"),
            patch.object(rescue_ui, "_rescue_window_origin", return_value=(190, 56)),
            patch.object(rescue_ui, "event", side_effect=record),
        ):
            rescue_ui._scroll_rescue_target_into_view(target)
        self.assertEqual("qmp-scroll", requests[0][0])
        self.assertEqual(640, requests[0][1]["x_px"])
        self.assertEqual(376, requests[0][1]["y_px"])
        self.assertEqual(4, requests[0][1]["steps"])

    def test_rescue_modal_confirm_button_maps_from_dialog_to_screen(self):
        dialog = SimpleNamespace(
            get_extents=Mock(return_value=SimpleNamespace(width=432, height=262)),
        )
        shell_dialog = SimpleNamespace(
            get_extents=Mock(return_value=SimpleNamespace(
                x=399, y=221, width=482, height=312,
            )),
        )
        button = SimpleNamespace(
            get_parent=Mock(return_value=dialog),
            get_extents=Mock(return_value=SimpleNamespace(
                x=222, y=194, width=190, height=44,
            )),
        )
        with (
            patch.object(rescue_ui, "role", side_effect=lambda item: "dialog" if item is dialog else "button"),
            patch.object(rescue_ui, "walk", return_value=(shell_dialog,)),
            patch.object(rescue_ui, "desktop"),
            patch.object(rescue_ui, "name", return_value="Wayland window"),
            patch.object(rescue_ui, "owning_application", return_value="gnome-shell"),
            patch.object(ui_core, "event") as record,
        ):
            origin = rescue_ui._rescue_window_origin(button)
            ui_core.request_node_click(button, "rescue-confirm-restore", window_origin=origin)
        self.assertEqual((424, 246), origin)
        self.assertEqual(741, record.call_args.kwargs["x_px"])
        self.assertEqual(462, record.call_args.kwargs["y_px"])

    def test_factory_network_isolation_survives_every_qemu_command(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vm = QemuVm(QemuConfig(
                architecture=Architecture.AMD64, firmware=Firmware.BIOS,
                network=Network.ONLINE, memory_mib=4096, cpus=2, disk_gib=40,
                ssh_forward_port=2222, iso=root / "test.iso", disk=root / "overlay.qcow2",
                variables=None, firmware_selection=None, artifacts=root,
                qemu_binary="qemu-system-x86_64", acceleration="tcg", restrict_network=True,
            ))
            with tempfile.TemporaryDirectory() as runtime:
                vm._runtime = SimpleNamespace(name=runtime)
                for _boot in range(3):
                    command = vm.command(attach_iso=False)
                    self.assertEqual("user,id=net0,restrict=on,hostfwd=tcp:127.0.0.1:2222-:22",
                                     command[command.index("-netdev") + 1])
                vm._runtime = None

    def test_factory_workload_oracle_rejects_remaining_files_and_history(self):
        module = runpy.run_path(str(ROOT / "assertions/guest/factory_reset_workload.py"))
        verify = module["verify"]
        with tempfile.TemporaryDirectory() as directory:
            store = Path(directory)
            home_file = store / "home/user/document"
            home_file.parent.mkdir(parents=True)
            home_file.write_text("original")
            # The erase case checks physical history, not merely a list entry.
            history = store / "personal/snapshots/personal"
            history.mkdir(parents=True)
            records = store / "rollback-history"
            records.mkdir()
            for index in range(2):
                (records / f"{index}.json").write_text(json.dumps({
                    "target_deployment_id": "factory", "created_at": str(index),
                    "phase": "confirmed", "failure": None, "reset_home": index == 1, "schema_version": 4,
                    "recovery_protocol_version": 2,
                }))
            workload = {"version": "test", "sha256": "checksum", "boot_id": "previous-boot",
                        "factory_root_id": "factory", "personal_snapshot_id": "personal",
                        "files": {str(home_file): "original"}}
            def run(*args):
                return "install ok installed" if "-f=${Status}" in args else "test"
            with patch.dict(verify.__globals__, STORE=store, run=run, digest=lambda _: "checksum"):
                with self.assertRaisesRegex(RuntimeError, "survived erasure"):
                    verify([workload, workload], True)
                home_file.unlink()
                with self.assertRaisesRegex(RuntimeError, "snapshot history"):
                    verify([workload, workload], True)
                history.rmdir()
                with patch("sys.stdout", new_callable=io.StringIO) as output:
                    verify([workload, workload], True)
                self.assertIn("gnome-clocks=restored-and-runnable", output.getvalue())

    def test_new_factory_workload_requires_retained_browsable_history(self):
        module = runpy.run_path(str(ROOT / "assertions/guest/factory_reset_workload.py"))
        verify = module["verify"]
        with tempfile.TemporaryDirectory() as directory:
            store = Path(directory)
            history = store / "personal/snapshots/personal/home/acceptance-test-user"
            history.mkdir(parents=True)
            saved = history / "document"
            saved.write_text("original")
            metadata = store / "personal/metadata"
            metadata.mkdir()
            (metadata / "personal.json").write_text("{}")
            records = store / "rollback-history"
            records.mkdir()
            for index in range(2):
                (records / f"{index}.json").write_text(json.dumps({
                    "schema_version": 5, "target_deployment_id": "factory", "created_at": str(index),
                    "recovery_protocol_version": 2,
                    "phase": "confirmed", "failure": None, "reset_home": index == 1,
                    "home_only": False, "fallback_home_snapshot_id": "safety" if index else None,
                }))
            workload = {"version": "test", "sha256": "checksum", "boot_id": "previous-boot",
                        "factory_root_id": "factory", "personal_snapshot_id": "personal",
                        "files": {"/home/acceptance-test-user/document": "original"}}
            def run(*args):
                if args[0] == "runuser":
                    return '[{"name":"document"}]'
                return "install ok installed" if "-f=${Status}" in args else "test"
            with patch.dict(verify.__globals__, STORE=store, run=run, digest=lambda _: "checksum"), \
                 patch("pwd.getpwnam", return_value=SimpleNamespace(pw_uid=1000)), \
                 patch("os.path.lexists", return_value=False):
                with patch("sys.stdout", new_callable=io.StringIO) as output:
                    verify([workload, workload], True)
                self.assertIn("rolled-back-history-preserved", output.getvalue())
                saved.write_text("damaged")
                with self.assertRaisesRegex(RuntimeError, "lost its saved contents"):
                    verify([workload, workload], True)
                saved.unlink()
                with self.assertRaises(FileNotFoundError):
                    verify([workload, workload], True)

    def test_factory_repeat_preparation_is_valid_shell_without_host_mutation(self):
        runner = object.__new__(FeatureSuiteRunner)
        runner.username = "test-user"
        runner.driver = SimpleNamespace(upload=Mock())
        runner._prepare_power_control = Mock(return_value=Path("unused-key"))
        serial = Mock()
        serial.run.side_effect = [None, RuntimeError("capture preparation")]
        vm = SimpleNamespace(serial=serial, qmp=Mock())
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(RuntimeError, "capture preparation"):
                runner._exercise_factory_reset(
                    vm, object(), Path(directory), suite_id="factory-reset-repeat-preserve",
                    erase_home=False, interrupt_after_apply=False, workloads=[],
                )
        preparation = serial.run.call_args.args[0]
        syntax = subprocess.run(("bash", "-n"), input=preparation,
                                text=True, capture_output=True)
        self.assertEqual(0, syntax.returncode, syntax.stderr)
        self.assertIn("prepare --home", preparation)
        self.assertLess(preparation.index("prepare --home"), preparation.index("CreatePersonalSnapshot"))
        self.assertIn("busctl --system --timeout=180 --json=short call", preparation)
        self.assertIn(".data[0] | booleans | tostring", preparation)
        self.assertIn(".data[1] | fromjson | .id", preparation)

    def test_factory_repeat_uses_one_vm_and_passes_first_round_evidence_to_second(self):
        runner = object.__new__(FeatureSuiteRunner)
        vm = SimpleNamespace(config=SimpleNamespace(restrict_network=True), stop=Mock())
        base = object()
        rounds = []

        def exercise(actual_vm, actual_base, artifacts, **kwargs):
            self.assertIs(actual_vm, vm)
            self.assertIs(actual_base, base)
            self.assertTrue(artifacts.is_dir())
            self.assertFalse(kwargs["interrupt_after_apply"])
            rounds.append((kwargs["erase_home"], list(kwargs["workloads"])))
            kwargs["workloads"].append({"round": artifacts.name})

        runner._exercise_factory_reset = exercise
        with tempfile.TemporaryDirectory() as directory:
            runner._exercise_factory_reset_repeat(vm, base, Path(directory))
        self.assertEqual([(False, []), (True, [{"round": "preserve"}])], rounds)
        vm.stop.assert_called_once()

    def test_factory_repeat_refuses_unrestricted_network(self):
        runner = object.__new__(FeatureSuiteRunner)
        vm = SimpleNamespace(config=SimpleNamespace(restrict_network=False))
        runner._exercise_factory_reset = Mock()
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(TestFailure, "network isolation"):
                runner._exercise_factory_reset_repeat(vm, object(), Path(directory))
        runner._exercise_factory_reset.assert_not_called()

    def test_factory_reset_oracle_distinguishes_all_three_outcomes(self):
        passing = "\n".join(
            (
                "root-sentinel=absent",
                "home-sentinel=present",
                "home-history=present",
                "factory-root=healthy",
                "factory-home=healthy",
                "recovery-pending=absent",
                "btrfs-staging-roots=absent",
                "factory-transaction=confirmed",
                "factory-reset-health=ok",
            )
        )
        _validate_factory_reset_health(
            passing,
            root_present=False,
            home_present=True,
            personal_history_present=True,
            transaction="confirmed",
        )
        with self.assertRaisesRegex(TestFailure, "home-sentinel=absent"):
            _validate_factory_reset_health(
                passing,
                root_present=False,
                home_present=False,
                personal_history_present=False,
                transaction="confirmed",
            )

    def test_factory_reset_health_command_is_valid_and_self_contained(self):
        common = dict(
            root_sentinel="/etc/root-sentinel",
            home_sentinel="/home/user/home-sentinel",
            personal_snapshot_id="11111111-1111-4111-8111-111111111111",
            factory_root_id="22222222-2222-4222-8222-222222222222",
            factory_home_id="33333333-3333-4333-8333-333333333333",
            root_present=False,
            home_present=False,
            personal_history_present=False,
        )
        confirmed = FeatureSuiteRunner._factory_reset_health_command(
            **common,
            transaction="confirmed",
        )
        reverted = FeatureSuiteRunner._factory_reset_health_command(
            **common,
            transaction="reverted",
        )
        for command in (confirmed, reverted):
            syntax = subprocess.run(
                ("bash", "-n"),
                input=command,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                check=False,
            )
            self.assertEqual(0, syntax.returncode, syntax.stdout)
            self.assertIn("factory-root=healthy", command)
            self.assertIn("factory-home=healthy", command)
            self.assertIn(".pending", command)
            self.assertNotIn("/usr/local/sbin/anduinos-acceptance", command)
        self.assertIn("confirm.service", confirmed)
        self.assertNotIn("confirm.service", reverted)

    def test_factory_reset_power_loss_waits_for_durable_apply_and_revert(self):
        source = inspect.getsource(FeatureSuiteRunner._exercise_factory_reset)
        apply = source.index("booted-unconfirmed-recorded")
        cut = source.index("vm.stop()", apply)
        restart = source.index("vm.start", cut)
        reverted = source.index("_revert_checkpoint_probe_command(protocol)", restart)
        self.assertLess(apply, cut)
        self.assertLess(cut, restart)
        self.assertLess(restart, reverted)

    def test_spice_guest_agent_cannot_stall_reboot_for_the_vendor_timeout(self):
        script = (
            ROOT.parent
            / "mods/84-spice-vdagent-shutdown/install.sh"
        ).read_text(encoding="utf-8")
        self.assertIn("spice-vdagent", script)
        self.assertIn(
            "/etc/systemd/system/spice-vdagentd.service.d",
            script,
        )
        self.assertIn("TimeoutStopSec=15s", script)
        self.assertIn('judge "Bound SPICE guest-agent shutdown latency"', script)
        self.assertNotIn("dpkg-query", script)
        self.assertNotIn("grep", script)
        self.assertNotIn("/usr/lib/systemd/system/spice-vdagentd.service <<", script)

    def test_ordinary_reboot_oracle_rejects_a_reused_boot_id(self):
        _validate_distinct_boot_ids("first", "second")
        with self.assertRaisesRegex(TestFailure, "distinct boot ID"):
            _validate_distinct_boot_ids("same", "same")

    def test_rime_oracle_rejects_wrong_committed_text(self):
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory) / "rime.json"
            evidence.write_text(
                '{"expected":"你好","observed":"你号","exact":false}\n',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(TestFailure, "exact committed text"):
                _validate_rime_evidence(evidence, "你好")
            evidence.write_text(
                '{"expected":"你好","observed":"你好","exact":true}\n',
                encoding="utf-8",
            )
            _validate_rime_evidence(evidence, "你好")

    def test_btrfs_oracle_rejects_a_surviving_root_sentinel(self):
        passing = "\n".join(
            (
                "docker=absent",
                "root-sentinel=absent",
                "home-sentinel=present",
                "dpkg=ok",
                "apt=ok",
                "boot-artifacts=ok",
                "btrfs-default-subvolume=unchanged",
                "btrfs-staging-roots=absent",
                "recovery-grubenv=empty",
                "confirm-service=success",
                "recovery-pending=absent",
                "rollback-history=confirmed",
                "deployments-ready=target-and-fallback",
                "deployment-roots=verified",
                "active-root=selected-target",
                "snapshot-state=ok",
                "rollback-health=ok",
            )
        )
        _validate_rollback_health(passing)
        with self.assertRaisesRegex(TestFailure, "root-sentinel=absent"):
            _validate_rollback_health(
                passing.replace("root-sentinel=absent", "root-sentinel=present")
            )

    def test_btrfs_postboot_health_uses_fixed_privileged_helpers(self):
        command = FeatureSuiteRunner._rollback_health_command(
            "/etc/root-sentinel",
            "/home/user/home-sentinel",
            "11111111-1111-4111-8111-111111111111",
        )
        self.assertIn(
            "sudo -n /usr/local/sbin/anduinos-acceptance-package-health",
            command,
        )
        self.assertIn(
            "sudo -n /usr/local/sbin/anduinos-acceptance-boot-health",
            command,
        )
        self.assertIn(
            "sudo -n /usr/local/sbin/anduinos-acceptance-rollback-state",
            command,
        )
        self.assertNotIn("apt-get check", command)
        self.assertNotIn("grub-script-check", command)

    def test_btrfs_postboot_waits_until_graphical_boot_is_really_ready(self):
        command = FeatureSuiteRunner._graphical_boot_ready_command()
        self.assertIn("graphical.target", command)
        self.assertIn("gdm", command)

        runner = object.__new__(FeatureSuiteRunner)
        runner._ssh = Mock(
            side_effect=(
                TestFailure("Feature SSH control failed with 3"),
                "graphical-ready\n",
            )
        )
        with patch("business.desktop.time.sleep"):
            output = runner._ssh_eventually(
                SimpleNamespace(serial=SimpleNamespace(capture_output=nullcontext)),
                Path("control-key"), command, timeout=60
            )
        self.assertEqual("graphical-ready\n", output)
        self.assertEqual(2, runner._ssh.call_count)

    def test_ordinary_reboot_reuses_the_graphical_boot_readiness_gate(self):
        source = _source_tree(ROOT / "business/desktop")
        body = source.split("def _exercise_ordinary_reboot", 1)[1].split(
            "def _exercise_account_add_user", 1
        )[0]
        reboot_start = body.index('vm.start(attach_iso=False, phase="lifecycle-reboot")')
        post_reboot = body[reboot_start:]
        self.assertIn("self._graphical_boot_ready_command()", post_reboot)
        self.assertNotIn('key,\n            "true",', post_reboot)

    def test_snapshot_restore_confirmation_accepts_exact_locale_variants(self):
        source = _source_tree(ROOT / "assertions/guest/ui")
        body = source.split("def arm_snapshot_restore", 1)[1].split(
            "def verify_font_rendering", 1
        )[0]
        self.assertIn('f"Roll Back to {title}?"', body)
        self.assertIn('f"回滚到 {title}？"', body)
        self.assertIn("confirmation = find_candidates(", body)
        self.assertIn('"snapshot-rollback-confirmation"', body)
        click = body.index('"snapshot-rollback-click"')
        confirmation = body.index("confirmation = find_candidates(")
        self.assertLess(click, confirmation)
        self.assertIn(
            '_authenticate_snapshot_polkit_if_present("preflight")',
            body[click:confirmation],
        )
        self.assertIn(
            '_authenticate_snapshot_polkit_if_present("prepare-restart")',
            body[confirmation:],
        )

    def test_home_recovery_tab_supports_v13_user_data_listbox_and_legacy_button(self):
        import importlib
        import types

        fake_atspi = types.SimpleNamespace(
            CoordType=types.SimpleNamespace(WINDOW=0, SCREEN=1),
            StateType=types.SimpleNamespace(
                SHOWING=0, VISIBLE=1, SENSITIVE=2, ENABLED=3, CHECKED=4, FOCUSED=5,
                EXPANDED=6, SELECTED=7, ACTIVE=8,
            ),
            KeySynthType=types.SimpleNamespace(SYM=0, PRESSRELEASE=1, STRING=2),
        )
        fake_gi = types.SimpleNamespace(require_version=lambda *_a, **_kw: None)
        fake_repo = types.SimpleNamespace(Atspi=fake_atspi)
        with patch.dict(
            sys.modules,
            {"gi": fake_gi, "gi.repository": fake_repo},
        ):
            files_mod = importlib.import_module("assertions.guest.ui.files")
            files_mod = importlib.reload(files_mod)

        self.assertEqual(
            files_mod.HOME_RECOVERY_TAB_CANDIDATES,
            ("User Data", "用户数据", "Personal Files Recovery", "恢复个人文件"),
        )

        # Case 1: Glass Card v1.3 native Gtk.ListBox -> ListBoxRow -> Label
        listbox = Mock()
        listbox.get_parent.return_value = None
        listbox.is_selection.return_value = True
        listbox.select_child.return_value = True
        row = Mock()
        row.get_parent.return_value = listbox
        row.is_selection.return_value = False
        row.get_index_in_parent.return_value = 1
        label = Mock()
        label.get_parent.return_value = row
        label.is_selection.return_value = False

        with patch.object(files_mod, "perform_action") as perform_action:
            self.assertTrue(files_mod._activate_sidebar_item(label))
            listbox.select_child.assert_called_once_with(1)
            perform_action.assert_not_called()

        # Case 2: Legacy Gtk.Button sidebar without Atspi.Selection parent
        legacy_button = Mock()
        legacy_button.get_parent.return_value = None
        legacy_button.is_selection.return_value = False
        with (
            patch.object(files_mod, "actionable", return_value=legacy_button) as actionable,
            patch.object(files_mod, "perform_action", return_value=True) as perform_action,
        ):
            self.assertTrue(files_mod._activate_sidebar_item(legacy_button))
            actionable.assert_called_once_with(legacy_button)
            perform_action.assert_called_once_with(legacy_button, 0)

    def test_store_search_release_check_physically_drops_the_qemu_nic(self):
        runner = object.__new__(FeatureSuiteRunner)
        runner.username = "anduinostest"
        runner._run_shell_driver = Mock()
        serial = Mock()
        serial.run.side_effect = [
            SimpleNamespace(
                stdout=(
                    "qmp-link=nic0-down\ninterface=enp1s0\n"
                    "carrier=0\noperstate=down\n"
                )
            ),
            SimpleNamespace(
                stdout=(
                    "has-app-center=no\nhas-gnome-software=yes\n"
                    "store-backend=gnome-software\n"
                )
            ),
        ]
        qmp = Mock()
        vm = SimpleNamespace(qmp=qmp, serial=serial)
        base = SimpleNamespace(scenario=SimpleNamespace(id="bios-online-btrfs"))
        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            runner._exercise_store_search(vm, base, artifacts)
            evidence = (artifacts / "store-search-network-isolation.txt").read_text()
            backend_ev = (artifacts / "store-search-backend.txt").read_text()

        qmp.set_link.assert_called_once_with("nic0", up=False)
        self.assertIn("carrier=0", evidence)
        self.assertIn("store-backend=gnome-software", backend_ev)
        command = serial.run.call_args_list[0].args[0]
        self.assertIn("/sys/class/net", command)
        syntax = subprocess.run(
            ("bash", "-n"),
            input=command,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(0, syntax.returncode, syntax.stderr)
        runner._run_shell_driver.assert_called_once()
        self.assertEqual("Inkscape", runner._run_shell_driver.call_args.kwargs["expected"])

    def test_store_search_uses_app_center_search_provider2_boxes_when_installed(self):
        runner = object.__new__(FeatureSuiteRunner)
        runner.username = "anduinostest"
        runner._run_shell_driver = Mock()
        serial = Mock()
        serial.run.side_effect = [
            SimpleNamespace(
                stdout=(
                    "qmp-link=nic0-down\ninterface=enp1s0\n"
                    "carrier=0\noperstate=down\n"
                )
            ),
            SimpleNamespace(
                stdout=(
                    "has-app-center=yes\nhas-gnome-software=no\n"
                    "store-backend=app-center\n"
                )
            ),
            SimpleNamespace(
                returncode=0,
                stdout=(
                    "dbus-ids=(['org.gnome.Boxes'],)\n"
                    "dbus-metas=([{'id': <'org.gnome.Boxes'>, 'name': <'GNOME Boxes'>}],)\n"
                    "app-center-dbus-search=passed\n"
                ),
            ),
        ]
        qmp = Mock()
        vm = SimpleNamespace(qmp=qmp, serial=serial)
        base = SimpleNamespace(scenario=SimpleNamespace(id="uefi-sb-online-btrfs"))
        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            runner._exercise_store_search(vm, base, artifacts)
            dbus_ev = (artifacts / "app-center-dbus-search.txt").read_text()

        qmp.set_link.assert_called_once_with("nic0", up=False)
        self.assertIn("app-center-dbus-search=passed", dbus_ev)
        dbus_cmd = serial.run.call_args_list[2].args[0]
        self.assertIn("com.anduinos.AppCenter.SearchProvider", dbus_cmd)
        self.assertIn("org.gnome.Boxes", dbus_cmd)
        runner._run_shell_driver.assert_called_once()
        kwargs = runner._run_shell_driver.call_args.kwargs
        self.assertEqual("GNOME Boxes", kwargs["expected"])
        self.assertEqual("boxes", kwargs["query"])
        self.assertEqual({"store-search-text": "boxes"}, kwargs["text_inputs"])

    def test_btrfs_privileged_state_helper_is_valid_and_checks_recovery_invariants(self):
        commands = []

        def run(command, **_kwargs):
            commands.append(command)
            return SimpleNamespace(stdout="")

        runner = object.__new__(FeatureSuiteRunner)
        runner.username = "test-user"
        runner.btrfs_rollback_oracle = (
            ROOT / "assertions/guest/btrfs_rollback_oracle.py"
        )
        runner._ssh_eventually = lambda *_args, **_kwargs: "ready"
        vm = SimpleNamespace(
            serial=SimpleNamespace(
                upload=lambda *_args, **_kwargs: None,
                run=run,
            )
        )
        with tempfile.TemporaryDirectory() as directory, patch(
            "business.desktop.subprocess.run"
        ):
            runner._prepare_power_control(vm, Path(directory), "/run/feature")

        payload = commands[0]
        marker = (
            "cat > /usr/local/sbin/anduinos-acceptance-rollback-state "
            "<<'EOF'\n"
        )
        helper = payload.split(marker, 1)[1].split("\nEOF\n", 1)[0] + "\n"
        syntax = subprocess.run(
            ("bash", "-n"),
            input=helper,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        self.assertEqual(0, syntax.returncode, syntax.stdout)
        for contract in (
            "btrfs subvolume get-default /",
            "@root\\.snapshots-manager-(old|new)-",
            "/boot/efi/EFI/anduinos/btrfs-snapshots-manager-grubenv",
            "anduinos-btrfs-snapshots-manager-confirm.service",
            "btrfs_rollback_oracle.py",
            '"$expected_target"',
        ):
            self.assertIn(contract, helper)
        self.assertNotIn("snapshots-manager-cli status", helper)

    def test_rescue_state_helper_is_valid_and_privileged(self):
        commands = []

        def run(command, **_kwargs):
            commands.append(command)
            return SimpleNamespace(stdout="")

        runner = object.__new__(FeatureSuiteRunner)
        runner.username = "test-user"
        runner.btrfs_rollback_oracle = (
            ROOT / "assertions/guest/btrfs_rollback_oracle.py"
        )
        runner._ssh_eventually = lambda *_args, **_kwargs: "ready"
        vm = SimpleNamespace(
            serial=SimpleNamespace(
                upload=lambda *_args, **_kwargs: None,
                run=run,
            )
        )
        with tempfile.TemporaryDirectory() as directory, patch(
            "business.desktop.subprocess.run"
        ):
            runner._prepare_power_control(vm, Path(directory), "/run/feature")

        payload = commands[0]
        marker = (
            "cat > /usr/local/sbin/anduinos-acceptance-rescue-state "
            "<<'EOF'\n"
        )
        helper = payload.split(marker, 1)[1].split("\nEOF\n", 1)[0] + "\n"
        syntax = subprocess.run(
            ("bash", "-n"),
            input=helper,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        self.assertEqual(0, syntax.returncode, syntax.stdout)
        self.assertIn("store=/.snapshots/anduinos-btrfs-snapshots-manager", helper)
        self.assertIn("$store/history/system-lineage.json", helper)
        self.assertIn("offline-transactions/pending.json", helper)
        self.assertIn("pre-rollback", helper)
        self.assertIn(
            "/usr/local/sbin/anduinos-acceptance-rescue-state\\n'",
            payload,
        )

    def test_btrfs_protected_state_oracle_rejects_a_broken_fallback(self):
        target = "11111111-1111-4111-8111-111111111111"
        fallback = "22222222-2222-4222-8222-222222222222"
        target_snapshot = "33333333-3333-4333-8333-333333333333"
        fallback_snapshot = "44444444-4444-4444-8444-444444444444"
        digest = "a" * 64
        oracle = ROOT / "assertions/guest/btrfs_rollback_oracle.py"

        def deployment(identifier, kind, snapshot):
            return {
                "schema_version": 1,
                "id": identifier,
                "parent_id": None,
                "kind": kind,
                "state": "ready",
                "created_at": "2026-08-18T00:00:00Z",
                "title": "Acceptance fixture",
                "reason": "Failure-injection fixture",
                "snapshot_uuid": snapshot,
                "snapshot_parent_uuid": None,
                "kernel_release": "7.0.0-test",
                "initramfs_sha256": digest,
                "boot_artifact_sha256": digest,
                "dpkg_status_sha256": digest,
                "mok_certificate_sha256": None,
                "pinned": False,
                "failure": None,
            }

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = root / "store"
            metadata = store / "metadata"
            history = store / "rollback-history"
            transactions = store / "transactions"
            target_root = store / "deployments" / target / "root"
            fallback_root = store / "deployments" / fallback / "root"
            current_root = root / "current-root"
            for path in (
                metadata,
                history,
                transactions,
                target_root,
                fallback_root,
                current_root,
            ):
                path.mkdir(parents=True, exist_ok=True)
            target_record = deployment(target, "manual", target_snapshot)
            fallback_record = deployment(fallback, "pre-rollback", fallback_snapshot)
            (metadata / f"{target}.json").write_text(
                json.dumps(target_record), encoding="utf-8"
            )
            fallback_path = metadata / f"{fallback}.json"
            fallback_path.write_text(json.dumps(fallback_record), encoding="utf-8")
            (history / "55555555-5555-4555-8555-555555555555.json").write_text(
                json.dumps(
                    {
                        "schema_version": 4,
                        "reset_home": False,
                        "factory_home_snapshot_id": None,
                        "factory_home_snapshot_uuid": None,
                        "id": "55555555-5555-4555-8555-555555555555",
                        "target_deployment_id": target,
                        "fallback_deployment_id": fallback,
                        "phase": "confirmed",
                        "recovery_protocol_version": 2,
                        "root_filesystem_uuid": "66666666-6666-4666-8666-666666666666",
                        "kernel_release": "7.0.0-test",
                        "recovery_kernel_sha256": digest,
                        "recovery_initramfs_sha256": digest,
                        "recovery_confirm_sha256": digest,
                        "failure": None,
                    }
                ),
                encoding="utf-8",
            )
            fake_btrfs = root / "fake-btrfs"
            mapping = {
                str(target_root): target_snapshot,
                str(fallback_root): fallback_snapshot,
            }
            fake_btrfs.write_text(
                "#!/usr/bin/python3\n"
                "import sys\n"
                f"mapping = {mapping!r}\n"
                f"current = {str(current_root)!r}\n"
                f"parent = {target_snapshot!r}\n"
                "path = sys.argv[-1]\n"
                "if path in mapping:\n"
                "    print(f'UUID: {mapping[path]}')\n"
                "elif path == current:\n"
                "    print('UUID: 77777777-7777-4777-8777-777777777777')\n"
                "    print(f'Parent UUID: {parent}')\n"
                "else:\n"
                "    raise SystemExit(2)\n",
                encoding="utf-8",
            )
            fake_btrfs.chmod(0o755)
            command = (
                "python3",
                str(oracle),
                target,
                "--store-root",
                str(store),
                "--current-root",
                str(current_root),
                "--btrfs",
                str(fake_btrfs),
            )
            passing = subprocess.run(
                command,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                check=False,
            )
            self.assertEqual(0, passing.returncode, passing.stdout)
            self.assertIn("active-root=selected-target", passing.stdout)
            self.assertIn("snapshot-state=ok", passing.stdout)

            history_path = history / "55555555-5555-4555-8555-555555555555.json"
            valid = json.loads(history_path.read_text())
            # Guard the acceptance oracle, not the engine's format matrix.
            # Detailed transaction/migration tests belong to the package.
            for field, value in (("schema_version", 3), ("reset_home", True)):
                with self.subTest(field=field, value=value):
                    history_path.write_text(json.dumps({**valid, field: value}))
                    rejected = subprocess.run(command, text=True, capture_output=True)
                    self.assertNotEqual(0, rejected.returncode, rejected.stdout)
            history_path.write_text(json.dumps(valid))

            fallback_record["state"] = "broken"
            fallback_path.write_text(json.dumps(fallback_record), encoding="utf-8")
            failing = subprocess.run(
                command,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                check=False,
            )
            self.assertNotEqual(0, failing.returncode, failing.stdout)
            self.assertIn(f"deployment {fallback} is not ready", failing.stdout)

    def test_btrfs_oracle_rejects_uncleared_recovery_boot_state(self):
        passing = "\n".join(
            (
                "docker=absent",
                "root-sentinel=absent",
                "home-sentinel=present",
                "dpkg=ok",
                "apt=ok",
                "boot-artifacts=ok",
                "btrfs-default-subvolume=unchanged",
                "btrfs-staging-roots=absent",
                "recovery-grubenv=empty",
                "confirm-service=success",
                "recovery-pending=absent",
                "rollback-history=confirmed",
                "deployments-ready=target-and-fallback",
                "deployment-roots=verified",
                "active-root=selected-target",
                "snapshot-state=ok",
                "rollback-health=ok",
            )
        )
        _validate_rollback_health(passing)
        with self.assertRaisesRegex(TestFailure, "recovery-grubenv=empty"):
            _validate_rollback_health(
                passing.replace("recovery-grubenv=empty", "recovery-grubenv=armed")
            )

    def test_ssh_eventually_retries_a_forwarded_socket_handshake_timeout(self):
        runner = object.__new__(FeatureSuiteRunner)
        runner._ssh = Mock(
            side_effect=(
                subprocess.TimeoutExpired(("ssh", "true"), 30),
                TestFailure("connection reset during guest boot"),
                "ready\n",
            )
        )
        with patch("business.desktop.time.sleep"):
            output = runner._ssh_eventually(
                SimpleNamespace(serial=SimpleNamespace(capture_output=nullcontext)),
                Path("control-key"), "true", timeout=60
            )
        self.assertEqual("ready\n", output)
        self.assertEqual(3, runner._ssh.call_count)
        self.assertTrue(
            all(call.kwargs["timeout"] <= 30 for call in runner._ssh.call_args_list)
        )

    def test_ssh_eventually_fails_immediately_when_qemu_has_exited(self):
        runner = object.__new__(FeatureSuiteRunner)
        runner._ssh = Mock(side_effect=AssertionError("SSH must not be attempted"))
        vm = SimpleNamespace(process=SimpleNamespace(poll=lambda: 0),
                             serial=SimpleNamespace(capture_output=nullcontext))

        with self.assertRaisesRegex(TestFailure, "QEMU exited.*exit code 0"):
            runner._ssh_eventually(vm, Path("control-key"), "true", timeout=1200)

        runner._ssh.assert_not_called()

    def test_overlay_ssh_uses_only_its_ephemeral_key(self):
        runner = object.__new__(FeatureSuiteRunner)
        runner.username = "anduinostest"
        vm = SimpleNamespace(config=SimpleNamespace(ssh_forward_port=2222),
                             serial=SimpleNamespace(capture_output=nullcontext))
        result = SimpleNamespace(stdout="anduinostest\n", returncode=0)
        with patch("business.desktop.subprocess.run", return_value=result) as command:
            self.assertEqual("anduinostest\n", runner._ssh(vm, Path("control-key"), "id -un"))
        invocation = command.call_args.args[0]
        self.assertIn("IdentitiesOnly=yes", invocation)
        self.assertIn("BatchMode=yes", invocation)
        self.assertIn("control-key", invocation)

    def test_stalled_btrfs_power_transition_retains_diagnostics(self):
        class Clock:
            now = 0.0

            @classmethod
            def monotonic(cls):
                return cls.now

            @classmethod
            def sleep(cls, seconds):
                cls.now += seconds

        runner = object.__new__(FeatureSuiteRunner)
        runner._ssh = lambda *_args, **_kwargs: "timer failed: inhibitor active"
        vm = SimpleNamespace(
            process=SimpleNamespace(poll=lambda: None),
            serial=SimpleNamespace(capture_output=nullcontext),
        )
        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            with (
                patch("business.desktop.time.monotonic", Clock.monotonic),
                patch("business.desktop.time.sleep", Clock.sleep),
                self.assertRaisesRegex(TestFailure, "did not stop QEMU"),
            ):
                runner._wait_for_power_transition(
                    vm,
                    artifacts / "key",
                    artifacts,
                    "btrfs-rollback-reboot",
                    timeout=20,
                )
            evidence = (
                artifacts / "btrfs-rollback-reboot-diagnostics.txt"
            ).read_text(encoding="utf-8")
        self.assertIn("inhibitor active", evidence)

    def test_stalled_btrfs_power_transition_retains_ssh_systemd_state(self):
        class Clock:
            now = 0.0

            @classmethod
            def monotonic(cls):
                return cls.now

            @classmethod
            def sleep(cls, seconds):
                cls.now += seconds

        serial = SimpleNamespace(capture_output=nullcontext)
        runner = object.__new__(FeatureSuiteRunner)
        runner._ssh = Mock(return_value="42 shutdown.target start running")
        vm = SimpleNamespace(
            process=SimpleNamespace(poll=lambda: None),
            serial=serial,
        )
        with tempfile.TemporaryDirectory() as directory:
            artifacts = Path(directory)
            with (
                patch("business.desktop.time.monotonic", Clock.monotonic),
                patch("business.desktop.time.sleep", Clock.sleep),
                self.assertRaisesRegex(TestFailure, "did not stop QEMU"),
            ):
                runner._wait_for_power_transition(
                    vm,
                    artifacts / "key",
                    artifacts,
                    "btrfs-rollback-reboot",
                    timeout=20,
                )
            evidence = (
                artifacts / "btrfs-rollback-reboot-diagnostics.txt"
            ).read_text(encoding="utf-8")
        self.assertIn("Collected over SSH", evidence)
        self.assertIn("shutdown.target", evidence)
        runner._ssh.assert_called_once()


class RescueScrollTests(unittest.TestCase):
    """Host tablet-wheel protocol for off-screen Rescue Center controls."""

    def test_guest_scroll_request_reaches_qemu_and_is_traced(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "serial.log"
            trace = root / "qmp-requests.jsonl"
            transcript.touch()
            scrolled = threading.Event()

            def request_scroll(*_args, **_kwargs):
                with transcript.open("a", encoding="utf-8") as stream:
                    stream.write(
                        '{"event": "qmp-scroll", "request": "rescue-scroll-snapshots-0", '
                        '"x_px": 640, "y_px": 376, "steps": 4}\n'
                    )
                self.assertTrue(scrolled.wait(timeout=2))
                return CommandResult("", 0)

            qmp = Mock()
            qmp.scroll_pointer_pixels.side_effect = lambda *_args, **_kwargs: scrolled.set()
            vm = SimpleNamespace(
                serial=SimpleNamespace(transcript=transcript, run=request_scroll),
                qmp=qmp,
            )
            _run_with_qmp_key_requests(
                vm, "scroll-fixture", timeout=2, request_trace=trace,
            )
            qmp.scroll_pointer_pixels.assert_called_once_with(640.0, 376.0, steps=4)
            records = [json.loads(line) for line in trace.read_text().splitlines()]
            self.assertEqual(1, len(records))
            self.assertEqual("scroll", records[0]["kind"])
            self.assertIs(True, records[0]["completed"])

    @patch("framework.qmp.time.sleep")
    def test_tablet_wheel_scrolls_at_validated_screen_position(self, _sleep):
        client = QmpClient(Path("unused"))
        client.execute = Mock(return_value={})
        client.framebuffer_size = Mock(return_value=(1280, 800))
        client.scroll_pointer_pixels(640, 376, steps=2)
        calls = client.execute.call_args_list
        self.assertEqual("abs", calls[0].args[1]["events"][0]["type"])
        self.assertEqual(
            ["wheel-down", "wheel-down", "wheel-down", "wheel-down"],
            [call.args[1]["events"][0]["data"]["button"] for call in calls[1:]],
        )
        self.assertEqual(
            [True, False, True, False],
            [call.args[1]["events"][0]["data"]["down"] for call in calls[1:]],
        )
        with self.assertRaisesRegex(ProtocolError, "scroll steps"):
            client.scroll_pointer_pixels(640, 376, steps=0)
        with self.assertRaisesRegex(ProtocolError, "outside the QEMU framebuffer"):
            client.scroll_pointer_pixels(640, 819, steps=2)

    def test_tablet_wheel_request_requires_bounded_coordinates_and_steps(self):
        valid = (
            '{"event": "qmp-scroll", "request": "rescue-scroll-snapshots-0", '
            '"x_px": 640, "y_px": 376, "steps": 4}'
        )
        self.assertEqual(
            ("rescue-scroll-snapshots-0", 640.0, 376.0, 4),
            _parse_qmp_scroll_request(valid),
        )
        self.assertIsNone(_parse_qmp_scroll_request(valid.replace('"steps": 4', '"steps": 40')))
        self.assertIsNone(_parse_qmp_scroll_request(valid.replace('"x_px": 640', '"x_px": -1')))

    def test_rescue_mok_enroll_uses_qemu_config_variables_and_resolves_globals(self):
        import dis
        from business.desktop import rescue as rescue_mod
        from framework.firmware import FirmwareSelection

        fn = rescue_mod.RescueChecks._exercise_rescue_boot_mok_enroll
        builtins_set = set(dir(__builtins__)) if not isinstance(__builtins__, dict) else set(__builtins__)
        globals_loaded = {
            ins.argval for ins in dis.get_instructions(fn.__code__) if ins.opname == "LOAD_GLOBAL"
        }
        missing = sorted(g for g in globals_loaded if g not in vars(rescue_mod) and g not in builtins_set)
        self.assertEqual([], missing)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            template = root / "OVMF_VARS_4M.ms.fd"
            variables = root / "uefi-vars.fd"
            template.write_bytes(b"clean-ms-secure-boot-vars")
            variables.write_bytes(b"old-enrolled-vars")
            cfg = QemuConfig(
                architecture=Architecture.AMD64,
                firmware=Firmware.UEFI_SECURE_BOOT,
                network=Network.ONLINE,
                memory_mib=4096,
                cpus=2,
                disk_gib=25,
                ssh_forward_port=2222,
                iso=root / "test.iso",
                disk=root / "disk.qcow2",
                variables=variables,
                firmware_selection=FirmwareSelection(code=root / "OVMF_CODE.fd", variables_template=template),
                artifacts=root / "artifacts",
                qemu_binary="qemu-system-x86_64",
                acceleration="kvm",
            )
            serial = Mock()
            serial.run.side_effect = [
                CommandResult("", 0),
                CommandResult("AnduinOS 2.0.7\n", 0),
                CommandResult("A" * 40 + "\n", 0),
            ]
            vm = SimpleNamespace(
                config=cfg,
                serial=serial,
                qmp=Mock(),
                spice_socket=None,
                start=Mock(side_effect=RuntimeError("stop-after-vars-reset")),
            )
            runner = object.__new__(FeatureSuiteRunner)
            runner.options = SimpleNamespace(
                firmware_delay_seconds=0,
                command_timeout_seconds=10,
                boot_timeout_seconds=10,
            )
            runner._prepare_power_control = Mock(return_value=root / "key")
            artifacts = root / "artifacts"
            artifacts.mkdir()
            with patch.object(rescue_mod, "_power_off"), self.assertRaisesRegex(RuntimeError, "stop-after-vars-reset"):
                runner._exercise_rescue_boot_mok_enroll(
                    vm, SimpleNamespace(architecture=Architecture.AMD64), artifacts
                )
            self.assertEqual(b"clean-ms-secure-boot-vars", variables.read_bytes())
            self.assertEqual(0o600, variables.stat().st_mode & 0o777)

        sample_efibootmgr = (
            "BootCurrent: 0000\n"
            "BootOrder: 0000\n"
            "Boot0000* AnduinOS\tHD(2,GPT,1f51bcbe-c542-4c7c-a394-e1d65af4b7ef,0x300,0x40000)/\\EFI\\AnduinOS\\shimx64.efi\n"
        )
        source = (ROOT / "business/desktop/rescue.py").read_text(encoding="utf-8")
        self.assertNotIn("\\\\\\\\EFI\\\\\\\\AnduinOS\\\\\\\\shim", source)
        self.assertIn(r"| grep -Fqi '\EFI\AnduinOS\shim'", source)
        matched = subprocess.run(
            (
                "bash", "-c",
                "grep -E '^Boot[0-9A-Fa-f]{4}\\*[[:space:]]+AnduinOS[[:space:]]+' "
                r"| grep -Fqi '\EFI\AnduinOS\shim'",
            ),
            input=sample_efibootmgr,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(0, matched.returncode, matched.stderr)

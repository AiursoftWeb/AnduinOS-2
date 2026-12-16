"""Unit tests for --jobs parallel scenario execution, storage budgeting, and multi-slot UI."""

from __future__ import annotations

import io
import os
import signal
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from business.acceptance import (
    _blocked_suite_result,
    _materialize_case_results,
    _materialize_suite_results,
    _parser,
)
from business.desktop import FeatureSuiteResult
from business.install import RunnerOptions, ScenarioResult
from business.parallel import run_scenarios_parallel, schedule_scenarios
from framework.dashboard import AcceptanceDashboard
from framework.dashboard_render import display_width, render_dashboard
from framework.display import SpiceDisplayController
from framework.errors import ConfigurationError
from framework.feature_model import FeatureSuiteRegistry
from framework.firmware import FirmwareOverrides
from framework.model import Architecture, TestMatrix
from framework.storage import (
    GIB,
    DiskStorage,
    assert_capacity,
    assert_disk_storage_ready,
    select_disk_storage,
)
from unit.support import ROOT


def _fake_passing_worker(
    slot,
    _parent_pid,
    _inspection,
    _architecture,
    _defaults,
    options,
    scenario,
    source_suites,
    event_queue,
):
    """Top-level picklable worker that simulates staggered completion."""
    event_queue.put(("begin", slot, scenario.id))
    event_queue.put(("begin_suite", slot, scenario.id, "installation"))
    event_queue.put(("suite_check", slot, scenario.id, "installation", "live-boot", "running", "Booting"))
    # Deliberately let later scenarios finish faster to test deterministic ordering.
    time.sleep(0.15 if scenario.id.endswith("a") else 0.03)
    artifacts = options.artifacts_root / scenario.id
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "slot.txt").write_text(f"{slot}\n", encoding="utf-8")
    event_queue.put(("suite_check", slot, scenario.id, "installation", "live-boot", "passed", "OK"))
    event_queue.put(("complete_suite", slot, scenario.id, "installation", "passed", 0.1, ""))
    suite_results = []
    for suite in source_suites:
        suite_dir = artifacts / "feature-suites" / suite.id
        suite_dir.mkdir(parents=True, exist_ok=True)
        event_queue.put(("begin_suite", slot, scenario.id, suite.id))
        event_queue.put(("suite_check", slot, scenario.id, suite.id, suite.checks[0], "passed", "OK"))
        event_queue.put(("complete_suite", slot, scenario.id, suite.id, "passed", 0.05, ""))
        suite_results.append(
            FeatureSuiteResult(suite.id, scenario.id, "passed", 0.05, suite_dir)
        )
    event_queue.put(("complete", slot, scenario.id, "passed", 0.15, ""))
    event_queue.put(
        (
            "result",
            slot,
            scenario.id,
            ScenarioResult(scenario.id, "passed", 0.1, artifacts),
            tuple(suite_results),
        )
    )


def _fake_crashing_worker(
    slot,
    _parent_pid,
    _inspection,
    _architecture,
    _defaults,
    options,
    scenario,
    source_suites,
    event_queue,
):
    """Simulate SIGSEGV in one scenario while another succeeds cleanly."""
    if scenario.id == "case-crash":
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        event_queue.put(("begin", slot, scenario.id))
        event_queue.put(("begin_suite", slot, scenario.id, "installation"))
        disk = options.disk_storage.root / scenario.id / "target.qcow2"
        disk.parent.mkdir(parents=True, exist_ok=True)
        disk.write_bytes(b"partial-disk")
        event_queue.close()
        event_queue.join_thread()
        os.kill(os.getpid(), signal.SIGSEGV)
    _fake_passing_worker(
        slot,
        _parent_pid,
        _inspection,
        _architecture,
        _defaults,
        options,
        scenario,
        source_suites,
        event_queue,
    )


def _fake_fatal_config_worker(
    slot,
    _parent_pid,
    _inspection,
    _architecture,
    _defaults,
    _options,
    scenario,
    _source_suites,
    event_queue,
):
    event_queue.put(
        ("fatal_error", slot, scenario.id, "ConfigurationError", "disk budget exhausted")
    )


class ParallelSchedulingTests(unittest.TestCase):
    def test_cli_parser_accepts_jobs_and_defaults_to_one(self):
        default_args = _parser().parse_args(["--iso", "test.iso", "--arch", "amd64"])
        self.assertEqual(1, default_args.jobs)
        parallel_args = _parser().parse_args(
            ["--iso", "test.iso", "--arch", "amd64", "--jobs", "4"]
        )
        self.assertEqual(4, parallel_args.jobs)

    def test_lpt_schedule_starts_heaviest_suite_bearing_scenarios_first(self):
        matrix = TestMatrix.load(ROOT / "cases/install.json")
        registry = FeatureSuiteRegistry.load(ROOT / "cases/desktop.json", matrix)
        selected = matrix.select(Architecture.AMD64)
        suites = registry.select(Architecture.AMD64)
        suites_by_source = {
            scenario.id: tuple(
                suite
                for suite in suites
                if suite.source_for(Architecture.AMD64) == scenario.id
            )
            for scenario in selected
        }

        scheduled = schedule_scenarios(selected, suites_by_source)
        scheduled_ids = [item.id for item in scheduled]

        self.assertEqual(len(selected), len(scheduled))
        self.assertEqual({item.id for item in selected}, set(scheduled_ids))
        self.assertEqual(
            [
                "uefi-sb-online-btrfs",
                "uefi-nosb-online-btrfs-ssh-toggle",
                "uefi-nosb-online-btrfs-ssh-enabled",
                "uefi-nosb-offline-btrfs",
            ],
            scheduled_ids[:4],
        )
        # Coexistence and Windows BootNext precede plain offline single-OS installs.
        self.assertLess(
            scheduled_ids.index("uefi-nosb-coexistence-separate-esp"),
            scheduled_ids.index("bios-offline-btrfs"),
        )
        self.assertLess(
            scheduled_ids.index("uefi-sb-windows-bootnext"),
            scheduled_ids.index("bios-offline-btrfs"),
        )


class ParallelStorageBudgetTests(unittest.TestCase):
    @patch("framework.storage.shutil.disk_usage")
    def test_filesystem_capacity_scales_with_concurrent_jobs(self, disk_usage):
        disk_usage.return_value = SimpleNamespace(free=150 * GIB)
        with tempfile.TemporaryDirectory() as directory:
            capacity = assert_capacity(Path(directory), 40, 10, jobs=3)
            self.assertEqual(130 * GIB, capacity.required_bytes)
            with self.assertRaisesRegex(ConfigurationError, "4 concurrent 40 GiB guests"):
                assert_capacity(Path(directory), 40, 10, jobs=4)

    @patch("framework.storage.shutil.disk_usage")
    @patch("framework.storage._filesystem_type", return_value="tmpfs")
    @patch("framework.storage._read_mem_available", return_value=87 * GIB)
    def test_auto_ramdisk_selects_for_three_workers_and_falls_back_for_four_on_45g_shm(
        self,
        _memory,
        _filesystem,
        disk_usage,
    ):
        disk_usage.return_value = SimpleNamespace(free=45 * GIB)
        with tempfile.TemporaryDirectory() as directory, patch(
            "framework.storage._ramdisk_candidates",
            return_value=(Path(directory),),
        ):
            three = select_disk_storage(
                Path("/persistent/results/run"),
                memory_mib=8192,
                additional_bytes=6 * GIB,
                jobs=3,
            )
            four = select_disk_storage(
                Path("/persistent/results/run"),
                memory_mib=8192,
                additional_bytes=6 * GIB,
                jobs=4,
            )
        self.assertTrue(three.is_ramdisk)
        self.assertEqual(12 * GIB, three.qcow_limit_bytes)
        self.assertIn("3 workers", three.reason)
        self.assertFalse(four.is_ramdisk)
        self.assertIn("4 concurrent workers", four.reason)

    @patch("framework.storage.shutil.disk_usage")
    @patch("framework.storage._filesystem_type", return_value="tmpfs")
    @patch("framework.storage._read_mem_available", return_value=110 * GIB)
    def test_ramdisk_ready_check_validates_multi_worker_budget(
        self,
        _memory,
        _filesystem,
        disk_usage,
    ):
        disk_usage.return_value = SimpleNamespace(free=60 * GIB)
        storage = DiskStorage(
            Path("/dev/shm/private/run"),
            "ramdisk",
            "unit test",
            qcow_limit_bytes=12 * GIB,
        )
        capacity = assert_disk_storage_ready(
            storage,
            disk_gib=40,
            filesystem_reserve_gib=10,
            memory_mib=8192,
            additional_bytes=6 * GIB,
            jobs=4,
        )
        self.assertEqual(54 * GIB, capacity.required_bytes)

        disk_usage.return_value = SimpleNamespace(free=40 * GIB)
        with self.assertRaisesRegex(ConfigurationError, "48.0 GiB qcow2 budget"):
            assert_disk_storage_ready(
                storage,
                disk_gib=40,
                filesystem_reserve_gib=10,
                memory_mib=8192,
                additional_bytes=6 * GIB,
                jobs=4,
            )


class ParallelPoolExecutionTests(unittest.TestCase):
    @staticmethod
    def _options(root: Path) -> RunnerOptions:
        return RunnerOptions(
            artifacts_root=root,
            disk_storage=DiskStorage(root, "filesystem", "unit test"),
            firmware_overrides=FirmwareOverrides(),
            memory_mib=4096,
            cpus=2,
            disk_gib=40,
            boot_timeout_seconds=60,
            install_timeout_seconds=60,
            command_timeout_seconds=30,
            firmware_delay_seconds=0.0,
        )

    def test_parallel_pool_forwards_events_and_keeps_deterministic_report_order(self):
        matrix = TestMatrix.load(ROOT / "cases/install.json")
        registry = FeatureSuiteRegistry.load(ROOT / "cases/desktop.json", matrix)
        selected = (
            SimpleNamespace(id="case-a"),
            SimpleNamespace(id="case-b"),
            SimpleNamespace(id="case-c"),
        )
        suite_a = registry.suites[0]
        suites_by_source = {
            "case-a": (suite_a,),
            "case-b": (),
            "case-c": (),
        }
        stream = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            options = self._options(root)
            dashboard = AcceptanceDashboard(
                tuple(item.id for item in selected),
                iso=Path("test.iso"),
                architecture="amd64",
                artifacts=root,
                suites={
                    "case-a": {
                        "installation": ("live-boot",),
                        suite_a.id: suite_a.checks,
                    },
                    "case-b": {"installation": ("live-boot",)},
                    "case-c": {"installation": ("live-boot",)},
                },
                stream=stream,
                live=False,
                workers=2,
            )
            dashboard.start()
            results, suite_results = run_scenarios_parallel(
                selected,
                suites_by_source,
                jobs=2,
                inspection=None,  # type: ignore[arg-type]
                architecture=Architecture.AMD64,
                defaults=matrix.defaults,
                options=options,
                dashboard=dashboard,
                blocked_suite_result=_blocked_suite_result,
                worker_target=_fake_passing_worker,
            )
            dashboard.close()

            case_records = _materialize_case_results(selected, results, dashboard, root)
            suite_records = _materialize_suite_results(
                (SimpleNamespace(id=suite_a.id, source_for=lambda _arch: "case-a"),),
                suite_results,
                dashboard,
                Architecture.AMD64,
                root,
            )
            slots_used = {
                int((root / item.id / "slot.txt").read_text(encoding="utf-8").strip())
                for item in selected
            }
            self.assertEqual({1, 2}, slots_used)
            self.assertEqual(["case-a", "case-b", "case-c"], [r["id"] for r in case_records])
            self.assertEqual(["passed", "passed", "passed"], [r["status"] for r in case_records])
            self.assertEqual(1, len(suite_results))
            self.assertEqual("passed", suite_results[0].status)
            self.assertEqual([suite_a.id], [r["id"] for r in suite_records])
            self.assertEqual(["passed"], [r["status"] for r in suite_records])
            output = stream.getvalue()
            self.assertIn("Workers: 2", output)
            self.assertIn("[W1]", output)
            self.assertIn("[W2]", output)

    def test_crashed_worker_reclaims_disk_blocks_suites_and_does_not_stall_siblings(self):
        matrix = TestMatrix.load(ROOT / "cases/install.json")
        registry = FeatureSuiteRegistry.load(ROOT / "cases/desktop.json", matrix)
        selected = (SimpleNamespace(id="case-crash"), SimpleNamespace(id="case-ok"))
        suite = registry.suites[0]
        suites_by_source = {"case-crash": (suite,), "case-ok": ()}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            options = self._options(root)
            dashboard = AcceptanceDashboard(
                ("case-crash", "case-ok"),
                iso=Path("test.iso"),
                architecture="amd64",
                artifacts=root,
                suites={
                    "case-crash": {
                        "installation": ("live-boot",),
                        suite.id: suite.checks,
                    },
                    "case-ok": {"installation": ("live-boot",)},
                },
                stream=io.StringIO(),
                live=False,
                workers=2,
            )
            dashboard.start()
            results, suite_results = run_scenarios_parallel(
                selected,
                suites_by_source,
                jobs=2,
                inspection=None,  # type: ignore[arg-type]
                architecture=Architecture.AMD64,
                defaults=matrix.defaults,
                options=options,
                dashboard=dashboard,
                blocked_suite_result=_blocked_suite_result,
                worker_target=_fake_crashing_worker,
            )
            dashboard.close()

            by_id = {item.id: item for item in results}
            self.assertEqual("failed", by_id["case-crash"].status)
            self.assertIn("SIGSEGV", by_id["case-crash"].error)
            self.assertEqual("passed", by_id["case-ok"].status)
            self.assertEqual(1, len(suite_results))
            self.assertEqual("blocked", suite_results[0].status)
            self.assertFalse((root / "case-crash" / "target.qcow2").exists())
            self.assertTrue((root / "case-crash" / "worker-crash.txt").is_file())

    def test_fatal_configuration_error_aborts_parallel_pool(self):
        matrix = TestMatrix.load(ROOT / "cases/install.json")
        selected = (SimpleNamespace(id="case-fatal"),)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dashboard = AcceptanceDashboard(
                ("case-fatal",),
                iso=Path("test.iso"),
                architecture="amd64",
                artifacts=root,
                suites={"case-fatal": {"installation": ("live-boot",)}},
                stream=io.StringIO(),
                live=False,
                workers=2,
            )
            with self.assertRaisesRegex(ConfigurationError, "disk budget exhausted"):
                run_scenarios_parallel(
                    selected,
                    {"case-fatal": ()},
                    jobs=2,
                    inspection=None,  # type: ignore[arg-type]
                    architecture=Architecture.AMD64,
                    defaults=matrix.defaults,
                    options=self._options(root),
                    dashboard=dashboard,
                    blocked_suite_result=_blocked_suite_result,
                    worker_target=_fake_fatal_config_worker,
                )


class MultiSlotDashboardAndDisplayTests(unittest.TestCase):
    def test_multi_worker_dashboard_renders_all_active_slots_and_fits_every_size(self):
        ids = ("case-1", "case-2", "case-3", "case-4")
        dashboard = AcceptanceDashboard(
            ids,
            iso=Path("AnduinOS-2.0.7-amd64.iso"),
            architecture="amd64",
            artifacts=Path("/tmp/test-results/parallel"),
            suites={
                "case-1": {
                    "installation": ("live-boot",),
                    "desktop-theme": ("appearance.theme-firefox",),
                },
                "case-2": {"installation": ("live-boot", "installer-ui")},
                "case-3": {"installation": ("live-boot",)},
                "case-4": {"installation": ("live-boot",)},
            },
            stream=io.StringIO(),
            live=False,
            workers=4,
        )
        dashboard.assign_worker("case-1", 1)
        dashboard.begin("case-1")
        dashboard.complete_suite("case-1", "installation", "passed", 120)
        dashboard.begin_suite("case-1", "desktop-theme")
        dashboard.suite_check(
            "case-1",
            "desktop-theme",
            "appearance.theme-firefox",
            "running",
            "检查 Firefox 主题",
        )
        dashboard.assign_worker("case-2", 2)
        dashboard.begin("case-2")
        dashboard.begin_suite("case-2", "installation")
        dashboard.suite_check("case-2", "installation", "installer-ui", "running", "GTK")
        dashboard.assign_worker("case-3", 3)
        dashboard.begin("case-3")
        dashboard.begin_suite("case-3", "installation")
        dashboard.suite_check("case-3", "installation", "live-boot", "running", "Boot")

        wide = render_dashboard(dashboard, os.terminal_size((150, 36)))
        self.assertIn("Workers: 3/4 active", wide)
        self.assertIn("Active workers (3/4)", wide)
        self.assertIn("W1", wide)
        self.assertIn("W2", wide)
        self.assertIn("W3", wide)
        self.assertIn("[W1] case-1", wide)
        self.assertIn("[W2] case-2", wide)
        self.assertIn("[W3] case-3", wide)

        for color in (False, True):
            dashboard.color = color
            for columns in (30, 40, 72, 80, 119, 120, 150, 180, 220):
                for height in (12, 18, 20, 24, 30, 43):
                    with self.subTest(color=color, columns=columns, height=height):
                        frame = render_dashboard(
                            dashboard, os.terminal_size((columns, height))
                        )
                        self.assertLessEqual(len(frame.splitlines()), height - 1)
                        for line in frame.splitlines():
                            self.assertLessEqual(display_width(line), columns)
                            if columns >= 40 and height >= 18:
                                self.assertEqual(display_width(line), min(180, columns))

        # Completing the focused slot shifts focus to the next active worker.
        dashboard.complete_suite("case-3", "installation", "passed", 10)
        dashboard.complete("case-3", "passed", 10)
        self.assertEqual("case-1", dashboard._active_identifier)
        self.assertEqual("desktop-theme", dashboard._active_suite)

    def test_spice_display_reads_atomic_displayfd_number(self):
        controller = SpiceDisplayController(Path("/tmp/spice.sock"), Path("/tmp"))
        read_fd, write_fd = os.pipe()
        try:
            os.write(write_fd, b"104\n")
            os.close(write_fd)
            write_fd = -1
            self.assertEqual("104", controller._read_display_fd(read_fd, 2.0))
        finally:
            if write_fd >= 0:
                os.close(write_fd)
            os.close(read_fd)

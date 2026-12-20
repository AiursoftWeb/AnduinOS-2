"""Multi-process scenario scheduling and execution for acceptance runs."""

from __future__ import annotations

import contextlib
import faulthandler
import multiprocessing
import os
import queue
import signal
import sys
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from framework.errors import ConfigurationError
from framework.feature_model import FeatureSuite
from framework.iso import IsoInspection
from framework.model import (
    Architecture,
    LiveMode,
    MatrixDefaults,
    Network,
    Scenario,
    StorageMode,
)
from framework.process_lifecycle import install_parent_death_signal
from .desktop import FeatureSuiteResult, FeatureSuiteRunner
from .install import RunnerOptions, ScenarioResult, ScenarioRunner


def schedule_scenarios(
    selected: tuple[Scenario, ...],
    suites_by_source: dict[str, tuple[FeatureSuite, ...]],
) -> tuple[Scenario, ...]:
    """Order scenarios longest-first (LPT) for multi-worker execution.

    Ties preserve the original matrix order. Result materialization still uses
    the original ``selected`` ordering so reports stay deterministic.
    """

    return tuple(
        sorted(
            selected,
            key=lambda scenario: -_scenario_weight(
                scenario,
                suites_by_source.get(scenario.id, ()),
            ),
        )
    )


def _scenario_weight(
    scenario: Scenario,
    source_suites: tuple[FeatureSuite, ...],
) -> int:
    storage_mode = getattr(scenario, "storage_mode", StorageMode.AUTOMATIC)
    weight = len(source_suites) * 100
    if getattr(scenario, "desktop_contracts", False):
        weight += 25
    if storage_mode.coexistence:
        weight += 20
    if storage_mode.windows_bootnext:
        weight += 15
    if getattr(scenario, "live_mode", LiveMode.TEMPORARY) is LiveMode.PERSISTENT:
        weight += 10
    if getattr(scenario, "mok_enrollment", False):
        weight += 8
    if getattr(scenario, "network", Network.OFFLINE) is Network.WIFI:
        weight += 6
    if getattr(scenario, "encrypted", False):
        weight += 5
    if getattr(scenario, "network", Network.OFFLINE) is Network.ONLINE:
        weight += 3
    return weight


def run_scenario_with_suites(
    scenario: Scenario,
    source_suites: tuple[FeatureSuite, ...],
    runner: ScenarioRunner,
    feature_runner: FeatureSuiteRunner,
    options: RunnerOptions,
    sink,
    *,
    record_final_base_integrity: Callable[[object, Path], None],
    blocked_suite_result: Callable[[str, str, Path, str], FeatureSuiteResult],
) -> tuple[ScenarioResult, list[FeatureSuiteResult]]:
    """Run one installation scenario and all of its dependent desktop suites."""

    case_started = time.monotonic()
    sink.begin(scenario.id)
    sink.begin_suite(scenario.id, "installation")
    result = runner.run(scenario, promote=bool(source_suites))
    sink.complete_suite(
        result.id,
        "installation",
        result.status,
        result.seconds,
        result.error,
    )
    base = result.promoted_base
    case_suites: list[FeatureSuiteResult] = []
    try:
        if result.status == "passed":
            if source_suites and base is None:
                raise ConfigurationError(
                    f"{scenario.id}: verified feature base was not promoted"
                )
            for suite in source_suites:
                assert base is not None
                sink.begin_suite(scenario.id, suite.id)
                suite_result = feature_runner.run(base, suite)
                case_suites.append(suite_result)
                sink.complete_suite(
                    scenario.id,
                    suite.id,
                    suite_result.status,
                    suite_result.seconds,
                    suite_result.error,
                )
            if base is not None:
                record_final_base_integrity(base, result.artifacts)
        else:
            for suite in source_suites:
                error = (
                    f"Not run: source installation {scenario.id} failed: "
                    f"{result.error}"
                )
                sink.complete_suite(scenario.id, suite.id, "blocked", 0.0, error)
                case_suites.append(
                    blocked_suite_result(
                        suite.id,
                        scenario.id,
                        options.artifacts_root,
                        error,
                    )
                )
    finally:
        if base is not None:
            base.cleanup()
            (result.artifacts / "target-disk-retention.txt").write_text(
                "Temporary immutable feature-suite base deleted "
                "after every dependent overlay stopped.\n",
                encoding="utf-8",
            )
    statuses = [(result.status, result.error)] + [
        (item.status, item.error) for item in case_suites
    ]
    problem = next((item for item in statuses if item[0] == "failed"), None)
    if problem is None:
        problem = next((item for item in statuses if item[0] == "blocked"), None)
    sink.complete(
        result.id,
        problem[0] if problem else result.status,
        time.monotonic() - case_started,
        (problem[1] if problem else "") or result.error,
    )
    plain_result = ScenarioResult(
        result.id,
        result.status,
        result.seconds,
        result.artifacts,
        result.error,
        promoted_base=None,
    )
    return plain_result, case_suites


class _QueueDashboardSink:
    """Forward dashboard transitions from a worker process to the coordinator."""

    def __init__(self, slot: int, event_queue) -> None:
        self._slot = slot
        self._queue = event_queue

    def begin(self, identifier: str) -> None:
        self._queue.put(("begin", self._slot, identifier))

    def phase(self, identifier: str, message: str) -> None:
        self._queue.put(("phase", self._slot, identifier, message))

    def begin_suite(self, identifier: str, suite_identifier: str) -> None:
        self._queue.put(("begin_suite", self._slot, identifier, suite_identifier))

    def suite_phase(
        self,
        identifier: str,
        suite_identifier: str,
        message: str,
    ) -> None:
        self._queue.put(
            ("suite_phase", self._slot, identifier, suite_identifier, message)
        )

    def suite_check(
        self,
        identifier: str,
        suite_identifier: str,
        check_identifier: str,
        state: str,
        detail: str = "",
    ) -> None:
        self._queue.put(
            (
                "suite_check",
                self._slot,
                identifier,
                suite_identifier,
                check_identifier,
                state,
                detail,
            )
        )

    def complete_suite(
        self,
        identifier: str,
        suite_identifier: str,
        status: str,
        seconds: float,
        error: str = "",
    ) -> None:
        self._queue.put(
            (
                "complete_suite",
                self._slot,
                identifier,
                suite_identifier,
                status,
                seconds,
                error,
            )
        )

    def complete(
        self,
        identifier: str,
        status: str,
        seconds: float,
        error: str = "",
    ) -> None:
        self._queue.put(("complete", self._slot, identifier, status, seconds, error))


class _LazyLogStream:
    """Create a per-scenario worker log file only if anything writes to it."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._handle = None

    def write(self, data: str) -> int:
        if not data:
            return 0
        if self._handle is None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._handle = self._path.open("a", encoding="utf-8", buffering=1)
        return self._handle.write(data)

    def flush(self) -> None:
        if self._handle is not None:
            self._handle.flush()

    def isatty(self) -> bool:
        return False

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None


def apply_dashboard_event(dashboard, event: tuple) -> None:
    """Replay one worker IPC dashboard event onto the coordinator dashboard."""

    kind = event[0]
    if kind == "begin":
        _, slot, case_id = event
        dashboard.assign_worker(case_id, slot)
        dashboard.begin(case_id)
    elif kind == "phase":
        _, _slot, case_id, message = event
        dashboard.phase(case_id, message)
    elif kind == "begin_suite":
        _, _slot, case_id, suite_id = event
        dashboard.begin_suite(case_id, suite_id)
    elif kind == "suite_phase":
        _, _slot, case_id, suite_id, message = event
        dashboard.suite_phase(case_id, suite_id, message)
    elif kind == "suite_check":
        _, _slot, case_id, suite_id, check_id, state, detail = event
        dashboard.suite_check(case_id, suite_id, check_id, state, detail)
    elif kind == "complete_suite":
        _, _slot, case_id, suite_id, status, seconds, error = event
        dashboard.complete_suite(case_id, suite_id, status, seconds, error)
    elif kind == "complete":
        _, _slot, case_id, status, seconds, error = event
        dashboard.complete(case_id, status, seconds, error)
    else:
        raise ValueError(f"Unknown worker dashboard event: {kind!r}")


@dataclass
class _ActiveWorker:
    slot: int
    process: multiprocessing.process.BaseProcess
    scenario: Scenario
    source_suites: tuple[FeatureSuite, ...]
    started_at: float
    completed: bool = False


def run_scenarios_parallel(
    scheduled: tuple[Scenario, ...],
    suites_by_source: dict[str, tuple[FeatureSuite, ...]],
    *,
    jobs: int,
    inspection: IsoInspection,
    architecture: Architecture,
    defaults: MatrixDefaults,
    options: RunnerOptions,
    dashboard,
    blocked_suite_result: Callable[[str, str, Path, str], FeatureSuiteResult],
    worker_target: Callable | None = None,
) -> tuple[list[ScenarioResult], list[FeatureSuiteResult]]:
    """Execute scenarios across ``jobs`` isolated child processes."""

    if jobs < 1:
        raise ConfigurationError("--jobs must be at least 1")
    ctx = multiprocessing.get_context("spawn")
    event_queue = ctx.Queue()
    pending = deque(scheduled)
    free_slots = list(range(1, jobs + 1))
    active: dict[int, _ActiveWorker] = {}
    results: list[ScenarioResult] = []
    suite_results: list[FeatureSuiteResult] = []
    fatal_error: ConfigurationError | None = None
    target = worker_target or _scenario_worker_entry
    parent_pid = os.getpid()

    def handle_event(event: tuple) -> None:
        nonlocal fatal_error
        kind = event[0]
        if kind == "result":
            _, slot, _case_id, scenario_result, case_suite_results = event
            results.append(scenario_result)
            suite_results.extend(case_suite_results)
            if slot in active:
                active[slot].completed = True
            return
        if kind == "fatal_error":
            _, slot, case_id, error_type, message = event
            if slot in active:
                active[slot].completed = True
            if fatal_error is None:
                fatal_error = ConfigurationError(f"{case_id}: {error_type}: {message}")
            return
        if kind == "worker_error":
            _, slot, case_id, message = event
            worker = active.get(slot)
            if worker is not None:
                worker.completed = True
                _record_worker_crash(
                    worker,
                    message,
                    options,
                    dashboard,
                    results,
                    suite_results,
                    blocked_suite_result,
                )
            return
        apply_dashboard_event(dashboard, event)

    def drain_events(wait_seconds: float = 0.0) -> None:
        if wait_seconds > 0:
            try:
                handle_event(event_queue.get(timeout=wait_seconds))
            except queue.Empty:
                return
        while True:
            try:
                handle_event(event_queue.get_nowait())
            except queue.Empty:
                return

    aborted = False
    try:
        while pending or active:
            while free_slots and pending and fatal_error is None:
                slot = free_slots.pop(0)
                scenario = pending.popleft()
                source_suites = suites_by_source[scenario.id]
                dashboard.assign_worker(scenario.id, slot)
                process = ctx.Process(
                    target=target,
                    name=f"acceptance-worker-{slot}",
                    args=(
                        slot,
                        parent_pid,
                        inspection,
                        architecture,
                        defaults,
                        options,
                        scenario,
                        source_suites,
                        event_queue,
                    ),
                )
                process.start()
                active[slot] = _ActiveWorker(
                    slot=slot,
                    process=process,
                    scenario=scenario,
                    source_suites=source_suites,
                    started_at=time.monotonic(),
                )

            if fatal_error is not None:
                _shutdown_active_workers(active)
                drain_events(0.0)
                raise fatal_error

            drain_events(0.1)

            finished_slots = [
                slot for slot, worker in active.items() if not worker.process.is_alive()
            ]
            for slot in finished_slots:
                worker = active.pop(slot)
                worker.process.join(timeout=5)
                drain_events(0.0)
                if not worker.completed:
                    if worker.process.pid is not None:
                        _terminate_worker_group(worker.process.pid)
                    _reclaim_crashed_worker_disks(options, worker.scenario.id)
                    code = worker.process.exitcode
                    reason = _format_worker_exit(code)
                    _record_worker_crash(
                        worker,
                        reason,
                        options,
                        dashboard,
                        results,
                        suite_results,
                        blocked_suite_result,
                    )
                free_slots.append(slot)
                free_slots.sort()
    except BaseException:
        aborted = True
        _shutdown_active_workers(active)
        raise
    finally:
        event_queue.close()
        if aborted:
            event_queue.cancel_join_thread()
        else:
            event_queue.join_thread()

    return results, suite_results


def _scenario_worker_entry(
    slot: int,
    parent_pid: int,
    inspection: IsoInspection,
    architecture: Architecture,
    defaults: MatrixDefaults,
    options: RunnerOptions,
    scenario: Scenario,
    source_suites: tuple[FeatureSuite, ...],
    event_queue,
) -> None:
    """Child process entrypoint for one scenario and its dependent suites."""

    # Keep the supervisor's Unix session (SID) intact while isolating this
    # worker's process group so both local teardown and supervisor crash
    # recovery can reap QEMU and SPICE helpers cleanly.
    try:
        os.setpgrp()
    except OSError:
        pass
    install_parent_death_signal(parent_pid)

    from .acceptance import (
        _blocked_suite_result,
        _record_final_base_integrity,
        _termination_as_interrupt,
    )

    artifacts = options.artifacts_root / scenario.id
    fault_log = options.artifacts_root / f".{scenario.id}.worker-fault.log"
    fault_handle = None
    try:
        descriptor = os.open(
            fault_log,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC,
            0o600,
        )
        fault_handle = os.fdopen(
            descriptor,
            "w",
            encoding="utf-8",
            errors="backslashreplace",
            buffering=1,
        )
        faulthandler.enable(file=fault_handle, all_threads=True)
    except OSError:
        fault_handle = None

    stdio_log = _LazyLogStream(artifacts / "worker-stdio.log")
    original_stdout, original_stderr = sys.stdout, sys.stderr
    sys.stdout = stdio_log  # type: ignore[assignment]
    sys.stderr = stdio_log  # type: ignore[assignment]
    try:
        sink = _QueueDashboardSink(slot, event_queue)

        def install_phase(case_id: str, message: str) -> None:
            sink.phase(case_id, message)
            sink.suite_phase(case_id, "installation", message)

        runner = ScenarioRunner(
            inspection,
            architecture,
            defaults,
            options,
            status_callback=install_phase,
            check_callback=lambda case_id, check_id, state, detail: sink.suite_check(
                case_id,
                "installation",
                check_id,
                state,
                detail,
            ),
        )
        feature_runner = FeatureSuiteRunner(
            options,
            defaults.username,
            defaults.full_name,
            defaults.password,
            disk_password=defaults.disk_password,
            phase_callback=sink.suite_phase,
            check_callback=sink.suite_check,
        )
        with _termination_as_interrupt():
            result, case_suites = run_scenario_with_suites(
                scenario,
                source_suites,
                runner,
                feature_runner,
                options,
                sink,
                record_final_base_integrity=_record_final_base_integrity,
                blocked_suite_result=_blocked_suite_result,
            )
        event_queue.put(("result", slot, scenario.id, result, tuple(case_suites)))
    except ConfigurationError as error:
        event_queue.put(
            ("fatal_error", slot, scenario.id, type(error).__name__, str(error))
        )
    except KeyboardInterrupt:
        pass
    except Exception as error:
        event_queue.put(
            ("worker_error", slot, scenario.id, f"{type(error).__name__}: {error}")
        )
    finally:
        sys.stdout = original_stdout
        sys.stderr = original_stderr
        stdio_log.close()
        if fault_handle is not None:
            with contextlib.suppress(Exception):
                faulthandler.disable()
            fault_handle.close()
            with contextlib.suppress(OSError):
                if fault_log.exists() and fault_log.stat().st_size == 0:
                    fault_log.unlink()
        event_queue.close()
        event_queue.join_thread()


def _record_worker_crash(
    worker: _ActiveWorker,
    reason: str,
    options: RunnerOptions,
    dashboard,
    results: list[ScenarioResult],
    suite_results: list[FeatureSuiteResult],
    blocked_suite_result: Callable[[str, str, Path, str], FeatureSuiteResult],
) -> None:
    case_id = worker.scenario.id
    elapsed = max(0.0, time.monotonic() - worker.started_at)
    artifacts = options.artifacts_root / case_id
    artifacts.mkdir(parents=True, exist_ok=True)
    fault_log = options.artifacts_root / f".{case_id}.worker-fault.log"
    if fault_log.exists() and not fault_log.is_symlink():
        if fault_log.stat().st_size > 0:
            with contextlib.suppress(OSError):
                fault_log.replace(artifacts / "worker-fault.log")
        else:
            with contextlib.suppress(OSError):
                fault_log.unlink()
    failure_file = artifacts / "worker-crash.txt"
    if not failure_file.exists():
        failure_file.write_text(reason + "\n", encoding="utf-8")

    case_view = dashboard.cases[case_id]
    install_suite = (case_view.suites or {}).get("installation")
    if install_suite is not None and install_suite.state in {"pending", "running"}:
        dashboard.complete_suite(case_id, "installation", "failed", elapsed, reason)
        results.append(ScenarioResult(case_id, "failed", elapsed, artifacts, reason))
    elif install_suite is not None:
        results.append(
            ScenarioResult(
                case_id,
                install_suite.state,
                install_suite.seconds or 0.0,
                artifacts,
                install_suite.error,
            )
        )
    else:
        results.append(ScenarioResult(case_id, "failed", elapsed, artifacts, reason))
    for suite in worker.source_suites:
        suite_view = (case_view.suites or {}).get(suite.id)
        suite_artifacts = (
            options.artifacts_root / case_id / "feature-suites" / suite.id
        )
        if suite_view is None or suite_view.state in {"pending", "running"}:
            status = (
                "failed"
                if suite_view is not None and suite_view.state == "running"
                else "blocked"
            )
            error = (
                reason
                if status == "failed"
                else f"Not run: worker for {case_id} terminated: {reason}"
            )
            dashboard.complete_suite(case_id, suite.id, status, 0.0, error)
            if status == "blocked":
                suite_results.append(
                    blocked_suite_result(
                        suite.id,
                        case_id,
                        options.artifacts_root,
                        error,
                    )
                )
            else:
                suite_artifacts.mkdir(parents=True, exist_ok=True)
                suite_results.append(
                    FeatureSuiteResult(
                        suite.id,
                        case_id,
                        "failed",
                        0.0,
                        suite_artifacts,
                        error,
                    )
                )
        else:
            suite_results.append(
                FeatureSuiteResult(
                    suite.id,
                    case_id,
                    suite_view.state,
                    suite_view.seconds or 0.0,
                    suite_artifacts,
                    suite_view.error,
                )
            )
    if case_view.state in {"pending", "running"}:
        dashboard.complete(case_id, "failed", elapsed, reason)


def _format_worker_exit(exitcode: int | None) -> str:
    if exitcode is None:
        return "Worker process exited without a status code"
    if exitcode < 0:
        signum = -exitcode
        try:
            name = signal.Signals(signum).name
        except ValueError:
            name = str(signum)
        return f"Worker process terminated by signal {name}"
    return f"Worker process exited unexpectedly with code {exitcode}"


def _reclaim_crashed_worker_disks(options: RunnerOptions, case_id: str) -> None:
    for root in {options.artifacts_root, options.disk_storage.root}:
        case_dir = root / case_id
        for filename in ("target.qcow2", "live-media.raw"):
            candidate = case_dir / filename
            if candidate.exists() and not candidate.is_symlink():
                with contextlib.suppress(OSError):
                    candidate.chmod(0o600)
                    candidate.unlink()


def _shutdown_active_workers(active: dict[int, _ActiveWorker]) -> None:
    if not active:
        return
    workers = list(active.values())
    for worker in workers:
        if worker.process.is_alive() and worker.process.pid is not None:
            _signal_group(worker.process.pid, signal.SIGINT)
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline and any(
        worker.process.is_alive() for worker in workers
    ):
        for worker in workers:
            if worker.process.is_alive():
                worker.process.join(timeout=0.1)
    for worker in workers:
        if worker.process.is_alive() and worker.process.pid is not None:
            _terminate_worker_group(worker.process.pid)
        worker.process.join(timeout=5)
    active.clear()


def _terminate_worker_group(pid: int) -> None:
    _signal_group(pid, signal.SIGTERM)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            return
        except PermissionError:
            break
        time.sleep(0.05)
    _signal_group(pid, signal.SIGKILL)


def _signal_group(pid: int, sig: signal.Signals) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, sig)

"""Structured journal assertions for unexpected diagnostics."""

from __future__ import annotations

import base64
import fnmatch
import json
import re
import shlex
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterable

from framework.errors import ConfigurationError, TestFailure


_ENTRY_KEYS = {
    "cursor",
    "timestamp",
    "priority",
    "message",
    "identifiers",
}
_CONDITION_NAMES = {
    "automatic_login",
    "desktop_contracts",
    "rime",
}
_ACTION_SCOPE_CONDITION = "action_scope"


@dataclass(frozen=True)
class JournalEntry:
    cursor: str
    timestamp: str
    priority: int
    message: str
    identifiers: tuple[str, ...]
    scopes: tuple[str, ...] = ()

    @property
    def component_text(self) -> str:
        return "|".join(self.identifiers)

    def to_dict(self) -> dict[str, object]:
        return {
            "cursor": self.cursor,
            "timestamp": self.timestamp,
            "priority": self.priority,
            "message": self.message,
            "identifiers": list(self.identifiers),
            "scopes": list(self.scopes),
        }


@dataclass(frozen=True)
class KnownDiagnostic:
    id: str
    component_regex: str
    message_regex: str
    conditions: dict[str, object]
    max_occurrences: int
    package: str
    version_glob: str | None
    owner: str
    reason: str

    def entry_matches(self, entry: JournalEntry) -> bool:
        return bool(
            re.search(self.component_regex, entry.component_text, re.IGNORECASE)
            and re.search(self.message_regex, entry.message, re.IGNORECASE)
        )

    def applies(
        self,
        scenario: object,
        package_versions: dict[str, str],
        action_scope: str,
    ) -> bool:
        for name, expected in self.conditions.items():
            actual = (
                action_scope
                if name == _ACTION_SCOPE_CONDITION
                else getattr(scenario, name, None)
            )
            if hasattr(actual, "value"):
                actual = actual.value
            if actual != expected:
                return False
        version = package_versions.get(self.package, "")
        return bool(
            version
            and (
                self.version_glob is None
                or fnmatch.fnmatchcase(version, self.version_glob)
            )
        )


@dataclass(frozen=True)
class JournalFinding:
    kind: str
    reason: str
    entry: JournalEntry | None = None
    rule_id: str = ""

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "kind": self.kind,
            "reason": self.reason,
        }
        if self.rule_id:
            result["rule_id"] = self.rule_id
        if self.entry is not None:
            result["entry"] = self.entry.to_dict()
        return result


@dataclass(frozen=True)
class JournalVerdict:
    blockers: tuple[JournalFinding, ...]
    known_diagnostics: tuple[JournalFinding, ...]
    observations: tuple[JournalFinding, ...]
    candidate_count: int

    @property
    def passed(self) -> bool:
        return not self.blockers

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "passed": self.passed,
            "summary": {
                "candidates": self.candidate_count,
                "blockers": len(self.blockers),
                "known_diagnostics": len(self.known_diagnostics),
                "observations": len(self.observations),
            },
            "blockers": [item.to_dict() for item in self.blockers],
            "known_diagnostics": [
                item.to_dict() for item in self.known_diagnostics
            ],
            "observations": [item.to_dict() for item in self.observations],
        }


@dataclass(frozen=True)
class JournalPolicy:
    fatal_message_patterns: tuple[str, ...]
    known_diagnostics: tuple[KnownDiagnostic, ...]

    @classmethod
    def load(cls, path: Path) -> "JournalPolicy":
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ConfigurationError(f"Cannot read journal policy: {error}") from error
        if not isinstance(raw, dict) or set(raw) != {
            "schema_version",
            "fatal_message_patterns",
            "known_diagnostics",
        }:
            raise ConfigurationError("Journal policy has an invalid top-level shape")
        if raw["schema_version"] != 1:
            raise ConfigurationError("Unsupported journal policy schema")
        patterns = raw["fatal_message_patterns"]
        if not isinstance(patterns, list) or not patterns:
            raise ConfigurationError("Journal policy has no fatal message patterns")
        if not all(isinstance(item, str) and item for item in patterns):
            raise ConfigurationError("Journal fatal patterns must be non-empty strings")
        _compile_patterns(patterns, "fatal message")
        diagnostics = raw["known_diagnostics"]
        if not isinstance(diagnostics, list):
            raise ConfigurationError("Journal known diagnostics must be a list")
        loaded = tuple(_load_known_diagnostic(item) for item in diagnostics)
        identifiers = [item.id for item in loaded]
        if len(identifiers) != len(set(identifiers)):
            raise ConfigurationError("Journal policy contains duplicate diagnostic IDs")
        return cls(tuple(patterns), loaded)

    @property
    def candidate_patterns(self) -> tuple[str, ...]:
        return self.fatal_message_patterns + tuple(
            item.message_regex for item in self.known_diagnostics
        )

    @property
    def packages(self) -> tuple[str, ...]:
        return tuple(sorted({item.package for item in self.known_diagnostics}))

    def classify(
        self,
        entries: Iterable[JournalEntry],
        scenario: object,
        package_versions: dict[str, str],
        *,
        failed_system_units: Iterable[str] = (),
        failed_user_units: Iterable[str] = (),
        action_scope: str = "",
        acpi_pci_without_dt: bool = False,
        tdx_host_unavailable: bool = False,
    ) -> JournalVerdict:
        merged = merge_journal_entries(entries)
        blockers: list[JournalFinding] = []
        known: list[JournalFinding] = []
        observations: list[JournalFinding] = []
        counts: dict[str, int] = {}

        for scope, units in (
            ("system", failed_system_units),
            ("user", failed_user_units),
        ):
            for unit in units:
                if unit.strip():
                    blockers.append(
                        JournalFinding(
                            "failed-unit",
                            f"{scope} systemd unit failed: {unit.strip()}",
                        )
                    )

        fatal_patterns = _compile_patterns(
            self.fatal_message_patterns,
            "fatal message",
        )
        for entry in merged:
            # Linux's optional PCI-to-DT helper used pr_err for a normal ACPI
            # boot; upstream 0111d600f0f4 changes only that call to pr_debug.
            if acpi_pci_without_dt and is_pci_of_root_diagnostic(entry):
                rule_id = "pci-of-root-absent-on-acpi"
                counts[rule_id] = counts.get(rule_id, 0) + 1
                if counts[rule_id] == 1:
                    known.append(JournalFinding(
                        "known-diagnostic",
                        "Linux PCI: optional Device Tree node creation was skipped. "
                        "Guest evidence confirms one ACPI PCI root, no Device Tree, "
                        "and bound storage, network and display controllers.",
                        entry,
                        rule_id,
                    ))
                    continue
            # Optional TDX host initialization logs pr_err before returning
            # -ENODEV on CPUs without TDX_HOST_PLATFORM. The Linux fix posted at
            # https://lists.openwall.net/linux-kernel/2026/07/29/845 removes only
            # that message. Require collected guest capability/config evidence;
            # other TDX errors and repeated messages must remain blockers.
            if tdx_host_unavailable and is_tdx_host_diagnostic(entry):
                rule_id = "tdx-host-capability-absent"
                counts[rule_id] = counts.get(rule_id, 0) + 1
                if counts[rule_id] == 1:
                    known.append(JournalFinding(
                        "known-diagnostic",
                        "Linux optional TDX host initialization was skipped. "
                        "Guest evidence confirms the investigated kernel, built-in "
                        "TDX host support and no CPU advertising TDX_HOST_PLATFORM.",
                        entry,
                        rule_id,
                    ))
                    continue
            matching_rule = next(
                (
                    rule
                    for rule in self.known_diagnostics
                    if rule.entry_matches(entry)
                    and rule.applies(scenario, package_versions, action_scope)
                ),
                None,
            )
            if matching_rule is not None:
                occurrence = counts.get(matching_rule.id, 0) + 1
                counts[matching_rule.id] = occurrence
                if occurrence <= matching_rule.max_occurrences:
                    known.append(
                        JournalFinding(
                            "known-diagnostic",
                            f"{matching_rule.owner}: {matching_rule.reason}",
                            entry,
                            matching_rule.id,
                        )
                    )
                    continue
                blockers.append(
                    JournalFinding(
                        "diagnostic-budget-exceeded",
                        f"Known diagnostic {matching_rule.id!r} occurred "
                        f"{occurrence} times; policy permits "
                        f"{matching_rule.max_occurrences}",
                        entry,
                        matching_rule.id,
                    )
                )
                continue

            fatal = entry.priority <= 3 or any(
                pattern.search(entry.message) for pattern in fatal_patterns
            )
            if fatal:
                blockers.append(
                    JournalFinding(
                        "unexpected-journal-error",
                        _unmatched_reason(
                            entry,
                            self.known_diagnostics,
                            scenario,
                            package_versions,
                        ),
                        entry,
                    )
                )
            else:
                observations.append(
                    JournalFinding(
                        "journal-observation",
                        "Candidate did not match a release-blocking rule",
                        entry,
                    )
                )

        return JournalVerdict(
            tuple(blockers),
            tuple(known),
            tuple(observations),
            len(merged),
        )


def is_pci_of_root_diagnostic(entry: JournalEntry) -> bool:
    return (
        entry.priority == 3
        and entry.identifiers == ("kernel",)
        and entry.message ==
        "PCI: OF: of_root node is NULL, cannot create PCI host bridge node"
    )


def is_tdx_host_diagnostic(entry: JournalEntry) -> bool:
    return (
        entry.priority == 3
        and entry.identifiers == ("kernel",)
        and entry.message == "virt/tdx: TDX not supported by the host platform"
    )


_GEOCLUE_SERVICE_RE = re.compile(
    r"\b(?:geoclue\.service|org\.freedesktop\.GeoClue2|geoclue)\b",
    re.IGNORECASE,
)
_STARTUP_TIMEOUT_RE = re.compile(
    r"(?:"
    r"timed?\s*out"
    r"|start operation timed out"
    r"|failed with result ['\"]?timeout['\"]?"
    r"|failed to start\b"
    r"|activation via systemd failed"
    r"|did not receive a reply"
    r")",
    re.IGNORECASE,
)
_BACKGROUND_SERVICE_UNIT_RE = re.compile(
    r"\b([a-z0-9@._-]+\.service)\b",
    re.IGNORECASE,
)
_SYSTEM_SERVICE_MANAGER_COMPONENTS = frozenset(
    {"systemd", "init.scope", "dbus-broker", "dbus-daemon", "dbus"}
)


def is_geoclue_startup_timeout_finding(finding: JournalFinding) -> bool:
    """Return True when a release-blocking journal finding is a GeoClue startup timeout/failure."""
    if finding.kind == "failed-unit":
        return bool(_GEOCLUE_SERVICE_RE.search(finding.reason))
    if finding.entry is None:
        return False
    combined = f"{finding.entry.component_text}\n{finding.entry.message}"
    if not _GEOCLUE_SERVICE_RE.search(combined):
        return False
    return bool(
        _STARTUP_TIMEOUT_RE.search(finding.entry.message)
        or "location lookup service" in finding.entry.message.casefold()
    )


def is_background_service_timeout_finding(finding: JournalFinding) -> bool:
    """Return True when a blocker represents an unrelated background systemd/D-Bus service startup timeout."""
    if is_geoclue_startup_timeout_finding(finding):
        return True
    if finding.entry is None:
        return False
    components = {item.casefold() for item in finding.entry.identifiers}
    if not (components & _SYSTEM_SERVICE_MANAGER_COMPONENTS):
        return False
    message = finding.entry.message
    if not _STARTUP_TIMEOUT_RE.search(message):
        return False
    return bool(
        _BACKGROUND_SERVICE_UNIT_RE.search(message)
        or "org.freedesktop." in message.casefold()
    )


def _extract_service_names(finding: JournalFinding) -> tuple[str, ...]:
    names: list[str] = []
    texts = [finding.reason]
    if finding.entry is not None:
        texts.append(finding.entry.message)
        texts.extend(finding.entry.identifiers)
    for text in texts:
        for match in _BACKGROUND_SERVICE_UNIT_RE.finditer(text):
            unit = match.group(1)
            if unit not in names:
                names.append(unit)
    if not names and is_geoclue_startup_timeout_finding(finding):
        names.append("geoclue.service")
    return tuple(names)


def classify_scoped_journal_blockers(verdict: JournalVerdict) -> dict[str, object]:
    """Separate unrelated background service startup timeouts from action-owned journal blockers.

    This classification improves diagnostic attribution only; every blocker
    remains release-blocking and ``verdict.passed`` is never weakened.
    """
    background: list[JournalFinding] = []
    geoclue: list[JournalFinding] = []
    other: list[JournalFinding] = []
    services: list[str] = []
    for finding in verdict.blockers:
        if is_background_service_timeout_finding(finding):
            background.append(finding)
            if is_geoclue_startup_timeout_finding(finding):
                geoclue.append(finding)
            for service in _extract_service_names(finding):
                if service not in services:
                    services.append(service)
        else:
            other.append(finding)
    if verdict.passed:
        category = "passed"
    elif background and not other:
        category = "background-service-startup-timeout"
    elif background and other:
        category = "mixed-journal-blockers"
    else:
        category = "action-journal-blockers"
    return {
        "category": category,
        "geoclue_timeout_detected": bool(geoclue),
        "services": services,
        "background_service_timeout_blockers": [item.to_dict() for item in background],
        "geoclue_timeout_blockers": [item.to_dict() for item in geoclue],
        "other_blockers": [item.to_dict() for item in other],
    }


def render_geoclue_diagnostics_script() -> str:
    """Collect structured systemd, D-Bus, package, journal, and stuck-thread GeoClue diagnostics."""
    program = r"""
import json
import os
import subprocess
import time
from pathlib import Path

env = dict(os.environ, SYSTEMD_PAGER='cat', PAGER='cat')


def run(args, timeout=10):
    try:
        proc = subprocess.run(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
        return proc.returncode, proc.stdout
    except Exception as exc:
        return -1, f'{type(exc).__name__}: {exc}'


props = (
    'Id', 'LoadState', 'ActiveState', 'SubState', 'Result', 'MainPID',
    'ExecMainPID', 'ExecMainCode', 'ExecMainStatus', 'TimeoutStartUSec',
    'ExecMainStartTimestampMonotonic', 'ActiveEnterTimestampMonotonic',
    'InactiveEnterTimestampMonotonic', 'StateChangeTimestampMonotonic',
    'Requires', 'Wants', 'After', 'Before', 'TriggeredBy', 'BusName',
)
show_args = ['systemctl', 'show', 'geoclue.service', '--no-pager']
for prop in props:
    show_args.extend(['-p', prop])
rc, show_out = run(show_args)
unit = {}
for line in show_out.splitlines():
    if '=' in line:
        key, value = line.split('=', 1)
        unit[key] = value


def to_int(name):
    try:
        return int(unit.get(name, '0') or '0')
    except ValueError:
        return 0


start_us = to_int('ExecMainStartTimestampMonotonic')
active_us = to_int('ActiveEnterTimestampMonotonic')
now_s = time.monotonic()
startup_duration_ms = (
    round((active_us - start_us) / 1000.0, 2)
    if start_us > 0 and active_us >= start_us
    else None
)
activating_elapsed_ms = (
    round((now_s * 1_000_000.0 - start_us) / 1000.0, 2)
    if unit.get('ActiveState') == 'activating' and start_us > 0
    else None
)

dbus_file_path = Path('/usr/share/dbus-1/system-services/org.freedesktop.GeoClue2.service')
dbus_service_file = dbus_file_path.read_text(encoding='utf-8', errors='replace') if dbus_file_path.is_file() else None

target_names = (
    'org.freedesktop.GeoClue2',
    'org.freedesktop.NetworkManager',
    'org.freedesktop.ModemManager1',
    'org.freedesktop.Avahi',
    'fi.w1.wpa_supplicant1',
)
_, bus_out = run(['busctl', 'list', '--no-pager', '--no-legend'])
dbus_names = {}
for line in bus_out.splitlines():
    parts = line.split(None, 7)
    if not parts or parts[0] not in target_names:
        continue
    name = parts[0]
    dbus_names[name] = {
        'pid': parts[1] if len(parts) > 1 else None,
        'process': parts[2] if len(parts) > 2 else None,
        'user': parts[3] if len(parts) > 3 else None,
        'connection': parts[4] if len(parts) > 4 else None,
        'unit': parts[5] if len(parts) > 5 else None,
        'activatable': (len(parts) > 4 and parts[4] == '(activatable)'),
    }

pkg_list = [
    'geoclue-2.0', 'libglib2.0-0t64', 'glib-networking',
    'dbus-broker', 'dbus', 'libproxy1v5',
    'network-manager', 'avahi-daemon', 'modemmanager',
]
packages = {}
for pkg in pkg_list:
    p_rc, p_out = run(['dpkg-query', '-W', '-f=${db:Status-Status}\t${Version}\n', pkg])
    if p_rc == 0:
        first_line = p_out.splitlines()[0] if p_out.splitlines() else ''
        status, sep, version = first_line.partition('\t')
        if sep and status == 'installed' and version.strip():
            packages[pkg] = version.strip()

_, unit_journal = run(['journalctl', '-b', '-u', 'geoclue.service', '--no-pager', '-o', 'short-monotonic', '-n', '40'])
_, bus_journal = run(['journalctl', '-b', '--no-pager', '-o', 'short-monotonic', '-g', 'geoclue|GeoClue2', '-n', '60'])

main_pid = to_int('MainPID')
stuck_process = None
if main_pid > 1 and Path(f'/proc/{main_pid}/task').is_dir():
    capture_stacks = unit.get('ActiveState') == 'activating' or unit.get('Result') == 'timeout'
    threads = []
    for task_dir in sorted(Path(f'/proc/{main_pid}/task').iterdir(), key=lambda p: int(p.name) if p.name.isdigit() else 0):
        if not task_dir.name.isdigit():
            continue
        def read_small(path):
            try:
                return path.read_text(encoding='utf-8', errors='replace').strip()
            except OSError:
                return None
        item = {
            'tid': int(task_dir.name),
            'comm': read_small(task_dir / 'comm'),
            'wchan': read_small(task_dir / 'wchan'),
        }
        if capture_stacks:
            stack_text = read_small(task_dir / 'stack')
            item['stack'] = stack_text.splitlines()[:20] if stack_text else []
        threads.append(item)
    stuck_process = {
        'pid': main_pid,
        'capturing_stacks': capture_stacks,
        'thread_count': len(threads),
        'threads': threads,
    }

print(json.dumps({
    'schema_version': 1,
    'collected_at_monotonic_s': round(now_s, 3),
    'systemctl_show_rc': rc,
    'unit': unit,
    'startup_duration_ms': startup_duration_ms,
    'activating_elapsed_ms': activating_elapsed_ms,
    'dbus_service_file': dbus_service_file,
    'dbus_names': dbus_names,
    'packages': packages,
    'unit_journal_lines': [line for line in unit_journal.splitlines() if line.strip()],
    'bus_journal_lines': [line for line in bus_journal.splitlines() if line.strip()],
    'stuck_process': stuck_process,
}, ensure_ascii=False, indent=2))
""".strip()
    return f"python3 -c {shlex.quote(program)}"


def parse_geoclue_diagnostics(output: str) -> dict[str, object]:
    """Parse structured GeoClue diagnostics without ever masking the primary test outcome."""
    text = output.strip()
    if not text:
        return {"parse_error": "empty GeoClue diagnostics output"}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as error:
        return {
            "parse_error": f"malformed GeoClue diagnostics JSON: {error}",
            "raw_output": text[-2000:],
        }
    if not isinstance(parsed, dict):
        return {
            "parse_error": "GeoClue diagnostics JSON was not an object",
            "raw_output": text[-2000:],
        }
    return parsed


def render_tdx_host_script() -> str:
    """Retain evidence for the optional-feature diagnostic, scoped to this kernel."""
    program = r"""
import json
import platform
import re
from pathlib import Path

release = platform.release()
config_path = Path('/boot') / ('config-' + release)
config = config_path.read_text() if config_path.is_file() else ''
cpu_flags = [line.split(':', 1)[1].split()
             for line in Path('/proc/cpuinfo').read_text().splitlines()
             if line.startswith('flags') and ':' in line]
cmdline = Path('/proc/cmdline').read_text().split()
explicit_tdx = any(item.split('=', 1)[0] in {'tdx', 'kvm_intel.tdx'} for item in cmdline)
eligible = (
    platform.machine() == 'x86_64'
    and bool(re.fullmatch(r'7\.3\.0-\d+-generic', release))
    and 'CONFIG_INTEL_TDX_HOST=y' in config.splitlines()
    and bool(cpu_flags)
    and all('tdx_host_platform' not in flags for flags in cpu_flags)
    and not explicit_tdx
)
print(json.dumps({'machine': platform.machine(), 'kernel_release': release,
                  'tdx_host_builtin': 'CONFIG_INTEL_TDX_HOST=y' in config.splitlines(),
                  'cpu_flags': cpu_flags, 'cmdline': cmdline,
                  'tdx_host_unavailable': eligible}, indent=2))
""".strip()
    return f"python3 -c {shlex.quote(program)}"


def render_pci_firmware_script() -> str:
    """Collect actual guest topology; never infer firmware from CPU architecture."""
    program = """
import json
from pathlib import Path

roots = sorted(Path('/sys/devices').glob('pci????:??'))
firmware = [str((root / 'firmware_node').resolve()) for root in roots]
devices = [
    {'address': device.name, 'class': (device / 'class').read_text().strip(),
     'driver': (device / 'driver').resolve().name if (device / 'driver').exists() else None}
    for device in sorted(Path('/sys/bus/pci/devices').glob('*'))
]
device_tree = Path('/sys/firmware/devicetree/base').exists()
bound_classes = {int(device['class'], 16) >> 16 for device in devices if device['driver']}
eligible = (
    Path('/sys/firmware/acpi/tables').is_dir()
    and len(roots) == 1
    and (roots[0] / 'firmware_node/subsystem').resolve() == Path('/sys/bus/acpi')
    and not device_tree
    and {1, 2, 3} <= bound_classes
    and all(device['driver'] for device in devices if int(device['class'], 16) >> 16 in {1, 2, 3})
)
print(json.dumps({'pci_root_firmware': firmware, 'device_tree': device_tree,
                  'pci_devices': devices, 'acpi_pci_without_dt': eligible}, indent=2))
""".strip()
    return f"python3 -c {shlex.quote(program)}"


def render_guest_collection_script(
    policy: JournalPolicy,
    *,
    user: bool = False,
    after_cursor: str | None = None,
) -> str:
    """Return a guest command that emits structured candidate entries.

    ``after_cursor`` deliberately scopes a functional check to journal entries
    created after the action began.  The cursor is passed as one quoted
    argument to journalctl; callers never interpolate it into a shell program.
    """

    patterns = base64.b64encode(
        json.dumps(policy.candidate_patterns).encode("utf-8")
    ).decode("ascii")
    program = f"""
import base64
import json
import re
import sys

patterns = json.loads(base64.b64decode({patterns!r}).decode('utf-8'))
compiled = [re.compile(item, re.IGNORECASE) for item in patterns]
keys = ('SYSLOG_IDENTIFIER', '_COMM', '_SYSTEMD_UNIT',
        '_SYSTEMD_USER_UNIT', '_EXE')
for raw_line in sys.stdin:
    try:
        raw = json.loads(raw_line)
    except json.JSONDecodeError:
        continue
    message = raw.get('MESSAGE', '')
    if isinstance(message, list):
        message = ' '.join(str(item) for item in message)
    else:
        message = str(message)
    try:
        priority = int(raw.get('PRIORITY', 7))
    except (TypeError, ValueError):
        priority = 7
    if priority > 3 and not any(item.search(message) for item in compiled):
        continue
    identifiers = []
    for key in keys:
        value = raw.get(key)
        if value and str(value) not in identifiers:
            identifiers.append(str(value))
    normalized = {{
        'cursor': str(raw.get('__CURSOR', '')),
        'timestamp': str(raw.get('__REALTIME_TIMESTAMP', '')),
        'priority': priority,
        'message': message,
        'identifiers': identifiers,
    }}
    print(json.dumps(normalized, ensure_ascii=False, sort_keys=True))
""".strip()
    journal_scope = " --user" if user else ""
    cursor_scope = (
        f" --after-cursor={shlex.quote(after_cursor)}"
        if after_cursor is not None
        else ""
    )
    return (
        "set -o pipefail\n"
        f"journalctl{journal_scope} -b{cursor_scope} --no-pager -o json | "
        f"python3 -c {shlex.quote(program)}"
    )


def parse_journal_jsonl(value: str, scope: str) -> tuple[JournalEntry, ...]:
    entries: list[JournalEntry] = []
    for number, raw_line in enumerate(value.splitlines(), 1):
        if not raw_line.strip():
            continue
        try:
            raw = json.loads(raw_line)
        except json.JSONDecodeError as error:
            raise TestFailure(
                f"Malformed {scope} journal JSON on line {number}: {error}"
            ) from error
        if not isinstance(raw, dict) or set(raw) != _ENTRY_KEYS:
            raise TestFailure(
                f"Malformed {scope} journal entry shape on line {number}"
            )
        identifiers = raw["identifiers"]
        if not isinstance(identifiers, list) or not all(
            isinstance(item, str) and item for item in identifiers
        ):
            raise TestFailure(
                f"Malformed {scope} journal identifiers on line {number}"
            )
        priority = raw["priority"]
        if type(priority) is not int or not 0 <= priority <= 7:
            raise TestFailure(
                f"Malformed {scope} journal priority on line {number}"
            )
        for name in ("cursor", "timestamp", "message"):
            if not isinstance(raw[name], str):
                raise TestFailure(
                    f"Malformed {scope} journal {name} on line {number}"
                )
        entries.append(
            JournalEntry(
                cursor=raw["cursor"],
                timestamp=raw["timestamp"],
                priority=priority,
                message=raw["message"],
                identifiers=tuple(identifiers),
                scopes=(scope,),
            )
        )
    return tuple(entries)


def merge_journal_entries(
    entries: Iterable[JournalEntry],
) -> tuple[JournalEntry, ...]:
    merged: dict[object, JournalEntry] = {}
    for entry in entries:
        key: object = entry.cursor or (
            entry.timestamp,
            entry.priority,
            entry.message,
            entry.identifiers,
        )
        existing = merged.get(key)
        if existing is None:
            merged[key] = entry
            continue
        scopes = tuple(sorted(set(existing.scopes) | set(entry.scopes)))
        merged[key] = replace(existing, scopes=scopes)
    return tuple(merged.values())


def parse_package_versions(value: str) -> dict[str, str]:
    versions: dict[str, str] = {}
    for raw_line in value.splitlines():
        if not raw_line.strip():
            continue
        package, separator, version = raw_line.partition("\t")
        if not separator or not package or not version:
            raise TestFailure(f"Malformed package-version evidence: {raw_line!r}")
        versions[package] = version
    return versions


def render_verdict(verdict: JournalVerdict) -> str:
    lines = [
        "Journal release verdict: " + ("PASS" if verdict.passed else "FAIL"),
        f"Candidates: {verdict.candidate_count}",
        f"Blockers: {len(verdict.blockers)}",
        f"Known diagnostics: {len(verdict.known_diagnostics)}",
        f"Observations: {len(verdict.observations)}",
    ]
    for heading, findings in (
        ("BLOCKERS", verdict.blockers),
        ("KNOWN DIAGNOSTICS", verdict.known_diagnostics),
        ("OBSERVATIONS", verdict.observations),
    ):
        lines.append(f"\n=== {heading} ===")
        if not findings:
            lines.append("none")
            continue
        for finding in findings:
            rule = f" [{finding.rule_id}]" if finding.rule_id else ""
            lines.append(f"- {finding.kind}{rule}: {finding.reason}")
            if finding.entry is not None:
                lines.append(
                    "  priority="
                    f"{finding.entry.priority} component="
                    f"{finding.entry.component_text or '<unknown>'}"
                )
                lines.append(f"  message={finding.entry.message}")
    return "\n".join(lines) + "\n"


def _load_known_diagnostic(value: object) -> KnownDiagnostic:
    required = {
        "id",
        "component_regex",
        "message_regex",
        "conditions",
        "max_occurrences",
        "package",
        "owner",
        "reason",
    }
    if not isinstance(value, dict) or not required <= set(value) or set(value) - required - {"version_glob"}:
        raise ConfigurationError("Journal diagnostic has an invalid shape")
    string_names = required - {"conditions", "max_occurrences"}
    for name in string_names:
        if not isinstance(value[name], str) or not value[name]:
            raise ConfigurationError(
                f"Journal diagnostic {name} must be a non-empty string"
            )
    if "version_glob" in value and (
        not isinstance(value["version_glob"], str) or not value["version_glob"]
    ):
        raise ConfigurationError(
            "Journal diagnostic version_glob must be a non-empty string"
        )
    conditions = value["conditions"]
    if not isinstance(conditions, dict) or not conditions:
        raise ConfigurationError("Journal diagnostic conditions must be an object")
    if not set(conditions) <= _CONDITION_NAMES | {_ACTION_SCOPE_CONDITION}:
        raise ConfigurationError("Journal diagnostic has an unknown condition")
    for name, item in conditions.items():
        if name == _ACTION_SCOPE_CONDITION:
            if not isinstance(item, str) or not item:
                raise ConfigurationError(
                    "Journal diagnostic action_scope must be a non-empty string"
                )
        elif type(item) is not bool:
            raise ConfigurationError(
                "Journal diagnostic scenario conditions must be booleans"
            )
    maximum = value["max_occurrences"]
    if type(maximum) is not int or maximum <= 0:
        raise ConfigurationError(
            "Journal diagnostic max_occurrences must be positive"
        )
    _compile_patterns(
        (value["component_regex"], value["message_regex"]),
        f"diagnostic {value['id']}",
    )
    return KnownDiagnostic(
        id=value["id"],
        component_regex=value["component_regex"],
        message_regex=value["message_regex"],
        conditions=dict(conditions),
        max_occurrences=maximum,
        package=value["package"],
        version_glob=value.get("version_glob"),
        owner=value["owner"],
        reason=value["reason"],
    )


def _compile_patterns(
    patterns: Iterable[str],
    label: str,
) -> tuple[re.Pattern[str], ...]:
    try:
        return tuple(re.compile(item, re.IGNORECASE) for item in patterns)
    except re.error as error:
        raise ConfigurationError(f"Invalid journal {label} regex: {error}") from error


def _unmatched_reason(
    entry: JournalEntry,
    rules: Iterable[KnownDiagnostic],
    scenario: object,
    package_versions: dict[str, str],
) -> str:
    near = [rule for rule in rules if rule.entry_matches(entry)]
    if near:
        details = []
        for rule in near:
            version = package_versions.get(rule.package, "<missing>")
            allowed = (
                rule.version_glob
                if rule.version_glob is not None
                else "any installed version"
            )
            details.append(
                f"{rule.id} does not apply to this scenario/action scope or "
                f"{rule.package}={version} (allowed {allowed})"
            )
        return "; ".join(details)
    if entry.priority <= 3:
        return f"Unexpected journal priority {entry.priority} entry"
    return "Unexpected fatal journal message"

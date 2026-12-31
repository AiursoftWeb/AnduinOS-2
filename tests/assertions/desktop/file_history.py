"""Evidence validators for File Time Machine, Nautilus File History, and @root System History."""

from __future__ import annotations

import re

from framework.errors import TestFailure
from .events import _all_event_objects, _one_event


def _validate_file_time_machine_events(output: str, snapshot_title: str) -> dict[str, object]:
    events = _all_event_objects(output)
    _, value = _one_event(
        events,
        context=f"File Time Machine recovery for {snapshot_title}",
        event="btrfs-file-time-machine",
        snapshot_title=snapshot_title,
    )
    if (
        not isinstance(value.get("restored_path"), str)
        or not str(value["restored_path"]).endswith("/anduinos-acceptance-file-history/deleted.txt")
        or not value.get("deleted_mode_label")
        or not value.get("restore_button")
    ):
        raise TestFailure(
            f"File Time Machine returned incomplete recovery evidence: {value!r}"
        )
    return value


def _validate_nautilus_file_history_events(
    output: str,
    username: str,
    relative_path: str,
) -> dict[str, object]:
    events = _all_event_objects(output)
    observed_index, observed = _one_event(
        events,
        context=f"Nautilus Previous Versions menu for {relative_path}",
        event="nautilus-file-history-menu-observed",
    )
    result_index, value = _one_event(
        events,
        context=f"Nautilus File History restore for {relative_path}",
        event="nautilus-file-history",
    )
    if not observed_index < result_index:
        raise TestFailure(
            "Nautilus File History evidence is out of order; menu observation must precede restore"
        )
    expected_target = f"/home/{username}/{relative_path}"
    loader = observed.get("extension_loader")
    if (
        value.get("target") != expected_target
        or not isinstance(loader, str)
        or re.fullmatch(
            r"/usr/lib/[^/]+/nautilus/extensions-4/libnautilus-python\.so\S*",
            loader,
        )
        is None
        or observed.get("showing") is not True
        or observed.get("enabled") is not True
        or observed.get("open_method")
        not in {"host-spice-right-click", "selected-item-qmp-shift-f10"}
        or observed.get("match_strategy")
        not in {"accessible-label", "extensions-section"}
        or not value.get("created_copy")
        or not value.get("diff_button")
        or not value.get("restore_button")
    ):
        raise TestFailure(
            f"Nautilus File History returned invalid evidence for {relative_path}: "
            f"observed={observed!r}, value={value!r}"
        )
    return value


def _validate_system_file_history_events(
    output: str,
    target_path: str,
) -> dict[str, object]:
    events = _all_event_objects(output)
    observed_index, observed = _one_event(
        events,
        context=f"Nautilus View System File History menu for {target_path}",
        event="nautilus-system-history-menu-observed",
    )
    result_index, value = _one_event(
        events,
        context=f"@root System File History inspection for {target_path}",
        event="btrfs-system-file-history",
        target=target_path,
    )
    if not observed_index < result_index:
        raise TestFailure(
            "System File History evidence is out of order; menu observation must precede window check"
        )
    loader = observed.get("extension_loader")
    if (
        not isinstance(loader, str)
        or re.fullmatch(
            r"/usr/lib/[^/]+/nautilus/extensions-4/libnautilus-python\.so\S*",
            loader,
        )
        is None
        or observed.get("showing") is not True
        or observed.get("enabled") is not True
        or not value.get("lease_badge")
        or not value.get("diff_button")
        or not value.get("safety_boundary")
        or not value.get("export_button")
        or value.get("forbidden_overwrite_controls") != []
    ):
        raise TestFailure(
            f"@root System File History returned invalid safety evidence for {target_path}: "
            f"observed={observed!r}, value={value!r}"
        )
    return value


__all__ = tuple(name for name in globals() if name.startswith("_"))
